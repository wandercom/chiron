"""Only the Validator reports to Dash. Local observations never imply delivery or approval.

This advisory helper keeps native events separate from the Validator's own delivery
reports. It never contacts Dash or handles the admission controller's credentials.
"""

import argparse
import errno
import fcntl
import hashlib
import json
import os
import re
import stat
import sys
import time
import unicodedata
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from pathlib import Path

SCHEMA = "factory-dash-status/1"
DUE_SCHEMA = "factory-dash-reporting-due/1"
_CROSS_SEAT_DUE = frozenset(("blocked", "ended"))
SEATS = ("validator", "orchestrator", "coder", "tester")
REPORTING_SEATS = ("validator",)
STATES = ("started", "progress", "blocked", "completed", "ended")
REASONS = ("not-configured", "failed", "not-attempted")
SUMMARY_LIMIT = 280
LEDGER_LOCK_TIMEOUT = 0.5
_INSTANCE = re.compile(r"[0-9a-f]{48}")

# A replacement wrapper starts fresh even if the previous one lost its exit
# write. This context only filters native hooks. Status always replays the ledger.
_active_validators = ContextVar[frozenset[Path]]("active_validators", default=frozenset())


class LedgerBusy(OSError):
    """Reporting timed out waiting for this ledger; no entry was appended."""


def reporting_instance(metadata: dict) -> str | None:
    """An absent field is legacy; a damaged retained identity is not."""
    if "dash_reporting_instance" not in metadata:
        return None
    instance = metadata["dash_reporting_instance"]
    if not isinstance(instance, str) or not _INSTANCE.fullmatch(instance):
        raise ValueError("invalid retained reporting identity")
    return instance


def task_id(run: str, seat: str, *, binding: dict | None = None,
            instance: str | None = None) -> str:
    if seat not in SEATS or not isinstance(run, str) or not re.fullmatch(r"[a-zA-Z0-9._-]+", run):
        raise ValueError("invalid run or seat")
    if binding is not None and seat == "validator":
        identifier = binding.get("task_id")
        if (binding.get("role") != "resident" or not isinstance(identifier, str)
                or not re.fullmatch("dash-[0-9a-f]{48}", identifier)):
            raise ValueError("invalid resident reporting task")
        return identifier
    material = run
    if instance is not None:
        if not isinstance(instance, str) or not _INSTANCE.fullmatch(instance):
            raise ValueError("invalid retained reporting identity")
        material = f"factory-dash-reporting/1:{instance}:{run}"
    return f"{seat}-{hashlib.sha256(material.encode()).hexdigest()[:48]}"


def _require_reporter(seat: str) -> None:
    if seat not in REPORTING_SEATS:
        raise ValueError("only the Validator reports to Dash")


def creation(run: str, seat: str, *, binding: dict | None = None,
             instance: str | None = None) -> dict:
    _require_reporter(seat)
    if binding is not None:
        raise ValueError("the controller owns resident task creation")
    return dict(contract_version=1, kind="agent", task_id=task_id(run, seat, instance=instance),
                sentence="Factory role reporting task progress.")


def update(run: str, seat: str, state: str, summary: str = "", *,
           binding: dict | None = None, expected_version: int | None = None,
           instance: str | None = None) -> dict:
    _require_reporter(seat)
    result = {
        "contract_version": 1,
        "task_id": task_id(run, seat, binding=binding, instance=instance),
    }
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


