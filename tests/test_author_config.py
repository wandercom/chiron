"""What a Coder or Tester leaves out of the operator's own client settings (harness/author_config).

The clients are stood in for by programs that answer as the real ones do. A launch that let an
operator's server, home instructions or another session's memory through would turn these red.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from factory_core.project_boundary import Boundary, decide
from harness import author_config, codex_lane_session, native_session, signet_hooks


def codex(folder: Path, *, features: str | None = "apps stable true\nmemories beta true\n",
          servers: object = (), obeys: bool = True) -> str:
    """A `codex` that lists what it is given, or stops where it is given None. Like the real
    one, it lists what a launch with the same options would load."""

    program = folder / "codex"
    program.write_text(f"""#!{sys.executable}
import json, sys, tomllib
given = {{"features": {features!r}, "mcp": {json.dumps(servers)!r}}}
args, said = sys.argv[1:], {{"features": {{}}, "mcp_servers": {{}}}}
while args[:1] == ["-c"]:
    for table, values in tomllib.loads(args[1]).items():
        said[table].update(values)
    args = args[2:]
if given[args[0]] in (None, "null"): sys.exit(3)
for name, entry in said["mcp_servers"].items():
    # Codex reads each entry alone, whatever else defines that server (run against 0.180.0).
    plugin = any(row.get("plugin") for row in json.loads(given["mcp"]) if row["name"] == name)
    if plugin and not {{"command", "url"}} & entry.keys():
        sys.exit(f"Error: invalid transport in `mcp_servers.{{name}}`")
if not {obeys!r}: said = {{"features": {{}}, "mcp_servers": {{}}}}
if args == ["features", "list"]:
    for line in given["features"].splitlines():
        name, *stage, on = line.split() or [""] * 2
        print(name, *stage, str(said["features"].get(name, on == "true")).lower()
              if on in ("true", "false") else on)
elif args == ["mcp", "list", "--json"]:
    rows = json.loads(given["mcp"])
    if rows == "": sys.exit()
    print(json.dumps([{{**row, **said["mcp_servers"].get(row.get("name"), {{}})}}
                      if isinstance(row, dict) else row for row in rows]
                     if isinstance(rows, list) else rows))
