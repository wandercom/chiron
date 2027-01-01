"""What a Coder or Tester leaves out of the operator's own client settings (harness/author_config).

The clients are stood in for by programs that answer as the real ones do. A launch that let an
operator's server, home instructions or another session's memory through would turn these red.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from factory_core.project_boundary import Boundary, decide
from harness import author_config, native_session, signet_hooks


def codex(folder: Path, *, features: str | None = "apps stable true\nmemories beta true\n",
          servers: object = ()) -> str:
    """A `codex` that lists what it is given, or stops where it is given None."""

    answers = {"features list": features,
               "mcp list --json": None if servers is None else json.dumps(servers)}
    program = folder / "codex"
    program.write_text(
        f"#!{sys.executable}\nimport sys\nanswer = {answers!r}[' '.join(sys.argv[1:])]\n"
        "sys.exit(3) if answer is None else print(answer)\n")
    program.chmod(0o755)
    return str(program)


def test_codex_authors_start_without_the_operators_servers_connectors_and_memory(tmp_path):
    program = codex(tmp_path, servers=[
        {"name": "kindex", "enabled": True}, {"name": "already-off", "enabled": False},
        {"name": "lane-kindex", "enabled": True}])
    options, left = author_config.codex_arguments(program, tmp_path, {})
    assert options == ["-c", "features.apps=false", "-c", "features.memories=false",
                       "-c", "mcp_servers.kindex.enabled=false"]
    assert left == []


def test_codex_is_never_given_a_feature_it_does_not_know(tmp_path):
    """Codex stops at an unknown one, so an older or newer release would not start at all."""
    options, left = author_config.codex_arguments(
        codex(tmp_path, features="memories beta true\n"), tmp_path, {})
    assert options == ["-c", "features.memories=false"] and left == []


@pytest.mark.parametrize("answers, named", [
    ({"features": None, "servers": [{"name": "kindex"}]}, "connectors and memory"),
    ({"servers": None}, "MCP servers"),
    ({"servers": {"not": "a list"}}, "MCP servers"),
    ({"servers": [{"name": "two words", "enabled": True}]}, "two words"),
])
def test_what_codex_keeps_is_said_and_the_rest_is_still_left_out(tmp_path, answers, named):
    options, left = author_config.codex_arguments(codex(tmp_path, **answers), tmp_path, {})
    assert len(left) == 1 and named in left[0]
    assert options


def test_codex_is_asked_where_the_lane_will_run(tmp_path):
    program = codex(tmp_path)
    asked = []
    author_config.codex_arguments(program, tmp_path, {},
                                  within=lambda argv: asked.append(argv) or argv)
    assert asked == [[program, "features", "list"], [program, "mcp", "list", "--json"]]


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
