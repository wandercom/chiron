"""The task must reach the native CLI as a prompt, not an allowed directory."""

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from harness.run_record import resident_command


@pytest.mark.parametrize("model,effort", [("", ""), ("opus", "high")])
@pytest.mark.parametrize("prompt", ["Read the task and begin", "--task-looking-like-an-option"])
def test_claude_prompt_survives_variadic_directory_argument(
    tmp_path, monkeypatch, model, effort, prompt
):
    monkeypatch.setenv("FACTORY_LANE_SANDBOX", "on")
    argv = resident_command("claude", model, effort, prompt, tmp_path)
    # Claude's documented --add-dir <directories...> greedily accepts positional strings.
    # Exercise argument consumption rather than requiring a particular delimiter spelling.
    parser = argparse.ArgumentParser()
    parser.add_argument("--add-dir", nargs="+")
    parser.add_argument("--model")
    parser.add_argument("--effort")
    parser.add_argument("prompt")
    parsed = parser.parse_args(argv[1:])
    assert parsed.prompt == prompt
    assert list(map(Path, parsed.add_dir)) == [tmp_path]


def test_agy_seat_settings_allow_only_the_seat_harness_and_kindex(tmp_path):
    # Field runs: an Antigravity Orchestrator asked a person for every dispatcher call and
    # every Kindex read, so its polling loop (and so its inbox) stalled with nobody at the pane.
    from harness.run_record import AGY_SEAT_KINDEX_TOOLS, agy_seat_settings

    tools = tmp_path / "tools"
    settings = json.loads(
        agy_seat_settings("/repo", tmp_path / "run", tools, "/py", "orchestrator"))
    assert settings["trustedWorkspaces"] == ["/repo", str(tmp_path / "run")]
    allow = settings["permissions"]["allow"]
    assert f"command(/py {tools / 'dispatcher.py'})" in allow
    assert f"command(bash {tools / 'tmux_lane_message.sh'})" in allow
    assert sorted(rule for rule in allow if rule.startswith("mcp(")) == sorted(
        f"mcp(kindex/{tool})" for tool in AGY_SEAT_KINDEX_TOOLS)
    assert not {"edit", "supersede", "invalidate", "ingest"} & set(AGY_SEAT_KINDEX_TOOLS)
    # A field run stopped at these two, with nobody at the pane. Only commands of
    # dash_status.py are allowed: the program itself would admit its report writes.
    assert f"command(/py {tools / 'dash_status.py'} show --root {tmp_path / 'run'})" in allow
    assert f"command(/py {tools / 'dash_status.py'})" not in allow
    assert "command(kin search)" in allow
    # So did one that raised an alarm. What a person answers or is told stays theirs to change.
    # Only this run's own folder, which the rule can hold only directly after `post`.
    alarms = [rule for rule in _words(allow) if str(tools / "escalate.py") in rule]
    assert sorted(alarms) == sorted(
        (name, str(tools / "escalate.py"), "post", *last) for name in ("/py", "python3", "python")
        for last in (("--root", str(tmp_path / "run")), ("--help",)))
    assert settings["enableTerminalSandbox"] is False
    # Git is read only through git_read.py: no rule names git itself, so `git -C X push`,
    # `commit` or `config` cannot match (Antigravity rules are literal prefixes, no wildcard).
    assert f"command(/py {tools / 'git_read.py'})" in allow
    # A model that writes `python3 <script>` or `python <script>` must not stall (a field run).
    assert f"command(python3 {tools / 'git_read.py'})" in allow
    assert f"command(python {tools / 'git_read.py'})" in allow
    assert not any(rule.startswith("command(git") for rule in allow)
    assert not any("*" in rule or rule.startswith(("write_file(", "command(bash)"))
               for rule in allow)
    assert all(rule == "command(ls)" or rule.startswith(
        ("mcp(kindex/", "command(kin ", f"command(/py {tools}/", f"command(python3 {tools}/",
         f"command(python {tools}/", f"command(bash {tools}/", f"command({tools}/"))
        for rule in allow)


def _words(allow):
    """Each allowed command as the words a shell would read."""
    return [tuple(shlex.split(rule[len("command("):-1])) for rule in allow
            if rule.startswith("command(")]


