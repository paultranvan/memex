"""`memex server eval`: what the prompts really give, with the agent this machine is set up with.

The tests replace the agent with a script: they say that the code holds, not that a prompt is
followed. Here each scenario is a small wiki and a session (or a wiki alone, for the curator); the
real agent works on a throw-away copy, and the result is checked by rules that need no model: a
page that must not grow, a sentence that must be gone, a record that must not be created.

Nothing of the real wiki is read or written: the server lives in a folder of its own for the time
of the run, without vault, store, collection or notification. What it costs is what the agent
costs: one extraction and one integration for each session of each scenario.

A scenario is a folder of `scenarios/<language>/`:

    scenario.json   title, role (archivist or curator), projects, session(s), checks
    wiki/           the pages the wiki starts with
    *.md            the sessions: turns under `## User` and `## Assistant`
"""
from __future__ import annotations

import json
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

from . import frontmatter, i18n, index, segment
from .agent import AgentError
from .config import Config
from .lint import lint_wiki
from .pages import load_wiki, parse_page
from .util import CommandError, parse_ts, read_json, write_json

SCENARIOS = Path(__file__).resolve().parent / "scenarios"
# What must not follow the eval out of the real configuration: other machines, the vault, the person's phone.
ALONE = {
    "MEMEX_VAULT_DIR": "", "MEMEX_STORE": "", "MEMEX_COLLECT": "", "MEMEX_UNTRUSTED": "", "MEMEX_GUARD_CMD": "",
    "MEMEX_NOTIFY_CMD": "", "MEMEX_REVIEWER": "0", "MEMEX_SERVER_SSH": "local", "MEMEX_DEVICE": "eval",
}


class ScenarioError(ValueError):
    pass


def available(lang: str) -> list[str]:
    folder = SCENARIOS / lang
    return sorted(p.name for p in folder.iterdir() if (p / "scenario.json").is_file()) if folder.is_dir() else []


def _flat(text: str) -> str:
    return " ".join(text.lower().split())


def _wanted(text: str, wanted: Any) -> list[str]:
    """The entries of `wanted` that `text` does not hold. An entry that is a list holds alternatives."""
    flat = _flat(text)
    return [
        " | ".join(options) for options in ([w] if isinstance(w, str) else list(w) for w in wanted)
        if not any(_flat(option) in flat for option in options)
    ]


def _section_items(body: str, heading: str) -> int:
    """How many list entries the section `heading` holds."""
    count, inside = 0, False
    for line in body.split("\n"):
        if line.startswith("#"):
            inside = _flat(line.lstrip("# ")) == _flat(heading)
        elif inside and re.match(r"^[-*] ", line):
            count += 1
    return count


