"""The executable half of engagement: what gets recorded instead of asked."""

from __future__ import annotations

import errno
import fcntl
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from factory_core import engagement as eng

HARNESS = Path(__file__).resolve().parents[1] / "harness"


def run_root(tmp_path: Path, engagement: str, channel: str | None = None) -> Path:
    root = tmp_path / "run"
    root.mkdir(exist_ok=True)
    (root / "harness.json").write_text(
        json.dumps({"engagement": engagement, "question_channel": channel}),
        encoding="utf-8",
    )
    return root


def route(root: Path, *args: str) -> dict:
    finished = subprocess.run(
        [sys.executable, str(HARNESS / "engagement_route.py"), "item", "--root", str(root), *args],
        env={"PATH": os.defpath},
        timeout=15,
        capture_output=True,
        text=True,
        check=False,
    )
    assert finished.returncode == 0, finished.stderr
    return json.loads(finished.stdout)


def register(root: Path, name: str) -> list[dict]:
    path = root / "registers" / name
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def test_autonomous_records_and_never_sends(tmp_path: Path) -> None:
    root = run_root(tmp_path, "autonomous")
    record = route(
        root,
        "--subject",
        "who owns the hold TTL",
        "--undeterminable",
        "--owned-here",
        "--basis",
        "weak",
    )
    assert record["action"] == "record-escalation"
    assert "delivery" not in record
    assert register(root, "escalations.jsonl")[0]["subject"] == "who owns the hold TTL"


def test_a_determinable_item_is_decided_and_not_written_to_a_register(tmp_path: Path) -> None:
    root = run_root(tmp_path, "autonomous")
    record = route(root, "--subject", "the schema already says this", "--owned-here")
    assert record["action"] == "decide-locally"
    assert register(root, "assumptions.jsonl") == []
    assert register(root, "escalations.jsonl") == []


def test_scheduled_sends_a_genuine_impasse_through_the_configured_channel(tmp_path: Path) -> None:
    sent = tmp_path / "sent.txt"
    script = tmp_path / "channel.py"
    script.write_text(WRITER % str(sent), encoding="utf-8")
    channel = f"{shell_quote(sys.executable)} {shell_quote(str(script))}"
    root = run_root(tmp_path, "scheduled", channel)
    # F-chiron-259-1: contention after delivery must not invite a duplicate retry.
    path = root / "registers" / "escalations.jsonl"
    path.parent.mkdir()
    with path.open("wb") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        record = route(
            root,
            "--subject",
            "irreversible cutover with a weak basis",
            "--undeterminable",
            "--owned-here",
            "--impasse",
            "--basis",
            "weak",
            "--reversibility",
            "irreversible",
        )
    assert record["action"] == "notify-channel"
    assert record["delivery"]["sent"] is True
    assert "irreversible cutover" in sent.read_text()
    (saved,) = register(root, path.name)
    assert saved["subject"] == "irreversible cutover with a weak basis"
    assert saved["delivery"]["sent"] is True


def test_a_failing_channel_records_unsent_and_still_does_not_block(tmp_path: Path) -> None:
    root = run_root(tmp_path, "scheduled", "/nonexistent/channel")
    record = route(
        root,
        "--subject",
        "weak basis on a Critical surface",
        "--undeterminable",
        "--owned-here",
        "--impasse",
        "--basis",
        "weak",
        "--critical",
    )
    assert record["action"] == "notify-channel"
    assert record["delivery"]["sent"] is False
    assert register(root, "escalations.jsonl")[0]["delivery"]["sent"] is False


def test_an_unconfigured_run_is_interactive_never_dark(tmp_path: Path) -> None:
    root = tmp_path / "bare"
    root.mkdir()
    (root / "harness.json").write_text("{}", encoding="utf-8")
    record = route(
        root, "--subject", "no role knows", "--undeterminable", "--owned-here", "--impasse"
    )
    assert record["engagement"] == "interactive"
    assert record["action"] == "block-for-human"


