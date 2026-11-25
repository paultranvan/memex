#!/usr/bin/env python3
"""The common store: what several machines leave on a server that can read none of it.

Standalone (standard library only), so that it can be installed alone on that
server. It is the only thing a machine's SSH key may run there:

    restrict,command="/usr/local/bin/memex-store --root /srv/memex-store --device laptop" ssh-ed25519 AAAA…

It keeps opaque files. It can refuse, lose or give back an old one; it cannot
read them, and what it would make up is rejected by the machines. Two kinds:

  - `seg/…` and `bundle/…`: written once, never replaced (a large bundle comes in several files);
  - `head`, `lease`, `log/…`: replaced only by someone who knows the digest of
    the current content, so that two machines never overwrite each other.

Nothing is ever deleted; the last versions of `head` are kept.
"""
import fcntl
import hashlib
import os
import re
import shlex
import sys
import tempfile
import time
from pathlib import Path

ONCE = re.compile(r"^(?:seg|bundle)/[A-Za-z0-9][A-Za-z0-9._-]{0,120}$")
REPLACED = re.compile(r"^(?:head|lease|log/[A-Za-z0-9][A-Za-z0-9._-]{0,80})$")
DIGEST = re.compile(r"^[0-9a-f]{64}$")
MAX_FILE = 64 * 1024 * 1024
MAX_TOTAL = 4 * 1024 * 1024 * 1024
HISTORY = 100
PROTOCOL = 1


class Refused(Exception):
    pass


def _path(root: Path, name: str) -> Path:
    if not (ONCE.match(name) or REPLACED.match(name)):
        raise Refused("invalid name")
    return root / name


def _digest(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except FileNotFoundError:
        return "absent"


def total(root: Path) -> int:
    size = 0
    for folder, _dirs, files in os.walk(root):
        for name in files:
            try:
                size += os.lstat(os.path.join(folder, name)).st_size
            except OSError:
                continue
    return size


def put(root: Path, name: str, expected: str, stream, limit: int = MAX_TOTAL) -> str:
    target = _path(root, name)
    if expected != "absent" and not DIGEST.match(expected):
        raise Refused("invalid digest")
    if ONCE.match(name) and expected != "absent":
        raise Refused("this file is written once")
    data = stream.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise Refused("too large")
    if not data:
        raise Refused("empty")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(root / ".lock", "a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        current = _digest(target)
        if current != expected:
            raise Refused("conflict " + current)
        # Segments stop before the rest: a flood of them must not prevent the wiki itself from being published.
        if total(root) + len(data) > (limit * 3 // 4 if name.startswith("seg/") else limit):
            raise Refused("the store is full")
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if name == "head" and current != "absent":
            history = root / "history"
            history.mkdir(exist_ok=True, mode=0o700)
            (history / f"{time.time_ns()}-head").write_bytes(target.read_bytes())
            for old in sorted(history.iterdir())[:-HISTORY]:
                old.unlink()
        fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=target.parent)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, target)
        except BaseException:
            os.unlink(tmp)
            raise
        folder = os.open(target.parent, os.O_RDONLY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)
    return hashlib.sha256(data).hexdigest()


def listing(root: Path, kind: str) -> list:
    if kind not in ("seg", "bundle", "log"):
        raise Refused("invalid folder")
    folder = root / kind
    return sorted(p.name for p in folder.iterdir() if not p.name.startswith(".")) if folder.is_dir() else []


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    root, device, limit = "", "", MAX_TOTAL
    while argv and argv[0].startswith("--"):
        flag = argv.pop(0)
        value = argv.pop(0) if argv else ""
        if flag == "--root":
            root = value
        elif flag == "--device":
            device = value
        elif flag == "--limit-mb":
            limit = int(value) * 1024 * 1024
    if not root or argv:
        print("memex-store: wrong installation (--root missing, or extra arguments)", file=sys.stderr)
        return 2
    try:
        words = shlex.split(os.environ.get("SSH_ORIGINAL_COMMAND", ""))
    except ValueError:
        words = []
    if len(words) < 2 or words[0] != "memex-store":
        print("memex-store: access limited to the store (no shell)", file=sys.stderr)
        return 1
    verb, args, base = words[1], words[2:], Path(root)
    try:
        if verb == "ping" and not args:
            print(f"memex-store {PROTOCOL} {device}")
        elif verb == "list" and len(args) == 1:
            print("\n".join(listing(base, args[0])))
        elif verb == "get" and len(args) == 1:
            path = _path(base, args[0])
            try:
                data = path.read_bytes()
            except FileNotFoundError:
                return 3
            sys.stdout.buffer.write(data)
            sys.stdout.buffer.flush()
        elif verb == "put" and len(args) == 2:
            print(put(base, args[0], args[1], sys.stdin.buffer, limit))
        else:
            raise Refused("unknown request")
    except Refused as exc:
        print(f"memex-store: {exc}", file=sys.stderr)
        return 4 if str(exc).startswith("conflict") else 1
    except OSError as exc:
        print(f"memex-store: {exc.strerror}", file=sys.stderr)
        return 5
    return 0


if __name__ == "__main__":
    sys.exit(main())
