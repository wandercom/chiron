"""Independent behavioral oracles for fixture interpreter custody (Chiron #204)."""

import json
import os
import shlex
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import venv
from pathlib import Path

import pytest

from tests.fixture_environment import fixture_environment
from tests.test_factory_python import _checkout, _probe
from tests.test_harness_scripts import run

REPO = Path(__file__).resolve().parents[1]


def _inert_script(path, marker, *, status, label):
    path.write_text(
        f"#!/bin/sh\nprintf '%s\\n' {shlex.quote(label)} >> {shlex.quote(str(marker))}\n"
        f"exit {status}\n",
        encoding="utf-8",
    )
    path.chmod(0o755)


@pytest.fixture
def owned_venv(monkeypatch):
    # The real harness run recognizes fixture stubs anywhere in the actual OS temp tree.
    # Put this false friend there even when pytest --basetemp is on another volume.
    with tempfile.TemporaryDirectory(prefix="chiron-venv-custody ") as temporary:
        work = Path(temporary)
        environment = work / "Python with spaces"
        venv.EnvBuilder(with_pip=False, symlinks=True).create(environment)
        executable = environment / "bin/python"
        assert executable.is_symlink()
        # Inherit only the test interpreter's installed dependencies, without pip/network.
        # A resolution to base Python still loses this venv-only marker and its .pth file.
        version = f"{sys.version_info.major}.{sys.version_info.minor}"
        site = environment / f"lib/python{version}" / "site-packages"
        (site / "test_dependencies.pth").write_text(
            sysconfig.get_path("purelib") + "\n", encoding="utf-8"
        )
        (site / "chiron_fixture_venv_marker.py").write_text(
            "NAME = 'owned-venv'\n", encoding="utf-8"
        )
        monkeypatch.setattr(sys, "executable", str(executable))
        yield work, executable


def test_venv_adjacent_native_is_blocked_by_actual_harness_run(owned_venv):
    work, executable = owned_venv
    calls = work / "adjacent-native"
    _inert_script(executable.parent / "tmux", calls, status=83, label="venv")
    result = run(["/bin/sh", "-c", "tmux"], work)
    assert not calls.exists(), (
        f"uninvited venv tmux actually ran (exit {result.returncode}): {calls.read_text()}"
    )
    assert result.returncode == 97, result.stderr


def test_explicit_native_stub_is_allowed_and_wins_over_adjacent_decoy(owned_venv):
    work, executable = owned_venv
    calls = work / "native-calls"
    _inert_script(executable.parent / "tmux", calls, status=83, label="venv")
    stubs = work / "declared"
    stubs.mkdir()
    _inert_script(stubs / "tmux", calls, status=84, label="declared")
    path = fixture_environment(work / "prefix", path_prefix=(stubs,))["PATH"]
    result = run(["/bin/sh", "-c", "tmux"], work, {"PATH": path})
    assert result.returncode == 84, result.stderr
    assert calls.read_text() == "declared\n"


def test_both_path_python_names_invoke_exact_lexical_venv(owned_venv):
    work, executable = owned_venv
    env = fixture_environment(work / "seed")
    weird_argument = 'literal "quoted" ; $(not-a-command)'
    code = (
        "import json, sys, factory_core, factory_runtime.cli; "
        "from chiron_fixture_venv_marker import NAME; assert NAME == 'owned-venv'; "
        "print(json.dumps([sys.executable, sys.prefix, sys.argv[1]]))"
    )
    assert env["FACTORY_PYTHON"] == str(executable)
    for name in ("python", "python3"):
        result = subprocess.run(
            [name, "-c", code, weird_argument], cwd=REPO, env=env,
            capture_output=True, text=True, timeout=15, check=False,
        )
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout) == [str(executable), str(executable.parent.parent),
                                            weird_argument]


def test_unrelated_sibling_is_undiscoverable_even_without_harness_blockers(owned_venv):
    work, executable = owned_venv
    command = "chiron-venv-sibling-decoy"
    sibling_calls = work / "sibling-calls"
    _inert_script(executable.parent / command, sibling_calls, status=85, label="sibling")
    env = fixture_environment(work / "seed")
    result = subprocess.run(
        ["/bin/sh", "-c", f"command -v {command} && {command}"],
        cwd=work, env=env, capture_output=True, text=True, timeout=15, check=False,
    )
    assert not sibling_calls.exists(), "a bare PATH search reached the venv sibling"
    assert result.returncode != 0
    assert not result.stdout.strip()


def test_prefix_and_no_runner_choice_preserve_explicit_discovery(owned_venv):
    work, executable = owned_venv
    calls = work / "discovery"
    stubs = work / "declared"
    stubs.mkdir()
    _inert_script(stubs / "python3", calls, status=86, label="declared")
    env = fixture_environment(work / "seed", path_prefix=(stubs,))
    assert shutil.which("python3", path=env["PATH"]) == str(stubs / "python3")
    minimal = fixture_environment(work / "seed", path_prefix=(stubs,), include_runner=False)
    assert minimal["PATH"].split(os.pathsep) == [
        str(stubs), "/usr/bin", "/bin", "/usr/sbin", "/sbin",
    ]
    assert minimal["FACTORY_PYTHON"] == str(executable)
    result = _probe(_checkout(work, venv=False), minimal["PATH"], FACTORY_PYTHON=str(executable))
    assert result.returncode == 0, result.stderr
    assert Path(result.stdout.strip()) == executable
    assert not calls.exists()


def test_invalid_explicit_python_never_discovers_path_after_missing_case(tmp_path):
    root = _checkout(tmp_path, venv=False)
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    calls = tmp_path / "discovery"
    _inert_script(stubs / "python3", calls, status=99, label="discovered")
    path = f"{stubs}:/usr/bin:/bin"
    missing = _probe(root, path)
    assert missing.returncode == 69
    assert "make install" in missing.stderr
    assert not missing.stdout.strip()
    assert calls.read_text() == "discovered\n"

    calls.unlink()
    invalid = _probe(root, path, FACTORY_PYTHON=str(tmp_path / "missing-python"))
    assert invalid.returncode != 0
    assert not invalid.stdout.strip()
    assert not calls.exists(), "an invalid explicit interpreter retried PATH discovery"
