"""Native constructor subprocess-boundary fixture; no real child or preexec call."""

import importlib
import subprocess
import threading
from pathlib import Path

from tests.test_independent_machine_invocation import owned_run as _owned_run
from tests.test_independent_machine_invocation_boundaries import hosted

owned_run = _owned_run


def test_no_active_optional_publisher_at_native_preexec_boundary(owned_run, monkeypatch):
    root, _, _ = owned_run
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "harness"))
    mod = importlib.import_module("machine_invocation")
    write = mod._write_once
    popen = subprocess.Popen
    entered = threading.Event()
    released = threading.Event()
    finished = threading.Event()
    observed = []

    def blocked_begin(fd, name, raw):
        if name == "begin.json":
            entered.set()
            released.wait(2.0)
            try:
                return write(fd, name, raw)
            finally:
                finished.set()
        return write(fd, name, raw)

    def inert_native_popen(argv, *args, **kwargs):
        if str(root / "inert-hosted-fixture") in str(argv):
            # Observe actual constructor's process boundary without executing
            # preexec function, fork, or provider. Existing host process remains untouched.
            observed.append(
                (callable(kwargs.get("preexec_fn")), entered.is_set() and not finished.is_set())
            )
            raise OSError("fixture refuses native process creation")
        return popen(argv, *args, **kwargs)

    monkeypatch.setattr(mod, "_write_once", blocked_begin)
    monkeypatch.setattr(subprocess, "Popen", inert_native_popen)
    try:
        assert hosted(root) == 127
        assert len(observed) == 1
        assert not (observed[0][0] and observed[0][1]), (
            "native preexec_fn boundary reached while optional publisher thread active"
        )
    finally:
        released.set()
        if entered.is_set():
            finished.wait(3)


def test_native_begin_helper_is_bounded_and_bad_state_never_qualifies(owned_run, monkeypatch):
    import sys
    import time

    root, _, _ = owned_run
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "harness"))
    real_popen = subprocess.Popen
    helpers = []
    reached = []
    started = time.monotonic()

    def intercept(argv, *args, **kwargs):
        if "--begin-state" in argv:
            assert list(argv[:3]) == [sys.executable, "-I", "-S"]
            assert Path(argv[3]).is_absolute()
            assert Path(argv[3]).name == "machine_invocation.py"
            assert Path(argv[5]) == root and argv[6] == "coder" and argv[7]
            assert kwargs.get("env") == {}
            assert kwargs.get("preexec_fn") is None
            # Actual owned inert subprocess only. Its hypothetical unbounded
            # stdout/exit is intentionally later than the public helper budget.
            child = real_popen(
                [sys.executable, "-I", "-S", "-c", "import time;time.sleep(4)"], *args, **kwargs
            )
            helpers.append(child)
            return child
        if str(root / "inert-hosted-fixture") in str(argv):
            reached.append(time.monotonic())
            assert callable(kwargs.get("preexec_fn"))
            raise OSError("fixture prevents native child")
        return real_popen(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", intercept)
    try:
        assert hosted(root) == 127
        assert len(helpers) == 1
        assert len(reached) == 1 and reached[0] - started < 2.5
        assert "machine-invocation-unavailable" in (root / "coder-lane.log").read_text()
        assert not list((root / "machine-invocations").glob("*/terminal.json"))
    finally:
        for helper in helpers:
            if helper.poll() is None:
                helper.kill()
            helper.wait(timeout=3)


def test_native_begin_helper_malformed_envelope_is_held(owned_run, monkeypatch):
    import sys

    root, _, _ = owned_run
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "harness"))
    real_popen = subprocess.Popen
    helper_count = []
    native_count = []

    def intercept(argv, *args, **kwargs):
        if "--begin-state" in argv:
            helper_count.append(1)
            return real_popen(
                [sys.executable, "-I", "-S", "-c", "print('MALFORMED-FIXTURE-STATE')"],
                *args,
                **kwargs,
            )
        if str(root / "inert-hosted-fixture") in str(argv):
            native_count.append(1)
            raise OSError("fixture prevents native child")
        return real_popen(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", intercept)
    assert hosted(root) == 127
    assert helper_count == native_count == [1]
    log = (root / "coder-lane.log").read_text()
    assert "machine-invocation-unavailable" in log
    assert "MALFORMED-FIXTURE-STATE" not in log
    assert not list((root / "machine-invocations").glob("*/terminal.json"))


def test_timely_real_native_helper_retains_only_bound_unconfirmed_constructor(
    owned_run, monkeypatch
):
    import sys

    from tests.test_independent_machine_invocation import invocations, read, rows

    root, _, _ = owned_run
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "harness"))
    real_popen = subprocess.Popen
    helper_count = []
    native_count = []

    def intercept(argv, *args, **kwargs):
        if "--begin-state" in argv:
            helper_count.append(list(argv))
            assert list(argv[:3]) == [sys.executable, "-I", "-S"]
            assert kwargs.get("env") == {}
            return real_popen(argv, *args, **kwargs)
        if str(root / "inert-hosted-fixture") in str(argv):
            native_count.append(1)
            raise OSError("fixture prevents native child")
        return real_popen(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", intercept)
    assert hosted(root) == 127
    assert len(helper_count) == 1 and native_count == [1]
    (folder,) = invocations(root)
    begin = read(folder / "begin.json")
    terminal = read(folder / "terminal.json")
    assert terminal["invocation_id"] == begin["invocation_id"] == folder.name
    assert terminal["state"] == "launch-unconfirmed"
    assert terminal["child_returncode"] is None and terminal["launch_to_return_ns"] is None
    assert rows(root / "coder-exits.jsonl")[-1]["rc"] == 127
