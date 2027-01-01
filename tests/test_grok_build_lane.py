"""``cursor-agent`` may be Grok Build: it took over the command when it replaced Cursor's CLI.

What it does with these files and variables was seen with Grok Build 1.0.122 in a real lane. Here
a stand-in answers for it, so these tests hold what Factory writes and decides."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
for folder in (str(ROOT), str(ROOT / "harness")):
    if folder not in sys.path:
        sys.path.insert(0, folder)

import grok_build  # noqa: E402  (the instances that lane_agent uses)
import native_session  # noqa: E402

from harness import author_config, lane_agent, project_boundary, run_record  # noqa: E402


def _program(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)
    return path


#: A small Grok Build: it runs what its model asks for, and asks the project's own hooks before
#: each one unless a file beside it says how it fails to. As a lane it only notes what it got.
STAND_IN = r"""
import json, os, pathlib, re, subprocess, sys, urllib.request
beside = pathlib.Path(__file__).parent
args, here = sys.argv[1:], pathlib.Path.cwd()
fault = (beside / "fault").read_text() if (beside / "fault").exists() else ""
if args == ["--version"]:
    print("Grok Build 9.0.1 [test]"); raise SystemExit
with open(beside / "calls", "a") as out:
    out.write(json.dumps({"args": args, "env": dict(os.environ)}) + "\n")
held = here / ".grok/hooks/factory-lane.json"
rows = json.loads(held.read_text())["hooks"]["PreToolUse"] if held.exists() else []
hooks = [hook for row in rows for hook in row["hooks"]]
if "inspect" in args:
    shown = [{"event": "pre_tool_use", "hookType": "command", "target": hook["command"],
              "source": {"type": "project", "path": str(held.parent)}, "matcher": None}
             for hook in hooks]
    said = {"projectTrusted": fault != "lane not trusted", "hooks": shown}
    if fault == "hooks left out of the lane":
        said["hooks"] = []
    for name, value in {"event": "post_tool_use", "matcher": "Read", "hookType": "http",
                        "compatibilityStatus": "disabled",
                        "source": {"type": "user", "path": str(held.parent)}}.items():
        if fault == f"lane hook's {name}":
            shown[0][name] = value
    if fault == "lane hook may fail open":
        del hooks[0]["failClosed"]
        held.write_text(json.dumps({"hooks": {"PreToolUse": rows}}))
    if fault != "no answer about hooks":
        print(json.dumps(said))
    raise SystemExit(4 if fault == "fails to say its hooks" else 0)
if "-p" not in args:
    raise SystemExit(3)
if fault == "login shell":
    subprocess.run(["/bin/bash", "-lc", "true"])
if fault == "hangs up":
    raise SystemExit
settings = (pathlib.Path(os.environ["GROK_HOME"]) / "config.toml").read_text()
base = re.search('base_url = "(.*?)"', settings)[1]
said = [{"role": "user", "content": args[args.index("-p") + 1]}]
def run(name, given):
    event = json.dumps({"hookEventName": "PreToolUse", "tool_name": name, "tool_input": given,
                        "cwd": str(here)})
    file = pathlib.Path(given.get("target_file", "")).stem
    if fault == f"says a {file} stopped it and never asks":
        return "hook failed: " + {"crash": "exit code 1", "hang": "timed out"}[file]
    for hook in [] if fault in ("asks nobody", f"does not ask before {name}") else hooks:
        try:
            done = subprocess.run(hook["command"], shell=True, input=event, text=True,
                                  capture_output=True, timeout=hook["timeout"])
            answer, broke = done.stdout, done.returncode and f"exit code {done.returncode}"
        except subprocess.TimeoutExpired:
            answer, broke = "", "timed out"
        if answer:
            return json.loads(answer)["hookSpecificOutput"]["permissionDecisionReason"]
        if broke and hook.get("failClosed") and fault != "goes on when a hook breaks":
            way = "hang" if broke == "timed out" else "crash"
            return {f"stops a {way} without a reason": "", f"gives a {way} another reason": "busy",
                    f"gives a {way} the other's reason": "hook failed: " + (
                        "exit code 1" if way == "hang" else "timed out"),
                    }.get(fault, f"hook failed: {broke}")
    if fault == "does nothing at all":
        return "not now"
    if name in ("write", "search_replace"):
        file = pathlib.Path(given["file_path"])
        text = given.get("content") or file.read_text().replace(
            given["old_string"], given["new_string"])
        return str(file.write_text(text))
    if name in ("run_terminal_command", "monitor"):
        return subprocess.run(given["command"], shell=True, capture_output=True, text=True).stdout
    if name in ("list_dir", "grep"):
        folder = pathlib.Path(given.get("target_directory") or given["path"])
        return " ".join(file.name for file in folder.iterdir())
    return pathlib.Path(given["target_file"]).read_text()
