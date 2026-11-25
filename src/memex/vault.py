"""Synchronisation between the wiki repository and the Obsidian vault folder.

The vault is an ordinary folder with nothing of git in it: it is the one the
LiveSync client synchronises with your devices. A manifest keeps the digest
of each file as of the last exchange, which tells who changed what:

  - the vault differs from the manifest  → human edit, to import into the wiki;
  - the wiki differs from the vault      → agent edit, to export to the vault.

When both sides changed, both stay: a three-way merge, where the lines that conflict are kept from both (yours first).
"""
from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path
from typing import Optional

from .config import Config
from .merge import merge_page
from .pages import MANAGED_FILES, iter_files
from .util import atomic_write, read_json, run, sha256_file, write_json

MAX_IMPORT = 10 * 1024 * 1024
MAX_BASE = 2 * 1024 * 1024


def scan(root: Path) -> dict[str, str]:
    result = {}
    if not root.is_dir():
        return result
    for relative in iter_files(root):
        try:
            relative.encode("utf-8")
        except UnicodeEncodeError:
            continue                   # a name that git and the other machines could not write: it stays where it is
        try:
            result[relative] = sha256_file(root / relative)
        except OSError:
            continue
    return result


def _digest(path: Path) -> str:
    try:
        return sha256_file(path)
    except OSError:
        return ""


def manifest_of(repo, commit: str) -> dict[str, str]:
    """The manifest of a vault that would hold exactly this version."""
    found = {}
    for path in repo.git("ls-tree", "-r", "--name-only", "-z", commit).split("\0"):
        if path and not any(part.startswith(".") for part in path.split("/")):
            proc = run(["git", "-C", repo.dir, "cat-file", "blob", f"{commit}:{path}"], check=False, binary=True)
            if proc.returncode == 0:
                found[path] = hashlib.sha256(proc.stdout).hexdigest()
    return found


