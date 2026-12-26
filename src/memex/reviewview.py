"""How a review reads: sorted by what it asks of you, with what each action changes.

One rendering for two places. In a terminal: colours, a size bar, text wrapped to
the width, and the commands to answer. In a notification: the same content as
plain text, unwrapped, with the short answers the notification understands.

Titles, reasons, findings and page text come from a model or from the wiki: every
one of them goes through `clean` before any colour is added, so that nothing in
them can steer a terminal.
"""
from __future__ import annotations

import os
import re
import shutil
import sys
import textwrap
from typing import Callable, Optional

PENDING, DONE, REJECTED = "pending", "applied", "rejected"
APPLY = "apply"
MAX_WIDTH = 100
INDENT = 6
LABEL = 9           # "Reviewer " and the like, before a wrapped paragraph

# One colour per kind, as a background: they read as tags.
KIND_CODES = {
    "merge": (1, 97, 45), "delete": (1, 97, 41), "condense": (1, 30, 46), "move": (1, 97, 44),
    "fix": (1, 30, 43), "link": (1, 30, 42), "retire": (1, 7), "session": (1, 7),
}
_SGR = re.compile(r"\033\[[0-9;]*m")


def clean(text) -> str:
    """No control character of the source reaches the terminal: each one becomes a space."""
    return "".join(c if c.isprintable() else " " for c in str(text))


def use_color(stream=None) -> bool:
    stream = stream or sys.stdout
    return bool(
        hasattr(stream, "isatty") and stream.isatty()
        and not os.environ.get("NO_COLOR") and os.environ.get("TERM") != "dumb"
    )


def terminal_width() -> int:
    return max(40, min(shutil.get_terminal_size((80, 24)).columns, MAX_WIDTH))


class Style:
    """ANSI escapes when `color`, nothing otherwise. Only ever applied to text already cleaned."""

    def __init__(self, color: bool):
        self.color = color

    def sgr(self, *codes: int) -> Callable[[str], str]:
        if not self.color:
            return lambda s: s
        start = f"\033[{';'.join(map(str, codes))}m"
        return lambda s: f"{start}{s}\033[0m" if s else s

    def __getattr__(self, name: str) -> Callable[[str], str]:
        codes = {
            "bold": (1,), "dim": (2,), "italic": (3,), "strike": (9,), "red": (31,), "green": (32,),
            "yellow": (33,), "blue": (34,), "cyan": (36,), "removed": (31, 9), "added": (32,),
        }
        if name not in codes:
            raise AttributeError(name)
        return self.sgr(*codes[name])


def visible_len(text: str) -> int:
    return len(_SGR.sub("", text))


def number(n: int) -> str:
    return f"{n:,}"


def short(path: str) -> str:
    return path[:-3] if path.endswith(".md") else path


