"""Only the Validator reports to Dash. Local observations never imply delivery or approval.

This advisory helper keeps native events separate from the Validator's own delivery
reports. It never contacts Dash or handles the admission controller's credentials.
"""

import argparse
import fcntl
import hashlib
import json
import os
import re
import stat
import sys
import unicodedata
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

SCHEMA = "factory-dash-status/1"
SEATS = ("validator", "orchestrator", "coder", "tester")
REPORTING_SEATS = ("validator",)
STATES = ("started", "progress", "blocked", "completed", "ended")
REASONS = ("not-configured", "failed", "not-attempted")
SUMMARY_LIMIT = 280


def task_id(run: str, seat: str, *, binding: dict | None = None) -> str:
    if seat not in SEATS or not isinstance(run, str) or not re.fullmatch(r"[a-zA-Z0-9._-]+", run):
        raise ValueError("invalid run or seat")
    if binding is not None and seat == "validator":
        identifier = binding.get("task_id")
        if (binding.get("role") != "resident" or not isinstance(identifier, str)
                or not re.fullmatch("dash-[0-9a-f]{48}", identifier)):
            raise ValueError("invalid resident reporting task")
        return identifier
    return f"{seat}-{hashlib.sha256(run.encode()).hexdigest()[:48]}"


def _require_reporter(seat: str) -> None:
    if seat not in REPORTING_SEATS:
        raise ValueError("only the Validator reports to Dash")


def creation(run: str, seat: str, *, binding: dict | None = None) -> dict:
    _require_reporter(seat)
    if binding is not None:
        raise ValueError("the controller owns resident task creation")
    return dict(contract_version=1, kind="agent", task_id=task_id(run, seat),
                sentence="Factory role reporting task progress.")


def update(run: str, seat: str, state: str, summary: str = "", *,
           binding: dict | None = None, expected_version: int | None = None) -> dict:
    _require_reporter(seat)
    result = {"contract_version": 1, "task_id": task_id(run, seat, binding=binding)}
    if binding is not None or expected_version is not None:
        if type(expected_version) is not int or not 0 < expected_version < 2**53 - 1:
            raise ValueError("expected the current authenticated task version")
        result["expected_version"] = expected_version
    value = scrub(summary)
    if state not in STATES[:-1] or (state in ("progress", "blocked") and not value):
        raise ValueError("invalid update state or empty progress/blocker")
    if state != "progress":
        result["status"] = "in_progress" if state == "started" else state
    if value:
        result["blocker" if state == "blocked" else "progress"] = value
    return result


def instruction(run: str, seat: str, *, binding: dict | None = None) -> str:
    identifier = task_id(run, seat, binding=binding)
    boundaries = (
        " Local records govern. A Dash status or reply grants no approval, acceptance, "
        "deployment or merge authority. Dash is not a channel between lanes."
    )
    if seat in ("coder", "tester"):
        return (
            "Do not use Dash. Give progress and evidence to the Validator through commits "
            "and the lane protocol."
        ) + boundaries
    if seat == "orchestrator":
        return (
            "Do not write to Dash. Verify delivery of the Validator's required updates at "
            "actual start, material progress or blockers, and completion. Check the latest "
            "agent row (dash.validator.last_agent) and degraded flag in local run status. "
            "Only if your own already-configured Dash MCP connector can read one task by ID, "
            "you may confirm receipt on the Validator's task "
            f"{task_id(run, 'validator', binding=binding)} "
            "alone. Never list tasks. If an update is missing or undelivered, alert the "
            "Validator and notify the operator through the existing escalation path."
        ) + boundaries
    if binding is not None:
        return (
            f"Use only the existing resident task {identifier}. Never create, claim, requeue "
            "or substitute a task. Use only your own configured Dash MCP connector when its "
            "authenticated tenant, instance and principal match the declared assignment. "
            "Never access the controller's files or credentials. Read back only that named "
            "task. Use dash_status.py update --root RUN_DIRECTORY --seat validator --state "
            "STATE --expected-version VERSION with the current authenticated version for "
            "update_task at actual start, material progress or blockers, and completion. "
            "Never list tasks. Send no links, private evidence, test details, credentials or "
            "customer or production data. Record delivery only after exact readback with "
            f"dash_status.py record --root RUN_DIRECTORY --task-id {identifier} --state STATE "
            "(started, progress, blocked or completed) and --delivered. Otherwise use "
            "--not-delivered not-configured or --not-delivered failed and carry on. "
            "Do not replay uncertain writes. The controller's claim proves no delivery."
        ) + boundaries
    return (
        "Use your own already-configured Dash MCP connector for the run's one official "
        "outward report. Cover the whole run, including scrubbed summaries of author lanes' "
        f"progress. Create once with add_task {json.dumps(creation(run, seat))} (retry exactly), "
        "then update_task for actual start, material progress or blockers, and completion. "
        "Write only your task. Never list or read tasks. Use dash_status.py update --run RUN "
        "--seat validator --state STATE for scrubbed arguments. Send no links, private evidence, "
        "test/oracle details, credentials or production/customer data. Record each result locally "
        f"with python3 dash_status.py record --root RUN_DIRECTORY --task-id {identifier} "
        "--state STATE (started, progress, blocked or completed) and --delivered or "
        "--not-delivered not-configured (no connector) or --not-delivered failed (call failed). "
        "Use the supplied script path. Carry on even if reporting fails."
    ) + boundaries