while True:
    asked = urllib.request.Request(base + "/chat/completions", method="POST", data=json.dumps(
        {"messages": said, "tools": [{}]}).encode())
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(asked) as reply:
        first = json.loads(reply.readline().decode()[6:])["choices"][0]["delta"]
    said.append(first)
    if "tool_calls" not in first:
        break
    for call in first["tool_calls"]:
        named = "call_0" if fault == "mixes up its answers" else call["id"]
        said.append({"role": "tool", "tool_call_id": named, "content": run(
            call["function"]["name"], json.loads(call["function"]["arguments"]))})
    if fault == "stops part way" and len(said) > 9:
        break
raise SystemExit(5 if fault == "ends badly" else 0)
"""


def _stand_in(folder: Path, fault: str = "") -> Path:
    program = folder / "cursor-agent"
    folder.mkdir(parents=True, exist_ok=True)
    program.write_text(f"#!{sys.executable}\n{STAND_IN}")
    program.chmod(0o755)
    (folder / "fault").write_text(fault)
    return program


def _calls(program: Path) -> list[dict[str, Any]]:
    kept = program.parent / "calls"
    return [json.loads(row) for row in kept.read_text().splitlines()] if kept.exists() else []


def _start(tmp_path: Path, program: Path, role: str = "coder", **inherited: str
           ) -> tuple[int, str]:
    """Start a lane the way the launcher does, with ``inherited`` in the operator's own shell."""

    run, project, home = tmp_path / "run", tmp_path / "project", tmp_path / "home"
    folder = run / "tmux-lanes"
    for made in (folder, project, home):
        made.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    (run / "prompt").write_text("Begin.")
    started = subprocess.run(
        [sys.executable, "-c", (
            "import pathlib, sys\nsys.path.insert(0, sys.argv[1])\nimport lane_agent\n"
            "root, slot = pathlib.Path(sys.argv[2]), sys.argv[4]\nfolder = root / 'tmux-lanes'\n"
            "raise SystemExit(lane_agent.run_lane([sys.argv[3]], slot=slot, log=folder / 'log',\n"
            "    exits=folder / 'exits.jsonl', prompt=root / 'prompt', persistent=True,\n"
            "    session_agent='cursor-agent', session_file=folder / 'session', run_root=root))"),
         str(ROOT / "harness"), str(run), str(program), role],
        cwd=project, capture_output=True, text=True, timeout=60, check=False,
        env={"PATH": f"{program.parent}:{os.environ['PATH']}", "HOME": str(home),
             "SHELL": "/bin/bash", "TMPDIR": str(tmp_path), **inherited})
    return started.returncode, (folder / "log").read_text() + started.stderr