def _asks(allow, command):
    """Whether Antigravity asks a person, by its published permission rules
    (https://antigravity.google/docs/cli/permissions): a rule matches a command's first words,
    word by word, quoted words included; each part of a pipeline or chain has to match; and
    command substitution needs an exact match. This models those rules; it does not run
    Antigravity."""
    rules = [list(rule) for rule in _words(allow)]
    if re.search(r"\$\(|`|<\(", command):
        return True
    words = shlex.shlex(command.replace("\n", ";"), posix=True, punctuation_chars=True)
    words.whitespace_split = True
    parts = [[]]
    for word in words:
        if set(word) <= set(";|&"):
            parts.append([])
        else:
            parts[-1].append(word)
    return not all(any(part[:len(rule)] == rule for rule in rules) for part in parts)


def test_an_agy_seat_reads_report_status_without_asking_and_asks_for_every_report_write(tmp_path):
    # Field run: the Orchestrator is told to check the Validator's report delivery in local run
    # status, and each `dash_status.py show` and `--help` waited for a person at the pane.
    from harness.run_record import agy_seat_settings

    tools, run = tmp_path / "tools", tmp_path / "runs" / "r1"
    allow, validator = (
        json.loads(agy_seat_settings("/repo", run, tools, "/py", role))["permissions"]["allow"]
        for role in ("orchestrator", "validator"))
    status = f"{tools}/dash_status.py"
    prepare = f"{status} update --root {run} --seat validator --state started"
    for python in ("/py", "python3", "python"):
        for rules in (allow, validator):
            assert not _asks(rules, f"{python} {status} show --root {run}")
            assert not _asks(rules, f"{python} {status} --help")
        # Only the Validator is told to report: it prepares the arguments unasked too.
        assert not _asks(validator, f"{python} {prepare}")
        assert _asks(allow, f"{python} {prepare}")
    show, report = f"/py {status} show --root {run}", f"/py {status} record --root {run}"
    for command in (
        f"{report} --seat validator --state completed --delivered",
        f"/py {status} update --seat validator --root {run} --state started",
        f"/py {status} update --root {tmp_path}/runs/r2 --seat validator --state started",
        f"/py {prepare} && {report} --seat validator --state started --delivered",
        f"/py {status} creation --root {run} --seat validator",
        f"/py {status} task-id --root {run} --seat validator",
        f"/py {status}",
        f"/py {status} show",
        f"/py {status} show --root {tmp_path}/runs/r2",
        f"/py {status} show --root {run}-other",
        f"/py {tmp_path}/elsewhere/dash_status.py show --root {run}",
        f"/py -c pass {status} --help",
        f"{show} && {report} --seat validator --state completed --delivered",
        f"{show}; rm -r {run}",
        f"{show} | sh",
        f"/py {status} --help\n{report} --seat validator --state completed --delivered",
        f"{show} $({report} --seat validator --state completed --delivered)",
    ):
        assert _asks(allow, command) and _asks(validator, command), command


def test_an_agy_seats_status_read_is_allowed_for_paths_with_a_space(tmp_path):
    from harness.run_record import agy_seat_settings

    tools, run = tmp_path / "the tools", tmp_path / "my runs" / "r1"
    python = f"{tmp_path}/the runtime/python3"
    settings = json.loads(agy_seat_settings("/repo", run, tools, python, "validator"))
    allow = settings["permissions"]["allow"]
    for quote in ("'", '"'):
        status = f"{quote}{python}{quote} {quote}{tools}/dash_status.py{quote}"
        assert not _asks(allow, f"{status} show --root {quote}{run}{quote}")
        assert not _asks(allow, f"{status} update --root {quote}{run}{quote} --seat validator")
        assert not _asks(allow, f"{status} --help")
        assert _asks(allow, f"{status} show --root {quote}{tmp_path}/my runs/r2{quote}")
        assert _asks(allow, f"{status} show --root {quote}{tmp_path}/my{quote}")
        assert _asks(allow, f"{status} record --root {quote}{run}{quote} --seat validator")


