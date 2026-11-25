"""Two versions of a page that both changed: what each one did, without losing a line of either.

Nobody is there to settle a conflict, and a line lost is never noticed: where both changed the same
lines of the body, both stay. The header is merged key by key, so that it never holds a key twice.
"""
from __future__ import annotations

import tempfile
from pathlib import Path

from . import frontmatter, i18n
from .util import run


def kept_by_code() -> set[str]:
    return {i18n.K_SOURCES, i18n.K_UNTRUSTED, i18n.current().k_updated}


def merge_body(mine: str, base: str, theirs: str) -> str:
    with tempfile.TemporaryDirectory(prefix="memex-merge-") as tmp:
        for name, text in (("mine", mine), ("base", base), ("theirs", theirs)):
            Path(tmp, name).write_text(text if text.endswith("\n") or not text else text + "\n", encoding="utf-8")
        proc = run(["git", "merge-file", "-p", "--union", f"{tmp}/mine", f"{tmp}/base", f"{tmp}/theirs"], binary=True, check=False)
    if proc.returncode < 0 or proc.returncode > 127:
        raise ValueError("the two versions cannot be merged")
    return proc.stdout.decode("utf-8", "replace")


def merge_page(wiki: str, base: str, other: str) -> str:
    """`wiki` is the page as it is now, `other` a version that started from `base`. The header of `wiki` wins, except for
    the keys that `other` changed itself."""
    wiki_meta, wiki_body = frontmatter.parse(wiki)
    base_meta, base_body = frontmatter.parse(base)
    other_meta, other_body = frontmatter.parse(other)
    body = merge_body(other_body, base_body, wiki_body)
    reserved = kept_by_code()
    changed = {
        key: value for key, value in other_meta.items()
        if key not in reserved and value != base_meta.get(key) and (base or key not in wiki_meta)
    }
    head = frontmatter.split(wiki)[0] or frontmatter.split(other)[0]
    if not head:
        return body
    text = f"---\n{head}\n---\n\n{body.lstrip(chr(10))}"
    return frontmatter.set_keys(text, changed) if changed else text