class Run:
    """One scenario, once: the throw-away server, what the agent did there, and the checks."""

    def __init__(self, config: Config, lang: str, name: str, home: Path):
        self.folder = SCENARIOS / lang / name
        self.spec = read_json(self.folder / "scenario.json", None)
        if not isinstance(self.spec, dict):
            raise ScenarioError(f"no such scenario: {lang}/{name}")
        self.name, self.lang, self.home = name, lang, home
        values = {**config.values(), **ALONE, "MEMEX_LANG": lang, "MEMEX_HOME": str(home / "server"),
                  "MEMEX_DATA_DIR": str(home / "host")}
        self.config = Config(values, config.path)
        self.outcomes: list = []
        self.items: list[dict] = []
        self.actions: list[dict] = []
        self.attempts = 0
        self.seconds = 0.0
        self.error = ""

    # ── the work ──────────────────────────────────────────────────────────
    def run(self) -> None:
        from .pipeline import Server

        i18n.use(self.lang)
        server = self.server = Server(self.config)
        server.init()
        repo = server.repo
        wiki = self.folder / "wiki"
        if wiki.is_dir():
            shutil.copytree(wiki, repo.dir, dirs_exist_ok=True)
        if isinstance(self.spec.get("projects"), dict):
            write_json(repo.dir / ".memex" / "projects.json", self.spec["projects"])
        index.write(repo.dir, load_wiki(repo.dir))
        repo.commit_all(repo.dir, "the wiki the scenario starts with", "memex")
        self.seed = repo.head("main")
        started = time.time()
        try:
            if self.spec.get("role") == "curator":
                self._curate()
            else:
                for number, session in enumerate(self.spec.get("sessions") or [], start=1):
                    self._session(number, session)
        except (AgentError, CommandError) as exc:
            self.error = str(exc)[:300]
        self.seconds = time.time() - started

    def _session(self, number: int, session: dict) -> None:
        server = self.server
        started = parse_ts(session.get("date"))
        if started is None:
            raise ScenarioError(f"{self.name}: session {number} has no date")
        body = (self.folder / str(session.get("file"))).read_text(encoding="utf-8")
        header = {
            "format": segment.FORMAT, "source": session.get("source", "claude-code"), "device": "eval",
            "session": f"{self.name}-{number}", "seq": 1, "started": session["date"], "ended": session["date"],
            "project": session.get("project", ""), "project_name": session.get("project_name", session.get("project", "")),
            "project_remote": session.get("remote", ""), "cwd": session.get("cwd", ""), "title": session.get("title", ""),
            "files": session.get("files", []),
        }
        path = self.config.inbox / f"{self.name}-{number}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(frontmatter.dump({k: v for k, v in header.items() if v not in ("", [])}, body), encoding="utf-8")
        seg = segment.load(path)
        outcome = server.process(seg)
        server._decided(seg, outcome)
        self.outcomes.append(outcome)
        extracted = read_json(self.config.extracts / f"{seg.id}.json", {}) or {}
        self.items += [item for item in extracted.get("items", []) if isinstance(item, dict)]
        self.attempts += len(list((self.config.logs / "agent").glob(f"*-edit-{seg.id}-t*.log")))
        if outcome.status == "failed":
            self.error = outcome.detail

    def _curate(self) -> None:
        from .review import Reviews

        server, loc = self.server, i18n.current()
        reviews = Reviews(server)
        path = server.repo.new_worktree("eval")
        try:
            self.actions, _questions = reviews.diagnose(
                path, load_wiki(path), lint_wiki(self.config, server.repo.dir), loc.t("glue.first_pass"),
                loc.t("glue.none"), "eval",
            )
            server.repo.git("reset", "--quiet", "--hard", "HEAD", cwd=path)
            for action in self.actions:
                if action["kind"] == "retire":
                    # What the code would answer: an empty string when it can write the retirement.
                    action["refused"] = Reviews.retire(path, action)
                    server.repo.git("reset", "--quiet", "--hard", "HEAD", cwd=path)
        finally:
            server.repo.drop_worktree("eval")

    # ── reading the result ────────────────────────────────────────────────
    def text(self, path: str, rev: str = "main") -> Optional[str]:
        try:
            return self.server.repo.git_raw("show", f"{rev}:{path}")
        except CommandError:
            return None

    def changes(self) -> dict[str, str]:
        """{page: A, M or D} since the wiki the scenario started with, the pages memex keeps by itself left out."""
        loc = i18n.current()
        out = self.server.repo.git("diff", "--name-status", f"{self.seed}..main", "--", *loc.content_dirs)
        return {line.split("\t", 1)[1]: line[0] for line in out.splitlines() if "\t" in line}

    def diff(self) -> str:
        loc = i18n.current()
        return self.server.repo.git_raw("diff", f"{self.seed}..main", "--", *loc.content_dirs)

    def check(self, rule: dict) -> tuple[str, bool, str]:
        """(what is expected, whether it holds, what was found)."""
        if "outcome" in rule:
            found = ", ".join(o.status for o in self.outcomes) or "no session"
            return f"the session is {rule['outcome']}", all(o.status == rule["outcome"] for o in self.outcomes), found
        if "items" in rule:
            kind = rule["items"]
            count = sum(1 for item in self.items if item.get("kind") == kind)
            return self._between(f"`{kind}` items extracted", count, rule)
        if "new_pages" in rule:
            prefix = rule["new_pages"].rstrip("/") + "/"
            new = sorted(p for p, how in self.changes().items() if how == "A" and p.startswith(prefix))
            what, ok, found = self._between(f"new pages under {prefix}", len(new), rule)
            return what, ok, found + (": " + ", ".join(Path(p).name for p in new) if new else "")
        if "anywhere" in rule:
            pages = load_wiki(self.server.repo.dir)
            whole = "\n".join(page.body for path, page in pages.items() if path.split("/")[0] in i18n.current().content_dirs)
            missing = _wanted(whole, rule["anywhere"])
            return "the wiki still says " + self._quoted(rule["anywhere"]), not missing, self._missing(missing)
        if "action" in rule:
            return self._action(rule)
        if "page" in rule:
            return self._page(rule)
        raise ScenarioError(f"{self.name}: a check that says nothing: {rule}")

    @staticmethod
    def _quoted(wanted: Any) -> str:
        return ", ".join("“" + (w if isinstance(w, str) else " | ".join(w)) + "”" for w in wanted)

    @staticmethod
    def _missing(missing: list[str]) -> str:
        return "missing: " + ", ".join("“" + m + "”" for m in missing) if missing else "found"

    @staticmethod
    def _between(what: str, count: int, rule: dict) -> tuple[str, bool, str]:
        low, high = rule.get("min", 0), rule.get("max")
        bounds = f"{low} to {high}" if high is not None and low else f"{high} at most" if high is not None else f"{low} at least"
        return f"{what}: {bounds}", count >= low and (high is None or count <= high), str(count)

    def _action(self, rule: dict) -> tuple[str, bool, str]:
        kind = rule["action"]
        found = [a for a in self.actions if a["kind"] == kind]
        for key in ("to", "replaced_by"):
            if key in rule:
                found = [a for a in found if str(a.get(key, "")).removesuffix(".md") == str(rule[key]).removesuffix(".md")]
        if "on" in rule:
            found = [a for a in found if rule["on"] in a["pages"]]
        if rule.get("accepted"):
            found = [a for a in found if not a.get("refused")]
        low, high = rule.get("min", 1), rule.get("max")
        what = ("no " if high == 0 else "") + f"`{kind}` proposed" + (f" on {Path(rule['on']).name}" if "on" in rule else "")
        what += f", becoming {rule['to']}" if "to" in rule else ""
        what += ", that the code can write" if rule.get("accepted") else ""
        ok = len(found) >= low and (high is None or len(found) <= high)

        def said(actions: list[dict]) -> str:
            return "; ".join(
                f"{a['kind']} {', '.join(Path(p).name for p in a['pages'])}" + (f" ({a['refused']})" if a.get("refused") else "")
                for a in actions
            )

        # A check that holds shows what answers it; one that fails shows everything the curator proposed.
        return what, ok, (said(found) or "none") if ok else (said(self.actions) or "no action")

    def _page(self, rule: dict) -> tuple[str, bool, str]:
        path = rule["page"]
        name = Path(path).name
        after, before = self.text(path), self.text(path, self.seed)
        if after is None:
            return f"{name} is there", False, "no such page"
        head, body = frontmatter.parse(after)
        loc = i18n.current()
        if "lacks" in rule:
            still = [w for w in rule["lacks"] if _flat(w) in _flat(body)]
            return f"{name} no longer says " + self._quoted(rule["lacks"]), not still, (
                "still there: " + self._quoted(still) if still else "gone")
        if "has" in rule:
            missing = _wanted(body, rule["has"])
            return f"{name} says " + self._quoted(rule["has"]), not missing, self._missing(missing)
        # A page is measured as the guardrails measure it: its text, without the header that memex also writes to.
        size = len(parse_page(path, after).body)
        if "max_chars" in rule:
            return f"{name} holds {rule['max_chars']:,} characters at most", size <= rule["max_chars"], f"{size:,}"
        if "grows_by_at_most" in rule:
            was = len(parse_page(path, before).body) if before else 0
            return (f"{name} grows by {rule['grows_by_at_most']:,} characters at most", size - was <= rule["grows_by_at_most"],
                    f"{was:,} → {size:,}")
        if "status" in rule:
            status = str(head.get(loc.k_status) or "")
            return f"{name} is {rule['status']}", status == loc.status(rule["status"]), status or "no status"
        if rule.get("body_unchanged"):
            same = before is not None and frontmatter.split(before)[1] == frontmatter.split(after)[1]
            return f"the text of {name} is untouched", same, "untouched" if same else "changed"
        if "section" in rule:
            count = _section_items(body, rule["section"])
            return self._between(f"entries under “{rule['section']}” in {name}", count, rule)
        raise ScenarioError(f"{self.name}: a check on a page that says nothing: {rule}")

    def result(self) -> dict:
        checks = []
        if self.error:
            checks.append({"expected": "the agent does its work", "ok": False, "found": self.error})
        else:
            for rule in self.spec.get("checks") or []:
                expected, ok, found = self.check(rule)
                checks.append({"expected": expected, "ok": bool(ok), "found": found})
        changes = self.changes() if not self.error else {}
        kinds: dict[str, int] = {}
        for item in self.items:
            kinds[item.get("kind", "?")] = kinds.get(item.get("kind", "?"), 0) + 1
        return {
            "scenario": self.name, "title": str(self.spec.get("title", "")), "role": self.spec.get("role", "archivist"),
            "checks": checks,
            "items": kinds, "actions": [a["kind"] for a in self.actions],
            "pages": {"new": sum(1 for h in changes.values() if h == "A"), "changed": sum(1 for h in changes.values() if h == "M")},
            "attempts": self.attempts, "seconds": round(self.seconds),
        }

    def keep(self, target: Path) -> None:
        """What a person needs to see why a check failed: what was extracted, what changed, what the agent was told."""
        target.mkdir(parents=True, exist_ok=True)
        write_json(target / "result.json", self.result())
        write_json(target / "items.json", self.items)
        write_json(target / "actions.json", self.actions)
        try:
            (target / "changes.diff").write_text(self.diff(), encoding="utf-8")
        except CommandError:
            pass
        logs = self.config.logs / "agent"
        if logs.is_dir():
            shutil.copytree(logs, target / "agent", dirs_exist_ok=True)
        shutil.copytree(self.server.repo.dir, target / "wiki", dirs_exist_ok=True, ignore=shutil.ignore_patterns(".git"))


