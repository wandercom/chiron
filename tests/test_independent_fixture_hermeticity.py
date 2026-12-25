"""Independent poison controls: only synthetic config/env and inert fixture executables."""

import hashlib
import json
import os
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from harness import run_record
from tests.test_agent_entrypoints import entrypoints as _entrypoints
from tests.test_coordinator_startup import launch as _launch
from tests.test_harness_scripts import HARNESS, ordinary_message_fixture, run

entrypoints = _entrypoints
launch = _launch


@pytest.fixture
def poison(tmp_path, monkeypatch):
    decoy = tmp_path / "ambient-agent-bin"
    decoy.mkdir()
    fake = decoy / "codex"
    fake.write_text("#!/bin/sh\nexit 98\n")
    fake.chmod(0o755)
    home = tmp_path / "ambient-home"
    home.mkdir()
    cfg = tmp_path / "ambient-config"
    cfg.write_text("# SYNTHETIC-CONFIG-POISON\n")
    keys = {
        "HOME": str(home),
        "PATH": f"{decoy}:/usr/bin:/bin",
        "FACTORY_AGENT_BIN": str(decoy),
        "FACTORY_CONFIG": str(cfg),
        "FACTORY_VALIDATOR_MODEL": "SYNTHETIC-MODEL-POISON",
        "FACTORY_CODER_AGENT": "SYNTHETIC-AGENT-POISON",
        "FACTORY_SEAT_BILLING": "SYNTHETIC-BILLING-POISON",
        "ANTHROPIC_API_KEY": "SYNTHETIC-KEY-POISON",
        "OPENAI_API_KEY": "SYNTHETIC-KEY-POISON",
        "GEMINI_API_KEY": "SYNTHETIC-KEY-POISON",
        "CODEX_HOME": str(home / "codex"),
        "WORKSPACE_ROOT": str(home),
    }
    for key, value in keys.items():
        monkeypatch.setenv(key, value)
    return keys


def test_ambient_entrypoint_removed_before_fixture_creates_retained_run(poison, launch):
    root, _, _, capture, invocation, _ = launch
    assert "agent_bin" not in json.loads((root / "harness.json").read_text())
    calls = capture()
    for role in ("validator", "orchestrator"):
        _, env, _ = invocation(calls, role)
        assert env.get("HOME") != poison["HOME"]
        assert not any("SYNTHETIC-" in value for value in env.values())
        assert poison["FACTORY_AGENT_BIN"] not in env.get("PATH", "")
        assert env.get("FACTORY_CONFIG") != poison["FACTORY_CONFIG"]


def test_explicit_fixture_entrypoint_survives_ambient_seed_and_later_decoy(
    poison, entrypoints, launch, monkeypatch
):
    root = launch[0]
    doc = json.loads((root / "harness.json").read_text())
    assert doc["agent_bin"]["directory"] == str(entrypoints.resolve())
    assert set(doc["agent_bin"]["entries"]) == {"claude", "codex"}
    monkeypatch.setenv("FACTORY_AGENT_BIN", poison["FACTORY_AGENT_BIN"])
    run_record.context(root.parent, root.name, with_agent_bin=True)
    assert json.loads((root / "harness.json").read_text())["agent_bin"] == doc["agent_bin"]


def test_shell_helper_never_inherits_ambient_home_path_or_credentials(poison, tmp_path):
    selected = tmp_path / "explicit-home"
    selected.mkdir()
    script = (
        "import json,os; print(json.dumps({k:os.environ.get(k) for k in "
        "['HOME','PATH','FACTORY_AGENT_BIN','FACTORY_CONFIG','FACTORY_VALIDATOR_MODEL',"
        "'OPENAI_API_KEY','FACTORY_PYTHON']}))"
    )
    r = run([sys.executable, "-c", script], tmp_path)
    assert r.returncode == 0, r.stderr
    result = json.loads(r.stdout)
    assert result["HOME"] != poison["HOME"]
    assert poison["FACTORY_AGENT_BIN"] not in result["PATH"]
    assert result["FACTORY_AGENT_BIN"] is None
    assert result["FACTORY_CONFIG"] != poison["FACTORY_CONFIG"]
    assert result["FACTORY_VALIDATOR_MODEL"] != poison["FACTORY_VALIDATOR_MODEL"]
    assert result["OPENAI_API_KEY"] is None
    assert result["FACTORY_PYTHON"] == sys.executable
    r = run([sys.executable, "-c", script], tmp_path, {"HOME": str(selected)})
    assert r.returncode == 0
    assert json.loads(r.stdout)["HOME"] == str(selected)


