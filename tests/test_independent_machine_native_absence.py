"""V4 native sidecar absence is truthful; ordinary nonnative custody stays durable."""

import importlib
import subprocess
import sys
from pathlib import Path

from tests.test_independent_machine_invocation import invocations, lane, read, rows
from tests.test_independent_machine_invocation import owned_run as _owned_run
from tests.test_independent_machine_invocation_boundaries import hosted

owned_run = _owned_run


def test_native_subprocess_boundary_refuses_only_inert_fixture_then_direct_receipts_remain(
    owned_run, monkeypatch
):
    root, _, _ = owned_run
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "harness"))
    module = importlib.import_module("machine_invocation")
    actual_popen = subprocess.Popen
    actual_identity = module.retained_identity
    called = []
    direct = [sys.executable, "-c", "import time;time.sleep(.12);raise SystemExit(11)"]
    native_phase = True

    def identity(*args, **kwargs):
        assert not native_phase, "native path must not perform optional identity setup"
        return actual_identity(*args, **kwargs)

    def capture(argv, *args, **kwargs):
        assert "--begin-state" not in argv, "native optional helper is prohibited"
        if str(root / "inert-hosted-fixture") in str(argv):
            assert native_phase
            assert callable(kwargs.get("preexec_fn"))
            called.append("native")
            # Real native constructor reached the final process call; no provider
            # or preexec executes. Failure may be after creation; do not infer it.
            raise OSError("fixture native process boundary")
        if list(argv) == direct:
            assert not native_phase
            called.append("direct")
        return actual_popen(argv, *args, **kwargs)

    monkeypatch.setattr(module, "retained_identity", identity)
    monkeypatch.setattr(subprocess, "Popen", capture)
    assert hosted(root) == 127
    assert called == ["native"]
    assert not list((root / "machine-invocations").glob("*/*.json"))
    assert rows(root / "coder-exits.jsonl")[-1]["rc"] == 127

    native_phase = False
    assert lane(root, direct) == 11
    assert called == ["native", "direct"]
    (folder,) = invocations(root)
    begin = read(folder / "begin.json")
    terminal = read(folder / "terminal.json")
    assert begin["invocation_id"] == terminal["invocation_id"] == folder.name
    assert terminal["child_returncode"] == terminal["wrapper_returncode"] == 11
    assert terminal["launch_to_return_ns"] > 0
    assert terminal["authority"] == "none"
    assert [row["rc"] for row in rows(root / "coder-exits.jsonl")] == [127, 11]
