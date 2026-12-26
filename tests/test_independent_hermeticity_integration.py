"""Supplementary explicit fixture entrypoint custody; never invokes a provider."""

import json
import os

import pytest

from tests.test_harness_scripts import ordinary_message_fixture


def test_explicit_message_fixture_registry_outranks_ambient_and_restores_caller(
    tmp_path, monkeypatch
):
    ambient = tmp_path / "ambient"
    work = tmp_path / "work"
    work.mkdir()
    selected = work / "selected"
    ambient.mkdir()
    selected.mkdir()
    for folder in (ambient, selected):
        exe = folder / "codex"
        exe.write_text("#!/bin/sh\nexit 98\n")
        exe.chmod(0o755)
    monkeypatch.setenv("FACTORY_AGENT_BIN", str(ambient))
    monkeypatch.setenv("FACTORY_CONFIG", str(tmp_path / "unread-ambient-config"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "SYNTHETIC-SENTINEL")
    _, root, env, _ = ordinary_message_fixture(work, entrypoints=selected)
    record = json.loads((root / "harness.json").read_text())
    assert record["agent_bin"] == {
        "directory": str(selected.resolve()),
        "entries": {"codex": str((selected / "codex").resolve())},
    }
    assert str(ambient) not in env["PATH"]
    assert "ANTHROPIC_API_KEY" not in env
    assert os.environ["FACTORY_AGENT_BIN"] == str(ambient)
    assert os.environ["FACTORY_CONFIG"] == str(tmp_path / "unread-ambient-config")
    assert os.environ["ANTHROPIC_API_KEY"] == "SYNTHETIC-SENTINEL"


def test_explicit_registry_outside_fixture_root_refuses(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    exe = outside / "codex"
    exe.write_text("#!/bin/sh\nexit 98\n")
    exe.chmod(0o755)
    with pytest.raises(ValueError, match="fixture-owned"):
        ordinary_message_fixture(work, entrypoints=outside)
    assert not (work / ".factory/runs/r1/harness.json").exists()
