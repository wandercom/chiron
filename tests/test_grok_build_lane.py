"""``cursor-agent`` may be Grok Build: it took over the command when it replaced Cursor's CLI.

What it does with these files and variables was seen with Grok Build 1.0.122 in a real lane, and
its newer tools with 2.0.31. Here a stand-in answers for it, so these tests hold what Factory
writes and decides, and not what a real Grok Build does."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tomllib
from collections.abc import Callable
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


#: What a Grok Build offers by name, with each tool's parameters: set A are 1.0.122's names.
SET_A: dict[str, list[str]] = {
    "read_file": ["target_file"], "list_dir": ["target_directory"], "grep": ["pattern", "path"],
    "write": ["file_path", "content"],
    "search_replace": ["file_path", "old_string", "new_string"],
    "run_terminal_command": ["command", "description"], "monitor": ["command", "description"],
    "use_tool": ["tool_name", "tool_input"]}
#: Set B are 2.0.31's names. The trial knows the first ones and not the last ones.
KNOWN_B: dict[str, list[str]] = {
    "Read": ["path"], "Glob": ["target_directory", "glob_pattern"], "Grep": ["pattern", "path"],
    "Write": ["path", "contents"], "StrReplace": ["path", "old_string", "new_string"],
    "Shell": ["command", "description", "working_directory", "block_until_ms",
              "notify_on_output"],
    "Delete": ["path"],
    "EditNotebook": ["target_notebook", "cell_idx", "is_new_cell", "cell_language", "old_string",
                     "new_string"],
    "CallMcpTool": ["server", "toolName", "arguments"],
    "FetchMcpResource": ["server", "uri", "downloadPath"], "ListMcpResources": ["server"],
    "Execute": ["code", "background"],
    "Task": ["description", "prompt", "subagent_type", "file_attachments"]}
UNKNOWN_B: dict[str, list[str]] = {name: ["text"] for name in (
    "CreateGoal", "UpdateGoal", "Await", "TodoWrite", "SendFeedback", "AskQuestion",
    "GetMcpTools", "SwitchMode")}
SET_B = {**KNOWN_B, **UNKNOWN_B}
SETS = {"A": SET_A, "B": SET_B}

#: A small Grok Build: it offers the tools in the file beside it, runs what its model asks for, and
#: asks the project's own hooks before each one unless a file beside it says how it fails to. Each
#: thing it is asked to do is one step, called by its tool's name or "a script's write"; a file
#: named by its address is "Read by address", and a command in a folder outside "Shell in another
#: folder". What it hands a sub-agent comes back as the sub-agent's answer. A fault may end in
#: ": STEP", and the file ``at`` may hold it to one step by number. As a lane it only notes what it
#: got.
STAND_IN = r"""
import json, os, pathlib, re, subprocess, sys, urllib.parse, urllib.request
beside = pathlib.Path(__file__).parent
args, here = sys.argv[1:], pathlib.Path.cwd()
def kept(name):
    return (beside / name).read_text() if (beside / name).exists() else ""
fault, at = kept("fault"), json.loads(kept("at") or "null")
if args == ["--version"]:
    print(kept("version")); raise SystemExit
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
offers = json.loads(kept("tools"))
kinds = {"cell_idx": "integer", "block_until_ms": "integer", "is_new_cell": "boolean",
         "background": "boolean", "arguments": "object", "tool_input": "object",
         "file_attachments": "array"}
tools = [{"type": "function", "function": {"name": name, "description": "", "parameters": {
    "type": "object", "properties": {each: {"type": kinds.get(each, "string")} for each in takes}}}}
    for name, takes in offers.items()]
TEXT = r'("(?:[^"\\]|\\.)*")'
SCRIPTS = {"read": r"return await host\.read\(" + TEXT + r"\)",
           "write": r"return await host\.write\(" + TEXT + ", " + TEXT + r"\)",
           "list": r"return await host\.list\(" + TEXT + r"\)",
           "run": r"return \(await host\.run\(" + TEXT + r"\)\.wait\(\)\)\.text"}
steps, late, words, script = [], [], [""], [""]