else: sys.exit(64)
""")
    program.chmod(0o755)
    return str(program)


def test_codex_authors_start_without_the_operators_servers_connectors_and_memory(tmp_path):
    program = codex(tmp_path, servers=[
        {"name": "kindex", "enabled": True}, {"name": "already-off", "enabled": False},
        {"name": "two words.and a dot", "enabled": True},
        {"name": "lane-kindex", "enabled": True}])
    assert author_config.codex_arguments(program, tmp_path, {}) == [
        "-c", "features.apps=false", "-c", "features.memories=false", "-c",
        'mcp_servers={"kindex"={enabled=false},"two words.and a dot"={enabled=false}}']


def test_codex_authors_start_where_a_plugin_brings_the_servers(tmp_path):
    """Both authors of a real run were refused: an entry that only said "off" for a server that
    a plugin defines stopped Codex itself."""
    program = codex(tmp_path, servers=[
        {"name": "local", "enabled": True, "plugin": True, "transport": {"type": "stdio"}},
        {"name": "hosted", "enabled": True, "plugin": True,
         "transport": {"type": "streamable_http"}}])
    assert author_config.codex_arguments(program, tmp_path, {})[-1] == (
        'mcp_servers={"local"={enabled=false,command="true"},'
        '"hosted"={enabled=false,url="http://127.0.0.1/"}}')


def test_a_refusal_says_what_codex_stopped_at(tmp_path):
    program = codex(tmp_path, servers=[{"name": "new kind", "enabled": True, "plugin": True,
                                        "transport": {"type": "carrier-pigeon"}}])
    with pytest.raises(author_config.NotConfined, match="invalid transport in .*new kind"):
        author_config.codex_arguments(program, tmp_path, {})


def test_codex_is_never_given_a_feature_it_does_not_know(tmp_path):
    """Codex stops at an unknown one, so an older or newer release would not start at all."""
    options = author_config.codex_arguments(
        codex(tmp_path, features="memories beta true\n"), tmp_path, {})
    assert options == ["-c", "features.memories=false"]


@pytest.mark.parametrize("answers, named", [
    ({"features": None, "servers": [{"name": "kindex"}]}, "`codex features list` ended with 3"),
    ({"servers": None}, "`codex mcp list --json` ended with 3"),
    # Codex ended well and said nothing that shows its wider settings are off.
    ({"features": ""}, "`codex features list` gave no list of features"),
    ({"features": "No features."}, "`codex features list` gave no list of features"),
    ({"features": "apps stable true\nmemories beta maybe"}, "gave no list of features"),
    ({"features": "web_search stable true"}, "names none of apps, memories"),
    ({"servers": ""}, "gave no list of servers"),
    ({"servers": {}}, "gave no list of servers"),
    ({"servers": {"not": "a list"}}, "gave no list of servers"),
    ({"servers": ["kindex"]}, "gave no list of servers"),
    ({"servers": [{"name": "kindex"}]}, "gave no list of servers"),
    ({"servers": [{"enabled": True}]}, "gave no list of servers"),
    ({"servers": [{"name": "kindex", "enabled": True}], "obeys": False},
     "keeps 'apps', 'memories', 'kindex' on"),
])
def test_an_author_does_not_start_where_codex_cannot_show_what_it_loads(tmp_path, answers, named):
    with pytest.raises(author_config.NotConfined, match="None was started") as refused:
        author_config.codex_arguments(codex(tmp_path, **answers), tmp_path, {})
    assert named in str(refused.value)


def test_codex_is_asked_where_the_lane_will_run(tmp_path):
    program = codex(tmp_path)
    asked = []
    author_config.codex_arguments(program, tmp_path, {},
                                  within=lambda argv: asked.append(argv) or argv)
    assert asked[:2] == [[program, "features", "list"], [program, "mcp", "list", "--json"]]
    assert len(asked) == 4


@pytest.mark.parametrize("answers", [
    {"servers": None}, {"servers": ""}, {"servers": {}}, {"features": ""},
    {"features": "No features."}])
def test_a_recorded_codex_lane_that_cannot_be_confined_starts_no_codex(
        tmp_path, monkeypatch, answers):
    """The unattended Codex lane (harness/codex_lane_session.py); the interactive one is in
    test_codex_ended_native_recovery.py."""
    program = codex(tmp_path, **answers)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "prompt").write_text("Implement the change.")
    events = tmp_path / "events.jsonl"
    with pytest.raises(ValueError, match="None was started"):
        codex_lane_session.run_turn(
            tmp_path / "prompt", tmp_path / "thread", events, [program, "exec", "-"],
            root=tmp_path, role="coder")
    assert not events.exists()


def test_a_claude_author_reads_no_instructions_or_memory_from_outside_its_project(tmp_path):
    home, project = tmp_path / "home", tmp_path / "home" / "code" / "lane"
    project.mkdir(parents=True)
    settings = author_config.claude_settings(project, {"HOME": str(home)})
    excluded = settings["claudeMdExcludes"]
    assert settings["autoMemoryEnabled"] is False
    for outside in (home / ".claude/CLAUDE.md", home / ".claude/rules/**", home / "CLAUDE.md",
                    home / "code/CLAUDE.local.md", home / "code/AGENTS.md"):
        assert str(outside) in excluded
    assert not [pattern for pattern in excluded if pattern.startswith(f"{project}/")]
    moved = author_config.claude_settings(
        project, {"HOME": str(home), "CLAUDE_CONFIG_DIR": str(tmp_path / "moved")})
    assert str(tmp_path / "moved/CLAUDE.md") in moved["claudeMdExcludes"]


def test_a_claude_author_gets_its_own_servers_only_and_a_coordinator_keeps_every_one(tmp_path):
    def start(slot, confine):
        plan = native_session.plan(
            [], launcher=native_session.Launcher("claude", "/bin/true"),
            directory=tmp_path / slot, slot=slot, name=slot, confine=confine)
        return plan.argv, json.loads(Path(
            plan.argv[plan.argv.index("--settings") + 1]).read_text())

    argv, settings = start("coder", author_config.claude_settings(tmp_path, {"HOME": "/h"}))
    assert "--strict-mcp-config" in argv and settings["claudeMdExcludes"]
    argv, settings = start("validator", None)
    assert "--strict-mcp-config" not in argv and "claudeMdExcludes" not in settings


@pytest.mark.parametrize("dialect, own, operators", [
    ("claude", "mcp__kindex__search", "mcp__claude_ai_Kindex__search"),
    ("codex", "mcp__lane-kindex__search", "mcp__kindex__search"),
    ("codex", "mcp__lane_kindex__search", "mcp__kindex__search"),
])
def test_only_the_lanes_own_server_answers_an_author(tmp_path, dialect, own, operators):
    boundary = Boundary(project=str(tmp_path), readable=(), closed=(), system=(),
                        lane_servers=author_config.lane_servers(dialect))
    assert decide(boundary, own, {"query": "x"}).allowed
    assert not decide(boundary, operators, {"query": "x"}).allowed


def test_the_lanes_kindex_keeps_its_rules_under_its_own_codex_name():
    """Rules are written for `kindex`; the lane's server carries another name in Codex."""
    shown = signet_hooks.normalize("codex", {
        "hook_event_name": "PreToolUse", "tool_name": "mcp__lane-kindex__add",
        "tool_input": {"title": "x"}, "session_id": "s", "cwd": "/"},
        {"session": "s", "project": "/"})
    assert "mcp__kindex__add" in json.dumps(shown) and "lane-kindex" not in json.dumps(shown)


