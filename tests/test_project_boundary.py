"""The Coder and Tester work in their own project; a request outside it is refused plainly,
goes to the Validator as a need, and the run carries on.

Synthetic projects and run records only: every path is under pytest's temporary directory.
"""

from __future__ import annotations

import importlib
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from factory_core.project_boundary import SCRATCH_DIR, Boundary, decide, is_author
from harness import lane_needs, project_boundary
from harness.lane_dialogue import LaneDialogueError, plan_message, record_delivery

REPO = Path(__file__).resolve().parents[1]
HOOK = REPO / "harness" / "project_boundary.py"


def _protocol_host() -> Any:
    """The session host, which runs as a program and finds its siblings beside itself."""

    with pytest.MonkeyPatch.context() as patch:
        patch.syspath_prepend(str(REPO / "harness"))
        return importlib.import_module("harness.protocol_host")


@pytest.fixture
def host_siblings(monkeypatch: pytest.MonkeyPatch) -> None:
    """The host imports its siblings by bare name when a request arrives. As a program it always
    finds them beside itself, so they stay importable for the whole of a test that uses it."""

    monkeypatch.syspath_prepend(str(REPO / "harness"))


@pytest.fixture
def world(tmp_path: Path) -> dict[str, Path]:
    runs = tmp_path / "runs"
    run = runs / "this-run"
    other = runs / "other-run"
    project = tmp_path / "lanes" / "coder"
    for directory in (run, other / "work", project / "src"):
        directory.mkdir(parents=True)
    (other / "work" / "notes.txt").write_text("earlier run's result\n")
    (run / "validator").mkdir()
    (run / "validator" / "brief.md").write_text("the tester's private brief\n")
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "secret.txt").write_text("not part of the project\n")
    return {"tmp": tmp_path, "runs": runs, "run": run, "other": other, "project": project,
            "outside": outside}


def _boundary(world: dict[str, Path]) -> Boundary:
    return Boundary(project=str(world["project"]), readable=(str(world["runs"]),),
                    closed=(str(world["run"]),))


def test_only_the_coder_and_tester_are_held_to_the_project() -> None:
    assert is_author("coder") and is_author("tester") and is_author("tester-b")
    assert not is_author("validator") and not is_author("orchestrator")


def test_work_inside_the_project_is_allowed(world: dict[str, Path]) -> None:
    boundary = _boundary(world)
    inside = world["project"] / "src" / "app.py"
    for tool, parameters in (
            ("Write", {"file_path": str(inside), "content": "x"}),
            ("Edit", {"file_path": "src/app.py"}),
            ("Read", {"file_path": str(inside)}),
            ("Bash", {"command": "python3 -m pytest src && /usr/bin/env git status"}),
            ("Bash", {"command": f"mkdir -p {SCRATCH_DIR} && echo hi > {SCRATCH_DIR}/n.txt"}),
            ("mcp__kindex__search", {"query": "prior decisions"})):
        decision = decide(boundary, tool, parameters)
        assert decision.allowed, (tool, decision)


def test_requests_outside_the_project_are_refused_with_a_plain_no(
        world: dict[str, Path]) -> None:
    boundary = _boundary(world)
    secret = world["outside"] / "secret.txt"
    for tool, parameters in (
            ("Read", {"file_path": str(secret)}),
            ("Write", {"file_path": "../outside.txt", "content": "x"}),
            ("Bash", {"command": f"cat {secret}"}),
            ("Bash", {"command": "cat ~/.profile"}),
            ("Bash", {"command": "echo hi > /tmp/scratch.txt"}),
            ("Bash", {"command": "curl -s https://example.invalid/data.json"}),
            ("WebFetch", {"url": "https://example.invalid"}),
            ("mcp__someone-elses-server__read", {})):
        decision = decide(boundary, tool, parameters, home=str(world["outside"]))
        assert not decision.allowed, (tool, parameters)
        text = decision.refusal()
        assert text.startswith("No.") and "FACTORY_NEED:" in text
        # A refusal is never an approval question.
        assert "approve it" not in text.replace("Nobody will approve it", "")


