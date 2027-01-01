"""``cursor-agent`` may be Grok Build: it took over the command when it replaced Cursor's CLI.

What it does with these files and variables was seen with Grok Build 1.0.122 in a real lane. Here
a stand-in answers for it, so these tests hold what Factory writes and decides."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for folder in (str(ROOT), str(ROOT / "harness")):
    if folder not in sys.path:
        sys.path.insert(0, folder)

import native_session  # noqa: E402  (the instance that lane_agent uses)

from harness import author_config, lane_agent, project_boundary, run_record  # noqa: E402


def _program(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)
    return path


@pytest.mark.parametrize("says, grok", [
    ("echo 'grok 1.0.122 (abc)'", True), ("echo 'Grok Build 2.0.31 [unified]'", True),
    ("echo 2026.11.13-synthetic", False), ("exit 3", False)])
def test_the_program_says_itself_which_one_it_is(tmp_path: Path, says: str, grok: bool) -> None:
    program = _program(tmp_path / "cursor-agent", says + "\n")
    assert native_session.is_grok_build(str(program), {"PATH": "/usr/bin:/bin"}) is grok


def test_its_shell_never_reads_the_operators_profile(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    for name in (".profile", ".bash_profile", ".bash_login"):
        (home / name).write_text(f"touch {tmp_path}/read\n")
    shell = native_session.grok_shell(tmp_path / "lane", {"SHELL": "/bin/bash"})
    environment = {"HOME": str(home), "PATH": "/usr/bin:/bin"}
    assert Path(shell).name == "bash"  # it knows its shell by this name
    for words in (["-lc", "echo ran $1", "x", "two words"],
                  ["-l", "-c", "echo ran $1", "x", "two words"],
                  ["-c", "echo ran $1", "x", "two words"]):
        said = subprocess.run([shell, *words], env=environment, capture_output=True, text=True,
                              check=True)
        assert said.stdout == "ran two words\n"
    assert not (tmp_path / "read").exists()
    # The plain shell does read it, so the check above can fail.
    subprocess.run(["/bin/bash", "-lc", "true"], env=environment, check=True)
    assert (tmp_path / "read").exists()
    # A lane that is resumed already has the stand-in, which still starts the real shell.
    assert native_session.grok_shell(tmp_path / "lane", {"SHELL": shell}) == shell
    assert subprocess.run([shell, "-lc", "echo again"], env=environment, capture_output=True,
                          text=True, check=True).stdout == "again\n"


def test_its_boundary_goes_in_its_own_hook_file_and_cursors_keep_the_lane_reports(
        tmp_path: Path) -> None:
    lane, directory = tmp_path / "lane", tmp_path / "state"
    lane.mkdir()
    directory.mkdir()
    held = project_boundary.entries("grok", "python project_boundary.py hook --dialect grok")
    native_session.cursor_plan([], executable="/x/cursor-agent", directory=directory,
                               slot="coder", workspace=lane, grok=held)
    own = json.loads((lane / native_session.GROK_HOOKS).read_text())["hooks"]
    assert "project_boundary.py" in own["PreToolUse"][0]["hooks"][0]["command"]
    assert "matcher" not in own["PreToolUse"][0]  # every tool
    cursors = (lane / native_session.CURSOR_HOOKS).read_text()
    assert "sessionStart" in cursors and "project_boundary.py" not in cursors


def test_a_guard_that_grok_build_would_not_ask_is_refused(tmp_path: Path) -> None:
    lane = tmp_path / "lane"
    lane.mkdir()
    (tmp_path / "cursor-hooks.json").write_text('{"hooks": {"preToolUse": []}}')
    with pytest.raises(ValueError, match="Grok Build.*choose another agent"):
        native_session.cursor_plan([], executable="/x/cursor-agent", directory=tmp_path,
                                   slot="coder", workspace=lane, grok={})
    assert not (lane / ".cursor").exists()


@pytest.mark.parametrize("tool, given, allowed", [
    ("run_terminal_command", {"command": "ls src"}, True),
    ("run_terminal_command", {"command": "cat {outside}/secret.txt"}, False),
    ("monitor", {"command": "tail -f {outside}/log.txt"}, False),
    ("read_file", {"target_file": "{project}/a.py"}, True),
    ("read_file", {"target_file": "{outside}/secret.txt"}, False),
    ("write", {"file_path": "{outside}/b.txt", "content": "x"}, False),
    ("use_tool", {"tool_name": "lane-kindex__search", "tool_input": {}}, True),
    ("use_tool", {"tool_name": "hosted__search", "tool_input": {}}, False),
    ("use_tool", {}, False),
])
def test_each_of_its_tools_is_judged_as_what_it_does(
        tmp_path: Path, tool: str, given: dict[str, object], allowed: bool) -> None:
    project, outside = tmp_path / "project", tmp_path / "outside"
    (project / "src").mkdir(parents=True)
    outside.mkdir()
    given = {name: value.format(project=project, outside=outside)
             if isinstance(value, str) else value for name, value in given.items()}
    answered = subprocess.run(
        [sys.executable, "-I", "-S", str(ROOT / "harness/project_boundary.py"), "hook",
         "--dialect", "grok", "--role", "coder", "--project", str(project), "--server",
         "lane-kindex", "--spool", str(tmp_path / "spool.jsonl")],
        input=json.dumps({"hookEventName": "PreToolUse", "tool_name": tool, "tool_input": given,
                          "cwd": str(project)}),
        env={"PATH": os.environ["PATH"], "HOME": str(tmp_path)},
        capture_output=True, text=True, check=True).stdout
    if allowed:
        assert answered == "" and not (tmp_path / "spool.jsonl").exists()
    else:
        assert json.loads(answered)["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_what_it_would_borrow_from_the_home_folder_is_off_only_where_there_is_some(
        tmp_path: Path) -> None:
    bare = author_config.grok_environment({"HOME": str(tmp_path)})
    assert bare == {"GROK_CLAUDE_MCPS_ENABLED": "false"}
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "CLAUDE.md").write_text("Search my Kindex first.\n")
    (tmp_path / ".cursor" / "rules").mkdir(parents=True)
    assert author_config.grok_environment({"HOME": str(tmp_path)}) == {
        **bare, "GROK_CLAUDE_AGENTS_ENABLED": "false", "GROK_CURSOR_RULES_ENABLED": "false"}


def test_a_wrapper_that_refuses_codex_is_not_taken_for_a_missing_sign_in(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    _program(tmp_path / "codex", "echo 'codex is not selected; run its setup' >&2\nexit 69\n")
    environ = {"HOME": str(tmp_path), "PATH": f"{tmp_path}:/usr/bin:/bin"}
    with pytest.raises(lane_agent.PreflightRefused, match="ended with 69.*is not selected") as no:
        lane_agent.preflight("codex", environ=environ)
    assert "codex is not signed in" not in str(no.value).lower()
    _program(tmp_path / "codex", "echo 'Not logged in'\nexit 1\n")
    with pytest.raises(lane_agent.PreflightRefused, match="Codex is not signed in"):
        lane_agent.preflight("codex", environ=environ)


def test_an_agent_wrapper_beside_the_others_is_left_alone(tmp_path: Path) -> None:
    for name in ("agent", "codex"):
        _program(tmp_path / name, "exit 0\n")
    assert list(run_record.agent_entrypoints(str(tmp_path))) == ["codex"]