@pytest.mark.parametrize("role", ["orchestrator", "validator"])
def test_an_agy_seat_raises_an_alarm_unasked_for_its_own_run_only(tmp_path, role):
    """Falsifier: a seat writes into another run's record with nobody asked."""
    from harness.run_record import agy_seat_settings

    tools, run = tmp_path / "tools", tmp_path / "runs" / "r1"
    allow = json.loads(agy_seat_settings("/repo", run, tools, "/py", role))["permissions"]["allow"]
    alarm = f"{tools}/escalate.py"
    what = "--level critical --key owner --summary 'Who owns this?' --question"
    for python in ("/py", "python3", "python"):
        assert not _asks(allow, f"{python} {alarm} post --root {run} {what}")
        assert not _asks(allow, f"{python} {alarm} post --help")
    for command in (
        f"/py {alarm} post --root {tmp_path}/runs/r2 {what}",
        f"/py {alarm} post --root {run}-other {what}",
        f"/py {alarm} post --root {run}/../r2 {what}",
        f"/py {alarm} post {what} --root {run}",
        f"/py {alarm} post {what}",
        f"/py {alarm} post",
        f"/py {alarm}",
        f"/py {alarm} answer --root {run} --key owner --answer yes --source chat",
        f"/py {alarm} resolve --root {run} --key owner",
        f"/py {alarm} heartbeat --root {run} --interval 600",
        f"/other/py {alarm} post --root {run} {what}",
        f"/py {tmp_path}/elsewhere/escalate.py post --root {run} {what}",
        f"/py {alarm} post --root {run} {what} && /py {alarm} resolve --root {run} --key owner",
    ):
        assert _asks(allow, command), command


@pytest.mark.parametrize("role", ["orchestrator", "validator"])
@pytest.mark.parametrize("changed", [
    {"/plain/py": "/the runtime/py"}, {"/plain/tools": "/the factory/tools"},
    {"/plain/run": "/my runs/run"},
    {"/plain/py": "/one's own/py", "/plain/tools": "/the factory/tools",
     "/plain/run": "/my runs/run"},
], ids=["interpreter", "tools", "run", "all, one with a quote"])
def test_every_agy_seat_rule_is_the_same_rule_for_paths_a_shell_would_split(role, changed):
    """Only the folders above change: a rule may also name the run by its folder's own name.
    A path's spelling changes neither what runs unasked nor what asks. Falsifier: a rule left
    unquoted, which matches nothing, or matches the first part of a path."""
    from harness.run_record import agy_seat_settings

    def rules(python, tools, run):
        settings = agy_seat_settings("/repo", Path(run), Path(tools), python, role)
        return json.loads(settings)["permissions"]["allow"]

    def moved(word):
        for plain, other in changed.items():
            if word == plain or word.startswith(f"{plain}/"):
                return other + word[len(plain):]
        return word

    plain = ["/plain/py", "/plain/tools", "/plain/run"]
    expected = {tuple(map(moved, rule)) for rule in _words(rules(*plain))}
    allow = rules(*map(moved, plain))
    assert set(_words(allow)) == expected
    for rule in expected:
        assert not _asks(allow, shlex.join(rule)), rule


@pytest.mark.parametrize("instance", [None, "a" * 48])
def test_an_agy_validator_is_told_the_status_command_it_may_run_unasked(tmp_path, instance):
    # A run from before reporting identities is told `update --run RUN`, later ones `--root`.
    from harness import dash_status
    from harness.run_record import agy_seat_settings

    run = tmp_path / "r1"
    settings = json.loads(agy_seat_settings("/repo", run, tmp_path, "/py", "validator"))
    allow = settings["permissions"]["allow"]
    told = dash_status.instruction("r1", "validator", instance=instance)
    [said] = re.findall(r"dash_status\.py (update .*?) for scrubbed", told)
    command = f"python3 {tmp_path}/dash_status.py {said}"
    for word, value in (("RUN_DIRECTORY", str(run)), ("RUN", "r1"), ("STATE", "started")):
        command = re.sub(rf"\b{word}\b", value, command)
    assert not _asks(allow, command)
    assert _asks(allow, command.replace("r1", "r2"))
    run.mkdir()
    kept = {"run_id": "r1"} | ({"dash_reporting_instance": instance} if instance else {})
    (run / "harness.json").write_text(json.dumps(kept))
    before = {path: path.is_file() and path.read_bytes() for path in tmp_path.rglob("*")}
    prepared = subprocess.run([sys.executable, dash_status.__file__, *shlex.split(command)[2:]],
                              capture_output=True, text=True, timeout=30)
    assert json.loads(prepared.stdout) == dash_status.update(
        "r1", "validator", "started", instance=instance)
    assert before == {path: path.is_file() and path.read_bytes() for path in tmp_path.rglob("*")}