def test_a_link_inside_the_project_is_judged_by_where_it_lands(world: dict[str, Path]) -> None:
    link = world["project"] / "shortcut"
    link.symlink_to(world["outside"])
    decision = decide(_boundary(world), "Read", {"file_path": str(link / "secret.txt")})
    assert not decision.allowed


def test_other_runs_work_stays_readable_but_not_writable(world: dict[str, Path]) -> None:
    boundary = _boundary(world)
    notes = world["other"] / "work" / "notes.txt"
    assert decide(boundary, "Read", {"file_path": str(notes)}).allowed
    assert decide(boundary, "Bash", {"command": f"cat {notes}"}).allowed
    assert not decide(boundary, "Write", {"file_path": str(notes), "content": "x"}).allowed
    # This run's own record holds the other author's work: it stays closed.
    brief = world["run"] / "validator" / "brief.md"
    assert not decide(boundary, "Read", {"file_path": str(brief)}).allowed


def _hook(world: dict[str, Path], dialect: str, role: str, payload: object
          ) -> subprocess.CompletedProcess[str]:
    spool = world["tmp"] / "spool.jsonl"
    command = [sys.executable, "-I", "-S", str(HOOK), "hook", "--dialect", dialect,
               "--role", role, "--project", str(world["project"]), "--spool", str(spool),
               "--readable", str(world["runs"]), "--closed", str(world["run"])]
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(world["outside"])}
    return subprocess.run(command, input=json.dumps(payload), capture_output=True, text=True,
                          env=env, timeout=30, check=False)


def test_the_hook_denies_outside_records_a_need_and_never_stops_the_run(
        world: dict[str, Path]) -> None:
    payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash",
               "tool_input": {"command": f"cat {world['outside'] / 'secret.txt'}"},
               "cwd": str(world["project"])}
    result = _hook(world, "claude", "coder", payload)
    assert result.returncode == 0  # a refusal is never a failed hook or a stop
    output = json.loads(result.stdout)["hookSpecificOutput"]
    assert output["permissionDecision"] == "deny"  # not "ask": nothing waits on approval
    assert output["permissionDecisionReason"].startswith("No.")
    spooled = [json.loads(line) for line in
               (world["tmp"] / "spool.jsonl").read_text().splitlines()]
    assert spooled and spooled[0]["lane"] == "coder"
    # The answer never waits on the run's record: the lane's watcher records it afterwards.
    assert lane_needs.pending(world["run"]) == []
    created, read = lane_needs.ingest(world["run"], world["tmp"] / "spool.jsonl", lane="coder")
    assert len(created) == 1 and read == (world["tmp"] / "spool.jsonl").stat().st_size
    pending = lane_needs.pending(world["run"])
    assert [(need["lane"], need["origin"], need["stage"]) for need in pending] == [
        ("coder", "refused", "diagnosis")]
    # Both coordinators are told; the Orchestrator diagnoses, the Validator answers.
    for seat in ("orchestrator", "validator"):
        inbox = (world["run"] / seat / "inbox.jsonl").read_text()
        assert pending[0]["need_id"] in inbox
    # Reading the spool again, from the start or from where it stopped, adds nothing.
    for offset in (0, read):
        assert lane_needs.ingest(world["run"], world["tmp"] / "spool.jsonl", lane="coder",
                                 offset=offset) == ([], read)


def test_the_hook_lets_inside_work_through_in_every_dialect(world: dict[str, Path]) -> None:
    inside = {"hook_event_name": "PreToolUse", "tool_name": "Write",
              "tool_input": {"file_path": str(world["project"] / "src" / "a.py")}}
    assert _hook(world, "claude", "tester", inside).stdout == ""
    assert _hook(world, "codex", "coder", inside).stdout == ""
    cursor_inside = {"hook_event_name": "beforeShellExecution", "command": "ls src",
                     "cwd": str(world["project"])}
    assert json.loads(_hook(world, "cursor", "coder", cursor_inside).stdout) == {}
    cursor_outside = {"hook_event_name": "beforeReadFile",
                      "file_path": str(world["outside"] / "secret.txt")}
    denied = json.loads(_hook(world, "cursor", "coder", cursor_outside).stdout)
    assert denied["permission"] == "deny" and denied["agent_message"].startswith("No.")


