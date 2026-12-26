"""The curator: it proposes, you approve, and only then does the wiki change.

It tightens the pages (duplicates, stale content, pages over their limit) and
checks the links: a limited number of folders on each run, the ones due for a
check first (never checked, or changed since), then the ones checked longest
ago, so that every folder comes round. A due folder that the limit leaves out
is remembered, comes first on the next run, and you are warned. Each folder is
a call of its own: asked along with the rest, the model judged the links from
the summaries without opening the pages.

Each action is a commit on a review branch. Approving an action means carrying
its commit over to `main`; rejecting it records it in the list of refusals, so
that it is not proposed again.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Optional

from . import frontmatter, i18n, index, reviewview
from .agent import AgentError, parse_json_reply
from .decisions import DecisionLog
from .lint import lint_wiki
from .merge import merge_page
from .notify import notify
from .pages import LinkIndex, content_pages, folder_of, is_decision_path, iter_files, load_wiki, parse_page
from .pipeline import RESULT_FILE, Server
from .reviewer import APPLY, Reviewer
from .store import StoreError
from .util import (
    CommandError, LockBusy, append_line, atomic_write, eprint, file_lock, iso, now, parse_ts, read_json, sha256_text,
    write_json,
)
from .validate import validate
from .wikirepo import LandConflict

ACTION_KINDS = {"merge", "condense", "fix", "delete", "move", "link", "retire"}
DIAGNOSIS_KINDS = ACTION_KINDS - {"link"}  # a `link` action only comes out of the link check
RETIRED = ("superseded", "abandoned")      # what a `retire` action may turn an active decision record into
LINK_NEIGHBOURS = 12  # pages listed for each folder whose links are checked
HELD, SESSION = "held", "session"
REVIEW_ID = re.compile(r"^[A-Za-z0-9-]{1,80}$")
PENDING, DONE, REJECTED, EXPIRED = "pending", "applied", "rejected", "expired"


def _names(folders: list[str], most: int = 8) -> str:
    extra = len(folders) - most
    return ", ".join(folders[:most]) + (f" and {extra} more" if extra > 0 else "")


class Reviews:
    def __init__(self, server: Server):
        self.server = server
        self.config = server.config
        self.repo = server.repo
        # In the wiki's own repository, so that every machine that works on the wiki sees the same reviews.
        self.dir = self.repo.dir / ".memex" / "reviews"
        self.marker = self.repo.dir / ".memex" / "curator.json"
        self.log: DecisionLog = server.decisions
        self.reviewer = Reviewer(server)

    # ── storage ───────────────────────────────────────────────────────────
    def _path(self, review_id: str) -> Path:
        return self.dir / f"{review_id}.json"

    def outdated(self) -> bool:
        old = self.config.state_dir
        return (old / "curator.json").exists() or any((old / "reviews").glob("*.json"))

    def migrate(self) -> None:
        """Earlier versions kept the reviews beside the repository."""
        old_dir, old_marker = self.config.state_dir / "reviews", self.config.state_dir / "curator.json"
        sources = sorted(old_dir.glob("*.json")) if old_dir.is_dir() else []
        for source in sources:
            if not self._path(source.stem).exists():
                write_json(self._path(source.stem), read_json(source, {}))
        if old_marker.exists() and not self.marker.exists():
            write_json(self.marker, read_json(old_marker, {}) or {})
        if sources or old_marker.exists():
            self.repo.commit_all(self.repo.dir, "curator: state moved into the wiki repository", "memex")
            self.server.publish()
            for source in [*sources, old_marker]:         # only once the copy is safe
                source.unlink(missing_ok=True)

    def _save(self, review: dict, message: str) -> None:
        write_json(self._path(review["id"]), review)
        self.repo.commit_all(self.repo.dir, message, "curator")

    def all(self) -> list[dict]:
        found = {p.stem: p for p in (self.config.state_dir / "reviews").glob("*.json")}      # not moved yet
        found.update({p.stem: p for p in self.dir.glob("*.json")})
        return [r for r in (read_json(found[name], None) for name in sorted(found)) if isinstance(r, dict)]

    def pending(self) -> Optional[dict]:
        """The curator's waiting review. The held sessions are answered one by one, and block nothing."""
        for review in reversed(self.all()):
            if review.get("status") == PENDING and review.get("kind") != HELD:
                return review
        return None

    def held(self) -> list[dict]:
        return [r for r in self.all() if r.get("status") == PENDING and r.get("kind") == HELD]

    def hold(self, path: Path, name: str, seg, device: str, pages: list[str], why: str) -> str:
        """What a session of an untrusted machine would change, kept on a branch until the person answers."""
        review_id = f"held-{now().strftime('%Y%m%d-%H%M%S')}-{sha256_text(seg.id)[:6]}"
        branch = f"memex/review-{review_id}"
        commit = self.repo.head("HEAD", cwd=path)
        self.repo.git("branch", "--force", branch, commit)
        write_json(self._path(review_id), {
            "id": review_id, "kind": HELD, "created": iso(), "base": self.repo.head("main"), "branch": branch, "status": PENDING,
            "device": device, "segment": seg.id, "questions": [], "links": [], "warnings": [],
            "actions": [{
                "n": 1, "kind": SESSION, "title": f"session of {device}: {seg.title or seg.id}"[:200], "pages": pages,
                "reason": why[:600], "instruction": "", "commit": commit, "status": PENDING, "summary": "",
                "modified": pages, "deleted": [],
            }],
        })
        return review_id

    def get(self, review_id: str = "") -> Optional[dict]:
        if not review_id:
            return self.pending()
        if not REVIEW_ID.match(review_id):
            return None
        return next((r for r in self.all() if r.get("id") == review_id), None)

    def refused(self, root: Path) -> list[dict]:
        items = []
        try:
            with open(root / ".memex" / "refusals.jsonl", encoding="utf-8") as handle:
                for line in handle:
                    try:
                        items.append(json.loads(line))
                    except ValueError:
                        continue
        except OSError:
            pass
        return items[-60:]

    @staticmethod
    def _action(raw, kind: str) -> Optional[dict]:
        """A proposed action, cut to size. None if it is unusable or touches a decision record."""
        if not isinstance(raw, dict) or not raw.get("title"):
            return None
        pages = [str(p) for p in raw.get("pages", []) if isinstance(p, str)] if isinstance(raw.get("pages"), list) else []
        if kind == "retire":
            # One record, and what it becomes: the code writes it, no instruction is followed.
            if len(pages) != 1 or not is_decision_path(pages[0]) or raw.get("status") not in RETIRED:
                return None
            return {
                "kind": kind, "title": str(raw["title"])[:200], "pages": pages, "reason": str(raw.get("reason", ""))[:600],
                "instruction": "", "to": raw["status"], "replaced_by": str(raw.get("replaced_by") or "")[:300],
            }
        if any(is_decision_path(p) for p in pages):
            return None
        return {
            "kind": kind, "title": str(raw["title"])[:200], "pages": pages[:10],
            "reason": str(raw.get("reason", ""))[:600], "instruction": str(raw.get("instruction", ""))[:1500],
        }

    @staticmethod
    def retire(root: Path, action: dict) -> str:
        """Marks an active decision record replaced or dropped: its header changes, never its text.

        Done by the code, from three fields of the proposal. Returns why nothing was done, or nothing.
        """
        loc = i18n.current()
        relative = action["pages"][0]
        try:
            text = (root / relative).read_text(encoding="utf-8")
        except OSError:
            return "no such decision record"
        record = parse_page(relative, text)
        if index.p_status(record) != loc.status("active"):
            return "this record is not active any more"
        updates = {loc.k_status: loc.status(action["to"])}
        if action["to"] == "superseded":
            other = LinkIndex(list(iter_files(root))).resolve(action.get("replaced_by") or "")
            if not other or other == relative or not is_decision_path(other):
                return "what replaces it is not a decision record of the wiki"
            newer = parse_page(other, (root / other).read_text(encoding="utf-8"))
            if index.p_status(newer) != loc.status("active"):
                return "the record said to replace it is not active itself"
            if str(newer.meta.get(i18n.K_DATE) or "") < str(record.meta.get(i18n.K_DATE) or ""):
                return "the record said to replace it is older"
            updates[loc.k_superseded_by] = f"[[{other[:-3]}]]"
        atomic_write(root / relative, frontmatter.set_keys(text, updates))
        return ""

    @staticmethod
    def folders(pages: dict) -> list[str]:
        """The project and topic folders: the units of the link check."""
        loc = i18n.current()
        return index.folders(pages, loc.projects) + index.folders(pages, loc.topics)

    def links_due(self, pages: dict, changed: list[str], checked: dict, waiting: list[str]) -> set[str]:
        """The folders due for a link check: never checked, changed since the last run, or left waiting by it."""
        touched = {folder_of(path) for path in changed} | set(waiting)
        return {folder for folder in self.folders(pages) if folder in touched or folder not in checked}

    def link_folders(
        self, pages: dict, due: set[str], checked: dict, waiting: list[str], skip: frozenset = frozenset(),
    ) -> tuple[list[str], list[str]]:
        """The folders whose links are checked on this run, and the due ones that the limit leaves out.

        First the folders a previous run left waiting, then the other due ones, then the ones checked longest ago.
        `skip`: the folders this review already reworks. Their links are checked once the pages have settled.
        """
        ranked = sorted(
            (folder for folder in self.folders(pages) if folder not in skip),
            key=lambda folder: (folder not in due, folder not in waiting, str(checked.get(folder, "")), folder.lower()),
        )
        limit = max(self.config.int("MEMEX_CURATOR_LINK_FOLDERS"), 0)
        return ranked[:limit], [folder for folder in ranked[limit:] if folder in due] if limit else []

    def sizes(self, root: Path, paths: list[str], only_over: bool = False) -> str:
        """One line per page: its size and its limit. `only_over`: the living pages still over theirs."""
        loc, config = i18n.current(), self.config
        pages = content_pages(load_wiki(root))
        living = index.living_pages(pages)
        lines = []
        for path in paths:
            limit = config.int("MEMEX_LIVING_PAGE_CHARS" if path in living else "MEMEX_MAX_PAGE_CHARS")
            if path not in pages:
                if not only_over:
                    lines.append(loc.t("size.new", path=path, limit=limit))
            elif not only_over or (path in living and len(pages[path].body) > limit):
                lines.append(loc.t("size.page", path=path, count=len(pages[path].body), limit=limit))
        return "\n".join(lines)

    # ── curator run ───────────────────────────────────────────────────────
    def diagnose(self, path: Path, wiki: dict, report, changed: str, refused: str, label: str) -> tuple[list, list]:
        """What the curator proposes for the wiki at `path`: (actions, questions). Nothing is changed."""
        server, max_actions = self.server, self.config.int("MEMEX_CURATOR_MAX_ACTIONS")
        prompt = server.prompt(
            "curate-diagnose", conventions=server.conventions(path),
            report=json.dumps(
                {"problems": report.problems[:40], "orphans": report.orphans[:30], "stats": report.stats},
                ensure_ascii=False, indent=2,
            ),
            changed=changed, index=index.compact(wiki), refused=refused, max_actions=str(max_actions),
        )
        plan = parse_json_reply(server.agent.run("read", prompt, path, label, role="diagnose").text)
        actions = []
        for raw in plan.get("actions") if isinstance(plan.get("actions"), list) else []:
            kind = str(raw.get("kind")) if isinstance(raw, dict) else ""
            action = self._action(raw, kind) if kind in DIAGNOSIS_KINDS else None
            if action:
                actions.append(action)
        questions = [
            {"title": str(q.get("title", ""))[:200], "detail": str(q.get("detail", ""))[:800]}
            for q in (plan.get("questions") if isinstance(plan.get("questions"), list) else [])
            if isinstance(q, dict) and q.get("title")
        ][:5]
        return actions[:max_actions], questions

    def run(self, force: bool = False) -> int:
        try:
            with file_lock(self.server.lock_path, wait=True):
                blocked = self.server.begin()
                if blocked:
                    eprint(f"memex: {blocked}; the curator does not run.")
                    return 0
                try:
                    return self._run(force)
                except StoreError as exc:
                    eprint(f"memex: {exc}; the curator starts again next time.")
                    return 1
                finally:
                    self.server.end()
        except LockBusy:
            return 0

    def _run(self, force: bool) -> int:
        server, repo, config = self.server, self.repo, self.config
        server.init()
        self.migrate()
        server.sync_in()
        self.expire()
        waiting_review = self.pending()
        if waiting_review:
            eprint("memex: a review is already waiting for your answer; no new run.")
            self.remind(waiting_review, blocked=True)
            return 0
        head = repo.head("main")
        marker = self.marker
        state = read_json(marker, {}) or {}
        last = state.get("head", "")
        checked = state.get("links_checked") if isinstance(state.get("links_checked"), dict) else {}
        waiting = [str(f) for f in state.get("links_due")] if isinstance(state.get("links_due"), list) else []
        loc = i18n.current()
        report = lint_wiki(config, repo.dir)
        changed, known = "", False
        if last:
            try:
                changed = repo.git("diff", "--name-only", f"{last}..{head}", "--", *loc.content_dirs)
                known = True
            except CommandError:
                changed = ""
        changed_paths = changed.splitlines()
        due = self.links_due(load_wiki(repo.dir), changed_paths, checked, waiting)
        # An unchanged wiki gets no new diagnosis, but the folders still due for a link check get theirs.
        # The commits that only hold bookkeeping (this state, the reviews) do not count as a change.
        diagnose = force or not known or bool(changed_paths)
        limit = max(config.int("MEMEX_CURATOR_LINK_FOLDERS"), 0)
        if not diagnose and not (due and limit):
            eprint("memex: the wiki has not changed since the curator's last run.")
            return 0
        changed = "\n".join(f"- {line}" for line in changed_paths[:80]) or loc.t("glue.first_pass")
        def listed(refusals: list[dict]) -> str:
            return "\n".join(
                f"- {r.get('kind')} · {r.get('title')} · {', '.join(r.get('pages', []))}" for r in refusals
            ) or loc.t("glue.none")

        refusals = self.refused(repo.dir)
        refused = listed([r for r in refusals if r.get("kind") != "link"])
        refused_links = listed([r for r in refusals if r.get("kind") == "link"])
        review_id = now().strftime("%Y%m%d-%H%M")
        name = f"review-{review_id}"
        path = repo.new_worktree(name)
        max_actions = config.int("MEMEX_CURATOR_MAX_ACTIONS")
        wiki = load_wiki(path)

        def clean() -> None:      # a read-only agent may still have left files behind
            repo.git("reset", "--quiet", "--hard", "HEAD", cwd=path)
            repo.git("clean", "-fdq", cwd=path)

        actions, questions = [], []
        if diagnose:
            try:
                actions, questions = self.diagnose(path, wiki, report, changed, refused, f"curate-diag-{review_id}")
            except AgentError as exc:
                repo.drop_worktree(name)
                eprint(f"memex: the curator's diagnosis failed ({exc})")
                return 1
            clean()
        # ── the link check: one folder per call, so that its pages get read ──
        busy = frozenset(folder_of(p) for action in actions for p in action["pages"])
        selected, left_out = self.link_folders(wiki, due, checked, waiting, busy)
        if not diagnose:          # an unchanged wiki: a folder already checked has nothing new to show
            selected = [folder for folder in selected if folder in due]
        findings = []
        for number, folder in enumerate(selected, start=1):
            neighbours = index.related(wiki, folder)[:LINK_NEIGHBOURS]
            broken = [b for b in report.broken if folder_of(b["page"]) == folder][:10]
            prompt = server.prompt(
                "curate-links", conventions=server.conventions(path), folder=folder,
                neighbours="\n".join(
                    f"- {p.path}" + (f" — {p.summary}" if p.summary else "") for p in neighbours
                ) or loc.t("glue.none"),
                broken="\n".join(f"- {b['page']} → {b['target']}" for b in broken) or loc.t("glue.none"),
                index=index.compact(wiki), refused=refused_links,
            )
            try:
                reply = server.agent.run("read", prompt, path, f"curate-links-{review_id}-f{number}", role="links")
                found = parse_json_reply(reply.text)
            except AgentError:
                continue          # not checked: the folder comes back on the next run
            finally:
                clean()
            # Only a folder the curator reports on counts as checked: the code records what was said, no more.
            finding = " ".join(str(found.get("finding") or "").split())[:400]
            if not finding:
                continue
            findings.append({"folder": folder, "finding": finding})
            action = self._action(found.get("action"), "link")
            if action:
                actions.append(action)
        reported = {item["folder"] for item in findings}
        failed = [folder for folder in selected if folder not in reported]
        warnings = []
        if left_out:
            warnings.append(
                f"{len(left_out)} folder(s) due for a link check had to wait, over the limit of {limit} per run: "
                f"{_names(left_out)}. They come first on the next run. If this keeps happening, raise "
                "MEMEX_CURATOR_LINK_FOLDERS."
            )
        if failed:
            warnings.append(
                f"{len(failed)} folder(s) could not have their links checked, the agent failed or reported nothing: "
                f"{_names(failed)}. They are tried again on the next run."
            )
        today = now().astimezone(server.tz).strftime("%Y-%m-%d")
        applied = []
        for number, action in enumerate(actions, start=1):
            base = repo.head("HEAD", cwd=path)
            entry = {**action, "n": number, "commit": "", "status": "failed", "summary": ""}
            try:
                still_long, skipped = "", ""
                for attempt in (1, 2):
                    if action["kind"] == "retire":          # no model here: the code changes the header itself
                        skipped = self.retire(path, action)
                        result = {"summary": skipped or f"Marked {action['to']}; the text of the record is unchanged."}
                        verdict = validate(repo, path, base, "curator", today, config.int("MEMEX_MAX_PAGE_CHARS"), status_only=True)
                        break
                    apply_prompt = server.prompt(
                        "curate-apply", conventions=server.conventions(path),
                        action=json.dumps(action, ensure_ascii=False, indent=2),
                        sizes=self.sizes(path, action["pages"]) or loc.t("glue.none"),
                    )
                    if still_long:
                        apply_prompt += loc.t("retry.curator", feedback=still_long)
                    label = f"curate-{review_id}-a{number}" + ("" if attempt == 1 else f"-t{attempt}")
                    server.agent.run("edit", apply_prompt, path, label, role="apply")
                    result = read_json(path / RESULT_FILE, {}) or {}
                    (path / RESULT_FILE).unlink(missing_ok=True)
                    verdict = validate(
                        repo, path, base, "curator", today, config.int("MEMEX_MAX_PAGE_CHARS"),
                        links_only=action["kind"] == "link",
                    )
                    # A model does not count characters: a condensed page still over its limit gets one more pass.
                    still_long = (
                        self.sizes(path, verdict.touched, only_over=True)
                        if verdict.ok and action["kind"] == "condense" else ""
                    )
                    if not still_long:
                        break
                if verdict.ok and verdict.changed:
                    server._stamp_pages(
                        path, verdict.touched, spread=tuple(verdict.touched + verdict.deleted), base=base,
                    )
                    commit = repo.commit_all(path, f"curator: {action['title']}", "curator")
                    entry.update({
                        "commit": commit or "", "status": PENDING, "summary": str(result.get("summary", ""))[:300],
                        "modified": sorted(verdict.touched), "deleted": sorted(verdict.deleted),
                    })
                else:
                    entry["summary"] = "; ".join(verdict.errors)[:300] or skipped or "no change needed"
            except AgentError as exc:
                entry["summary"] = str(exc)[:300]
            if entry["status"] != PENDING:
                repo.git("reset", "--quiet", "--hard", base, cwd=path)
                repo.git("clean", "-fdq", cwd=path)
            applied.append(entry)
        repo.drop_worktree(name, keep_branch=True)
        stamp = iso()
        known = set(self.folders(wiki))
        checked = {folder: date for folder, date in checked.items() if folder in known}
        checked.update({item["folder"]: stamp for item in findings})
        write_json(marker, {
            "head": head, "date": stamp, "links_checked": checked, "links_due": sorted(due - reported, key=str.lower),
        })
        repo.commit_all(repo.dir, f"curator: state of run {review_id}", "curator")
        proposals = [a for a in applied if a["status"] == PENDING]
        if not proposals:
            repo.git("branch", "-D", f"memex/{name}", check=False)
        if not proposals and not questions and not warnings:
            eprint("memex: the curator has nothing to propose.")
            return 0
        review = {
            "id": review_id, "created": iso(), "base": head, "branch": f"memex/{name}",
            "status": PENDING if proposals else DONE, "actions": applied, "questions": questions, "links": findings,
            "warnings": warnings,
        }
        self._save(review, f"curator: review {review_id} proposed")
        summary = ""
        if self.reviewer.enabled and proposals:
            summary = self._settle(review)
        server.publish()
        server.sync_out()
        left = [a for a in review["actions"] if a.get("status") == PENDING]
        subject = f"memex: {len(left)} action(s) need your answer" if summary else \
            f"memex: the curator proposes {len(proposals)} action(s)"
        if summary and not left:
            subject = f"memex: {summary}"
        if warnings:
            subject += f", {len(left_out) + len(failed)} folder(s) left unchecked"
        notify(config, subject, self.format(review))
        print(self.show(review))
        return 0

    # ── the reviewer ──────────────────────────────────────────────────────
    def examine(self, review: dict, save: bool = True) -> dict:
        """The reviewer's verdict on every waiting action, kept in the review. Applies nothing."""
        for action in review["actions"]:
            if action.get("status") == PENDING:
                self._judge(review, action)
        if save:
            self._save(review, f"reviewer: review {review['id']} read")
        return review

    def _judge(self, review: dict, action: dict) -> None:
        """Judged as it would land on the wiki of now, alone: the branch also holds the actions before it, which may never land."""
        name = "try-action"
        path = self.repo.new_worktree(name)
        try:
            self.repo.git("cherry-pick", "--allow-empty", "--keep-redundant-commits", action["commit"], cwd=path, author="curator")
            picked = self.repo.head("HEAD", cwd=path)
        except CommandError:
            self.repo.git("cherry-pick", "--abort", cwd=path, check=False)
            action["verdict"] = {"decision": "ask", "why": "the pages changed since, or it depends on another action", "model": False}
            return
        finally:
            self.repo.drop_worktree(name)
        verdict = self.reviewer.review({**action, "commit": picked}, f"review-{review['id']}-a{action['n']}")
        action["verdict"] = {"decision": verdict.decision, "why": verdict.why, "model": verdict.model}

    def _settle(self, review: dict) -> str:
        """Applies what the reviewer found harmless; the rest keeps waiting for the person."""
        applied = 0
        self.server.sync_in()              # what the person wrote meanwhile counts: judged and landed on the same wiki
        for action in list(review["actions"]):
            if action.get("status") != PENDING:
                continue
            self._judge(review, action)
            verdict = action.get("verdict") or {}
            if verdict.get("decision") == APPLY:
                self._decide(review["id"], only=[action["n"]], skip=None, reject_all=False, actor="reviewer", keep=True, into=review)
                applied += action.get("status") == DONE
            if action.get("status") == PENDING:
                self.log.record(
                    "reviewer", "hold", f"[{action['kind']}] {action['title']}", verdict.get("why", ""), "waits for you",
                    review=review["id"], number=action["n"], pages=action.get("pages", []),
                    command=f"memex server review approve --id {review['id']} --only {action['n']}",
                )
        self._save(review, f"reviewer: review {review['id']} read")
        return f"{applied} action(s) applied by the reviewer" if applied else ""

    def remind(self, review: dict, blocked: bool = False) -> None:
        """A review is announced once; it is easily missed. At most one reminder a day."""
        stamp = self.config.state_dir / "review-reminder.json"
        last = (read_json(stamp, {}) or {}).get("at", 0)
        if time.time() - last < 86400:
            return
        left = [a for a in review.get("actions", []) if a.get("status") == PENDING]
        text = f"Review {review['id']}: {len(left)} action(s) and {len(review.get('questions', []))} question(s) wait for you."
        if blocked:
            text += " The curator does nothing until you answer."
        remaining = self.time_left(review)
        if remaining is not None:
            text += (
                " Its time is up: the curator drops it on its next run." if remaining <= 0
                else " It expires in less than a day." if remaining < 86400
                else f" It expires in {int(remaining // 86400)} day(s)."
            )
        write_json(stamp, {"at": time.time()})
        notify(self.config, "memex: a review waits for your answer", text + "\n\n" + self.format(review))

    def remind_before_expiry(self) -> None:
        """On every run of the server: the curator's own reminder comes once a week, which may be days before the end."""
        window = self.config.int("MEMEX_REVIEW_REMIND_DAYS") * 86400
        review = self.pending() if window > 0 else None
        remaining = self.time_left(review) if review else None
        if remaining is not None and remaining <= window:
            self.remind(review)

    def time_left(self, review: dict) -> Optional[float]:
        """Seconds before the review may expire: the curator drops it on its first run after that."""
        created = parse_ts(review.get("created"))
        if not created:
            return None
        return created.timestamp() + self.config.int("MEMEX_REVIEW_TTL_DAYS") * 86400 - time.time()

    def format(self, review: dict) -> str:
        """The review as a notification shows it: plain text, sorted by what it asks of you."""
        return reviewview.render(review, self.stats(review), expires_in=self.time_left(review))

    def show(self, review: dict, color: Optional[bool] = None) -> str:
        """The review for a terminal: colours when it is one, wrapped to its width, with the commands to answer."""
        color = reviewview.use_color() if color is None else color
        return reviewview.render(
            review, self.stats(review), color=color, width=reviewview.terminal_width(), terminal=True,
            expires_in=self.time_left(review),
        )

    def _commit_of(self, action: dict) -> str:
        """Where the action's change can be read: on `main` once it landed, on the review branch before."""
        return action.get("landed") or action.get("commit") or ""

    def stats(self, review: dict) -> dict[int, dict]:
        """For each action, what its commit changes: page sizes against their limit, lines added and removed.

        Read from git, never from what the curator said. An action whose commit is gone shows no figures."""
        stats: dict[int, dict] = {}
        try:
            living = index.living_pages(content_pages(load_wiki(self.repo.dir)))
        except (OSError, ValueError):
            living = set()
        for action in review.get("actions", []):
            commit = self._commit_of(action)
            if action.get("status") == "failed" or not commit:
                continue
            deleted = set(action.get("deleted", []))
            paths = [p for p in action.get("modified") or action.get("pages", []) if p not in deleted]
            stat: dict = {}
            try:
                if action.get("kind") not in ("retire", "link"):     # a header, a link: the size says nothing
                    for path in paths:
                        after = self.repo.show(commit, path)
                        if after is None:
                            continue
                        before = self.repo.show(f"{commit}^", path)
                        limit = self.config.int("MEMEX_LIVING_PAGE_CHARS" if path in living else "MEMEX_MAX_PAGE_CHARS")
                        stat.setdefault("sizes", []).append((
                            path, None if before is None else len(parse_page(path, before).body),
                            len(parse_page(path, after).body), limit,
                        ))
                plus = minus = 0
                touched = paths + sorted(deleted)
                numstat = self.repo.git("diff", "--numstat", f"{commit}^", commit, "--", *touched, check=False) if touched else ""
                for line in numstat.splitlines():
                    added, removed, _ = (line.split("\t", 2) + ["", ""])[:3]
                    if added.isdigit() and removed.isdigit():
                        plus, minus = plus + int(added), minus + int(removed)
                if plus or minus:
                    stat["lines"] = (plus, minus)
            except (CommandError, OSError, ValueError):
                continue
            if stat:
                stats[action["n"]] = stat
        return stats

    def diff(self, review: dict, number: int, color: bool) -> str:
        """What one action changes, word by word. Only the pages it touches: not the index or the log."""
        action = next((a for a in review.get("actions", []) if a.get("n") == number), None)
        if not action or action.get("status") == "failed":
            return f"No action {number} in review {review['id']}."
        commit = self._commit_of(action)
        touched = list(action.get("modified") or action.get("pages", [])) + list(action.get("deleted", []))
        try:
            text = self.repo.git_raw(
                "diff", "--no-color", "--no-ext-diff", "--word-diff=porcelain", "--unified=2", f"{commit}^", commit,
                "--", *touched,
            ) if commit and touched else ""
        except CommandError:
            return f"The change of action {number} is no longer in the repository."
        if not text.strip():
            return f"Action {number} changes no page."
        return reviewview.render_diff(text, color)

    def _both(self, path: Path, commit: str) -> bool:
        """The same page changed on both sides: keeps the lines of both, when git can."""
        repo, base = self.repo, self.repo.head("HEAD", cwd=path)
        try:
            for line in repo.git("diff", "--name-status", "--no-renames", f"{commit}^", commit).splitlines():
                status, _, relative = line.partition("\t")
                theirs, old, now_here = repo.show(commit, relative), repo.show(f"{commit}^", relative) or "", repo.show(base, relative)
                if status == "D" or theirs is None:
                    raise ValueError("a page would disappear")
                if now_here is None or now_here == old:
                    text = theirs
                elif is_decision_path(relative):
                    raise ValueError("a decision record of that name exists: it is never mixed with another one")
                else:
                    text = merge_page(now_here, old, theirs)
                (path / relative).parent.mkdir(parents=True, exist_ok=True)
                (path / relative).write_text(text, encoding="utf-8")
            today = now().astimezone(self.server.tz).strftime("%Y-%m-%d")
            verdict = validate(repo, path, base, "archivist", today, self.config.int("MEMEX_MAX_PAGE_CHARS"))
            if not verdict.ok or not verdict.changed:
                raise ValueError("; ".join(verdict.errors) or "nothing left to change")
            repo.commit_all(path, repo.git("log", "-1", "--format=%B", commit), "archivist")
            return True
        except (ValueError, OSError, CommandError):
            repo.git("reset", "--quiet", "--hard", base, cwd=path)
            repo.git("clean", "-fdq", cwd=path)
            return False

    # ── approval ──────────────────────────────────────────────────────────
    def decide(
        self, review_id: str = "", only: Optional[list[int]] = None, skip: Optional[list[int]] = None,
        reject_all: bool = False,
    ) -> str:
        with file_lock(self.server.lock_path, wait=True):
            blocked = self.server.begin()
            if blocked:
                return f"Not now: {blocked}."
            try:
                self.migrate()
                return self._decide(review_id, only, skip, reject_all)
            except StoreError as exc:
                return f"Nothing done: {exc}. Try again."
            finally:
                self.server.end()

    def _decide(
        self, review_id: str, only: Optional[list[int]], skip: Optional[list[int]], reject_all: bool,
        actor: str = "you", keep: bool = False, into: Optional[dict] = None,
    ) -> str:
        """`keep`: what is not chosen keeps waiting instead of being rejected. `into`: the review to update in place."""
        server, repo = self.server, self.repo
        review = into if into is not None else self.get(review_id)
        if not review or review.get("status") != PENDING:
            return "No pending review."
        candidates = [a for a in review["actions"] if a.get("status") == PENDING]
        chosen = [] if reject_all else [
            a for a in candidates if (only is None or a["n"] in only) and not (skip and a["n"] in skip)
        ]
        refused = [] if keep else [a for a in candidates if a not in chosen]
        if into is None:
            server.sync_in()               # otherwise: judged just now, on this very version
        landed, conflicts = [], []
        # Written before anything changes: without an entry in the log, nothing happens.
        opened = {
            a["n"]: self.log.open(
                actor, "apply" if a in chosen else "reject", f"[{a['kind']}] {a['title']}",
                (a.get("verdict") or {}).get("why", "") if actor != "you" else "your answer",
                review=review["id"], number=a["n"], pages=a.get("pages", []), deleted=a.get("deleted", []),
            ) for a in chosen + refused
        }
        name = f"apply-{review['id']}"
        path = repo.new_worktree(name)
        for action in chosen:
            try:
                repo.git(
                    "cherry-pick", "--allow-empty", "--keep-redundant-commits", action["commit"], cwd=path,
                    author="curator",
                )
                action["status"], action["by"] = DONE, actor
                action["landed"] = repo.head("HEAD", cwd=path)
                landed.append(action)
            except CommandError:
                repo.git("cherry-pick", "--abort", cwd=path, check=False)
                repo.git("reset", "--quiet", "--hard", "HEAD", cwd=path)
                if action["kind"] == SESSION and self._both(path, action["commit"]):
                    action["status"], action["by"] = DONE, actor
                    action["landed"] = repo.head("HEAD", cwd=path)
                    landed.append(action)
                elif action["kind"] == SESSION:
                    conflicts.append(action)          # a session is not proposed again: it keeps waiting
                else:
                    action["status"] = "conflict"
                    conflicts.append(action)
        for action in landed:
            if action["kind"] == SESSION:
                server._stamp_pages(path, action.get("pages", []), review.get("segment", ""), review.get("device", ""), base=f"{action['landed']}^")
        for action in refused:
            action["status"] = REJECTED
            append_line(path / ".memex" / "refusals.jsonl", json.dumps({
                "date": iso(), "kind": action["kind"], "title": action["title"], "pages": action.get("pages", []),
            }, ensure_ascii=False))
        if landed:
            loc = i18n.current()
            lines = []
            for action in landed:
                lines.append(loc.t("log.action", kind=loc.kinds.get(action["kind"], action["kind"]), title=action["title"]))
                lines.extend(loc.t("log.deleted", path=p) for p in action.get("deleted", []))
            server._log(path, loc.roles["curator"], loc.t("log.review", id=review["id"], count=len(landed)), lines)
        index.write(path, load_wiki(path))
        try:
            message = f"curator: review {review['id']} ({len(landed)} applied, {len(refused)} rejected)"
            repo.commit_all(path, message, "curator")
            repo.land(name)
        except LandConflict as exc:
            repo.drop_worktree(name)
            for number in opened.values():
                self.log.close(number, f"not done: {exc}"[:200])
            return f"Merge failed: {exc}"
        repo.drop_worktree(name)
        left = [a for a in review["actions"] if a.get("status") == PENDING]
        if not left:
            review["status"] = DONE if any(a.get("status") == DONE for a in review["actions"]) else REJECTED
            review["decided"] = iso()
        self._save(review, f"curator: review {review['id']} answered")
        if not left:
            repo.git("branch", "-D", review.get("branch", ""), check=False)
        try:
            server.publish()
        except StoreError as exc:
            for number in opened.values():
                self.log.close(number, f"not done: {exc}"[:200])
            raise
        for action in chosen + refused:
            done = {DONE: "applied", REJECTED: "rejected"}.get(action["status"], "not done: the page changed in the meantime")
            extra = {"commit": action["landed"], "undo": f"memex server undo {action['landed'][:12]}"} if action.get("landed") else {}
            self.log.close(opened[action["n"]], done, **extra)
        server.sync_out()
        parts = [f"{len(landed)} action(s) applied", f"{len(refused)} rejected"]
        if conflicts:
            parts.append(f"{len(conflicts)} not done: the page changed in the meantime")
        return "Review " + review["id"] + ": " + ", ".join(parts) + "."

    def expire(self) -> None:
        limit = time.time() - self.config.int("MEMEX_REVIEW_TTL_DAYS") * 86400
        for review in self.all():
            if review.get("status") != PENDING or review.get("kind") == HELD:
                continue
            created = parse_ts(review.get("created"))
            if created and created.timestamp() < limit:
                review["status"] = EXPIRED
                self.log.record("curator", "reject", f"review {review['id']}", "no answer before it expired", "expired")
                self.repo.git("branch", "-D", review.get("branch", ""), check=False)
                self._save(review, f"curator: review {review['id']} expired")


