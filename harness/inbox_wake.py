"""Durable coordinator inbox delivery; transport only, never orchestration.

Native user-input acknowledgment means delivered, not acted upon. Pending writes
retain one batch ID and are never blindly reissued as new native input.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import sys
import time
from pathlib import Path

_HARNESS_ROOT = str(Path(__file__).resolve().parent)
if _HARNESS_ROOT not in sys.path:
    sys.path.insert(0, _HARNESS_ROOT)

ROLES = ("validator", "orchestrator")


def folder(root: Path) -> Path:
    if root.is_symlink():
        raise ValueError("symlinked run")
    path = root / "inbox-wake"
    if path.is_symlink():
        raise ValueError("symlinked inbox transport")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def read(path: Path) -> dict:
    from persistent_lane import read as bounded_read

    return bounded_read(path)


def store(path: Path, value: dict) -> None:
    from persistent_lane import store as atomic_store

    atomic_store(path, value)


def batch_path(root: Path, recipient: str, identifier: str) -> Path:
    import re

    if recipient not in ROLES or not re.fullmatch(r"[a-f0-9]{64}", identifier):
        raise ValueError("invalid inbox batch binding")
    return folder(root) / "batches" / f"{recipient}-{identifier}.json"


def planned(root: Path, recipient: str, identifier: str) -> dict:
    value = read(batch_path(root, recipient, identifier))
    if value.get("recipient") != recipient or value.get("message_id") != identifier:
        raise ValueError("inbox batch binding changed")
    return value


def quarantine(root: Path, source: Path, offset: int, raw: bytes) -> None:
    """Retain an explicit corruption diagnostic; never rewrite source journal bytes."""
    directory = folder(root) / "quarantine"
    if directory.is_symlink():
        raise ValueError("symlinked quarantine directory")
    directory.mkdir(mode=0o700, exist_ok=True)
    record = {
        "source": str(source.relative_to(root)),
        "offset": offset,
        "length": len(raw),
        "digest": hashlib.sha256(raw).hexdigest(),
        "reason": "malformed complete JSON event; skipped, original bytes retained",
    }
    identifier = hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()
    path = directory / (identifier + ".json")
    if not path.exists():
        store(path, record)
        print(
            f"factory: quarantined malformed inbox event {record['source']} "
            f"at byte {offset}; diagnostic {path}",
            file=sys.stderr,
        )


def events(root: Path, recipient: str) -> list[dict]:
    """Read complete retained records, including completions before worker start."""
    import stat

    paths = [root / recipient / "inbox.jsonl", *sorted((root / "tmux-lanes").glob("*-exits.jsonl"))]
    result = []
    for path in paths:
        if any(p.is_symlink() for p in path.parents if p == root or root in p.parents):
            raise ValueError("symlinked event directory")
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            continue
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError("event journal is not regular")
            offset = 0
            while raw := stream.readline(1024 * 1024 + 1):
                if len(raw) > 1024 * 1024:
                    raise ValueError("oversized inbox event")
                if not raw.endswith(b"\n"):
                    break
                try:
                    row = json.loads(raw)
                    if not isinstance(row, dict):
                        raise ValueError("event is not an object")
                except (ValueError, UnicodeError):
                    quarantine(root, path, offset, raw)
                    offset += len(raw)
                    continue
                key = (
                    str(path.relative_to(root))
                    + ":"
                    + str(offset)
                    + ":"
                    + hashlib.sha256(raw).hexdigest()
                )
                identifier = hashlib.sha256(key.encode()).hexdigest()
                result.append(
                    {"id": identifier, "source": str(path.relative_to(root)), "record": row}
                )
                offset += len(raw)
    return result


def deliver(root: Path, recipient: str, identifier: str) -> dict:
    """Native adapter checks retained PID/start-time, session and available boundary."""
    import persistent_lane

    path = root / f"{recipient}-persistent.json"
    if not path.exists():
        return {
            "state": "unsupported",
            "detail": "no native coordinator stream; no terminal injection",
        }
    try:
        current = persistent_lane.inspect(root, recipient)
        if not current.get("session_id"):
            return {"state": "busy"}
        return persistent_lane.request(root, recipient, identifier, current["session_id"])
    except (OSError, ValueError, KeyError) as error:
        return {
            "state": "dead" if "exited" in str(error) or "stale" in str(error) else "blocked",
            "detail": str(error),
        }


def status(root: Path) -> dict:
    path = folder(root) / "state.json"
    return read(path) if path.exists() else {"status": "not-started", "recipients": {}}


def stop(root: Path) -> None:
    store(folder(root) / "stop.json", {"stopped": True})


def reopen(root: Path) -> Path | None:
    """Move an earlier stop aside, kept as evidence, so a restarted run's seats are woken again.

    Returns the kept record, or None when polling was never stopped. One rename, so a stop
    written meanwhile is either the one kept or stays in place; never overwrites a kept one."""
    base = folder(root)
    stop = base / "stop.json"
    for attempt in range(1000):
        kept = base / f"stop.resumed-{attempt}.json"
        if os.path.lexists(kept):
            continue
        try:
            os.rename(stop, kept)
        except FileNotFoundError:
            return None
        return kept
    raise ValueError("too many resumed inbox stop records")


def _sources(root: Path, recipient: str) -> list[Path]:
    # The sources dispatcher.observe reads for an inbox wait, named as its cursors name them.
    return [root / recipient / "inbox.jsonl", *(root / "tmux-lanes").glob("*-exits.jsonl")]


def hand_off(root: Path, recipient: str, cursors: dict) -> None:
    """Record that an inbox wait's output handed back everything before its cursors.

    Only a kickoff Validator's handoffs are recorded and read (run_lifecycle._kickoff_unattended):
    nothing else can tell when that outside conversation has received its notices."""
    path = folder(root) / f"{recipient}-handoff.json"
    # A background wait and a foreground poll may hand off at once: merge under a lock.
    fd = os.open(folder(root) / f"{recipient}-handoff.lock",
                 os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            done = read(path) if path.exists() else {}
        except (OSError, ValueError):
            done = {}
        for source in _sources(root, recipient):
            name = source.relative_to(root).as_posix()
            cursor, prior = cursors.get(name), done.get(name)
            if not isinstance(cursor, dict) or not isinstance(cursor.get("offset"), int):
                continue
            if (not isinstance(prior, dict) or prior.get("identity") != cursor.get("identity")
                    or not isinstance(prior.get("offset"), int)
                    or cursor["offset"] > prior["offset"]):
                done[name] = {"identity": cursor.get("identity"), "offset": cursor["offset"]}
        store(path, done)
    finally:
        os.close(fd)


def unhanded(root: Path, recipient: str) -> int:
    """Complete records no inbox wait has handed back, per hand_off. Opened like events()."""
    import stat

    try:
        done = read(folder(root) / f"{recipient}-handoff.json")
    except (OSError, ValueError):
        done = {}  # none yet, or unreadable: nothing was handed off, so every record counts
    total = 0
    for path in _sources(root, recipient):
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            continue
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("event journal is not regular")
            prior = done.get(path.relative_to(root).as_posix())
            offset = 0
            if (isinstance(prior, dict) and prior.get("identity") == [info.st_dev, info.st_ino]
                    and isinstance(prior.get("offset"), int)
                    and 0 <= prior["offset"] <= info.st_size):
                offset = prior["offset"]
            stream.seek(offset)
            while chunk := stream.read(1 << 20):
                total += chunk.count(b"\n")
    return total


def restore(root: Path, kept: Path) -> bool:
    """Put back a stop reopen() moved aside, for a start that then failed.

    False when a newer stop was written meanwhile: it stays, and the kept one remains as
    evidence. A link never replaces an existing stop."""
    try:
        os.link(kept, folder(root) / "stop.json", follow_symlinks=False)
    except FileExistsError:
        return False
    kept.unlink()
    return True


def stopped(root: Path) -> bool:
    """Whether inbox polling was explicitly stopped. Read-only: creates nothing."""
    if root.is_symlink():
        raise ValueError("symlinked run")
    path = root / "inbox-wake"
    if path.is_symlink():
        raise ValueError("symlinked inbox transport")
    return (path / "stop.json").exists()


def tick(root: Path, transport=None) -> dict:
    base = folder(root)
    fd = os.open(base / "owner.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"status": "owned"}
        return cycle(root, transport or deliver)
    finally:
        os.close(fd)


def cycle(root: Path, transport) -> dict:
    base = folder(root)
    state = status(root)
    if stopped(root):
        state["status"] = "stopped"
        store(base / "state.json", state)
        return state
    batches = base / "batches"
    if batches.is_symlink():
        raise ValueError("symlinked batch directory")
    batches.mkdir(mode=0o700, exist_ok=True)
    recipients = state.setdefault("recipients", {})
    for recipient in ROLES:
        seat = recipients.setdefault(recipient, {"consumed": [], "pending": None})
        if not seat["pending"]:
            known = set(seat["consumed"])
            pending: list[dict] = []
            size = 0
            for event in events(root, recipient):
                if event["id"] in known:
                    continue
                encoded = len(json.dumps(event, ensure_ascii=False).encode())
                if pending and size + encoded > 2 * 1024 * 1024:
                    break
                pending.append(event)
                size += encoded
                if len(pending) == 32:
                    break
            if not pending:
                seat["delivery"] = "idle"
                continue
            ids = [event["id"] for event in pending]
            identifier = hashlib.sha256(json.dumps([recipient, ids]).encode()).hexdigest()
            text = (
                "Factory retained inbox events. Handle each once; "
                "this receipt is delivery, not task acceptance. "
                "Read retained completion outputs before waiting for future changes.\n"
                + "\n".join(json.dumps(event, ensure_ascii=False) for event in pending)
            )
            batch = {
                "message_id": identifier,
                "recipient": recipient,
                "text": text,
                "event_ids": ids,
                "sender": "host",
                "message_kind": "inbox",
            }
            store(batch_path(root, recipient, identifier), batch)
            seat["pending"] = identifier
            store(base / "state.json", state)  # before any possible native write
        result = transport(root, recipient, seat["pending"])
        seat["delivery"] = result.get("state", "blocked")
        seat["detail"] = result.get("detail", "")
        # The native client reported receiving the batch: a stream acknowledgement, or a
        # terminal session's own prompt report ("observed"). Receipt, never acceptance.
        if seat["delivery"] in ("acknowledged", "observed"):
            batch = planned(root, recipient, seat["pending"])
            seat["consumed"] += batch["event_ids"]
            seat["pending"] = None
        store(base / "state.json", state)
    state["quarantined"] = sorted(p.name for p in (base / "quarantine").glob("*.json"))
    state["status"] = "running"
    store(base / "state.json", state)
    return state


def run(root: Path) -> None:
    # A separate lifetime lock prevents two pollers, including across restart races.
    base = folder(root)
    fd = os.open(base / "daemon.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        while True:
            state = tick(root)
            if state.get("status") == "stopped":
                return
            import persistent_lane

            native = [role for role in ROLES if (root / f"{role}-persistent.json").exists()]
            dead = 0
            for role in native:
                try:
                    persistent_lane.inspect(root, role)
                except (OSError, ValueError, KeyError):
                    dead += 1
            if native and dead == len(native):
                state["status"] = "recipients-unavailable"
                store(base / "state.json", state)
                return
            # No respawn: the existing tmux run owns this worker's lifetime.
            import subprocess

            config = read(root / "harness.json")
            alive = subprocess.run(
                [
                    os.environ.get("FACTORY_TMUX") or "tmux",
                    "-L",
                    config["tmux_socket"],
                    "has-session",
                    "-t",
                    "=" + config["run_id"],
                ],
                capture_output=True,
            )
            if alive.returncode:
                return
            time.sleep(2)
    finally:
        os.close(fd)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["run", "once", "stop", "status"])
    parser.add_argument("--root", type=Path, required=True)
    args = parser.parse_args()
    if args.action == "run":
        run(args.root)
    elif args.action == "stop":
        stop(args.root)
    else:
        print(json.dumps(tick(args.root) if args.action == "once" else status(args.root)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