def test_nothing_added_to_an_allowed_status_command_makes_it_write_or_read_another_run(tmp_path):
    # A prefix rule also admits what follows it, so the command itself must not write.
    script = Path(__file__).resolve().parents[1] / "harness" / "dash_status.py"
    root, other = tmp_path / "r1", tmp_path / "r2"
    for run in (root, other):
        run.mkdir()
        (run / "harness.json").write_text(json.dumps({"run_id": run.name}))
    report = ["record", "--root", str(root), "--seat", "validator", "--state", "completed",
              "--delivered"]

    def call(*args):
        return subprocess.run([sys.executable, str(script), *args], capture_output=True,
                              text=True, timeout=30)

    def files():
        return {path: path.is_file() and path.read_bytes() for path in tmp_path.rglob("*")}

    before = files()
    show = ["show", "--root", str(root)]
    assert call(*show).returncode == 0
    assert call("--help").returncode == 0
    for extra in (report, report[3:], ["--state", "completed"], ["--root", str(other)],
                  [f"--root={other}"], ["--root", str(other), *report], ["--", str(other)]):
        refused = call(*show, *extra)
        assert (refused.returncode, refused.stdout) == (64, ""), extra
        assert call("--help", *extra).stdout == call("--help").stdout
    for named in (["--root", str(root)], ["--run", "r1"]):
        update = ["update", *named, "--seat", "validator", "--state", "started"]
        assert json.loads(call(*update).stdout)["status"] == "in_progress"
        for extra in (["record"], ["--delivered"], ["--root", str(other)], [f"--root={other}"],
                      ["--run", "r2"], ["--run=r2"], ["--seat", "validator", *report]):
            refused = call(*update, *extra)
            assert (refused.returncode, refused.stdout) == (64, ""), (named, extra)
    assert files() == before
    assert call(*report).returncode == 0  # the same arguments, as their own command, do write
    assert files() != before


def _agy_lists(home, **lists):
    """The operator's Antigravity connection lists: shared, cli, and a repository plugin's."""
    where = {"shared": ".gemini/config", "cli": ".gemini/antigravity-cli",
             "plugin": "repo/.agents/plugins/theirs"}
    for name, content in lists.items():
        path = home / where[name] / "mcp_config.json"
        path.parent.mkdir(parents=True)
        path.write_text(content if isinstance(content, str)
                        else json.dumps({"mcpServers": content}))


def test_an_agy_seat_uses_kindex_under_the_name_the_operator_authorized(tmp_path):
    # A field run: the connection was called kindex-home, only kindex was allowed, and the
    # Orchestrator stood at "Allow calling this tool?" until the run was given up.
    from harness.run_record import agy_kindex_servers, agy_seat_settings

    mine = {"serverUrl": "https://kindex.example/mcp"}
    _agy_lists(tmp_path, shared={"kindex-home": mine, "kindex-other": {"command": "x"}},
               cli={"kindex-home": mine})
    servers, asks = agy_kindex_servers(tmp_path, tmp_path / "repo", ["kindex-home"])
    assert (servers, asks) == (["kindex-home"], [])
    allow = json.loads(agy_seat_settings("/repo", tmp_path, tmp_path, "/py", "orchestrator",
                                         servers))["permissions"]["allow"]
    assert "mcp(kindex-home/search)" in allow
    assert "mcp(kindex-home/edit)" not in allow
    assert not any(rule.startswith(("mcp(kindex-other/", "mcp(kindex/")) for rule in allow)