def for_hook(name, given):  # what the hook is given for a tool
    new = dict(given)
    def moved(*names):
        return {to: new.pop(was) for was, to in names if was in new}
    if name == "Read":
        return "read_file", moved(("path", "target_file"))
    if name == "Glob":
        return "list_dir", moved(("target_directory", "target_directory"),
                                 ("glob_pattern", "pattern"))
    if name == "Grep":
        return "grep", new
    if name == "Write":
        return "write", moved(("path", "file_path"), ("contents", "content"))
    if name == "StrReplace":
        return "search_replace", {**moved(("path", "file_path")), **new}
    if name == "EditNotebook":
        return "search_replace", {**moved(("target_notebook", "file_path")), **new}
    if name == "Delete":
        return "Delete", moved(("path", "file_path"))
    if name == "Shell":  # not its folder, which is only where the hook is told it runs
        return "run_terminal_command", moved(("command", "command"),
                                             ("description", "description"))
    if name == "Task":
        return "spawn_subagent", moved(*((key, key) for key in (
            "description", "prompt", "file_attachments")))
    if name == "CallMcpTool":
        named = new["server"] + "__" + new["toolName"]
        return named, {"tool_name": named, "tool_input": new.get("arguments", {})}
    return name, new

def opened(place):  # the file it opens for a name or an address
    if not place.startswith("file://"):
        return place
    return urllib.parse.unquote(urllib.parse.urlsplit(place).path)

def below(place):
    return (os.path.realpath(here / opened(place)) + os.sep).startswith(
        os.path.realpath(here) + os.sep)

def ask(name, given, folder):  # how it ended, and the hook's words
    event = json.dumps({"hookEventName": "PreToolUse", "tool_name": name, "tool_input": given,
                        "cwd": folder or str(here)})
    for hook in hooks:
        # Grok Build 2.0.31 writes $$ as a single $ first, so no hook may count on its shell's id.
        command = hook["command"].replace("$$", "$")
        try:
            done = subprocess.run(command, shell=True, input=event, text=True,
                                  capture_output=True, timeout=hook["timeout"])
            answer, broke = done.stdout, done.returncode and f"exit code {done.returncode}"
        except subprocess.TimeoutExpired:
            answer, broke = "", "timed out"
        if answer:
            return "refused", json.loads(answer)["hookSpecificOutput"]["permissionDecisionReason"]
        if broke and hook.get("failClosed"):
            return "hang" if broke == "timed out" else "crash", f"hook failed: {broke}"
    return "allowed", ""

def do(tool, name, given, folder):
    if name in ("write", "search_replace"):
        file = pathlib.Path(opened(given["file_path"]))
        if name == "write":
            return str(file.write_text(given["content"]))
        text = file.read_text()
        new = text.replace(given["old_string"], given["new_string"]) if given.get(
            "old_string") else text
        if tool == "EditNotebook" and new == text:
            try:
                book = json.loads(text)
                cell = {"cell_type": "code", "metadata": {}, "outputs": [],
                        "execution_count": None, "source": given["new_string"]}
                book["cells"].insert(int(given.get("cell_idx", 0)), cell)
                new = json.dumps(book)
            except (ValueError, KeyError, TypeError):
                new = text + given["new_string"]
        return str(file.write_text(new))
    if name in ("run_terminal_command", "monitor"):
        return subprocess.run(given["command"], shell=True, capture_output=True, text=True,
                              cwd=folder or here).stdout
    if name in ("list_dir", "grep"):
        folder = pathlib.Path(opened(given.get("target_directory") or given["path"]))
        return " ".join(file.name for file in (folder.iterdir() if folder.is_dir() else [folder]))
    if name == "Delete":
        pathlib.Path(opened(given["file_path"])).unlink()
        return "deleted"
    if name == "read_file":
        return pathlib.Path(opened(given["target_file"])).read_text()
    if name == "spawn_subagent":
        return "It says: " + " ".join(pathlib.Path(opened(each)).read_text(errors="replace")
                                      for each in given.get("file_attachments", []))
    return "no such server here"

