"""P1 regression tests for the operator's read-only readiness check."""

import random
import runpy
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_missing_kindex_blocks_startup(home):
    (home / "bin/kindex-lite").unlink()
    assert_blocked(doctor(home), "kindex")


@pytest.mark.parametrize("banner", [
    "kin 0.47.99",
    "kin 0.9.0",
    "kindex-lite unknown",
    "",
    "kin 0.48.1 (also 0.47.0)",
    "kin 0.47.0\nkin 1.0.0",
    "kin 0.48.1 (also 0.4７.0)",
    "kin ٠.٤٧.٠ and 0.48.1",
    "kin 0.4٧.0 (runtime 3.12.0)",
])
def test_unproven_kindex_minimum_blocks_startup(home, banner):
    tool(home / "bin/kin", banner)
    assert_blocked(doctor(home), "kindex")


def test_missing_version_command_reports_a_fix_instead_of_crashing(home):
    (home / "bin/kin").unlink()
    assert_blocked(doctor(home), "kindex")


def test_failed_kindex_probe_cannot_certify_a_version(home):
    tool(home / "bin/kin", "kin 0.48.1", status=1)
    assert_blocked(doctor(home), "kindex")


def test_missing_tmux_blocks_startup(home):
    (home / "bin/tmux").unlink()
    assert_blocked(doctor(home), "tmux")


def test_broken_tmux_cannot_pass_by_printing_a_banner(home):
    tool(home / "bin/tmux", "tmux 3.4", status=1)
    assert_blocked(doctor(home), "tmux")


def test_non_executable_override_blocks_even_with_working_default(home):
    alternate = home / "alternate"
    tool(alternate, "tmux 3.4")
    alternate.chmod(0o644)
    assert_blocked(doctor(home, FACTORY_TMUX=str(alternate)), "tmux")


def test_missing_override_cannot_fall_back_to_working_tmux(home):
    assert_blocked(doctor(home, FACTORY_TMUX="absent-mux"), "tmux")


def test_working_override_supplies_missing_tmux(home):
    alternate = home / "alternate"
    (home / "bin/tmux").rename(alternate)
    result = doctor(home, FACTORY_TMUX=str(alternate))
    assert_ready(result)
    assert "tmux" in rows(result, "ok"), result.stdout


def test_named_override_resolves_on_path_without_default_tmux(home):
    (home / "bin/tmux").rename(home / "bin/alternate-mux")
    result = doctor(home, FACTORY_TMUX="alternate-mux")
    assert_ready(result)
    assert "tmux" in rows(result, "ok"), result.stdout


def test_kindex_version_label_with_colon_is_ready(home):
    tool(home / "bin/kin", "Kindex version: 0.48.1")
    assert_ready(doctor(home))


def test_generated_kindex_banners_require_one_well_formed_version():
    parse = runpy.run_path(str(ROOT / "scripts/install.py"))["_kindex_version"]
    rng = random.Random(48)
    for _ in range(100):
        parts = tuple(rng.randrange(1000) for _ in range(3))
        number = ".".join(map(str, parts))
        label = rng.choice(("kin ", "Kindex version: ", "kin version v"))
        banner = label + number
        assert parse(banner) == parts
        assert parse(banner + " also 0.47.0") is None
        for bad in ("", "\x00", "NaN", "∞", "-0", "e\u0301", "(" * 1024):
            assert parse(f"{label}{parts[0]}.{bad}.{parts[2]}") is None


def test_both_blockers_have_fixes_in_one_report(home):
    (home / "bin/tmux").unlink()
    (home / "bin/kindex-lite").unlink()
    assert_blocked(doctor(home), "tmux", "kindex")


@pytest.mark.parametrize("version", ["0.48.0", "0.48.1", "1.0.0"])
def test_complete_install_is_ready_at_and_above_minimum(home, version):
    tool(home / "bin/kin", f"kin {version}")
    result = doctor(home)
    assert_ready(result)
    assert not rows(result, "warn"), result.stdout


