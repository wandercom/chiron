"""The task must reach the native CLI as a prompt, not an allowed directory."""

import argparse
import json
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
    settings = json.loads(agy_seat_settings("/repo", tmp_path / "run", tools, "/py"))
    assert settings["trustedWorkspaces"] == ["/repo", str(tmp_path / "run")]
    allow = settings["permissions"]["allow"]
    assert f"command(/py {tools / 'dispatcher.py'})" in allow
    assert f"command(bash {tools / 'tmux_lane_message.sh'})" in allow
    assert sorted(rule for rule in allow if rule.startswith("mcp(")) == sorted(
        f"mcp(kindex/{tool})" for tool in AGY_SEAT_KINDEX_TOOLS)
    assert not {"edit", "supersede", "invalidate", "ingest"} & set(AGY_SEAT_KINDEX_TOOLS)
    # A field run stopped at these two, with nobody at the pane.
    assert f"command(/py {tools / 'dash_status.py'})" in allow
    assert "command(kin search)" in allow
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


def test_an_agy_seat_may_read_kindex_under_every_name_it_is_listed_by(tmp_path):
    # A field run stopped for good at "kindex-home/search: Allow calling this tool?": the
    # seat's settings stand in for the saved ones, and they allowed only a server "kindex".
    from harness.run_record import agy_kindex_servers, agy_seat_settings

    agy = tmp_path / "agy"
    agy.write_text("""#!/bin/sh
[ "$*" = "mcp list" ] || exit 9
echo 'NAME         TYPE   STATUS   COMMAND/URL'
echo 'kindex       http   enabled  https://kindex.example/mcp'
echo 'kindex-home  http   enabled  https://kindex.example/home'
echo 'notes        stdio  enabled  kindex-notes'
echo 'kindexer)    stdio  enabled  x'
""")
    agy.chmod(0o755)
    servers = agy_kindex_servers(str(agy))
    assert servers == ("kindex", "kindex-home")
    allow = json.loads(agy_seat_settings("/repo", tmp_path, tmp_path, "/py", servers))[
        "permissions"]["allow"]
    assert {"mcp(kindex/search)", "mcp(kindex-home/search)"} <= set(allow)
    assert not any("/edit)" in rule or "notes" in rule for rule in allow)
    # Antigravity that cannot say keeps what the seat always allowed.
    assert agy_kindex_servers(str(tmp_path / "gone")) == ("kindex",)
    agy.write_text("#!/bin/sh\nexit 1\n")
    assert agy_kindex_servers(str(agy)) == ("kindex",)


def test_an_agy_seat_told_to_ask_nothing_is_given_no_mode_that_asks(tmp_path, monkeypatch):
    monkeypatch.setenv("FACTORY_LANE_SANDBOX", "off")
    agy = resident_command("agy", "m", "", "the task", tmp_path, settings='{"a": 1}')
    assert "--dangerously-skip-permissions" in agy and "--mode" not in agy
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
