"""Normal coordinator launch contracts, using temporary CLI stubs only.

Help text and historical signed startup metadata are not admission authorities.
Test actual arguments/environment and visible failures instead.
"""

import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from factory_runtime import cli
from harness import run_record

_RUN = subprocess.run  # tests below replace subprocess.run; reading a launcher is not a seat


def seat_words(tmux_command):
    """The exact words a seat's tmux command execs: its launcher run with exec swapped for a
    print, under the credentials the short tmux command passes it."""
    start = shlex.split(tmux_command.split(" && exec ", 1)[1])
    assert start[0] == "env" and start[-2] == "/bin/sh", start
    launcher = Path(start[-1])
    assert launcher.stat().st_mode & 0o077 == 0
    text = launcher.read_text()
    assert text.startswith("#!/bin/sh\nexec env -i ")
    printed = _RUN(
        ["/bin/sh", "-c", text.replace("exec env -i ", "printf '%s\\0' exec env -i ", 1)],
        env=dict(word.split("=", 1) for word in start[1:-2]), capture_output=True, check=True)
    return printed.stdout.decode().split("\0")[:-1]


@pytest.fixture
def launch(tmp_path, monkeypatch, fixture_coordinator_env):
    repository = tmp_path / "source with spaces"
    repository.mkdir()
    subprocess.run(["git", "init", "-q", str(repository)], check=True)
    subprocess.run(
        ["git", "-C", str(repository), "-c", "user.name=Fixture", "-c",
         "user.email=fixture@example.invalid", "commit", "--allow-empty", "-qm", "initial"],
        check=True,
    )
    runs = tmp_path / "runs"
    binary = tmp_path / "bin"
    binary.mkdir()
    stub = (
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "print(json.dumps({'argv': sys.argv[1:], 'env': dict(os.environ), 'cwd': os.getcwd()}))\n"
    )
    for name in ("codex", "agy", "tmux"):
        path = binary / name
        path.write_text(stub)
        path.chmod(0o755)
    # The seed dependency already removed ambient values; bind only fixture-native
    # PATH, preserving explicit entrypoint or role overrides selected by dependencies.
    monkeypatch.setenv("PATH", str(binary) + ":/usr/bin:/bin")
    root = run_record.create(runs, "task", repository, b"Keep this exact task.\n")
    real_run = subprocess.run

    def capture(*, model_probe=False, fail_start=False):
        calls = []

        def tmux_only(argv, **kwargs):
            # No prior native processes exist in this command-recording fixture.
            if argv == ["ps", "-A", "-o", "pid=,ppid=,lstart=,stat=,time="]:
                return subprocess.CompletedProcess(argv, 0, "", "")
            if model_probe and argv[0] == "bash":
                assert Path(argv[4]).name == "model_availability.sh"
                return real_run(argv, **kwargs)
            assert argv[0] == str(Path(os.environ["PATH"].split(os.pathsep)[0]) / "tmux"), (
                "startup must use the fixture client without executing native agents")
            calls.append(argv)
            if fail_start and "new-session" in argv:
                raise subprocess.CalledProcessError(1, argv)
            if "has-session" in argv:
                return subprocess.CompletedProcess(argv, 1, "", "can't find session: task")
            return subprocess.CompletedProcess(argv, 0)

        with monkeypatch.context() as isolated:
            isolated.setattr(subprocess, "run", tmux_only)
            run_record.start(runs, "task")
        return calls

    def invocation(calls, role):
        call = next(c for c in calls if "-n" in c and c[c.index("-n") + 1] == role)
        words = seat_words(call[-1])
        assert words[:3] == ["exec", "env", "-i"]
        environment = {}
        index = 3
        while "=" in words[index] and not words[index].startswith("/"):
            key, value = words[index].split("=", 1)
            environment[key] = value
            index += 1
        assert words[index] == sys.executable
        assert Path(words[index + 1]).name == "lane_agent.py"
        if environment.get(f"FACTORY_{role.upper()}_AGENT") == "claude":
            assert "--persistent" in words[index:]
            assert "--terminal" not in words[index:]
            assert words[words.index("--session-agent", index) + 1] == "claude"
            prompt_path = Path(words[words.index("--prompt-arg", index) + 1])
            assert prompt_path.parent == root / role
            assert prompt_path.stat().st_mode & 0o077 == 0
        else:
            assert "--terminal" in words[index:]
        command = words[words.index("--", index) + 1:]
        return call, environment, command

    def execute(calls, role):
        # Run only the temporary CLI, preserving the exact environment and argv produced
        # for the native wrapper. Wrapper exit/process behavior has separate real-process tests.
        call, environment, command = invocation(calls, role)
        fixture_cli = shutil.which(command[0], path=environment["PATH"])
        assert fixture_cli and Path(fixture_cli).resolve().is_relative_to(tmp_path.resolve())
        assert environment["HOME"] == str(tmp_path / "home")
        result = real_run(command, env=environment, cwd=call[call.index("-c") + 1],
                          capture_output=True, text=True, check=True)
        return json.loads(result.stdout)

    return root, repository, binary, capture, invocation, execute


def test_startup_pins_exact_inputs_and_uses_only_two_coordinators(launch):
    root, repository, _, capture, invocation, _ = launch
    before = (root / "harness.json").read_bytes()
    calls = capture()
    record = json.loads(before)
    assert (root / "TASK.md").read_bytes() == b"Keep this exact task.\n"
    assert (root / "harness.json").read_bytes() == before
    assert [c[c.index("-n") + 1] for c in calls if "-n" in c] == [
        "validator", "orchestrator"]
    for role in ("validator", "orchestrator"):
        call, environment, command = invocation(calls, role)
        assert call[1:3] == ["-L", record["tmux_socket"]]
        assert call[call.index("-c") + 1] == str(repository)
        assert environment["FACTORY_CONTROL_ROOT"] == str(root)
        prompt_file = root / role / "initial-prompt.txt"
        prompt = prompt_file.read_text() if prompt_file.exists() else command[-1]
        assert record["resolved_commit"] in prompt
        assert str(root / "TASK.md") in prompt
    assert not (root / "run.json").exists()
    assert not (root / "orchestrator/bin").exists()


@pytest.mark.parametrize("role", ["validator", "orchestrator"])
def test_generated_environment_excludes_credentials_and_foreign_run_context(
    launch, monkeypatch, role,
):
    root, repository, _, capture, _, execute = launch
    forbidden = {
        key: "credential-sentinel-" + key for key in
        ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
         "TYPESAFE_API_KEY", "AWS_SECRET_ACCESS_KEY")
    }
    forbidden.update(FACTORY_CONTROL_ROOT="/other/run", HARNESS_RUN_ID="other-run",
                     FACTORY_CONFIG="/other/config.toml", UNRELATED_SECRET="private")
    for key, value in forbidden.items():
        if key != "FACTORY_CONFIG":
            monkeypatch.setenv(key, value)
    result = execute(capture(), role)
    assert result["cwd"] == str(repository)
    assert result["env"]["FACTORY_CONTROL_ROOT"] == str(root)
    for key, value in forbidden.items():
        assert value not in result["env"].values()
        if key != "FACTORY_CONTROL_ROOT":
            assert key not in result["env"]


def test_agy_coordinator_is_manual_native_without_print_or_permission_bypass(launch):
    root, _, _, capture, _, execute = launch
    argv = execute(capture(), "orchestrator")["argv"]
    assert str(root) in [argv[i + 1] for i, arg in enumerate(argv) if arg == "--add-dir"]
    assert not {"--print", "--input-format", "--output-format"}.intersection(argv)
    assert not set(argv) & {"--dangerously-skip-permissions", "--sandbox",
                            "--disable-slash-commands"}


