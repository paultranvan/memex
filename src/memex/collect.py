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
import os
import shlex
import subprocess
import sys
import tarfile
import tempfile
import time
from datetime import timedelta
from pathlib import Path
from typing import Iterator, Optional

from . import i18n, segment as segment_mod
from .config import UNTRUSTED, Config
from .gate import archive_path
from .redact import Redactor
from .util import CommandError, atomic_write, now, plain, read_json, run, run_bounded, write_json

MAX_FILE = 256 * 1024
MAX_LINE = 20_000
MAX_FILES = 200
MAX_BYTES = 20 * 1024 * 1024
MAX_WAITING = 500
PER_DAY = 300
ACCEPT_S = 10
BUDGET_S = 120


def targets(config: Config) -> Iterator[tuple[str, str]]:
    for item in config.list("MEMEX_COLLECT"):
        name, _, host = item.partition("=")
        if name and host and segment_mod.safe_token(name) == name and not host.startswith("-"):
            yield name, host


def _ssh(config: Config, host: str, words: list[str], data: bytes = b"") -> bytes:
    remote = " ".join(shlex.quote(word) for word in ["memex-outbox", *words])
    command = [config.get("MEMEX_SSH_CMD") or "ssh", *shlex.split(config.get("MEMEX_COLLECT_SSH_OPTS")), "--", host, remote]
    code, out, err = run_bounded(command, data, MAX_BYTES + 1024 * 1024, max(config.int("MEMEX_NET_TIMEOUT_S"), 5) * 2)
    if code != 0:
        raise OSError(err.decode("utf-8", "replace").strip()[-160:] or f"exit {code}")
    return out


def collect(config: Config) -> list[str]:
    report = []
    for name, host in targets(config):
        try:
            count, refused = fetch(config, name, host)
            if count or refused:
                report.append(f"{name}: {count} segment(s) collected" + (f", {refused} refused" if refused else ""))
        except Exception as exc:            # whatever that machine sends, the sessions of the others are processed
            report.append(f"{name}: not collected ({plain(exc, 160) or type(exc).__name__})")
    return report


def fetch(config: Config, name: str, host: str) -> tuple[int, int]:
    device = UNTRUSTED + name
    inbox = config.inbox / device
    if inbox.is_dir() and sum(1 for _ in inbox.glob("*.md")) >= MAX_WAITING:
        raise OSError("too many segments are already waiting")
    quota = _Quota(config, name)
    if not quota.left:
        raise OSError("too many segments today")
    raw = _ssh(config, host, ["fetch"])
    taken, stored, refused, size, slow, started = [], 0, 0, 0, 0, time.time()
    try:
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
            for number, member in enumerate(archive):
                if number >= MAX_FILES or time.time() - started > BUDGET_S or slow >= 3 or not quota.left:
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
                try:
                    result = _accept_apart(config, name, handle.read() if handle else b"")
                except subprocess.TimeoutExpired:
                    slow, result = slow + 1, None
                if result is None:
                    refused += 1
                else:
                    stored += int(result)
                    quota.use()
    finally:
        # Also when the archive breaks in the middle: what was read is acknowledged, and does not come back.
        if taken:
            _ssh(config, host, ["ack"], json.dumps(taken).encode("utf-8"))
    return stored, refused


class _Quota:
    """A machine that is not trusted may feed the wiki, not flood it."""

    def __init__(self, config: Config, name: str):
        self.path, self.name, self.day = config.state_dir / "collect.json", name, now().strftime("%Y-%m-%d")
        self.data = read_json(self.path, {}) or {}
        entry = self.data.get(name) if isinstance(self.data.get(name), dict) else {}
        self.count = int(entry.get("count", 0)) if entry.get("day") == self.day else 0

    @property
    def left(self) -> int:
        return max(PER_DAY - self.count, 0)

    def use(self) -> None:
        self.count += 1
        write_json(self.path, {**self.data, self.name: {"day": self.day, "count": self.count}})


def _accept_apart(config: Config, name: str, data: bytes) -> Optional[bool]:
    """In a process of its own, with little time and memory: a text written to be slow to read stops there."""
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parent.parent)}
    if config.path:
        env["MEMEX_CONFIG"] = str(config.path)
    proc = subprocess.run(
        [sys.executable, "-m", "memex", "accept-segment", name], input=data, capture_output=True, timeout=ACCEPT_S, env=env,
    )
    return {0: True, 10: False}.get(proc.returncode)


def accept_main(config: Config, name: str, data: bytes) -> int:
    """`memex accept-segment`: 0 stored, 10 already here, 11 refused."""
    import resource

    resource.setrlimit(resource.RLIMIT_CPU, (ACCEPT_S, ACCEPT_S))
    resource.setrlimit(resource.RLIMIT_AS, (1 << 30, 1 << 30))
    if segment_mod.safe_token(name) != name:
        return 11
    try:
        result = accept(config, name, UNTRUSTED + name, data)
    except Exception:
        return 11
    return 11 if result is None else 0 if result else 10


def accept(config: Config, name: str, device: str, data: bytes) -> Optional[bool]:
    """Rewrites one segment under our own rules. None when it is not a segment, False when it is already here."""
    if len(data) > MAX_FILE or max((len(line) for line in data.split(b"\n")), default=0) > MAX_LINE:
        return None
    with tempfile.TemporaryDirectory(prefix="memex-collect-") as tmp:
        path = Path(tmp) / "segment.md"
        path.write_bytes(data)
        seg = segment_mod.load(path)
    if not seg.user_chars:
        return None                               # nobody spoke: it could only fill the store
    redact = Redactor(config.list("MEMEX_REDACT_EXTRA"), config.bool("MEMEX_REDACT_EMAILS"))

    def short(value, size: int = 200) -> str:
        return redact(plain(value, size))[:size]

    today = now()
    for message in seg.messages:
        message.text = redact(message.text)
        message.ts = None
    seg.device = device
    seg.source = segment_mod.safe_token(seg.source, "unknown")[:30]
    seg.session = f"{name}-{segment_mod.safe_token(seg.session)}"[:100]
    seg.seq = min(max(int(seg.seq), 1), 99999)
    # A date decides where the session is written down and in which order: not further than a year back, never ahead.
    if not today - timedelta(days=366) <= seg.started <= today + timedelta(hours=1):
        seg.started = today
    if not seg.started <= seg.ended <= today + timedelta(hours=1):
        seg.ended = seg.started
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
    try:
        head = run(["git", "-C", wiki, "rev-parse", "main"]).stdout.strip()
    except CommandError:
        return []
    for name, host in targets(config):
        if done.get(name) == head:
            continue
        try:
            _ssh(config, host, ["wiki"], copy_of(wiki))
            done[name] = head
        except (OSError, subprocess.SubprocessError, CommandError) as exc:
            report.append(f"{name}: the copy of the wiki was not updated ({plain(exc, 160)})")
    write_json(path, done)
    return report