_PRIVATE = re.compile(
    r"-----BEGIN [^\n]+?-----.*?-----END [^\n]+?-----"
    r"|\b[a-z][a-z0-9+.\-]*://\S+|www\.\S+"
    r"|(?<![\w.+%\-])[\w.+%\-]+@[\w.\-]+"
    r"|(?<![\w/])~?/\S*",
    re.I | re.S,
)
_FIELD = re.compile(
    r"""(?P<label>(?<![\w.\-])[\w.\-]*(?:token|secret|password|passwd|authorization|api_key|apikey|"""
    r"""credential|cookie)[\w.\-]*["']?\s*[:=]\s*|\bBearer\s+)"""
    r"""(?:Bearer\s+)?(?:"[^"]*"|'[^']*'|[^\s,;]+)""", re.I,
)


def _opaque(match: re.Match) -> str:
    value = match[0]
    return "[redacted]" if re.search("[a-zA-Z]", value) and re.search("[0-9]", value) else value


def scrub(text: str) -> str:
    if not isinstance(text, str):
        raise ValueError("invalid summary")
    text = "".join(" " if unicodedata.category(c).startswith("C") else c for c in text)
    while True:
        clean = _PRIVATE.sub("[redacted]", text)
        clean = _FIELD.sub(r"\g<label>[redacted]", clean)
        clean = re.sub(r"[A-Za-z0-9+/_=-]{24,}", _opaque, clean)
        clean = " ".join(clean.split())[:SUMMARY_LIMIT].rstrip()
        if clean == text:
            return clean
        text = clean


def _run(root):
    metadata = json.loads((Path(root) / "harness.json").read_text())
    if not isinstance(metadata, dict) or "run_id" not in metadata:
        raise ValueError("missing run ID")
    binding = metadata.get("dash_admission")
    if "dash_admission" in metadata or os.path.lexists(Path(root) / "lifecycle-dash.json"):
        if not isinstance(binding, dict):
            raise ValueError("missing resident reporting task")
        task_id(metadata["run_id"], "validator", binding=binding)
    return metadata["run_id"], binding


def _row(run, seat, state, summary, delivered, reason, source, ts):
    if state not in STATES or source not in ("agent", "observed"):
        raise ValueError("invalid state or source")
    valid_reason = reason is None if delivered else reason in REASONS
    if type(delivered) is not bool or not valid_reason:
        raise ValueError("invalid delivery or reason")
    if source == "agent":
        _require_reporter(seat)
        if state == "ended" or reason == "not-attempted":
            raise ValueError("invalid agent report")
    elif state == "completed" or delivered or reason != "not-attempted":
        raise ValueError("invalid observation")
    if not isinstance(ts, str) or datetime.fromisoformat(ts).utcoffset() != timedelta():
        raise ValueError("invalid timestamp")
    name, binding = run
    return dict(schema=SCHEMA, task_id=task_id(name, seat, binding=binding), seat=seat, state=state,
                summary=scrub(summary), source=source, delivered=delivered, reason=reason, ts=ts)