def test_agy_seat_python3_is_the_factory_interpreter(launch, monkeypatch):
    # Both seats preserve the operator's command order and append missing system tools.
    # AGY's rules accept `python3 <script>`, so it also puts Factory's interpreter first.
    _, _, binary, capture, _, execute = launch
    agy = binary / "agy"
    agy.write_text(agy.read_text().replace(
        "import json, os, sys\n",
        "import json, os, sys\n"
        "if '--help' in sys.argv:\n    print('--settings --mode')\n    sys.exit(0)\n",
    ))
    monkeypatch.setenv("FACTORY_SYSTEM_ONE_PROFILE", "0")
    calls = capture()
    env = execute(calls, "orchestrator")["env"]
    operator_path = os.environ["PATH"].split(os.pathsep)
    expected_path = [*operator_path, "/usr/sbin", "/sbin"]
    assert env["PATH"].split(os.pathsep) == [str(Path(sys.executable).parent), *expected_path]
    assert execute(calls, "validator")["env"]["PATH"].split(os.pathsep) == expected_path


def test_agy_orchestrator_observes_another_review_until_inbox_polling_stops(launch, monkeypatch):
    from harness.inbox_wake import stop

    root, repository, binary, capture, _, execute = launch
    agy = binary / "agy"
    agy.write_text(agy.read_text().replace(
        "import json, os, sys\n",
        "import json, os, sys\n"
        "if '--help' in sys.argv:\n    print('--settings --mode')\n    sys.exit(0)\n",
    ))
    monkeypatch.setenv("FACTORY_SYSTEM_ONE_PROFILE", "0")
    calls = capture()
    prompt = execute(calls, "orchestrator")["argv"][-1]
    instructions = prompt.split("Continuously read all lane activity using ", 1)[1]
    args = shlex.split(instructions.split(". Begin with ", 1)[0])
    command = [sys.executable, *args]

    def observe(cursors, *, wait):
        argv = command.copy()
        argv[argv.index("--after") + 1] = json.dumps(cursors)
        argv[argv.index("--wait-seconds") + 1] = str(wait)
        checked = subprocess.run(argv, cwd=repository, capture_output=True, text=True, timeout=5)
        assert checked.returncode == 0, checked.stderr
        return json.loads(checked.stdout)

    run_record.message(root, "orchestrator", "validator", "Review the first candidate")
    first = observe({}, wait=30)
    assert "Review the first candidate" in first["entries"][0]["text"]
    assert first["inbox_stopped"] is False
    idle = observe(first["cursors"], wait=0)
    assert idle["entries"] == [] and idle["inbox_stopped"] is False

    run_record.message(root, "orchestrator", "validator", "Review the revised candidate")
    followup = observe(idle["cursors"], wait=30)
    assert len(followup["entries"]) == 1
    assert "Review the revised candidate" in followup["entries"][0]["text"]
    assert "Review the first candidate" not in followup["entries"][0]["text"]
    assert followup["inbox_stopped"] is False

    stop(root)
    closed = observe(followup["cursors"], wait=30)
    assert closed["entries"] == [] and closed["inbox_stopped"] is True


def test_codex_orchestrator_keeps_the_regular_observer_prompt(launch, monkeypatch):
    _, _, _, capture, _, execute = launch
    monkeypatch.setenv("FACTORY_ORCHESTRATOR_AGENT", "codex")
    prompt = execute(capture(), "orchestrator")["argv"][-1]
    assert "--observe --wait-seconds 30" in prompt
    assert "--until-inbox-stopped" not in prompt
    assert ("retain and pass the returned cursors to the next call. Keep observing and acting "
            "on concrete findings until task completion.") in prompt


def test_help_format_is_not_a_startup_prerequisite(launch):
    _, _, binary, capture, _, execute = launch
    agy = binary / "agy"
    original = agy.read_text()
    # Any help probe would fail the capture boundary. The actual supported invocation works.
    agy.write_text(original.replace("import json, os, sys", "import json, os, sys\n"
                   "assert '--help' not in sys.argv"))
    argv = execute(capture(), "orchestrator")["argv"]
    assert "--print" not in argv and "--input-format" not in argv


@pytest.mark.parametrize("terminal,expected", [
    ("dumb", "xterm-256color"), ("", "xterm-256color"), ("tmux-256color", "tmux-256color"),
])
def test_native_coordinator_gets_a_usable_terminal(launch, monkeypatch, terminal, expected):
    _, _, _, capture, _, execute = launch
    monkeypatch.setenv("TERM", terminal)
    assert execute(capture(), "validator")["env"]["TERM"] == expected


@pytest.mark.parametrize("field,value", [
    ("MODEL", "gemini-user-choice"),
    ("MODEL", "private/model $(touch SHOULD_NOT_EXIST); spaces"),
    ("EFFORT", "high"),
])
def test_user_model_and_effort_reach_agy_unchanged(launch, monkeypatch, field, value):
    _, repository, binary, capture, _, execute = launch
    monkeypatch.setenv(f"FACTORY_ORCHESTRATOR_{field}", value)
    if field == "MODEL":
        agy = binary / "agy"
        lines = agy.read_text().splitlines(keepends=True)
        catalog = value + "\tFixture model"
        lines.insert(
            2, f"if sys.argv[1:] == ['models']: print({catalog!r}); raise SystemExit(0)\n",
        )
        agy.write_text("".join(lines))
    result = execute(capture(), "orchestrator")
    assert result["argv"][result["argv"].index("--" + field.lower()) + 1] == value
    assert result["env"][f"FACTORY_ORCHESTRATOR_{field}"] == value
    assert not (repository / "SHOULD_NOT_EXIST").exists()


def test_configured_author_assignments_reach_validator(launch, monkeypatch):
    _, _, _, capture, _, execute = launch
    for key, value in {"CODER_AGENT": "claude", "CODER_MODEL": "chosen-coder",
                       "TESTER_AGENT": "agy", "TESTER_MODEL": "chosen-tester"}.items():
        monkeypatch.setenv("FACTORY_" + key, value)
    env = execute(capture(), "validator")["env"]
    for key in ("CODER_AGENT", "CODER_MODEL", "TESTER_AGENT", "TESTER_MODEL"):
        assert env["FACTORY_" + key] == os.environ["FACTORY_" + key]


def test_coordinator_command_pins_python_despite_broken_path_python(launch):
    _, _, binary, capture, invocation, execute = launch
    bad = binary / "python3"
    bad.write_text("#!/bin/sh\necho BAD-PYTHON >&2\nexit 97\n")
    bad.chmod(0o755)
    calls = capture()
    for role in ("validator", "orchestrator"):
        _, env, _ = invocation(calls, role)
        assert env["FACTORY_PYTHON"] == sys.executable
        assert execute(calls, role)["argv"]