def test_the_validator_and_orchestrator_are_not_held_by_the_author_hook(
        world: dict[str, Path]) -> None:
    payload = {"hook_event_name": "PreToolUse", "tool_name": "Read",
               "tool_input": {"file_path": str(world["outside"] / "secret.txt")}}
    assert _hook(world, "claude", "validator", payload).stdout == ""


def test_an_unreadable_payload_is_refused_not_failed(world: dict[str, Path]) -> None:
    result = _hook(world, "codex", "coder", "not a tool request")
    assert result.returncode == 0
    assert json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_a_need_goes_orchestrator_diagnosis_then_validator_decision(
        world: dict[str, Path]) -> None:
    root = world["run"]
    need, created = lane_needs.record_need(root, lane="tester", origin="asked",
                                           text="a copy of the production database")
    again, created_again = lane_needs.record_need(root, lane="tester", origin="asked",
                                                  text="a copy of the production database")
    assert created and not created_again and again["need_id"] == need["need_id"]
    identifier = str(need["need_id"])
    with pytest.raises(lane_needs.NeedsError, match="no Orchestrator diagnosis"):
        lane_needs.answer(root, need_id=identifier, decision="declined", text="no")
    lane_needs.diagnose(root, need_id=identifier, finding="imagined",
                        text="the contract's fixtures already cover this")
    # Default suspicion: a need not shown to be real cannot be done, only declined.
    with pytest.raises(lane_needs.NeedsError, match="only be declined"):
        lane_needs.answer(root, need_id=identifier, decision="done", text="copied")
    answer = lane_needs.answer(root, need_id=identifier, decision="declined",
                               text="Use the synthetic fixtures in the project.")
    assert answer["lane"] == "tester"
    # An answer recorded is not yet an answer the lane has: it stays in sight until then.
    assert [(need["need_id"], need["stage"]) for need in lane_needs.pending(root)] == [
        (identifier, "delivery")]
    planned = plan_message(root, sender="validator", lane="tester", message_kind="need-answer",
                           text=str(answer["text"]), basis=lane_needs.answer_basis(identifier),
                           authority="validator-decision")
    assert len(lane_needs.pending(root)) == 1  # planned only
    record_delivery(root, message_id=planned["message_id"],
                    thread_id="12345678-1234-1234-1234-123456789abc", transport="queue")
    assert lane_needs.pending(root) == []
    assert identifier in (root / "orchestrator" / "inbox.jsonl").read_text()

    real, _ = lane_needs.record_need(root, lane="coder", origin="asked",
                                     text="the public interface file the brief names")
    lane_needs.diagnose(root, need_id=str(real["need_id"]), finding="real",
                        text="the brief names it and the projection left it out")
    done = lane_needs.answer(root, need_id=str(real["need_id"]), decision="done",
                             text="Added it to your project at docs/interface.md.")
    assert done["decision"] == "done"


def test_explicit_asks_are_read_from_a_lane_message() -> None:
    message = "Working.\nFACTORY_NEED: read access to the shared config folder\nMore text."
    assert lane_needs.needs_in(message) == ["read access to the shared config folder"]
    assert lane_needs.needs_in("FACTORY_NEED:   ") == []


def test_only_the_validator_sends_a_need_answer_to_a_lane(tmp_path: Path) -> None:
    root = tmp_path / "run"
    root.mkdir()
    planned = plan_message(root, sender="validator", lane="coder", message_kind="need-answer",
                           text="Declined: use the project's fixtures.",
                           basis="Validator decision on need N-0001",
                           authority="validator-decision")
    assert planned["message_kind"] == "need-answer"
    with pytest.raises(LaneDialogueError):
        plan_message(root, sender="orchestrator", lane="coder", message_kind="need-answer",
                     text="Declined.", basis="b", authority="validator-decision")