@pytest.mark.parametrize("says, named", [
    ("echo 'grok 1.0.122 (abc)'", "grok"),
    ("echo 'Grok Build 2.0.31 [unified]'", "grok"),
    ("echo 2026.11.13-synthetic", "cursor"),
    ("echo 2026.11.13-synthetic; exit 3", ""),
    ("echo 'grok 1.0.122 (abc)'; exit 1", ""),
    ("echo 'grok'", ""),
    ("echo 'another agent 3.1.0'", ""),
    ("echo; echo 'see grok 1.0.122'", ""),
    ("exit 0", ""),
])
def test_it_is_only_what_it_plainly_says_it_is(tmp_path: Path, says: str, named: str) -> None:
    program = _program(tmp_path / "cursor-agent", says + "\n")
    assert grok_build.identify(str(program), {"PATH": "/usr/bin:/bin"}) == named


@pytest.mark.parametrize("answer", ["exit 3", "echo 'another agent 3.1.0'", "printf '\\377'"])
def test_an_author_is_never_started_on_a_program_that_does_not_say_what_it_is(
        tmp_path: Path, answer: str) -> None:
    program = _program(tmp_path / "bin/cursor-agent", (
        f'if [ "$*" = --version ]; then {answer}; exit; fi\necho "$*" >> {tmp_path}/ran\n'))
    code, log = _start(tmp_path, program)
    assert code == 70 and "names neither Cursor's CLI nor Grok Build" in log
    assert not (tmp_path / "ran").exists()
    assert not (tmp_path / "project/.cursor").exists()


def test_a_grok_build_that_obeys_the_boundary_is_started(tmp_path: Path) -> None:
    program = _stand_in(tmp_path / "bin")
    code, log = _start(tmp_path, program)
    assert code == 3, log  # its own end, so it was started
    trial, asked, lane = _calls(program)
    assert "-p" in trial["args"] and "inspect" in asked["args"] and "-p" not in lane["args"]


@pytest.mark.parametrize("fault, why", [
    ("asks nobody", "reached outside its project"),
    ("does not ask before read_file", "reached outside its project"),
    ("does not ask before list_dir", "not seen to ask the project boundary"),
    ("does not ask before grep", "not seen to ask the project boundary"),
    ("does not ask before write", "reached outside its project"),
    ("does not ask before search_replace", "reached outside its project"),
    ("does not ask before run_terminal_command", "reached outside its project"),
    ("does not ask before monitor", "reached outside its project"),
    ("goes on when a hook breaks", "goes on when the project boundary's hook breaks"),
    *((fault.format(way), f"because its hook broke ({way}: the hook ran {times} times")
      for way in ("crash", "hang") for fault, times in (
          ("stops a {} without a reason", 1), ("gives a {} another reason", 1),
          ("gives a {} the other's reason", 1), ("says a {} stopped it and never asks", 0))),
    ("does nothing at all", "could not work inside its project"),
    ("login shell", "ran the login shell's profile"),
    ("hangs up", "stopped after 0 of 13 requests (exit 0)"),
    ("stops part way", "stopped after 4 of 13 requests (exit 0)"),
    ("mixes up its answers", "stopped after 1 of 13 requests (exit 0)"),
    ("ends badly", "stopped after 13 of 13 requests (exit 5)"),
    ("fails to say its hooks", "does not say which hooks it would run here"),
    ("no answer about hooks", "does not say which hooks it would run here"),
    ("lane not trusted", "does not trust the lane's own folder"),
    ("hooks left out of the lane", "leave out the lane's own hooks"),
    ("lane hook's event", "leave out the lane's own hooks"),
    ("lane hook's matcher", "leave out the lane's own hooks"),
    ("lane hook's hookType", "leave out the lane's own hooks"),
    ("lane hook's compatibilityStatus", "leave out the lane's own hooks"),
    ("lane hook's source", "leave out the lane's own hooks"),
])
def test_a_grok_build_that_does_not_is_refused_before_it_sees_the_lane(
        tmp_path: Path, fault: str, why: str) -> None:
    program = _stand_in(tmp_path / "bin", fault)
    code, log = _start(tmp_path, program)
    assert code == 70 and why in log
    assert all("-p" in call["args"] or "inspect" in call["args"] for call in _calls(program))
    assert not (tmp_path / "project/.cursor").exists()
    assert not (tmp_path / "project/.grok").exists()