def run(
    config: Config, lang: str, names: list[str], runs: int = 1, keep: Optional[Path] = None, say=None,
    root: Optional[Path] = None,
) -> list[dict]:
    """Every scenario `runs` times. One result per scenario and per run."""
    results = []
    # Not under /tmp: the sandbox of an agent hides it.
    cache = root or Path.home() / ".cache" / "memex"
    cache.mkdir(parents=True, exist_ok=True)
    before = i18n.current().lang
    try:
        for name in names:
            for number in range(1, runs + 1):
                if say:
                    say(f"{name}" + (f" ({number} of {runs})" if runs > 1 else "") + " …")
                with tempfile.TemporaryDirectory(prefix="eval-", dir=cache) as home:
                    one = Run(config, lang, name, Path(home))
                    one.run()
                    result = one.result()
                    result["run"] = number
                    results.append(result)
                    if keep:
                        one.keep(keep / (name if runs == 1 else f"{name}-{number}"))
    finally:
        i18n.use(before)
    return results


def report(results: list[dict], agent: str, lang: str, runs: int) -> str:
    lines = [f"memex eval — agent: {agent}, wiki in `{lang}`, {runs} run(s) of each scenario", ""]
    by_name: dict[str, list[dict]] = {}
    for result in results:
        by_name.setdefault(result["scenario"], []).append(result)
    passed = 0
    for name, group in by_name.items():
        lines.append(f"{name} — {group[0]['title']}")
        whole = True
        for position, check in enumerate(group[0]["checks"]):
            same = [g["checks"][position] for g in group if position < len(g["checks"]) and g["checks"][position]["expected"] == check["expected"]]
            good = sum(1 for c in same if c["ok"])
            ok = good == len(group)
            whole = whole and ok
            count = f" {good}/{len(group)}" if len(group) > 1 else ""
            found = "; ".join(dict.fromkeys(c["found"] for c in same if not c["ok"])) if not ok else same[0]["found"]
            lines.append(f"  {'✓' if ok else '✗'}{count} {check['expected']} — {found}")
        for g in group:
            items = ", ".join(f"{count} {kind}" for kind, count in sorted(g["items"].items())) or "none"
            what = f"actions: {', '.join(g['actions']) or 'none'}" if g["role"] == "curator" else (
                f"items: {items} · pages: {g['pages']['new']} new, {g['pages']['changed']} changed · "
                f"{g['attempts']} integration attempt(s)")
            lines.append(f"    {what} · {g['seconds']} s")
        passed += whole
        lines.append("")
    total = sum(len(r["checks"]) for r in results)
    good = sum(1 for r in results for c in r["checks"] if c["ok"])
    lines.append(f"{passed} of {len(by_name)} scenario(s) hold ({good} of {total} checks).")
    return "\n".join(lines)


def ok(results: list[dict]) -> bool:
    return all(check["ok"] for result in results for check in result["checks"])


__all__ = ["available", "run", "report", "ok", "Run", "ScenarioError", "SCENARIOS"]
