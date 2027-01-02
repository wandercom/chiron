#!/usr/bin/env python3
"""lane_needs — the ask channel: a Coder's or Tester's need goes to the Validator.

The invariant: **an author never waits on, and is never ended by, a request for something
outside its project.** Such a request is refused at once (``factory_core.project_boundary``)
and becomes a *need* here; so does an explicit ``FACTORY_NEED:`` ask. Then, in order:

1. ``need``       recorded from a refusal or an ask, for the Validator. Both coordinators'
                  inboxes are told; the lane is not paused and nothing waits on it. A lane that
                  is refused and then asks for the same thing has one need: the ask is its
                  ``reason``.
2. ``diagnosis``  the Orchestrator's account of what is going on. It starts from the view
                  that the need was misunderstood or imagined: ``misunderstood``,
                  ``imagined``, ``unclear`` or, only when the evidence shows it, ``real``.
3. ``answer``     the Validator's decision: ``declined``, or ``done`` when it did the thing
                  itself. ``done`` is accepted only after a diagnosis of ``real``: a need is
                  treated as misunderstood or imagined until shown otherwise. The Validator
                  may still decline a real need.

The answer reaches the lane through the ordinary typed lane channel
(``tmux_lane_message.sh RUN validator SLOT need --need-id ID``), which carries the recorded
text and no other. Until the lane has it, the need stays pending, at the ``delivery`` step.
The journal is append-only under the run root (``needs/journal.jsonl``). Beside it is who has
been told of what (``needs/told.jsonl``), so a telling that an inbox's lock held up is made at
the lane watcher's next check (``tell_owed``), and nothing here waits longer than ``WAIT_S``
for a lock. A refusal never waits
on it: the hook writes a spool in its lane's own runtime and the lane's watcher ingests it
(``ingest``) under the lane it watches. The spool is the lane's to write, so it is read as a
bounded regular file, each part once, and says nothing about who it is from.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
import pathlib
import re
import stat
import sys
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

SCHEMA = "factory-lane-needs/1"
ORIGINS = ("refused", "asked")
FINDINGS = ("misunderstood", "imagined", "unclear", "real")
DECISIONS = ("done", "declined")
MAX_TEXT = 16 * 1024
_TRUNCATION_NOTICE = "\n[truncated]"
_MAX_JOURNAL = 8 * 1024 * 1024
_LANE = re.compile(r"^(?:coder|tester)(?:-[a-z0-9][a-z0-9-]{0,15})?$")
_NEED = re.compile(r"[ \t]*FACTORY_NEED:[ \t]*(.*)")
#: How much of a spool one ingest reads; the rest is read at the next.
_SPOOL_PASS = 1024 * 1024


#: Who was told of what, beside the journal: it is no activity of the run's own.
TOLD = "told.jsonl"
#: How long an operation waits for a lock that someone else holds. What it could not do stays
#: owed: a reader that holds an inbox must not stop a lane's watcher.
WAIT_S = 5.0


class NeedsError(RuntimeError):
    """A needs operation could not keep the channel's contract."""


class JournalUnusable(NeedsError):
    """The needs journal cannot be read or written as it stands now: nothing was recorded."""


def _now() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


def _digest(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise NeedsError(f"{label} must be non-empty text")
    raw = value.encode("utf-8")
    if len(raw) > MAX_TEXT:
        prefix_bytes = MAX_TEXT - len(_TRUNCATION_NOTICE.encode("utf-8"))
        return _truncate(raw, prefix_bytes)
    return value


def _truncate(raw: bytes, prefix_bytes: int) -> str:
    return raw[:prefix_bytes].decode("utf-8", errors="ignore") + _TRUNCATION_NOTICE


def _need_texts(value: str) -> tuple[str, ...]:
    """The first form is for new records. Open needs and reasons may still use the old form."""
    text = _text(value, "need")
    if text == value:
        return (text,)
    # Until older needs are answered, match the 40-byte reservation used by
    # harness/lane_needs.py:90 at 594e0cf. The longer prefix contains the entire old one.
    legacy = _truncate(text.encode("utf-8"), MAX_TEXT - 40)
    return text, legacy


def needs_in(message: str) -> list[str]:
    """The explicit asks in one assistant message: each ``FACTORY_NEED:`` line is one."""

    found = []
    for line in message.splitlines():
        matched = _NEED.fullmatch(line)
        if matched is not None and matched.group(1).strip():
            found.append(matched.group(1).strip())
    return found


@contextmanager
def _locked(root: pathlib.Path) -> Iterator[pathlib.Path]:
    if root.is_symlink() or not root.is_dir():
        raise JournalUnusable("run root is not a real directory")
    directory = root / "needs"
    if directory.is_symlink():
        raise JournalUnusable("needs directory is a symlink")
    directory.mkdir(mode=0o700, exist_ok=True)
    lock = os.open(directory / ".lock", os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0),
                   0o600)
    try:
        deadline = time.monotonic() + WAIT_S
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise JournalUnusable("the needs journal stayed locked") from None
                time.sleep(0.05)
        yield directory / "journal.jsonl"
    finally:
        os.close(lock)