def undo(server: Server, rev: str) -> str:
    """Takes back what one commit of an agent did to the pages; the bookkeeping keeps both."""
    repo, loc = server.repo, i18n.current()
    with file_lock(server.lock_path, wait=True):
        blocked = server.begin()
        if blocked:
            return f"Not now: {blocked}."
        try:
            server.sync_in()
            try:
                commit = repo.git("rev-parse", "--verify", "--quiet", "--end-of-options", f"{rev}^{{commit}}")
                author = repo.git("log", "-1", "--format=%an", commit)
            except CommandError:
                return f'"{rev}" is not a commit of the wiki.'
            if author not in ("archivist", "weaver", "curator"):
                return f'"{rev}" was not made by an agent ({author}): nothing done.'
            if repo.git("merge-base", commit, "main") != commit:
                return f'"{rev}" is not part of the wiki.'
            patch = repo.git_raw("diff", "--binary", "--no-renames", f"{commit}^", commit, "--", *loc.content_dirs)
            if not patch.strip():
                return f'"{rev}" changed no page.'
            title = repo.git("log", "-1", "--format=%s", commit)
            number = server.decisions.open("you", "undo", title, "asked for", commit=commit)
            name = "undo"
            path = repo.new_worktree(name)
            try:
                try:
                    repo.git_raw("apply", "--reverse", "--3way", "--index", "-", cwd=path, input=patch)
                except CommandError as exc:
                    server.decisions.close(number, "not done: the pages changed since")
                    return f"The pages changed since: undo it by hand, or with `memex server restore`. ({str(exc)[-160:]})"
                server._log(path, loc.roles["restore"], title, [loc.t("log.restored", rev=f"{commit[:12]}^")])
                index.write(path, load_wiki(path))
                repo.commit_all(path, f"undo: {title}", "memex")
                repo.land(name)
            finally:
                repo.drop_worktree(name)
            server.publish()
            server.decisions.close(number, "undone", commit=repo.head("main"))
            server.sync_out()
            return f"Undone: {title}"
        finally:
            server.end()