def test_unsupported_native_flag_records_failure_without_model_substitution(launch, monkeypatch):
    root, repository, binary, capture, invocation, _ = launch
    monkeypatch.setenv("FACTORY_ORCHESTRATOR_MODEL", "operator-selected")
    agy = binary / "agy"
    receipt = binary / "invocations.jsonl"
    agy.write_text(
        f"#!{sys.executable}\nimport json, sys\n"
        "if sys.argv[1:] == ['models']:\n"
        "    print('operator-selected\\tFixture model'); raise SystemExit(0)\n"
        f"with open({str(receipt)!r}, 'a') as out: out.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "print('unsupported option --model', file=sys.stderr)\nraise SystemExit(64)\n"
    )
    calls = capture()
    call, _, _ = invocation(calls, "orchestrator")
    # Exercise the native wrapper directly; real tmux output plumbing has its own test.
    wrapper = "exec " + call[-1].split(" && exec ", 1)[1]
    completed = subprocess.run(["/bin/bash", "-c", wrapper], cwd=repository,
                               capture_output=True, text=True)
    assert completed.returncode == 64, completed.stderr
    assert "unsupported option --model" in completed.stderr + completed.stdout
    # Apart from the seat's one-shot settings probe (run_record.agy_seat_support).
    invocations = [json.loads(line) for line in receipt.read_text().splitlines()]
    invocations = [argv for argv in invocations if argv != ["--help"]]
    assert len(invocations) == 1
    assert invocations[0][invocations[0].index("--model") + 1] == "operator-selected"
    records = [
        json.loads(line) for line in (root / "orchestrator-exits.jsonl").read_text().splitlines()
    ]
    assert len(records) == 1 and records[0]["rc"] == 64


@pytest.mark.parametrize("available", [False, True])
def test_ollama_coordinator_checks_availability_without_downloading(launch, monkeypatch, available):
    _, _, binary, capture, invocation, _ = launch
    monkeypatch.setenv("FACTORY_VALIDATOR_AGENT", "ollama")
    monkeypatch.setenv("FACTORY_VALIDATOR_MODEL", "chosen-local:latest")
    log = binary / "ollama.calls"
    stub = binary / "ollama"
    stub.write_text(
        f"#!{sys.executable}\nimport json, sys\n"
        f"with open({str(log)!r}, 'a') as out: out.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "assert sys.argv[1:] == ['show', 'chosen-local:latest']\n"
        f"raise SystemExit({0 if available else 1})\n"
    )
    stub.chmod(0o755)
    if not available:
        with pytest.raises(ValueError, match="never downloads models"):
            capture(model_probe=True)
    else:
        _, _, command = invocation(capture(model_probe=True), "validator")
        assert command[:5] == [str(stub), "launch", "codex", "--model", "chosen-local:latest"]
    assert [json.loads(row) for row in log.read_text().splitlines()] == [
        ["show", "chosen-local:latest"]
    ]


def test_ollama_coordinator_requires_named_model_before_launch(launch, monkeypatch):
    _, _, _, capture, _, _ = launch
    monkeypatch.setenv("FACTORY_VALIDATOR_AGENT", "ollama")
    with pytest.raises(ValueError, match="explicit installed model"):
        capture()


def test_kickoff_validator_gets_private_brief_without_duplicate_process(launch, monkeypatch):
    root, _, _, capture, _, _ = launch
    monkeypatch.setenv("FACTORY_VALIDATOR_AGENT", "kickoff")
    calls = capture()
    windows = [c[c.index("-n") + 1] for c in calls if "-n" in c]
    assert windows == ["orchestrator"]
    assert json.loads((root / "validator-mode.json").read_text())["agent"] == "kickoff"
    brief = root / "validator/BRIEF.md"
    assert "inbox.jsonl" in brief.read_text() and str(root / "TASK.md") in brief.read_text()
    assert brief.stat().st_mode & 0o077 == 0
    run_record.message(root, "validator", "orchestrator", "Actual question")
    inbox = root / "validator/inbox.jsonl"
    assert json.loads(inbox.read_text())["text"] == "Actual question"
    assert inbox.stat().st_mode & 0o077 == 0
    assert not (root / "validator-process.json").exists()


def _inbox_wait(prompt):
    """The exact wait command the Validator is told to run, as argv."""
    command = prompt.split("never stop without a wait running: ", 1)[1].split(". It returns", 1)[0]
    return [sys.executable, *shlex.split(command)[1:]]


def test_kickoff_validator_wait_sees_a_lane_question_whenever_it_arrives(launch, monkeypatch):
    from harness.inbox_wake import stop

    root, repository, _, capture, _, _ = launch
    monkeypatch.setenv("FACTORY_VALIDATOR_AGENT", "kickoff")
    capture()
    command = _inbox_wait((root / "validator/BRIEF.md").read_text())

    started = []

    def wait(cursors, seconds):
        argv = command.copy()
        argv[argv.index("--after") + 1] = json.dumps(cursors)
        argv[argv.index("--wait-seconds") + 1] = str(seconds)
        started.append(subprocess.Popen(argv, cwd=repository, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, text=True))
        return started[-1]

    def result(process):
        out, err = process.communicate(timeout=20)
        assert process.returncode == 0, err
        return json.loads(out)

    try:
        # A question asked before the wait starts is not missed, and lane terminal logs stay out.
        (root / "coder-lane.log").write_text("terminal noise\n")
        run_record.message(root, "validator", "host", "FACTORY_QUESTION Q-0001 which schema?")
        first = result(wait({}, 30))
        assert [e["source"] for e in first["entries"]] == ["validator/inbox.jsonl"]
        assert "which schema?" in first["entries"][0]["text"]

        # A background wait of up to an hour returns as soon as the next message lands.
        waiting = wait(first["cursors"], 3600)
        time.sleep(1.5)
        assert waiting.poll() is None
        run_record.message(root, "validator", "host", "FACTORY_QUESTION Q-0002 which port?")
        second = result(waiting)
        assert len(second["entries"]) == 1 and "which port?" in second["entries"][0]["text"]
        assert second["inbox_stopped"] is False

        # A lane that exits ends the wait too, as it wakes a Claude seat (inbox_wake.events).
        waiting = wait(second["cursors"], 3600)
        time.sleep(1.5)
        assert waiting.poll() is None
        (root / "tmux-lanes").mkdir(exist_ok=True)
        (root / "tmux-lanes/coder-exits.jsonl").write_text('{"slot": "coder", "status": 1}\n')
        exited = result(waiting)
        assert [e["source"] for e in exited["entries"]] == ["tmux-lanes/coder-exits.jsonl"]

        stop(root)
        closed = result(wait(exited["cursors"], 3600))
        assert closed["entries"] == [] and closed["inbox_stopped"] is True
    finally:
        for process in started:
            if process.poll() is None:
                process.kill()
                process.communicate()


def test_only_the_lane_activity_poll_keeps_the_one_minute_limit(launch):
    root, repository, _, _, _, _ = launch
    dispatcher = Path(run_record.__file__).with_name("dispatcher.py")
    base = [sys.executable, str(dispatcher), "--run", "task", "--root", str(root), "--observe"]
    refused = subprocess.run([*base, "--wait-seconds", "3600"], cwd=repository,
                             capture_output=True, text=True)
    assert refused.returncode == 2 and "between 0 and 60" in refused.stderr


@pytest.mark.parametrize("agent", ["codex", "agy"])
def test_a_validator_seat_without_a_native_wake_is_told_to_wait_on_its_inbox(
    launch, monkeypatch, agent,
):
    _, _, _, capture, _, execute = launch
    monkeypatch.setenv("FACTORY_VALIDATOR_AGENT", agent)
    prompt = execute(capture(), "validator")["argv"][-1]
    argv = _inbox_wait(prompt)
    assert argv[argv.index("--inbox") + 1] == "validator" and "--until-inbox-stopped" in argv