def test_an_interactive_run_decides_a_weak_irreversible_item_without_waiting(
    tmp_path: Path,
) -> None:
    """The impasse rule: the human being present is not a reason to stop and ask."""
    root = run_root(tmp_path, "interactive")
    record = route(
        root,
        "--subject",
        "irreversible cutover on a Critical surface",
        "--undeterminable",
        "--owned-here",
        "--basis",
        "weak",
        "--reversibility",
        "irreversible",
        "--critical",
    )
    assert record["action"] == "record-escalation"
    assert register(root, "escalations.jsonl")[0]["subject"].startswith("irreversible")


def test_every_external_action_lands_in_the_side_effect_register(tmp_path: Path) -> None:
    root = run_root(tmp_path, "autonomous")
    finished = subprocess.run(
        [
            sys.executable,
            str(HARNESS / "engagement_route.py"),
            "announce",
            "--root",
            str(root),
            "--action",
            "push tag v1.2.3",
            "--reversibility",
            "irreversible",
            "--inverse",
            "delete the tag before anyone fetches it",
        ],
        env={"PATH": os.defpath},
        timeout=15,
        capture_output=True,
        text=True,
        check=False,
    )
    assert finished.returncode == 0, finished.stderr
    row = json.loads(finished.stdout)
    assert row["disposition"] == "proceeded"
    assert register(root, "side-effects.jsonl")[0]["inverse"].startswith("delete the tag")


WRITER = "import sys,pathlib; pathlib.Path(%r).write_text(sys.stdin.read())"


def shell_quote(text: str) -> str:
    import shlex

    return shlex.quote(text)


# F-chiron-259-1. Limit only the CLI child so the real append runs out of space
# after twelve bytes while stdout and stderr remain unrestricted pipes.
LIMIT_FILE_SIZE = """
import os, resource, sys
limit = int(sys.argv[1])
resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))
os.execv(sys.executable, [sys.executable, *sys.argv[2:]])
"""
HISTORY = (
    b'{"action": "prepare demo", "disposition": "proceeded"}\n'
    b'{"action": "stage demo", "disposition": "proceeded"}\n'
)


def announce(root: Path, limit: int | None = None) -> subprocess.CompletedProcess[str]:
    launcher = ["-c", LIMIT_FILE_SIZE, str(limit)] if limit is not None else []
    return subprocess.run(
        [
            sys.executable,
            *launcher,
            "-B",
            str(HARNESS / "engagement_route.py"),
            "announce",
            "--root",
            str(root),
            "--action",
            "publish demo",
        ],
        env={"PATH": os.defpath},
        timeout=15,
        capture_output=True,
        text=True,
        check=False,
    )


def assert_refused(result: subprocess.CompletedProcess[str]) -> None:
    assert result.returncode == 70, (result.stdout, result.stderr)
    assert result.stdout == ""
    assert result.stderr.strip()
    # T4/T35: a directory named "proceeded" is not a routing decision.
    assert not re.search(r'"disposition"\s*:\s*"proceeded"', result.stderr)


def assert_register_named(result: subprocess.CompletedProcess[str], path: Path) -> None:
    root = path.parent.parent
    assert str(path.relative_to(root)) in result.stderr
    assert str(root) not in result.stderr


def assert_repair_required(result: subprocess.CompletedProcess[str], path: Path) -> None:
    """F-chiron-259-1 / W8: an unnamed error or an unconditional retry risks further damage."""
    assert_refused(result)
    assert_register_named(result, path)
    repair = r"\b(?:repair|fix|restor)\w*\b"
    assert_required_before_retry(result.stderr, repair)


def assert_required_before_retry(diagnostic: str, step: str) -> None:
    message = diagnostic.casefold()
    retry = r"\b(?:retr(?:y|ies)\w*|try again)\b"
    assert re.search(
        rf"{step}.*?\b(?:before|first|then)\b.*?{retry}|"
        rf"{retry}.*?\b(?:after|until|once|when)\b.*?{step}|"
        rf"\b(?:after|once|when)\b.*?{step}.*?{retry}",
        message,
        re.DOTALL,
    ), message


def test_interrupted_append_identifies_error_and_requires_inspection(tmp_path: Path) -> None:
    """W8: a bare OS error gives no way to assess a partial write before retry."""
    parent = tmp_path / "proceeded"
    parent.mkdir()
    root = run_root(parent, "interactive")
    path = root / "registers" / "side-effects.jsonl"
    path.parent.mkdir()
    path.write_bytes(HISTORY)

    result = announce(root, limit=len(HISTORY) + 12)

    assert_refused(result)
    assert path.read_bytes() == HISTORY + b'{"action":"p'
    assert os.strerror(errno.EFBIG) in result.stderr
    assert_register_named(result, path)
    inspect = r"\b(?:inspect|check|examine|review|verify|look at)\w*\b"
    assert_required_before_retry(result.stderr, inspect)