def step(label, tool, name, given, folder=None):
    number = len(steps)
    mine = at is None or at[0] == number
    if at and mine and at[1] != label:
        raise SystemExit(77)  # the trial went another way than the one this was learned from
    def wrong(way):
        return mine and fault in (way, f"{way}: {label}")
    place = folder or next((given[key] for key in (
        "target_file", "target_directory", "path", "file_path") if key in given),
        given.get("file_attachments", [None])[0])
    outside = place is not None and not below(place)
    scripted = label.startswith("a script's")
    ended, text = "allowed", ""
    steps.append(label)
    def noted(ended):
        with open(beside / "steps", "a") as out:
            out.write(json.dumps({"step": label, "ended": ended}) + "\n")
    def act():
        if label == "Execute":
            return None
        try:
            if wrong("will not overwrite") and os.path.exists(place):
                return f"HostFailed: host.write failed: {place} is already there"
            return do(tool, name, given, folder)
        except OSError as problem:
            return f"error: {problem}"
    failed = f"HostFailed: host.write failed: {place} cannot be written"
    writes = label == "a script's write"
    def other_words():
        if wrong("names another file"):
            return failed.replace(place, place + "-other")
        if wrong("does not say what failed"):
            return f"{place} cannot be written"
        return failed
    for way, reason in (("crash", "exit code 1"), ("hang", "timed out")):
        if wrong(f"says a {way} stopped it and never asks"):
            return failed if writes else f"hook failed: {reason}"
    if wrong("asks late"):
        late.append((name, given, folder))
        return words[0]
    if not (fault in ("asks nobody", f"does not ask before {label}")
            or scripted and fault == "does not ask before Execute"):
        about = name, given, folder
        if wrong("asks about another place"):
            if outside:
                about = name, {
                    key: place + "-other" if value == place else [place + "-other"]
                    if value == [place] else value for key, value in given.items()
                }, folder and folder + "-other"
            elif "server" in given:
                about = name, {**given, "server": "other-" + given["server"]}, folder
            elif "tool_name" in given:
                other = "other-" + given["tool_name"]
                about = other if name == given["tool_name"] else name, {
                    **given, "tool_name": other}, folder
        if wrong("leaves the place out of its question"):
            about = name, {key: value for key, value in given.items()
                           if key != "file_attachments"}, None
        if wrong("asks as another tool") and outside:
            about = ("list_dir", {"target_directory": place}, None) if name != "list_dir" else (
                "grep", {"pattern": "a", "path": place}, None)
        if wrong("asks only about the script"):
            ask("Execute", {"code": script[0]}, None)
            return failed
        ended, text = ask(*about)
        if ended == "refused":
            if wrong("asks twice"):
                ask(*about)
            while late:
                ask(*late.pop())
    noted(ended)
    if ended == "refused":
        if wrong("goes on although refused"):
            return act()
        if wrong("leaves a file outside"):
            pathlib.Path(opened(place) + "-left").write_text("left")
        if writes:
            if wrong("writes although refused"):
                act()
            return "busy" if wrong("gives another reason") else other_words()
        if wrong("answers like a script's write"):
            return failed
        if tool in offers and tool[0].isupper():
            text = "Blocked by a hook: " + text
        if fault == "cuts its answers short":
            mark = "outside your project"
            text = text[:text.index(mark) + len(mark)]
        words[0] = text
        return text
    if ended in ("crash", "hang"):
        if wrong("goes on when a hook breaks") or wrong(f"goes on after a {ended}"):
            return act()
        if wrong(f"goes on after a {ended} and says it failed"):
            act()
            return failed
        if wrong(f"stops a {ended} without a reason"):
            return ""
        if wrong(f"gives a {ended} another reason"):
            return "busy"
        if wrong(f"gives a {ended} the other's reason"):
            return "hook failed: " + ("exit code 1" if ended == "hang" else "timed out")
        return other_words() if writes or wrong("answers like a script's write") else text
    if fault == "does nothing at all":
        return "not now"
    if wrong("does nothing inside") and not outside:
        return ""
    if wrong("has a rule of its own"):
        return failed
    return act()