class Vault:
    def __init__(self, config: Config, wiki_dir: Path):
        self.dir: Optional[Path] = config.vault_dir
        self.wiki = Path(wiki_dir)
        self.manifest_path = config.state_dir / "vault-manifest.json"
        self.base_dir = config.state_dir / "vault-base"
        self._draft: Optional[dict[str, str]] = None
        self._bases: dict[str, bytes] = {}
        self.blocked = ""
        self.confirm_path = config.state_dir / "vault-confirm.json"
        self.where_path = config.state_dir / "vault-where.json"
        self.shared = bool(config.get("MEMEX_STORE").strip())     # other machines write the same wiki

    @property
    def enabled(self) -> bool:
        return self.dir is not None

    def _manifest(self) -> Optional[dict[str, str]]:
        data = read_json(self.manifest_path, None)
        where = (read_json(self.where_path, {}) or {}).get("path")
        if where and self.dir is not None and where != str(self.dir):
            return None                # another folder: what the manifest says is not about it
        return data if isinstance(data, dict) else None

    def import_changes(self) -> list[str]:
        """Vault → wiki. Returns the paths changed in the repository, for the caller to commit, then to `keep`.

        The manifest is only written by `keep`, once the edits are really in the wiki (and published): a run that
        stops in between finds them in the vault again.
        """
        self._draft, self.blocked = None, ""
        self._bases.clear()
        if not self.enabled:
            return []
        assert self.dir is not None
        manifest = self._manifest()
        self.blocked = self._suspicious(manifest)
        if self.blocked:
            return []
        self.dir.mkdir(parents=True, exist_ok=True)
        vault_now = scan(self.dir)
        changed: list[str] = []
        if manifest is None:
            # First exchange (or lost manifest): the wiki is authoritative, only what it lacks is imported.
            wiki_now = scan(self.wiki)
            for relative in vault_now:
                if relative not in wiki_now and relative not in MANAGED_FILES:
                    if self._copy(self.dir / relative, self.wiki / relative):
                        changed.append(relative)
            return changed
        for relative, digest in vault_now.items():
            if relative in MANAGED_FILES or manifest.get(relative) == digest:
                continue
            here = _digest(self.wiki / relative)
            if here == digest:
                manifest[relative] = digest      # already in the wiki: it came here by the vault's own synchronisation
                continue
            if here and self.shared and self._was_here(relative, digest):
                # An older version of the page, to the byte: brought late by the vault's own synchronisation, not an edit.
                # (On a wiki that lives on one machine, going back to an old version by hand is an edit like any other.)
                manifest[relative] = digest
                continue
            if here and here != manifest.get(relative):
                if relative.endswith(".md"):
                    # Edited here and changed elsewhere: both.
                    merged = self._merge(relative, manifest.get(relative, ""))
                    if merged:
                        changed.append(relative)
                        manifest[relative] = merged
                        continue
            taken = self._take(relative)
            if taken:
                changed.append(relative)
                manifest[relative] = taken
        for relative in list(manifest):
            if relative not in vault_now and relative not in MANAGED_FILES:
                target = self.wiki / relative
                # Deleted by hand, unless the page changed since the deleted version: it then comes back.
                if target.exists() and _digest(target) == manifest[relative]:
                    target.unlink()
                    changed.append(relative)
                del manifest[relative]
        self._draft = manifest
        return changed

    def _suspicious(self, manifest: Optional[dict[str, str]]) -> str:
        """Why the vault must not be believed: pages that vanish all at once were not deleted one by one by somebody."""
        if not manifest:
            return ""
        if not self.dir.is_dir():
            return f"the vault folder is missing: {self.dir}"
        pages = [p for p in manifest if p not in MANAGED_FILES]
        gone = [p for p in pages if not (self.dir / p).exists()]
        if (len(gone) > 5 and len(gone) > len(pages) // 5) or (len(pages) >= 3 and len(gone) == len(pages)):
            confirmed = read_json(self.confirm_path, {}) or {}
            if gone and confirmed.get("gone") == sorted(gone):
                return ""
            return f"{len(gone)} of the {len(pages)} pages disappeared from the vault at once"
        return ""

    def confirm(self) -> int:
        """The person says that what disappeared really is to be deleted."""
        manifest = self._manifest() or {}
        gone = sorted(p for p in manifest if p not in MANAGED_FILES and not (self.dir / p).exists()) if self.dir and self.dir.is_dir() else []
        write_json(self.confirm_path, {"gone": gone})
        return len(gone)

    def restore(self) -> int:
        """The person wants the pages back: what is missing is written again from the wiki."""
        if not self.enabled:
            return 0
        self.dir.mkdir(parents=True, exist_ok=True)
        manifest = {p: d for p, d in (self._manifest() or {}).items() if (self.dir / p).exists()}
        write_json(self.manifest_path, manifest)
        self.blocked = ""
        return self.export()

    def keep(self) -> None:
        """The imported edits are in the wiki."""
        if self._draft is not None:
            self._write_manifest(self._draft)
            self._draft = None

    def _merge(self, relative: str, base_digest: str) -> str:
        """Edit of a page that the wiki changed meanwhile. Without a common version, both are kept whole.

        Returns the digest of what was read: the person may be typing, and only what was merged counts as taken.
        """
        base = self._base(relative, base_digest) or b""
        try:
            mine = (self.dir / relative).read_bytes()
            text = merge_page((self.wiki / relative).read_text(encoding="utf-8"), base.decode("utf-8"), mine.decode("utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            return ""
        atomic_write(self.wiki / relative, text)
        return self._hold(mine)

    def _take(self, relative: str) -> str:
        """The file as it is now, into the wiki."""
        try:
            if (self.dir / relative).stat().st_size > MAX_IMPORT:
                return ""
            data = (self.dir / relative).read_bytes()
            atomic_write(self.wiki / relative, data)
        except OSError:
            return ""
        return self._hold(data)

    def _hold(self, data: bytes) -> str:
        digest = hashlib.sha256(data).hexdigest()
        if len(data) <= MAX_BASE:
            self._bases[digest] = data
        return digest

    # A copy of every page as it was at the last exchange: what a three-way merge starts from.
    def _base(self, relative: str, digest: str) -> Optional[bytes]:
        if not digest:
            return None
        try:
            data = (self.base_dir / digest).read_bytes()
            if hashlib.sha256(data).hexdigest() == digest:
                return data
        except OSError:
            pass
        return self._version(relative, digest)

    def _remember(self, manifest: dict[str, str]) -> None:
        wanted = {d for p, d in manifest.items() if d and p.endswith(".md")}
        self.base_dir.mkdir(parents=True, exist_ok=True)
        have = {p.name for p in self.base_dir.iterdir()}
        for relative, digest in manifest.items():
            if digest in wanted and digest not in have and digest in self._bases:
                atomic_write(self.base_dir / digest, self._bases[digest])
                have.add(digest)
            if digest in wanted and digest not in have:
                for root in (self.dir, self.wiki):
                    try:
                        data = (root / relative).read_bytes()
                    except OSError:
                        continue
                    if len(data) <= MAX_BASE and hashlib.sha256(data).hexdigest() == digest:
                        atomic_write(self.base_dir / digest, data)
                        have.add(digest)
                        break
        for name in have - wanted:
            (self.base_dir / name).unlink(missing_ok=True)

    def _write_manifest(self, manifest: dict[str, str]) -> None:
        self._remember(manifest)
        write_json(self.manifest_path, manifest)
        write_json(self.where_path, {"path": str(self.dir)})
        self.confirm_path.unlink(missing_ok=True)

    def _version(self, relative: str, digest: str) -> Optional[bytes]:
        """The content a digest stands for, in the history of the page."""
        log = run(["git", "-C", self.wiki, "log", "--max-count=2000", "--format=%H", "--", relative], check=False)
        commits = log.stdout.split()
        if not commits:
            return None
        ask = "".join(f"{commit}:{relative}\n" for commit in commits).encode("utf-8")
        out = run(["git", "-C", self.wiki, "cat-file", "--batch"], input=ask, check=False, binary=True).stdout
        position = 0
        while position < len(out):
            end = out.index(b"\n", position)
            head = out[position:end].split()
            position = end + 1
            if len(head) != 3 or head[1] != b"blob":
                continue
            size = int(head[2])
            data = out[position:position + size]
            position += size + 1
            if hashlib.sha256(data).hexdigest() == digest:
                return data
        return None

    def _was_here(self, relative: str, digest: str) -> bool:
        return self._version(relative, digest) is not None

    def export(self) -> int:
        """Wiki → vault. Returns the number of files written or deleted."""
        if not self.enabled or self.blocked:
            return 0
        assert self.dir is not None
        self.dir.mkdir(parents=True, exist_ok=True)
        previous = self._manifest()
        bootstrap = previous is None
        previous = previous or {}
        wiki_now, vault_now = scan(self.wiki), scan(self.dir)
        manifest: dict[str, str] = {}
        touched = 0
        for relative, digest in wiki_now.items():
            current = vault_now.get(relative)
            if current == digest:
                manifest[relative] = digest
                continue
            if current is None and previous.get(relative) and relative not in MANAGED_FILES:
                manifest[relative] = previous[relative]      # deleted or renamed while the agents worked: the next import decides
                continue
            human_edit = current is not None and not bootstrap and previous.get(relative) != current
            if human_edit and relative not in MANAGED_FILES:
                manifest[relative] = previous.get(relative, "")  # will be imported on the next run
                continue
            atomic_write(self.dir / relative, (self.wiki / relative).read_bytes())
            manifest[relative] = digest
            touched += 1
        for relative, digest in previous.items():
            if relative in wiki_now or relative not in vault_now:
                continue
            if vault_now[relative] == digest:
                (self.dir / relative).unlink(missing_ok=True)
                touched += 1
            else:
                manifest[relative] = digest  # edited by the human after deletion on the wiki side: the human wins
        self._prune_empty_dirs()
        self._write_manifest({k: v for k, v in manifest.items() if v})
        return touched

    def _copy(self, source: Path, target: Path) -> bool:
        try:
            if source.stat().st_size > MAX_IMPORT:
                return False
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            return True
        except OSError:
            return False

    def _prune_empty_dirs(self) -> None:
        assert self.dir is not None
        for folder, _dirs, _files in os.walk(self.dir, topdown=False):
            path = Path(folder)
            if path == self.dir or any(part.startswith(".") for part in path.relative_to(self.dir).parts):
                continue
            try:
                path.rmdir()
            except OSError:
                pass
