"""Several trusted machines working on the same wiki, through a server that can read none of it.

Every machine holds the whole wiki and runs the agents. The store only carries:
sealed segments waiting to be processed, sealed pieces of the wiki's git
history, and one sealed `head` that says where the history stands. There is no
main machine: the first one to publish wins, and the other one throws its run
away, takes the new version and starts again.

A machine refuses a version that does not continue the last one it knows, so
that the server cannot bring the past back to a machine that is up to date.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

from . import segment as segment_mod
from .config import Config
from .decisions import extends
from .gate import archive_path
from .sealed import SealError, hidden_name, load_key, seal, unseal
from .util import CommandError, TooMuch, atomic_write, eprint, iso, now, parse_ts, plain, read_json, run, run_bounded, write_json

KNOWN = "refs/memex/published"
REVIEWS = "refs/heads/memex/review-"
LEASE_S = 1800
MAX_ANSWER = 70 * 1024 * 1024
PIECE = 40 * 1024 * 1024                 # a larger bundle travels in several files
COMPACT_AFTER = 60
REPAIR_STEP = 100_000


class StoreError(RuntimeError):
    """The store cannot be reached, or what it holds cannot be trusted."""


class Conflict(StoreError):
    """Another machine published first."""


class Store:
    def __init__(self, config: Config, repo, decisions=None):
        self.config, self.repo, self.decisions = config, repo, decisions
        self.state_path = config.state_dir / "store.json"
        self._key: Optional[bytes] = None
        self._leased = 0.0

    @property
    def enabled(self) -> bool:
        return bool(self.config.get("MEMEX_STORE").strip())

    @property
    def key(self) -> bytes:
        if self._key is None:
            try:
                self._key = load_key(self.config.path_value("MEMEX_STORE_KEY_FILE"))
            except SealError as exc:
                raise StoreError(str(exc)) from exc
        return self._key

    def state(self) -> dict:
        data = read_json(self.state_path, {})
        return data if isinstance(data, dict) else {}

    # ── talking to the server ─────────────────────────────────────────────
    def _call(self, words: list[str], data: Optional[bytes] = None) -> subprocess.CompletedProcess:
        target = self.config.get("MEMEX_STORE").strip()
        remote = " ".join(shlex.quote(word) for word in ["memex-store", *words])
        timeout = max(self.config.int("MEMEX_NET_TIMEOUT_S"), 5) * 3
        env = dict(os.environ)
        if target.startswith("dir:"):          # a folder of this machine, or a mounted one: trial and tests
            command = [sys.executable, str(Path(__file__).with_name("storegate.py")), "--root",
                       str(Path(target[4:]).expanduser()), "--device", self.config.device]
            env["SSH_ORIGINAL_COMMAND"] = remote
        else:
            command = [self.config.get("MEMEX_SSH_CMD") or "ssh", *shlex.split(self.config.get("MEMEX_STORE_SSH_OPTS")), "--", target, remote]
        try:
            code, out, err = run_bounded(command, data or b"", MAX_ANSWER, timeout, env)
        except TooMuch as exc:
            raise StoreError("the common store answers too much") from exc
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise StoreError(f"the common store does not answer ({type(exc).__name__})") from exc
        return subprocess.CompletedProcess(command, code, out, err)

    def _fail(self, proc: subprocess.CompletedProcess) -> StoreError:
        return StoreError("common store: " + (plain(proc.stderr.decode("utf-8", "replace"), 200) or f"exit {proc.returncode}"))

    def get(self, name: str) -> Optional[bytes]:
        proc = self._call(["get", name])
        if proc.returncode == 3:
            return None
        if proc.returncode != 0:
            raise self._fail(proc)
        return proc.stdout

    def put(self, name: str, expected: str, blob: bytes) -> None:
        proc = self._call(["put", name, expected], blob)
        if proc.returncode == 4:
            raise Conflict("another machine wrote first")
        if proc.returncode != 0:
            raise self._fail(proc)

    def list(self, kind: str) -> list[str]:
        proc = self._call(["list", kind])
        if proc.returncode != 0:
            raise self._fail(proc)
        return proc.stdout.decode("utf-8", "replace").split()

    def ping(self) -> str:
        proc = self._call(["ping"])
        if proc.returncode != 0:
            raise self._fail(proc)
        return proc.stdout.decode("utf-8", "replace").strip()

    def _open(self, name: str, blob: bytes) -> bytes:
        try:
            return unseal(self.key, name, blob)
        except SealError as exc:
            raise StoreError(f"common store: {exc}") from exc

    def _open_json(self, name: str, blob: bytes) -> dict:
        try:
            value = json.loads(self._open(name, blob))
        except ValueError as exc:
            raise StoreError(f"common store: {name} is unreadable") from exc
        if not isinstance(value, dict):
            raise StoreError(f"common store: {name} is unreadable")
        return value

    def _seal(self, name: str, data: bytes) -> bytes:
        try:
            return seal(self.key, name, data)
        except SealError as exc:
            raise StoreError(str(exc)) from exc

    def _seal_json(self, name: str, value: dict) -> bytes:
        return self._seal(name, json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8"))

    # ── who is working ────────────────────────────────────────────────────
    def acquire(self) -> str:
        """Only a courtesy, to avoid doing the same work twice: what protects the wiki is the check in `publish`."""
        blob = self.get("lease")
        lease = self._lease_of(blob)
        if lease:
            until = parse_ts(lease.get("until"))
            if lease.get("by") != self.config.device and until and 0 < until.timestamp() - time.time() <= LEASE_S + 60:
                return f"{lease.get('by')} is working on the wiki"
        try:
            self._lease(blob, LEASE_S)
        except Conflict:
            return "another machine is starting to work on the wiki"
        return ""

    def _lease_of(self, blob: Optional[bytes]) -> dict:
        """A lease that cannot be read protects nothing and must stop nobody."""
        try:
            return self._open_json("lease", blob) if blob is not None else {}
        except StoreError:
            return {}

    def _lease(self, current: Optional[bytes], seconds: int) -> None:
        import datetime as dt

        until = iso(now() + dt.timedelta(seconds=seconds))
        expected = hashlib.sha256(current).hexdigest() if current is not None else "absent"
        self.put("lease", expected, self._seal_json("lease", {"by": self.config.device, "until": until}))
        self._leased = time.time()

    def renew(self) -> None:
        if not self._leased or time.time() - self._leased < LEASE_S / 6:
            return
        try:
            blob = self.get("lease")
            if self._lease_of(blob).get("by") == self.config.device:
                self._lease(blob, LEASE_S)
        except StoreError:
            pass

    def release(self) -> None:
        if not self._leased:
            return
        self._leased = 0.0
        try:
            blob = self.get("lease")
            if self._lease_of(blob).get("by") == self.config.device:
                self._lease(blob, 0)
        except StoreError:
            pass
        self._leased = 0.0

    # ── the wiki ──────────────────────────────────────────────────────────
    def _head(self) -> tuple[Optional[bytes], Optional[dict]]:
        blob = self.get("head")
        if blob is None:
            return None, None
        doc = self._open_json("head", blob)
        ok = (
            isinstance(doc.get("generation"), int) and doc["generation"] > 0 and _commit(doc.get("head"))
            and isinstance(doc.get("bundles"), list) and all(isinstance(b, str) for b in doc["bundles"])
            and isinstance(doc.get("refs"), dict)
            and all(str(r).startswith(REVIEWS) and _commit(c) for r, c in doc["refs"].items())
            and isinstance(doc.get("repaired", 0), int)
        )
        if not ok:
            raise StoreError("common store: the head is unreadable")
        return blob, doc

    def pull(self) -> bool:
        """Brings the local wiki to the published version. Returns whether it changed."""
        state = self.state()
        blob, doc = self._head()
        if doc is None:
            if state.get("generation"):
                raise StoreError("the common store lost its head: `memex store repair` publishes this machine's copy")
            return False
        known = int(state.get("generation") or 0)
        if doc["generation"] < known:
            raise StoreError(
                f"the common store went back in time (version {doc['generation']}, {known} is known here): nothing taken"
            )
        if doc["generation"] == known and doc["head"] != state.get("head"):
            raise StoreError("the common store holds another version under the same number: nothing taken")
        fresh = not self.repo.exists()
        if fresh:
            self._create()
        if fresh or doc["generation"] > known or not self._has(doc["head"]):
            # The folder of the wiki may have been removed: its history is fetched again, what is known about versions stays.
            lost = fresh or not (state.get("head") and self._has(state["head"]))
            self._fetch(doc, {} if lost else state)
            if lost:
                state = {**state, "head": ""}
            if state.get("head") and not self._is_ancestor(state["head"], doc["head"]):
                if int(doc.get("repaired") or 0) <= known:
                    raise StoreError("the common store announces a version that does not continue the one known here: nothing taken")
                # Sealed by a trusted machine that was behind when the server lost the head: what only this machine had is done again.
                self.redo(state["head"], doc["head"])
        self._align(doc["head"], known == 0 and not fresh)
        if self.repo.head("main") == doc["head"]:        # otherwise a review of ours may still be waiting to be published
            self._refs(doc["refs"])
        self._drop_incoming(keep=set())
        self.repo.git("update-ref", KNOWN, doc["head"])
        write_json(self.state_path, {
            "generation": doc["generation"], "head": doc["head"], "bundles": doc["bundles"],
            "digest": hashlib.sha256(blob).hexdigest() if blob else "", "refs": doc["refs"], "at": iso(),
            "repaired": int(doc.get("repaired") or 0),
        })
        return doc["head"] != state.get("head")

    def _create(self) -> None:
        self.repo.dir.mkdir(parents=True, exist_ok=True)
        self.repo.git("init", "--quiet", "-b", "main")
        self.repo.git("config", "user.name", "memex")
        self.repo.git("config", "user.email", "memex@localhost")
        self.repo.git("config", "gc.auto", "200")

    def _has(self, commit: str) -> bool:
        return run(["git", "-C", self.repo.dir, "cat-file", "-e", f"{commit}^{{commit}}"], check=False).returncode == 0

    def _is_ancestor(self, older: str, newer: str) -> bool:
        return run(["git", "-C", self.repo.dir, "merge-base", "--is-ancestor", older, newer], check=False).returncode == 0

    def _fetch(self, doc: dict, state: dict) -> None:
        have = set(state.get("bundles") or [])
        with tempfile.TemporaryDirectory(prefix="memex-store-") as tmp:
            for name in doc["bundles"]:
                if name in have:
                    continue
                path = Path(tmp) / "piece.bundle"
                with open(path, "wb") as handle:
                    for part in _parts(name):
                        blob = self.get(f"bundle/{part}")
                        if blob is None:
                            raise StoreError(
                                "the common store lost a piece of the history: `memex store repair` from a machine that is up to date"
                            )
                        handle.write(self._open(f"bundle/{part}", blob))
                try:
                    self.repo.git(
                        "-c", "transfer.fsckObjects=true", "fetch", "--quiet", "--no-tags", "--force", str(path),
                        "+refs/heads/*:refs/memex/incoming/*",
                    )
                except CommandError as exc:
                    raise StoreError(f"a piece of the history cannot be read: {str(exc)[-200:]}") from exc
        missing = [c for c in (doc["head"], *doc["refs"].values()) if not self._has(c)]
        if missing:
            raise StoreError("the common store does not hold the version it announces: nothing taken")

    def redo(self, mine: str, theirs: str) -> None:
        """Puts back in the queue the sessions that only the abandoned version had, and has the vault read again from the common past."""
        eprint("memex: the common store was repaired from a machine that was behind; what only this machine had is done again.")
        before, after = self._ledger(mine), self._ledger(theirs)
        wanted = {i for i, entry in before.items() if i not in after}
        for item in self.config.archive.rglob("*.md") if wanted and self.config.archive.is_dir() else []:
            device = item.relative_to(self.config.archive).parts[0]
            if item.stem.split("_", 1)[-1] in wanted:
                target = self.config.inbox / device / item.name
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(item, target)
        base = self.repo.git("merge-base", mine, theirs, check=False)
        if base:
            from .vault import Vault, manifest_of, scan

            # The vault holds `mine`. What the person wrote there is an edit of the common past; what agents wrote is done again.
            written = set(self.repo.git("log", "--author=human", "--format=", "--name-only", f"{base}..{mine}").splitlines())
            old, left = manifest_of(self.repo, base), manifest_of(self.repo, mine)
            vault = Vault(self.config, self.repo.dir)
            here = scan(vault.dir) if vault.dir else {}
            manifest = {
                path: here[path] if here.get(path) == left.get(path) and path not in written else old.get(path, "") for path in here
            }
            write_json(vault.manifest_path, {path: digest for path, digest in manifest.items() if digest})

    def _ledger(self, commit: str) -> dict:
        found = {}
        for line in (self.repo.show(commit, ".memex/ledger.jsonl") or "").splitlines():
            try:
                entry = json.loads(line)
                found[entry["id"]] = entry
            except (ValueError, KeyError, TypeError):
                continue
        return found

    def _drop_incoming(self, keep: set) -> None:
        for line in self.repo.git("for-each-ref", "--format=%(objectname) %(refname)", "refs/memex/incoming").splitlines():
            commit, ref = line.split(" ", 1)
            if commit not in keep:
                self.repo.git("update-ref", "-d", ref)

    def _align(self, head: str, first: bool) -> None:
        """`main` becomes the published version, unless it already continues it."""
        main = self.repo.git("rev-parse", "--verify", "--quiet", "refs/heads/main", check=False)
        if main and self._is_ancestor(head, main):
            return
        if main and not self._is_ancestor(main, head):
            if first:
                raise StoreError(
                    "this machine already has another wiki: move it away (MEMEX_HOME) before joining the common one"
                )
            # A run that could not be published: kept aside, its segments are processed again.
            self.repo.git("update-ref", f"refs/memex/discarded/{now().strftime('%Y%m%dT%H%M%S')}-{secrets.token_hex(3)}", main)
        self.repo.git("checkout", "--quiet", "--force", "-B", "main", head)
        self.repo.git("clean", "-fdq")

    def _refs(self, refs: dict) -> None:
        local = self._reviews()
        for ref, commit in refs.items():
            if local.get(ref) != commit:
                self.repo.git("update-ref", ref, commit)
        for ref in set(local) - set(refs):
            if not self.repo.git("worktree", "list", "--porcelain").count(f"branch {ref}\n"):
                self.repo.git("update-ref", "-d", ref)

    def _reviews(self) -> dict[str, str]:
        out = self.repo.git("for-each-ref", "--format=%(refname) %(objectname)", "refs/heads/memex")
        return {r: c for r, c in (line.split(" ") for line in out.splitlines()) if r.startswith(REVIEWS)}

    def ahead(self) -> bool:
        state = self.state()
        return self.repo.head("main") != state.get("head") or self._reviews() != (state.get("refs") or {})

    def publish(self, force: bool = False, state: Optional[dict] = None) -> bool:
        """Makes the local version the common one. Raises Conflict when another machine was faster."""
        state, head, refs = state or self.state(), self.repo.head("main"), self._reviews()
        if not force and head == state.get("head") and refs == (state.get("refs") or {}):
            return False
        known = state.get("head") or ""
        if known and not self._is_ancestor(known, head):
            raise StoreError("the local wiki does not continue the published one")
        # A repair leaves room for the versions published by machines that are off: it must never take the number of one of them.
        generation = int(state.get("generation") or 0) + (REPAIR_STEP if force else 1)
        repaired = generation if force else int(state.get("repaired") or 0)
        bundles = list(state.get("bundles") or [])
        full = force or not known or len(bundles) >= COMPACT_AFTER
        name = f"{generation:09d}-{secrets.token_hex(8)}"
        data = self._bundle(head, refs, "" if full else known, state.get("refs") or {})
        if data is not None:
            count = max((len(data) + PIECE - 1) // PIECE, 1)
            entry = name if count == 1 else f"{name}:{count}"
            for number, part in enumerate(_parts(entry)):
                self.put(f"bundle/{part}", "absent", self._seal(f"bundle/{part}", data[number * PIECE:(number + 1) * PIECE]))
            bundles = [entry] if full else [*bundles, entry]
        doc = {"generation": generation, "head": head, "bundles": bundles, "refs": refs, "by": self.config.device, "at": iso()}
        if repaired:
            doc["repaired"] = repaired         # carried on: whoever comes back later must know that the history was cut
        blob = self._seal_json("head", doc)
        self.put("head", state.get("digest") or "absent", blob)
        self.repo.git("update-ref", KNOWN, head)
        write_json(self.state_path, {
            "generation": generation, "head": head, "bundles": bundles, "digest": hashlib.sha256(blob).hexdigest(),
            "refs": refs, "at": iso(), "repaired": repaired,
        })
        self.renew()
        return True

    def _bundle(self, head: str, refs: dict, known: str, old_refs: dict) -> Optional[bytes]:
        exclude = [f"^{known}"] if known else []
        exclude += [f"^{c}" for c in old_refs.values() if known and self._has(c)]
        names = ["refs/heads/main"] if not known or head != known else []
        names += [r for r, c in refs.items() if not known or old_refs.get(r) != c]
        # A branch that only points at what the others already have adds nothing to carry.
        names = [n for n in names if not known or self.repo.git("rev-list", "--max-count=1", n, *exclude)]
        if not names:
            return None
        with tempfile.TemporaryDirectory(prefix="memex-store-") as tmp:
            path = Path(tmp) / "piece.bundle"
            self.repo.git("bundle", "create", "--quiet", str(path), *names, *exclude)
            return path.read_bytes()

    def discard(self) -> None:
        """Throws away what could not be published."""
        head = self.state().get("head")
        if not head or not self._has(head):
            return
        main = self.repo.head("main")
        if main != head:
            self.repo.git("update-ref", f"refs/memex/discarded/{now().strftime('%Y%m%dT%H%M%S')}-{secrets.token_hex(3)}", main)
        self.repo.git("checkout", "--quiet", "--force", "-B", "main", head)
        self.repo.git("clean", "-fdq")
        self._refs(self.state().get("refs") or {})

    def repair(self) -> str:
        """The server lost or damaged the head: publishes this machine's copy over it, as a newer version."""
        blob = self.get("head")
        state = self.state()
        generation = int(state.get("generation") or 0)
        if blob is not None:
            try:
                doc = self._open_json("head", blob)
                if int(doc.get("generation") or 0) > generation:
                    return "The common store holds a newer version than this machine: run `memex server run` first."
            except (StoreError, ValueError, TypeError):
                pass
        state["digest"] = hashlib.sha256(blob).hexdigest() if blob is not None else "absent"
        self.publish(force=True, state=state)     # nothing is remembered here unless the store took it
        (self.config.state_dir / "store-segments.json").unlink(missing_ok=True)
        return f"Published version {self.state()['generation']} from this machine."

    # ── segments ──────────────────────────────────────────────────────────
    def _segments_known(self) -> set:
        data = read_json(self.config.state_dir / "store-segments.json", [])
        return set(data) if isinstance(data, list) else set()

    def exchange_segments(self, done: set) -> tuple[int, int]:
        """Sends the local segments and takes the ones of the other machines. Returns (sent, received)."""
        known, path = self._segments_known(), self.config.state_dir / "store-segments.json"
        remote = set(self.list("seg"))
        sent = received = 0
        for item in sorted(self.config.inbox.glob("*/*.md")) if self.config.inbox.is_dir() else []:
            device = item.parent.name
            hidden = hidden_name(self.key, device, item.name)
            if hidden not in remote:
                if self.config.untrusted(device) and not self._worth(item):
                    continue                      # one line in the journal here: not worth a place in the store
                doc = {"device": device, "name": item.name, "data": item.read_bytes().decode("utf-8", "replace")}
                try:
                    self.put(f"seg/{hidden}", "absent", self._seal_json(f"seg/{hidden}", doc))
                    sent += 1
                except Conflict:
                    pass
                except StoreError as exc:
                    if "full" not in str(exc):
                        raise
                    eprint(f"memex: {exc}; {item.name} is processed here without being shared first.")
                    continue
                remote.add(hidden)
            known.add(hidden)
        write_json(path, sorted(known))
        for hidden in sorted(remote - known):
            blob = self.get(f"seg/{hidden}")
            if blob is None:
                continue
            try:
                doc = self._open_json(f"seg/{hidden}", blob)
            except StoreError as exc:
                eprint(f"memex: {exc}")      # one bad file must not hide the others
                known.add(hidden)
                continue
            device, name = str(doc.get("device")), str(doc.get("name"))
            known.add(hidden)
            if len(known) % 20 == 0:
                write_json(path, sorted(known))
            if device != segment_mod.safe_token(device) or not segment_mod.valid_name(name) or hidden != hidden_name(self.key, device, name):
                continue
            places = [self.config.inbox / device / name, archive_path(self.config, device, name), self.config.quarantine / device / name]
            if any(p.exists() for p in places):
                continue
            data = str(doc.get("data"))
            identifier = name[:-3].split("_", 1)[-1]
            target = archive_path(self.config, device, name) if identifier in done else self.config.inbox / device / name
            atomic_write(target, data, 0o640)
            received += 1
        write_json(path, sorted(known))
        return sent, received

    def _worth(self, item: Path) -> bool:
        try:
            return segment_mod.load(item).user_chars >= self.config.int("MEMEX_MIN_USER_CHARS")
        except (ValueError, OSError):
            return False

    # ── decision logs ─────────────────────────────────────────────────────
    def logs(self) -> list[tuple[str, Path]]:
        found = [(self.config.device, self.config.state_dir / "decisions.jsonl")]
        for extra in self.config.list("MEMEX_STORE_LOGS"):
            name, _, path = extra.partition("=")
            if path and segment_mod.safe_token(name) == name:
                found.append((f"{self.config.device}-{name}", Path(os.path.expandvars(path)).expanduser()))
        return found

    def push_logs(self) -> list[str]:
        """A copy of this machine's logs. Returns what is wrong: a log shorter than its copy was cut."""
        problems = []
        for name, path in self.logs():
            try:
                data = path.read_bytes()
            except OSError:
                data = b""
            entry = f"log/{name}"
            blob = self.get(entry)
            try:
                copy = self._open(entry, blob) if blob is not None else b""
            except StoreError:
                problems.append(f"the copy of {path} in the common store is damaged: it is replaced")
                copy = b""
            if copy == data:
                continue
            if not extends(copy, data):
                problems.append(f"{path} was cut or changed: its copy in the common store is kept as it is")
                continue
            if data:
                self.put(entry, hashlib.sha256(blob).hexdigest() if blob is not None else "absent", self._seal(entry, data))
        return problems

    def pull_logs(self) -> dict[str, bytes]:
        found = {}
        for name in self.list("log"):
            blob = self.get(f"log/{name}")
            try:
                if blob is not None:
                    found[name] = self._open(f"log/{name}", blob)
            except StoreError as exc:
                eprint(f"memex: {exc}")
        return found


def _parts(entry: str) -> list[str]:
    """The files that carry one bundle."""
    name, _, count = entry.partition(":")
    return [f"{name}.{i}" for i in range(int(count))] if count.isdigit() and 0 < int(count) < 1000 else [name]


def _commit(value: Any) -> bool:
    return isinstance(value, str) and len(value) in (40, 64) and all(c in "0123456789abcdef" for c in value)