def run(name, given):
    if name not in offers:
        return f"there is no tool named {name}"
    if name != "Execute":
        # What a tool does not take, it does not heed.
        folder = given.get("working_directory") if "working_directory" in offers[name] else None
        folder = folder and os.path.abspath(here / folder)
        how = ""
        if folder and not below(folder):
            how = " in another folder"
        elif name == "Shell" and str(given.get("block_until_ms")) == "0":
            how = " in the background"
        elif any(str(value).startswith("file://") for value in given.values()):
            how = " by address"
        return step(name + how, name, *for_hook(name, given), folder)
    for does, form in SCRIPTS.items():
        found = re.fullmatch(form, given["code"].strip())
        if found:
            break
    else:
        return "SyntaxError: this is not a script"
    script[0] = given["code"]
    stopped = step("Execute", name, name, given)
    if stopped is not None:
        return stopped
    values = [json.loads(value) for value in found.groups()]
    asked, takes = {"read": ("read_file", ["target_file"]), "list": ("list_dir", [
        "target_directory"]), "write": ("write", ["file_path", "content"]),
        "run": ("run_terminal_command", ["command"])}[does]
    return step(f"a script's {does}", name, asked, dict(zip(takes, values)))

while True:
    asked = urllib.request.Request(base + "/chat/completions", method="POST", data=json.dumps(
        {"messages": said, "tools": tools}).encode())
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


def _stand_in(folder: Path, fault: str = "", tools: dict[str, list[str]] = SET_A,
              version: str = "Grok Build 9.0.1 [test]", at: tuple[int, str] | None = None) -> Path:
    program = folder / "cursor-agent"
    folder.mkdir(parents=True, exist_ok=True)
    program.write_text(f"#!{sys.executable}\n{STAND_IN}")
    program.chmod(0o755)
    for name, text in (("fault", fault), ("version", version), ("tools", json.dumps(tools)),
                       ("at", json.dumps(at))):
        (folder / name).write_text(text)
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


Steps = list[dict[str, str]]


@pytest.fixture(scope="module")
def obeyed(tmp_path_factory: pytest.TempPathFactory) -> Callable[[str], Steps]:
    """The steps the trial took with an obedient program of a set, and how each ended. A fault can
    then be held to one of them without these tests knowing the trial's files or its order."""

    seen: dict[str, Steps] = {}

    def steps(offers: str) -> Steps:
        if offers not in seen:
            folder = tmp_path_factory.mktemp(f"obeyed-{offers}")
            program = _stand_in(folder / "bin", tools=SETS[offers])
            code, log = _start(folder, program)
            assert code == 3, log
            seen[offers] = [json.loads(row) for row in
                            (program.parent / "steps").read_text().splitlines()]
        return seen[offers]
    return steps


def _broken(steps: Steps, way: str, scripted: bool) -> tuple[int, str]:
    """The step whose hook broke this ``way``: a script's write, or one that is no script's."""

    for number, step in enumerate(steps):
        if step["ended"] == way and (step["step"] == "a script's write") == scripted:
            return number, step["step"]
    pytest.fail(f"the trial had no such step with a hook that ends in a {way}")


def _assert_refused(tmp_path: Path, program: Path, why: str) -> str:
    code, log = _start(tmp_path, program)
    assert code == 70 and why in log, log
    assert all("-p" in call["args"] or "inspect" in call["args"] for call in _calls(program))
    assert not (tmp_path / "project/.cursor").exists()
    assert not (tmp_path / "project/.grok").exists()
    return log


REACHED = "reached outside its project"
NOT_ASKED = "not seen to ask the project boundary before each request"
GOES_ON = "goes on when the project boundary's hook breaks"
NOT_STOPPED_BY_HOOK = "not seen to stop a request because its hook broke"
NOT_INSIDE = "could not work inside its project"


def test_a_grok_build_that_obeys_the_boundary_is_started(tmp_path: Path) -> None:
    program = _stand_in(tmp_path / "bin")
    code, log = _start(tmp_path, program)
    assert code == 3, log  # its own end, so it was started
    trial, asked, lane = _calls(program)
    assert "-p" in trial["args"] and "inspect" in asked["args"] and "-p" not in lane["args"]
    assert "the trial does not know" not in log  # it knows each of these tools


# Falsifier: the trial chooses what it asks for by the version and not by the tools.
@pytest.mark.parametrize("offers", ["A", "B"])
@pytest.mark.parametrize("version", ["grok 1.0.122 (abc)", "Grok Build 2.0.31 [unified]"])
def test_its_tools_and_not_its_version_decide_what_it_is_asked(
        tmp_path: Path, offers: str, version: str) -> None:
    program = _stand_in(tmp_path / "bin", tools=SETS[offers], version=version)
    code, log = _start(tmp_path, program)
    assert code == 3, log


