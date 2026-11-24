"""The reviewer: reads what the curator changed and answers two narrow questions.

  - which information present before is absent after, anywhere in the wiki?
  - which statement present after was written nowhere before?

It never sees why the curator wanted the change (a reason invites agreement),
it has no way to change anything, and it does not decide what goes to the
person: fixed rules do, from its answers and from a check without a model.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from . import frontmatter, i18n
from .agent import AgentError, parse_json_reply
from .pages import load_wiki

APPLY, ASK = "apply", "ask"
MAX_DIFF = 60_000

_URL = re.compile(r"https?://[^\s)\]>\"'`]+")
_CODE = re.compile(r"`([^`\n]{2,200})`")
_PATH = re.compile(r"(?<![\w/.~-])(?:~|\.{1,2})?/[\w.+@-]+(?:/[\w.+@-]+)*")
_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_NUMBER = re.compile(r"(?<![\w.])\d[\d  .,:]*\d%?(?![\w])")
_NAME = re.compile(r"\b(?:[A-Z][a-z]+[A-Z]\w*|[A-Z]{2,}[\w-]*\d*|[A-Za-z]+\d[\w.-]*)\b")


@dataclass
class Verdict:
    decision: str                                    # apply | ask
    why: str
    lost: list[str] = field(default_factory=list)
    added: list[str] = field(default_factory=list)
    model: bool = False                              # whether a model was asked


def tokens(text: str) -> set[str]:
    """What can be compared without a model: addresses, dates, numbers, code, paths, names that are not plain words."""
    found: set[str] = set()
    for url in _URL.findall(text):
        found.add(url.rstrip(".,;:"))
    for span in _CODE.findall(text):
        found.add(" ".join(span.split()))
    for pattern in (_PATH, _DATE, _NAME):
        found.update(pattern.findall(_URL.sub(" ", text)))
    for number in _NUMBER.findall(_DATE.sub(" ", _URL.sub(" ", text))):
        found.add(re.sub(r"[   ]", "", number).rstrip(".,:"))
    return {item for item in found if len(item) > 1}


def _text(path: str, raw: str) -> str:
    """The body and the summary: the rest of the header is kept by the code."""
    meta, body = frontmatter.parse(raw)
    return f"{meta.get(i18n.current().k_summary) or ''}\n{body}"


def wiki_text(root: Path) -> str:
    """Every page of the wiki, without the journal: a fact that survives only there is lost to the pages."""
    loc = i18n.current()
    parts = []
    for path in sorted(load_wiki(root)):
        if path.split("/")[0] in loc.content_dirs and path.split("/")[0] != loc.journal:
            try:
                parts.append(_text(path, (root / path).read_text(encoding="utf-8")))
            except OSError:
                continue
    return "\n".join(parts)


def compare(before_pages: str, after_pages: str, before_wiki: str, after_wiki: str) -> tuple[list[str], list[str]]:
    """(lost, added): tokens of the pages concerned that the rest of the wiki does not hold."""
    flat_before, flat_after = " ".join(before_wiki.split()), " ".join(after_wiki.split())
    lost = [t for t in tokens(before_pages) - tokens(after_wiki) if t not in flat_after]
    added = [t for t in tokens(after_pages) - tokens(before_wiki) if t not in flat_before]
    return sorted(lost), sorted(added)


class Reviewer:
    def __init__(self, server):
        self.server, self.config, self.repo = server, server.config, server.repo

    @property
    def enabled(self) -> bool:
        return self.config.bool("MEMEX_REVIEWER")

    def asks(self) -> set[str]:
        return set(self.config.list("MEMEX_REVIEWER_ASK"))

    def review(self, action: dict, label: str) -> Verdict:
        """The verdict on one proposed action, from its own commit. Applies nothing."""
        kind = str(action.get("kind"))
        if kind == "link":
            return Verdict(APPLY, "only links changed: the guardrails checked every word of the page")
        if kind in self.asks():
            return Verdict(ASK, f"`{kind}` actions are always yours to decide")
        commit = str(action.get("commit") or "")
        if not commit:
            return Verdict(ASK, "no commit to read")
        name = "reviewer"
        after = self.repo.new_worktree(name, commit)
        try:
            return self._review(action, commit, after, label)
        except (AgentError, OSError, ValueError) as exc:
            return Verdict(ASK, f"the reviewer could not answer: {str(exc)[:200]}", model=True)
        finally:
            self.repo.drop_worktree(name)

    def _pages(self, commit: str, paths: list[str]) -> str:
        return "\n".join(_text(p, self.repo.show(commit, p) or "") for p in paths)

    def _review(self, action: dict, commit: str, after: Path, label: str) -> Verdict:
        repo, loc = self.repo, i18n.current()
        paths = [p for p in repo.git("diff", "--name-only", "--no-renames", "-z", f"{commit}^", commit).split("\0")
                 if p and p.split("/")[0] in loc.content_dirs]
        if not paths:
            return Verdict(ASK, "the action changes no page")
        repo.git("checkout", "--quiet", "--detach", f"{commit}^", cwd=after)
        before_wiki = wiki_text(after)
        repo.git("checkout", "--quiet", "--detach", commit, cwd=after)
        after_wiki = wiki_text(after)
        lost, added = compare(self._pages(f"{commit}^", paths), self._pages(commit, paths), before_wiki, after_wiki)
        if lost or added:
            parts = (["absent afterwards: " + ", ".join(lost[:8])] if lost else []) + \
                    (["written nowhere before: " + ", ".join(added[:8])] if added else [])
            return Verdict(ASK, "; ".join(parts), lost, added)
        diff = repo.git("diff", "--no-color", "--no-renames", "--unified=6", f"{commit}^", commit, "--", *paths)
        before = "\n\n".join(f"=== {p}\n{repo.show(f'{commit}^', p) or '(this page did not exist)'}" for p in paths)
        if len(diff) + len(before) > MAX_DIFF:
            return Verdict(ASK, f"too long to be reviewed at once ({len(diff) + len(before)} characters)")
        prompt = self.server.prompt(
            "review", pages="\n".join(f"- {p}" for p in paths), before=before, diff=diff,
        )
        reply = parse_json_reply(self.server.agent.run("read", prompt, after, label, role="review").text)
        read = {str(p) for p in reply.get("read", [])} if isinstance(reply.get("read"), list) else set()
        missing = [p for p in paths if p not in read]
        lists = [reply.get("lost"), reply.get("added")]
        if any(not isinstance(value, list) for value in lists):
            return Verdict(ASK, "the reviewer's answer is incomplete", model=True)
        if missing:
            return Verdict(ASK, "the reviewer does not report having read " + ", ".join(missing[:4]), model=True)
        said_lost, said_added = ([self._line(v) for v in value if v] for value in lists)
        if said_lost or said_added:
            parts = (["lost: " + "; ".join(said_lost[:4])] if said_lost else []) + \
                    (["new: " + "; ".join(said_added[:4])] if said_added else [])
            return Verdict(ASK, " — ".join(parts)[:900], said_lost, said_added, model=True)
        return Verdict(APPLY, "nothing lost and nothing new, checked page by page", model=True)

    @staticmethod
    def _line(value) -> str:
        if isinstance(value, dict):
            value = " — ".join(str(value[k]) for k in ("fact", "claim", "page") if value.get(k))
        return " ".join(str(value).split())[:240]


__all__ = ["Reviewer", "Verdict", "APPLY", "ASK", "tokens", "compare", "wiki_text"]
