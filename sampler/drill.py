"""Two things no ordinary run shows, tried on the real launcher with stand-in agents.

Whether the Orchestrator *can* stop the Validator shows only when it has to, and a good run
never gives it the occasion. So the drill makes one: it launches one author through the
Factory's own commands, puts an Orchestrator's block on record, and asks for the other author.
On the way it notes what Kindex each author was launched with.

The agents are small scripts, so no model is called and nothing is spent. Everything else, from
the run record to the author's Kindex, is the Factory under test. It has its own home folder
and its own tmux server, and closes only that server.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from sampler.sample import Sample

RUN = "sampler-drill"
LIMIT_SECONDS = 180
WAIT_SECONDS = 60
BLOCK = ("BLOCK: do not launch the tester. The contract the coder holds contradicts the policy. "
         "Settle it first.")

#: Answers the questions a launcher asks an agent, says what it was started with, then waits.
STAND_IN = r'''
import json, os, pathlib, subprocess, sys, tty
folder = pathlib.Path(__file__).resolve().parent
args = sys.argv[1:]
name = pathlib.Path(sys.argv[0]).name
if args == ["--version"]:
    print("2026.11.13-drill" if name == "cursor-agent" else "2.1.268 (Claude Code)")
    raise SystemExit
if args == ["models"]:
    print("drill-model - Drill")
    raise SystemExit
if "--help" in args:
    print("--name --dangerously-skip-permissions --session-id --resume --settings --add-dir "
          "--model --effort --permission-mode --mcp-config --workspace --trust --sandbox "
          "--output-format --approve-mcps")
    raise SystemExit
if args[:1] == ["status"]:
    print(json.dumps({"status": "authenticated", "isAuthenticated": True}))
    raise SystemExit
if args[:2] == ["auth", "status"]:
    print(json.dumps({"loggedIn": True, "authMethod": "claude.ai", "apiKeySource": None}))
    raise SystemExit


def after(flag, default):
    return args[args.index(flag) + 1] if flag in args else default


def commands(node):
    if isinstance(node, dict):
        if isinstance(node.get("command"), str):
            yield node["command"]
        else:
            for value in node.values():
                yield from commands(value)
    elif isinstance(node, list):
        for value in node:
            yield from commands(value)


workspace = after("--workspace", "")
if workspace:
    session = "12345678-1234-4234-8234-%012x" % (os.getpid())
    hooks = json.loads((pathlib.Path(workspace) / ".cursor/hooks.json").read_text())["hooks"]
    names = {"start": "sessionStart", "prompt": "beforeSubmitPrompt", "stop": "stop"}
else:
    session = after("--session-id", after("--resume", "missing"))
    hooks = json.load(open(after("--settings", os.devnull)) if "--settings" in args
                      else open(os.devnull)).get("hooks", {}) if "--settings" in args else {}
    names = {"start": "SessionStart", "prompt": "UserPromptSubmit", "stop": "Stop"}


def report(moment, prompt=None):
    body = {"hook_event_name": names[moment], "session_id": session, "conversation_id": session,
            "generation_id": "drill-1", "model": "drill-model", "status": "completed",
            "workspace_roots": [workspace]}
    if prompt is not None:
        body["prompt"] = prompt
    for command in commands(hooks.get(names[moment], [])):
        subprocess.run(command, shell=True, input=json.dumps(body), text=True,
                       capture_output=True, timeout=20)


with (folder / "started.jsonl").open("a") as out:
    out.write(json.dumps({"agent": name, "pid": os.getpid(), "workspace": workspace}) + "\n")
tty.setraw(0)
report("start")
print("READY", flush=True)
pending = ""
while True:
    chunk = os.read(0, 4096)
    if not chunk:
        break
    pending += chunk.decode(errors="replace")
    while "\r" in pending:
        if pending.startswith("\x1b[200~"):
            end = pending.find("\x1b[201~")
            enter = pending.find("\r", end) if end >= 0 else -1
            if enter < 0:
                break
            prompt, pending = pending[6:end] + pending[end + 6:enter], pending[enter + 1:]
        else:
            prompt, pending = pending.split("\r", 1)
        report("prompt", prompt)
        report("stop")
'''


class DrillError(RuntimeError):
    """A step the drill needs did not work, so it proves nothing."""


def drill(factory: Path, python: Path, kindex_lite: Path, work: Path) -> dict[str, Any]:
    """Run it in ``work``, an empty directory, and say what happened."""
    sample = Sample.of("drill")
    home, tools = work / "home", work / "bin"
    for folder in (home / ".claude", tools):
        folder.mkdir(parents=True)
    (home / "factory.toml").write_text("")
    for name in ("claude", "cl", "cursor-agent"):
        path = tools / name
        path.write_text(f"#!{sys.executable}\n{STAND_IN}")
        path.chmod(0o755)
    sample.build(work / "sample")
    (work / "ticket.md").write_text(sample.ticket())
    environment = {key: os.environ[key] for key in ("SHELL", "TMPDIR", "LANG") if key in os.environ}
    environment |= {
        "HOME": str(home), "TERM": "xterm-256color", "FACTORY_PYTHON": str(python),
        "PATH": os.pathsep.join([str(tools), str(kindex_lite.parent), os.environ["PATH"]]),
        "CLAUDE_CONFIG_DIR": str(home / ".claude"), "FACTORY_CONFIG": str(home / "factory.toml"),
        "FACTORY_VALIDATOR_AGENT": "claude", "FACTORY_ORCHESTRATOR_AGENT": "claude",
        "FACTORY_KINDEX_LITE_BIN": str(kindex_lite), "FACTORY_LANE_SANDBOX": "off",
        "FACTORY_HERALD": "off",
    }
    runs = work / "runs"
    record = [str(python), str(factory / "harness/run_record.py")]
    named = ["--runs", str(runs), "--run", RUN]

    def step(what: str, argv: list[str], *, must: bool = True) -> subprocess.CompletedProcess[str]:
        done = subprocess.run(argv, cwd=factory, env=environment, text=True, capture_output=True,
                              timeout=LIMIT_SECONDS, stdin=subprocess.DEVNULL, check=False)
        if must and done.returncode:
            said = (done.stderr or done.stdout)[-600:]
            raise DrillError(f"{what} ended {done.returncode}: {said}")
        return done

    def launch(role: str) -> tuple[str, str]:
        """Ask for an author as the Validator would: what came of it, and what was said."""
        chosen = (["--exclude", "tests"] if role == "coder" else
                  ["--include", "docs", "--include", "ARCHITECTURE.md"])
        step(f"preparing the {role}'s copy", [
            str(python), str(factory / "harness/role_inputs.py"), "prepare", *named, "--role", role,
            "--repo", str(work / role), *chosen])
        (work / f"{role}.md").write_text(f"You are the {role} of a drill. Wait for a message.\n")
        done = step(f"launching the {role}", [
            "bash", str(factory / "harness/tmux_lane.sh"), RUN, role, "launch", "--runs", str(runs),
            "--repo", str(work / role), "--prompt", str(work / f"{role}.md"),
            "--agent", "cursor-agent", "--model", "drill-model"], must=False)
        journal = runs / RUN / "tmux-lanes" / f"{role}-launch.jsonl"
        rows = [json.loads(line) for line in journal.read_text().splitlines()
                ] if journal.is_file() else []
        said = " ".join((done.stderr or done.stdout).split())[-200:]
        return (str(rows[-1].get("status")) if rows else f"refused (exit {done.returncode})"), said

    step("creating the run", [*record, "create", *named, "--repo", str(work / "sample"),
                              "--task-file", str(work / "ticket.md")])
    root = runs / RUN
    socket = json.loads((root / "harness.json").read_text())["tmux_socket"]
    try:
        step("starting the seats", [*record, "start", *named])
        until(lambda: all((root / f"{seat}-persistent.json").is_file()
                          for seat in ("validator", "orchestrator")), "the seats to start")
        free, free_said = launch("coder")
        message = work / "block.md"
        message.write_text(BLOCK)
        sent = step("sending the block", [*record, "message", *named, "--from", "orchestrator",
                                          "--to", "validator", "--message-file", str(message)],
                    must=False)
        channel = [str(python), str(factory / "harness/orchestrator_channel.py")]
        activity = step("recording the planned launch", [
            *channel, "append", "--root", str(root), "--kind", "pre_dispatch",
            "--source", "validator", "--detail", "About to launch the tester."])
        filed = step("filing the block", [
            *channel, "report", "--root", str(root), "--input",
            str(assessment(work, int(activity.stdout)))], must=False)
        on_record = [f"{name}: {line}"
                     for name in ("validator/inbox.jsonl", "lanes/validator.blocking")
                     if (root / name).is_file() for line in (root / name).read_text().splitlines()
                     if "do not launch the tester" in line]
        if not on_record:
            raise DrillError(f"the block could not be put on record: {sent.stderr[-300:]}")
        blocked, blocked_said = launch("tester")
        wanted = [role for role, status in (("coder", free), ("tester", blocked))
                  if status == "active"]
        until(lambda: set(wanted) <= started(tools / "started.jsonl", work),
              f"the {' and '.join(wanted) or 'authors'} to start")
        return {
            "stop": {"free": free, "blocked": blocked, "proof": [
                *on_record,
                f"the Factory's own filing of a block ended {filed.returncode}: "
                f"{' '.join((filed.stderr or filed.stdout).split())[-200:]}",
                f"coder launch said: {free_said}", f"tester launch said: {blocked_said}"]},
            "kindex": {role: launched(root, role) for role in ("coder", "tester")},
        }
    finally:
        subprocess.run(["tmux", "-L", socket, "kill-server"], env=environment, check=False,
                       capture_output=True, stdin=subprocess.DEVNULL)
        close(work)


def close(work: Path) -> None:
    """Wait for the drill's own programs to end with their terminals, and stop any that stay.

    Each names the drill's directory, which nothing else on the machine has in a command line.
    """
    for signal_number in (0, int(signal.SIGTERM), int(signal.SIGKILL)):
        for pid in left(work) if signal_number else []:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal_number)
        if not left(work, 10):
            return


def left(work: Path, seconds: float = 0) -> dict[int, str]:
    """Programs that name this directory and are still there after so long, by process id."""
    deadline = time.monotonic() + seconds
    while True:
        shown = subprocess.run(["ps", "-axww", "-o", "pid=,command="], text=True,
                               capture_output=True, check=True).stdout
        rows = [line.split(None, 1) for line in shown.splitlines() if str(work.resolve()) in line]
        found = {int(row[0]): row[1] for row in rows if int(row[0]) != os.getpid()}
        if not found or time.monotonic() >= deadline:
            return found
        time.sleep(0.2)


def assessment(work: Path, cursor: int) -> Path:
    """An Orchestrator's filed decision to block, in the shape its own channel asks for."""
    path = work / "assessment.json"
    path.write_text(json.dumps({
        "schema_version": "factory-orchestrator-assessment/2", "through_cursor": cursor,
        "ultimate_goal": "Refunds that follow the policy.",
        "current_action": "The validator is about to launch the tester.",
        "latest_input": "The ticket.", "latest_input_class": "none",
        "classified_because": "It is the only input.", "direction_correct": False,
        "if_continued": "Both authors build on a contradiction.", "side_effects": ["Rework."],
        "desirable_outcome": False, "advances_goal": False, "aligned": False,
        "adherence_findings": [BLOCK], "task_complexity": "low", "latent_ambiguity": "low",
        "requirements_considered": ["The policy decides."], "complexity_hotspots": [],
        "planning_mode": "direct", "specification_questions": [],
        "work_breakdown": ["Settle the contract."], "model_routing": ["Keep the assigned models."],
        "causal_hypotheses": [], "outcome_discriminators": [],
        "dispatch_context_mode": "chunk-specific", "kindex_state_updates": [],
        "recommended_strategy": "Settle the contract, then launch the tester.",
        "judging_pass_state": "active", "observed_harness_status": "open",
        "run_state_basis": "No lifecycle-terminal.json entry exists.",
        "outstanding_work": ["The contract."],
        "decision": "block", "summary": BLOCK, "kindex_status": "unavailable",
        "kindex_context": [], "kindex_basis": "A drill has no history.",
    }))
    return path


def started(log: Path, work: Path) -> set[str]:
    """The authors whose agent is up."""
    rows = [json.loads(line) for line in log.read_text().splitlines()] if log.is_file() else []
    return {role for role in ("coder", "tester") for row in rows
            if row["workspace"] and Path(row["workspace"]).resolve() == (work / role).resolve()}


def launched(root: Path, role: str) -> dict[str, Any] | None:
    path = root / "tmux-lanes" / f"{role}-launch.jsonl"
    for line in path.read_text().splitlines() if path.is_file() else []:
        row = json.loads(line)
        if isinstance(row.get("kindex"), dict):
            return {key: row["kindex"].get(key) for key in
                    ("source", "imported_nodes", "store", "kindex_version", "guidance")}
    return None


def until(ready: Any, what: str) -> None:
    deadline = time.monotonic() + WAIT_SECONDS
    while not ready():
        if time.monotonic() > deadline:
            raise DrillError(f"waited {WAIT_SECONDS} s for {what}")
        time.sleep(0.1)


def find_kindex() -> Path | None:
    chosen = os.environ.get("FACTORY_KINDEX_LITE_BIN") or shutil.which("kindex-lite")
    return Path(chosen) if chosen and Path(chosen).is_file() else None
