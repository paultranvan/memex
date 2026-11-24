"""The door of a machine that is not trusted: the only thing the trusted machines' key may run on it.

    restrict,command="memex outbox" ssh-ed25519 AAAA…

  - `fetch`: the waiting segments, as a tar archive;
  - `ack`:   they arrived, move them away;
  - `wiki`:  a new plain copy of the pages, for the agents of this machine.
"""
from __future__ import annotations

import io
import json
import os
import shlex
import shutil
import sys
import tarfile
from pathlib import Path

from .config import Config
from .segment import valid_name
from .util import iso, now, write_json

MAX_FILES = 200
MAX_BYTES = 16 * 1024 * 1024
MAX_COPY = 200 * 1024 * 1024


def fetch(config: Config, out) -> int:
    buffer, size = io.BytesIO(), 0
    with tarfile.open(fileobj=buffer, mode="w:", format=tarfile.USTAR_FORMAT) as archive:
        for path in sorted(config.outbox.glob("*.md"))[:MAX_FILES] if config.outbox.is_dir() else []:
            if not valid_name(path.name) or path.is_symlink():
                continue
            data = path.read_bytes()
            size += len(data)
            if size > MAX_BYTES:
                break
            info = tarfile.TarInfo(path.name[:100])
            if info.name != path.name:
                continue
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    out.write(buffer.getvalue())
    out.flush()
    return 0


def ack(config: Config, names) -> int:
    folder = config.sent / now().strftime("%Y-%m")
    for name in names if isinstance(names, list) else []:
        if isinstance(name, str) and valid_name(name) and (config.outbox / name).is_file():
            folder.mkdir(parents=True, exist_ok=True)
            os.replace(config.outbox / name, folder / name)
    write_json(config.data_dir / "last-collect.json", {"at": iso(), "count": len(names) if isinstance(names, list) else 0})
    return 0


def wiki(config: Config, stream) -> int:
    """Replaces the local copy in one move."""
    target = config.wiki_clone
    fresh = target.with_name(target.name + ".new")
    old = target.with_name(target.name + ".old")
    shutil.rmtree(fresh, ignore_errors=True)
    fresh.mkdir(parents=True)
    size = 0
    with tarfile.open(fileobj=stream, mode="r|") as archive:
        for member in archive:
            parts = Path(member.name).parts
            if not member.isreg() or member.name.startswith("/") or ".." in parts or not parts:
                continue
            size += member.size
            if size > MAX_COPY:
                shutil.rmtree(fresh, ignore_errors=True)
                return 1
            handle = archive.extractfile(member)
            place = fresh.joinpath(*parts)
            place.parent.mkdir(parents=True, exist_ok=True)
            place.write_bytes(handle.read() if handle else b"")
    if not (fresh / "index.md").exists():
        shutil.rmtree(fresh, ignore_errors=True)
        return 1
    shutil.rmtree(old, ignore_errors=True)
    if target.exists():
        os.replace(target, old)
    os.replace(fresh, target)
    shutil.rmtree(old, ignore_errors=True)
    return 0


def main(config: Config) -> int:
    try:
        words = shlex.split(os.environ.get("SSH_ORIGINAL_COMMAND", ""))
    except ValueError:
        words = []
    try:
        if words == ["memex-outbox", "fetch"]:
            return fetch(config, sys.stdout.buffer)
        if words == ["memex-outbox", "ack"]:
            return ack(config, json.loads(sys.stdin.buffer.read(1 << 20)))
        if words == ["memex-outbox", "wiki"]:
            return wiki(config, sys.stdin.buffer)
        if words == ["memex-outbox", "ping"]:
            print("memex-outbox 1")
            return 0
    except (OSError, ValueError, tarfile.TarError) as exc:
        print(f"memex-outbox: {exc}", file=sys.stderr)
        return 1
    print("memex-outbox: access limited to memex (no shell)", file=sys.stderr)
    return 2
