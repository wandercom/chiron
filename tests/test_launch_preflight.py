"""Factory launch requires its lane Kindex runtime before creating a run."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from tests.test_harness_scripts import projection_fixture

ROOT = Path(__file__).resolve().parents[1]


def test_missing_kindex_fails_before_creating_a_run(tmp_path: Path) -> None:
    repository = projection_fixture(tmp_path)
    runs = tmp_path / "runs"
    task = tmp_path / "task.md"
    task.write_text("synthetic task", encoding="utf-8")
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(tmp_path),
        "FACTORY_PYTHON": sys.executable,
        "FACTORY_RUNS_DIR": str(runs),
    }

    result = subprocess.run(
        ["bash", str(ROOT / "harness/factory.sh"), "cold", str(task), "--repo",
         str(repository)],
        cwd=tmp_path, env=env, capture_output=True, text=True, check=False,
    )

    assert result.returncode == 69
    assert "kindex-lite is missing" in result.stderr
    assert not (runs / "cold").exists()


def test_preflight_accepts_the_configured_runtime_pair(tmp_path: Path) -> None:
    repository = projection_fixture(tmp_path)
    bindir = tmp_path / "kindex"
    bindir.mkdir()
    lite = bindir / "kindex-lite"
    lite.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    lite.chmod(0o755)
    kin = bindir / "kin"
    kin.write_text("#!/bin/sh\necho 'kin 0.48.1'\n", encoding="utf-8")
    kin.chmod(0o755)

    result = subprocess.run(
        [sys.executable, str(ROOT / "harness/launch_preflight.py"),
         "--repo", str(repository)],
        env={"PATH": "/usr/bin:/bin", "FACTORY_KINDEX_LITE_BIN": str(lite)},
        capture_output=True, text=True, check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "Kindex 0.48.1 ready" in result.stdout


def test_preflight_rejects_a_relative_runtime_override(tmp_path: Path) -> None:
    repository = projection_fixture(tmp_path)

    result = subprocess.run(
        [sys.executable, str(ROOT / "harness/launch_preflight.py"),
         "--repo", str(repository)],
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin", "FACTORY_KINDEX_LITE_BIN": "tools/kindex-lite"},
        capture_output=True, text=True, check=False,
    )

    assert result.returncode == 69
    assert "FACTORY_KINDEX_LITE_BIN must be an absolute executable path" in result.stderr


def test_preflight_rejects_a_kindex_lite_that_cannot_start(tmp_path: Path) -> None:
    repository = projection_fixture(tmp_path)
    bindir = tmp_path / "broken-kindex"
    bindir.mkdir()
    lite = bindir / "kindex-lite"
    lite.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    lite.chmod(0o755)
    kin = bindir / "kin"
    kin.write_text("#!/bin/sh\necho 'kin 0.48.1'\n", encoding="utf-8")
    kin.chmod(0o755)

    result = subprocess.run(
        [sys.executable, str(ROOT / "harness/launch_preflight.py"),
         "--repo", str(repository)],
        env={"PATH": "/usr/bin:/bin", "FACTORY_KINDEX_LITE_BIN": str(lite)},
        capture_output=True, text=True, check=False,
    )

    assert result.returncode == 69
    assert "kindex-lite" in result.stderr and "failed its startup check" in result.stderr
