"""The decision log: what the agents decided in the person's place, and why.

One file per machine, JSON lines, append-only. The program writes it, never a
model: a model only supplies a reason, which is quoted as text. An entry is
written before the action (`open`) and completed after it (`close`): when the
first write fails, the action does not happen. Each line carries the digest of
the line before it, so that an edited or removed line shows.

The format is shared with other tools (the same fields, the same chaining), so
that one reader can show several logs together.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Iterator, Optional

from .redact import Redactor
from .util import iso

VERSION = 1
MAX_TEXT = 1200
ACTIONS = {"accept", "hold", "reject", "undo", "apply", "record", "quarantine", "silent", "alert", "unavailable"}


def _canonical(entry: dict) -> bytes:
    return json.dumps({k: v for k, v in entry.items() if k != "hash"}, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":")).encode("utf-8")


def digest(entry: dict) -> str:
    return hashlib.sha256(_canonical(entry)).hexdigest()


def _clean(value: Any) -> Any:
    """Text that fits on one line, without secrets and without control characters."""
    if isinstance(value, str):
        text = "".join(c if c.isprintable() else " " for c in Redactor()(value))
        return " ".join(text.split())[:MAX_TEXT]
    if isinstance(value, (list, tuple)):
        return [_clean(item) for item in list(value)[:40]]
    if isinstance(value, dict):
        return {str(k)[:60]: _clean(v) for k, v in list(value.items())[:40]}
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return _clean(str(value))


class LogError(OSError):
    """The log cannot be written: whoever wanted to decide must stop."""


class DecisionLog:
    def __init__(self, path: Path, host: str):
        self.path, self.host = Path(path), host

    # ── writing ───────────────────────────────────────────────────────────
    def _append(self, entry: dict) -> int:
        """Raises LogError when it cannot be written: the caller must then not act."""
        try:
            return self._write(entry)
        except LogError:
            raise
        except (OSError, ValueError, KeyError) as exc:
            raise LogError(f"the decision log cannot be written ({self.path}): {exc}") from exc

    def _write(self, entry: dict) -> int:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "r+b") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            last = _last_line(handle)
            if last is None:
                seq, prev = 1, ""
            else:
                seq, prev = int(last["seq"]) + 1, str(last["hash"])
            full = {"v": VERSION, "seq": seq, "at": iso(), "host": self.host, **entry, "prev": prev}
            full["hash"] = digest(full)
            handle.seek(0, os.SEEK_END)
            handle.write(json.dumps(full, ensure_ascii=False, sort_keys=True).encode("utf-8") + b"\n")
            handle.flush()
            os.fsync(handle.fileno())
        return seq

    def open(self, actor: str, action: str, subject: str, why: str = "", **details: Any) -> int:
        """Before acting. Returns the number to give to `close`."""
        assert action in ACTIONS, action
        return self._append({
            "actor": _clean(actor), "action": action, "subject": _clean(subject), "why": _clean(why),
            "details": _clean(details),
        })

    def close(self, of: int, result: str, **details: Any) -> None:
        self._append({"of": of, "result": _clean(result), "details": _clean(details)})

    def record(self, actor: str, action: str, subject: str, why: str = "", result: str = "", **details: Any) -> int:
        """A decision that has no action of its own to wait for."""
        assert action in ACTIONS, action
        return self._append({
            "actor": _clean(actor), "action": action, "subject": _clean(subject), "why": _clean(why),
            "details": _clean(details), "result": _clean(result or "done"),
        })

    # ── reading ───────────────────────────────────────────────────────────
    def entries(self) -> Iterator[dict]:
        yield from read(self.path)

    def decisions(self) -> list[dict]:
        """One item per decision, with its outcome."""
        return merge(self.entries())

    def verify(self) -> list[str]:
        return verify(self.path)


def _last_line(handle) -> Optional[dict]:
    handle.seek(0, os.SEEK_END)
    size = handle.tell()
    if not size:
        return None
    block = min(size, 1 << 20)
    handle.seek(size - block)
    tail = handle.read(block)
    if not tail.endswith(b"\n"):
        # The machine stopped in the middle of a write: the torn line stays, and shows, but does not block.
        handle.seek(0, os.SEEK_END)
        handle.write(b"\n")
        handle.flush()
    for line in reversed(tail.split(b"\n")):
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict) and "seq" in value and "hash" in value:
            return value
    if size <= block and tail.count(b"\n") == 0:
        return None                # the very first write was cut short: there is nothing before it to continue
    raise LogError("the decision log is unreadable: nothing can be added to it")


def read(path: Path) -> Iterator[dict]:
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                try:
                    value = json.loads(line)
                except ValueError:
                    continue
                if isinstance(value, dict):
                    yield value
    except OSError:
        return


def merge(entries: Iterator[dict]) -> list[dict]:
    found: dict[tuple, dict] = {}
    for entry in entries:
        if "of" in entry:
            target = found.get((entry.get("host"), entry["of"]))
            if target is not None:
                target["result"] = entry.get("result", "")
                target["closed"] = entry.get("at", "")
                target["details"] = {**target.get("details", {}), **(entry.get("details") or {})}
            continue
        if entry.get("actor"):
            found[(entry.get("host"), entry.get("seq"))] = dict(entry)
    for item in found.values():
        item.setdefault("result", "unknown: the program stopped before writing the outcome")
    return list(found.values())


def verify(path: Path) -> list[str]:
    """What is wrong with a log: a torn or edited line, a gap. An empty list means the chain is intact."""
    problems: list[str] = []
    previous: Optional[dict] = None
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            lines = handle.read().split("\n")
    except FileNotFoundError:
        return []
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
            if not isinstance(entry, dict):
                raise ValueError
        except ValueError:
            problems.append(f"line {number}: unreadable")
            continue
        if entry.get("hash") != digest(entry):
            problems.append(f"line {number}: modified after it was written")
        if entry.get("prev", "") != (previous or {}).get("hash", ""):
            problems.append(f"line {number}: does not follow the line before it")
        if entry.get("seq") != ((previous or {}).get("seq") or 0) + 1:
            problems.append(f"line {number}: numbering broken")
        previous = entry
    return problems


def extends(old: bytes, new: bytes) -> bool:
    """Whether `new` is `old` with lines added: a copy kept elsewhere shows a truncated log."""
    return new.startswith(old)


def since(value: str) -> str:
    """`7d`, `12h` or a date, as the oldest timestamp wanted. An empty string when nothing is asked."""
    import datetime as dt
    import re

    match = re.fullmatch(r"(\d{1,4})([dh])", value.strip())
    if match:
        unit = {"d": "days", "h": "hours"}[match.group(2)]
        return iso(dt.datetime.now(dt.timezone.utc) - dt.timedelta(**{unit: int(match.group(1))}))
    return value.strip()
