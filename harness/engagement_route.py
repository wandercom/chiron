#!/usr/bin/env python3
"""Route one item the run could have stopped for, and retain what happened.

`factory_core/engagement.py` decides how to route an item. This command records
assumptions, escalations and announcements in the run's registers.

    engagement_route.py item --root <run> --subject <text> --basis weak \\
        --reversibility irreversible --critical --undeterminable --owned-here

    engagement_route.py announce --root <run> --action "push tag v1.2.3" \\
        --reversibility irreversible

`item` routes a question the run would otherwise have asked. Only a genuine
impasse (`--impasse`, when no role knows what to do) can block that item.
`announce` records an action and its optional inverse at any engagement.
Both commands print JSON and exit 0 on success.

`announce` needs read and write permission on `registers/side-effects.jsonl`
under `--root`. Before appending, it takes an exclusive lock and checks that
the file is empty or ends in a newline. If the file is write-only, the lock
is busy or the last row lacks a newline, `announce` appends nothing, reports
the error on stderr and exits 70 with empty stdout.
"""

from __future__ import annotations

import argparse
import fcntl
import io
import json
import pathlib
import shlex
import subprocess
import sys

_HARNESS_ROOT = str(pathlib.Path(__file__).resolve().parent)
if _HARNESS_ROOT not in sys.path:
    sys.path.insert(0, _HARNESS_ROOT)
if not __package__:
    _FACTORY_ROOT = str(pathlib.Path(_HARNESS_ROOT).parent)
    if _FACTORY_ROOT in sys.path:
        sys.path.remove(_FACTORY_ROOT)
    sys.path.insert(0, _FACTORY_ROOT)

from lane_dialogue import run_engagement  # noqa: E402 - adjacent harness module

from factory_core.directive_authority import (  # noqa: E402 - repository package
    Authorization,
    DirectiveAuthority,
    DirectiveAuthorityError,
    Utterance,
    authorizes,
    derive,
    strongest,
)
from factory_core.engagement import (  # noqa: E402 - repository package, resolved above
    BLOCK_FOR_HUMAN,
    INTERACTIVE,
    NOTIFY_CHANNEL,
    RECORD_ASSUMPTION,
    RECORD_ESCALATION,
    EngagementError,
    Item,
    Routing,
    normalize,
    route,
)

REGISTERS = {
    RECORD_ASSUMPTION: "assumptions.jsonl",
    RECORD_ESCALATION: "escalations.jsonl",
    NOTIFY_CHANNEL: "escalations.jsonl",
}
SIDE_EFFECTS = "side-effects.jsonl"
ANNOUNCEMENT_REGISTER = pathlib.Path("registers") / SIDE_EFFECTS
_MAX_SUBJECT = 4096


def _now() -> str:
    import datetime

    return datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds")


def _append(root: pathlib.Path, filename: str, row: dict[str, object]) -> pathlib.Path:
    directory = root / "registers"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / filename
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n")
        handle.flush()
    return path


class AnnouncementRefused(OSError):
    """The register rejected the announcement before any write was attempted."""


def _append_announcement(root: pathlib.Path, row: dict[str, object]) -> None:
    path = root / ANNOUNCEMENT_REGISTER
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # Close can repeat a failed flush, so keep it inside the error boundary.
        with open(path, "a+b") as handle:
            _lock_announcement_register(handle)
            _require_record_boundary(_register_tail(handle))
            handle.write(_announcement_line(row))
            handle.flush()
    except AnnouncementRefused:
        raise
    except OSError as exc:
        raise OSError(
            f"could not confirm append to {ANNOUNCEMENT_REGISTER} under --root: {exc}. "
            "The announcement may be partial or already recorded. "
            "Inspect the register and repair any partial entry before retrying. "
            "Do not retry if the announcement is complete."
        ) from exc


def _lock_announcement_register(handle: io.BufferedRandom) -> None:
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        raise AnnouncementRefused(
            f"could not lock {ANNOUNCEMENT_REGISTER} under --root: {exc}. "
            "No announcement was appended. It is safe to retry when the lock is available."
        ) from exc


