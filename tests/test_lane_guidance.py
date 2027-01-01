"""Background guidance for one author from its own Kindex alone (harness/lane_guidance.py).

Programs stand in for the reviewers and for Kindex. Nothing here starts a model or reads the
operator's sign-in.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "harness"))

import lane_guidance  # noqa: E402
import trusted_start  # noqa: E402


@pytest.fixture
def machine(tmp_path):
    tools = tmp_path / "tools"
    tools.mkdir()

    def install(*names, status=0, plan=True):
        for name in names:
            # Asked for its sign-in, each answers as the real one does.
            said = {"codex": "Logged in using " + ("ChatGPT" if plan else "an API key - fixture"),
                    "agy": "Authentication: " + ("Google account" if plan else "Gemini API key"),
                    }.get(name, json.dumps({
                        "loggedIn": not status, "authMethod": "claude.ai" if plan else "api_key",
                        "apiKeySource": None if plan else "/login managed key"}))
            (tools / name).write_text(
                f"#!/bin/sh\n/usr/bin/env > {tmp_path}/{name}.environment\n"
                f"echo '{said}'\nexit {0 if 'claude' in name else status}\n")
            (tools / name).chmod(0o755)

    install("tmux")
    kin = tmp_path / "kindex" / "kin"
    kin.parent.mkdir()
    kin.write_text('#!/bin/sh\necho "$*"; /usr/bin/env\n')
    kin.chmod(0o755)
    repo = tmp_path / "coder"
    repo.mkdir()
    environ = {"HOME": str(tmp_path / "operator"), "PATH": str(tools), "USER": "someone",
               "ANTHROPIC_API_KEY": "fixture-not-a-key", "KIN_SIM_COMMAND": "operators-own",
               "CODEX_HOME": str(tmp_path / "codex-home")}

    def prepare(agent="codex", home=tmp_path / "coder-kindex-home", **extra):
        return lane_guidance.prepare(kin, repo, home, agent, {**environ, **extra})

    return type("Machine", (), dict(install=staticmethod(install), prepare=staticmethod(prepare),
                                    repo=repo, home=tmp_path / "coder-kindex-home", tmp=tmp_path))


def settings(home):
    return (home / ".config" / "kindex" / "kin.yaml").read_text()


def test_the_lanes_own_program_reviews_first_and_another_stands_in(machine):
    machine.install("claude", "agy")
    assert machine.prepare("claude")["reviewer"] == "claude"
    assert machine.prepare("codex")["reviewer"] == "claude"  # no codex on this machine
    machine.install("codex")
    assert machine.prepare("codex")["reviewer"] == "codex"
    assert "backend: codex" in settings(machine.home)


def test_a_program_nobody_is_signed_in_to_is_not_a_reviewer(machine):
    machine.install("codex", "claude", status=1)
    machine.install("agy")
    assert machine.prepare("claude")["reviewer"] == "antigravity"
    machine.install("agy", status=1)
    record = machine.prepare("claude")
    assert record["reviewer"] is None and "signed in" in record["missing"]


def test_a_program_that_would_bill_a_key_is_not_a_reviewer(machine):
    """Signed in is not enough: advice runs on the operator's plan or not at all."""
    machine.install("codex", "claude", plan=False)
    machine.install("agy")
    record = machine.prepare("codex")
    assert record["reviewer"] == "antigravity"
    assert record["missing"].count("not to a plan") == 2  # said, though another was found
    machine.install("agy", plan=False)
    for choice in ("auto", "codex", "claude", "antigravity"):
        record = machine.prepare("codex", FACTORY_LANE_GUIDANCE=choice)
        assert record["reviewer"] is None and "not to a plan" in record["missing"]
        assert "enabled: false" in settings(machine.home)


def test_antigravity_set_to_a_key_in_its_own_settings_is_not_a_reviewer(machine):
    machine.install("agy")
    chosen = machine.tmp / "operator/.gemini/antigravity-cli/settings.json"
    chosen.parent.mkdir(parents=True)
    chosen.write_text('{"modelProvider": "gemini"}')
    record = machine.prepare("agy")
    assert record["reviewer"] is None and "not to a plan" in record["missing"]


def test_asking_for_a_sign_in_shows_the_program_no_key(machine):
    machine.install("codex")
    machine.prepare("codex", OPENAI_API_KEY="fixture-not-a-key")
    given = (machine.tmp / "codex.environment").read_text()
    assert f"CODEX_HOME={machine.tmp / 'codex-home'}" in given
    assert "fixture-not-a-key" not in given and "KIN_SIM_COMMAND" not in given