def test_a_kickoff_run_started_before_the_inbox_wait_still_retries(launch, monkeypatch):
    root, _, _, capture, _, _ = launch
    monkeypatch.setenv("FACTORY_VALIDATOR_AGENT", "kickoff")
    capture()
    brief = root / "validator/BRIEF.md"
    text = brief.read_text()
    start = text.index("Nothing wakes you")
    old = text[:start] + text[text.index("Remain in this conversation", start):]
    brief.write_text(old)
    capture()
    assert brief.read_text() == old


def test_a_claude_validator_seat_is_woken_and_gets_no_wait_loop(launch, monkeypatch):
    root, _, binary, capture, _, _ = launch
    (binary / "claude").write_text((binary / "codex").read_text())
    (binary / "claude").chmod(0o755)
    monkeypatch.setenv("FACTORY_VALIDATOR_AGENT", "claude")
    capture()
    prompt = (root / "validator/initial-prompt.txt").read_text()
    assert "Act as Factory validator" in prompt and "--inbox validator" not in prompt


@pytest.mark.parametrize("sandbox", ["on", "off"])
def test_codex_startup_preserves_user_selected_native_permission_mode(launch, monkeypatch, sandbox):
    _, _, _, capture, _, execute = launch
    monkeypatch.setenv("FACTORY_LANE_SANDBOX", sandbox)
    result = execute(capture(), "validator")
    argv = result["argv"]
    assert result["env"]["FACTORY_LANE_SANDBOX"] == sandbox
    if sandbox == "on":
        assert argv[argv.index("--sandbox") + 1] == "workspace-write"
        assert argv[argv.index("--ask-for-approval") + 1] == "on-request"
        assert "--dangerously-bypass-approvals-and-sandbox" not in argv
    else:
        assert "--dangerously-bypass-approvals-and-sandbox" in argv
        assert "--sandbox" not in argv and "--ask-for-approval" not in argv


@pytest.mark.parametrize("agent,executable,flag", [
    ("claude", "claude", "--dangerously-skip-permissions"),
    ("agy", "agy", "--dangerously-skip-permissions"),
    ("muse", "muse", "--yolo"),
    ("cursor-agent", "cursor-agent", "--yolo"),
])
def test_native_permission_choice_reaches_other_coordinators(
    launch, monkeypatch, agent, executable, flag,
):
    _, _, binary, capture, _, execute = launch
    path = binary / executable
    path.write_text((binary / "codex").read_text())
    path.chmod(0o755)
    monkeypatch.setenv("FACTORY_VALIDATOR_AGENT", agent)
    monkeypatch.setenv("FACTORY_LANE_SANDBOX", "off")
    result = execute(capture(), "validator")
    assert flag in result["argv"]
    assert result["env"]["FACTORY_LANE_SANDBOX"] == "off"
    if agent == "cursor-agent":
        assert result["argv"][result["argv"].index("--sandbox") + 1] == "disabled"


def test_kickoff_retry_preserves_brief_and_queued_failure(launch, monkeypatch):
    root, _, _, capture, _, _ = launch
    monkeypatch.setenv("FACTORY_VALIDATOR_AGENT", "kickoff")
    with pytest.raises(ValueError, match="startup failed"):
        capture(fail_start=True)
    brief = (root / "validator/BRIEF.md").read_bytes()
    calls = capture()
    assert (root / "validator/BRIEF.md").read_bytes() == brief
    assert sum("new-session" in call for call in calls) == 1
    assert "startup failed" in (root / "validator/inbox.jsonl").read_text()


@pytest.mark.parametrize("replacement", ["changed", "symlink"])
def test_kickoff_retry_does_not_overwrite_replaced_brief(launch, monkeypatch, replacement):
    root, _, _, capture, _, _ = launch
    monkeypatch.setenv("FACTORY_VALIDATOR_AGENT", "kickoff")
    with pytest.raises(ValueError, match="startup failed"):
        capture(fail_start=True)
    brief = root / "validator/BRIEF.md"
    if replacement == "changed":
        brief.write_text("operator annotation")
    else:
        saved = root / "saved-brief"
        brief.rename(saved)
        brief.symlink_to(saved)
    before = brief.read_bytes()
    with pytest.raises((ValueError, OSError)):
        capture()
    assert brief.read_bytes() == before


def test_existing_task_cannot_be_overwritten_or_relaunched(launch):
    root, repository, binary, _, _, _ = launch
    before = {p.name: p.read_bytes() for p in root.iterdir() if p.is_file()}
    tmux = binary / "tmux"
    marker = binary / "unexpected-tmux"
    tmux.write_text(f"#!/bin/sh\ntouch {shlex.quote(str(marker))}\nexit 97\n")
    tmux.chmod(0o755)
    environment = dict(os.environ, FACTORY_PYTHON=sys.executable)
    result = subprocess.run(
        ["bash", str(Path(run_record.__file__).with_name("factory.sh")), "task",
         "Different user request", "--repo", str(repository), "--runs", str(root.parent)],
        capture_output=True, text=True, env=environment,
    )
    assert result.returncode != 0 and "File exists" in result.stderr
    assert not marker.exists()
    assert {p.name: p.read_bytes() for p in root.iterdir() if p.is_file()} == before


def test_concurrent_task_creation_preserves_exactly_one_request(launch):
    from concurrent.futures import ThreadPoolExecutor

    root, repository, _, _, _, _ = launch

    def create(task):
        try:
            return run_record.create(root.parent, "concurrent", repository, task)
        except FileExistsError:
            return None

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(create, [b"request one", b"request two"]))
    assert sum(result is not None for result in results) == 1
    winner, _ = run_record.load(root.parent, "concurrent")
    assert (winner / "TASK.md").read_bytes() in {b"request one", b"request two"}


def test_question_is_durable_without_an_external_channel(launch, monkeypatch):
    root, _, _, _, _, _ = launch

    def no_delivery(*args, **kwargs):
        pytest.fail("durable inbox must not spawn an external sender or terminal command")

    monkeypatch.setattr(subprocess, "run", no_delivery)
    run_record.message(root, "validator", "orchestrator", "Decision needed: resolve blocker")
    rows = [json.loads(row) for row in (root / "validator/inbox.jsonl").read_text().splitlines()]
    assert len(rows) == 1 and rows[0]["text"] == "Decision needed: resolve blocker"
    assert rows[0]["sender"] == "orchestrator"
    assert not (root / "notifications-sent.jsonl").exists()


@pytest.mark.parametrize("option,value", [
    ("--engagement", "autonomous"), ("--engagement", "semi"), ("--jev-screen-calls", "2"),
])
def test_retired_startup_options_fail_explicitly_without_mutation(launch, option, value):
    root, repository, binary, _, _, _ = launch
    marker = binary / "unexpected-tmux"
    tmux = binary / "tmux"
    tmux.write_text(f"#!/bin/sh\ntouch {shlex.quote(str(marker))}\nexit 97\n")
    tmux.chmod(0o755)
    result = subprocess.run(
        ["bash", str(Path(run_record.__file__).with_name("factory.sh")), "new-task", "task",
         "--repo", str(repository), "--runs", str(root.parent), option, value],
        env=dict(os.environ, FACTORY_PYTHON=sys.executable), capture_output=True, text=True,
    )
    assert result.returncode == 64 and f"unknown argument: {option}" in result.stderr
    assert not (root.parent / "new-task").exists()
    assert not marker.exists()


