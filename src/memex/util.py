"""Shared utilities: time, atomic files, locks, subprocesses."""
from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import select
import signal
import subprocess
import sys
import tempfile
import time
import unicodedata
from pathlib import Path
from typing import Any, Iterator, Optional, Sequence

from . import i18n

UTC = dt.timezone.utc


def now() -> dt.datetime:
    return dt.datetime.now(UTC)


def iso(ts: Optional[dt.datetime] = None) -> str:
    ts = ts or now()
    return ts.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(value: Any) -> Optional[dt.datetime]:
    """Accepts ISO 8601 (with Z), or an epoch in seconds or milliseconds."""
    if value is None or value == "":
        return None
    if isinstance(value, dt.datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, (int, float)):
        seconds = value / 1000.0 if value > 1e11 else float(value)
        try:
            return dt.datetime.fromtimestamp(seconds, UTC)
        except (OverflowError, OSError, ValueError):
            return None
    text = str(value).strip()
    if re.fullmatch(r"\d+(\.\d+)?", text):
        return parse_ts(float(text))
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def local_tz(name: str):
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(name)
    except Exception:
        return UTC


def atomic_write(path: Path, data: str | bytes, mode: int = 0o644) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = data.encode("utf-8") if isinstance(data, str) else data
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path: Path, value: Any) -> None:
    atomic_write(path, json.dumps(value, ensure_ascii=False, indent=1, sort_keys=True) + "\n")


def append_line(path: Path, line: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(line.rstrip("\n") + "\n")


class LockBusy(RuntimeError):
    pass


@contextlib.contextmanager
def file_lock(path: Path, wait: bool = False) -> Iterator[None]:
    """Exclusive inter-process lock. `wait=False` raises LockBusy if it is already held."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a+")
    try:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError as exc:
            raise LockBusy(str(path)) from exc
        yield
    finally:
        with contextlib.suppress(OSError):
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        fh.close()


class CommandError(RuntimeError):
    def __init__(self, cmd: Sequence[str], returncode: int, stdout: str, stderr: str):
        self.cmd, self.returncode, self.stdout, self.stderr = list(cmd), returncode, stdout, stderr
        tail = (stderr or stdout or "").strip()[-600:]
        super().__init__(f"{' '.join(map(str, cmd))!r} failed ({returncode}): {tail}")


def run(
    cmd: Sequence[str],
    cwd: Optional[Path] = None,
    env: Optional[dict] = None,
    input: Optional[str | bytes] = None,
    timeout: Optional[float] = None,
    check: bool = True,
    binary: bool = False,
) -> subprocess.CompletedProcess:
    full_env = dict(os.environ)
    if env:
        full_env.update({k: str(v) for k, v in env.items()})
    proc = subprocess.run(
        [str(c) for c in cmd],
        cwd=str(cwd) if cwd else None,
        env=full_env,
        input=input,
        capture_output=True,
        timeout=timeout,
        **({} if binary else {"encoding": "utf-8", "errors": "replace"}),
    )
    if check and proc.returncode != 0:
        out = proc.stdout if not binary else proc.stdout.decode("utf-8", "replace")
        err = proc.stderr if not binary else proc.stderr.decode("utf-8", "replace")
        raise CommandError(cmd, proc.returncode, out, err)
    return proc


class TooMuch(OSError):
    """A program answered more than it may."""


def run_bounded(cmd: Sequence[str], data: bytes, limit: int, timeout: float, env: Optional[dict] = None) -> tuple[int, bytes, bytes]:
    """Runs a command that talks to a machine that may be hostile: what it answers is read up to a limit, then it is stopped."""
    import threading

    proc = subprocess.Popen([str(c) for c in cmd], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                            start_new_session=True)
    errors: list[bytes] = []

    def stop() -> None:
        """The command and whatever it started: one of its children may hold the pipes."""
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)

    def feed() -> None:
        try:
            proc.stdin.write(data)
            proc.stdin.close()
        except OSError:
            pass

    def drain() -> None:
        errors.append(proc.stderr.read(20_000))
        while proc.stderr.read(65_536):
            pass

    timer = threading.Timer(timeout, stop)
    threads = [threading.Thread(target=feed, daemon=True), threading.Thread(target=drain, daemon=True)]
    timer.start()
    try:
        for thread in threads:
            thread.start()
        # Read without trusting the pipe to close: whatever holds it, the time is ours.
        out, deadline, fd = bytearray(), time.monotonic() + timeout, proc.stdout.fileno()
        while True:
            ready, _, _ = select.select([fd], [], [], max(deadline - time.monotonic(), 0))
            if not ready:
                raise subprocess.TimeoutExpired(cmd[0], timeout)
            block = os.read(fd, 65_536)
            if not block:
                break
            out += block
            if len(out) > limit:
                raise TooMuch("the answer is too large")
        out = bytes(out)
        code = proc.wait(timeout=max(deadline - time.monotonic(), 1))
        threads[1].join(2)
        if not timer.is_alive() and code < 0:
            raise subprocess.TimeoutExpired(cmd[0], timeout)
        return code, out, b"".join(errors)
    finally:
        timer.cancel()
        stop()
        proc.wait()
        for thread in threads:
            thread.join(2)
        for stream, thread in ((proc.stdout, None), (proc.stderr, threads[1]), (proc.stdin, threads[0])):
            if thread is None or not thread.is_alive():       # closing under a blocked reader would block here too
                with contextlib.suppress(OSError, ValueError):
                    stream.close()


def plain(text: Any, limit: int = 200) -> str:
    """One line of printable characters: what comes from elsewhere must not steer a terminal."""
    return " ".join("".join(c if c.isprintable() else " " for c in str(text)).split())[:limit]


def slugify(text: str, fallback: str = "x") -> str:
    norm = unicodedata.normalize("NFKD", text or "")
    norm = "".join(ch for ch in norm if not unicodedata.combining(ch)).lower()
    norm = re.sub(r"[^a-z0-9]+", "-", norm).strip("-")
    return norm or fallback


def safe_filename(text: str, max_len: int = 80) -> str:
    """A readable file name (accents kept) without the characters Obsidian forbids."""
    cleaned = re.sub(r'[\\/:*?"<>|#^\[\]]+', " ", text or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return (cleaned[:max_len].rstrip(" .")) or i18n.current().t("name.untitled")


def truncate_middle(text: str, limit: int, label: str = "truncated") -> str:
    if limit <= 0 or len(text) <= limit:
        return text
    head = int(limit * 0.7)
    tail = max(limit - head, 0)
    cut = len(text) - head - tail
    return f"{text[:head]}\n[… {label}: {cut} characters …]\n{text[len(text) - tail:] if tail else ''}"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 16), b""):
            digest.update(block)
    return digest.hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def tilde(path: str | Path) -> str:
    """Replaces the home directory with ~ (segments do not carry the user name)."""
    text = str(path)
    home = str(Path.home())
    return "~" + text[len(home):] if text == home or text.startswith(home + os.sep) else text


def split_list(value: str) -> list[str]:
    return [item.strip() for item in re.split(r"[,\n]", value or "") if item.strip()]


def eprint(*args: Any) -> None:
    print(*args, file=sys.stderr, flush=True)