def test_claude_reviews_through_the_launcher_the_operator_chose(machine):
    machine.install("claude", "my-claude")
    record = machine.prepare("claude", FACTORY_CLAUDE_LAUNCHER="my-claude")
    assert record["program"].endswith("/my-claude")
    assert not (machine.tmp / "claude.environment").exists()


def test_a_wrapper_that_refuses_its_agent_is_not_a_reviewer(machine):
    machine.install("codex", status=69)
    machine.install("agy")
    assert machine.prepare("codex")["reviewer"] == "antigravity"


@pytest.mark.parametrize("choice, said", [("off", "is off"), ("gpt", "names no reviewer")])
def test_guidance_that_cannot_run_is_said_and_never_stops_the_lane(machine, choice, said):
    machine.install("codex")
    record = machine.prepare("codex", FACTORY_LANE_GUIDANCE=choice)
    assert record["reviewer"] is None and said in record["missing"]
    assert "enabled: false" in settings(machine.home)
    assert os.access(record["command"], os.X_OK)  # the hooks stay


def test_no_reviewer_under_a_boundary_that_holds_the_home(machine):
    """The reviewer needs the operator's sign-in, which such a boundary keeps out."""
    machine.install("codex")
    record = machine.prepare("codex", home=machine.repo / ".git" / "home")
    assert record["reviewer"] is None and "boundary" in record["missing"]


def test_the_hook_command_sees_this_lane_and_nothing_of_the_operators(machine):
    machine.install("codex")
    record = machine.prepare("codex")
    shown = subprocess.run([record["command"], "prompt-check"], capture_output=True, text=True,
                           check=True, env={"KINDEX_REVIEW_WORKER": "1", "PATH": "/usr/bin",
                                            "ANTHROPIC_API_KEY": "fixture-not-a-key"}).stdout
    first, *rest = shown.splitlines()
    values = dict(line.split("=", 1) for line in rest if "=" in line)
    assert first == "prompt-check"
    assert values["HOME"] == str(machine.home)
    assert values["KIN_PROJECT_PATH"] == str(machine.repo)
    assert not {"KINDEX_REVIEW_WORKER", "ANTHROPIC_API_KEY", "KIN_SIM_COMMAND"} & values.keys()
    for program in (machine.home / "review-bin").iterdir():
        assert "fixture-not-a-key" not in program.read_text()


@pytest.mark.parametrize("dialect, events", [
    ("claude", {"UserPromptSubmit", "PreToolUse", "PostToolUse", "PreCompact", "Stop"}),
    ("codex", {"SessionStart", "UserPromptSubmit", "PostToolUse"}),
    ("cursor", {"sessionStart", "beforeSubmitPrompt", "postToolUse", "afterAgentResponse"}),
    ("muse", set()),
])
def test_every_hook_runs_the_lanes_own_command(dialect, events):
    found = lane_guidance.entries(dialect, "/lane/hook-bin/kin")
    assert set(found) == events
    for entry in (entry for group in found.values() for entry in group):
        for hook in entry.get("hooks", [entry]):
            assert hook["command"].startswith("/lane/hook-bin/kin ")


def test_the_projects_rules_come_before_the_advice():
    first = {"PreToolUse": [{"hooks": ["boundary"]}]}
    joined = lane_guidance.merged(first, {"PreToolUse": [{"hooks": ["advice"]}], "Stop": [{}]})
    assert joined == {"PreToolUse": [{"hooks": ["boundary"]}, {"hooks": ["advice"]}],
                      "Stop": [{}]}
    assert first == {"PreToolUse": [{"hooks": ["boundary"]}]}


@pytest.mark.parametrize("answer, advised", [
    ('{"ok": true, "context": " back to the goal "}', "back to the goal"),
    ('{"ok": false, "context": "x"}', ""), ("not json", ""), ("[]", ""),
])
def test_a_hosted_session_gets_the_advice_or_nothing(tmp_path, answer, advised):
    kin = tmp_path / "kin"
    kin.write_text(f"#!/bin/sh\n/bin/cat > '{tmp_path}/asked'\nprintf '%s' '{answer}'\n")
    kin.chmod(0o755)
    assert lane_guidance.advice(str(kin), dialect="agy", session="s", workspace=tmp_path,
                                text="what was said") == advised
    asked = json.loads((tmp_path / "asked").read_text())
    assert asked["prompt"] == "what was said" and asked["cwd"] == str(tmp_path)
    assert lane_guidance.advice(str(tmp_path / "gone"), dialect="agy", session="s",
                                workspace=tmp_path, text="x") == ""


def test_the_agents_own_program_never_learns_where_the_hooks_are():
    given = trusted_start.provider_environment({lane_guidance.ENV: "/lane/hook-bin/kin",
                                                "PATH": "/usr/bin", "KEEP": "1"})
    assert lane_guidance.ENV not in given and given["KEEP"] == "1"
