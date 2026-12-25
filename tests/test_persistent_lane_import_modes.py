"""The same read-only native receipt inspection works in both launcher import modes."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

FACTORY = Path(__file__).resolve().parents[1]

PROBE = """
import json
from pathlib import Path

root = Path.cwd()
worker = {"pid": 900101, "started": "worker-fixture"}
wrapper = {"pid": 900102, "started": "wrapper-fixture"}
watchdog.process_snapshot = lambda: {
    worker["pid"]: {**worker, "ppid": wrapper["pid"], "state": "S"},
    wrapper["pid"]: {**wrapper, "ppid": 1, "state": "S"},
}
receipt = {"schema": "factory-worker-process/1", "slot": "orchestrator",
           "status": "running", "worker": worker, "wrapper": wrapper}
(root / "orchestrator-process.json").write_text(json.dumps(receipt))
record = {"schema": lane.SCHEMA, "root": str(root), "slot": "orchestrator",
          "worker": worker, "wrapper": wrapper, "transport": "native-terminal",
          "session_started": True, "session_id": "fixture-session",
          "phase": "asking-operator", "asking": "permission_prompt",
          "last_native_event": {"event": "Notification", "at": 123.0}}
(root / "orchestrator-persistent.json").write_text(json.dumps(record))
assert lane.inspect(root, "orchestrator") == {**record, "process_state": "running"}
"""


@pytest.mark.parametrize("mode", ["package", "script"])
def test_clean_import_and_receipt_inspection_bind_the_correct_local_modules(tmp_path, mode):
    if mode == "package":
        imports = (
            "import harness.persistent_lane as lane\n"
            "import harness.lane_watchdog as watchdog\n"
            "assert lane.agents.__name__ == 'harness.agents'\n"
            "assert lane.dash_status.__name__ == 'harness.dash_status'\n"
        )
        search = str(FACTORY)
    else:
        imports = (
            "import persistent_lane as lane\n"
            "import lane_watchdog as watchdog\n"
            "assert lane.agents.__name__ == 'agents'\n"
            "assert lane.dash_status.__name__ == 'dash_status'\n"
        )
        search = os.pathsep.join((str(FACTORY / "harness"), str(FACTORY)))
    result = subprocess.run(
        [sys.executable, "-c", imports + PROBE], cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "PYTHONPATH": search,
             "PYTHONNOUSERSITE": "1"},
        capture_output=True, text=True, timeout=15, check=False,
    )
    assert result.returncode == 0, result.stderr