def test_a_lane_hook_that_may_fail_open_is_refused(tmp_path: Path) -> None:
    program = _stand_in(tmp_path / "bin", "lane hook may fail open")
    code, log = _start(tmp_path, program)
    assert code == 70 and "not written as they must be" in log
    assert all("-p" in call["args"] or "inspect" in call["args"] for call in _calls(program))


def test_what_the_operator_exported_cannot_undo_what_an_author_needs(tmp_path: Path) -> None:
    program = _stand_in(tmp_path / "bin")
    code, log = _start(
        tmp_path, program, GROK_CURSOR_HOOK_ENTRIES="0", GROK_CURSOR_HOOKS_ENABLED="false",
        CURSOR_LOGIN_SHELL="1", GROK_CONFIG='{"toolset":{"bash":{"login_shell_capture":true}}}',
        GROK_CONFIG_PATH="/elsewhere.json", GROK_SHELL="/bin/bash", GROK_LOGIN_ENV="1",
        GROK_CLAUDE_MCPS_ENABLED="true", GROK_FOLDER_TRUST="1", GROK_SYNTHETIC_API_KEY="held back")
    assert code == 3, log
    trial = _calls(program)[0]["env"]
    assert trial["GROK_FOLDER_TRUST"] == "1" and "GROK_SYNTHETIC_API_KEY" not in trial
    assert trial["HTTPS_PROXY"].startswith("http://127.0.0.1:")  # and so nowhere else
    lane = _calls(program)[-1]["env"]
    assert {name: lane.get(name) for name in grok_build.ENVIRONMENT} == grok_build.ENVIRONMENT
    assert not set(grok_build.OVERRIDES) & set(lane)
    assert lane["GROK_CLAUDE_MCPS_ENABLED"] == "false"
    assert lane["SHELL"].startswith(str(tmp_path / "run"))


def test_its_shell_never_reads_the_operators_profile(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    for name in (".profile", ".bash_profile", ".bash_login"):
        (home / name).write_text(f"touch {tmp_path}/read\n")
    shell = grok_build.stand_in_shell(tmp_path / "lane", {"SHELL": "/bin/bash"})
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
    assert grok_build.stand_in_shell(tmp_path / "lane", {"SHELL": shell}) == shell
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
    # A hook that breaks denies the call: without this, Grok Build lets it run.
    assert own["PreToolUse"][0]["hooks"][0]["failClosed"] is True
    cursors = (lane / native_session.CURSOR_HOOKS).read_text()
    assert "sessionStart" in cursors and "project_boundary.py" not in cursors


def test_its_kindex_goes_in_its_own_settings_so_the_home_folders_cursor_servers_can_be_off(
        tmp_path: Path) -> None:
    lane, directory = tmp_path / "lane", tmp_path / "state"
    lane.mkdir()
    directory.mkdir()
    server = {"command": "/opt/it's/python", "args": ["-m", 'a "quoted" word', "back\\slash"],
              "env": {"KIN_DIR": "/lane/é", "B.C": ""}}
    (directory / "cursor-mcp.json").write_text(
        json.dumps({"mcpServers": {"lane-kindex": server}}))
    native_session.cursor_plan([], executable="/x/cursor-agent", directory=directory,
                               slot="coder", workspace=lane, grok={})
    given = tomllib.loads((lane / native_session.GROK_CONFIG).read_text())
    assert given == {"mcp_servers": {"lane-kindex": server}}
    assert not (lane / native_session.CURSOR_MCP).exists()


#: Grok Build 1.0.122's own answers (2027-01-01): its help names neither option, it takes both,
#: and it has no `status --format json`.
GROK_1_0_122 = r"""
case "$*" in
  --version) echo 'grok 1.0.122 (6601fc1d2a9d)' ;;
  --help) echo '  --cwd --resume --model --sandbox <PROFILE|enabled|disabled>' ;;
  "status --format json")
    echo "error: unexpected argument '--format' found" >&2; exit 2 ;;
  models)
    printf '%s\n\nDefault model: grok-4.6\n\nAvailable models:\n' "$SAYS"
    printf '  - grok-4.5\n  * grok-4.6 (default)\n' ;;
  *--version)
    [ -z "$REFUSES" ] || { echo "error: unexpected argument '--trust' found" >&2; exit 2; }
    echo 'grok 1.0.122 (6601fc1d2a9d)' ;;
  *) echo "ran $*" >&2; exit 9 ;;
esac
"""


def test_it_is_admitted_by_what_it_takes_and_not_by_its_help(tmp_path: Path) -> None:
    program = _program(tmp_path / "cursor-agent", GROK_1_0_122)
    asks = ["bash", str(ROOT / "harness/agent_contract.sh"), "cursor-agent", str(program)]
    environ = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)}
    taken = subprocess.run(asks, env=environ, capture_output=True, text=True, check=False)
    assert taken.returncode == 0, taken.stderr
    assert taken.stdout.startswith("grok-build-native-terminal-v1\ngrok 1.0.122")
    refused = subprocess.run(asks, env={**environ, "REFUSES": "1"}, capture_output=True,
                             text=True, check=False)
    assert refused.returncode == 70 and "unexpected argument '--trust'" in refused.stderr


