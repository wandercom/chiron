"""Independent truthful dialog observation with owned synthetic tmux/native fixtures."""

from __future__ import annotations

import json
import shlex
import shutil
import subprocess

import pytest

from harness import run_lifecycle, run_record
from tests.test_dash_status_observe import DASH_NOTIFY_TERMINAL, QUESTION_TYPES
from tests.test_persistent_lane import eventually, native_terminal

PROMPT = (
    "Requesting permission for:\n   sleep 300\nRun this command?\n"
    "> 1. Yes, run command\n  4. No, cancel\n"
    "  ctrl+g edit/expand command\n"
)
META = "$1\t@2\t%3\t12345\t80"


def notices(root):
    path = root / "validator/inbox.jsonl"
    return (
        [json.loads(line)["text"] for line in path.read_text().splitlines()]
        if path.exists()
        else []
    )


def kinds(root):
    return [text.split(" ", 1)[0] for text in notices(root)]


def fake_screen(monkeypatch, capture, session="native"):
    def tmux(_doc, *args):
        if args[0] == "display-message":
            return subprocess.CompletedProcess([], 0, f"{META}\t{session}\torchestrator\n", "")
        if args[0] == "capture-pane":
            value = capture()
            return subprocess.CompletedProcess([], 0 if value is not None else 1, value or "", "")
        raise AssertionError(f"unexpected observer tmux operation: {args}")

    monkeypatch.setattr(run_lifecycle, "_tmux", tmux)


def sample(root, doc, state, n=1):
    for _ in range(n):
        run_lifecycle._orchestrator_watch(root, doc, state)


def assert_possible(text):
    assert text.startswith("FACTORY_SEAT_DIALOG_POSSIBLE ")
    assert "screen" in text.lower() and "unverified" in text.lower()
    assert "sleep 300" not in text
    assert "Yes, run command" not in text


def assert_confirmed(text, kind):
    assert text.startswith("FACTORY_SEAT_DIALOG ")
    assert "provider reported an operator question" in text
    assert kind in text
    assert "sleep 300" not in text


def test_real_working_pane_pause_is_possible_not_confirmed_and_then_resumes(tmp_path, monkeypatch):
    assert shutil.which("tmux"), "fixture requires its installed tmux"
    monkeypatch.setenv("TMUX_TMPDIR", "/tmp")
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "base",
        ],
        check=True,
    )
    root = run_record.create(tmp_path / "runs", "truthful", repo, b"synthetic notification")
    _, doc = run_record.load(root.parent, root.name)
    run_lifecycle.record_validator_mode(root, "kickoff")
    ready, release, resumed = [tmp_path / name for name in ("ready", "release", "resumed")]
    command = (
        f"printf %s {shlex.quote(PROMPT)}; touch {shlex.quote(str(ready))}; "
        f"while [ ! -e {shlex.quote(str(release))} ]; do sleep .03; done; "
        f"printf '\\nWORK RESUMED\\n'; touch {shlex.quote(str(resumed))}; exec sleep 30"
    )
    state = {"exits": 0}
    try:
        run_lifecycle._tmux(
            doc, "new-session", "-d", "-s", root.name, "-n", "orchestrator", command
        ).check_returncode()
        eventually(ready.exists)
        sample(root, doc, state)
        assert not notices(root)
        sample(root, doc, state, 3)
        assert kinds(root) == ["FACTORY_SEAT_DIALOG_POSSIBLE"]
        assert_possible(notices(root)[0])
        release.touch()
        eventually(resumed.exists)
        sample(root, doc, state, 3)
        assert kinds(root) == ["FACTORY_SEAT_DIALOG_POSSIBLE"]
        assert not (root / run_lifecycle.TERMINAL).exists()
    finally:
        release.touch()
        run_lifecycle._tmux(doc, "kill-session", "-t", f"={root.name}")


@pytest.mark.parametrize("kind", QUESTION_TYPES)
def test_actual_native_question_is_reported_even_without_readable_screen(
    tmp_path, monkeypatch, kind
):
    fixture = native_terminal(tmp_path, monkeypatch, "orchestrator", "claude", DASH_NOTIFY_TERMINAL)
    lane = next(fixture)
    try:
        root = lane.root
        doc = {"run_id": "r", "tmux_socket": "fixture"}
        state = {"exits": 0}
        fake_screen(monkeypatch, lambda: None)
        (lane.folder / f"notify-{kind}").touch()
        eventually(lambda: lane.raw().get("phase") == "asking-operator")
        sample(root, doc, state, 3)
        assert kinds(root) == ["FACTORY_SEAT_DIALOG"]
        assert_confirmed(notices(root)[0], kind)
        (lane.folder / "emit-stop").touch()
        eventually(lambda: lane.raw().get("phase") == "stop-reported")
        sample(root, doc, state, 2)
        (lane.folder / f"notify-{kind}").touch()
        eventually(lambda: lane.raw().get("phase") == "asking-operator")
        sample(root, doc, state, 3)
        assert kinds(root) == ["FACTORY_SEAT_DIALOG"] * 2
        assert_confirmed(notices(root)[1], kind)
    finally:
        fixture.close()


def test_screen_possible_upgrades_once_to_native_confirmed(tmp_path, monkeypatch):
    fixture = native_terminal(tmp_path, monkeypatch, "orchestrator", "claude", DASH_NOTIFY_TERMINAL)
    lane = next(fixture)
    try:
        root = lane.root
        doc = {"run_id": "r", "tmux_socket": "fixture"}
        state = {"exits": 0}
        fake_screen(monkeypatch, lambda: PROMPT)
        sample(root, doc, state, 3)
        assert kinds(root) == ["FACTORY_SEAT_DIALOG_POSSIBLE"]
        assert_possible(notices(root)[0])
        (lane.folder / "notify-permission_prompt").touch()
        eventually(lambda: lane.raw().get("phase") == "asking-operator")
        sample(root, doc, state, 4)
        assert kinds(root) == ["FACTORY_SEAT_DIALOG_POSSIBLE", "FACTORY_SEAT_DIALOG"]
        assert_confirmed(notices(root)[1], "permission_prompt")
    finally:
        fixture.close()


def test_unreadable_intervening_screen_cannot_be_consecutive(tmp_path, monkeypatch):
    root = tmp_path / "run"
    root.mkdir()
    doc = {"run_id": "run", "tmux_socket": "fixture"}
    state = {"exits": 0}
    screens = iter([PROMPT, None, PROMPT, PROMPT])
    fake_screen(monkeypatch, lambda: next(screens), session=root.name)
    sample(root, doc, state, 3)
    assert not notices(root)
    sample(root, doc, state)
    assert kinds(root) == ["FACTORY_SEAT_DIALOG_POSSIBLE"]
    assert_possible(notices(root)[0])


def test_changing_working_screen_and_nonasking_native_never_confirmed(tmp_path, monkeypatch):
    fixture = native_terminal(tmp_path, monkeypatch, "orchestrator", "claude", DASH_NOTIFY_TERMINAL)
    lane = next(fixture)
    try:
        root = lane.root
        doc = {"run_id": "r", "tmux_socket": "fixture"}
        state = {"exits": 0}
        samples = iter([PROMPT + f"\nworking {i}" for i in range(4)])
        fake_screen(monkeypatch, lambda: next(samples))
        (lane.folder / "notify-idle_prompt").touch()
        eventually(lambda: not (lane.folder / "notify-idle_prompt").exists())
        sample(root, doc, state, 4)
        assert not notices(root)
    finally:
        fixture.close()
