"""What a session of an untrusted machine may change by itself: nothing, unless an outside check says so.

`MEMEX_GUARD_CMD` receives the change as JSON on its standard input and answers
`{"verdict": "ok" | "hold", "why": "…"}`. No command, no answer, an answer that
cannot be read, a failure or a delay: the change waits for the person.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
from pathlib import Path

from .agent import AgentError, parse_json_reply
from .segment import Segment

MAX_DIFF = 120_000


def check(server, path: Path, base: str, seg: Segment, device: str, pages: list[str], summary: str) -> tuple[bool, str]:
    command = server.config.get("MEMEX_GUARD_CMD").strip()
    if not command:
        return False, "no MEMEX_GUARD_CMD: nothing from an untrusted machine is applied without you"
    server.repo.stage_all(path)
    diff = server.repo.git_raw("diff", "--cached", "--no-color", "--no-renames", "--text", base, "--", *pages, cwd=path)
    if len(diff) > MAX_DIFF:
        return False, f"too long to be checked ({len(diff)} characters)"
    request = json.dumps({
        "device": device, "segment": seg.id, "title": seg.title, "summary": summary, "project": seg.project_name, "pages": pages, "diff": diff,
    }, ensure_ascii=False)
    proc = None
    try:
        proc = subprocess.Popen(
            ["sh", "-c", command], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            errors="replace", start_new_session=True, cwd=str(Path.home()),
        )
        out, err = proc.communicate(request, timeout=max(server.config.int("MEMEX_GUARD_TIMEOUT_S"), 1))
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
        proc.communicate()
        return False, "the check did not answer in time"
    except OSError as exc:
        return False, f"the check could not run: {exc.strerror}"
    if proc.returncode != 0:
        return False, "the check failed: " + " ".join((err or out).split())[-200:]
    try:
        answer = parse_json_reply(out)
    except AgentError:
        return False, "the check gave an answer that cannot be read"
    why = " ".join(str(answer.get("why") or "").split())[:600]
    if answer.get("verdict") == "ok":
        return True, why or "checked"
    return False, why or "the check asks for you"
