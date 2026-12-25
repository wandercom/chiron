from __future__ import annotations

import importlib
import json
import shlex
import shutil
import subprocess
import uuid

from harness import run_lifecycle, run_record
from tests.test_dash_status_observe import DASH_NOTIFY_TERMINAL
from tests.test_independent_orchestrator_notification import (
    PROMPT,
    assert_possible,
    fake_screen,
    kinds,
    notices,
    sample,
)
from tests.test_persistent_lane import eventually, native_terminal


def test_real_tmux_wrong_window_not_attributed_to_orchestrator(tmp_path, monkeypatch):
    assert shutil.which("tmux")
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
    root = run_record.create(
        tmp_path / "runs", "wrong-window-fixture", repo, b"synthetic notification"
    )
    _, doc = run_record.load(root.parent, root.name)
    run_lifecycle.record_validator_mode(root, "kickoff")
    ready = tmp_path / "coder-ready"
    other = tmp_path / "orchestrator-ready"
    coder = f"printf %s {shlex.quote(PROMPT)}; touch {shlex.quote(str(ready))}; exec sleep 30"
    orch = f"printf %s {shlex.quote(PROMPT)}; touch {shlex.quote(str(other))}; exec sleep 30"
    state = {"exits": 0}
    try:
        run_lifecycle._tmux(
            doc, "new-session", "-d", "-s", root.name, "-n", "coder", coder
        ).check_returncode()
        eventually(ready.exists)
        # Actual orchestrator window existed and exited; the only remaining active pane is coder.
        run_lifecycle._tmux(
            doc, "new-window", "-d", "-t", f"={root.name}", "-n", "orchestrator", "exec sleep 30"
        ).check_returncode()
        run_lifecycle._tmux(
            doc, "kill-window", "-t", f"={root.name}:=orchestrator"
        ).check_returncode()
        shown = run_lifecycle._tmux(
            doc, "list-windows", "-t", f"={root.name}", "-F", "#{window_name}"
        )
        assert shown.returncode == 0 and shown.stdout.strip() == "coder"
        sample(root, doc, state, 3)
        assert not notices(root), "wrong-window Coder screen produced Orchestrator notice"
        # Positive exact Orchestrator target, identical prompt text, remains observable.
        run_lifecycle._tmux(
            doc, "new-window", "-d", "-t", f"={root.name}", "-n", "orchestrator", orch
        ).check_returncode()
        eventually(other.exists)
        sample(root, doc, state, 3)
        assert kinds(root) == ["FACTORY_SEAT_DIALOG_POSSIBLE"]
        assert_possible(notices(root)[0])
    finally:
        run_lifecycle._tmux(doc, "kill-session", "-t", f"={root.name}")


def test_conflicting_valid_session_uuid_never_confirms_retained_question(tmp_path, monkeypatch):
    fixture = native_terminal(tmp_path, monkeypatch, "orchestrator", "claude", DASH_NOTIFY_TERMINAL)
    lane = next(fixture)
    try:
        root = lane.root
        doc = {"run_id": "r", "tmux_socket": "fixture"}
        fake_screen(monkeypatch, lambda: None)
        (lane.folder / "notify-permission_prompt").touch()
        eventually(lambda: lane.raw().get("phase") == "asking-operator")
        path = root / "orchestrator-persistent.json"
        saved = path.read_bytes()
        data = json.loads(saved)
        original = data["session_id"]
        uuid.UUID(original)
        # Native fixture uses a thread-id test marker; production coordinator retains session-id.
        marker = root / "orchestrator-session-id"
        marker.write_text(original + "\n")
        other = str(uuid.uuid4())
        assert other != original
        path.write_text(json.dumps({**data, "session_id": other}))
        try:
            # Process liveness and wrapper custody remain genuine;
            # only conversation binding conflicts.
            current = lane.driver.inspect(root, "orchestrator")
            assert current["session_id"] == other
            sample(root, doc, {"exits": 0}, 2)
            assert not notices(root), "conflicting live conversation identity falsely confirmed"
        finally:
            path.write_bytes(saved)
        sample(root, doc, {"exits": 0}, 2)
        assert kinds(root) == ["FACTORY_SEAT_DIALOG"]
    finally:
        fixture.close()