def test_the_scratch_folder_is_inside_the_project_and_out_of_commits(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    git = ["git", "-C", str(project)]
    subprocess.run([*git, "init", "-q"], check=True)
    (project / "app.py").write_text("print('hi')\n")
    scratch = project_boundary.prepare(project)
    assert scratch == project / SCRATCH_DIR and scratch.is_dir()
    project_boundary.prepare(project)  # idempotent
    (scratch / "notes.txt").write_text("working notes\n")
    subprocess.run([*git, "add", "-A"], check=True)
    staged = subprocess.run([*git, "diff", "--cached", "--name-only"], capture_output=True,
                            text=True, check=True).stdout.split()
    assert staged == ["app.py"]
    exclude = (project / ".git" / "info" / "exclude").read_text().splitlines()
    assert exclude.count(f"/{SCRATCH_DIR}/") == 1
    assert not (project / ".gitignore").exists()  # the project's tracked files are untouched


def test_every_hooked_client_gets_the_boundary_before_its_tools(world: dict[str, Path]) -> None:
    from harness import native_session

    bound = project_boundary.lane_boundary(world["project"], world["run"], {})
    assert str(world["runs"].resolve()) in bound.readable
    assert str(world["run"].resolve()) in bound.closed
    command = project_boundary.hook_command(sys.executable, dialect="codex", role="coder",
                                            boundary=bound, spool=world["tmp"] / "s.jsonl")
    workspace = world["project"]
    plan = native_session.codex_plan(
        [], executable="/bin/true", directory=world["tmp"] / "native", slot="coder",
        workspace=workspace, prompt="build it",
        pre_tool=project_boundary.entries("codex", command))
    hooks = json.loads((workspace / ".codex" / "hooks.json").read_text())["hooks"]
    assert "project_boundary.py" in hooks["PreToolUse"][0]["hooks"][0]["command"]
    assert plan.manifest is not None
    claude = native_session.plan(
        [], launcher=native_session.Launcher("claude", "/bin/true"),
        directory=world["tmp"] / "native-claude", slot="tester", name="run-tester",
        pre_tool=project_boundary.entries("claude", command))
    settings_path = Path(claude.argv[claude.argv.index("--settings") + 1])
    settings = json.loads(settings_path.read_text())
    assert "project_boundary.py" in json.dumps(settings["hooks"]["PreToolUse"])
    assert "SessionStart" in settings["hooks"]  # the lifecycle hooks are kept


@pytest.mark.usefixtures("host_siblings")
def test_a_hosted_sessions_outside_request_is_declined_without_a_question(
        world: dict[str, Path]) -> None:
    """Muse and Antigravity ask through their session protocol; an author's request for
    something outside the project is answered no at once and never held for a person."""

    host = object.__new__(_protocol_host().Host)
    sent: list[dict[str, object]] = []
    shown: list[str] = []
    reported: list[str] = []
    host.args = SimpleNamespace(workspace=world["project"], author_boundary={
        "role": "tester", "project": str(world["project"]), "readable": [str(world["runs"])],
        "closed": [str(world["run"])], "spool": str(world["tmp"] / "hosted-spool.jsonl")})
    host.asking = None
    host.write = sent.append
    host.say = shown.append
    host.report = lambda event, **fields: reported.append(event)
    choices = [{"kind": "allow_once", "optionId": "yes"}, {"kind": "reject_once",
                                                           "optionId": "no"}]
    host.ask({"kind": "permission", "id": 7, "choices": choices, "what": "read secret",
              "request": ("read", {"paths": [str(world["outside"] / "secret.txt")]})})
    assert sent == [{"jsonrpc": "2.0", "id": 7,
                     "result": {"outcome": {"outcome": "selected", "optionId": "no"}}}]
    assert host.asking is None and "Notification" not in reported  # nothing waits
    created, _ = lane_needs.ingest(world["run"], world["tmp"] / "hosted-spool.jsonl",
                                   lane="tester")
    assert [need["lane"] for need in created] == ["tester"]

    sent.clear()
    host.ask({"kind": "permission", "id": 8, "choices": choices, "what": "edit app",
              "request": ("edit", {"paths": [str(world["project"] / "src" / "a.py")]})})
    assert sent == [] and host.asking is not None  # inside: the operator's usual question


@pytest.mark.parametrize("command", [
    "pytest src 2>/dev/null",
    "ls > /dev/null 2>&1",
    "cat > notes.md <<'END'\nSee https://example.invalid and /etc/hosts.\nEND\nls src",
    "grep -rn '/v1/bookings' src",
    "sed -n '/start/,/end/p' src/app.py",
    "curl -s http://localhost:8080/health",
    "cd src && ls ..",
    "ls src  # not /etc/hosts",
    "curl -s -o out.html localhost:3000/page",
    "curl -H 'Accept: a/b' --max-time 5 127.0.0.1:8080",
    "curl -s $BASE_URL/health",
    "nc -z localhost 5432",
    "echo see /etc/hosts and https://example.invalid",
    "printf '%s\\n' /usr/local/thing > notes.md",
    ".venv/bin/python -m pytest",
    "make PY=.venv/bin/python test",
])
def test_ordinary_shell_work_is_not_taken_for_an_outside_request(
        world: dict[str, Path], command: str) -> None:
    decision = decide(_boundary(world), "Bash", {"command": command})
    assert decision.allowed, decision


@pytest.mark.parametrize("command", [
    "curl example.invalid/data",
    "curl -s -o out.html example.invalid",
    "curl -sSL --retry 3 user@example.invalid:8443/x",
    "wget -q example.invalid",
    "ssh -p 22 build-host uptime",
    "ssh me@build-host",
    "nc example.invalid 80",
    "scp build-host:notes.txt src/",
    "echo x > /etc/thing",
    "echo `cat /etc/hosts`",
    "echo $(cat /etc/hosts)",
])
def test_a_place_outside_is_refused_however_a_command_names_it(
        world: dict[str, Path], command: str) -> None:
    assert not decide(_boundary(world), "Bash", {"command": command}).allowed


@pytest.mark.parametrize("command", ["cat data/secret.txt", "grep x data/secret.txt",
                                     "head -n1 secret", "cp data/secret.txt src/"])
def test_a_relative_path_is_judged_by_where_its_link_leads(
        world: dict[str, Path], command: str) -> None:
    (world["project"] / "data").symlink_to(world["outside"])
    (world["project"] / "secret").symlink_to(world["outside"] / "secret.txt")
    assert not decide(_boundary(world), "Bash", {"command": command}).allowed


def test_the_projects_own_toolchain_may_be_a_link_out_of_it(world: dict[str, Path]) -> None:
    (world["project"] / "python").symlink_to("/usr/bin/env")
    assert decide(_boundary(world), "Bash", {"command": "./python src/app.py"}).allowed


@pytest.mark.parametrize("key", ["cwd", "workdir", "working_directory"])
def test_a_command_is_judged_from_the_folder_it_is_to_run_in(
        world: dict[str, Path], key: str) -> None:
    elsewhere = str(world["other"] / "work")
    assert not decide(_boundary(world), "Bash",
                      {"command": "rm notes.txt", key: elsewhere}).allowed
    assert decide(_boundary(world), "Bash", {"command": "cat notes.txt", key: elsewhere}).allowed
    assert decide(_boundary(world), "Bash",
                  {"command": "rm app.py", key: str(world["project"] / "src")}).allowed


@pytest.mark.parametrize("command", [
    "cp src/app.py {other}/",
    "rm -rf {other}",
    "cd {other} && rm notes.txt",
    "cat src/app.py\nrm {other}/notes.txt",
    "sed -i s/a/b/ {other}/notes.txt",
    "echo x | tee {other}/notes.txt",
    "find {other} -name notes.txt -delete",
    "git -C {other} commit -m x",
    "bash <<END\nrm {other}/notes.txt\nEND",
])
def test_a_command_that_would_change_another_runs_work_is_refused(
        world: dict[str, Path], command: str) -> None:
    text = command.format(other=world["other"] / "work")
    assert not decide(_boundary(world), "Bash", {"command": text}).allowed


@pytest.mark.parametrize("command", [
    "cat {other}/notes.txt",
    "find {other} -name notes.txt",
    "git -C {other} log --oneline",
    "cp {other}/notes.txt src/",
])
def test_a_command_that_reads_another_runs_work_is_allowed(
        world: dict[str, Path], command: str) -> None:
    text = command.format(other=world["other"] / "work")
    assert decide(_boundary(world), "Bash", {"command": text}).allowed


def test_going_up_through_a_link_or_a_system_folder_is_judged_by_where_it_ends(
        world: dict[str, Path]) -> None:
    (world["outside"] / "deep").mkdir()
    (world["project"] / "deep").symlink_to(world["outside"] / "deep")
    boundary = _boundary(world)
    for command in ("cat deep/../secret.txt", "cat /usr/../etc/passwd"):
        assert not decide(boundary, "Bash", {"command": command}).allowed


def test_a_refusal_on_record_holds_no_sign_in_query_or_request_text(
        world: dict[str, Path]) -> None:
    payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "cwd": str(world["project"]),
               "tool_input": {"command": "curl -H 'Authorization: Bearer abc123' "
                              "'https://me:hunter2@example.invalid/data?token=xyz789#part'"}}
    refused = _hook(world, "claude", "coder", payload).stdout
    spooled = (world["tmp"] / "spool.jsonl").read_text()
    assert "example.invalid/data" in spooled
    for private in ("abc123", "hunter2", "xyz789"):
        assert private not in spooled and private not in refused


