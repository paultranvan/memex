"""The sessions of machines that are not trusted.

Such a machine has no way in: it keeps its segments in its outbox, and a trusted
machine fetches them (`MEMEX_COLLECT="name=user@host"`). What comes back is text
that anyone who controls that machine may have written: names are imposed from
here, secrets are redacted again, sizes are bounded, and identifiers are prefixed
so that it cannot pass for, or hide, the session of another machine. In return it
receives a plain copy of the pages, for its own agents to read.
"""
from __future__ import annotations

import io
import json
import shlex
import subprocess
import tarfile
import tempfile
from pathlib import Path
from typing import Iterator, Optional

from . import i18n, segment as segment_mod
from .config import UNTRUSTED, Config
from .gate import archive_path
from .redact import Redactor
from .util import atomic_write, read_json, run, write_json

MAX_FILE = 512 * 1024
MAX_FILES = 200
MAX_BYTES = 20 * 1024 * 1024
MAX_WAITING = 2000


def targets(config: Config) -> Iterator[tuple[str, str]]:
    for item in config.list("MEMEX_COLLECT"):
        name, _, host = item.partition("=")
        if name and host and segment_mod.safe_token(name) == name and not host.startswith("-"):
            yield name, host


def _ssh(config: Config, host: str, words: list[str], data: bytes = b"") -> bytes:
    remote = " ".join(shlex.quote(word) for word in ["memex-outbox", *words])
    command = [config.get("MEMEX_SSH_CMD") or "ssh", *shlex.split(config.get("MEMEX_COLLECT_SSH_OPTS")), "--", host, remote]
    with tempfile.TemporaryFile() as out:
        proc = subprocess.run(
            command, input=data, stdout=out, stderr=subprocess.PIPE, timeout=max(config.int("MEMEX_NET_TIMEOUT_S"), 5) * 2,
        )
        if proc.returncode != 0:
            raise OSError(proc.stderr.decode("utf-8", "replace").strip()[-160:] or f"exit {proc.returncode}")
        if out.tell() > MAX_BYTES + 1024 * 1024:
            raise OSError("too much data")
        out.seek(0)
        return out.read()


def collect(config: Config) -> list[str]:
    report = []
    for name, host in targets(config):
        try:
            count, refused = fetch(config, name, host)
            if count or refused:
                report.append(f"{name}: {count} segment(s) collected" + (f", {refused} refused" if refused else ""))
        except (OSError, subprocess.SubprocessError, tarfile.TarError) as exc:
            report.append(f"{name}: not collected ({' '.join(str(exc).split())[:160]})")
    return report


def fetch(config: Config, name: str, host: str) -> tuple[int, int]:
    device = UNTRUSTED + name
    inbox = config.inbox / device
    if inbox.is_dir() and sum(1 for _ in inbox.glob("*.md")) > MAX_WAITING:
        raise OSError("too many segments are already waiting")
    raw = _ssh(config, host, ["fetch"])
    taken, stored, refused, size = [], 0, 0, 0
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
        for number, member in enumerate(archive):
            if number >= MAX_FILES:
                break
            if not member.isreg() or not segment_mod.valid_name(member.name):
                refused += 1
                continue
            taken.append(member.name)            # acknowledged even when refused: it would come back for ever
            size += member.size
            if member.size > MAX_FILE or size > MAX_BYTES:
                refused += 1
                continue
            handle = archive.extractfile(member)
            result = accept(config, name, device, handle.read() if handle else b"")
            if result is None:
                refused += 1
            else:
                stored += int(result)
    if taken:
        _ssh(config, host, ["ack"], json.dumps(taken).encode("utf-8"))
    return stored, refused


def accept(config: Config, name: str, device: str, data: bytes) -> Optional[bool]:
    """Rewrites one segment under our own rules. None when it is not a segment, False when it is already here."""
    with tempfile.TemporaryDirectory(prefix="memex-collect-") as tmp:
        path = Path(tmp) / "segment.md"
        path.write_bytes(data)
        try:
            seg = segment_mod.load(path)
        except (ValueError, OSError, TypeError, AttributeError, KeyError, RecursionError):
            return None
    redact = Redactor(config.list("MEMEX_REDACT_EXTRA"), config.bool("MEMEX_REDACT_EMAILS"))
    for message in seg.messages:
        message.text = redact(message.text)
    short = lambda value, size=200: redact(" ".join(str(value).split()))[:size]
    seg.device = device
    seg.source = segment_mod.safe_token(seg.source, "unknown")[:30]
    seg.session = f"{name}-{segment_mod.safe_token(seg.session)}"[:100]
    seg.seq = min(max(int(seg.seq), 1), 99999)
    seg.title, seg.branch, seg.cwd = short(seg.title, 160), short(seg.branch, 100), short(seg.cwd)
    seg.project, seg.project_name, seg.project_remote = short(seg.project), short(seg.project_name, 80), short(seg.project_remote)
    seg.files, seg.links = [short(f) for f in seg.files[:40]], [short(link) for link in seg.links[:20]]
    filename = seg.filename
    if not segment_mod.valid_name(filename):
        return None
    places = [config.inbox / device / filename, archive_path(config, device, filename), config.quarantine / device / filename]
    if any(place.exists() for place in places):
        return False
    atomic_write(config.inbox / device / filename, seg.render(), 0o640)
    return True


# ── the copy of the wiki ──────────────────────────────────────────────────
def copy_of(wiki: Path) -> bytes:
    """The pages and what is needed to find them. Neither the history, nor the ledger, nor the reviews."""
    loc = i18n.current()
    names = run(["git", "-C", wiki, "ls-tree", "-r", "--name-only", "-z", "main"]).stdout.split("\0")
    keep = [n for n in names if n.split("/")[0] in loc.content_dirs or n in ("index.md", "AGENTS.md", ".memex/projects.json", ".memex/wiki.json")]
    if not keep:
        return b""
    return run(["git", "-C", wiki, "archive", "--format=tar", "main", "--", *keep], binary=True).stdout


def share(config: Config, wiki: Path) -> list[str]:
    """Gives every collected machine the pages as they are now."""
    path, report = config.state_dir / "shared-copies.json", []
    done = read_json(path, {}) or {}
    head = run(["git", "-C", wiki, "rev-parse", "main"]).stdout.strip()
    for name, host in targets(config):
        if done.get(name) == head:
            continue
        try:
            _ssh(config, host, ["wiki"], copy_of(wiki))
            done[name] = head
        except (OSError, subprocess.SubprocessError) as exc:
            report.append(f"{name}: the copy of the wiki was not updated ({' '.join(str(exc).split())[:160]})")
    write_json(path, done)
    return report