class Renderer:
    def __init__(self, color: bool = False, width: Optional[int] = None, terminal: bool = False):
        self.s = Style(color)
        self.width = width          # None: no wrapping (a notification wraps by itself)
        self.terminal = terminal

    # ── small pieces ──────────────────────────────────────────────────────
    def page(self, path: str) -> str:
        folder, _, name = clean(short(path)).rpartition("/")
        return (self.s.dim(folder + "/") if folder else "") + name

    def tag(self, kind: str) -> str:
        kind = clean(kind)
        if not self.s.color:
            return f"[{kind}]"
        return self.s.sgr(*KIND_CODES.get(kind, (7,)))(f" {kind} ")

    def wrap(self, text: str, room: int) -> list[str]:
        if self.width is None:
            return [text]
        return textwrap.wrap(text, max(20, room)) or [""]

    def para(self, label: str, text: str, paint: Optional[Callable[[str], str]] = None, indent: int = INDENT) -> list[str]:
        paint = paint or (lambda x: x)
        text = " ".join(clean(text).split())
        if not self.terminal:                     # one line, as a notification shows it
            return [" " * 3 + (f"{label}: " if label else "") + text]
        body = self.wrap(text, (self.width or 0) - indent - LABEL)
        head = " " * indent + self.s.dim(f"{label:<{LABEL}}")
        return [head + paint(body[0])] + [" " * (indent + LABEL) + paint(line) for line in body[1:]]

    def rule(self, title: str, paint: Callable[[str], str]) -> list[str]:
        if not self.terminal:
            return ["", f"{title}:"]
        head = f"─── {title} "
        return ["", paint(self.s.bold(head)) + self.s.dim("─" * max(3, (self.width or 80) - visible_len(head)))]

    def bar(self, after: int, limit: int, cells: int = 16) -> str:
        scale = max(after, limit) or 1
        fill, mark = round(after / scale * cells), round(limit / scale * cells)
        return "".join(
            (self.s.red("█") if i >= mark else self.s.green("█")) if i < fill else self.s.dim("░")
            for i in range(cells)
        )

    def size(self, path: str, before: Optional[int], after: int, limit: int) -> str:
        over = after > limit
        if not self.terminal:
            was = "new" if before is None else number(before)
            return f"   {clean(short(path))}: {was} → {number(after)} characters (limit {number(limit)})"
        change = f"new, {number(after)}" if before is None else f"{number(before)} → {number(after)}"
        paint = self.s.red if over else self.s.green
        return f"{' ' * INDENT}{self.page(path)}  {self.bar(after, limit)}  {paint(change)} {self.s.dim('/ ' + number(limit))}"

    # ── one action ────────────────────────────────────────────────────────
    def head(self, action: dict) -> str:
        mark = {
            DONE: self.s.green(" ✓"), REJECTED: self.s.red(" ✗"), "conflict": self.s.yellow(" (conflict, not applied)"),
        }.get(action.get("status"), "")
        n = str(action.get("n", "?"))
        if not self.terminal:
            return f"{n}. {self.tag(action.get('kind', ''))} {clean(action.get('title', ''))}{mark}"
        return f"  {self.s.bold(n.rjust(2))}  {self.tag(action.get('kind', ''))} {self.s.bold(clean(action.get('title', '')))}{mark}"

    def effect(self, action: dict, stat: dict) -> list[str]:
        """What the action changes, from its commit: sizes, deletions, lines."""
        lines = [self.size(*item) for item in stat.get("sizes", [])]
        for gone in action.get("deleted", []):
            lines.append(
                f"   Pages deleted: {clean(gone)}" if not self.terminal
                else " " * INDENT + self.s.red("✗ deletes ") + self.page(gone)
            )
        if action.get("kind") == "retire" and action.get("pages"):
            to = clean(action.get("to", ""))
            by = action.get("replaced_by") if action.get("to") == "superseded" else ""
            if not self.terminal:
                lines.append(f"   Decision record: {clean(action['pages'][0])} becomes {to}"
                             + (f", replaced by {clean(by)}" if by else ""))
            else:
                lines.append(" " * INDENT + self.page(action["pages"][0]))
                lines.append(" " * INDENT + self.s.dim("becomes ") + self.s.yellow(to))
                if by:
                    lines.append(" " * INDENT + self.s.dim("replaced by ") + self.page(by))
        if stat.get("lines") and self.terminal:
            plus, minus = stat["lines"]
            lines.append(" " * INDENT + self.s.green(f"+{plus}") + " " + self.s.red(f"−{minus}") + self.s.dim(" lines"))
        elif stat.get("lines"):
            plus, minus = stat["lines"]
            lines.append(f"   Lines: +{plus} −{minus}")
        return lines

    def verdict(self, action: dict) -> list[str]:
        verdict = action.get("verdict")
        if not verdict:
            return []
        if not self.terminal:              # the words of the notification, unchanged
            said = "would apply it" if verdict.get("decision") == APPLY else "leaves it to you"
            if action.get("status") != PENDING:
                said = "applied it" if action.get("by") == "reviewer" else said
            return self.para("Reviewer", f"{said} — {verdict.get('why', '')}")
        return self.para("Reviewer", verdict.get("why", ""), paint=self.s.italic)

    def action(self, action: dict, stat: dict, full: bool = True) -> list[str]:
        lines = [self.head(action)] + self.effect(action, stat)
        if not full:
            return lines
        if self.terminal:
            lines.append("")
        if action.get("reason"):
            lines += self.para("Why", action["reason"])
        return lines + self.verdict(action)

    # ── the whole review ──────────────────────────────────────────────────
    def render(self, review: dict, stats: Optional[dict] = None, expires_in: Optional[float] = None) -> str:
        stats = stats or {}
        actions = [a for a in review.get("actions", []) if a.get("status") != "failed"]
        waiting = [a for a in actions if a.get("status") == PENDING]
        would = [a for a in waiting if (a.get("verdict") or {}).get("decision") == APPLY]
        yours = [a for a in waiting if a not in would]
        settled = [a for a in actions if a.get("status") != PENDING]
        questions = review.get("questions", [])
        out = self.header(review, len(yours) + len(questions), len(would), len(settled), expires_in)

        if yours or questions:
            out += self.rule(f"For you to decide · {len(yours) + len(questions)}", self.s.yellow)
            for action in yours:
                out += [""] + self.action(action, stats.get(action.get("n"), {}))
            for question in questions:
                title = clean(question.get("title", ""))
                out += ["", f"? To decide: {title}" if not self.terminal
                        else f"  {self.s.yellow(self.s.bold(' ?'))}  {self.s.bold(title)}"]
                if question.get("detail"):
                    out += self.para("", question["detail"], paint=self.s.dim)
        if would:
            out += self.rule(f"The reviewer would apply · {len(would)}", self.s.green)
            for action in would:
                out += [""] + self.action(action, stats.get(action.get("n"), {}), full=not self.terminal)
                if self.terminal:
                    out += self.para("", (action.get("verdict") or {}).get("why", ""), paint=lambda x: self.s.dim(self.s.italic(x)))
        if settled:
            out += self.rule(f"Settled · {len(settled)}", self.s.dim)
            if self.terminal:                      # one line each: nothing is asked of you there
                out.append("")
            for action in settled:
                out += ([] if self.terminal else [""]) + self.action(action, stats.get(action.get("n"), {}), full=not self.terminal)
        links = review.get("links", [])
        if links:
            out += self.rule(f"Links checked · {len(links)} folder(s)", self.s.blue)
            if self.terminal:
                out.append("")
            for item in links:
                if self.terminal:
                    out += [" " * INDENT + self.page(item.get("folder", ""))] + self.para("", item.get("finding", ""))
                else:
                    out.append(f"   {clean(item.get('folder', ''))} — {' '.join(clean(item.get('finding', '')).split())}")
        for warning in review.get("warnings", []):
            text = " ".join(clean(warning).split())
            if self.terminal:
                body = self.wrap(text, (self.width or 80) - 5)
                out += ["", "  " + self.s.yellow("⚠  ") + body[0]] + ["     " + line for line in body[1:]]
            else:
                out += ["", f"⚠ {text}"]
        if review.get("status") == PENDING:
            out += self.answer(review, yours + would)
        return "\n".join(out)

    def header(self, review: dict, decide: int, would: int, settled: int, expires_in: Optional[float]) -> list[str]:
        rid, status = clean(review.get("id", "")), clean(review.get("status", ""))
        when = ""
        if expires_in is not None and status == PENDING:
            when = (
                "its time is up" if expires_in <= 0 else "expires in less than a day" if expires_in < 86400
                else f"expires in {int(expires_in // 86400)} day(s)"
            )
        counts = [(decide, "to decide", self.s.yellow), (would, "the reviewer would apply", self.s.green),
                  (settled, "settled", self.s.dim)]
        if not self.terminal:
            line = f"Review {rid} — {status}" + (f" · {when}" if when else "")
            return [line, ", ".join(f"{n} {label}" for n, label, _ in counts if n) or "nothing to answer"]
        kind = "held session" if review.get("kind") == "held" else "curator review"
        badge = self.s.sgr(1, 30, 43 if status == PENDING else 47)(f" {status.upper()} ") if self.s.color else f"[{status}]"
        lines = [f"{self.s.bold('memex · ' + kind)}  {badge}  {self.s.dim(rid)}"]
        if when:
            lines.append((self.s.red if expires_in is not None and expires_in < 86400 else self.s.yellow)(when))
        chips = "  ".join(paint(f"● {n} {label}") for n, label, paint in counts if n)
        if chips:
            lines.append(chips)
        return lines

    def answer(self, review: dict, waiting: list[dict]) -> list[str]:
        if not self.terminal:
            return ["", 'Answer "ok", "ok except 2" or "no".']
        if not waiting:
            return []
        base = "memex server review"
        rid = f" --id {clean(review['id'])}" if review.get("kind") == "held" else ""
        numbers = [str(a.get("n")) for a in waiting]
        first = numbers[0]
        rows = [(f"{base} approve{rid}", "apply " + ", ".join(numbers))]
        if len(numbers) > 1:
            rows.append((f"{base} approve{rid} --except {first}", f"all but {first}"))
        rows += [(f"{base} reject{rid}", "reject everything"), (f"{base} show{rid} --diff {first}", f"see what {first} changes")]
        room = max(len(cmd) for cmd, _ in rows) + 2
        return self.rule("Answer", self.s.cyan) + [""] + [
            f"  {self.s.cyan('$')} {cmd:<{room}}{self.s.dim(what)}" for cmd, what in rows
        ]


