"""Test-only environment seed: never inherit operator launch configuration."""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

_SYSTEM_PATH = ("/usr/bin", "/bin", "/usr/sbin", "/sbin")
_REPO = Path(__file__).resolve().parents[1]


def _fixture_runner_bin(root: Path, python: Path) -> Path:
    """Expose only the fixture interpreter, never its potentially mixed bin directory."""
    bindir = root / "fixture-interpreter-bin"
    if bindir.is_symlink():
        raise ValueError("fixture interpreter shims must be fixture-owned")
    bindir.mkdir(exist_ok=True)
    names = {"python", "python3"}
    if any(item.name not in names for item in bindir.iterdir()):
        raise ValueError("unexpected executable in fixture interpreter shim directory")
    # A symlink to the interpreter can lose the virtual environment's lexical
    # path. Execute the exact spelling with its own argument vector instead.
    script = f'#!/bin/sh\nexec {shlex.quote(str(python))} "$@"\n'
    for name in sorted(names):
        shim = bindir / name
        if shim.is_symlink() or (shim.exists() and (
            not shim.is_file() or shim.read_text(encoding="utf-8") != script
        )):
            raise ValueError("fixture interpreter shim is not fixture-owned")
        if not shim.exists():
            shim.write_text(script, encoding="utf-8")
        shim.chmod(0o700)
    return bindir


def fixture_environment(
    root: Path, *, path_prefix: tuple[Path, ...] = (),
    include_runner: bool = True, overrides: Mapping[str, str] | None = None,
) -> dict[str, str]:
    root = root.absolute()
    home = root / "home"
    config = root / "xdg-config"
    cache = root / "xdg-cache"
    data = root / "xdg-data"
    for directory in (home, config / "factory", cache, data):
        directory.mkdir(parents=True, exist_ok=True)
    settings = config / "factory/config.toml"
    settings.touch(exist_ok=True)
    git_config = root / "fixture-gitconfig"
    git_config.write_text(
        "[user]\n\tname = Fixture\n\temail = fixture@example.invalid\n"
        "[commit]\n\tgpgsign = false\n[tag]\n\tgpgsign = false\n", encoding="utf-8")
    # Preserve the lexical virtual environment executable; resolving the symlink
    # to the base Python loses its venv-specific dependencies.
    python = Path(sys.executable).absolute()
    paths = [*(str(p.absolute()) for p in path_prefix)]
    if include_runner:
        paths.append(str(_fixture_runner_bin(root, python)))
    paths.extend(_SYSTEM_PATH)
    env = {
        "PATH": os.pathsep.join(paths), "HOME": str(home), "SHELL": "/bin/sh",
        "XDG_CONFIG_HOME": str(config), "XDG_CACHE_HOME": str(cache),
        "XDG_DATA_HOME": str(data), "FACTORY_CONFIG": str(settings),
        "FACTORY_PYTHON": str(python), "PYTHONNOUSERSITE": "1",
        "GIT_CONFIG_GLOBAL": str(git_config), "GIT_CONFIG_NOSYSTEM": "1",
        "FACTORY_SEAT_BILLING": "plan", "FACTORY_SYSTEM_ONE_PROFILE": "0",
    }
    for role in ("VALIDATOR", "ORCHESTRATOR", "CODER", "TESTER"):
        env[f"FACTORY_{role}_AGENT"] = "agy" if role == "ORCHESTRATOR" else "codex"
        env[f"FACTORY_{role}_MODEL"] = ""
        env[f"FACTORY_{role}_EFFORT"] = ""
    env.update(overrides or {})
    return env


def qualify_fixture_python(env: Mapping[str, str]) -> None:
    """Prove this exact named test interpreter imports the factory, not a PATH fallback."""
    python = Path(env.get("FACTORY_PYTHON", ""))
    if (not python.is_absolute() or python != Path(sys.executable).absolute()
            or not python.is_file() or not os.access(python, os.X_OK)):
        raise AssertionError("unqualified test interpreter: absolute executable required")
    probe_env = dict(env)
    probe_env.pop("PYTHONPATH", None)
    probe_env["PYTHONNOUSERSITE"] = "1"
    result = subprocess.run(
        [str(python), "-s", "-c",
         "import sys; assert sys.version_info >= (3, 12); "
         "import factory_core, factory_runtime.cli"],
        cwd=_REPO, env=probe_env, capture_output=True, text=True, timeout=15,
    )
    if result.returncode:
        raise AssertionError(
            "unqualified test interpreter: factory imports or Python 3.12 unavailable")


def establish_fixture_environment(monkeypatch, env: Mapping[str, str]) -> None:
    """Replace inherited keys only within the caller's pytest monkeypatch lifetime."""
    for name in tuple(os.environ):
        if name not in env:
            monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
