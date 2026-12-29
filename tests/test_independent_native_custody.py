"""Independent native launch custody and retained operation contract, fixture-only."""
from __future__ import annotations

import json
import shlex
from pathlib import Path

import pytest

from tests import test_lane_controls as lane
from tests.test_harness_scripts import HARNESS, read_chain, run


@pytest.mark.parametrize("available", [False, True])
def test_effective_runtime_catalog_is_the_launch_catalog(tmp_path: Path, available: bool) -> None:
    lanes = lane.Lanes(tmp_path / "run")
    lane._cursor_stub(lanes.stub, signed_in=True)
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    observed = tmp_path / "effective.log"
    lane._cursor_stub(runtime, signed_in=True)
    binary = runtime / "cursor-agent"
    fixture = binary.read_text()
    if not available:
        fixture = fixture.replace(
            "composer-fixture - Fixture model", "composer-other - Other model",
        )
    fixture = fixture.replace(
        "#!/usr/bin/env bash\n",
        "#!/usr/bin/env bash\n"
        f"printf '%s\\n' \"$*\" >> {shlex.quote(str(observed))}\n",
    )
    binary.write_text(fixture)
    binary.chmod(0o555)
    runtime.chmod(0o555)
    try:
        result = lanes.lane("coder", "--agent", "cursor-agent", "--model", "composer-fixture",
                            "--runtime-dir", str(runtime))
    finally:
        runtime.chmod(0o755)
        binary.chmod(0o755)
    assert observed.exists(), "effective executable was never probed"
    calls = observed.read_text().splitlines()
    assert any(x.startswith("status") for x in calls)
    assert "models" in calls
    if available:
        assert result.returncode == 0, result.stdout + result.stderr
        [window] = lanes.windows("coder")
        assert str(binary) in window, "launch must use authenticated absolute executable"
    else:
        assert result.returncode != 0
        assert "composer-fixture" in result.stderr and "composer-other" in result.stderr
        assert lanes.windows("coder") == []


@pytest.mark.parametrize("fault", ["cross-family", "malformed-config"])
def test_freeze_keeps_retained_native_custody_despite_current_defaults(
    tmp_path: Path, fault: str,
) -> None:
    lanes = lane.Lanes(tmp_path)
    assert lanes.lane("tester").returncode == 0
    current = dict(lanes.env)
    if fault == "cross-family":
        current.update(FACTORY_TESTER_AGENT="cursor-agent", FACTORY_TESTER_MODEL="gemini-fixture")
    else:
        Path(current["FACTORY_CONFIG"]).write_text("not [valid toml :::")
    before = lanes.tmux_log.read_text()
    result = run(["bash", str(HARNESS / "tmux_lane.sh"), "r1", "tester", "freeze",
                  "--runs", str(lanes.root.parent)], lanes.operator, current)
    assert result.returncode == 64
    assert "committed SHA" in result.stderr and "endgame.sh" in result.stderr
    assert lanes.tmux_log.read_text() == before
    assert not list((lanes.root / "validation").glob("*/result.json"))
    records = read_chain(lanes.root / "tmux-lanes/tester-launch.jsonl")
    assert records[-1]["agent"] == "codex-interactive"


def test_retire_probe_explicit_no_effect_without_new_model_selection(tmp_path: Path) -> None:
    lanes = lane.Lanes(tmp_path)
    before = lanes.tmux_log.read_text()
    result = run(["bash", str(HARNESS / "tmux_lane.sh"), "r1", "tester", "retire-probe",
                  "--round", "fixture-probe", "--reason", "fixture unavailable",
                  "--runs", str(lanes.root.parent)], lanes.operator,
                 {**lanes.env, "FACTORY_TESTER_AGENT": "cursor-agent",
                  "FACTORY_TESTER_MODEL": "gemini-fixture"})
    assert result.returncode != 0
    assert "retire-probe is not implemented" in result.stderr
    assert lanes.tmux_log.read_text() == before


@pytest.mark.parametrize("record_dedicated", [False, True])
def test_nonexecutable_bare_agent_is_not_a_retained_entry(
    tmp_path: Path, monkeypatch, record_dedicated: bool,
) -> None:
    entries = tmp_path / "entries"
    entries.mkdir()
    if record_dedicated:
        lane._cursor_stub(entries, signed_in=True)
    else:
        lane._codex_stub(entries, signed_in=True)
    (entries / "agent").write_text("non-executable unrelated note")
    (entries / "agent").chmod(0o600)
    original = lane.factory_ignition_env

    def seeded(path, root):
        env, log = original(path, root)
        return {**env, "FACTORY_AGENT_BIN": str(entries)}, log

    monkeypatch.setattr(lane, "factory_ignition_env", seeded)
    lanes = lane.Lanes(tmp_path / "run")
    doc = json.loads((lanes.root / "harness.json").read_text())
    assert "agent" not in doc["agent_bin"]["entries"]
    if record_dedicated:
        assert "cursor-agent" in doc["agent_bin"]["entries"]
    else:
        assert "cursor-agent" not in doc["agent_bin"]["entries"]
        lane._cursor_stub(lanes.stub, signed_in=True)
    result = lanes.lane("coder", "--agent", "cursor-agent", "--model", "composer-fixture")
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(lanes.windows("coder")) == 1
    assert (entries / "agent").read_text() == "non-executable unrelated note"


def test_custom_entrypoint_docs_name_dedicated_cursor() -> None:
    text = (HARNESS.parent / "README.md").read_text()
    assert "`agent` (Cursor)" not in text
    assert "`cursor-agent` (Cursor)" in text