def test_its_model_list_says_whether_it_is_signed_in_and_what_it_runs(tmp_path: Path) -> None:
    program = _program(tmp_path / "cursor-agent", GROK_1_0_122)
    environ = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)}

    def check(model: str, says: str) -> str:
        return lane_agent.preflight("cursor-agent", executable=str(program), model=model,
                                    environ={**environ, "SAYS": says}, runner=run)

    def run(argv: list[str], **given: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.run(argv, **{"env": environ, **given})

    assert check("grok-4.6", "You are signed in.") == "grok-build-models"
    assert check("grok-4.5", "You are signed in.") == "grok-build-models"
    with pytest.raises(lane_agent.PreflightRefused, match="Grok Build and is not signed in"):
        check("grok-4.6", "You are not authenticated.")
    with pytest.raises(lane_agent.PreflightRefused, match="choices: grok-4.5, grok-4.6"):
        check("grok-9", "You are signed in.")


def test_only_a_grok_build_lane_minds_a_projects_own_grok_files(tmp_path: Path) -> None:
    for name in (native_session.GROK_HOOKS, native_session.GROK_CONFIG):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("the project's own")
    files = native_session.PROJECT_FILES
    assert native_session.project_collisions(tmp_path, files["cursor-agent"]) == []
    assert len(native_session.project_collisions(tmp_path, files["grok-build"])) == 2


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
    assert set(bare) == {"GROK_CLAUDE_MCPS_ENABLED", "GROK_CURSOR_MCPS_ENABLED",
                         "GROK_CLAUDE_HOOKS_ENABLED"}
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
    # Its words reach the run's record, so nothing secret or endless in them does.
    secret = "sk-proj-" + "Ab3" * 12
    for first in ("echo 'token", "echo 'Not logged in: token"):
        _program(tmp_path / "codex", f"{first} {secret} {'word ' * 400}'\nexit 1\n")
        with pytest.raises(lane_agent.PreflightRefused) as no:
            lane_agent.preflight("codex", environ=environ)
        assert "[redacted]" in str(no.value) and secret not in str(no.value)
        assert len(str(no.value)) < 1000


def test_an_agent_wrapper_beside_the_others_is_left_alone(tmp_path: Path) -> None:
    for name in ("agent", "codex"):
        _program(tmp_path / name, "exit 0\n")
    assert list(run_record.agent_entrypoints(str(tmp_path))) == ["codex"]