def test_ordinary_message_create_isolated_and_restores_caller(poison, tmp_path):
    _, root, env, _ = ordinary_message_fixture(tmp_path)
    assert "agent_bin" not in json.loads((root / "harness.json").read_text())
    assert env.get("HOME") != poison["HOME"]
    assert poison["FACTORY_AGENT_BIN"] not in env["PATH"]
    assert env.get("FACTORY_PYTHON") == sys.executable
    assert env.get("OPENAI_API_KEY") is None
    for key in ("HOME", "FACTORY_AGENT_BIN", "FACTORY_CONFIG"):
        assert os.environ[key] == poison[key]


def fixture_bin(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    marker = tmp_path / "decoy-executed"
    p = bin_dir / "python3"
    p.write_text(f"#!/bin/sh\ntouch {shlex.quote(str(marker))}\nexit 99\n")
    p.chmod(0o755)
    calls = tmp_path / "tmux-called"
    t = bin_dir / "tmux"
    t.write_text(f"#!/bin/sh\ntouch {shlex.quote(str(calls))}\nexit 82\n")
    t.chmod(0o755)
    return bin_dir, marker, calls


@pytest.mark.parametrize("via", ["relay_file", "inject"])
def test_qualified_explicit_interpreter_overrides_bad_path_and_preserves_pointer(
    poison, tmp_path, via
):
    from tests.fixture_environment import fixture_environment, qualify_fixture_python

    bin_dir, decoy, tmux = fixture_bin(tmp_path)
    run_root = tmp_path / "My Run"
    env = fixture_environment(
        tmp_path / "seed",
        path_prefix=(bin_dir,),
        include_runner=False,
        overrides={
            "HARNESS_RUN_ROOT": str(run_root),
            "INJECT_FROM": "founder",
            "INJECT_SUBMIT_DELAY": "0",
        },
    )
    assert env["FACTORY_PYTHON"] == sys.executable
    assert env["PATH"].split(os.pathsep)[0] == str(bin_dir)
    assert env.get("PYTHONPATH") is None
    assert env.get("OPENAI_API_KEY") is None
    assert env["HOME"] != poison["HOME"]
    qualify_fixture_python(env)
    body = "Line one.\nLine two.\n"
    cmd = ["bash", str(HARNESS / f"{via}.sh"), "testrun", "validator"]
    if via == "inject":
        cmd.append(body)
    result = subprocess.run(
        cmd, input=body, cwd=tmp_path, env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert not decoy.exists() and not tmux.exists()
    pointer = json.loads((run_root / "validator/inbox.jsonl").read_text())["text"]
    if via == "inject":
        assert pointer == body
    else:
        digest = hashlib.sha256(body.encode()).hexdigest()
        assert f"sha256={digest}" in pointer
        assert (run_root / f"relay/{digest}.txt").read_bytes() == body.encode()


def test_seed_keeps_only_explicit_overrides_and_never_rewrites_fixture_config(poison, tmp_path):
    from tests.fixture_environment import fixture_environment

    root = tmp_path / "owned"
    env = fixture_environment(root)
    for key in ("HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "FACTORY_CONFIG"):
        assert Path(env[key]).is_relative_to(root)
    config = Path(env["FACTORY_CONFIG"])
    assert config.is_file() and config.read_text() == ""
    config.write_text("chosen fixture config")
    explicit = fixture_environment(root, overrides={"FACTORY_VALIDATOR_MODEL": "fixture-model"})
    assert explicit["FACTORY_VALIDATOR_MODEL"] == "fixture-model"
    assert config.read_text() == "chosen fixture config"
    for key in (
        "FACTORY_AGENT_BIN",
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "WORKSPACE_ROOT",
        "PYTHONPATH",
    ):
        assert key not in explicit
    assert explicit["FACTORY_PYTHON"] == sys.executable
    assert explicit["FACTORY_SEAT_BILLING"] == "plan"


@pytest.mark.parametrize("via", ["relay_file", "inject"])
def test_existing_pointer_fixture_itself_runs_under_unqualified_path(
    poison, tmp_path, monkeypatch, via
):
    from tests.test_harness_scripts import test_relay_pointer_shell_quotes_the_file_path

    decoy_root = tmp_path / "decoy"
    decoy_root.mkdir()
    bin_dir, _, _ = fixture_bin(decoy_root)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    work = tmp_path / "pointer fixture"
    work.mkdir()
    # Existing behavior fixture itself must succeed with the explicitly qualified
    # test interpreter, not an ambient PATH discovery or native tmux action.
    test_relay_pointer_shell_quotes_the_file_path(work, via)


def test_production_preflight_unqualified_interpreter_remains_refusal(tmp_path, poison):
    from tests.test_factory_python import _checkout, _probe

    root = _checkout(tmp_path, venv=False)
    decoy_root = tmp_path / "path"
    decoy_root.mkdir()
    bin_dir, decoy, _ = fixture_bin(decoy_root)
    path = f"{bin_dir}:/usr/bin:/bin"
    absent = _probe(root, path)
    assert absent.returncode == 69
    assert "make install" in absent.stderr
    assert "BAD-PYTHON" not in absent.stdout
    assert decoy.exists(), "unqualified PATH fixture was probed, not silently approved"
    decoy.unlink()
    invalid = _probe(root, path, FACTORY_PYTHON=str(tmp_path / "missing-python"))
    assert invalid.returncode != 0
    assert not invalid.stdout.strip()
    assert not decoy.exists(), "invalid explicit interpreter must not fall back to PATH"


def test_runner_path_exposes_only_the_lexical_qualified_interpreter(tmp_path):
    from tests.fixture_environment import fixture_environment, qualify_fixture_python

    root = tmp_path / "fixture with spaces"
    prefix = tmp_path / "prefix"
    prefix.mkdir()
    env = fixture_environment(root, path_prefix=(prefix,))
    paths = env["PATH"].split(os.pathsep)
    assert paths[0] == str(prefix)
    assert paths[2:] == ["/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    runner = Path(paths[1])
    assert runner.is_relative_to(root)
    assert sorted(p.name for p in runner.iterdir()) == ["python", "python3"]
    qualify_fixture_python(env)
    for name in ("python", "python3"):
        result = subprocess.run(
            [str(runner / name), "-s", "-c",
             "import sys, factory_core, factory_runtime.cli; print(sys.executable)"],
            cwd=HARNESS.parent, env=env, capture_output=True, text=True, check=False,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == sys.executable
    assert fixture_environment(root, path_prefix=(prefix,))["PATH"] == env["PATH"]
    no_runner = fixture_environment(
        tmp_path / "no runner", path_prefix=(prefix,), include_runner=False,
    )
    assert no_runner["PATH"].split(os.pathsep)[0] == str(prefix)
    assert not (tmp_path / "no runner/fixture-interpreter-bin").exists()
    (runner / "tmux").write_text("#!/bin/sh\nexit 98\n")
    with pytest.raises(ValueError, match="unexpected executable"):
        fixture_environment(root)


def test_harness_runner_never_selects_a_native_decoy_adjacent_to_its_python(tmp_path, monkeypatch):
    # The harness recognizes fixture-owned executables under the actual process TMPDIR.
    with tempfile.TemporaryDirectory(prefix="fixture-native-decoy-") as temp:
        parent = Path(temp) / "venv" / "bin"
        parent.mkdir(parents=True)
        marker = tmp_path / "adjacent-native-called"
        python = parent / "python"
        python.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n')
        python.chmod(0o755)
        decoy = parent / "tmux"
        decoy.write_text(f'#!/bin/sh\nprintf "decoy\\n" >> {shlex.quote(str(marker))}\nexit 82\n')
        decoy.chmod(0o755)
        monkeypatch.setattr(sys, "executable", str(python))
        work = tmp_path / "work"
        work.mkdir()
        observed = run(["/bin/sh", "-c", "tmux; tmux; tmux"], work)
        assert observed.returncode == 97, observed.stderr
        assert not marker.exists()
        assert "test isolation: unmocked native executable" in observed.stderr
        explicit = Path(temp) / "explicit"
        explicit.mkdir()
        marker2 = tmp_path / "explicit-native-called"
        stub = explicit / "tmux"
        stub.write_text(f'#!/bin/sh\ntouch {shlex.quote(str(marker2))}\nexit 0\n')
        stub.chmod(0o755)
        observed = run(["/bin/sh", "-c", "tmux"], work, {"PATH": f"{explicit}:/usr/bin:/bin"})
        assert observed.returncode == 0, observed.stderr
        assert marker2.exists() and not marker.exists()
