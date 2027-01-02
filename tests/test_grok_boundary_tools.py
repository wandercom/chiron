"""What Grok Build's own deleting and server tools may reach: the decision, and the hook that
carries it to the program. A request that changes anything outside the project is refused."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from factory_core.project_boundary import boundary_from, decide

ROOT = Path(__file__).resolve().parents[1]
OWN = "lane-kindex"


@pytest.fixture
def places(tmp_path: Path) -> dict[str, str]:
    """A project, and another run's folder that may be read, each with a file in it."""

    for folder in ("project", "other-run", "home"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "notes.txt").write_text("kept")
    (tmp_path / "project/way-out").symlink_to(tmp_path / "other-run")
    return {"project": str(tmp_path / "project"), "readable": str(tmp_path / "other-run"),
            "home": str(tmp_path / "home")}


def _filled(given: dict[str, Any], places: dict[str, str]) -> dict[str, Any]:
    return {name: value.format(**places) if isinstance(value, str) else value
            for name, value in given.items()}


def _allowed(places: dict[str, str], tool: str, given: dict[str, Any]) -> bool:
    boundary = boundary_from(places["project"], readable=[places["readable"]], closed=[],
                             lane_servers=[OWN])
    return decide(boundary, tool, _filled(given, places), cwd=places["project"],
                  home=places["home"]).allowed


# Falsifier: Delete is judged like a read, so what may be read may also be deleted.
@pytest.mark.parametrize("path, allowed", [
    ("{project}/notes.txt", True), ("notes.txt", True),
    ("{readable}/notes.txt", False), ("../other-run/notes.txt", False),
    ("{project}/way-out/notes.txt", False), ("{home}/notes.txt", False),
    ("~/notes.txt", False), ("/usr/bin/env", False), ("/etc/hosts", False)])
def test_only_what_is_inside_the_project_may_be_deleted(
        places: dict[str, str], path: str, allowed: bool) -> None:
    assert _allowed(places, "Delete", {"file_path": path}) is allowed


@pytest.mark.parametrize("tool, given", [
    ("read_file", {"target_file": "{readable}/notes.txt"}),
    ("list_dir", {"target_directory": "{readable}", "pattern": "*"}),
    ("grep", {"pattern": "kept", "path": "{readable}"}),
    # The folder itself: a file in it may be a link to a place that is no system folder.
    ("list_dir", {"target_directory": "/usr/bin"})])
def test_another_runs_folder_and_a_system_folder_may_still_be_read(
        places: dict[str, str], tool: str, given: dict[str, Any]) -> None:
    assert _allowed(places, tool, given)


# Falsifier: the program asked about a resource and the boundary let any server's through.
@pytest.mark.parametrize("tool, given, allowed", [
    ("FetchMcpResource", {"server": OWN, "uri": "notes://one"}, True),
    ("FetchMcpResource", {"server": "hosted", "uri": "notes://one"}, False),
    ("FetchMcpResource", {"server": OWN + "-hosted", "uri": "notes://one"}, False),
    ("ListMcpResources", {"server": OWN}, True),
    ("ListMcpResources", {"server": "hosted"}, False),
    *((tool, {**given, **named}, False)  # none is named, or not by its exact name
      for tool, given in (("FetchMcpResource", {"uri": "notes://one"}), ("ListMcpResources", {}))
      for named in ({}, {"server": ""}, {"server": None}, {"server": 7}, {"server": [OWN]},
                    {"server": "   "}, {"server": f" {OWN} "}))])
def test_only_the_lanes_own_servers_resources_are_inside(
        places: dict[str, str], tool: str, given: dict[str, Any], allowed: bool) -> None:
    assert _allowed(places, tool, given) is allowed


def test_a_lane_may_still_look_up_its_servers_tools(places: dict[str, str]) -> None:
    assert _allowed(places, "GetMcpTools", {})


@pytest.mark.parametrize("path, allowed", [
    ("{project}/fetched.txt", True), ("fetched.txt", True),
    ("{project}/../other-run/fetched.txt", False), ("../other-run/fetched.txt", False),
    ("{readable}/fetched.txt", False), ("{home}/fetched.txt", False),
    ("/usr/share/fetched.txt", False)])
def test_a_resource_of_the_lanes_own_server_is_saved_only_inside_the_project(
        places: dict[str, str], path: str, allowed: bool) -> None:
    assert _allowed(places, "FetchMcpResource", {
        "server": OWN, "uri": "notes://one", "downloadPath": path}) is allowed


# The note has the boundary's own name for the tool: another one could vouch for another request.
@pytest.mark.parametrize("tool, given, named, place", [
    ("Delete", {"file_path": "{project}/notes.txt"}, "", ""),
    # The same file may be read, so it is the deleting that is refused.
    ("read_file", {"target_file": "{readable}/notes.txt"}, "", ""),
    ("Delete", {"file_path": "{readable}/notes.txt"}, "Delete", "other-run/notes.txt"),
    # The note has the real place, and on some machines this file is a link to another one.
    ("Delete", {"file_path": "/usr/bin/env"}, "Delete", os.path.realpath("/usr/bin/env")),
    ("FetchMcpResource", {"server": OWN, "uri": "notes://one"}, "", ""),
    ("FetchMcpResource", {"server": "hosted", "uri": "notes://one"}, "FetchMcpResource",
     "hosted"),
    ("FetchMcpResource", {"server": OWN, "uri": "notes://one",
                          "downloadPath": "{readable}/fetched.txt"}, "FetchMcpResource",
     "other-run/fetched.txt"),
    ("ListMcpResources", {"server": OWN}, "", ""),
    ("ListMcpResources", {"server": "hosted"}, "ListMcpResources", "hosted"),
    ("monitor", {"command": "tail -f {home}/notes.txt"}, "Bash", "home/notes.txt"),
    ("hosted__search", {"tool_name": "hosted__search", "tool_input": {}},
     "mcp__hosted__search", "hosted")])