def _seats(monkeypatch, on_wait=lambda role: None):
    """tmux whose windows open; on_wait plays the seat's part before its ready signal."""
    calls = []

    def tmux(argv, **kwargs):
        # Process custody observation is not a native-provider invocation.
        # This isolated fixture owns no running prior workers.
        if argv == ["ps", "-A", "-o", "pid=,ppid=,lstart=,stat=,time="]:
            return subprocess.CompletedProcess(argv, 0, "", "")
        assert argv[0] == str(Path(os.environ["PATH"].split(os.pathsep)[0]) / "tmux"), (
                "startup must use the fixture client without executing native agents")
        calls.append(argv)
        if "wait-for" in argv:
            on_wait(argv[-1].split("-")[2])  # factory-ready-<role>-<nonce>
        if "has-session" in argv:
            return subprocess.CompletedProcess(argv, 1, "", "can't find session: task")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(subprocess, "run", tmux)
    return calls


def _live_run(monkeypatch, windows="validator\ncoder\n", on_wait=lambda role: None):
    """tmux for a run whose session is live and has ``windows``."""
    calls = []

    def tmux(argv, **kwargs):
        if argv == ["ps", "-A", "-o", "pid=,ppid=,lstart=,stat=,time="]:
            return subprocess.CompletedProcess(argv, 0, "", "")
        calls.append(argv)
        if "wait-for" in argv:
            on_wait(argv[-1].split("-")[2])
        out = windows if "list-windows" in argv else ""
        return subprocess.CompletedProcess(argv, 0, out, "")

    monkeypatch.setattr(subprocess, "run", tmux)
    return calls


def test_an_ended_orchestrator_starts_again_alone_in_the_live_session(launch, monkeypatch):
    root, _, _, _, _, _ = launch
    calls = _live_run(monkeypatch)
    run_record.start(root.parent, "task", "orchestrator")
    opened = [c for c in calls if "new-window" in c or "new-session" in c]
    assert [c[c.index("-n") + 1] for c in opened] == ["orchestrator"]
    assert "new-window" in opened[0]
    assert not any("kill-session" in c or "kill-window" in c for c in calls)
    assert [c[-1].split("-")[2] for c in calls if "wait-for" in c] == ["orchestrator"]
    # Never beside its own window, and never into a session that is gone.
    _live_run(monkeypatch, "orchestrator\ncoder\n")
    with pytest.raises(ValueError, match="still has its orchestrator window"):
        run_record.start(root.parent, "task", "orchestrator")
    _seats(monkeypatch)
    with pytest.raises(ValueError, match="session is gone; restart the whole run"):
        run_record.start(root.parent, "task", "orchestrator")


def test_a_restarted_claude_orchestrator_gets_its_inbox_wake_back_once(launch, monkeypatch):
    # Claude Code seats are woken by inbox_wake, which ends with the last seat it wakes.
    root, _, _, _, _, _ = launch
    claude = Path(os.environ["PATH"].split(os.pathsep)[0]) / "claude"
    claude.write_text((claude.parent / "codex").read_text())
    claude.chmod(0o755)
    monkeypatch.setenv("FACTORY_ORCHESTRATOR_AGENT", "claude")
    for windows, opened in (("coder\n", ["orchestrator", "inbox-wake"]),
                            ("coder\ninbox-wake\n", ["orchestrator"])):
        (root / "orchestrator-session-id").unlink(missing_ok=True)
        calls = _live_run(monkeypatch, windows)
        run_record.start(root.parent, "task", "orchestrator")
        assert [c[c.index("-n") + 1] for c in calls if "new-window" in c] == opened


@pytest.fixture
def watchers(monkeypatch):
    """The real watcher of each start, ended with the test: the tmux here cannot answer it."""
    started, spawn = [], subprocess.Popen

    def popen(argv, **kwargs):
        process = spawn(argv, **kwargs)
        if "harness.run_lifecycle" in argv:
            started.append(process)
        return process

    monkeypatch.setattr(subprocess, "Popen", popen)
    yield started
    for process in started:
        process.kill()
        process.wait()


@pytest.mark.parametrize("ends", ["before", "between"])
def test_no_seat_starts_once_the_keepers_claim_is_ending(launch, monkeypatch, watchers, ends):
    """The checks before a launch can take minutes, and another machine may then own the
    task. The claim is looked at again right before each seat."""
    from harness import keeper_prepare

    root = launch[0]
    calls = _seats(monkeypatch)
    keeper_prepare.set_stop_at(root, time.time() + 600 if ends == "between" else 0)
    fixture = subprocess.run

    def slow(argv, **kwargs):
        if "new-session" in argv:
            keeper_prepare.set_stop_at(root, 0)
        return fixture(argv, **kwargs)

    monkeypatch.setattr(subprocess, "run", slow)
    with pytest.raises(ValueError, match="claim on this run is ending"):
        run_record.start(root.parent, "task")
    opened = [c for c in calls if "new-session" in c or "new-window" in c]
    assert len(opened) == (ends == "between")
    assert any("kill-session" in c for c in calls) == (ends == "between")


@pytest.mark.parametrize("fails", ["at once", "after a seat"])
def test_a_keepers_run_opens_no_seat_without_its_watcher(launch, monkeypatch, watchers, fails):
    """Whatever happens to the keeper, something outside it has to be able to stop the run."""
    from harness import keeper_prepare, run_lifecycle

    root = launch[0]
    calls = _seats(monkeypatch)
    keeper_prepare.set_stop_at(root, time.time() + 600)
    if fails == "at once":
        monkeypatch.setattr(run_lifecycle, "GUARD_READY_SECONDS", 0)
    fixture = subprocess.run

    def seat(argv, **kwargs):
        if "new-session" in argv:
            watchers[0].kill()
            watchers[0].wait()
        return fixture(argv, **kwargs)

    monkeypatch.setattr(subprocess, "run", seat)
    with pytest.raises(ValueError, match="the run's watcher"):
        run_record.start(root.parent, "task")
    opened = [c for c in calls if "new-session" in c or "new-window" in c]
    assert len(watchers) == 1 and len(opened) == (fails == "after a seat")
    assert any("kill-session" in c for c in calls) == (fails == "after a seat")


def test_a_resumed_run_wakes_its_seats_despite_an_earlier_completion_stop(launch, monkeypatch):
    # chiron#196: a stop left by an earlier seat kept a resumed run's Validator from being woken.
    from harness import inbox_wake

    root, _, _, capture, _, _ = launch
    inbox_wake.stop(root)
    capture()
    assert not inbox_wake.stopped(root)
    assert json.loads((root / "inbox-wake/stop.resumed-0.json").read_text()) == {"stopped": True}
    # Nothing moves for a start that is refused or that restarts only the Orchestrator.
    inbox_wake.stop(root)
    _live_run(monkeypatch)
    with pytest.raises(ValueError, match="run session already exists"):
        run_record.start(root.parent, "task")
    run_record.start(root.parent, "task", "orchestrator")
    assert inbox_wake.stopped(root)
    assert not (root / "inbox-wake/stop.resumed-1.json").exists()