def _register_tail(handle: io.BufferedRandom) -> bytes:
    size = handle.seek(0, io.SEEK_END)
    handle.seek(max(0, size - 1))
    return handle.read(1)


def _require_record_boundary(tail: bytes) -> None:
    # An interrupted write can leave a fragment that would swallow the next row.
    if tail not in (b"", b"\n"):
        raise AnnouncementRefused(
            f"unterminated register entry in {ANNOUNCEMENT_REGISTER} under --root. "
            "Repair the entry before retrying."
        )


def _announcement_line(row: dict[str, object]) -> bytes:
    return (json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


def _channel(root: pathlib.Path) -> str | None:
    try:
        metadata = json.loads((root / "harness.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    value = metadata.get("question_channel") if isinstance(metadata, dict) else None
    return value if isinstance(value, str) and value.strip() else None


def send_to_question_channel(root: pathlib.Path, subject: str) -> dict[str, object]:
    """Hand one message to the run's configured question channel. Never blocks the run.

    A channel that fails is recorded as unsent rather than retried forever: the
    escalation is already in the register, so the human sees it either way.
    """

    command = _channel(root)
    if not command:
        return {"sent": False, "reason": "no question_channel configured; recorded only"}
    try:
        finished = subprocess.run(
            [*shlex.split(command)],
            input=subject,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"sent": False, "reason": f"channel failed: {exc}"}
    if finished.returncode != 0:
        detail = (finished.stderr or finished.stdout or "").strip()[:200]
        return {"sent": False, "reason": f"channel exited {finished.returncode}: {detail}"}
    return {"sent": True, "reason": "delivered to the configured channel"}



def _cited_authority(root: pathlib.Path, ref: str) -> DirectiveAuthority | None:
    """One cited authority, or None when the citation cannot be checked.

    The format is deliberately explicit rather than a bare id: a citation that
    does not carry its speaker and its transcript digest cannot be told apart
    from a lane's assertion, which is the whole failure this addresses.
    """

    # The digest itself carries a colon (`sha256:<hex>`), so a plain split(":", 3)
    # sliced it in half: the digest became "sha256" and `surfaced` became the hex
    # plus the real flag, which is truthy — turning an intended UNILATERAL into
    # DISCLOSED and an intended escalation into a silent proceed. Parse the two
    # fixed fields off the front and the flag off the back; the digest is whatever
    # is between, colons and all.
    head = ref.split(":", 2)
    if len(head) != 3:
        return None
    speaker, position, rest = head
    if ":" not in rest:
        return None
    digest, surfaced = rest.rsplit(":", 1)
    if not digest:
        return None
    try:
        utterance = Utterance(
            utterance_id=ref,
            speaker=speaker,
            position=int(position),
            line_digest=digest,
            surfaced=surfaced.strip().lower() not in {"0", "false", "no"},
        )
    except (DirectiveAuthorityError, ValueError):
        return None
    # No transcript is threaded here, so engagement is not observable and the
    # derivation degrades to DISCLOSED for a surfaced lane statement. That is the
    # fail-closed direction: a lane cannot earn ENGAGED by asserting it.
    return derive(utterance)


def _item(arguments: argparse.Namespace) -> int:
    root = pathlib.Path(arguments.root).resolve()
    engagement = run_engagement(root)
    subject = arguments.subject.strip()
    if not subject or len(subject.encode("utf-8")) > _MAX_SUBJECT:
        print("engagement-route refused: a bounded subject is required", file=sys.stderr)
        return 64
    item = Item(
        determinable=not arguments.undeterminable,
        owned_here=arguments.owned_here,
        basis=arguments.basis,
        reversibility=arguments.reversibility,
        critical=arguments.critical,
        impasse=arguments.impasse,
    )
    routing: Routing = route(engagement, item)

    # Who asked for this decides whether the run may take it without asking.
    # `route()` answers "should this be a question?" from determinability,
    # ownership and engagement; it never asked "does the human already know?".
    # A cited authority answers that, and it can only NARROW — a weak authority
    # turns a proceed into an escalation, never the reverse.
    authority_row: dict[str, object] | None = None
    cited = tuple(ref for ref in (arguments.authority or ()) if ref.strip())
    if cited:
        authorities = tuple(
            _cited_authority(root, ref) for ref in cited
        )
        binding = strongest(a for a in authorities if a is not None)
        if binding is None:
            print(
                "engagement-route refused: every cited authority is unresolvable; an "
                "uncheckable citation is a claim, not permission",
                file=sys.stderr,
            )
            return 64
        warrant: Authorization = authorizes(
            binding,
            reversibility=item.reversibility,
            critical=item.critical,
            determinable=item.determinable,
        )
        authority_row = {
            "utterance_id": binding.utterance_id,
            "speaker": binding.speaker,
            "tier": binding.tier,
            "basis": binding.basis,
            "line_digest": binding.line_digest,
            "outcome": warrant.outcome,
            "reason": warrant.reason,
        }
        if not warrant.allowed and routing.action not in (BLOCK_FOR_HUMAN, NOTIFY_CHANNEL):
            # Monotone: the authority is too weak for this action, so what would
            # have proceeded silently becomes an escalation instead.
            routing = Routing(RECORD_ESCALATION, warrant.reason)

    record: dict[str, object] = {
        "ts": _now(),
        "engagement": engagement,
        "subject": subject,
        "action": routing.action,
        "reason": routing.reason,
        "basis": item.basis,
        "reversibility": item.reversibility,
        "critical": item.critical,
    }
    if authority_row is not None:
        record["authority"] = authority_row
    if routing.action == NOTIFY_CHANNEL:
        record["delivery"] = send_to_question_channel(root, subject)
    filename = REGISTERS.get(routing.action)
    if filename:
        _append(root, filename, record)
    print(json.dumps(record, sort_keys=True, separators=(",", ":")))
    return 0


def _announce(arguments: argparse.Namespace) -> int:
    """A consequential action: recorded with its inverse, then taken. Nothing waits."""

    root = pathlib.Path(arguments.root).resolve()
    engagement = run_engagement(root)
    record = {
        "ts": _now(),
        "engagement": engagement,
        "action": arguments.action.strip(),
        "reversibility": arguments.reversibility,
        "inverse": arguments.inverse or None,
        "disposition": "proceeded",
    }
    _append_announcement(root, record)
    print(json.dumps(record, sort_keys=True, separators=(",", ":")))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)

    item = sub.add_parser("item", help="route a question the run would otherwise ask")
    item.add_argument("--root", required=True)
    item.add_argument("--subject", required=True)
    item.add_argument("--undeterminable", action="store_true")
    item.add_argument("--owned-here", action="store_true")
    item.add_argument("--basis", default="strong")
    item.add_argument("--reversibility", default="reversible")
    item.add_argument("--critical", action="store_true")
    item.add_argument(
        "--impasse",
        action="store_true",
        help="no role in the run knows what needs doing (never mere uncertainty or risk)",
    )
    item.add_argument(
        "--authority",
        action="append",
        default=[],
        help=(
            "utterance id(s) cited as authority for proceeding, as "
            "<speaker>:<position>:<line-digest>:<surfaced>. The tier is DERIVED; "
            "the strongest cited authority binds and can only narrow the routing."
        ),
    )

    announce = sub.add_parser("announce", help="record a consequential action")
    announce.add_argument(
        "--root",
        required=True,
        help=(
            f"Run directory. The caller needs read and write access to {ANNOUNCEMENT_REGISTER} "
            "to check the final newline before appending."
        ),
    )
    announce.add_argument("--action", required=True)
    announce.add_argument("--reversibility", default="reversible")
    announce.add_argument("--inverse", default="")

    arguments = parser.parse_args()
    try:
        if arguments.command == "item":
            return _item(arguments)
        return _announce(arguments)
    except EngagementError as exc:
        print(f"engagement-route refused: {exc}", file=sys.stderr)
        return 64
    except OSError as exc:
        print(f"engagement-route refused: {exc}", file=sys.stderr)
        return 70


if __name__ == "__main__":
    # An unconfigured run is treated as interactive by run_engagement(), never
    # as autonomous: silence is not consent to run dark.
    assert normalize(INTERACTIVE) == INTERACTIVE
    raise SystemExit(main())