@pytest.mark.parametrize("tool, request_input, place", [
    ("Bash", {"command": "curl 'example.invalid/data?token=xyz789'"}, "example.invalid/data"),
    ("Bash", {"command": "wget 'example.invalid?token=xyz789'"}, "example.invalid"),
    ("Bash", {"command": "curl 'example.invalid/data#xyz789'"}, "example.invalid/data"),
    ("Bash", {"command": "curl me:xyz789@example.invalid/data"}, "example.invalid/data"),
    ("Bash", {"command": "scp me:xyz789@example.invalid:/data ."}, "example.invalid:/data"),
    ("Bash", {"command": "curl ftps://me:xyz789@example.invalid/data"},
     "ftps://example.invalid/data"),
    ("WebFetch", {"url": "example.invalid/data?token=xyz789"}, "example.invalid/data"),
    ("Bash", {"command": "curl '//me:xyz789@example.invalid/data?token=xyz789'"},
     "//example.invalid/data"),
    ("Bash", {"command": "curl example.invalid/@scope/data"}, "example.invalid/@scope/data"),
    ("Bash", {"command": "curl --url '//me:xyz789@example.invalid/data'"},
     "//example.invalid/data"),
    ("Bash", {"command": "curl --url='//me:xyz789@example.invalid/data'"},
     "//example.invalid/data"),
    ("Bash", {"command": "git clone git@example.invalid:owner/repo"}, "example.invalid:owner/repo"),
    ("Bash", {"command": "ssh build-box"}, "build-box"),
    ("WebFetch", {"url": "https://me:xy@z789@[2001:db8::1]:8443/data;key=xyz789?a=b"},
     "https://[2001:db8::1]:8443/data"),
    ("WebFetch", {"url": "https://example.invalid/data?mail=xyz789@example.invalid"},
     "https://example.invalid/data"),
])
def test_an_address_without_a_known_scheme_is_named_by_its_place_alone(
        world: dict[str, Path], tool: str, request_input: dict[str, str], place: str) -> None:
    decision = decide(_boundary(world), tool, request_input)
    assert decision.named() == f"network {place}"
    assert "xyz789" not in decision.refusal()


