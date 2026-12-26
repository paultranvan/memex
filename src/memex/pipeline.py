"""The server pipeline: the archivist (extract, then integrate) and the weaver.

Principle: the model writes, the code keeps the books. All the bookkeeping
(index, journal, ledger, sources, lock, commits) is deterministic; the agent
only writes pages, in a disposable working copy, and its work enters the wiki
only once it has been validated.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from . import frontmatter, i18n, index, segment as segment_mod
from .agent import Agent, AgentError, parse_json_reply
from .config import Config
from .decisions import DecisionLog, LogError
from .gate import archive_path
from .lint import lint_wiki, summary as lint_summary
from .notify import notify
from .pages import LinkIndex, Page, links, load_wiki, parse_page, wikilink
from .segment import Segment
from .store import Conflict, Store, StoreError
from .util import (
    LockBusy, append_line, atomic_write, eprint, file_lock, iso, local_tz, now, read_json, safe_filename,
    sha256_text, slugify, write_json,
)
from .validate import Verdict, validate
from .vault import Vault
from .wikirepo import LandConflict, WikiRepo

ITEM_KINDS = {"decision", "dead_end", "problem", "fact", "preference", "state", "synthesis"}
PACKAGE = Path(__file__).resolve().parent
RESULT_FILE = ".memex-result.json"
# A page's header keeps only its latest sources: the full provenance is in the ledger and in git.
SOURCES_KEPT = 5
# Concept candidates offered to the weaver on each run, the most widely shared first.
WEAVER_CONCEPTS = 5


@dataclass
class Outcome:
    segment: str
    status: str            # integrated | held | nothing | short | failed | quarantined | unavailable
    title: str = ""
    folder: str = ""
    pages: list[str] = field(default_factory=list)
    detail: str = ""
    entry: int = 0         # number of its line in the decision log, still open
    commit: str = ""
    agent: bool = False    # the failure comes from a call to the agent, not from a rejection by the guardrails


_MARK = re.compile(rf"(?m)^[\"']?{i18n.K_UNTRUSTED}[\"']?[ \t]*:(.*)\n((?:[ \t]*-[ \t].*\n|[ \t]+.*\n|[ \t]*\n)*)")


def page_marks(text: str) -> set[str]:
    """The untrusted machines named in a header, in every occurrence of the key."""
    header = frontmatter.split(text)[0] + "\n"
    found: set[str] = set()
    for match in _MARK.finditer(header):
        values = re.split(r"[,\n]", re.sub(r"(?m)(?:^|\s)#.*$", "", match.group(1) + "\n" + match.group(2)).strip().strip("[]"))
        found.update(v for v in (re.sub(r"^[ \t]*-?[ \t]*|[\"' \t\r]+", "", value) for value in values) if v and v not in ("null", "~"))
    return found


def without_marks(text: str) -> str:
    header, body = frontmatter.split(text)
    if not header:
        return text
    return "---\n" + _MARK.sub("", header + "\n") + "---\n\n" + body


def lost_lines(before: str, after: str) -> bool:
    """Whether a page lost a line of its body: it may have gone to another page."""
    left = set(frontmatter.split(after)[1].split("\n"))
    return any(line.strip() and line not in left for line in frontmatter.split(before)[1].split("\n"))


class Server:
    def __init__(self, config: Config):
        self.config = config
        self.repo = WikiRepo(config)
        self.locale = i18n.use_for(self.repo.dir, config.get("MEMEX_LANG"))
        self.vault = Vault(config, self.repo.dir)
        self.agent = Agent(config)
        self.decisions = DecisionLog(config.state_dir / "decisions.jsonl", config.device)
        self.store = Store(config, self.repo, self.decisions)
        self.agent.before = self.store.renew
        self.tz = local_tz(config.get("MEMEX_TZ"))
        self.lock_path = config.state_dir / "pipeline.lock"
        self.failures_path = config.state_dir / "failures.json"
        self.down_path = config.state_dir / "agent-down.json"
        self._down = False

    # ── setup ─────────────────────────────────────────────────────────────
    def init(self) -> bool:
        config = self.config
        for folder in (config.inbox, config.archive, config.extracts, config.quarantine, config.work,
                       config.state_dir, config.logs, config.backups):
            folder.mkdir(parents=True, exist_ok=True)
        if self.store.enabled and not self.repo.exists():
            self.store.pull()                  # join the common wiki rather than start another one
        created = self.repo.init(i18n.use_for(self.repo.dir, config.get("MEMEX_LANG")).lang)
        self.locale = i18n.use_for(self.repo.dir, config.get("MEMEX_LANG"))
        if created:
            index.write(self.repo.dir, load_wiki(self.repo.dir))
            self.repo.commit_all(self.repo.dir, "initial index", "memex")
            self.vault.export()
        return created

    def prompt(self, name: str, **values: str) -> str:
        lang = i18n.current().lang
        custom = self.config.get("MEMEX_PROMPTS_DIR").strip()
        folder = Path(custom).expanduser() if custom else None
        candidates = [folder / lang / f"{name}.md", folder / f"{name}.md"] if folder else []
        path = next((p for p in candidates if p.is_file()), PACKAGE / "prompts" / lang / f"{name}.md")
        text = path.read_text(encoding="utf-8")
        for key, value in values.items():
            text = text.replace("{{" + key + "}}", value)
        return text

    def conventions(self, root: Path) -> str:
        try:
            return frontmatter.split((root / "AGENTS.md").read_text(encoding="utf-8"))[1].strip()
        except OSError:
            return i18n.current().t("glue.no_conventions")

    # ── working with other machines (nothing to do when the wiki lives on this one only) ──
    def begin(self) -> str:
        """Before changing the wiki. Returns why it must wait, or an empty string."""
        if not self.store.enabled:
            return ""
        try:
            blocked = self.store.acquire()
            if blocked:
                return blocked
            self.store.pull()
            if self.repo.exists() and self.store.ahead():
                self.store.publish()
        except Conflict:
            self.store.release()
            return "another machine is publishing"
        except StoreError as exc:
            self.store.release()
            return str(exc)
        if self.repo.exists():
            self.locale = i18n.use_for(self.repo.dir, self.config.get("MEMEX_LANG"))
        return ""

    def publish(self) -> None:
        """After a change has landed on `main`. Without a common store there is nobody to tell."""
        if not self.store.enabled:
            return
        try:
            self.store.publish()
        except StoreError:
            self.store.discard()
            raise

    def end(self) -> None:
        """Once the work is finished."""
        if self.store.enabled:
            try:
                for problem in self.store.push_logs():
                    notify(self.config, "memex: a decision log was changed", problem)
            except StoreError as exc:
                eprint(f"memex: {exc}")
            self.store.release()
        if self.config.get("MEMEX_COLLECT").strip() and self.repo.exists():
            from .collect import share

            for line in share(self.config, self.repo.dir):
                eprint(f"memex: {line}")

    # ── syncing with the vault ────────────────────────────────────────────
    def sync_in(self) -> list[str]:
        """Brings back the human edits made in Obsidian and commits them."""
        if not self.repo.is_clean():
            self.repo.reset_main_checkout()
        changed = self.vault.import_changes()
        if self.vault.blocked:
            stamp = self.config.state_dir / "vault-told.json"
            if time.time() - (read_json(stamp, {}) or {}).get("at", 0) > 6 * 3600:
                write_json(stamp, {"at": time.time()})
                notify(self.config, "memex: the vault is not believed", (
                    f"{self.vault.blocked}. Nothing is deleted from the wiki, and the vault is left alone. "
                    "`memex server vault restore` puts the pages back, `memex server vault confirm` deletes them."))
            eprint(f"memex: {self.vault.blocked}; the vault is left alone (memex server vault restore | confirm).")
        if changed:
            self.keep_marks(self.repo.dir, changed)
            index.write(self.repo.dir, load_wiki(self.repo.dir))
            shown = ", ".join(changed[:5]) + ("…" if len(changed) > 5 else "")
            self.repo.commit_all(self.repo.dir, f"human: edits from Obsidian ({shown})", "human")
            self.publish()                     # if it fails, the edits are still in the vault: taken again next time
        self.vault.keep()
        return changed

    def sync_out(self) -> None:
        self.vault.export()

    # ── ledger, journal, operations log ───────────────────────────────────
    def ledger_ids(self, root: Optional[Path] = None) -> set[str]:
        ids = set()
        try:
            with open((root or self.repo.dir) / ".memex" / "ledger.jsonl", encoding="utf-8") as handle:
                for line in handle:
                    try:
                        ids.add(json.loads(line)["id"])
                    except (ValueError, KeyError):
                        continue
        except OSError:
            pass
        return ids

    def _ledger(self, root: Path, seg: Segment, outcome: Outcome) -> None:
        append_line(root / ".memex" / "ledger.jsonl", json.dumps({
            "id": seg.id, "file": seg.path.name if seg.path else "", "device": seg.device, "source": seg.source,
            "started": iso(seg.started), "processed": iso(), "status": outcome.status, "folder": outcome.folder,
            "pages": outcome.pages,
        }, ensure_ascii=False))

    def _journal(self, root: Path, seg: Segment, outcome: Outcome, pages: dict[str, Page]) -> None:
        loc = i18n.current()
        local = seg.started.astimezone(self.tz)
        day = local.strftime("%Y-%m-%d")
        path = root / loc.journal / local.strftime("%Y") / f"{day}.md"
        if not path.exists():
            title = loc.t("journal.title", day=day)
            atomic_write(path, frontmatter.dump({"type": loc.type("journal"), loc.k_title: title}, f"# {title}\n\n"))
        untrusted = self.config.untrusted(seg.device)
        if untrusted and outcome.status != "integrated":
            # Nothing of it was checked: neither its title, nor its summary, nor the name it gives to its project.
            append_line(path, loc.t(
                "journal.line", time=local.strftime("%H:%M"), where=loc.t("journal.no_project"), source=seg.source, device=untrusted,
                text=loc.t("journal.held" if outcome.status == "held" else "journal.unchecked", device=untrusted),
            ) + f" `{seg.id}`")
            return
        where = ("" if untrusted else seg.project_name) or outcome.folder.split("/")[-1] or loc.t("journal.no_project")
        if outcome.folder and f"{outcome.folder}/{outcome.folder.split('/')[-1]}.md" in pages:
            where = wikilink(f"{outcome.folder}/{outcome.folder.split('/')[-1]}.md", outcome.folder.split("/")[-1])
        text = " ".join((outcome.detail or seg.title or loc.t("journal.untitled")).split())
        line = loc.t(
            "journal.line", time=local.strftime("%H:%M"), where=where, source=seg.source, device=untrusted or seg.device, text=text,
        )
        if outcome.pages:
            links = ", ".join(wikilink(p, pages[p].title if p in pages else "") for p in outcome.pages[:6])
            line += f" → {links}"
        append_line(path, line + f" `{seg.id}`")

    def _log(self, root: Path, role: str, title: str, lines: list[str]) -> None:
        stamp = now().astimezone(self.tz).strftime("%Y-%m-%d %H:%M")
        entry = f"\n## [{stamp}] {role} | {' '.join(title.split())}\n" + "".join(f"- {line}\n" for line in lines)
        with open(root / "log.md", "a", encoding="utf-8") as handle:
            handle.write(entry)

    def marks(self, root: Path, base: str, path: str) -> set[str]:
        """The untrusted machines that fed this page, as of `base`."""
        return page_marks(self.repo.show(base, path, cwd=root) or "")

    def _moved(self, root: Path, base: str, paths: list[str]) -> tuple:
        """The marked pages that lost text in this change: what they held may now be in another one."""
        found = []
        for relative in paths:
            old = self.repo.show(base, relative, cwd=root) or ""
            try:
                new = (root / relative).read_text(encoding="utf-8")
            except OSError:
                new = ""
            if page_marks(old) and lost_lines(old, new):
                found.append(relative)
        return tuple(found)

    def keep_marks(self, root: Path, paths: list[str], base: str = "HEAD") -> None:
        """Whoever rewrote the header, a mark does not go away."""
        for relative in paths:
            target = root / relative
            if not relative.endswith(".md") or not target.is_file():
                continue
            try:
                text = target.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            marks = self.marks(root, base, relative) | page_marks(text)
            if not marks:
                continue
            wanted = without_marks(text)
            if not frontmatter.split(wanted)[0]:
                wanted = frontmatter.dump({i18n.K_UNTRUSTED: sorted(marks)}, frontmatter.split(wanted)[1])
            else:
                wanted = frontmatter.set_keys(wanted, {i18n.K_UNTRUSTED: sorted(marks)})
            if wanted != text:
                atomic_write(target, wanted)

    def _stamp_pages(
        self, root: Path, paths: list[str], source_id: str = "", untrusted: str = "", spread: tuple = (), base: str = "HEAD",
    ) -> None:
        """Provenance kept by the code: every page touched gets the source and the date.

        The mark of an untrusted machine never goes away by itself, and follows the text: an action that
        touches several pages (`spread`) may have moved it from any of them to any other.
        """
        loc = i18n.current()
        today = now().astimezone(self.tz).strftime("%Y-%m-%d")
        carried: set[str] = set()
        for relative in spread:
            carried |= self.marks(root, base, relative)
        for relative in paths:
            target = root / relative
            try:
                page = parse_page(relative, target.read_text(encoding="utf-8"))
            except OSError:
                continue
            updates: dict[str, Any] = {}
            if source_id:
                sources = [s for s in frontmatter.as_list(page.meta.get(i18n.K_SOURCES)) if s != source_id]
                updates[i18n.K_SOURCES] = (sources + [source_id])[-SOURCES_KEPT:]
            updates[loc.k_updated] = today
            text = target.read_text(encoding="utf-8")
            marks = self.marks(root, base, relative) | carried | ({untrusted} if untrusted else set())
            if marks or page_marks(text):
                text = without_marks(text)        # an agent may have written the key itself, or twice
                updates[i18n.K_UNTRUSTED] = sorted(marks)
            stamped = frontmatter.set_keys(text, updates)
            if stamped != text:
                atomic_write(target, stamped)

    # ── tying a session to a folder ───────────────────────────────────────
    def _projects(self, root: Path) -> dict:
        data = read_json(root / ".memex" / "projects.json", {}) or {}
        return data if isinstance(data, dict) else {}

    def folder_for(self, root: Path, seg: Segment) -> tuple[str, bool]:
        """(folder, new). An empty string if the session is not tied to any project."""
        if not seg.project:
            return "", False
        mapping = self._projects(root)
        for key in (seg.project_remote, seg.project):
            if key and key in mapping and (root / mapping[key]).is_dir():
                return mapping[key], False
        wanted = seg.project_name or seg.project
        name = safe_filename(
            wanted if any(c.isupper() for c in wanted) else wanted.replace("-", " ").replace("_", " ").capitalize()
        )
        # A folder with the same name may already exist: created by hand, moved by the curator,
        # or opened as a topic before the project had a repository.
        loc = i18n.current()
        for top in (loc.projects, loc.topics):
            if (root / top).is_dir():
                for existing in sorted((root / top).iterdir()):
                    if existing.is_dir() and existing.name.lower() == name.lower():
                        return f"{top}/{existing.name}", False
        return f"{loc.projects}/{name}", True

    def _remember_project(self, root: Path, seg: Segment, folder: str) -> None:
        loc = i18n.current()
        if not seg.project or folder.split("/")[0] not in (loc.projects, loc.topics) or not (root / folder).is_dir():
            return
        mapping = self._projects(root)
        untrusted = self.config.untrusted(seg.device)
        for key in (seg.project_remote, seg.project):
            if not key:
                continue
            # What an untrusted machine says of its projects may name a new folder, never take the place of another project.
            if untrusted and (key in mapping or slugify(key.rstrip("/").split("/")[-1]) != slugify(folder.split("/")[-1])):
                continue
            mapping[key] = folder
        write_json(root / ".memex" / "projects.json", mapping)

    # ── extraction ────────────────────────────────────────────────────────
    def meta_block(self, seg: Segment) -> str:
        loc = i18n.current()
        local = seg.started.astimezone(self.tz)
        rows = [
            loc.t("meta.date", value=local.strftime("%Y-%m-%d %H:%M")),
            loc.t("meta.source", source=seg.source, device=seg.device),
            loc.t("meta.project", name=seg.project_name, remote=seg.project_remote or loc.t("meta.no_remote"))
            if seg.project else loc.t("meta.no_project"),
            loc.t("meta.cwd", value=seg.cwd) if seg.cwd else "",
            loc.t("meta.branch", value=seg.branch) if seg.branch else "",
            loc.t("meta.title", value=seg.title) if seg.title else "",
            loc.t("meta.files", value=", ".join(seg.files[:15])) if seg.files else "",
        ]
        return "\n".join(row for row in rows if row)

    def extract(self, seg: Segment) -> dict:
        cache = self.config.extracts / f"{seg.id}.json"
        cached = read_json(cache, None)
        if isinstance(cached, dict) and isinstance(cached.get("items"), list):
            return cached
        prompt = self.prompt("extract", meta=self.meta_block(seg), transcript=seg.transcript())
        reply = parse_json_reply(self.agent.run("extract", prompt, self.config.work, f"{seg.id}", role="extract").text)
        items = []
        for raw in reply.get("items") if isinstance(reply.get("items"), list) else []:
            if not isinstance(raw, dict):
                continue
            kind, title = str(raw.get("kind", "")).strip(), str(raw.get("title", "")).strip()
            content = str(raw.get("content", "")).strip()
            if kind not in ITEM_KINDS or not title or not content:
                continue
            items.append({
                "kind": kind, "title": title[:160], "content": content[:3000],
                "reason": str(raw.get("reason", "")).strip()[:1500],
                "entities": [str(e)[:60] for e in raw.get("entities", []) if isinstance(e, (str, int))][:6]
                if isinstance(raw.get("entities"), list) else [],
                "explicit": bool(raw.get("explicit")),
            })
        result = {
            "summary": str(reply.get("summary", "")).strip()[:400],
            "topic": str(reply.get("topic", "")).strip()[:80],
            "items": items[:12],
        }
        write_json(cache, result)
        return result

    # ── integration ───────────────────────────────────────────────────────
    def _where(self, folder: str, new: bool, extracted: dict) -> str:
        loc = i18n.current()
        if folder and new:
            return loc.t("where.new", folder=folder, name=folder.split("/")[-1])
        if folder:
            return loc.t("where.known", folder=folder, name=folder.split("/")[-1])
        hint = loc.t("where.hint", topic=extracted.get("topic")) if extracted.get("topic") else ""
        return loc.t("where.none", hint=hint, topics=loc.topics)

    def integrate(self, seg: Segment, extracted: dict) -> tuple[Outcome, Optional[Verdict]]:
        # Fixed name: runs are serial, and some harnesses create one state folder per directory.
        name = "ingest"
        feedback = ""
        max_chars = self.config.int("MEMEX_MAX_PAGE_CHARS")
        living_chars = self.config.int("MEMEX_LIVING_PAGE_CHARS")
        for attempt in (1, 2):
            path = self.repo.new_worktree(name)
            base = self.repo.head("HEAD", cwd=path)
            folder, new = self.folder_for(path, seg)
            prompt = self.prompt(
                "integrate",
                conventions=self.conventions(path), meta=self.meta_block(seg),
                folder=self._where(folder, new, extracted),
                items=json.dumps(extracted["items"], ensure_ascii=False, indent=2),
                # Flagged a little before the limit: the page is then tightened instead of extended.
                index=index.compact(load_wiki(path), long_page=int(max_chars * 0.8), long_living=int(living_chars * 0.8)),
                max_chars=str(max_chars), living_chars=str(living_chars),
            )
            if feedback:
                prompt += i18n.current().t("retry.archivist", feedback=feedback)
            try:
                self.agent.run("edit", prompt, path, f"{seg.id}-t{attempt}", role="integrate")
            except AgentError as exc:
                self.repo.drop_worktree(name)
                return Outcome(seg.id, "failed", seg.title, detail=str(exc)[:300], agent=True), None
            result = read_json(path / RESULT_FILE, {}) or {}
            (path / RESULT_FILE).unlink(missing_ok=True)
            today = seg.started.astimezone(self.tz).strftime("%Y-%m-%d")
            verdict = validate(self.repo, path, base, "archivist", today, max_chars, living_page_chars=living_chars)
            # A living page left longer and over its limit: one more attempt, then it is taken as it is
            # (the curator will condense it), since a session must not be lost over the length of a page.
            if verdict.ok and not (verdict.retry and attempt == 1):
                verdict.warnings += verdict.retry
                break
            feedback = verdict.feedback()
            self.repo.drop_worktree(name)
            if attempt == 2:
                detail = "rejected by the guardrails: " + "; ".join(verdict.errors)[:300]
                return Outcome(seg.id, "failed", seg.title, detail=detail), verdict
        summary = extracted.get("summary") or seg.title
        if not verdict.changed:
            self.repo.drop_worktree(name)
            if not result:
                # Neither a page nor a report: the agent did no work. Filing the session as
                # "nothing to record" would lose it.
                detail = "the agent produced nothing: neither a page nor a report"
                return Outcome(seg.id, "failed", seg.title, detail=detail, agent=True), verdict
            return Outcome(seg.id, "nothing", seg.title, detail=summary), verdict
        chosen = folder or self._folder_of_result(result, verdict.touched)
        outcome = Outcome(seg.id, "integrated", seg.title, chosen, sorted(verdict.touched), summary)
        untrusted = self.config.untrusted(seg.device)
        allowed, why = True, summary
        if untrusted:
            from .guard import check

            allowed, why = check(self, path, base, seg, untrusted, sorted(verdict.touched), summary)
        if allowed:
            self._stamp_pages(path, verdict.touched, seg.id, untrusted, base=base, spread=self._moved(path, base, verdict.touched))
        outcome.entry = self.decisions.open(
            "archivist" if allowed else "guard", "record" if allowed else "hold", seg.title or seg.id, why,
            segment=seg.id, device=untrusted or seg.device, pages=sorted(verdict.touched),
        )
        if not allowed:
            from .review import Reviews

            self.repo.commit_all(path, f"archivist: {seg.title or seg.id}\n\nsource: {seg.id}", "archivist")
            review_id = Reviews(self).hold(path, name, seg, untrusted, sorted(verdict.touched), why)
            outcome.status, outcome.pages, outcome.folder = "held", [], ""
            outcome.detail = i18n.current().t("journal.held", device=untrusted)
            outcome.commit = review_id
            self.repo.drop_worktree(name)
            return outcome, verdict
        self._remember_project(path, seg, chosen)
        self._finish(path, seg, outcome, role="archivist")
        try:
            outcome.commit = self.repo.commit_all(path, f"archivist: {seg.title or seg.id}\n\nsource: {seg.id}", "archivist") or ""
            self.repo.land(name)
        except LandConflict as exc:
            self.repo.drop_worktree(name)
            self.decisions.close(outcome.entry, "not done: the wiki changed meanwhile")
            return Outcome(seg.id, "failed", seg.title, detail=f"merge conflict: {exc}"[:300]), verdict
        self.repo.drop_worktree(name)
        return outcome, verdict

    @staticmethod
    def _folder_of_result(result: dict, touched: list[str]) -> str:
        loc = i18n.current()
        claimed = str(result.get("folder") or "").strip().strip("/")
        if claimed.split("/")[0] in (loc.projects, loc.topics) and claimed.count("/") == 1:
            return claimed
        for path in touched:
            parts = path.split("/")
            if parts[0] in (loc.projects, loc.topics) and len(parts) >= 3:
                return "/".join(parts[:2])
        return ""

    def _finish(self, root: Path, seg: Segment, outcome: Outcome, role: str) -> None:
        """Bookkeeping for a processed segment: journal, ledger, index, operations log."""
        pages = load_wiki(root)
        self._journal(root, seg, outcome, pages)
        self._ledger(root, seg, outcome)
        if outcome.pages:
            self._log(
                root, i18n.current().roles[role], seg.title or seg.id,
                [wikilink(p, pages[p].title if p in pages else "") for p in outcome.pages],
            )
        index.write(root, load_wiki(root))

    def _record_only(self, seg: Segment, outcome: Outcome) -> None:
        """A segment with nothing to record: one line in the journal, committed straight to the main repository."""
        if not outcome.entry:
            outcome.entry = self.decisions.open(
                "archivist", "silent", seg.title or seg.id, outcome.detail, segment=seg.id,
                device=self.config.untrusted(seg.device) or seg.device,
            )
        self._finish(self.repo.dir, seg, outcome, role="archivist")
        self.repo.commit_all(self.repo.dir, f"journal: {seg.title or seg.id} ({outcome.status})", "memex")

    # ── one segment ───────────────────────────────────────────────────────
    def process(self, seg: Segment) -> Outcome:
        short = seg.user_chars < self.config.int("MEMEX_MIN_USER_CHARS") and seg.source != "note"
        if short:
            loc = i18n.current()
            detail = loc.t("journal.short", title=seg.title or loc.t("journal.no_title"))
            outcome = Outcome(seg.id, "short", seg.title, detail=detail)
            self._record_only(seg, outcome)
            return outcome
        try:
            extracted = self.extract(seg)
        except AgentError as exc:
            return Outcome(seg.id, "failed", seg.title, detail=f"extraction: {exc}"[:300], agent=True)
        if not extracted["items"]:
            outcome = Outcome(seg.id, "nothing", seg.title, detail=extracted.get("summary") or seg.title)
            self._record_only(seg, outcome)
            return outcome
        outcome, _verdict = self.integrate(seg, extracted)
        if outcome.status in ("nothing", "held"):
            self._record_only(seg, outcome)
        return outcome

    def _decided(self, seg: Segment, outcome: Outcome) -> None:
        """The outcome of a segment in the decision log, once it is really in the wiki."""
        if outcome.entry:
            extra = {}
            if outcome.status == "held":
                extra["command"] = f"memex server review approve --id {outcome.commit}"
            elif outcome.commit:
                extra = {"commit": outcome.commit, "undo": f"memex server undo {outcome.commit[:12]}"}
            said = {"held": "waits for you", "nothing": "nothing to record", "short": "too short to be read", "failed": "failed"}
            self.decisions.close(outcome.entry, said.get(outcome.status, "integrated"), **extra)
            outcome.entry = 0
        if outcome.status == "quarantined":
            self.decisions.record(
                "archivist", "quarantine", seg.title or seg.id, outcome.detail, "quarantined", segment=seg.id,
                device=self.config.untrusted(seg.device) or seg.device,
            )

    def _archive(self, seg: Segment, quarantine: bool = False) -> None:
        if not seg.path:
            return
        target = (
            (self.config.quarantine / seg.device / seg.path.name) if quarantine
            else archive_path(self.config, seg.device, seg.path.name)
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(seg.path, target)

    def pending(self) -> list[Path]:
        found = []
        if self.config.inbox.is_dir():
            for path in self.config.inbox.glob("*/*.md"):
                if not path.name.startswith("."):
                    found.append(path)
        # The machines that are not trusted come last: they choose their dates, not their turn.
        return sorted(found, key=lambda p: (bool(self.config.untrusted(p.parent.name)), p.name))

    # ── a full run ────────────────────────────────────────────────────────
    def run(self) -> int:
        """Processes everything that is waiting. Loops again as long as new segments arrive during the run."""
        code, started, failed = 0, time.time(), set()
        self._down = False
        try:
            with file_lock(self.lock_path):
                blocked = self.begin()
                if blocked:
                    eprint(f"memex: {blocked}; nothing done, nothing lost.")
                    return 0
                try:
                    return self._rounds(started, failed)
                finally:
                    self.end()
        except LockBusy:
            eprint("memex: a run is already in progress.")
        return code

    def _rounds(self, started: float, failed: set) -> int:
        code, conflicts = 0, 0
        for _round in range(50):
            try:
                code |= self._run(started, failed)
            except Conflict:
                # Another machine published meanwhile: start again from its version.
                conflicts += 1
                eprint("memex: another machine published first; this run starts again from its version.")
                if conflicts > 5:
                    return code
                try:
                    self.store.pull()
                except StoreError as exc:
                    eprint(f"memex: {exc}")
                    return 1
                continue
            except (StoreError, LogError) as exc:
                eprint(f"memex: {exc}; the run stops, nothing is lost.")
                if isinstance(exc, LogError):
                    notify(self.config, "memex: the decision log cannot be written", f"{exc}\nNothing is decided until it can.")
                return 1
            if self._down:
                break
            waiting = [p for p in self.pending() if p.name not in failed]
            if not waiting or time.time() - started > self.config.int("MEMEX_RUN_BUDGET_S"):
                break
        return code

    def _run(self, started: float, failed: set) -> int:
        config = self.config
        self.init()
        self.repo.cleanup_stale()
        self._sweep_local_sources()
        self._collect()
        human = self.sync_in()
        if self.store.enabled:
            self.publish()                 # the very first version, from the machine that creates the wiki
            self.store.exchange_segments(self.ledger_ids())
        failures = read_json(self.failures_path, {}) or {}
        done = self.ledger_ids()
        outcomes: list[Outcome] = []
        budget, batch = config.int("MEMEX_RUN_BUDGET_S"), config.int("MEMEX_BATCH_MAX")
        left_over = strangers = 0
        for path in self.pending():
            if path.name in failed:
                continue
            if len(outcomes) >= batch or time.time() - started > budget:
                left_over += 1
                continue
            if self.config.untrusted(path.parent.name):
                if strangers >= config.int("MEMEX_UNTRUSTED_BATCH"):
                    failed.add(path.name)        # for this run only: the next one takes them
                    left_over += 1
                    continue
                strangers += 1
            try:
                seg = segment_mod.load(path)
            except (ValueError, OSError) as exc:
                target = config.quarantine / path.parent.name / path.name
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(path, target)
                detail = f"unreadable segment: {exc}"[:200]
                outcomes.append(Outcome(path.stem, "quarantined", path.name, detail=detail))
                continue
            # The device is that of the inbox where the gate filed the file, never what the header says.
            seg.device = segment_mod.safe_token(path.parent.name, "unknown")
            if seg.id in done:
                self._archive(seg)
                continue
            try:
                outcome = self.process(seg)
            except LogError:
                # Nobody is to blame but the log: no failure is counted, and nothing more is decided.
                self.repo.cleanup_stale()
                if not self.repo.is_clean():
                    self.repo.reset_main_checkout()
                raise
            except Exception as exc:  # one segment must never block the ones after it
                self.repo.cleanup_stale()
                if not self.repo.is_clean():
                    self.repo.reset_main_checkout()
                outcome = Outcome(seg.id, "failed", seg.title, detail=f"internal error: {exc}"[:300])
            if outcome.status == "failed" and outcome.agent:
                healthy, why = self.agent.healthy(config.work)
                if not healthy:
                    # The agent no longer answers at all: this segment is not to blame. No failure is
                    # counted and the run stops, otherwise the whole queue would end up in quarantine.
                    outcome.status, outcome.detail = "unavailable", (why or outcome.detail)[:300]
                    outcomes.append(outcome)
                    self._down = True
                    break
            if outcome.status != "failed":
                try:
                    self.publish()
                except StoreError:
                    if outcome.entry:
                        self.decisions.close(outcome.entry, "not published: done again later")
                    self._report(outcomes, "", human, 0)
                    raise
            if outcome.status == "failed":
                failed.add(path.name)
                entry = failures.get(seg.id) or {"count": 0}
                entry = {"count": entry["count"] + 1, "error": outcome.detail, "date": iso()}
                failures[seg.id] = entry
                if entry["count"] >= config.int("MEMEX_MAX_RETRIES"):
                    self._archive(seg, quarantine=True)
                    failures.pop(seg.id, None)
                    outcome.status = "quarantined"
            else:
                failures.pop(seg.id, None)
                self._archive(seg)
                done.add(seg.id)
            self._decided(seg, outcome)
            write_json(self.failures_path, failures)
            outcomes.append(outcome)
            self.sync_out()
        weaver = ""
        newly_down = False
        if self._down:
            left_over = len(self.pending())
            newly_down = not self.down_path.exists()
            if newly_down:
                write_json(self.down_path, {"since": iso(), "error": outcomes[-1].detail})
        elif any(o.status in ("integrated", "nothing", "failed", "quarantined") for o in outcomes):
            self.down_path.unlink(missing_ok=True)
        if not self._down and (any(o.status == "integrated" for o in outcomes) or human):
            try:
                weaver = self.run_weaver()
            except (StoreError, LogError):
                weaver = "not published, postponed"
                marker = self.config.state_dir / "weaver.json"
                write_json(marker, {**(read_json(marker, {}) or {}), "digest": ""})     # the same leads are tried again
            except Exception as exc:
                self.repo.cleanup_stale()
                weaver = f"internal error ({str(exc)[:120]})"
        self.sync_out()
        self._report(outcomes, weaver, human, left_over, newly_down)
        return 1 if any(o.status in ("failed", "quarantined", "unavailable") for o in outcomes) else 0

    def _sweep_local_sources(self) -> None:
        """Sessions held on the server itself (Hermes over a messaging app) come in through the same gate."""
        if not self.config.is_local_server or not self.config.list("MEMEX_SOURCES"):
            return
        from .ship import ship
        from .sweep import Sweeper

        try:
            Sweeper(self.config).run()
            ship(self.config)
        except Exception as exc:  # local capture must never block archiving
            eprint(f"memex: local sweep failed ({exc})")

    def _collect(self) -> None:
        """The sessions of the machines that are not trusted: fetched from here, they cannot come by themselves."""
        if not self.config.get("MEMEX_COLLECT").strip():
            return
        from .collect import collect

        for line in collect(self.config):
            eprint(f"memex: {line}")

    def _report(
        self, outcomes: list[Outcome], weaver: str, human: list[str], left_over: int, newly_down: bool = False,
    ) -> None:
        integrated = [o for o in outcomes if o.status == "integrated"]
        failed = [o for o in outcomes if o.status in ("failed", "quarantined")]
        quiet = [o for o in outcomes if o.status in ("nothing", "short")]
        held = [o for o in outcomes if o.status == "held"]
        lines = []
        for outcome in integrated:
            where = outcome.folder.split("/")[-1] if outcome.folder else "wiki"
            lines.append(f"• {where}: {outcome.detail} ({len(outcome.pages)} page(s))")
        if weaver:
            lines.append(f"• weaver: {weaver}")
        if human:
            lines.append(f"• {len(human)} edit(s) made in Obsidian picked up")
        if quiet:
            lines.append(f"• {len(quiet)} session(s) with nothing to record (journal only)")
        for outcome in held:
            lines.append(f"⚠ held, waits for your answer: {outcome.title or outcome.segment} — memex server review show --id {outcome.commit}")
        for outcome in failed:
            label = "quarantined" if outcome.status == "quarantined" else "failed, will retry on the next run"
            lines.append(f"⚠ {outcome.title or outcome.segment}: {label} — {outcome.detail}")
        for outcome in outcomes:
            if outcome.status == "unavailable":
                lines.append(
                    f'⚠ agent "{self.agent.name}" unavailable, run stopped, nothing lost — {outcome.detail}'
                )
        if left_over:
            lines.append(f"… {left_over} segment(s) left to process")
        if not lines:
            return
        for line in lines:
            eprint(line)
        level = self.config.get("MEMEX_NOTIFY_LEVEL").strip().lower()
        wanted = (
            level == "always"
            or (level == "changes" and (integrated or failed or weaver))
            or (level == "failures" and failed)
            or (level != "never" and held)         # something suspicious is never only a line in a log
            or (level != "never" and newly_down)   # only once per outage, not on every run
        )
        if wanted:
            subject = f"memex: {len(integrated)} session(s) integrated" + (f", {len(failed)} failed" if failed else "")
            if newly_down:
                subject += ", agent unavailable"
            notify(self.config, subject, "\n".join(lines))

    # ── weaver ────────────────────────────────────────────────────────────
    def run_weaver(self, force: bool = False) -> str:
        config = self.config
        if not config.bool("MEMEX_WEAVER") and not force:
            return ""
        report = lint_wiki(config, self.repo.dir)
        if report.stats.get("pages", 0) < config.int("MEMEX_WEAVER_MIN_PAGES") and not force:
            return ""
        marker = config.state_dir / "weaver.json"
        state = read_json(marker, {}) or {}
        # A candidate that was already dismissed is offered again only if it gains a folder: otherwise
        # the same ones would come back on every run and take the place of the next ones.
        dismissed = state.get("dismissed") if isinstance(state.get("dismissed"), dict) else {}
        candidates = [
            c for c in report.concepts
            if len(c["folders"]) > int((dismissed.get(slugify(c["entity"])) or {}).get("folders", 0))
        ][:WEAVER_CONCEPTS]
        work = {
            "unlinked_mentions": report.unlinked[:40],
            "concept_candidates": candidates,
            "broken_links": report.broken[:20],
        }
        if not any(work.values()):
            return ""
        digest = sha256_text(json.dumps(work, sort_keys=True, ensure_ascii=False))
        if state.get("digest") == digest and not force:
            return ""  # same leads as on the last run: no point in asking again
        state = {"digest": digest, "date": iso(), "dismissed": dismissed}
        write_json(marker, state)
        name, feedback = "weaver", ""
        for attempt in (1, 2):
            path = self.repo.new_worktree(name)
            base = self.repo.head("HEAD", cwd=path)
            prompt = self.prompt(
                "weave", conventions=self.conventions(path),
                report=json.dumps(work, ensure_ascii=False, indent=2), index=index.compact(load_wiki(path)),
            )
            if feedback:
                prompt += i18n.current().t("retry.weaver", feedback=feedback)
            try:
                self.agent.run("edit", prompt, path, f"weaver-t{attempt}", role="weave")
            except AgentError as exc:
                self.repo.drop_worktree(name)
                return f"failed ({str(exc)[:120]})"
            (path / RESULT_FILE).unlink(missing_ok=True)
            today = now().astimezone(self.tz).strftime("%Y-%m-%d")
            verdict = validate(self.repo, path, base, "weaver", today, config.int("MEMEX_MAX_PAGE_CHARS"))
            if verdict.ok:
                break
            feedback = verdict.feedback()
            self.repo.drop_worktree(name)
            if attempt == 2:
                return "rejected by the guardrails"
        # The run went through: a candidate still without a page was dismissed knowingly.
        after = lint_wiki(config, path)
        still = {slugify(c["entity"]) for c in after.concepts}
        for candidate in candidates:
            key = slugify(candidate["entity"])
            if key in still:
                dismissed[key] = {"entity": candidate["entity"], "folders": len(candidate["folders"]), "date": iso()}
            else:
                dismissed.pop(key, None)
        write_json(marker, {**state, "dismissed": dismissed})
        if not verdict.changed:
            self.repo.drop_worktree(name)
            return ""
        loc = i18n.current()
        concepts = [p for p in verdict.touched if p.startswith(f"{loc.concepts}/")]
        self.keep_marks(path, [p for p in verdict.touched if p not in concepts], base)
        for concept in concepts:
            # A concept page is written from the pages it links to: their marks are its own.
            self._stamp_pages(path, [concept], spread=tuple(set(self._linked(path, concept)) | set(verdict.touched)), base=base)
        pages = load_wiki(path)
        self._log(
            path, loc.roles["weaver"], loc.t("log.linked", count=len(verdict.touched)),
            [wikilink(p, pages[p].title if p in pages else "") for p in sorted(verdict.touched)[:30]],
        )
        index.write(path, load_wiki(path))
        entry = self.decisions.open(
            "weaver", "record", f"{len(verdict.touched)} page(s) linked", "links and concept pages", pages=sorted(verdict.touched),
        )
        try:
            commit = self.repo.commit_all(path, f"weaver: {len(verdict.touched)} page(s) linked", "weaver")
            self.repo.land(name)
            self.publish()
        except LandConflict:
            self.repo.drop_worktree(name)
            self.decisions.close(entry, "not done: the wiki changed meanwhile")
            return "merge conflict, postponed"
        except StoreError:
            self.decisions.close(entry, "not published: done again later")
            raise
        finally:
            self.repo.drop_worktree(name)
        self.decisions.close(entry, "linked", commit=commit or "", undo=f"memex server undo {(commit or '')[:12]}")
        created = [p for p in verdict.added if p.startswith(f"{loc.concepts}/")]
        return f"{len(verdict.touched)} page(s) linked" + (f", {len(created)} concept(s) created" if created else "")

    def _linked(self, root: Path, relative: str) -> list[str]:
        pages = load_wiki(root)
        if relative not in pages:
            return []
        resolve = LinkIndex(list(pages)).resolve
        return [target for target in (resolve(t) for t, _label in links(pages[relative].body)) if target]

    # ── status ────────────────────────────────────────────────────────────
    def status(self) -> dict[str, Any]:
        report = lint_wiki(self.config, self.repo.dir) if self.repo.exists() else None
        failures = read_json(self.failures_path, {}) or {}
        # Also where earlier versions kept them, until the first run that moves them.
        found = {p.stem: p for p in (self.config.state_dir / "reviews").glob("*.json")}
        found.update({p.stem: p for p in (self.repo.dir / ".memex" / "reviews").glob("*.json")})
        reviews = [r for r in (read_json(found[name], {}) for name in sorted(found)) if r and r.get("status") == "pending"]
        return {
            "wiki": lint_summary(report) if report else "not initialised",
            "pending": len(self.pending()),
            "processed": len(self.ledger_ids()) if self.repo.exists() else 0,
            "failures": failures,
            "quarantined": len(list(self.config.quarantine.glob("*/*.md"))) if self.config.quarantine.is_dir() else 0,
            "pending_review": [r.get("id") for r in reviews],
            "links_due": (read_json(self.repo.dir / ".memex" / "curator.json", {}) or {}).get("links_due", []),
            "agent": self.agent.name,
            "agent_unavailable": read_json(self.down_path, None) or "no",
            "sandbox": self.agent.sandbox_state(),
            "vault": str(self.config.vault_dir) if self.config.vault_dir else "(disabled)",
            "common_store": (
                f"{self.config.get('MEMEX_STORE')}, version {self.store.state().get('generation', 0)}" if self.store.enabled else "(none)"
            ),
        }


def prune_extracts(config: Config, keep_days: int = 90) -> None:
    limit = time.time() - keep_days * 86400
    for path in config.extracts.glob("*.json") if config.extracts.is_dir() else []:
        try:
            if path.stat().st_mtime < limit:
                path.unlink()
        except OSError:
            continue


__all__ = ["Server", "Outcome", "shutil"]