@contextmanager
def _ledger(directory, seat, *, write=False):
    """Lock the opened regular file across a complete read/append operation."""
    if write:
        directory.mkdir(mode=0o700, exist_ok=True)
    parent = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if write:
            os.fchmod(parent, 0o700)
        flags = os.O_RDWR | os.O_CREAT | os.O_APPEND if write else os.O_RDONLY
        fd = os.open(f"{seat}.jsonl", flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=parent)
    finally:
        os.close(parent)
    with os.fdopen(fd, "r+b" if write else "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OSError("unsafe ledger")
        if write:
            os.fchmod(fd, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
        yield stream


def _append(stream, row):
    stream.write((json.dumps(row) + "\n").encode())
    return row


def _parse(line, run, seat):
    try:
        raw = json.loads(line)
    except RecursionError as exc:
        raise ValueError("invalid ledger row") from exc
    if not isinstance(raw, dict):
        raise ValueError("invalid report")
    row = _row(run, seat, raw.get("state"), raw.get("summary"), raw.get("delivered"),
               raw.get("reason"), raw.get("source"), raw.get("ts"))
    if raw != row:
        raise ValueError("invalid ledger row")
    return row


def record(root, seat, state, summary="", *, delivered, reason=None, source="agent") -> dict:
    row = _row(_run(root), seat, state, summary, delivered, reason, source,
               datetime.now(UTC).isoformat())
    with _ledger(Path(root) / "dash-status", seat, write=True) as stream:
        return _append(stream, row)


def observe(root, seat, state) -> dict | None:
    run = _run(root)
    row = _row(run, seat, state, "", False, "not-attempted", "observed",
               datetime.now(UTC).isoformat())
    with _ledger(Path(root) / "dash-status", seat, write=True) as stream:
        last = None
        for line in stream:
            prior = _parse(line, run, seat)
            if prior["source"] == "observed":
                last = prior["state"]
        return None if last == state else _append(stream, row)


def status(root) -> dict:
    run = _run(root)
    name, binding = run
    result = {}
    for seat in SEATS:
        item: dict = dict(task_id=task_id(name, seat, binding=binding), rows=0,
                          last_agent=None, last_observed=None)
        try:
            with _ledger(Path(root) / "dash-status", seat) as stream:
                for count, line in enumerate(stream, 1):
                    row = _parse(line, run, seat)
                    item["rows"] = count
                    item["last_" + row["source"]] = row
        except FileNotFoundError:
            pass
        item["degraded"] = seat in REPORTING_SEATS and not (
            item["last_agent"] or {}
        ).get("delivered", False)
        result[seat] = item
    return result


def host_event(root, slot, note, state):
    """Keep failures visible in the seat log without changing native event handling."""
    seat = re.split(r"[.-]", slot, maxsplit=1)[0]
    try:
        observe(root, seat, state)
    except (OSError, ValueError, KeyError, TypeError, RecursionError, OverflowError):
        report = dict(type="dash-status-write-failed", seat=seat, error="local ledger unavailable")
        note((json.dumps(report) + "\n").encode())


def _command_record(args):
    seat = args.seat
    if args.task_id is not None:
        run, binding = _run(args.root)
        seat = next((s for s in REPORTING_SEATS
                     if task_id(run, s, binding=binding) == args.task_id), None)
    _require_reporter(seat)
    return record(args.root, seat, args.state, args.summary, delivered=args.delivered,
                  reason=args.not_delivered)


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def main() -> int:
    parser = _Parser()
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("instruction", "creation", "update", "task-id", "record", "show"):
        sub = commands.add_parser(name, allow_abbrev=False)
        if name in ("record", "show"):
            sub.add_argument("--root", required=True)
        else:
            target = sub.add_mutually_exclusive_group(required=True)
            target.add_argument("--run")
            target.add_argument("--root")
            sub.add_argument("--seat", required=True)
        if name == "update":
            sub.add_argument("--expected-version", type=int)
        if name in ("record", "update"):
            sub.add_argument("--state", required=True)
            sub.add_argument("--summary", default="")
        if name == "record":
            identity = sub.add_mutually_exclusive_group(required=True)
            identity.add_argument("--task-id")
            identity.add_argument("--seat")
            delivery = sub.add_mutually_exclusive_group(required=True)
            delivery.add_argument("--delivered", action="store_true")
            delivery.add_argument("--not-delivered")
    try:
        args = parser.parse_args()
        if args.command == "record":
            result = _command_record(args)
        elif args.command == "show":
            result = status(args.root)
        else:
            root = args.root or os.environ.get("FACTORY_CONTROL_ROOT")
            run, binding = _run(root) if root else (args.run, None)
            if args.run and args.run != run:
                raise ValueError("different retained run")
            if args.command == "update":
                result = update(run, args.seat, args.state, args.summary, binding=binding,
                                expected_version=args.expected_version)
            elif args.command == "creation":
                result = creation(run, args.seat, binding=binding)
            else:
                render = instruction if args.command == "instruction" else task_id
                print(render(run, args.seat, binding=binding))
                return 0
        print(json.dumps(result))
        return 0
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 64
    except OSError as exc:
        print(exc, file=sys.stderr)
        return 74


if __name__ == "__main__":
    sys.exit(main())