@pytest.mark.parametrize("newer", [False, True])
def test_a_resume_that_fails_to_start_leaves_the_earlier_stop_in_place(launch, monkeypatch,
                                                                       newer):
    # PLAT-5549: a failed whole start must not leave the inbox reopened with no seat running.
    from harness import inbox_wake
    root, _, _, capture, _, _ = launch
    inbox_wake.stop(root)

    def fails(role):
        if newer:  # a stop written during the attempt is the one that stays
            (root / "inbox-wake/stop.json").write_text('{"stopped": true, "newer": true}')
        with open(root / f"{role}-exits.jsonl", "a") as exits:
            exits.write(json.dumps({"rc": 1, "slot": role}) + "\n")

    calls = _seats(monkeypatch, on_wait=fails)
    with pytest.raises(ValueError, match="stopped during startup"):
        run_record.start(root.parent, "task")
    assert any("kill-session" in c for c in calls)
    assert inbox_wake.stopped(root)
    kept = list((root / "inbox-wake").glob("stop.resumed-*.json"))
    if newer:
        assert json.loads((root / "inbox-wake/stop.json").read_text())["newer"] is True
        assert [k.name for k in kept] == ["stop.resumed-0.json"]
        (root / "inbox-wake/stop.json").write_text('{"stopped": true}')
    else:
        assert kept == []
    # The retry that succeeds reopens it and wakes its seats.
    capture()
    assert not inbox_wake.stopped(root)


def test_a_session_that_outlives_a_failed_resume_keeps_its_inbox_open(launch, monkeypatch):
    # Its seats may still run: the earlier stop stays aside, kept, and the notice says so.
    from harness import inbox_wake
    root, _, _, _, _, _ = launch
    inbox_wake.stop(root)

    def fails(role):
        with open(root / f"{role}-exits.jsonl", "a") as exits:
            exits.write(json.dumps({"rc": 1, "slot": role}) + "\n")

    calls = _seats(monkeypatch, on_wait=fails)
    seats = subprocess.run
    started: list = []

    def survives(argv, **kwargs):
        if "new-session" in argv:
            started.append(True)
        if "has-session" in argv and started:  # kill-session did not take it down
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, "", "")
        return seats(argv, **kwargs)

    monkeypatch.setattr(subprocess, "run", survives)
    with pytest.raises(ValueError, match="session is still running; close it with") as failed:
        run_record.start(root.parent, "task")
    assert "TMUX_TMPDIR=" in str(failed.value) and "Its inbox stays open" in str(failed.value)
    assert str(failed.value).rstrip().endswith("--run task")  # the retry command stays last
    assert not inbox_wake.stopped(root)
    assert (root / "inbox-wake/stop.resumed-0.json").exists()


def test_a_session_this_start_cannot_prove_it_made_is_left_running(launch, monkeypatch, capsys):
    # tmux may have made it before an interrupt, or refused it as a duplicate someone else
    # made: never closed by name, and the earlier stop stays aside while it runs.
    from harness import inbox_wake
    root, _, _, _, _, _ = launch
    for failure in (KeyboardInterrupt(), subprocess.CalledProcessError(1, ["tmux"])):
        inbox_wake.stop(root)
        for kept in (root / "inbox-wake").glob("stop.resumed-*.json"):
            kept.unlink()
        calls = _seats(monkeypatch)
        seats = subprocess.run
        made: list = []

        def uncertain(argv, failure=failure, made=made, seats=seats, **kwargs):
            if "new-session" in argv:
                made.append(True)
                raise failure
            if "has-session" in argv and made:
                return subprocess.CompletedProcess(argv, 0, "", "")
            return seats(argv, **kwargs)

        monkeypatch.setattr(subprocess, "run", uncertain)
        with pytest.raises((KeyboardInterrupt, ValueError)):
            run_record.start(root.parent, "task")
        assert not any("kill-session" in c for c in calls)
        assert not inbox_wake.stopped(root)
        assert (root / "inbox-wake/stop.resumed-0.json").exists()
        assert "is still running; close it with `env TMUX_TMPDIR=" in capsys.readouterr().err
        (root / "inbox-wake/stop.resumed-0.json").rename(root / "inbox-wake/stop.json")


def test_a_resume_whose_first_session_is_refused_keeps_the_exact_earlier_stop(launch,
                                                                              monkeypatch):
    from harness import inbox_wake
    root, _, _, _, _, _ = launch
    (root / "inbox-wake").mkdir(mode=0o700, exist_ok=True)
    original = b'{"stopped": true, "by": "orchestrator at completion"}'
    (root / "inbox-wake/stop.json").write_bytes(original)
    calls = _seats(monkeypatch)
    seats = subprocess.run

    def refused(argv, **kwargs):
        if "new-session" in argv:
            raise subprocess.CalledProcessError(1, argv)
        return seats(argv, **kwargs)

    monkeypatch.setattr(subprocess, "run", refused)
    with pytest.raises(ValueError, match="startup failed with exit 1"):
        run_record.start(root.parent, "task")
    assert not any("kill-session" in c for c in calls)  # tmux refused it: not this attempt's
    assert (root / "inbox-wake/stop.json").read_bytes() == original
    assert not list((root / "inbox-wake").glob("stop.resumed-*.json"))
    assert inbox_wake.stopped(root)


@pytest.mark.parametrize("recorded", ["mode", "legacy"])
def test_a_kickoff_validators_stop_stays_its_close_on_resume(launch, monkeypatch, recorded):
    from harness import inbox_wake

    root, _, _, capture, _, _ = launch
    if recorded == "mode":
        monkeypatch.setenv("FACTORY_VALIDATOR_AGENT", "kickoff")
    else:  # a run recorded before validator-mode.json, resumed with the default selection
        metadata = json.loads((root / "harness.json").read_text())
        (root / "harness.json").write_text(json.dumps({**metadata, "validator_agent": "kickoff"}))
    inbox_wake.stop(root)
    capture()
    capture()  # again, after the first start pinned its selection
    assert inbox_wake.stopped(root)
    assert not list((root / "inbox-wake").glob("stop.resumed-*.json"))


def test_a_restarted_orchestrator_that_fails_closes_only_its_window(launch, monkeypatch):
    root, _, _, _, _, _ = launch

    def stops(role):
        with open(root / f"{role}-exits.jsonl", "a") as exits:
            exits.write(json.dumps({"rc": 1, "slot": role}) + "\n")

    calls = _live_run(monkeypatch, on_wait=stops)
    with pytest.raises(ValueError, match="the orchestrator stopped during startup"):
        run_record.start(root.parent, "task", "orchestrator")
    assert calls[-1][-3:] == ["kill-window", "-t", "=task:=orchestrator"]
    assert not any("kill-session" in c for c in calls)
    notice = json.loads((root / "validator/inbox.jsonl").read_text().splitlines()[-1])["text"]
    assert "the run's session and lanes are untouched" in notice
    assert notice.endswith("--seat orchestrator")


def test_a_notice_names_the_factory_that_holds_the_run(tmp_path, monkeypatch):
    """The `factory` on PATH can be another installation, which cannot read this run."""
    runs = tmp_path / "with space"
    root = runs / "task"
    root.mkdir(parents=True)
    monkeypatch.delenv("FACTORY_ATTACH_VIA_CLI", raising=False)
    command = run_record.operator_command("resume", "task", runs, "--seat", "orchestrator")
    # No `factory` anywhere on PATH, and the command still reaches this checkout's launcher.
    ran = _RUN(["/bin/sh", "-c", command], capture_output=True, text=True, cwd=tmp_path,
               env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)})
    assert ran.returncode != 0 and "unrecognized" not in ran.stderr
    assert str(root) in ran.stderr, ran.stderr
    monkeypatch.setenv("FACTORY_ATTACH_VIA_CLI", "1")
    assert shlex.split(run_record.operator_command("resume", "task", runs)) == [
        "factory", "resume", "task", "--runs", str(runs)]