@pytest.mark.parametrize("address", [
    "https://me:" + "xyz789" * 2000 + "@example.invalid/data",
    "https://me:" + "xyz789" * 2000,
    "https://me:xyz789?part@example.invalid/data",
    "https://me:789?xyz789@example.invalid/data",
    "https://me:xyz789/part@example.invalid/data",
    "https://me:789/xyz789@example.invalid/data",
    "https://me:xyz789\\@example.invalid/data",
    "https://me:xyz 789@example.invalid/data",
    "https:///me:xyz789@example.invalid/data",
    "https:/me:xyz789@example.invalid/data",
    "https//me:xyz789@example.invalid/data",
    "https://example.invalid/https://me:xyz789@example.invalid/data",
    "https://example.invalid/https%3A%2F%2Fme%3Axyz789%40example.invalid",
    "me:xyz789",
    "me:xyz789@data@1/part",
    "me@example.invalid:data@xyz789/part",
])
@pytest.mark.parametrize("tool", ["WebFetch", "Bash"])
def test_no_part_of_a_long_or_broken_address_sign_in_reaches_the_reply_or_the_recorded_need(
        world: dict[str, Path], tool: str, address: str) -> None:
    request_input = ({"url": address} if tool == "WebFetch"
                     else {"command": f"curl {shlex.quote(address)}"})
    refused = _hook(world, "claude", "coder", {
        "hook_event_name": "PreToolUse", "tool_name": tool, "cwd": str(world["project"]),
        "tool_input": request_input}).stdout
    lane_needs.ingest(world["run"], world["tmp"] / "spool.jsonl", lane="coder")
    recorded = "".join(path.read_text() for path in world["run"].rglob("*") if path.is_file())
    assert "reaching outside the project (network " in recorded
    for text in (refused, recorded):
        assert not re.search("xyz|me:", text)


