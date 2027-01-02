"""The user's model selection is input, not a Factory approval request."""

import json
import os
from pathlib import Path

import pytest

from harness import lane_agent, model_settings


def test_role_defaults_and_explicit_choice_precedence(tmp_path):
    config = tmp_path / "defaults.toml"
    config.write_text('[roles.coder]\nagent="claude"\nmodel="configured"\neffort="high"\n')
    env = {"HOME": str(tmp_path), "FACTORY_CONFIG": str(config)}
    assert model_settings.resolve("coder", environ=env) == {
        "agent": "claude",
        "model": "configured",
        "effort": "high",
    }
    env["FACTORY_CODER_MODEL"] = "user-model"
    assert model_settings.resolve("coder", environ=env)["model"] == "user-model"
    choice = model_settings.resolve("coder", environ=env, explicit={"model": "argument-model"})
    assert choice["model"] == "argument-model"
    assert model_settings.resolve("tester", environ=env) == {
        "agent": "codex",
        "model": "",
        "effort": "",
    }


def test_changed_cli_does_not_inherit_another_cli_model(tmp_path):
    config = tmp_path / "defaults.toml"
    config.write_text('[roles.tester]\nagent="agy"\nmodel="some-gemini"\neffort="high"\n')
    env = {"FACTORY_CONFIG": str(config)}
    assert model_settings.resolve("tester", environ=env, explicit={"agent": "codex"}) == {
        "agent": "codex",
        "model": "",
        "effort": "",
    }
    choice = model_settings.resolve(
        "tester", environ=env, explicit={"agent": "claude", "model": "assigned"}
    )
    assert choice["model"] == "assigned"


def test_claude_runs_on_factory_s_model_unless_one_is_named(tmp_path):
    """Claude Code's own default is a person's choice for their own work, never for a run."""
    config = tmp_path / "defaults.toml"
    config.write_text('[roles.coder]\nagent = "claude"\n'
                      '[roles.tester]\nagent = "claude"\nmodel = "opus"\n')
    env = {"FACTORY_CONFIG": str(config)}
    chosen, origins = model_settings.selection_with_origin("coder", environ=env)
    assert chosen["model"] == model_settings.CLAUDE_MODEL
    assert origins["model"] == ("shipped-default", False)
    assert model_settings.resolve("tester", environ=env)["model"] == "opus"


@pytest.mark.parametrize("agent, model, needed", [
    ("claude", "fable", True), ("claude", "claude-fable-5-2", True),
    ("claude", "us.anthropic.Claude-Fable-5-2[1m]", True), ("cursor-agent", "fable-5-high", True),
    ("claude", "claude-opus-5-6", False), ("claude", "opus[1m]", False),
    # A name that leaves the model to somebody else is no proof of an ordinary one.
    ("claude", "best", True), ("claude", "default", True), ("claude", "opusplan", True),
    ("claude", "arn:aws:bedrock:us-east-1:1:application-inference-profile/x", True),
    ("codex", "gpt-6.2-sol", False), ("agy", "", False), ("claude-ollama", "glm-5.3:cloud", False)])
def test_a_model_kept_for_exceptional_jobs_is_known_by_any_spelling(
        tmp_path, agent, model, needed):
    assert bool(model_settings.needs_reason(agent, model, {"HOME": str(tmp_path)})) is needed


def test_a_short_claude_name_is_the_model_it_stands_for(tmp_path):
    """The operator's settings and environment can point ``opus`` at Fable."""
    profile = tmp_path / "profile"
    profile.mkdir()
    settings = profile / "settings.json"
    env = {"HOME": str(tmp_path), "CLAUDE_CONFIG_DIR": str(profile)}
    for content, needed in (
            ({"env": {"ANTHROPIC_DEFAULT_OPUS_MODEL": "claude-fable-5-2"}}, True),
            ({"env": {"ANTHROPIC_DEFAULT_OPUS_MODEL": "claude-opus-5-5"}}, False),
            ({"env": {"ANTHROPIC_DEFAULT_SONNET_MODEL": "claude-fable-5-2"}}, False)):
        settings.write_text(json.dumps(content))
        assert bool(model_settings.needs_reason("claude", "opus", env)) is needed
        assert not model_settings.needs_reason("claude", "claude-opus-5-6", env)
    settings.write_text("{")
    assert "cannot be read" in model_settings.needs_reason("claude", "opus", env)
    settings.unlink()
    assert "claude-fable-5-2" in model_settings.needs_reason(
        "claude", "opus", {**env, "ANTHROPIC_DEFAULT_OPUS_MODEL": "claude-fable-5-2"})


@pytest.mark.parametrize(
    "content",
    ['[roles.codre]\nmodel="typo"', "[roles.coder]\nmodel=17", '[roles.coder]\nmodle="typo"'],
)
def test_bad_defaults_do_not_silently_change_selection(tmp_path, content):
    config = tmp_path / "defaults.toml"
    config.write_text(content)
    with pytest.raises(ValueError):
        model_settings.resolve("coder", environ={"FACTORY_CONFIG": str(config)})


def test_missing_explicit_config_errors_but_absent_optional_config_uses_defaults(tmp_path):
    env = {"HOME": str(tmp_path)}
    assert model_settings.resolve("orchestrator", environ=env)["agent"] == "agy"
    with pytest.raises(FileNotFoundError):
        model_settings.resolve("coder", environ={"FACTORY_CONFIG": str(tmp_path / "missing")})


def test_unknown_or_retired_names_are_not_silently_replaced(tmp_path):
    # Retirement is a provider fact: resolving defaults neither probes nor substitutes.
    for model in ("retired-version", "private/unknown", "$(touch not-executed)"):
        choice = model_settings.resolve(
            "coder", environ={"HOME": str(tmp_path)}, explicit={"model": model}
        )
        assert choice["model"] == model
    assert not (tmp_path / "not-executed").exists()


@pytest.mark.parametrize("model", ["private-model-2026", "gpt-future", ""])
def test_selected_models_need_no_family_waiver(tmp_path: Path, model: str) -> None:
    root = tmp_path / "lanes"
    for role in ("coder", "tester"):
        lane_agent.claim_seat(
            root,
            role=role,
            slot=role,
            agent_name="codex",
            model=model,
            codex_home=None,
            gap="",
            pid=os.getpid(),
        )
        lane_agent.confirm_seat(root, role=role, slot=role)
    seats = json.loads((root / "lane-seats.json").read_text())
    assert set(seats) == {"coder", "tester"}
    assert all(
        seat["model"] == model and seat["agent"] == "codex" and seat["status"] == "active"
        for seat in seats.values()
    )


def test_model_freedom_does_not_allow_confirming_another_launch(tmp_path: Path) -> None:
    lane_agent.claim_seat(
        tmp_path,
        role="coder",
        slot="coder",
        agent_name="codex",
        model="private-model",
        codex_home=None,
        gap="",
        pid=os.getpid(),
    )
    with pytest.raises(SystemExit, match="not"):
        lane_agent.confirm_seat(tmp_path, role="coder", slot="different-worker")
    lane_agent.confirm_seat(tmp_path, role="coder", slot="coder")