def render(review: dict, stats: Optional[dict] = None, color: bool = False, width: Optional[int] = None,
           terminal: bool = False, expires_in: Optional[float] = None) -> str:
    return Renderer(color, width, terminal).render(review, stats, expires_in)


def headline(review: dict) -> str:
    """One line for a held session in a listing."""
    action = next(iter(review.get("actions", [])), {})
    return clean(action.get("title", "")) or clean(review.get("id", ""))


def render_diff(porcelain: str, color: bool) -> str:
    """A word diff (`git diff --word-diff=porcelain`), cleaned and coloured here: never git's own escapes.

    Without colour, removed words read [-like this-] and added ones {+like this+}.
    """
    s = Style(color)
    out: list[str] = []
    line = ""
    for raw in porcelain.split("\n"):
        if raw.startswith("diff --git ") or raw.startswith("index ") or raw.startswith("--- ") \
                or raw.startswith("new file") or raw.startswith("deleted file") or raw.startswith("similarity"):
            continue
        if raw.startswith("+++ "):
            if line:
                out.append(line)
                line = ""
            name = raw[4:]
            name = name[2:] if name.startswith("b/") else name
            out += ["", s.bold(s.cyan("━━ " + clean(name)))]
            continue
        if raw.startswith("@@"):
            if line:
                out.append(line)
                line = ""
            out.append(s.dim(clean(raw)))
            continue
        if raw == "~":
            out.append(line)
            line = ""
            continue
        mark, text = raw[:1], clean(raw[1:].replace("\t", "    "))
        if mark == "-":
            line += s.removed(text) if color else f"[-{text}-]"
        elif mark == "+":
            line += s.added(text) if color else f"{{+{text}+}}"
        elif mark == " ":
            line += text
    if line:
        out.append(line)
    return "\n".join(out).lstrip("\n")