def restore(server: Server, relative: str, rev: str = "") -> str:
    """Brings back a deleted page (or a given version of it) from the history."""
    with file_lock(server.lock_path, wait=True):
        blocked = server.begin()
        if blocked:
            return f"Not now: {blocked}."
        try:
            return _restore(server, relative, rev)
        finally:
            server.end()


def _restore(server: Server, relative: str, rev: str) -> str:
    repo = server.repo
    server.sync_in()
    if not rev:
        deleted = repo.last_commit_touching(relative, deleted=True)
        if deleted:
            rev = f"{deleted}^"
        else:
            return f'"{relative}" was not deleted: give a version with --rev.'
    content = repo.show(rev, relative)
    if content is None:
        return f'"{relative}" not found in version {rev}.'
    name = "restore"
    path = repo.new_worktree(name)
    target = path / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    loc = i18n.current()
    server._log(path, loc.roles["restore"], relative, [loc.t("log.restored", rev=rev)])
    index.write(path, load_wiki(path))
    repo.commit_all(path, f"restore: {relative}", "memex")
    try:
        repo.land(name)
    finally:
        repo.drop_worktree(name)
    server.publish()
    server.decisions.record("you", "undo", relative, f"restored from {rev}", "done")
    server.sync_out()
    return f'"{relative}" restored.'