@pytest.mark.parametrize("prior", [b"", HISTORY], ids=["first-entry", "after-history"])
def test_retry_cannot_append_to_an_interrupted_announcement(tmp_path: Path, prior: bytes) -> None:
    """F-chiron-259-1 regression: even a fragment with no prior rows blocks retry."""
    root = run_root(tmp_path, "interactive")
    path = root / "registers" / "side-effects.jsonl"
    path.parent.mkdir()
    path.write_bytes(prior)
    damaged = prior + b'{"action":"p'

    assert_refused(announce(root, limit=len(prior) + 12))
    assert path.read_bytes() == damaged

    assert_repair_required(announce(root), path)
    assert path.read_bytes() == damaged


def test_valid_json_without_a_final_newline_still_blocks_announcement(tmp_path: Path) -> None:
    root = run_root(tmp_path, "interactive")
    path = root / "registers" / "side-effects.jsonl"
    path.parent.mkdir()
    unterminated = HISTORY.rstrip(b"\n")
    path.write_bytes(unterminated)
    assert_repair_required(announce(root), path)
    assert path.read_bytes() == unterminated


@pytest.mark.parametrize("prior", [b"", HISTORY], ids=["empty", "complete"])
@pytest.mark.parametrize("lock", [fcntl.LOCK_SH, fcntl.LOCK_EX], ids=["reader", "writer"])
def test_announcement_requires_exclusive_access(tmp_path: Path, prior: bytes, lock: int) -> None:
    """F-chiron-259-1: an empty file must not bypass a competing lock."""
    root = run_root(tmp_path, "interactive")
    path = root / "registers" / "side-effects.jsonl"
    path.parent.mkdir()
    path.write_bytes(prior)
    with path.open("r+b") as held:
        fcntl.flock(held, lock)
        result = announce(root)
        assert_refused(result)
    assert path.read_bytes() == prior
    # W8: a bare OS error leaves the caller guessing which register and when to retry.
    assert_register_named(result, path)
    assert os.strerror(errno.EWOULDBLOCK) in result.stderr
    message = result.stderr.casefold()
    assert "lock" in message
    assert re.search(r"\b(retry\w*|try again)\b", message), message
    assert re.search(r"\b(available|released?|free|clears?|unlocked|lifted)\b", message), message
    assert re.search(r"\b(when|once|after|until|then)\b", message), message
    assert_one_announcement(announce(root), path, prior)


@pytest.mark.parametrize("prior", [b"", HISTORY], ids=["empty", "complete"])
def test_empty_and_complete_registers_gain_one_readable_announcement(
    tmp_path: Path, prior: bytes
) -> None:
    root = run_root(tmp_path, "interactive")
    path = root / "registers" / "side-effects.jsonl"
    path.parent.mkdir()
    path.write_bytes(prior)
    assert_one_announcement(announce(root), path, prior)


def assert_one_announcement(
    result: subprocess.CompletedProcess[str], path: Path, prior: bytes
) -> None:
    assert result.returncode == 0, result.stderr
    decision = json.loads(result.stdout)
    assert decision["action"] == "publish demo"
    assert decision["disposition"] == "proceeded"
    assert decision["engagement"] == "interactive"
    contents = path.read_bytes()
    assert contents.startswith(prior)
    line, end = contents[len(prior) :].split(b"\n")
    assert end == b""
    assert json.loads(line) == decision


def test_busy_assumptions_register_still_records_the_decision(tmp_path: Path) -> None:
    root = run_root(tmp_path, "interactive")
    path = root / "registers" / "assumptions.jsonl"
    path.parent.mkdir()
    with path.open("wb") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        decision = route(root, "--subject", "demo color", "--undeterminable", "--owned-here")
    (saved,) = register(root, path.name)
    assert saved["subject"] == "demo color"
    assert decision["action"] == eng.RECORD_ASSUMPTION
    assert saved["action"] == decision["action"]
