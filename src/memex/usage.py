"""How the agents use the wiki, read from this machine's Claude Code and Codex transcripts.

`memex usage` stores nothing and sends nothing: it reads the transcripts and prints. Its output
holds no prompt and no command, only numbers, project folder names and wiki page paths, so that it
can be pasted on another machine to be compared.

What it measures, per session: whether the session-start hook gave it the project's page, how
many of the related pages listed then were opened, how many tool calls touched the wiki, and
which pages were read, by kind (living page, own page of a folder, decision, concept, index).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

from . import i18n
from .adapters import clean_human, is_pipeline
from .config import Config
from .util import tilde

CONTEXT_MARK = "Memory of project"
RELATED_MARK = "Related pages"
RELATED_LINE = re.compile(r"^- `([^`]+\.md)`", re.M)
SEARCH = re.compile(r"\b(?:grep|rg|ugrep|find)\b")
FACTORY_PROMPT = "You implement one GitHub issue"
KINDS = ("living", "own", "decision", "concept", "index", "other")


@dataclass
class Session:
    agent: str
    path: Path
    date: str = ""
    cwd: str = ""
    context: bool = False
    related: set[str] = field(default_factory=set)
    prompts: list[str] = field(default_factory=list)
    calls: list[str] = field(default_factory=list)
    subagent: bool = False
    pipeline: bool = False

    @property
    def kind(self) -> str:
        if self.subagent:
            return "subagent"
        if self.prompts and self.prompts[0].startswith(FACTORY_PROMPT):
            return "factory"
        return "interactive"

    @property
    def project(self) -> str:
        return Path(self.cwd.rstrip("/")).name or "-" if self.cwd else "-"


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _text_blocks(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text") or "" for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


def _see_context(session: Session, text: str) -> None:
    if CONTEXT_MARK not in text:
        return
    session.context = True
    if RELATED_MARK in text:
        session.related |= set(RELATED_LINE.findall(text.split(RELATED_MARK, 1)[1]))


def _json_lines(path: Path) -> Iterator[dict]:
    try:
        handle = open(path, encoding="utf-8", errors="replace")
    except OSError:
        return
    with handle:
        for line in handle:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict):
                yield entry


def read_claude(path: Path) -> Session:
    session = Session("claude", path, subagent="/subagents/" in path.as_posix())
    for entry in _json_lines(path):
        session.date = session.date or str(entry.get("timestamp") or "")[:10]
        session.cwd = session.cwd or str(entry.get("cwd") or "")
        kind = entry.get("type")
        if kind == "attachment":
            _see_context(session, " ".join(_strings(entry.get("attachment"))))
            continue
        message = entry.get("message") if isinstance(entry.get("message"), dict) else {}
        if kind == "user":
            origin = entry.get("origin")
            if entry.get("isMeta") or entry.get("isCompactSummary") or entry.get("toolUseResult"):
                continue
            if isinstance(origin, dict) and origin.get("kind") not in (None, "human"):
                continue
            text = clean_human(_text_blocks(message.get("content")))
            if text:
                session.pipeline = session.pipeline or (not session.prompts and is_pipeline(text))
                session.prompts.append(text)
        elif kind == "assistant":
            for block in message.get("content") or []:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    session.calls.append(" ".join(_strings(block.get("input"))))
    return session


def read_codex(path: Path) -> Session:
    session = Session("codex", path)
    legacy: list[str] = []
    for entry in _json_lines(path):
        payload = entry.get("payload") if isinstance(entry.get("payload"), dict) else {}
        session.date = session.date or str(entry.get("timestamp") or "")[:10]
        kind, event = entry.get("type"), payload.get("type")
        if kind == "session_meta":
            session.cwd = session.cwd or str(payload.get("cwd") or "")
            thread = payload.get("thread_source")
            session.subagent = isinstance(payload.get("source"), dict) or bool(thread and thread != "user")
        elif kind == "turn_context":
            session.cwd = session.cwd or str(payload.get("cwd") or "")
        elif kind == "response_item":
            if event in ("function_call", "custom_tool_call", "local_shell_call"):
                session.calls.append(" ".join(_strings(payload)))
            elif event == "message":
                _see_context(session, " ".join(_strings(payload.get("content"))))
        elif kind == "event_msg":
            if event == "item_completed":
                item = payload.get("item") if isinstance(payload.get("item"), dict) else {}
                if item.get("type") == "UserMessage":
                    text = clean_human(_text_blocks(item.get("content")))
                    if text:
                        session.prompts.append(text)
            elif event == "user_message":
                text = clean_human(str(payload.get("message") or ""))
                if text:
                    legacy.append(text)
    session.prompts = session.prompts or legacy
    session.pipeline = bool(session.prompts) and is_pipeline(session.prompts[0])
    return session


def sessions(config: Config) -> list[Session]:
    found = []
    claude, codex = config.path_value("MEMEX_CLAUDE_PROJECTS_DIR"), config.path_value("MEMEX_CODEX_SESSIONS_DIR")
    if claude.is_dir():
        found += [read_claude(p) for p in sorted(claude.rglob("*.jsonl"))]
    if codex.is_dir():
        found += [read_codex(p) for p in sorted(codex.rglob("rollout-*.jsonl"))]
    return sorted((s for s in found if s.calls or s.prompts), key=lambda s: (s.date, s.path.as_posix()))


def start_page_reach(config: Config, agent: str, last: int = 5, scan: int = 40) -> tuple[int, int]:
    """Of the last sessions `agent` started in a project that has a page: how many, and how many received it.

    A hook can be wired in and never run (Codex runs one only once it was approved). Only the latest
    transcripts are read. Sub-agent sessions and the pipeline's own are left out: no hook starts them.
    """
    from .hook import project_folder
    from .project import ProjectResolver

    if agent == "claude":
        root, glob, read = config.path_value("MEMEX_CLAUDE_PROJECTS_DIR"), "*.jsonl", read_claude
    else:
        root, glob, read = config.path_value("MEMEX_CODEX_SESSIONS_DIR"), "rollout-*.jsonl", read_codex
    if not root.is_dir():
        return 0, 0

    def mtime(path: Path) -> float:
        try:
            return path.stat().st_mtime
        except OSError:
            return 0.0

    resolver, seen, got = ProjectResolver(), 0, 0
    for path in sorted(root.rglob(glob), key=mtime, reverse=True)[:scan]:
        session = read(path)
        if session.subagent or session.pipeline or not session.prompts:
            continue
        page = project_folder(config, session.cwd, resolver)
        if not page or not (config.wiki_clone / page / f"{page.split('/')[-1]}.md").is_file():
            continue
        seen, got = seen + 1, got + session.context
        if seen == last:
            break
    return seen, got


def wiki_pattern(config: Config) -> re.Pattern:
    """Any way a command may name the wiki: its clone, absolute or with `~`, and the Obsidian vault."""
    places = {str(config.wiki_clone), tilde(config.wiki_clone), "memex/wiki"}
    vault = config.vault_dir
    if vault:
        places |= {str(vault), tilde(vault)}
    return re.compile("|".join(re.escape(p) for p in sorted(places, key=len, reverse=True) if p))


def page_pattern() -> re.Pattern:
    tops = sorted({name for lang in i18n.LOCALES.values() for name in lang.content_dirs})
    return re.compile(r"((?:%s)/[^\"'`\n;|&*]*?\.md|index\.md)" % "|".join(re.escape(t) for t in tops))


def kind_of(path: str) -> str:
    parts = path.split("/")
    if path == "index.md":
        return "index"
    if any(lang.concepts == parts[0] for lang in i18n.LOCALES.values()):
        return "concept"
    if any(lang.decisions in parts[1:-1] for lang in i18n.LOCALES.values()):
        return "decision"
    if any(parts[0] in (lang.projects, lang.topics) for lang in i18n.LOCALES.values()) and len(parts) >= 3:
        return "living" if len(parts) == 3 and parts[2] == f"{parts[1]}.md" else "own"
    return "other"


def measure(config: Config, since: str = "", exclude: tuple[str, ...] = ()) -> dict:
    """Per-session rows and totals, as plain data (what `--json` prints)."""
    on_wiki, page_re = wiki_pattern(config), page_pattern()
    rows = []
    for s in sessions(config):
        if s.pipeline or s.date < since or any(x and x in s.path.as_posix() for x in exclude):
            continue
        wiki = [c.replace("\\ ", " ") for c in s.calls if on_wiki.search(c)]
        blob = "\n".join(wiki)
        pages = sorted({p for c in wiki for p in page_re.findall(c)})
        opened = sorted(r for r in s.related if r in blob)
        first = s.prompts[0] if s.prompts else ""
        rows.append({
            "date": s.date, "agent": s.agent, "kind": s.kind, "project": s.project, "context": s.context,
            "prompts": len(s.prompts), "calls": len(s.calls), "wiki_calls": len(wiki),
            "searches": sum(bool(SEARCH.search(c)) for c in wiki),
            "asked_about_wiki": bool(re.search(r"memex|wiki", first, re.I)),
            "related": len(s.related), "related_opened": opened, "pages": pages,
        })
    return {"sessions": rows, "totals": totals(rows)}


def totals(rows: list[dict]) -> dict:
    fair = [r for r in rows if not r["asked_about_wiki"]]
    with_context = [r for r in fair if r["context"]]
    reads = {kind: 0 for kind in KINDS}
    for r in fair:
        for page in r["pages"]:
            reads[kind_of(page)] += 1
    by_kind: dict[str, list[int]] = {}
    for r in rows:
        count = by_kind.setdefault(r["kind"], [0, 0])
        count[0] += 1
        count[1] += bool(r["wiki_calls"])
    return {
        "sessions": len(rows),
        "sessions_about_the_wiki": len(rows) - len(fair),
        "sessions_touching_the_wiki": sum(bool(r["wiki_calls"]) for r in fair),
        "calls": sum(r["calls"] for r in fair),
        "wiki_calls": sum(r["wiki_calls"] for r in fair),
        "sessions_with_context": len(with_context),
        "related_listed": sum(r["related"] for r in with_context),
        "related_opened": sum(len(r["related_opened"]) for r in with_context),
        "sessions_opening_related": sum(bool(r["related_opened"]) for r in with_context),
        "page_reads": reads,
        "by_kind": {kind: {"sessions": n, "touching_the_wiki": t} for kind, (n, t) in sorted(by_kind.items())},
    }


def _pct(part: int, whole: int) -> str:
    return f"{100 * part / whole:.1f} %" if whole else "-"


def report(data: dict, rows: bool = False) -> str:
    lines = []
    if rows:
        for r in data["sessions"]:
            lines.append(
                f"{r['date']} {r['agent']} {r['kind']} project={r['project']} context={'yes' if r['context'] else 'no'} "
                f"prompts={r['prompts']} calls={r['calls']} wiki_calls={r['wiki_calls']} searches={r['searches']} "
                f"asked_about_wiki={'yes' if r['asked_about_wiki'] else 'no'} related={r['related']} "
                f"related_opened={r['related_opened'] or '-'} pages={r['pages'] or '-'}"
            )
        lines.append("")
    t = data["totals"]
    fair = t["sessions"] - t["sessions_about_the_wiki"]
    lines += [
        f"sessions            : {t['sessions']} ({t['sessions_about_the_wiki']} about memex or the wiki, left out below)",
        f"touching the wiki   : {t['sessions_touching_the_wiki']} of {fair} ({_pct(t['sessions_touching_the_wiki'], fair)})",
        f"tool calls          : {t['calls']}, on the wiki {t['wiki_calls']} ({_pct(t['wiki_calls'], t['calls'])})",
        f"with the start page : {t['sessions_with_context']} session(s)",
        f"related pages       : {t['related_listed']} listed, {t['related_opened']} opened afterwards "
        f"({_pct(t['related_opened'], t['related_listed'])}), in {t['sessions_opening_related']} session(s)",
        "pages read          : " + (", ".join(f"{kind} {n}" for kind, n in t["page_reads"].items() if n) or "none"),
        "by kind of session  : " + ", ".join(
            f"{kind} {v['touching_the_wiki']}/{v['sessions']}" for kind, v in t["by_kind"].items()
        ),
    ]
    return "\n".join(lines)