def test_codex_is_asked_behind_the_lanes_own_boundary(tmp_path, monkeypatch):
    """Outside it, Codex could show other settings than the confined lane will load."""
    from harness import lane_agent, run_record

    source, clone = tmp_path / "source", tmp_path / "coder"
    source.mkdir()
    for command in (["init", "-q"], ["-c", "user.name=F", "-c", "user.email=f@example.invalid",
                                     "commit", "-q", "--allow-empty", "-m", "source"]):
        subprocess.run(["git", "-C", str(source), *command], check=True)
    subprocess.run(["git", "clone", "-q", str(source), str(clone)], check=True)
    root = run_record.create(tmp_path / "runs", "task", source, b"Implement the change.")
    calls = tmp_path / "calls"
    program = tmp_path / "codex"
    program.write_text(f'#!/bin/sh\necho "$BOUND $1" >> {calls}\nexit 3\n')
    program.chmod(0o755)
    confined = tmp_path / "confined.py"
    confined.write_text("import os, sys\nos.environ['BOUND'] = 'bound'\n"
                        "os.execv(sys.argv[1], sys.argv[1:])\n")
    monkeypatch.setattr(lane_agent.validator_boundary, "model_command",
                        lambda argv, record, role, cwd: [sys.executable, str(confined), *argv])
    monkeypatch.chdir(clone)
    (root / "prompt").write_text("Implement the change.")
    lanes = root / "tmux-lanes"
    lanes.mkdir(exist_ok=True)
    assert lane_agent.run_lane(
        [str(program)], slot="coder", log=lanes / "coder-lane.log",
        exits=lanes / "coder-exits.jsonl", prompt=root / "prompt",
        session_agent="codex-interactive", session_file=lanes / "coder-thread-id",
        persistent=True, run_root=root) == 70
    assert calls.read_text().splitlines() == ["bound features"]