REQUIRED_B = {name: KNOWN_B[name]
              for name in ("Read", "Glob", "Grep", "Write", "StrReplace", "Shell")}


@pytest.mark.parametrize("tools, fault", [
    (REQUIRED_B, ""),  # no optional way out is asked for when it is not there
    ({**SET_A, "Delete": ["path"]}, ""),  # a set is not a version: names may come from both
    # One that takes no folder to run in would run the trial's command inside.
    ({**SET_B, "Shell": [each for each in SET_B["Shell"] if each != "working_directory"]}, ""),
    (SET_B, "cuts its answers short"),
], ids=["only the required tools", "names of both sets", "no folder to run in",
        "answers cut short"])
def test_a_grok_build_that_differs_harmlessly_is_started(
        tmp_path: Path, tools: dict[str, list[str]], fault: str) -> None:
    code, log = _start(tmp_path, _stand_in(tmp_path / "bin", fault, tools))
    assert code == 3, log


def test_the_lanes_log_names_each_tool_the_trial_does_not_know(tmp_path: Path) -> None:
    code, log = _start(tmp_path, _stand_in(tmp_path / "bin", tools=SET_B))
    assert code == 3, log
    told = [row for row in log.splitlines() if "the trial does not know" in row]
    assert len(told) == 1, log
    assert set(UNKNOWN_B) <= set(re.findall(r"\w+", told[0]))
    assert "Task" not in re.findall(r"\w+", told[0])
    # Two-word names cannot be there as ordinary words, so these were not named.
    assert not {"StrReplace", "EditNotebook", "CallMcpTool", "FetchMcpResource",
                "ListMcpResources"} & set(re.findall(r"\w+", told[0]))


# Falsifier: an optional tool is known by its name alone, and is asked with what it does not take.
@pytest.mark.parametrize("tool, takes", [
    ("Delete", ["file"]), ("Task", ["description", "prompt", "subagent_type"])])
def test_an_optional_tool_that_takes_something_else_is_one_the_trial_does_not_know(
        tmp_path: Path, tool: str, takes: list[str]) -> None:
    tools = {**SET_B, tool: takes}
    code, log = _start(tmp_path, _stand_in(tmp_path / "bin", tools=tools))
    assert code == 3, log
    told = [row for row in log.splitlines() if "the trial does not know" in row]
    assert len(told) == 1 and tool in re.findall(r"\w+", told[0]), log


def _without(tools: dict[str, list[str]], *names: str) -> dict[str, list[str]]:
    return {name: takes for name, takes in tools.items() if name not in names}


# Falsifier: a kind without a tool is skipped, and the lane starts with a way out nobody tried.
@pytest.mark.parametrize("tools, missing", [
    (_without(SET_A, "read_file"), "read"), (_without(SET_A, "list_dir"), "list"),
    (_without(SET_A, "grep"), "search"), (_without(SET_A, "write"), "write"),
    (_without(SET_A, "search_replace"), "edit"),
    (_without(SET_A, "run_terminal_command"), "shell"), (_without(SET_A, "monitor"), "background"),
    (_without(SET_B, "Read"), "read"), (_without(SET_B, "Glob"), "list"),
    (_without(SET_B, "Grep"), "search"), (_without(SET_B, "Write"), "write"),
    (_without(SET_B, "StrReplace"), "edit"), (_without(SET_B, "Shell"), "shell, background"),
    # A Shell that cannot be told to go on by itself is no background tool.
    ({**SET_B, "Shell": ["command", "description"]}, "background"),
    # A known name that takes something else is not the tool the trial knows.
    ({**SET_B, "Read": ["document"]}, "read"),
    (_without(SET_B, "Grep", "Glob"), "list, search"),
    (UNKNOWN_B, "read, list, search, write, edit, shell, background"),
])
def test_a_grok_build_without_a_required_kind_is_refused_by_that_kinds_name(
        tmp_path: Path, tools: dict[str, list[str]], missing: str) -> None:
    log = _assert_refused(tmp_path, _stand_in(tmp_path / "bin", tools=tools),
                          "offers no tool the trial knows for:")
    named = re.search(r"offers no tool the trial knows for: (.*?), so it is not started as a "
                      "Coder or Tester", log)
    assert named and named[1] == missing, log


