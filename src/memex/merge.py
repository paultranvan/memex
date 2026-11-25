"""Two versions of a page that both changed: what each one did, without losing a line of either.

Nobody is there to settle a conflict, and a line lost is never noticed. Where both changed the same
lines of the body, the new lines of both stay, and what either of them took away goes. The header is
merged key by key, on the text itself, so that it never holds a key twice nor loses its formatting.
"""
from __future__ import annotations

import re
import tempfile
from pathlib import Path

from . import i18n
from .util import run

_KEY = re.compile(r"^[\"']?([A-Za-zÀ-ÿ_][\wÀ-ÿ .-]{0,80}?)[\"']?\s{0,8}:(?:\s|$)")


def kept_by_code() -> set[str]:
    return {i18n.K_SOURCES, i18n.K_UNTRUSTED, i18n.current().k_updated}


def _lines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def split(text: str) -> tuple[str, str]:
    """Header and body. A `---` that opens no key is a rule of the text, not a header."""
    lines = text.split("\n")
    if lines[0].strip() == "---":
        for index in range(1, len(lines)):
            if lines[index].strip() in ("---", "..."):
                head = lines[1:index]
                first = next((line for line in head if line.strip()), "")
                if _KEY.match(first) or not first:
                    return "\n".join(head), "\n".join(lines[index + 1:]).lstrip("\n")
                break
    return "", text


def _blocks(head: str) -> dict[str, str]:
    """The header as text, by key: a key with the lines that follow it, comments included."""
    found: dict[str, str] = {}
    key = ""
    for line in head.split("\n") if head else []:
        match = _KEY.match(line)
        if match:
            key = match.group(1)
            if key in found:                       # a key written twice: the last one is the one that counts
                found[key] = line
                continue
            found[key] = line
        else:
            found[key] = f"{found[key]}\n{line}" if key in found else line
    return found


def merge_head(wiki: str, base: str, other: str) -> str:
    ours, old, theirs = _blocks(wiki), _blocks(base), _blocks(other)
    reserved = kept_by_code()
    for key, text in theirs.items():
        if key not in reserved and text != old.get(key) and (base or key not in ours):
            ours[key] = text
    for key, text in old.items():
        if key not in theirs and key not in reserved and ours.get(key) == text:
            del ours[key]                          # taken away by the person, untouched by the others
    return "\n".join(ours.values())


def merge_body(mine: str, base: str, theirs: str) -> str:
    with tempfile.TemporaryDirectory(prefix="memex-merge-") as tmp:
        for name, text in (("mine", mine), ("base", base), ("theirs", theirs)):
            Path(tmp, name).write_text(text if text.endswith("\n") or not text else text + "\n", encoding="utf-8")
        proc = run(["git", "merge-file", "-p", "--diff3", "-L", "m", "-L", "b", "-L", "t", "--marker-size", "31",
                    f"{tmp}/mine", f"{tmp}/base", f"{tmp}/theirs"], binary=True, check=False)
    if proc.returncode < 0 or proc.returncode > 127:
        raise ValueError("the two versions cannot be merged")
    out: list[str] = []
    part: dict[str, list[str]] = {}
    where = ""
    for line in proc.stdout.decode("utf-8", "replace").split("\n"):
        if line == "<" * 31 + " m":
            part, where = {"m": [], "b": [], "t": []}, "m"
        elif where and line == "|" * 31 + " b":
            where = "b"
        elif where and line == "=" * 31:
            where = "t"
        elif where and line == ">" * 31 + " t":
            out += _both(part["m"], part["b"], part["t"])
            where = ""
        elif where:
            part[where].append(line)
        else:
            out.append(line)
    return "\n".join(out)


def _both(mine: list[str], base: list[str], theirs: list[str]) -> list[str]:
    """The lines that either side wrote; those of the common past only if both kept them."""
    old, here, there = set(base), set(mine), set(theirs)
    kept = [line for line in mine if line not in old or line in there or not line.strip()]
    added = [line for line in theirs if line not in old and line not in here]
    return kept + added


def merge_page(wiki: str, base: str, other: str) -> str:
    """`wiki` is the page as it is now, `other` a version that started from `base`."""
    wiki, base, other = _lines(wiki), _lines(base), _lines(other)
    wiki_head, wiki_body = split(wiki)
    base_head, base_body = split(base)
    other_head, other_body = split(other)
    body = merge_body(other_body, base_body, wiki_body)
    head = merge_head(wiki_head, base_head, other_head) if wiki_head else other_head
    return f"---\n{head}\n---\n\n{body.lstrip(chr(10))}" if head else body
