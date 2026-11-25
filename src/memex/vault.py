"""Synchronisation between the wiki repository and the Obsidian vault folder.

The vault is an ordinary folder with nothing of git in it: it is the one the
LiveSync client synchronises with your devices. A manifest keeps the digest
of each file as of the last exchange, which tells who changed what:

  - the vault differs from the manifest  → human edit, to import into the wiki;
  - the wiki differs from the vault      → agent edit, to export to the vault.

When both sides changed, the human wins.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
from pathlib import Path
from typing import Optional

from .config import Config
from .pages import MANAGED_FILES, iter_files
from .util import atomic_write, read_json, run, sha256_file, write_json

MAX_IMPORT = 10 * 1024 * 1024


def scan(root: Path) -> dict[str, str]:
    result = {}
    if not root.is_dir():
        return result
    for relative in iter_files(root):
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
        self._draft: Optional[dict[str, str]] = None

    @property
    def enabled(self) -> bool:
        return self.dir is not None

    def _manifest(self) -> Optional[dict[str, str]]:
        data = read_json(self.manifest_path, None)
        return data if isinstance(data, dict) else None

    def import_changes(self) -> list[str]:
        """Vault → wiki. Returns the paths changed in the repository, for the caller to commit, then to `keep`.

        The manifest is only written by `keep`, once the edits are really in the wiki (and published): a run that
        stops in between finds them in the vault again.
        """
        self._draft = None
        if not self.enabled:
            return []
        assert self.dir is not None
        self.dir.mkdir(parents=True, exist_ok=True)
        manifest = self._manifest()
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
            if here and here != manifest.get(relative) and self._merge(relative, manifest.get(relative, "")):
                changed.append(relative)         # edited here and changed elsewhere: both
                manifest[relative] = digest
            elif self._copy(self.dir / relative, self.wiki / relative):
                changed.append(relative)
                manifest[relative] = digest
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

    def keep(self) -> None:
        """The imported edits are in the wiki."""
        if self._draft is not None:
            write_json(self.manifest_path, self._draft)
            self._draft = None

    def _merge(self, relative: str, base_digest: str) -> bool:
        """Edit of a page that the wiki changed meanwhile: what both did, and the human's words where they disagree."""
        base = self._version(relative, base_digest)
        if base is None:
            return False
        with tempfile.TemporaryDirectory(prefix="memex-merge-") as tmp:
            for name, data in (("ours", (self.dir / relative).read_bytes()), ("base", base), ("theirs", (self.wiki / relative).read_bytes())):
                Path(tmp, name).write_bytes(data)
            proc = run(["git", "merge-file", "-p", "--ours", f"{tmp}/ours", f"{tmp}/base", f"{tmp}/theirs"], check=False, binary=True)
        if proc.returncode != 0 or not proc.stdout:
            return False
        atomic_write(self.wiki / relative, proc.stdout)
        return True

    def _version(self, relative: str, digest: str) -> Optional[bytes]:
        """The content a digest of the manifest stands for, in the recent history of the page."""
        if not digest:
            return None
        log = run(["git", "-C", self.wiki, "log", "--max-count=60", "--format=%H", "--", relative], check=False)
        for commit in log.stdout.split():
            proc = run(["git", "-C", self.wiki, "cat-file", "blob", f"{commit}:{relative}"], check=False, binary=True)
            if proc.returncode == 0 and hashlib.sha256(proc.stdout).hexdigest() == digest:
                return proc.stdout
        return None

    def export(self) -> int:
        """Wiki → vault. Returns the number of files written or deleted."""
        if not self.enabled:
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
        write_json(self.manifest_path, {k: v for k, v in manifest.items() if v})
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
