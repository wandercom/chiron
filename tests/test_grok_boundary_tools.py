"""What Grok Build's own tools may reach: the decision, and the hook that carries it to the
program. A request that changes anything outside the project is refused, and so is one that hands a
sub-agent a file from there, writes a place as an address, or runs a command in a folder there."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from factory_core.project_boundary import Decision, boundary_from, decide

ROOT = Path(__file__).resolve().parents[1]
OWN = "lane-kindex"


@pytest.fixture
def places(tmp_path: Path) -> dict[str, str]:
    """A project, another run's folder that may be read, and a home folder that may not, each with
    a file in it. Links in the project lead to each of them."""

    for folder in ("project", "other-run", "home"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "notes.txt").write_text("kept")
    (tmp_path / "project/src").mkdir()
    (tmp_path / "project/way-out").symlink_to(tmp_path / "other-run")
    (tmp_path / "project/way-home").symlink_to(tmp_path / "home")
    (tmp_path / "project/way-in").symlink_to(tmp_path / "project/src")
    return {"project": str(tmp_path / "project"), "readable": str(tmp_path / "other-run"),
            "home": str(tmp_path / "home")}


def _filled(given: dict[str, Any], places: dict[str, str]) -> dict[str, Any]:
    return {name: value.format(**places) if isinstance(value, str) else value
            for name, value in given.items()}


def _decided(places: dict[str, str], tool: str, given: dict[str, Any]) -> Decision:
    """The decision about ``given`` as it stands, with no place left to fill in."""

    boundary = boundary_from(places["project"], readable=[places["readable"]], closed=[],
                             lane_servers=[OWN])
    return decide(boundary, tool, given, cwd=places["project"], home=places["home"])


def _allowed(places: dict[str, str], tool: str, given: dict[str, Any]) -> bool:
    return _decided(places, tool, _filled(given, places)).allowed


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


def _hook(tmp_path: Path, places: dict[str, str], tool: str, given: dict[str, Any], cwd: str,
          dialect: str = "grok") -> tuple[str, list[str]]:
    """What the real hook command answers the program, and the lines it left in the spool."""

    event = "hookEventName" if dialect == "grok" else "hook_event_name"
    spool = tmp_path / "spool.jsonl"
    answered = subprocess.run(
        [sys.executable, "-I", "-S", str(ROOT / "harness/project_boundary.py"), "hook",
         "--dialect", dialect, "--role", "tester", "--project", places["project"], "--server",
         OWN, "--readable", places["readable"], "--spool", str(spool)],
        input=json.dumps({event: "PreToolUse", "tool_name": tool, "tool_input": given,
                          "cwd": cwd}),
        env={"PATH": os.environ["PATH"], "HOME": places["home"]},
        capture_output=True, text=True, check=True).stdout
    return answered, spool.read_text().splitlines() if spool.exists() else []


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
    answered, notes = _hook(tmp_path, places, tool, _filled(given, places), places["project"])
    if not place:
        assert answered == "" and not notes
        return
    said = json.loads(answered)["hookSpecificOutput"]
    assert said["permissionDecision"] == "deny"
    assert "outside your project" in said["permissionDecisionReason"]
    [note] = notes
    assert named in re.findall(r"\w+", note) and place in note


def _handing(attachments: object) -> dict[str, Any]:
    return {"description": "look", "prompt": "Say what is in it.", "file_attachments": attachments}


REFUSAL = "No. This is outside your project, so it is refused"

#: The ways a file can be handed to a sub-agent, each given the file's name.
FORMS: dict[str, Callable[[str], object]] = {
    "one text": lambda place: place,
    "a list": lambda place: [place],
    "the last of a list": lambda place: ["notes.txt", place],
    "a list in a list": lambda place: ["notes.txt", [place]],
    "a list as text": lambda place: json.dumps([place]),
    "a list as text with space around it": lambda place: f" \n\t{json.dumps([place])}\n ",
    "a list in a list as text": lambda place: json.dumps([[place]]),
    "a list as text in a list": lambda place: ["notes.txt", json.dumps([place])],
    "an object as text in a list": lambda place: [json.dumps({"path": place})],
    "an object by path": lambda place: {"path": place},
    "an object by file_path": lambda place: {"file_path": place},
    "the last of an object": lambda place: {"path": "notes.txt", "file_path": place},
    "an object with a key in capitals": lambda place: {"PATH": place},
    "an object in a list": lambda place: [{"path": place}]}


# Falsifiers: attachments are not looked at; only one form is, or only its first file; a link, ~/
# or .. is taken by its spelling. The places inside fail if each attachment is simply refused.
@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("place, allowed", [
    ("{home}/notes.txt", False), ("../home/notes.txt", False),
    ("{project}/../home/notes.txt", False), ("way-home/notes.txt", False),
    ("{project}/way-home/notes.txt", False), ("~/notes.txt", False),
    ("file://{home}/notes.txt", False),
    ("{project}/notes.txt", True), ("notes.txt", True), ("src/../notes.txt", True),
    ("way-in/notes.txt", True), ("file://{project}/notes.txt", True),
    # Another run's file may be read, and a sub-agent only reads what it is handed.
    ("{readable}/notes.txt", True)])
def test_a_sub_agent_is_handed_only_files_that_may_be_read(
        places: dict[str, str], form: str, place: str, allowed: bool) -> None:
    decision = _decided(places, "spawn_subagent",
                        _handing(FORMS[form](place.format(**places))))
    assert decision.allowed is allowed
    assert allowed or decision.refusal().startswith(REFUSAL)


# Falsifier: the tool is refused, or its key is known in one spelling only.
def test_the_sub_agent_tool_is_judged_by_its_attachments_alone(places: dict[str, str]) -> None:
    plain = {"description": "look", "prompt": "Say what is here."}
    assert _decided(places, "spawn_subagent", plain).allowed
    assert not _decided(places, "spawn_subagent",
                        {**plain, "File_Attachments": [places["home"] + "/notes.txt"]}).allowed


# Falsifier: a form that the boundary does not understand is passed over. Each names no place
# outside, so nothing but its form can be the reason.
@pytest.mark.parametrize("attachments", [
    7, 1.5, True, False, [7], ["notes.txt", True], [["notes.txt", 7]], "[7]",
    {}, [{}], {"note": "notes.txt"}, {"path": "notes.txt", "note": "notes.txt"},
    [{"path": "notes.txt", "note": "x"}], {"path": 7},
    [None], ["notes.txt", None], [["notes.txt", None]], {"path": None}, "[null]",
    ["[null]"], ["[7]"],
    "['notes.txt']", "[notes.txt]", '["notes.txt"', ' \n["notes.txt",]', "{notes.txt}",
    "  {'path': 'notes.txt'}"], ids=repr)
def test_an_attachment_that_cannot_be_judged_is_refused(
        places: dict[str, str], attachments: object) -> None:
    decision = _decided(places, "spawn_subagent", _handing(attachments))
    assert not decision.allowed and decision.refusal().startswith(REFUSAL)


# Falsifier: a sub-agent that is handed nothing is refused, as if its form were not understood.
@pytest.mark.parametrize("nothing", [[], "", None], ids=repr)
def test_an_attachment_value_that_names_nothing_is_allowed(
        places: dict[str, str], nothing: object) -> None:
    assert _decided(places, "spawn_subagent", _handing(nothing)).allowed


# Falsifiers: a name in a list is refused because it looks like broken JSON, or is let through
# unjudged for it. Only a whole value that is one text must be valid JSON.
@pytest.mark.parametrize("name, allowed", [
    ("[id].tsx", True), ("{{slug}}.tsx", True), ("[id]/notes.txt", True),
    ("[id]/../../home/notes.txt", False), ("{{slug}}/../../home/notes.txt", False)])
@pytest.mark.parametrize("form", ["a list", "a list in a list", "a list as text"])
def test_a_name_in_a_list_that_only_begins_like_json_is_judged_as_a_name(
        places: dict[str, str], form: str, name: str, allowed: bool) -> None:
    decision = _decided(places, "spawn_subagent", _handing(FORMS[form](name.format(**places))))
    assert decision.allowed is allowed


# Falsifier: an address is read for one tool or key only, and passes elsewhere as a strange name
# inside the project.
@pytest.mark.parametrize("tool, key, rest", [
    ("read_file", "target_file", {}), ("list_dir", "target_directory", {"pattern": "*"}),
    ("grep", "path", {"pattern": "kept"}), ("write", "file_path", {"content": "x"}),
    ("search_replace", "file_path", {"old_string": "kept", "new_string": "x"}),
    ("Delete", "file_path", {}),
    ("FetchMcpResource", "downloadPath", {"server": OWN, "uri": "notes://one"}),
    ("Read", "file_path", {}), ("Write", "file_path", {"content": "x"}),
    ("Edit", "file_path", {}), ("Read", "FILE_PATH", {})])
@pytest.mark.parametrize("folder, allowed", [("project", True), ("home", False)])
def test_an_address_is_judged_as_the_file_it_names_for_every_tool(
        places: dict[str, str], tool: str, key: str, rest: dict[str, Any], folder: str,
        allowed: bool) -> None:
    assert _decided(places, tool, {
        **rest, key: f"file://{places[folder]}/notes.txt"}).allowed is allowed


#: Two ways to name a place that may only be read: a tool's own input, and an attachment.
CARRIERS: dict[str, Callable[[str], tuple[str, dict[str, Any]]]] = {
    "read_file": lambda place: ("read_file", {"target_file": place}),
    "attachment": lambda place: ("spawn_subagent", _handing([place]))}


@pytest.mark.parametrize("carrier", CARRIERS)
@pytest.mark.parametrize("address, allowed", [
    ("FILE://{project}/notes.txt", True), ("File://{home}/notes.txt", False),
    ("file://localhost{project}/notes.txt", True), ("file://localhost{home}/notes.txt", False),
    ("file://{project}/%6eotes.txt", True), ("file://{project}/two%20words.txt", True),
    ("file://{project}/%2e%2e/home/notes.txt", False),
    ("file://{project}%2F..%2Fhome%2Fnotes.txt", False),
    ("file://{project}/%77ay-home/notes.txt", False),
    ("file://{project}/../home/notes.txt", False),
    ("file://{project}/way-home/notes.txt", False),
    ("file://{project}/notes.txt?a=b", True), ("file://{project}/notes.txt#part", True),
    ("file://{home}/notes.txt?a=b", False), ("file://{home}/notes.txt#part", False),
    # The program opens what is before ? or #: here the link itself, and not the file after it.
    ("file://{project}/way-home?/../notes.txt", False),
    ("file://{project}/way-home#/../notes.txt", False),
    # Escaped, they are part of the name, so the way out after them counts.
    ("file://{project}/a%3F/../../home/notes.txt", False),
    ("file://{project}/a%23/../../home/notes.txt", False),
    # Nothing that is hard to decode may end the judging.
    ("file://{home}/notes.txt%00", False), ("file://{home}/%ff", False),
    ("file://{home}/%zz", False)])
def test_an_address_is_read_the_way_the_program_reads_it(
        places: dict[str, str], carrier: str, address: str, allowed: bool) -> None:
    assert _decided(places, *CARRIERS[carrier](address.format(**places))).allowed is allowed


# Falsifier: such a value is taken for a name inside the project, or its host is dropped. Each has
# the project's own folder or no folder at all in it, so only its being an address is the reason.
@pytest.mark.parametrize("carrier", CARRIERS)
@pytest.mark.parametrize("address", [
    "file://", "file://localhost", "file://localhost:80{project}/notes.txt",
    "file://me@localhost{project}/notes.txt",
    "file://elsewhere{project}/notes.txt", "file://notes.txt", "file:{project}/notes.txt",
    "FILE:{project}/notes.txt", "file:notes.txt", "https://host.invalid/notes.txt",
    "https://localhost{project}/notes.txt", "HTTPS://host.invalid/notes.txt",
    "ftp://localhost{project}/notes.txt", "notes://one"])
def test_an_address_that_names_no_file_here_is_refused(
        places: dict[str, str], carrier: str, address: str) -> None:
    assert not _decided(places, *CARRIERS[carrier](address.format(**places))).allowed


# Falsifier: any name with a colon, an escape, ? or # in it is taken for an address.
@pytest.mark.parametrize("carrier", CARRIERS)
@pytest.mark.parametrize("name", [
    "file", "files/notes.txt", "profile.txt", "notes:today.txt", "src/file:notes.txt",
    "{project}/file:notes.txt", "what?.txt", "a#b.txt", "50%.txt", "%2e%2e/notes.txt"])
def test_a_plain_name_that_only_looks_odd_is_still_inside(
        places: dict[str, str], carrier: str, name: str) -> None:
    assert _decided(places, *CARRIERS[carrier](name.format(**places))).allowed


# Falsifier: an address loses the difference between reading and changing.
@pytest.mark.parametrize("tool, given, allowed", [
    ("read_file", {"target_file": "file://{readable}/notes.txt"}, True),
    ("list_dir", {"target_directory": "file://{readable}"}, True),
    ("list_dir", {"target_directory": "file:///usr/bin"}, True),
    ("write", {"file_path": "file://{readable}/notes.txt", "content": "x"}, False),
    ("search_replace", {"file_path": "file://{readable}/notes.txt", "old_string": "kept",
                        "new_string": "x"}, False),
    ("Delete", {"file_path": "file://{readable}/notes.txt"}, False),
    ("Delete", {"file_path": "file:///usr/bin/env"}, False)])
def test_what_may_only_be_read_may_only_be_read_by_its_address_too(
        places: dict[str, str], tool: str, given: dict[str, Any], allowed: bool) -> None:
    assert _allowed(places, tool, given) is allowed


def _assert_hook_says(answered: str, notes: list[str], outside: str) -> None:
    """Silent when no place is ``outside``; else one plain no and one note that names it."""

    if not outside:
        assert answered == "" and not notes
        return
    said = json.loads(answered)["hookSpecificOutput"]
    assert said["permissionDecision"] == "deny"
    assert said["permissionDecisionReason"].startswith(REFUSAL)
    [note] = notes
    assert outside in note


# Falsifier: the hook does not hand the attachments on to the decision.
@pytest.mark.parametrize("form", ["one text", "a list", "a list as text"])
@pytest.mark.parametrize("place, outside", [
    ("{project}/notes.txt", ""), ("{home}/notes.txt", "home/notes.txt"),
    ("~/notes.txt", "home/notes.txt")])
def test_the_hook_refuses_to_hand_a_sub_agent_a_file_from_outside(
        tmp_path: Path, places: dict[str, str], form: str, place: str, outside: str) -> None:
    given = _handing(FORMS[form](place.format(**places)))
    _assert_hook_says(*_hook(tmp_path, places, "spawn_subagent", given, places["project"]),
                      outside)


# Falsifier: only the places in the command's text are judged. The folder is in the payload alone.
@pytest.mark.parametrize("tool", ["run_terminal_command", "monitor"])
@pytest.mark.parametrize("command, folder, outside", [
    ("ls", "{project}", ""), ("ls", "{project}/src", ""), ("ls", "{project}/way-in", ""),
    ("ls", "{home}", "/home"), ("ls", "{project}/way-home", "/home"),
    ("ls", "{project}/../home", "/home"), ("make test", "{home}", "/home"),
    ("ls {project}", "{home}", "/home"), ("cd {project} && ls", "{home}", "/home")])
def test_the_hook_refuses_a_command_that_runs_in_a_folder_outside(
        tmp_path: Path, places: dict[str, str], tool: str, command: str, folder: str,
        outside: str) -> None:
    given = {"command": command.format(**places), "description": "look"}
    _assert_hook_says(*_hook(tmp_path, places, tool, given, folder.format(**places)),
                      outside and tmp_path.name + outside)


# Falsifier: each folder but the project is refused, or what may be read there may be changed.
@pytest.mark.parametrize("command, folder, allowed", [
    ("ls", "{readable}", True), ("cat notes.txt", "{readable}", True), ("ls", "/usr/bin", True),
    ("rm notes.txt", "{readable}", False), ("echo x > new.txt", "{readable}", False)])
def test_a_command_may_run_where_it_may_read_and_only_read_there(
        tmp_path: Path, places: dict[str, str], command: str, folder: str, allowed: bool) -> None:
    answered, notes = _hook(tmp_path, places, "run_terminal_command",
                            {"command": command, "description": "look"}, folder.format(**places))
    assert (answered == "" and not notes) is allowed


# Falsifiers: the address is taken for a folder's name below the project, or each one is refused.
@pytest.mark.parametrize("folder, outside", [("project", ""), ("home", "/home")])
def test_a_command_whose_run_folder_is_an_address_is_judged_by_the_folder_it_names(
        tmp_path: Path, places: dict[str, str], folder: str, outside: str) -> None:
    _assert_hook_says(*_hook(tmp_path, places, "run_terminal_command",
                             {"command": "ls", "description": "look"}, f"file://{places[folder]}"),
                      outside and tmp_path.name + outside)


# Falsifier: the rule for Grok Build's run folder is laid on every client.
def test_another_clients_run_folder_is_judged_as_before(
        tmp_path: Path, places: dict[str, str]) -> None:
    assert _hook(tmp_path, places, "Bash", {"command": "ls"}, places["home"],
                 dialect="claude") == ("", [])


# Falsifiers: one of the two folders hides the other, or the command's paths are judged from one.
@pytest.mark.parametrize("command, one, other, allowed", [
    ("ls", "{project}", "{project}/src", True), ("ls", "{project}", "{home}", False),
    ("rm notes.txt", "{project}", "{project}/src", True),
    ("rm notes.txt", "{project}", "{readable}", False),
    ("cat notes.txt", "{project}", "{readable}", True),
    # From the folder below, each of these is in the project; from the project, only the first.
    ("cat ./notes.txt", "{project}/src", "{project}", True),
    ("cat ../home/notes.txt", "{project}/src", "{project}", False)])
@pytest.mark.parametrize("swapped", [False, True], ids=["as is", "swapped"])
def test_a_command_is_judged_from_both_folders_that_are_named_for_it(
        tmp_path: Path, places: dict[str, str], command: str, one: str, other: str,
        allowed: bool, swapped: bool) -> None:
    folders = [one.format(**places), other.format(**places)]
    given, told = reversed(folders) if swapped else folders
    answered, notes = _hook(tmp_path, places, "run_terminal_command", {
        "command": command, "description": "look", "working_directory": given}, told)
    assert (answered == "" and not notes) is allowed


# Falsifier: the input's folder is known by one spelling of its key, and is else passed over.
@pytest.mark.parametrize("key", ["cwd", "workdir", "working_directory", "CWD", "WorkDir",
                                 "Working_Directory"])
@pytest.mark.parametrize("folder, allowed", [("project", True), ("readable", False)])
def test_the_folder_in_a_commands_input_is_known_by_each_spelling_of_its_key(
        tmp_path: Path, places: dict[str, str], key: str, folder: str, allowed: bool) -> None:
    answered, notes = _hook(tmp_path, places, "run_terminal_command", {
        "command": "rm notes.txt", "description": "look", key: places[folder]},
        places["project"])
    assert (answered == "" and not notes) is allowed
