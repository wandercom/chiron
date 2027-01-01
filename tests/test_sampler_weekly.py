"""One week from the kept run to the post, and the drill on the real launcher."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

from sampler import drill, weekly
from tests.sampler_week import FACTORY, JUDGE, Week, write


def kept(home: Path, name: str, break_it: bool) -> Path:
    """A week as ``play`` leaves it, with its run finished."""
    folder = home / name
    folder.mkdir(parents=True)
    week = Week(folder, seed=name, run=weekly.RUN)
    if break_it:
        week.drill["stop"]["blocked"] = "active"
    week.finish()
    write(folder / "drill.json", json.dumps(week.drill))
    write(folder / "week.json", json.dumps(
        {"seed": name, "base": week.base, "factory": "f" * 40, "ended": "accepted"}))
    return folder


def test_the_post_names_what_broke_with_proof_and_what_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    judge = tmp_path / "judge.py"
    judge.write_text(JUDGE)
    for name, broken in (("2027-01-01-0900", False), ("2027-01-08-0900", True)):
        week = kept(tmp_path / "weeks", name, broken)
        monkeypatch.setenv("HOME", str(week / "home"))
        for name in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "XDG_DATA_HOME"):
            monkeypatch.delenv(name, raising=False)
        assert weekly.main(["check", "--week", str(week), "--judge",
                            f"{sys.executable} {judge}"]) == 0
    first, second = capsys.readouterr().out.split("\nThis is the first week", 1)
    assert "19 of 19 Factory rules held this week" in first
    assert "18 of 19 Factory rules held this week, 1 broke and 0 couldn't be told." in second
    assert "Proof: drill, orchestrator's block on record: the next author's launch ended " in second
    assert "PASS last week, FAIL now." in second
    assert (week / "verdict.md").read_text().count("### ") == 19


def test_a_run_gets_none_of_this_machines_factory_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FACTORY_CODER_AGENT", "someone-elses")
    monkeypatch.setenv("FACTORY_CONFIG", "/somewhere/else.toml")
    found = {key: value for key, value in weekly.environment(tmp_path).items()
             if key.startswith("FACTORY_")}
    assert "FACTORY_CODER_AGENT" not in found
    assert found["FACTORY_CONFIG"] == str(tmp_path / "factory.toml")


@pytest.mark.skipif(not (drill.find_kindex() and shutil.which("tmux")),
                    reason="the drill launches a real author, which needs kindex-lite and tmux")
def test_the_drill_reports_what_the_real_launcher_did(tmp_path: Path) -> None:
    found = drill.drill(FACTORY, Path(sys.executable), drill.find_kindex() or Path(), tmp_path)
    assert found["stop"]["free"] == "active"
    assert "do not launch the tester" in found["stop"]["proof"][0]
    assert set(found["hooks"]) == {"coder", "tester"} or found["stop"]["blocked"] != "active"
    assert found["kindex"]["coder"]["store"].startswith(str(tmp_path / "coder"))