@pytest.mark.parametrize("seat", [[], ["--seat", "orchestrator"]])
def test_factory_resume_passes_the_seat_to_restart(tmp_path, monkeypatch, seat):
    """The host's notices tell the Validator to run `factory resume RUN --seat orchestrator`."""
    class Started(Exception):
        pass

    def execv(program, argv):
        raise Started(argv[2:])

    monkeypatch.setattr(cli.os, "execv", execv)
    with pytest.raises(Started) as started:
        cli.main(["resume", "task", "--runs", str(tmp_path), *seat])
    assert started.value.args[0] == ["resume", "--runs", str(tmp_path), "--run", "task", *seat]


def test_a_long_operator_path_still_starts_every_seat(launch, monkeypatch):
    # tmux refuses a command over ~16 KB ("command too long"); prop-1369 had an 11 KB PATH.
    root, _, _, capture, invocation, _ = launch
    long_path = os.environ["PATH"] + "".join(f":/opt/unique/entry/{i:05d}" for i in range(1600))
    assert len(long_path) > 32_000
    monkeypatch.setenv("PATH", long_path)
    monkeypatch.setenv("GH_TOKEN", "gh-secret-value")
    calls = capture()
    for role in ("validator", "orchestrator"):
        call, environment, _ = invocation(calls, role)
        assert len(call[-1].encode()) < 4096
        # Preserve every operator directory in order; only missing fixed system
        # directories may follow it under the native PATH contract.
        supplied = long_path.split(os.pathsep)
        launched = environment["PATH"].split(os.pathsep)
        operator_start = launched.index(supplied[0])
        assert launched[operator_start:operator_start + len(supplied)] == supplied
        assert launched[operator_start + len(supplied):] == [
            system_dir for system_dir in ("/usr/bin", "/bin", "/usr/sbin", "/sbin")
            if system_dir not in supplied
        ]
        launcher = next((root / role).glob("launch-*.sh"))
        assert "gh-secret-value" not in launcher.read_text()
        assert ("GH_TOKEN" in environment) == (role == "validator")
    assert next(c for c in calls if "-n" in c and c[c.index("-n") + 1] == "validator")[-1].count(
        "gh-secret-value") == 1


def test_startup_waits_for_each_seat_to_register(launch, monkeypatch):
    root, _, _, _, _, _ = launch
    calls = _seats(monkeypatch)
    run_record.start(root.parent, "task")
    waits = [call for call in calls if "wait-for" in call]
    assert [call[-1].split("-")[2] for call in waits] == ["validator", "orchestrator"]
    for role in ("validator", "orchestrator"):
        window = next(c for c in calls if "-n" in c and c[c.index("-n") + 1] == role)
        channel = next(w[-1] for w in waits if w[-1].split("-")[2] == role)
        words = seat_words(window[-1])
        assert words[words.index("--ready-channel") + 1] == channel


def test_a_seat_that_stops_during_startup_fails_the_start_and_can_be_retried(
    launch, monkeypatch, capsys,
):
    root, _, _, _, _, _ = launch
    original = {name: (root / name).read_bytes() for name in ("harness.json", "TASK.md")}

    def validator_stops(role):
        # What the wrapper leaves when it cannot record the agent it started.
        if role == "validator":
            with open(root / "validator-lane.log", "a") as log:
                log.write("\x1b[0mlane-agent: env started as pid 4242, but the lane failed: "
                          "cannot publish worker process identity\n")
            with open(root / "validator-exits.jsonl", "a") as exits:
                exits.write('{"rc":127,"slot":"validator"}\n')

    calls = _seats(monkeypatch, validator_stops)
    with pytest.raises(ValueError, match="the validator stopped during startup; "
                       "lane-agent: env started as pid 4242, but the lane failed"):
        run_record.start(root.parent, "task")
    _, record = run_record.load(root.parent, "task")
    assert [str(Path(os.environ["PATH"].split(os.pathsep)[0]) / "tmux"),
            "-L", record["tmux_socket"], "kill-session", "-t", "=task"] in calls[-2:]
    assert " attach -t task" not in capsys.readouterr().out
    notice = json.loads((root / "validator/inbox.jsonl").read_text())
    retry = shlex.join([sys.executable, str(Path(run_record.__file__).resolve()), "start",
                        "--runs", str(root.parent), "--run", "task"])
    assert notice["sender"] == "host" and notice["text"].endswith(f"retry with: {retry}")

    # The retry the notice names starts the run on its retained inputs; the earlier exit row
    # is history, not this start's failure.
    calls = _seats(monkeypatch)
    run_record.start(root.parent, "task")
    assert " attach -t task" in capsys.readouterr().out
    assert not any("kill-session" in call for call in calls)
    assert {name: (root / name).read_bytes() for name in original} == original


def test_cli_start_prints_attach_with_the_selected_client(launch, monkeypatch, capsys):
    root, _, _, _, _, _ = launch
    monkeypatch.setenv("FACTORY_ATTACH_VIA_CLI", "1")
    calls = _seats(monkeypatch)
    run_record.start(root.parent, "task")
    [instruction] = [line.removeprefix("Factory task: ") for line in
                     capsys.readouterr().out.splitlines() if " factory attach " in line]
    assert shlex.split(instruction) == [
        "env", f"FACTORY_TMUX={calls[0][0]}", "factory", "attach", "task",
        "--runs", str(root.parent),
    ]


def test_a_seat_that_never_registers_fails_the_start(launch, monkeypatch):
    root, _, _, _, _, _ = launch
    calls = []

    def hung(argv, **kwargs):
        calls.append(argv)
        if "wait-for" in argv:
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        if "has-session" in argv:
            return subprocess.CompletedProcess(argv, 1, "", "can't find session: task")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(subprocess, "run", hung)
    with pytest.raises(ValueError, match="the validator did not register within 30 seconds"):
        run_record.start(root.parent, "task")
    assert any("kill-session" in call for call in calls)


def test_a_sandboxed_start_warns_and_its_failure_says_to_leave_the_sandbox(
    launch, monkeypatch, capsys,
):
    root, _, _, _, _, _ = launch
    monkeypatch.setattr(run_record, "sandboxed", lambda: True)
    _seats(monkeypatch)
    run_record.start(root.parent, "task")
    assert "inside a macOS sandbox" in capsys.readouterr().err

    def stops(role):
        with open(root / f"{role}-exits.jsonl", "a") as exits:
            exits.write('{"rc":127}\n')

    _seats(monkeypatch, stops)
    with pytest.raises(ValueError, match="retry from a shell outside the macOS sandbox"):
        run_record.start(root.parent, "task")


@pytest.mark.skipif(sys.platform != "darwin", reason="a macOS sandbox")
def test_a_macos_sandbox_is_detected():
    if run_record.sandboxed():
        pytest.skip("this runner is itself sandboxed")
    probe = [sys.executable, "-c", "from harness import run_record; print(run_record.sandboxed())"]
    env = {**os.environ, "PYTHONPATH": str(Path(run_record.__file__).parents[1])}
    assert subprocess.run(probe, capture_output=True, text=True, env=env).stdout == "False\n"
    confined = subprocess.run(["sandbox-exec", "-p", "(version 1)(allow default)", *probe],
                              capture_output=True, text=True, env=env)
    assert confined.stdout == "True\n", confined.stderr


def test_seats_get_the_tmux_socket_directory(launch, monkeypatch):
    # Without TMUX_TMPDIR a seat's ready signal, and every harness tmux call it makes, reaches
    # the default socket directory instead of the run's server.
    root, _, _, capture, invocation, _ = launch
    monkeypatch.setenv("TMUX_TMPDIR", "/fixture/other-directory")
    directory = json.loads((root / "harness.json").read_text())["tmux_tmpdir"]
    calls = capture()
    for role in ("validator", "orchestrator"):
        assert invocation(calls, role)[1]["TMUX_TMPDIR"] == directory