def _read(path: pathlib.Path, *, schema: str = SCHEMA) -> list[dict[str, Any]]:
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        return []
    with os.fdopen(descriptor, encoding="utf-8") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_JOURNAL:
            raise JournalUnusable("needs journal is not a bounded regular file")
        rows = []
        for number, line in enumerate(stream, 1):
            try:
                value = json.loads(line)
            except json.JSONDecodeError as error:
                raise JournalUnusable(f"needs journal row {number} is not JSON") from error
            if not isinstance(value, dict) or schema and value.get("schema") != schema:
                raise JournalUnusable(f"needs journal row {number} is malformed")
            rows.append(value)
        return rows


def _append(path: pathlib.Path, row: Mapping[str, object]) -> None:
    data = (json.dumps(dict(row), sort_keys=True, separators=(",", ":")) + "\n").encode()
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND
                         | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        os.write(descriptor, data)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _notices(rows: list[dict[str, Any]]) -> Iterator[tuple[dict[str, Any], tuple[str, ...], str]]:
    """What each journal row has to be told, and to whom."""

    needs = state(rows)
    for row in rows:
        kind, identifier = row.get("record"), str(row.get("need_id"))
        if identifier not in needs:
            continue
        need = needs[identifier]["need"]
        if kind == "need":
            how = ("was refused at the project boundary" if need["origin"] == "refused"
                   else "asked for it")
            yield row, ("orchestrator", "validator"), (
                f"FACTORY_NEED {identifier} from the {need['lane']} lane, which {how}: "
                f"{need['text']}\n"
                "The lane was told no and carries on; nothing waits on this. Orchestrator: work "
                "out what is going on, starting from the view that it was misunderstood or "
                "imagined, and record it with `harness/lane_needs.py diagnose --root RUN_ROOT "
                f"--need-id {identifier} --finding misunderstood|imagined|unclear|real "
                "--text ...`. Validator: after the diagnosis, do it or decline it with "
                f"`harness/lane_needs.py answer --root RUN_ROOT --need-id {identifier} "
                "--decision done|declined --text ...`, then tell the lane with "
                f"`harness/tmux_lane_message.sh RUN validator {need['lane']} need --need-id "
                f"{identifier}`, which carries that text.")
        elif kind == "reason":
            yield row, ("orchestrator", "validator"), (
                f"FACTORY_NEED_REASON {identifier}: the {need['lane']} lane, refused at the "
                f"project boundary ({need['text']}), now asks for it: {row['text']}\n"
                "It is the same need, so it gets one diagnosis, which takes this into account, "
                "and one answer.")
        elif kind == "diagnosis":
            yield row, ("validator",), (f"FACTORY_NEED_DIAGNOSIS {identifier} "
                                        f"finding={row['finding']}: {row['text']}")
        elif kind == "answer":
            yield row, ("orchestrator",), (f"FACTORY_NEED_ANSWER {identifier} "
                                           f"decision={row['decision']}: {row['text']}")


def tell_owed(root: pathlib.Path) -> bool:
    """Tell each coordinator what the journal holds that it has not been told; True when nothing
    is owed. The first inbox that cannot be written ends the attempt, and the rest waits for the
    next one: the journal row is the record, and the Orchestrator also reads the journal."""

    harness = str(pathlib.Path(__file__).resolve().parent)
    if harness not in sys.path:
        sys.path.insert(0, harness)
    try:
        import run_record
    except ImportError:
        return False
    if not (root / "needs" / "journal.jsonl").exists():
        return True
    with _locked(root) as path:
        rows = _read(path)
        told = {(row.get("of"), row.get("recipient")) for row in _read(path.with_name(TOLD))}
    for row, recipients, text in _notices(rows):
        for recipient in recipients:
            if (row["sequence"], recipient) in told:
                continue
            try:
                # From the inbox's start: a telling whose own record was not written is not
                # made twice. The text names the need, so no other message is taken for it.
                run_record.message(root, recipient, "host", text, wait_s=WAIT_S, once_since=0)
                with _locked(root) as path:
                    _append(path.with_name(TOLD), {
                        "schema": SCHEMA, "ts": _now(), "of": row["sequence"],
                        "need_id": row["need_id"], "recipient": recipient})
            except (OSError, ValueError, NeedsError):
                return False
    return True


def _tell(root: pathlib.Path) -> None:
    """Tell what is owed now; what cannot be told stays owed (``tell_owed``)."""

    with contextlib.suppress(OSError, NeedsError):
        tell_owed(root)


