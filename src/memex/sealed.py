"""Sealing: what leaves for the common store, so that its server can neither read it nor forge it.

Encrypt then authenticate, with standard pieces only: AES-256-CTR by `openssl`
(the key goes through a pipe, never on a command line), then HMAC-SHA256 over
the whole, with the name of the file. The two keys are derived from the shared
key by HKDF. A file that was changed, cut, or stored under another name does
not open. Nothing is decrypted before the check has passed.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import stat
import subprocess
import threading
import zlib
from pathlib import Path

MAGIC = b"memex-sealed-1\n"
MAX_PLAIN = 256 * 1024 * 1024


class SealError(RuntimeError):
    pass


def new_key() -> str:
    return secrets.token_hex(32)


def load_key(path: Path) -> bytes:
    path = Path(path)
    try:
        info = os.lstat(path)
        text = path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError) as exc:
        raise SealError(f"the key of the common store cannot be read: {path}") from exc
    if not stat.S_ISREG(info.st_mode):
        raise SealError(f"{path} is not an ordinary file")
    if info.st_mode & 0o077:
        raise SealError(f"{path} is readable by others: chmod 600 {path}")
    if not re.fullmatch(r"[0-9a-f]{64}", text):
        raise SealError(f"{path} does not hold a key (64 hexadecimal digits: `memex store new-key`)")
    return bytes.fromhex(text)


def _derive(key: bytes, purpose: str) -> bytes:
    prk = hmac.new(b"memex-store-v1", key, hashlib.sha256).digest()
    return hmac.new(prk, purpose.encode() + b"\x01", hashlib.sha256).digest()


def _openssl(decrypt: bool, secret: bytes, data: bytes) -> bytes:
    """`openssl enc` with the secret on a file descriptor of its own. A random salt makes every message different."""
    reader, writer = os.pipe()
    try:
        command = ["openssl", "enc", "-d" if decrypt else "-e", "-aes-256-ctr", "-md", "sha256", "-pbkdf2", "-iter", "10000",
                   "-salt", "-pass", f"fd:{reader}"]
        try:
            proc = subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, pass_fds=(reader,),
            )
        except OSError as exc:
            raise SealError("openssl is not installed") from exc
        os.close(reader)
        reader = -1
        threading.Thread(target=_feed, args=(writer, secret.hex().encode() + b"\n"), daemon=True).start()
        writer = -1
        out, err = proc.communicate(data, timeout=300)
    finally:
        for fd in (reader, writer):
            if fd >= 0:
                os.close(fd)
    if proc.returncode != 0:
        raise SealError("openssl failed: " + err.decode("utf-8", "replace").strip()[-200:])
    return out


def _feed(fd: int, data: bytes) -> None:
    try:
        os.write(fd, data)
    except OSError:
        pass
    finally:
        os.close(fd)


def _tag(key: bytes, name: str, body: bytes) -> bytes:
    raw = name.encode("utf-8")
    return hmac.new(_derive(key, "authenticate"), MAGIC + len(raw).to_bytes(4, "big") + raw + body, hashlib.sha256).digest()


def seal(key: bytes, name: str, data: bytes) -> bytes:
    body = _openssl(False, _derive(key, "encrypt"), zlib.compress(data, 6))
    return MAGIC + _tag(key, name, body) + body


def unseal(key: bytes, name: str, blob: bytes) -> bytes:
    start = len(MAGIC)
    if not blob.startswith(MAGIC) or len(blob) < start + 32:
        raise SealError(f"{name}: not a sealed file")
    tag, body = blob[start:start + 32], blob[start + 32:]
    if not hmac.compare_digest(tag, _tag(key, name, body)):
        raise SealError(f"{name}: changed since it was written, or sealed with another key")
    inflater = zlib.decompressobj()
    data = inflater.decompress(_openssl(True, _derive(key, "encrypt"), body), MAX_PLAIN)
    if inflater.unconsumed_tail or not inflater.eof:
        raise SealError(f"{name}: too large once decompressed")
    return data


def hidden_name(key: bytes, *parts: str) -> str:
    """A stable name that says nothing: the server does not learn when, where or with what you worked."""
    return hmac.new(_derive(key, "name"), "\0".join(parts).encode("utf-8"), hashlib.sha256).hexdigest()[:40]