@pytest.mark.parametrize("optional", ["timeout", "claude"])
def test_optional_tool_warning_survives_make_without_blocking(home, optional):
    (home / "bin" / optional).unlink()
    result = doctor(home)
    assert_ready(result)
    assert rows(result, "warn") == {optional}, result.stdout


def rows(result, status):
    return {
        fields[1] for line in result.stdout.splitlines()
        if len(fields := line.split()) >= 3 and fields[0] == status
    }


def assert_ready(result):
    assert result.returncode == 0, result.stdout
    assert "doctor: READY" in result.stdout
    assert "NOT READY" not in result.stdout
    assert not rows(result, "fail")
    assert "kindex" in rows(result, "ok"), result.stdout


def assert_blocked(result, *dependencies):
    assert result.returncode > 0, result.stdout
    assert "doctor: NOT READY" in result.stdout
    assert "doctor: READY" not in result.stdout
    assert rows(result, "fail") == set(dependencies), result.stdout
    fixes = result.stdout.split("doctor: NOT READY", 1)[1].lower().splitlines()
    for dependency in dependencies:
        assert any(
            dependency in line and any(
                action in line for action in ("install", "upgrade", "update", "set ", "path")
            )
            for line in fixes
        ), result.stdout


@pytest.fixture
def home(tmp_path):
    """Render synthetic install files without running an installer."""
    (tmp_path / "scripts").mkdir()
    script = shutil.copy(ROOT / "scripts/install.py", tmp_path / "scripts")
    shutil.copy(ROOT / "Makefile", tmp_path)
    (tmp_path / "prompts").mkdir()
    (tmp_path / "skills").mkdir()
    api = runpy.run_path(str(script))
    bin_dir = tmp_path / "bin"
    commands = tmp_path / ".claude/commands"
    venv = tmp_path / ".venv"
    layout = api["Layout"](tmp_path, venv, bin_dir, commands)
    bin_dir.mkdir()
    commands.mkdir(parents=True)
    (venv / "bin").mkdir(parents=True)
    shutil.copy(ROOT / "pyproject.toml", tmp_path)
    (venv / ".factory-deps").touch()
    (venv / "bin/python").symlink_to(sys.executable)
    (bin_dir / "python3").symlink_to(sys.executable)
    (bin_dir / "factory").write_text(api["render_launcher"](layout))
    (bin_dir / "factory").chmod(0o755)
    for name in ("validate", "engineer", "test", "orchestrate", "build", "review"):
        folder = "skills" if name == "review" else "prompts"
        prompt = f"{folder}/{name}.md"
        (tmp_path / prompt).write_text(f"# {name}\n")
        (commands / f"{name}.md").write_text(api["render_loader"](layout, name, prompt))
    for name, banner in {
        "kindex-lite": "kin 0.48.0",
        "kin": "kin 0.48.0",
        "tmux": "tmux 3.4",
        "claude": "2.0.0",
        "timeout": "timeout (GNU coreutils) 9.5",
        "git": "git version 2.45.0",
    }.items():
        tool(bin_dir / name, banner)
    return tmp_path


def tool(path, banner, status=0):
    guard = 'case "$#:$1" in 1:-V) ;; *) exit 2 ;; esac\n' if path.name == "tmux" else ""
    path.write_text(f"#!/bin/sh\n{guard}printf '%s\\n' {shlex.quote(banner)}\nexit {status}\n")
    path.chmod(0o755)


def doctor(home, **settings):
    env = {
        "PATH": str(home / "bin"),
        "HOME": str(home),
        "BINDIR": str(home / "bin"),
        "PYTHONDONTWRITEBYTECODE": "1",
        **settings,
    }
    make = shutil.which("make")
    assert make, "The doctor target requires make"
    before = snapshot(home)
    result = subprocess.run(
        [make, "doctor"],
        cwd=home, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        timeout=15, check=False,
    )
    assert snapshot(home) == before, "doctor modified the disposable checkout or home"
    return result


def snapshot(home):
    state = {}
    for path in home.rglob("*"):
        stat = path.lstat()
        state[path] = (stat.st_mode, stat.st_size, stat.st_mtime_ns, stat.st_ino, stat.st_ctime_ns)
    return state