def instruction(run: str, seat: str, *, binding: dict | None = None,
                instance: str | None = None) -> str:
    identifier = task_id(run, seat, binding=binding, instance=instance)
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
            f"{task_id(run, 'validator', binding=binding, instance=instance)} "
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
    # An older run keeps the words it was started with: its saved prompt is compared on resume.
    update_target = "--root RUN_DIRECTORY" if instance is not None else "--run RUN"
    return (
        "Use your own already-configured Dash MCP connector for the run's one official "
        "outward report. Cover the whole run, including scrubbed summaries of author lanes' "
        f"progress. Create once with add_task {json.dumps(creation(run, seat, instance=instance))} "
        "(retry exactly), "
        "then update_task for actual start, material progress or blockers, and completion. "
        "Write only your task. Never list or read tasks. "
        f"Use dash_status.py update {update_target} "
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
# Header values may include quoted punctuation, folded continuations or an
# auth-parameter list. Do not treat an arbitrary next word as ordinary progress.
_HEADER = re.compile(
    r"""(?<![\w.-])(?P<quoted>["'])?"""
    r"(?P<name>proxy[-_]?authorization|authorization|(?:x[-_ ]?)?api[-_ ]?key|cookie)"
    r"(?(quoted)(?P=quoted))[^\S\r\n]*[:=][^\S\r\n]*", re.I,
)
_HEADER_VALUE = re.compile(r"[^\r\n]*(?:(?:\r\n|[\r\n])[ \t]+[^\r\n]*)*")
_QUOTED_VALUE = re.compile(
    r"""(?:"(?:\\[^\r\n]|[^"\\\r\n])*"|'(?:\\[^\r\n]|[^'\\\r\n])*')"""
    r"""(?=[^\S\r\n]*(?:[,;|}\]\r\n]|$))""",
)
_AUTH_PARAMETER = re.compile(r"""[ \t]*(?:[\w.-]+|"[^"]+"|'[^']+')[ \t]*=""")
_TOKEN68 = r"[A-Za-z0-9._~+/-]+=*"
_SINGLE_AUTH = re.compile(r"(?:basic|bearer|negotiate|ntlm)[ \t]+" + _TOKEN68, re.I)
_SINGLE_KEY = re.compile(_TOKEN68)
_DIGEST_KEY = r"(?:username\*?|realm|nonce|uri|response|algorithm|cnonce|opaque|qop|nc|userhash)"
_DIGEST_VALUE = r'[ \t]*=[ \t]*(?:"(?:\\.|[^"\\\r\n])*"|[\w.+/=-]+)'
_DIGEST_PARAMETER = _DIGEST_KEY + _DIGEST_VALUE
_DIGEST_AUTH = re.compile(r"digest[ \t]+" + _DIGEST_PARAMETER
                          + r"(?:[ \t]*[,;][ \t]*" + _DIGEST_PARAMETER + r")+", re.I)
_DIGEST_ITEM = re.compile(r"(?P<key>" + _DIGEST_KEY + r")" + _DIGEST_VALUE, re.I)

_FIELD = re.compile(
    r"""(?P<label>(?<![\w.\-])[\w.\-]*(?:token|secret|password|passwd|authorization|api_key|apikey|"""
    r"""credential|cookie)[\w.\-]*["']?\s*[:=]\s*|\bBearer\s+)"""
    r"""(?:Bearer\s+)?(?:"[^"]*"|'[^']*'|[^\s,;]+)""", re.I,
)


def _header_end(text: str, header: re.Match) -> int:
    start = header.end()
    if header["name"].lower() == "cookie":
        # Semicolons separate cookie pairs, not ordinary progress. The same
        # header includes every folded continuation, even after a quoted pair.
        cookie = _HEADER_VALUE.match(text, start)
        assert cookie is not None
        return cookie.end()
    authorization = header["name"].lower().endswith("authorization")
    known_single = _SINGLE_AUTH if authorization else _SINGLE_KEY
    if quoted := _QUOTED_VALUE.match(text, start):
        if header["quoted"] or not authorization or known_single.fullmatch(quoted[0][1:-1]):
            return quoted.end()
    value = _HEADER_VALUE.match(text, start)
    assert value is not None  # The physical header value may be empty.
    end = value.end()
    quote = ""
    escaped = False
    for pos in range(start, end):
        char = text[pos]
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = ""
            continue
        if char in ("'", '"'):
            quote = char
        elif (char in ";|," and pos + 1 < end and text[pos + 1] in " \t"
              and not _AUTH_PARAMETER.match(text, pos + 1)):
            candidate = text[start:pos].rstrip(" \t")
            # Punctuation is not proof. All delimiter types require a complete
            # known value; a comma may still belong to a Digest parameter list.
            if known_single.fullmatch(candidate) or (
                authorization and char != "," and _DIGEST_AUTH.fullmatch(candidate)
                and any(part["key"].lower() == "response"
                        for part in _DIGEST_ITEM.finditer(candidate))
            ):
                return start + len(candidate)
    return end


def _redact_headers(text: str) -> str:
    output: list[str] = []
    offset = 0
    while header := _HEADER.search(text, offset):
        output.extend((text[offset:header.start()], "[redacted]"))
        offset = _header_end(text, header)
    output.append(text[offset:])
    return "".join(output)


def _opaque(match: re.Match) -> str:
    value = match[0]
    return "[redacted]" if re.search("[a-zA-Z]", value) and re.search("[0-9]", value) else value


def scrub(text: str) -> str:
    if not isinstance(text, str):
        raise ValueError("invalid summary")
    text = _redact_headers(text)
    text = "".join(" " if unicodedata.category(c).startswith("C") else c for c in text)
    while True:
        clean = _PRIVATE.sub("[redacted]", _redact_headers(text))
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
    return metadata["run_id"], binding, reporting_instance(metadata)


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
    name, binding, instance = run
    return dict(schema=SCHEMA, task_id=task_id(name, seat, binding=binding, instance=instance),
                seat=seat, state=state, summary=scrub(summary), source=source,
                delivered=delivered, reason=reason, ts=ts)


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
        mode = fcntl.LOCK_EX if write else fcntl.LOCK_SH
        deadline = time.monotonic() + LEDGER_LOCK_TIMEOUT
        while True:
            try:
                fcntl.flock(fd, mode | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EINTR):
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise LedgerBusy("reporting unavailable: local ledger busy") from None
                time.sleep(min(0.02, remaining))
        if write:
            os.fchmod(fd, 0o600)
        yield stream


def _append(stream, row):
    """Keep a readable final record separate even if its newline is missing."""
    separator = b""
    if stream.seek(0, os.SEEK_END):
        stream.seek(-1, os.SEEK_END)
        if stream.read(1) != b"\n":
            separator = b"\n"
    stream.write(separator + (json.dumps(row) + "\n").encode())
    return row


def _due_row(run, origin, state, occurrence, ts, event_id=None):
    """Host obligation, not a Validator update or completion."""
    if (type(origin) is not str or type(state) is not str
            or origin not in SEATS or origin == "validator" or state not in _CROSS_SEAT_DUE
            or type(occurrence) is not int or occurrence < 1):
        raise ValueError("invalid reporting due marker")
    name, binding, instance = run
    if not isinstance(ts, str) or datetime.fromisoformat(ts).utcoffset() != timedelta():
        raise ValueError("invalid timestamp")
    row = dict(schema=DUE_SCHEMA, source="due",
               task_id=task_id(name, "validator", binding=binding, instance=instance),
               origin_seat=origin, state=state, occurrence=occurrence, ts=ts)
    if event_id is not None:
        if not isinstance(event_id, str) or re.fullmatch(r"[0-9a-f]{32}", event_id) is None:
            raise ValueError("invalid observation identity")
        row["event_id"] = event_id
    return row


def _parse(line, run, seat):
    try:
        raw = json.loads(line)
    except RecursionError as exc:
        raise ValueError("invalid ledger row") from exc
    if not isinstance(raw, dict):
        raise ValueError("invalid report")
    if raw.get("schema") == DUE_SCHEMA:
        if seat != "validator":
            raise ValueError("invalid reporting due ledger")
        marker = _due_row(run, raw.get("origin_seat"), raw.get("state"),
                          raw.get("occurrence"), raw.get("ts"), raw.get("event_id"))
        if raw != marker:
            raise ValueError("invalid reporting due marker")
        return marker
    row = _row(run, seat, raw.get("state"), raw.get("summary"), raw.get("delivered"),
               raw.get("reason"), raw.get("source"), raw.get("ts"))
    if "event_id" in raw:
        event_id = raw["event_id"]
        if (seat == "validator" or row["source"] != "observed"
                or row["state"] not in _CROSS_SEAT_DUE
                or not isinstance(event_id, str)
                or re.fullmatch(r"[0-9a-f]{32}", event_id) is None):
            raise ValueError("invalid observation identity")
        row["event_id"] = event_id
    if "ordering_unavailable" in raw:
        if (seat == "validator" or row["source"] != "observed"
                or raw["ordering_unavailable"] is not True):
            raise ValueError("invalid ordering gap")
        row["ordering_unavailable"] = True
    if raw != row:
        # Old rows keep their exact identity and bytes on disk. A stronger
        # scrub may change a legacy summary, but never any other row field.
        if (run[2] is not None or len(raw["summary"]) > SUMMARY_LIMIT
                or {**raw, "summary": row["summary"]} != row):
            raise ValueError("invalid ledger row")
    return row


def _mark_cross_seat_due(stream, run, seat, row, occurrence):
    marker = _due_row(run, seat, row["state"], occurrence, row["ts"], row["event_id"])
    stream.seek(0)
    for line in stream:
        prior = _parse(line, run, "validator")
        if prior["source"] == "due" and prior.get("event_id") == row["event_id"]:
            raise ValueError("duplicate reporting due identity")
    _append(stream, marker)


def _recover_orphans(origin_stream, validator_stream, run, seat, occurrence, last):
    # Only event-identified, contiguous orphan markers can recover the actual
    # host observation. Legacy ordinal/state alone is never evidence of a match.
    markers = {}
    identities = set()
    for line in validator_stream:
        marker = _parse(line, run, "validator")
        if marker["source"] != "due" or marker["origin_seat"] != seat:
            continue
        event_id = marker.get("event_id")
        if event_id is None:
            continue
        ordinal = marker["occurrence"]
        if event_id in identities or ordinal in markers:
            raise ValueError("duplicate reporting due marker")
        identities.add(event_id)
        markers[ordinal] = marker
    while occurrence + 1 in markers:
        marker = markers[occurrence + 1]
        recovered = _row(run, seat, marker["state"], "", False, "not-attempted",
                         "observed", marker["ts"])
        recovered["event_id"] = marker["event_id"]
        _append(origin_stream, recovered)
        occurrence += 1
        last = recovered["state"]
    return occurrence, last


def _append_observation(root, run, seat, row, *, dedupe_against: tuple[str, ...]):
    directory = Path(root) / "dash-status"
    with _ledger(directory, seat, write=True) as stream:
        last = None
        occurrence = 0
        for line in stream:
            prior = _parse(line, run, seat)
            if prior["source"] == "observed":
                if prior["state"] in dedupe_against:
                    last = prior["state"]
                occurrence += 1
        if seat != "validator" and row["state"] in _CROSS_SEAT_DUE:
            row["event_id"] = os.urandom(16).hex()
        if seat != "validator" and (row["state"] in _CROSS_SEAT_DUE
                                    or (directory / "validator.jsonl").exists()):
            try:
                with _ledger(directory, "validator", write=True) as ordering:
                    occurrence, last = _recover_orphans(
                        stream, ordering, run, seat, occurrence, last
                    )
                    if dedupe_against and last == row["state"]:
                        return None
                    if row["state"] in _CROSS_SEAT_DUE:
                        _mark_cross_seat_due(ordering, run, seat, row, occurrence + 1)
            except (OSError, ValueError, KeyError, TypeError, RecursionError, OverflowError):
                # The origin observation is independent of the ordering ledger.
                # Do not turn a broken or busy Validator ledger into a lost exit.
                row["ordering_unavailable"] = True
        if dedupe_against and last == row["state"]:
            return None
        return _append(stream, row)


def record(root, seat, state, summary="", *, delivered, reason=None, source="agent") -> dict:
    run = _run(root)
    row = _row(run, seat, state, summary, delivered, reason, source,
               datetime.now(UTC).isoformat())
    if source == "observed":
        saved = _append_observation(root, run, seat, row, dedupe_against=())
        assert saved is not None
        return saved
    with _ledger(Path(root) / "dash-status", seat, write=True) as stream:
        # A receipt must remain readable through show, even after an interrupted write.
        for line in stream:
            _parse(line, run, seat)
        return _append(stream, row)


def observe(root, seat, state) -> dict | None:
    return _observe(root, seat, state, dedupe_against=STATES)


def _observe(root, seat, state, *, dedupe_against: tuple[str, ...]) -> dict | None:
    run = _run(root)
    row = _row(run, seat, state, "", False, "not-attempted", "observed",
               datetime.now(UTC).isoformat())
    return _append_observation(root, run, seat, row, dedupe_against=dedupe_against)


def status(root) -> dict:
    run = _run(root)
    name, binding, instance = run
    result = {}
    due_ids = {}
    matched_due = set()
    unsequenced = 0
    for seat in SEATS:
        item: dict = dict(task_id=task_id(name, seat, binding=binding, instance=instance), rows=0,
                          last_agent=None, last_observed=None)
        due = False
        last_due = None
        completion_active = False
        observed_count = 0
        try:
            with _ledger(Path(root) / "dash-status", seat) as stream:
                for count, line in enumerate(stream, 1):
                    row = _parse(line, run, seat)
                    item["rows"] = count
                    source = row["source"]
                    completion_active = _completion_covers_exits(row, completion_active)
                    covered_exit = row["state"] == "ended" and completion_active
                    if source == "due":
                        event_id = row.get("event_id")
                        identifier = (row["origin_seat"], event_id if event_id is not None
                                      else row["occurrence"])
                        if identifier in due_ids:
                            raise ValueError("duplicate reporting due marker")
                        due_ids[identifier] = (row["state"], row["occurrence"], row["ts"])
                        if not covered_exit:
                            last_due = row
                            due = True
                        continue
                    item["last_" + source] = row
                    if source == "observed":
                        observed_count += 1
                        # A historical ordering access failure is not itself
                        # an obligation. A readable snapshot reconciles it only
                        # by checking every material event and marker below.
                        if seat != "validator" and row["state"] in _CROSS_SEAT_DUE:
                            identifier = (seat, row.get("event_id"))
                            expected = (row["state"], observed_count, row["ts"])
                            if (row.get("event_id") is not None
                                    and due_ids.get(identifier) == expected):
                                if identifier in matched_due:
                                    raise ValueError("duplicate origin observation identity")
                                matched_due.add(identifier)
                            else:
                                unsequenced += 1
                    if seat == "validator":
                        if source == "observed":
                            last_agent = item["last_agent"] or {}
                            matching_start = (row["state"] == "started"
                                              and last_agent.get("state") == "started"
                                              and last_agent.get("delivered") is True)
                            if not matching_start and not covered_exit:
                                if not (due and last_due is not None
                                        and last_due["state"] != "started"
                                        and row["state"] == "started"):
                                    last_due = row
                                due = True
                        elif row["delivered"]:
                            if row["state"] != "started" or (
                                last_due is not None and last_due["state"] == "started"
                            ):
                                due = False
        except FileNotFoundError:
            pass
        if seat == "validator":
            item["reporting_due"] = due
            item["last_due"] = last_due
        item["degraded"] = seat in REPORTING_SEATS and (due or not (
            item["last_agent"] or {}
        ).get("delivered", False))
        result[seat] = item
    validator = result["validator"]
    unsequenced += len(due_ids.keys() - matched_due)
    # Legacy rows or an inconsistent cross-ledger snapshot cannot establish
    # freshness. Never silently claim full coverage of arbitrary material
    # progress; only explicit observed obligations are ordered here.
    validator["reporting_coverage"] = "unsequenced-observations" if unsequenced else "observed-only"
    if unsequenced:
        validator["degraded"] = True
    return result


def _completion_covers_exits(row: dict, previously_covered: bool) -> bool:
    """A reopened session can exit before its startup receipt arrives."""
    if row["source"] == "agent":
        return row["state"] == "completed" and row["delivered"] is True
    return previously_covered and row["state"] != "started"


def host_event(root, slot, note, state):
    """Keep failures visible in the seat log without changing native event handling."""
    seat = re.split(r"[.-]", slot, maxsplit=1)[0]
    try:
        if seat == "validator" and state in ("started", "ended"):
            _observe_validator_session(Path(root), state)
        else:
            observe(root, seat, state)
    except (OSError, ValueError, KeyError, TypeError, RecursionError, OverflowError):
        report = dict(type="dash-status-write-failed", seat=seat, error="local ledger unavailable")
        note((json.dumps(report) + "\n").encode())


def _observe_validator_session(root: Path, state: str) -> None:
    active = _active_validators.get()
    if state == "ended":
        # SessionEnd closes the session even if its ledger write fails.
        _active_validators.set(active - {root})
        observe(root, "validator", state)
        return
    # Compaction can repeat SessionStart after a blocker in the same wrapper.
    dedupe_against = ("started", "ended") if root in active else ()
    _observe(root, "validator", state, dedupe_against=dedupe_against)
    _active_validators.set(active | {root})


def _command_record(args):
    seat = args.seat
    if args.task_id is not None:
        run, binding, instance = _run(args.root)
        seat = next((s for s in REPORTING_SEATS
                     if task_id(run, s, binding=binding, instance=instance) == args.task_id), None)
    _require_reporter(seat)
    return record(args.root, seat, args.state, args.summary, delivered=args.delivered,
                  reason=args.not_delivered)


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


class _Once(argparse.Action):
    """An Antigravity seat may run `show --root <its run>` unasked, and its Validator `update`
    too. Those rules are prefixes: a second --root or --run after one would name another run."""

    def __call__(self, parser, namespace, values, option_string=None):
        given = vars(namespace)
        if given[self.dest] is not None:
            raise argparse.ArgumentError(self, "given more than once")
        given[self.dest] = values


def main() -> int:
    parser = _Parser()
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("instruction", "creation", "update", "task-id", "record", "show"):
        sub = commands.add_parser(name, allow_abbrev=False)
        if name in ("record", "show"):
            sub.add_argument("--root", required=True, action=_Once)
        else:
            target = sub.add_mutually_exclusive_group(required=True)
            target.add_argument("--run", action=_Once)
            target.add_argument("--root", action=_Once)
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
            run, binding, instance = _run(root) if root else (args.run, None, None)
            if args.run and args.run != run:
                raise ValueError("different retained run")
            if args.command == "update":
                result = update(run, args.seat, args.state, args.summary, binding=binding,
                                expected_version=args.expected_version, instance=instance)
            elif args.command == "creation":
                result = creation(run, args.seat, binding=binding, instance=instance)
            else:
                render = instruction if args.command == "instruction" else task_id
                print(render(run, args.seat, binding=binding, instance=instance))
                return 0
        print(json.dumps(result))
        return 0
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 64
    except LedgerBusy as exc:
        print(exc, file=sys.stderr)
        return 74
    except OSError:
        print("reporting unavailable: local ledger unavailable", file=sys.stderr)
        return 74


if __name__ == "__main__":
    sys.exit(main())
