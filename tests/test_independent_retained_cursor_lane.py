"""Synthetic historical generic Cursor binding: no ambient fallback launch."""

import json
import sys

from tests.test_agent_entrypoints import executable
from tests.test_lane_controls import Lanes, _cursor_stub


def test_historical_cursor_lane_launch_cannot_select_ambient_dedicated(tmp_path):
    lanes = Lanes(tmp_path)
    marker = tmp_path / "generic-agent-ran"
    legacy = executable(tmp_path / "entrypoints" / "agent", (
        f"#!{sys.executable}\nfrom pathlib import Path\n"
        f"Path({str(marker)!r}).touch()\nraise SystemExit(93)\n"
    ))
    record = lanes.root / "harness.json"
    doc = json.loads(record.read_text())
    doc["agent_bin"] = {
        "directory": str(legacy.parent), "entries": {"agent": str(legacy.resolve())},
    }
    record.write_text(json.dumps(doc))
    original = record.read_bytes()
    _cursor_stub(lanes.stub, signed_in=True)
    result = lanes.lane("coder", "--agent", "cursor-agent", "--model", "composer-fixture")
    assert result.returncode != 0
    assert "retained Cursor binding" in result.stderr and "ambiguous agent" in result.stderr
    assert lanes.windows("coder") == [] and not marker.exists()
    assert record.read_bytes() == original