MISSING_ID_TERMINAL = DASH_NOTIFY_TERMINAL.replace(
    "    emit_pending_notifications()\n",
    "    emit_pending_notifications()\n"
    "    if (folder / 'emit-missing-session-id').exists():\n"
    "        (folder / 'emit-missing-session-id').unlink()\n"
    "        payload = dict(hook_event_name='SessionStart', cwd=os.getcwd())\n"
    "        for group in settings['hooks']['SessionStart']:\n"
    "            for entry in group['hooks']:\n"
    "                subprocess.run(entry['command'], shell=True, "
    "input=json.dumps(payload), text=True, check=True, timeout=5)\n",
)


def test_actual_missing_native_session_start_id_cannot_confirm_stale_question(
    tmp_path, monkeypatch
):
    assert MISSING_ID_TERMINAL != DASH_NOTIFY_TERMINAL
    fixture = native_terminal(tmp_path, monkeypatch, "orchestrator", "claude", MISSING_ID_TERMINAL)
    lane = next(fixture)
    try:
        root = lane.root
        doc = {"run_id": "r", "tmux_socket": "fixture"}
        fake_screen(monkeypatch, lambda: None)
        (root / "orchestrator-session-id").write_text(lane.raw()["session_id"] + "\n")
        (lane.folder / "notify-permission_prompt").touch()
        eventually(lambda: lane.raw().get("phase") == "asking-operator")
        (lane.folder / "emit-missing-session-id").touch()
        eventually(lambda: "observed_session_id" in lane.raw())
        assert lane.raw()["observed_session_id"] == ""
        sample(root, doc, {"exits": 0}, 2)
        assert not notices(root), "empty observed_session_id revived stale native question"
        (lane.folder / "notify-permission_prompt").touch()
        eventually(lambda: "observed_session_id" not in lane.raw())
        sample(root, doc, {"exits": 0}, 2)
        assert kinds(root) == ["FACTORY_SEAT_DIALOG"]
    finally:
        fixture.close()


def test_same_confirmed_screen_no_repeated_possible_on_temporary_inspect_failure(
    tmp_path, monkeypatch
):
    fixture = native_terminal(tmp_path, monkeypatch, "orchestrator", "claude", DASH_NOTIFY_TERMINAL)
    lane = next(fixture)
    try:
        root = lane.root
        doc = {"run_id": "r", "tmux_socket": "fixture"}
        state = {"exits": 0}
        (root / "orchestrator-session-id").write_text(lane.raw()["session_id"] + "\n")
        shown = [PROMPT]
        fake_screen(monkeypatch, lambda: shown[0])
        (lane.folder / "notify-permission_prompt").touch()
        eventually(lambda: lane.raw().get("phase") == "asking-operator")
        sample(root, doc, state, 3)
        assert kinds(root) == ["FACTORY_SEAT_DIALOG"]
        module = importlib.import_module("harness.persistent_lane")

        def unavailable(*_):
            raise OSError("synthetic temporary read fault")

        for _ in range(3):
            with monkeypatch.context() as patch:
                patch.setattr(module, "inspect", unavailable)
                sample(root, doc, state, 3)
            sample(root, doc, state, 3)
        assert kinds(root).count("FACTORY_SEAT_DIALOG") == 1
        assert kinds(root).count("FACTORY_SEAT_DIALOG_POSSIBLE") <= 1, (
            "same screen repeatedly told after transient native read gaps"
        )
        # Distinct unconfirmed screen remains useful, even with retained native question.
        shown[0] = "working...\n You've hit your usage limit · resets 3pm (America/New_York)\n"
        before = len(notices(root))
        sample(root, doc, state, 3)
        assert len(notices(root)) == before + 1
        assert_possible(notices(root)[-1])
        assert "usage_limit" in notices(root)[-1]
    finally:
        fixture.close()
