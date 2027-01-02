"""Independent fixture-only legacy-entrypoint compatibility controls."""

import json
import sys
from pathlib import Path

import pytest

from harness import run_record
from tests.test_agent_entrypoints import executable
from tests.test_harness_scripts import HARNESS, ordinary_message_fixture, run


def legacy_fixture(tmp_path):
    observed = tmp_path / "queue.json"
    wrapper = executable(tmp_path / "entrypoints" / "codex", (
        f"#!{sys.executable}\nimport json, pathlib, sys\n"
        f"pathlib.Path({str(observed)!r}).write_text(json.dumps(sys.argv[1:]))\n"
    ))
    operator, root, env, _ = ordinary_message_fixture(tmp_path, entrypoints=wrapper.parent)
    marker = tmp_path / "foreign-agent-invoked"
    legacy = executable(wrapper.parent / "agent", (
        f"#!{sys.executable}\nfrom pathlib import Path\n"
        f"Path({str(marker)!r}).touch()\nraise SystemExit(93)\n"
    ))
    record = root / "harness.json"
    doc = json.loads(record.read_text())
    doc["agent_bin"]["entries"]["agent"] = str(legacy.resolve())
    # Reconstruct a historical fixture record; no live runs or settings.
    record.write_text(json.dumps(doc))
    return observed, marker, legacy, operator, root, env, doc


def test_historical_generic_binding_does_not_block_unrelated_codex_queue(tmp_path):
    observed, marker, legacy, operator, root, env, doc = legacy_fixture(tmp_path)
    original = (root / "harness.json").read_bytes()
    directory, custom_claude = run_record.retained_agent_bin(doc)
    assert directory == str(legacy.parent) and not custom_claude
    binary = tmp_path / "factory-bin"
    executable(binary / "ollama", '#!/bin/sh\n[ "$1" = show ] && [ "$2" = chosen-local:latest ]\n')
    tmux = binary / "tmux"
    tmux.write_text(tmux.read_text().replace('printf "1\\n"', 'printf "0\\n"'))
    lane = root / "tmux-lanes"
    lane.mkdir()
    thread = "12345678-1234-4234-8234-123456789abc"
    (lane / "coder-thread-id").write_text(thread + "\n")
    (lane / "coder-launch.jsonl").write_text(json.dumps({
        "schema_version": "factory-tmux-lane-launch/1", "status": "active", "mode": "launch",
        "run_id": "r1", "role": "coder", "agent": "codex-ollama",
        "model": "chosen-local:latest", "repository": str(operator),
    }) + "\n")
    result = run(["bash", str(HARNESS / "tmux_lane_message.sh"), "r1", "validator", "coder",
                  "status", "--runs", str(root.parent)], operator, env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "NOT delivered" in result.stdout
    argv = json.loads(observed.read_text())
    queue = argv.index("queue")
    assert argv[queue:queue + 4] == ["queue", "--thread", thread, "--message"]
    assert "FACTORY_STATUS_PROBE" in argv[queue + 4]
    assert not marker.exists() and (root / "harness.json").read_bytes() == original


def test_legacy_generic_binding_change_and_new_creation_refuse(tmp_path):
    _, marker, legacy, _, root, _, doc = legacy_fixture(tmp_path)
    # A new run never starts a role through the generic name; the entry is left alone.
    assert list(run_record.agent_entrypoints(str(legacy.parent))) == ["codex"]
    new = executable(tmp_path / "other" / "agent", "#!/bin/sh\nexit 94\n")
    legacy.unlink()
    legacy.symlink_to(new)
    with pytest.raises(ValueError, match="retargeted agent"):
        run_record.retained_agent_bin(doc)
    assert str(Path(doc["agent_bin"]["entries"]["agent"])) != str(new.resolve())
    assert not marker.exists()


def test_retained_cursor_generic_binding_does_not_fallback_to_ambient_native(
    tmp_path, monkeypatch,
):
    _, marker, legacy, _, root, _, doc = legacy_fixture(tmp_path)
    original = (root / "harness.json").read_bytes()
    dedicated = executable(tmp_path / "ambient" / "cursor-agent", "#!/bin/sh\nexit 95\n")
    monkeypatch.setenv("PATH", str(dedicated.parent) + ":/usr/bin:/bin")
    with pytest.raises(ValueError, match="retained Cursor binding.*ambiguous agent"):
        run_record._coordinator_executable("orchestrator", "cursor-agent", str(legacy.parent), doc)
    assert not marker.exists() and (root / "harness.json").read_bytes() == original