def test_a_first_seat_that_closes_the_session_is_reported_by_name(launch, monkeypatch):
    root, _, _, _, _, _ = launch

    def tmux(argv, **kwargs):
        if "new-window" in argv:
            # The Validator's window was the session's only one: its exit closed the session.
            with open(root / "validator-lane.log", "a") as log:
                log.write("lane-agent: could not start codex: [Errno 2] No such file\n")
            with open(root / "validator-exits.jsonl", "a") as exits:
                exits.write('{"rc":127,"slot":"validator"}\n')
            raise subprocess.CalledProcessError(1, argv)
        if "has-session" in argv:
            return subprocess.CompletedProcess(argv, 1, "", "can't find session: task")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(subprocess, "run", tmux)
    with pytest.raises(ValueError, match="the validator stopped during startup; "
                       "lane-agent: could not start codex"):
        run_record.start(root.parent, "task")


def _claude_validator(launch, monkeypatch):
    root, repository, binary, capture, _, execute = launch
    (binary / "claude").write_text((binary / "codex").read_text())
    (binary / "claude").chmod(0o755)
    monkeypatch.setenv("FACTORY_VALIDATOR_AGENT", "claude")
    home = Path(os.environ["HOME"])
    home.mkdir(exist_ok=True)
    return root, repository, home, capture, execute


def test_claude_startup_preserves_operator_trust_file(launch, monkeypatch):
    _, repository, home, capture, execute = _claude_validator(launch, monkeypatch)
    config = home / ".claude.json"
    original = json.dumps({"numStartups": 7, "projects": {
        str(repository): {"allowedTools": ["Bash(ls)"], "hasTrustDialogAccepted": False}}})
    config.write_text(original)
    config.chmod(0o600)
    before = config.stat()
    assert "--add-dir" in execute(capture(), "validator")["argv"]
    assert config.read_text() == original
    assert config.stat().st_mtime_ns == before.st_mtime_ns
    assert config.stat().st_mode == before.st_mode
    assert set(home.iterdir()) == {config}


def test_a_claude_seat_preserves_operator_home_and_profile(launch, monkeypatch, tmp_path):
    _, _, home, capture, execute = _claude_validator(launch, monkeypatch)
    profile = tmp_path / "claude-work"
    profile.mkdir()
    settings = profile / "settings.json"
    settings.write_text('{"sentinel":"operator settings"}')
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(profile))
    env = execute(capture(), "validator")["env"]
    assert env["CLAUDE_CONFIG_DIR"] == str(profile)
    assert env["HOME"] == str(home)
    assert settings.read_text() == '{"sentinel":"operator settings"}'
    assert set(profile.iterdir()) == {settings}
    assert not (home / ".claude.json").exists()


def test_non_claude_seats_do_not_touch_claude_config(launch):
    _, _, _, capture, _, _ = launch
    capture()
    assert not (Path(os.environ["HOME"]) / ".claude.json").exists()


def test_absent_claude_config_is_not_created(launch, monkeypatch):
    _, _, home, capture, _ = _claude_validator(launch, monkeypatch)
    capture()
    assert list(home.iterdir()) == []


def test_unreadable_claude_config_is_not_a_factory_startup_dependency(launch, monkeypatch):
    _, _, home, capture, _ = _claude_validator(launch, monkeypatch)
    config = home / ".claude.json"
    original = '{"projects": {"/a": '
    config.write_text(original)
    calls = capture()
    assert config.read_text() == original
    assert any(c[c.index("-n") + 1] == "validator" for c in calls if "-n" in c)
    assert set(home.iterdir()) == {config}


@pytest.mark.parametrize("age", [0, 86400])
def test_native_config_locks_are_never_claimed_or_removed(launch, monkeypatch, age):
    _, _, home, capture, _ = _claude_validator(launch, monkeypatch)
    lock = home / ".claude.json.lock"
    lock.mkdir()
    modified = lock.stat().st_mtime - age
    os.utime(lock, (modified, modified))
    before = lock.stat().st_mtime_ns
    capture()
    assert lock.is_dir() and lock.stat().st_mtime_ns == before
    assert set(home.iterdir()) == {lock}


def test_environment_github_auth_reaches_only_the_validator(launch, monkeypatch):
    _, _, _, capture, _, execute = launch
    sentinels = {key: f"sentinel-{key}" for key in ("GH_TOKEN", "GITHUB_TOKEN", "GH_HOST")}
    for key, value in sentinels.items():
        monkeypatch.setenv(key, value)
    calls = capture()
    validator = execute(calls, "validator")["env"]
    orchestrator = execute(calls, "orchestrator")["env"]
    for key, value in sentinels.items():
        assert validator[key] == value
        assert key not in orchestrator


def test_certificate_trust_paths_reach_every_seat_only_when_opted_in(launch, monkeypatch):
    # Seen on a teammate's machine: a Claude seat without its certificate bundle failed every
    # API call with UNABLE_TO_GET_ISSUER_CERT_LOCALLY. Passing it is opt-in; nobody else changes.
    _, _, _, capture, _, execute = launch
    for key in ("NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE",
                "CURL_CA_BUNDLE", "NIX_SSL_CERT_FILE", "FACTORY_PASS_CA_CERTS"):
        monkeypatch.delenv(key, raising=False)
    calls = capture()
    baseline = {role: execute(calls, role)["env"] for role in ("validator", "orchestrator")}
    monkeypatch.setenv("NODE_EXTRA_CA_CERTS", "/fixture/corporate ca.pem")
    monkeypatch.setenv("NIX_SSL_CERT_FILE", "/fixture/nix bundle.crt")
    monkeypatch.setenv("SSL_CERT_FILE", "")
    calls = capture()
    for role in ("validator", "orchestrator"):
        assert execute(calls, role)["env"] == baseline[role]
    monkeypatch.setenv("FACTORY_PASS_CA_CERTS", "1")
    calls = capture()
    for role in ("validator", "orchestrator"):
        env = execute(calls, role)["env"]
        assert {k: v for k, v in env.items() if k not in baseline[role]} == {
            "FACTORY_PASS_CA_CERTS": "1", "NODE_EXTRA_CA_CERTS": "/fixture/corporate ca.pem",
            "NIX_SSL_CERT_FILE": "/fixture/nix bundle.crt"}


def test_seat_trust_switch_reaches_every_seat_only_when_opted_in(launch, monkeypatch):
    # Parity with the certificate switch: opt-in, and nothing changes without it.
    _, _, _, capture, _, execute = launch
    for key in ("FACTORY_SEAT_TRUST", "FACTORY_PASS_CA_CERTS"):
        monkeypatch.delenv(key, raising=False)
    calls = capture()
    baseline = {role: execute(calls, role)["env"] for role in ("validator", "orchestrator")}
    for role in baseline:
        assert "FACTORY_SEAT_TRUST" not in baseline[role]
    monkeypatch.setenv("FACTORY_SEAT_TRUST", "yes")
    calls = capture()
    for role in ("validator", "orchestrator"):
        assert execute(calls, role)["env"] == baseline[role]
    monkeypatch.setenv("FACTORY_SEAT_TRUST", "1")
    calls = capture()
    for role in ("validator", "orchestrator"):
        env = execute(calls, role)["env"]
        assert {k: v for k, v in env.items() if k not in baseline[role]} == {
            "FACTORY_SEAT_TRUST": "1"}
