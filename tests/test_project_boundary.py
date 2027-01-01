"""The Coder and Tester work in their own project; a request outside it is refused plainly,
goes to the Validator as a need, and the run carries on.

Synthetic projects and run records only: every path is under pytest's temporary directory.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from factory_core.project_boundary import SCRATCH_DIR, Boundary, decide, is_author
from harness import lane_needs, project_boundary
from harness.lane_dialogue import LaneDialogueError, plan_message

REPO = Path(__file__).resolve().parents[1]
HOOK = REPO / "harness" / "project_boundary.py"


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
               "--readable", str(world["runs"]), "--closed", str(world["run"]),
               "--root", str(world["run"])]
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
    pending = lane_needs.pending(world["run"])
    assert [(need["lane"], need["origin"], need["stage"]) for need in pending] == [
        ("coder", "refused", "diagnosis")]
    # Both coordinators are told; the Orchestrator diagnoses, the Validator answers.
    for seat in ("orchestrator", "validator"):
        inbox = (world["run"] / seat / "inbox.jsonl").read_text()
        assert pending[0]["need_id"] in inbox
    # Ingesting the spool later records nothing twice.
    assert lane_needs.ingest(world["run"], world["tmp"] / "spool.jsonl") == []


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
                                            boundary=bound, spool=world["tmp"] / "s.jsonl",
                                            root=world["run"])
    workspace = world["project"]
    plan = native_session.codex_plan(
        [], executable="/bin/true", directory=world["tmp"] / "native", slot="coder",
        workspace=workspace, prompt="build it",
        pre_tool=project_boundary.entries("codex", command))
    hooks = json.loads((workspace / ".codex" / "hooks.json").read_text())["hooks"]
    assert "project_boundary.py" in hooks["PreToolUse"][0]["hooks"][0]["command"]
    assert plan.manifest is not None
    claude = native_session.plan(
        [], launcher=native_session.Launcher("claude", "executable", path="/bin/true"),
        directory=world["tmp"] / "native-claude", slot="tester", name="run-tester",
        pre_tool=project_boundary.entries("claude", command))
    settings_path = Path(claude.argv[claude.argv.index("--settings") + 1])
    settings = json.loads(settings_path.read_text())
    assert "project_boundary.py" in json.dumps(settings["hooks"]["PreToolUse"])
    assert "SessionStart" in settings["hooks"]  # the lifecycle hooks are kept


def test_a_hosted_sessions_outside_request_is_declined_without_a_question(
        world: dict[str, Path]) -> None:
    """Muse and Antigravity ask through their session protocol; an author's request for
    something outside the project is answered no at once and never held for a person."""

    from types import SimpleNamespace

    from harness import protocol_host

    host = object.__new__(protocol_host.Host)
    sent: list[dict[str, object]] = []
    shown: list[str] = []
    reported: list[str] = []
    host.args = SimpleNamespace(workspace=world["project"], author_boundary={
        "role": "tester", "project": str(world["project"]), "readable": [str(world["runs"])],
        "closed": [str(world["run"])], "spool": str(world["tmp"] / "hosted-spool.jsonl"),
        "root": str(world["run"])})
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
    assert [need["lane"] for need in lane_needs.pending(world["run"])] == ["tester"]

    sent.clear()
    host.ask({"kind": "permission", "id": 8, "choices": choices, "what": "edit app",
              "request": ("edit", {"paths": [str(world["project"] / "src" / "a.py")]})})
    assert sent == [] and host.asking is not None  # inside: the operator's usual question