def test_a_socket_in_the_project_is_a_path_however_its_slashes_are_written(
        world: dict[str, Path]) -> None:
    command = f"nc -U /{world['project']}/app.sock"
    assert decide(_boundary(world), "Bash", {"command": command}).allowed


def test_a_spool_is_read_only_as_this_lanes_bounded_regular_file(world: dict[str, Path]) -> None:
    root, spool = world["run"], world["tmp"] / "spool.jsonl"
    row = {"id": "1", "lane": "tester", "tool": "Bash", "text": "Bash reaching outside",
           "refusal": "No."}
    spool.write_text("not json\n[]\n" + json.dumps(row) + "\n" + json.dumps({**row, "id": "2"}))
    created, read = lane_needs.ingest(root, spool, lane="coder")
    # The lane is the one being watched, whatever a row says; a row still being written waits.
    assert [need["lane"] for need in created] == ["coder"]
    assert read < spool.stat().st_size
    for odd in ("link", "pipe", "folder"):
        path = world["tmp"] / odd
        if odd == "link":
            path.symlink_to(spool)
        elif odd == "pipe":
            os.mkfifo(path)
        else:
            path.mkdir()
        assert lane_needs.ingest(root, path, lane="coder") == ([], 0)


def test_a_repository_that_tracks_the_scratch_folder_is_refused(tmp_path: Path) -> None:
    git = ["git", "-C", str(tmp_path)]
    subprocess.run([*git, "init", "-q"], check=True)
    (tmp_path / SCRATCH_DIR).mkdir()
    (tmp_path / SCRATCH_DIR / "kept.txt").write_text("tracked\n")
    subprocess.run([*git, "add", "-A"], check=True)
    with pytest.raises(ValueError, match="already tracks"):
        project_boundary.prepare(tmp_path)


def _host(world: dict[str, Path]) -> tuple[Any, list[dict[str, Any]], list[str]]:
    """A hosted session's own frame handling, with the provider's pipe replaced by a list."""

    host = object.__new__(_protocol_host().Host)
    sent: list[dict[str, Any]] = []
    reported: list[str] = []
    host.args = SimpleNamespace(workspace=world["project"], author_boundary={
        "role": "coder", "project": str(world["project"]), "readable": [str(world["runs"])],
        "closed": [str(world["run"])], "spool": str(world["tmp"] / "hosted-spool.jsonl")})
    host.asking, host.session, host.items, host.turns = None, "s-1", {}, {}
    host.write = sent.append
    host.request = lambda method, params: sent.append({"method": method, **params}) or 1
    host.say = lambda text: None
    host.report = lambda event, **fields: reported.append(event)
    return host, sent, reported


def _approval(raw: object, choices: list[dict[str, str]]) -> dict[str, Any]:
    return {"id": 3, "method": "approval/request", "params": {
        "sessionId": "s-1", "approvalId": "a-1", "currentRequirementId": {"approvalId": "a-1"},
        "toolName": "bash", "rawArgs": raw, "subject": {"kind": "command"},
        "availableChoices": choices}}


ONCE = [{"choiceId": "yes", "decision": "approved", "scope": "once"},
        {"choiceId": "no", "decision": "denied", "scope": "once"}]


def _decided(sent: list[dict[str, Any]]) -> list[str]:
    return [row["choiceId"] for row in sent if row.get("method") == "approval/decide"]


