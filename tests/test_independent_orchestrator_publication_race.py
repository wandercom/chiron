"""Post-seal actual watch generation/publication boundary with inert receipts."""

import json
import os
import subprocess
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from harness import run_lifecycle, run_record, seat_supervisor
from tests.test_dash_status_observe import DASH_NOTIFY_TERMINAL
from tests.test_independent_orchestrator_notification import kinds
from tests.test_persistent_lane import eventually, native_terminal

OLD = {"pid": 900101, "started": "fixture-validator-old"}
NEW = {"pid": 900102, "started": "fixture-validator-new"}


class EndPoll(Exception):
    """Bound test-owned watcher without moving a real process."""


def validator_receipt(identity):
    return {
        "schema": "factory-worker-process/1",
        "slot": "validator",
        "status": "running",
        "worker": identity,
        "wrapper": {"pid": 900100, "started": "fixture-wrapper"},
    }


@pytest.mark.parametrize("replace", ["none", "validator", "native"])
@pytest.mark.parametrize("pending_ps", [False, True])
def test_publication_lock_rechecks_current_validator_and_native_report(
    tmp_path, monkeypatch, replace, pending_ps
):
    fixture = native_terminal(tmp_path, monkeypatch, "orchestrator", "claude", DASH_NOTIFY_TERMINAL)
    lane = next(fixture)
    try:
        root = lane.root
        doc = {"run_id": "r", "tmux_socket": "fixture"}
        (lane.folder / "notify-permission_prompt").touch()
        eventually(lambda: lane.raw().get("phase") == "asking-operator")
        validator = root / "validator-process.json"
        validator.write_text(json.dumps(validator_receipt(OLD)))
        native = root / "orchestrator-process.json"
        saved_native = native.read_bytes()
        locks = []

        @contextmanager
        def lock(*args, **kwargs):
            locks.append(1)
            if len(locks) == 1:
                if replace == "validator":
                    validator.write_text(json.dumps(validator_receipt(NEW)))
                elif replace == "native":
                    changed = json.loads(saved_native)
                    changed["worker"] = {"pid": 900103, "started": "other-native-fixture"}
                    native.write_text(json.dumps(changed))
            yield

        def tmux(_doc, *args):
            if args[0] == "has-session":
                return subprocess.CompletedProcess([], 0, "", "")
            if args[0] == "display-message":
                return subprocess.CompletedProcess([], 1, "", "")
            raise AssertionError(f"unexpected tmux operation {args}")

        def stop(_interval):
            raise EndPoll

        # Deterministically exercise the POSIX subprocess timeout wait path on
        # the fixture's real read-only process inventory. An ordinary fast ps
        # can exit before the first nonblocking poll; loaded hosts may not.
        original_try_wait = subprocess.Popen._try_wait
        delayed_waits = []

        def pending_ps_once(process, flags):
            args = process.args
            if (
                isinstance(args, list)
                and os.path.basename(str(args[0])) == "ps"
                and flags & os.WNOHANG
                and not getattr(process, "_fixture_pending", False)
            ):
                process._fixture_pending = True
                delayed_waits.append(1)
                return 0, 0
            return original_try_wait(process, flags)

        with monkeypatch.context() as patch:
            if pending_ps:
                patch.setattr(subprocess.Popen, "_try_wait", pending_ps_once)
            patch.setattr(run_record, "load", lambda *_: (root, doc))
            patch.setattr(seat_supervisor, "kickoff_validator", lambda *_: False)
            patch.setattr(run_lifecycle, "_tmux", tmux)
            patch.setattr(run_lifecycle, "_owned", lambda *_: [])
            patch.setattr(run_lifecycle, "_validator_terminal", lambda *_: None)
            patch.setattr(run_lifecycle, "run_storage_lock", lock)
            # Stop only the watcher's polling loop. Patching the shared time
            # module can interrupt subprocess.wait before the real ps receipt
            # observation reaches the publication lock on a slow host.
            patch.setattr(run_lifecycle, "time", SimpleNamespace(
                sleep=stop, monotonic=run_lifecycle.time.monotonic,
            ))
            try:
                run_lifecycle.watch(root, interval=0.01, ci_interval=100)
            except EndPoll:
                pass
        if pending_ps:
            assert delayed_waits, "fixture must exercise pending ps subprocess wait"
        assert locks
        if replace == "none":
            assert kinds(root) == ["FACTORY_SEAT_DIALOG"]
        else:
            assert not kinds(root)
        assert not (root / run_lifecycle.TERMINAL).exists()
    finally:
        if "saved_native" in locals():
            native.write_bytes(saved_native)
        fixture.close()