@pytest.mark.parametrize("lists", [
    {"shared": {"kindex": {"command": "kin-mcp"}}, "cli": {"kindex": {"command": "other"}}},
    {"shared": {"kindex": {"command": "kin-mcp"}}, "plugin": {"kindex": {"command": "other"}}},
    {"shared": {"kindex": {"command": "kin-mcp"}}, "cli": "not json"},
    {"shared": {"kindex": {"command": "kin-mcp"}}, "cli": "[]"},
    {"shared": '{"mcpServers": []}'},
    {"shared": "[" * 200_000},
    {"shared": {"kindex-home": {"command": "kin-mcp"}}},
    {"plugin": {"kindex": {"command": "kin-mcp"}}},
    {"shared": {"kindex": None}},
    {},
])
def test_a_kindex_name_that_is_not_plainly_one_connection_asks(tmp_path, lists):
    from harness.run_record import agy_kindex_servers

    _agy_lists(tmp_path, **lists)
    servers, asks = agy_kindex_servers(tmp_path, tmp_path / "repo", ["kindex"])
    assert servers == []
    assert len(asks) == 1


def test_plugins_that_cannot_be_listed_leave_every_kindex_call_asking(tmp_path, monkeypatch):
    from harness.run_record import agy_kindex_servers

    mine = {"kindex": {"command": "kin-mcp"}}
    _agy_lists(tmp_path, shared=mine, plugin=mine)
    (tmp_path / "repo/.agents/plugins/README.md").write_text("notes")
    assert agy_kindex_servers(tmp_path, tmp_path / "repo", ["kindex"]) == (["kindex"], [])
    read = os.listdir

    def refuse(path):
        if str(path).endswith(".agents/plugins"):
            raise PermissionError(13, "Permission denied", str(path))
        return read(path)

    monkeypatch.setattr(os, "listdir", refuse)
    servers, asks = agy_kindex_servers(tmp_path, tmp_path / "repo", ["kindex"])
    assert servers == []
    assert len(asks) == 1


def test_the_operator_names_their_kindex_connections_and_no_wider_rule(tmp_path):
    from harness import model_settings

    config = tmp_path / "config.toml"
    env = {"FACTORY_CONFIG": str(config)}
    config.write_text("")
    assert model_settings.kindex(env) == ["kindex"]
    config.write_text('[antigravity]\nkindex = ["kindex-home"]\n')
    assert model_settings.kindex(env) == ["kindex-home"]
    for bad in ('["*"]', '["kindex/edit)"]', '"kindex"', "[1]"):
        config.write_text(f"[antigravity]\nkindex = {bad}\n")
        with pytest.raises(ValueError, match="antigravity"):
            model_settings.kindex(env)


def test_an_agy_seat_without_prompts_is_given_no_mode_that_asks(tmp_path, monkeypatch):
    monkeypatch.setenv("FACTORY_LANE_SANDBOX", "off")
    agy = resident_command("agy", "m", "", "the task", tmp_path, settings='{"a": 1}')
    assert "--dangerously-skip-permissions" in agy
    assert "--mode" not in agy
    assert agy[agy.index("--settings") + 1] == '{"a": 1}'


def test_only_an_agy_seat_takes_seat_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("FACTORY_LANE_SANDBOX", "on")
    agy = resident_command("agy", "m", "", "the task", tmp_path, settings='{"a": 1}')
    assert agy[agy.index("--settings") + 1] == '{"a": 1}'
    assert agy[agy.index("--mode") + 1] == "accept-edits"
    assert agy[-2:] == ["--prompt-interactive", "the task"]
    assert "--settings" not in resident_command("agy", "m", "", "the task", tmp_path)
    assert "--settings" not in resident_command("claude", "m", "", "task", tmp_path,
                                                settings='{"a": 1}')


def test_agy_seat_support_probes_once_and_falls_back(tmp_path):
    from harness.run_record import agy_seat_support

    calls = tmp_path / "calls"
    for name, help_text in (("new", "--mode X --settings Y"), ("old", "--model only")):
        program = tmp_path / name
        program.write_text(f"#!/bin/sh\necho x >> {calls}\necho '{help_text}'\n")
        program.chmod(0o755)
    run = tmp_path / "run-new"
    run.mkdir()
    assert agy_seat_support(str(tmp_path / "new"), run) == ""
    assert agy_seat_support(str(tmp_path / "new"), run) == ""  # kept; not probed again
    assert calls.read_text().count("x") == 1
    old = tmp_path / "run-old"
    old.mkdir()
    assert "does not list --settings or --mode" in agy_seat_support(str(tmp_path / "old"), old)
    assert agy_seat_support(None, tmp_path / "run-none") == "agy is not on PATH"