def state(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Each need with the reason its lane gave, its latest diagnosis and its answer, by id. A
    reason given after a diagnosis asks for a new one."""

    needs: dict[str, dict[str, Any]] = {}
    for row in rows:
        kind, identifier = row.get("record"), str(row.get("need_id"))
        if kind == "need":
            needs[identifier] = {"need": row, "reason": None, "diagnosis": None, "answer": None}
        elif identifier in needs and kind in ("reason", "diagnosis", "answer"):
            needs[identifier][kind] = row
            if kind == "reason":
                needs[identifier]["diagnosis"] = None
    return needs


def _names(asked: str, refused: str) -> bool:
    """Whether an ask names a place that a refusal was for: whole, or by its host or last part
    where that is no ordinary word."""

    for place in re.findall(r"[^\s;(),]*[/.][^\s;(),]*", refused):
        parts = place.partition("://")[2] or place
        for name in (place, parts.split("/", 1)[0], parts.rstrip("/").rsplit("/", 1)[-1]):
            if (len(name) > 3 and re.search(r"[\d._/-]", name)
                    and re.search(rf"(?<![\w.-]){re.escape(name)}(?![\w-])", asked)):
                return True
    return False


def record_need(root: pathlib.Path, *, lane: str, origin: str, text: str, tool: str = "",
                refusal: str = "", source_id: str = "") -> tuple[dict[str, Any], bool]:
    """Record one need; the same ``source_id``, or the same request still open, is one need, and
    so is an ask for what the lane was just refused."""

    if not isinstance(lane, str) or not _LANE.fullmatch(lane):
        raise NeedsError("a need comes from the coder or the tester[-instance]")
    if origin not in ORIGINS:
        raise NeedsError("a need is refused or asked")
    retry_texts = _need_texts(text)
    text = retry_texts[0]
    with _locked(root) as path:
        rows = _read(path)
        row: dict[str, Any] = {"schema": SCHEMA, "sequence": len(rows) + 1, "ts": _now()}
        for entry in reversed(state(rows).values()):
            need, reason = entry["need"], entry["reason"]
            if source_id and need.get("source_id") == source_id:
                return need, False
            if need.get("lane") != lane or entry["answer"] is not None:
                continue
            if (need.get("text") in retry_texts and need.get("origin") == origin
                    or reason is not None and reason["text"] in retry_texts):
                return need, False
            if (origin == "asked" and need.get("origin") == "refused" and reason is None
                    and _names(text, str(need.get("text")))):
                _append(path, {**row, "record": "reason", "need_id": need["need_id"],
                               "text": text})
                break
        else:
            need = {**row, "record": "need",
                    "need_id": f"N-{row['sequence']:04d}-{_digest(lane + text)[7:15]}",
                    "lane": lane, "origin": origin, "text": text, "tool": str(tool)[:200],
                    "refusal": str(refusal)[:MAX_TEXT], "source_id": source_id}
            _append(path, need)
    _tell(root)
    return need, need["sequence"] == row["sequence"]


def diagnose(root: pathlib.Path, *, need_id: str, finding: str, text: str) -> dict[str, Any]:
    if finding not in FINDINGS:
        raise NeedsError("finding must be " + ", ".join(FINDINGS))
    text = _text(text, "diagnosis")
    with _locked(root) as path:
        rows = _read(path)
        entry = state(rows).get(need_id)
        if entry is None:
            raise NeedsError(f"no need {need_id}")
        if entry["answer"] is not None:
            raise NeedsError(f"{need_id} is already answered")
        row = {"schema": SCHEMA, "sequence": len(rows) + 1, "ts": _now(),
               "record": "diagnosis", "need_id": need_id, "by": "orchestrator",
               "finding": finding, "text": text}
        _append(path, row)
    _tell(root)
    return row


def answer(root: pathlib.Path, *, need_id: str, decision: str, text: str) -> dict[str, Any]:
    if decision not in DECISIONS:
        raise NeedsError("decision must be done or declined")
    text = _text(text, "answer")
    with _locked(root) as path:
        rows = _read(path)
        entry = state(rows).get(need_id)
        if entry is None:
            raise NeedsError(f"no need {need_id}")
        if entry["answer"] is not None:
            raise NeedsError(f"{need_id} is already answered")
        diagnosis = entry["diagnosis"]
        if diagnosis is None:
            raise NeedsError(f"{need_id} has no Orchestrator diagnosis yet; the Validator "
                             "answers after it")
        if decision == "done" and diagnosis.get("finding") != "real":
            raise NeedsError(f"{need_id} was diagnosed {diagnosis.get('finding')}: a need is "
                             "treated as misunderstood or imagined until a diagnosis shows "
                             "it is real, so it can only be declined")
        row = {"schema": SCHEMA, "sequence": len(rows) + 1, "ts": _now(), "record": "answer",
               "need_id": need_id, "by": "validator", "decision": decision, "text": text,
               "lane": entry["need"]["lane"]}
        _append(path, row)
    _tell(root)
    return row


def answered(root: pathlib.Path, need_id: str) -> dict[str, Any] | None:
    with _locked(root) as path:
        entry = state(_read(path)).get(need_id)
    return None if entry is None else entry["answer"]


def answer_basis(need_id: str) -> str:
    """The basis an answer is sent to its lane under, which names the need it answers."""

    return f"Validator decision on need {need_id}"


def _delivered(root: pathlib.Path) -> set[str]:
    """The bases of the need answers the lanes have, from the lane dialogue's own record."""

    try:
        rows = _read(root / "dialogue" / "journal.jsonl", schema="")
    except (NeedsError, OSError, UnicodeDecodeError):
        return set()  # unknown is not delivered: the answer stays in sight
    arrived = {row.get("message_id") for row in rows
               if row.get("record_type") == "message-delivered"}
    return {str(row.get("basis")) for row in rows
            if row.get("message_kind") == "need-answer" and row.get("message_id") in arrived}


def pending(root: pathlib.Path) -> list[dict[str, Any]]:
    """Needs whose lane has no answer yet, each with the step it is at."""

    with _locked(root) as path:
        current = state(_read(path))
    delivered = _delivered(root)
    return [{**entry["need"], "stage": "delivery" if entry["answer"] else
             "answer" if entry["diagnosis"] else "diagnosis"}
            for identifier, entry in current.items()
            if entry["answer"] is None or answer_basis(identifier) not in delivered]


def spool(path: pathlib.Path, row: Mapping[str, object]) -> None:
    """A refusal written where the hook can always write: its lane's private runtime."""

    if path.is_symlink():
        raise NeedsError("needs spool is a symlink")
    _append(path, row)


def ingest(root: pathlib.Path, source: pathlib.Path, *, lane: str, offset: int = 0
           ) -> tuple[list[dict[str, Any]], int]:
    """Record the refusals ``lane`` spooled from ``offset`` on. Returns the needs newly
    recorded and the offset to go on from: the end of the last whole row read."""

    try:
        descriptor = os.open(source, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                             | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return [], offset  # absent, a link, or unreadable now
    info = os.fstat(descriptor)
    if not stat.S_ISREG(info.st_mode):
        os.close(descriptor)
        return [], offset
    with os.fdopen(descriptor, "rb") as stream:
        start = offset if 0 <= offset <= info.st_size else 0  # a shorter file is a new one
        stream.seek(start)
        raw = stream.read(_SPOOL_PASS)
    whole = raw.rfind(b"\n") + 1
    if not whole and len(raw) == _SPOOL_PASS:
        return [], start + len(raw)  # no row of ours is this long
    created = []
    for line in raw[:whole].splitlines():
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if not isinstance(value, dict):
            continue
        try:
            row, new = record_need(root, lane=lane, origin="refused",
                                   text=str(value.get("text") or ""),
                                   tool=str(value.get("tool", "")),
                                   refusal=str(value.get("refusal", "")),
                                   source_id=str(value.get("id", "")))
        except JournalUnusable:
            raise  # nothing of it is lost: the spool is read from here again
        except NeedsError:
            continue
        if new:
            created.append(row)
    return created, start + whole


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("ask", "diagnose", "answer", "pending", "show", "ingest"):
        command = sub.add_parser(name)
        command.add_argument("--root", type=pathlib.Path, required=True)
        if name == "ask":
            command.add_argument("--lane", required=True)
            command.add_argument("--text", required=True)
        if name in ("diagnose", "answer"):
            command.add_argument("--need-id", required=True)
            command.add_argument("--text", required=True)
        if name == "diagnose":
            command.add_argument("--finding", choices=FINDINGS, required=True)
        if name == "answer":
            command.add_argument("--decision", choices=DECISIONS, required=True)
        if name == "ingest":
            command.add_argument("--spool", type=pathlib.Path, required=True)
            command.add_argument("--lane", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "ask":
            result: object = record_need(args.root, lane=args.lane, origin="asked",
                                         text=args.text)[0]
        elif args.command == "diagnose":
            result = diagnose(args.root, need_id=args.need_id, finding=args.finding,
                              text=args.text)
        elif args.command == "answer":
            result = answer(args.root, need_id=args.need_id, decision=args.decision,
                            text=args.text)
        elif args.command == "pending":
            result = pending(args.root)
        elif args.command == "ingest":
            result = ingest(args.root, args.spool, lane=args.lane)[0]
        else:
            with _locked(args.root) as path:
                result = _read(path)
    except (NeedsError, OSError) as error:
        print(f"lane-needs: {error}", file=sys.stderr)
        return 70
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
