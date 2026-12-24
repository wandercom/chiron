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


def test_native_launch_never_waits_for_optional_helper_handshake(owned_run, monkeypatch):
    import time

    from tests.test_independent_machine_invocation import rows

    root, _, _ = owned_run
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "harness"))
    real_popen = subprocess.Popen
    helpers = []
    native = []

    def intercept(argv, *args, **kwargs):
        if "--begin-state" in argv:
            helpers.append(1)
            time.sleep(0.85)  # stall in constructor before any returned helper handle
            raise OSError("fixture optional handshake unavailable")
        if str(root / "inert-hosted-fixture") in str(argv):
            native.append(callable(kwargs.get("preexec_fn")))
            raise OSError("fixture prevents native process creation")
        return real_popen(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", intercept)
    assert hosted(root) == 127
    assert native == [True]
    assert not helpers, "native launch traversed optional helper handshake"
    assert not list((root / "machine-invocations").glob("*/*.json"))
    assert rows(root / "coder-exits.jsonl")[-1]["rc"] == 127


def test_native_boundary_has_no_optional_prelaunch_metadata_or_sidecar(owned_run, monkeypatch):
    from tests.test_independent_machine_invocation import rows

    root, _, _ = owned_run
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "harness"))
    mod = importlib.import_module("machine_invocation")
    real_popen = subprocess.Popen
    before = []

    def unexpected(*args, **kwargs):
        before.append("optional")
        raise AssertionError("native optional receipt unexpectedly started")

    def intercept(argv, *args, **kwargs):
        if "--begin-state" in argv:
            unexpected()
        if str(root / "inert-hosted-fixture") in str(argv):
            before.append("native")
            assert callable(kwargs.get("preexec_fn"))
            raise OSError("fixture prevents native process creation")
        return real_popen(argv, *args, **kwargs)

    monkeypatch.setattr(mod, "retained_identity", unexpected)
    monkeypatch.setattr(subprocess, "Popen", intercept)
    assert hosted(root) == 127
    assert before == ["native"]
    assert not list((root / "machine-invocations").glob("*/*.json"))
    assert rows(root / "coder-exits.jsonl")[-1]["rc"] == 127
