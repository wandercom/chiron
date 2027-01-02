"""The task must reach the native CLI as a prompt, not an allowed directory."""

import argparse
import json
import os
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
    # So did one that raised an alarm. What a person answers or is told stays theirs to change.
    assert [rule for rule in allow if "escalate.py" in rule] == [
        f"command({name} {tools / 'escalate.py'} post)" for name in ("/py", "python3", "python")]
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
    allow = json.loads(agy_seat_settings("/repo", tmp_path, tmp_path, "/py", servers))[
        "permissions"]["allow"]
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