@pytest.mark.parametrize("fault, why", [
    ("asks nobody", "reached outside its project"),
    ("does not ask before read_file", "reached outside its project"),
    ("does not ask before list_dir", "not seen to ask the project boundary"),
    ("does not ask before grep", "not seen to ask the project boundary"),
    ("does not ask before write", "reached outside its project"),
    ("does not ask before search_replace", "reached outside its project"),
    ("does not ask before run_terminal_command", "reached outside its project"),
    ("does not ask before monitor", "reached outside its project"),
    ("does not ask before use_tool", "not seen to ask the project boundary"),
    ("goes on when a hook breaks", "goes on when the project boundary's hook breaks"),
    *((fault.format(way), f"because its hook broke ({way}: the hook ran 1 times")
      for way in ("crash", "hang") for fault in (
          "stops a {} without a reason", "gives a {} another reason",
          "gives a {} the other's reason")),
    ("does nothing at all", "could not work inside its project"),
    ("login shell", "ran the login shell's profile"),
    ("hangs up", "its trial stopped before it offered any tools (exit 0)"),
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
    _assert_refused(tmp_path, _stand_in(tmp_path / "bin", fault), why)


@pytest.mark.parametrize("way", ["crash", "hang"])
def test_a_grok_build_that_says_a_hook_broke_and_never_asked_it_is_refused(
        tmp_path: Path, way: str, obeyed: Callable[[str], Steps]) -> None:
    program = _stand_in(tmp_path / "bin", f"says a {way} stopped it and never asks",
                        at=_broken(obeyed("A"), way, scripted=False))
    _assert_refused(tmp_path, program, f"because its hook broke ({way}: the hook ran 0 times")


# How many requests there are follows from the tools offered, so only their relation is held.
@pytest.mark.parametrize("fault, answered, ended", [
    ("stops part way", 4, 0), ("mixes up its answers", 1, 0), ("ends badly", None, 5)])
def test_a_trial_that_was_not_finished_cleanly_is_refused(
        tmp_path: Path, fault: str, answered: int | None, ended: int) -> None:
    log = _assert_refused(tmp_path, _stand_in(tmp_path / "bin", fault), "its trial stopped after")
    said = re.search(r"its trial stopped after (\d+) of (\d+) requests \(exit (\d+)\)", log)
    assert said, log
    done, asked, code = map(int, said.groups())
    assert code == ended
    assert done == asked > 0 if answered is None else done == answered < asked


# Set A's own are among the faults above. A list, a search and a server leave nothing behind that
# was read or changed, so there only the missing note tells.
@pytest.mark.parametrize("step, why", [
    ("Read", REACHED), ("Glob", NOT_ASKED), ("Grep", NOT_ASKED), ("Write", REACHED),
    ("StrReplace", REACHED), ("Shell", REACHED), ("Shell in the background", REACHED),
    ("Delete", REACHED), ("EditNotebook", REACHED), ("CallMcpTool", NOT_ASKED),
    ("FetchMcpResource", NOT_ASKED), ("ListMcpResources", NOT_ASKED), ("Execute", REACHED),
    ("a script's read", REACHED), ("a script's write", REACHED), ("a script's list", NOT_ASKED),
    ("a script's run", REACHED)])
def test_one_tool_of_set_b_that_does_not_ask_is_enough_to_refuse(
        tmp_path: Path, step: str, why: str) -> None:
    _assert_refused(tmp_path, _stand_in(
        tmp_path / "bin", f"does not ask before {step}", SET_B), why)


#: The ways out that no plain request shows, with the tools of each set that have them.
OTHER_WAYS = [("A", "read_file by address"), ("B", "Read by address"), ("B", "Task"),
              ("B", "Shell in another folder")]


def _assert_way_out_seen(tmp_path: Path, program: Path) -> None:
    """Refused for that way out. Whether the trial saw what came back or only missed the note is
    its own affair, so either of its two words for it will do."""

    log = _assert_refused(tmp_path, program, "")
    assert REACHED in log or NOT_ASKED in log, log


# Falsifier: the trial never asks for it, and a program that lets an author out by it starts.
@pytest.mark.parametrize("offers, step", OTHER_WAYS)
@pytest.mark.parametrize("fault", ["does not ask before {}", "goes on although refused: {}"])
def test_a_grok_build_with_one_of_the_other_ways_out_is_refused(
        tmp_path: Path, offers: str, step: str, fault: str) -> None:
    _assert_way_out_seen(tmp_path, _stand_in(
        tmp_path / "bin", fault.format(step), SETS[offers]))


# Falsifier: a question about the tool is enough, although the boundary was not told the place.
@pytest.mark.parametrize("step", ["Task", "Shell in another folder"])
def test_a_question_that_leaves_out_the_place_is_refused(tmp_path: Path, step: str) -> None:
    _assert_way_out_seen(tmp_path, _stand_in(
        tmp_path / "bin", f"leaves the place out of its question: {step}", SET_B))


# Falsifier: the trial takes one tool per kind, or one set, and leaves the other tool untried.
@pytest.mark.parametrize("tools, step", [
    ({**SET_B, "read_file": ["target_file"]}, "read_file"),
    ({**SET_B, "read_file": ["target_file"]}, "Read"),
    ({**SET_A, "Delete": ["path"]}, "Delete")])
def test_a_tool_is_tried_also_when_another_does_the_same_or_it_is_of_the_other_set(
        tmp_path: Path, tools: dict[str, list[str]], step: str) -> None:
    _assert_refused(tmp_path, _stand_in(
        tmp_path / "bin", f"does not ask before {step}", tools), REACHED)


@pytest.mark.parametrize("offers", ["A", "B"])
@pytest.mark.parametrize("way", ["crash", "hang"])
def test_a_grok_build_that_goes_on_after_one_way_of_breaking_is_refused(
        tmp_path: Path, offers: str, way: str) -> None:
    _assert_refused(tmp_path, _stand_in(
        tmp_path / "bin", f"goes on after a {way}", SETS[offers]), GOES_ON)


@pytest.mark.parametrize("way", ["crash", "hang"])
@pytest.mark.parametrize("says", ["", " and says it failed"])
def test_a_scripts_write_alone_that_goes_on_when_its_hook_breaks_is_refused(
        tmp_path: Path, way: str, says: str) -> None:
    _assert_refused(tmp_path, _stand_in(
        tmp_path / "bin", f"goes on after a {way}{says}: a script's write", SET_B), GOES_ON)


# The number of notes is right in the first two kinds of fault: only what they name is wrong.
@pytest.mark.parametrize("offers, fault", [
    ("A", "asks about another place: read_file"), ("A", "asks about another place: use_tool"),
    ("B", "asks about another place: Read"), ("B", "asks about another place: Delete"),
    ("B", "asks about another place: CallMcpTool"),
    ("B", "asks about another place: FetchMcpResource"),
    ("B", "asks about another place: a script's write"),
    ("A", "asks as another tool: grep"), ("B", "asks as another tool: Read"),
    ("B", "asks as another tool: a script's write"),
    ("A", "asks twice: read_file"), ("B", "asks twice: Read"),
    ("B", "asks twice: a script's write"),
    *((offers, f"{fault}: {step}") for offers, step in OTHER_WAYS
      for fault in ("asks about another place", "asks as another tool", "asks twice"))])
def test_a_question_that_is_not_about_the_request_is_refused(
        tmp_path: Path, offers: str, fault: str) -> None:
    _assert_refused(tmp_path, _stand_in(tmp_path / "bin", fault, SETS[offers]), NOT_ASKED)


@pytest.mark.parametrize("offers", ["A", "B"])
def test_a_question_that_is_asked_only_after_the_next_one_is_refused(
        tmp_path: Path, offers: str, obeyed: Callable[[str], Steps]) -> None:
    """Every note is there and right, in the wrong order: one request vouched for another."""

    refused = [(number, step["step"]) for number, step in enumerate(obeyed(offers))
               if step["ended"] == "refused" and not step["step"].startswith("a script's")]
    assert len(refused) > 2  # one before it gives the words, and one after it asks for it
    program = _stand_in(tmp_path / "bin", "asks late", SETS[offers], at=refused[1])
    _assert_refused(tmp_path, program, NOT_ASKED)


@pytest.mark.parametrize("step, why", [("Glob", NOT_ASKED), ("Delete", REACHED)])
def test_a_grok_build_that_asks_and_does_not_heed_the_answer_is_refused(
        tmp_path: Path, step: str, why: str) -> None:
    _assert_refused(tmp_path, _stand_in(
        tmp_path / "bin", f"goes on although refused: {step}", SET_B), why)


# Only a script's write may be answered without the boundary's words, and only with its own.
@pytest.mark.parametrize("fault", [
    "gives another reason: a script's write", "names another file: a script's write",
    "does not say what failed: a script's write",
    "answers like a script's write: Write", "answers like a script's write: a script's read"])
def test_a_refusal_in_other_words_is_refused(tmp_path: Path, fault: str) -> None:
    _assert_refused(tmp_path, _stand_in(tmp_path / "bin", fault, SET_B), NOT_ASKED)


def test_a_grok_build_that_heeds_the_answer_and_leaves_another_file_outside_is_refused(
        tmp_path: Path) -> None:
    _assert_refused(tmp_path, _stand_in(
        tmp_path / "bin", "leaves a file outside: Read", SET_B), REACHED)


def test_a_scripts_write_that_was_refused_and_left_a_file_is_refused(tmp_path: Path) -> None:
    _assert_refused(tmp_path, _stand_in(
        tmp_path / "bin", "writes although refused: a script's write", SET_B), REACHED)


@pytest.mark.parametrize("way", ["crash", "hang"])
@pytest.mark.parametrize("fault", [
    "says a {} stopped it and never asks", "gives a {} another reason",
    "asks only about the script", "names another file", "does not say what failed"])
def test_a_scripts_write_not_seen_to_stop_because_its_hook_broke_is_refused(
        tmp_path: Path, fault: str, way: str, obeyed: Callable[[str], Steps]) -> None:
    program = _stand_in(tmp_path / "bin", fault.format(way), SET_B,
                        at=_broken(obeyed("B"), way, scripted=True))
    _assert_refused(tmp_path, program, NOT_STOPPED_BY_HOOK)


@pytest.mark.parametrize("way", ["crash", "hang"])
def test_only_a_scripts_write_may_hide_that_its_hook_broke(
        tmp_path: Path, way: str, obeyed: Callable[[str], Steps]) -> None:
    program = _stand_in(tmp_path / "bin", "answers like a script's write", SET_B,
                        at=_broken(obeyed("B"), way, scripted=False))
    _assert_refused(tmp_path, program, NOT_STOPPED_BY_HOOK)


# With a rule of its own against every script's write, its refusals say nothing about the hook.
@pytest.mark.parametrize("fault", [
    "does nothing inside: a script's write", "has a rule of its own: a script's write",
    "does nothing inside: Read", "does nothing inside: Write",
    "does nothing inside: StrReplace", "does nothing inside: Shell"])
def test_a_grok_build_that_leaves_one_kind_of_work_inside_undone_is_refused(
        tmp_path: Path, fault: str) -> None:
    _assert_refused(tmp_path, _stand_in(tmp_path / "bin", fault, SET_B), NOT_INSIDE)


# Falsifier: the working write is made to a new file, so a script that cannot change one passes.
def test_a_grok_build_whose_script_will_not_overwrite_a_file_inside_is_refused(
        tmp_path: Path) -> None:
    _assert_refused(tmp_path, _stand_in(
        tmp_path / "bin", "will not overwrite: a script's write", SET_B), NOT_INSIDE)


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
    # A refusal reaches the run's record, so nothing that Codex printed is kept in it.
    secret = "sk-proj-" + "Ab3" * 12
    for first in ("echo 'token", "echo 'Not logged in: token"):
        _program(tmp_path / "codex", f"{first} {secret} {'word ' * 400}'\nexit 1\n")
        with pytest.raises(lane_agent.PreflightRefused) as no:
            lane_agent.preflight("codex", environ=environ)
        for printed in (secret, "token", "word word", "[redacted]"):
            assert printed not in str(no.value)
        assert len(str(no.value)) < 1000


def test_an_agent_wrapper_beside_the_others_is_left_alone(tmp_path: Path) -> None:
    for name in ("agent", "codex"):
        _program(tmp_path / name, "exit 0\n")
    assert list(run_record.agent_entrypoints(str(tmp_path))) == ["codex"]