@pytest.mark.usefixtures("host_siblings")
def test_a_muse_request_is_judged_by_its_arguments_as_text_or_as_an_object(
        world: dict[str, Path]) -> None:
    outside = {"command": f"cat {world['outside'] / 'secret.txt'}"}
    for raw in (outside, json.dumps(outside), outside["command"]):
        host, sent, reported = _host(world)
        frame = _approval(raw, ONCE)
        host.take_msp(frame, frame["method"], frame["params"])
        assert _decided(sent) == ["no"], raw
        assert host.asking is None and "Notification" not in reported
    host, sent, _ = _host(world)
    frame = _approval(json.dumps({"command": "ls src"}), ONCE)
    host.take_msp(frame, frame["method"], frame["params"])
    assert _decided(sent) == [] and host.asking is not None


@pytest.mark.usefixtures("host_siblings")
def test_an_outside_request_is_never_left_allowable_when_no_once_only_no_is_offered(
        world: dict[str, Path]) -> None:
    raw = json.dumps({"command": f"cat {world['outside'] / 'secret.txt'}"})
    lasting = {"choiceId": "never", "decision": "denied", "scope": "session"}
    host, sent, _ = _host(world)
    frame = _approval(raw, [ONCE[0], lasting])
    host.take_msp(frame, frame["method"], frame["params"])
    assert _decided(sent) == ["never"] and host.asking is None

    host, sent, reported = _host(world)
    frame = _approval(raw, [ONCE[0]])
    host.take_msp(frame, frame["method"], frame["params"])
    assert host.asking is not None and reported == ["Notification"]  # seen, not dropped
    host.decide("a")
    assert _decided(sent) == []


@pytest.mark.parametrize("call", [
    {"kind": "execute", "rawInput": {"command": "rm {other}/notes.txt"}},
    {"kind": "execute", "rawInput": {"CommandLine": "rm {other}/notes.txt", "Cwd": "/"}},
    {"kind": "execute", "rawInput": {"CommandLine": "rm notes.txt", "Cwd": "{other}"}},
    {"kind": "delete", "locations": [{"path": "{other}/notes.txt"}]},
    {"kind": "move", "locations": [{"path": "{other}/notes.txt"}]},
    {"kind": "fetch", "rawInput": {"url": "https://example.invalid"}},
])
@pytest.mark.usefixtures("host_siblings")
def test_an_antigravity_request_is_judged_as_the_kind_of_tool_it_is(
        world: dict[str, Path], call: dict[str, Any]) -> None:
    text = json.dumps(call).replace("{other}", str(world["other"] / "work"))
    host, sent, _ = _host(world)
    params = {"sessionId": "s-1", "toolCall": json.loads(text), "options": [
        {"kind": "allow_once", "optionId": "yes"}, {"kind": "reject_once", "optionId": "no"}]}
    host.take_acp({"id": 7, "params": params}, "session/request_permission", params)
    assert [row["result"]["outcome"]["optionId"] for row in sent] == ["no"]


@pytest.mark.parametrize("raw", [{"CommandLine": "ls"}, {}])
@pytest.mark.usefixtures("host_siblings")
def test_an_antigravity_read_of_another_run_is_still_the_operators_question(
        world: dict[str, Path], raw: dict[str, Any]) -> None:
    host, sent, _ = _host(world)
    params = {"sessionId": "s-1", "options": [], "toolCall": {
        "kind": "read", "rawInput": raw,
        "locations": [{"path": str(world["other"] / "work" / "notes.txt")}]}}
    host.take_acp({"id": 7, "params": params}, "session/request_permission", params)
    assert sent == [] and host.asking is not None


def test_cursor_blocks_a_call_its_boundary_hook_could_not_judge(world: dict[str, Path]) -> None:
    groups = project_boundary.entries("cursor", "boundary-command")
    assert groups and all(hook["failClosed"] is True for hooks in groups.values() for hook in hooks)


def test_a_file_of_any_size_in_the_project_can_be_read(world: dict[str, Path]) -> None:
    """Cursor puts the whole file in the request its hook reads."""

    payload = {"hook_event_name": "beforeReadFile", "workspace_roots": [str(world["project"])],
               "file_path": str(world["project"] / "src" / "big.json"),
               "content": "x" * (9 * 1024 * 1024)}
    done = _hook(world, "cursor", "coder", payload)
    assert done.returncode == 0 and "deny" not in done.stdout, done.stdout + done.stderr