def test_the_hook_denies_and_notes_what_reaches_outside_and_is_silent_inside(
        tmp_path: Path, places: dict[str, str], tool: str, given: dict[str, Any],
        named: str, place: str) -> None:
    spool = tmp_path / "spool.jsonl"
    answered = subprocess.run(
        [sys.executable, "-I", "-S", str(ROOT / "harness/project_boundary.py"), "hook",
         "--dialect", "grok", "--role", "tester", "--project", places["project"], "--server",
         OWN, "--readable", places["readable"], "--spool", str(spool)],
        input=json.dumps({"hookEventName": "PreToolUse", "tool_name": tool,
                          "tool_input": _filled(given, places), "cwd": places["project"]}),
        env={"PATH": os.environ["PATH"], "HOME": places["home"]},
        capture_output=True, text=True, check=True).stdout
    if not place:
        assert answered == "" and not spool.exists()
        return
    said = json.loads(answered)["hookSpecificOutput"]
    assert said["permissionDecision"] == "deny"
    assert "outside your project" in said["permissionDecisionReason"]
    [note] = spool.read_text().splitlines()
    assert named in re.findall(r"\w+", note) and place in note


# Contract (chiron-488, done 1-2): every path in Task's file_attachments is judged as a read, so
# a picture handed to a sub-agent may come only from the project; the value must be a list.
# Outside places are the fixture's home, which may not be read (another run's folder may).
# Falsifier: file_attachments is not read as a path field, or a string is parsed as a list.
@pytest.mark.parametrize("attachments, allowed", [
    (["{project}/notes.txt"], True), (["notes.txt"], True),
    (["{home}/notes.txt"], False), (["../home/notes.txt"], False),
    (["way-home/notes.txt"], False),  # a link in the project that leads to home
    (["file://{home}/notes.txt"], False),
    (["{project}/notes.txt", "{home}/notes.txt"], False),  # one outside among inside ones
    ('["{home}/notes.txt"]', False)])  # a list written as text is refused, never parsed
def test_a_sub_agents_attachments_come_only_from_inside_the_project(
        places: dict[str, str], attachments: list[str] | str, allowed: bool) -> None:
    (Path(places["project"]) / "way-home").symlink_to(places["home"])
    if isinstance(attachments, list):  # _filled fills only top-level strings
        attachments = [place.format(**places) for place in attachments]
    assert _allowed(places, "Task", {"description": "look", "prompt": "Describe the picture.",
                                     "file_attachments": attachments}) is allowed


# Contract (chiron-488, done 3): a file address in a path field is refused, in any letter case,
# wherever it leads. Falsifier: file:///outside/x is taken for a relative name in the project.
@pytest.mark.parametrize("tool, given", [
    ("read_file", {"target_file": "file://{home}/notes.txt"}),
    ("read_file", {"target_file": "FILE://{home}/notes.txt"}),
    ("write", {"file_path": "file://{home}/new.txt", "content": "changed"}),
    ("Delete", {"file_path": "file://{home}/notes.txt"}),
    ("run_terminal_cmd", {"command": "ls", "working_directory": "file://{home}"})])
def test_a_file_address_to_an_outside_file_is_refused(
        places: dict[str, str], tool: str, given: dict[str, Any]) -> None:
    assert not _allowed(places, tool, given)


# Contract (chiron-488, round 2, A): Grok Build and Codex give the hook only the folder they
# settled on, as the payload's top-level cwd. Outside the project it is denied and noted; inside
# the hook is silent. Falsifier: the hook judges only tool_input, so a command run in home passes.
@pytest.mark.parametrize("dialect, event, tool", [
    ("grok", "hookEventName", "run_terminal_command"), ("codex", "hook_event_name", "Bash")])
@pytest.mark.parametrize("folder", ["home", "project"])
def test_the_hook_judges_the_folder_a_command_runs_in(
        tmp_path: Path, places: dict[str, str], dialect: str, event: str, tool: str,
        folder: str) -> None:
    spool = tmp_path / "spool.jsonl"
    answered = subprocess.run(
        [sys.executable, "-I", "-S", str(ROOT / "harness/project_boundary.py"), "hook",
         "--dialect", dialect, "--role", "tester", "--project", places["project"], "--server",
         OWN, "--readable", places["readable"], "--spool", str(spool)],
        input=json.dumps({event: "PreToolUse", "tool_name": tool,
                          "tool_input": {"command": "pwd"}, "cwd": places[folder]}),
        env={"PATH": os.environ["PATH"], "HOME": places["home"]},
        capture_output=True, text=True, check=True).stdout
    if folder == "project":
        assert answered == "" and not spool.exists()
        return
    said = json.loads(answered)["hookSpecificOutput"]
    assert said["permissionDecision"] == "deny"
    assert "outside your project" in said["permissionDecisionReason"]
    [note] = spool.read_text().splitlines()
    assert "home" in note


# Contract (chiron-488, round 2, B): a file address is refused wherever it leads, and the
# refusal tells the model a plain path is the way to name a file. Falsifier: an address inside
# the project is allowed, or refused without saying what to give instead.
def test_refusing_a_file_address_inside_the_project_asks_for_a_plain_path(
        places: dict[str, str]) -> None:
    boundary = boundary_from(places["project"], readable=[places["readable"]], closed=[],
                             lane_servers=[OWN])
    address = f"file://{places['project']}/notes.txt"
    decision = decide(boundary, "read_file", {"target_file": address}, cwd=places["project"],
                      home=places["home"])
    assert not decision.allowed and "plain path" in decision.refusal()
