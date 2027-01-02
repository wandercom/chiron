"""Regression for the Ollama Validator settings in README.md, "Choosing models".

Startup and route-status must agree on the model and the source of that choice.
Only the coordinator tests allow a model lookup, recorded by a synthetic Ollama.
No resident command is run.
"""

import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from harness.model_settings import (
    RouteSelectionError,
    resident_program,
    resolve,
    selection_with_origin,
)
from tests.test_coordinator_startup import launch as launch

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def validator_env(tmp_path):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    return {
        "HOME": str(home),
        "FACTORY_VALIDATOR_AGENT": "ollama",
        "FACTORY_VALIDATOR_OLLAMA_MODEL": "fixture:small",
    }


def assert_selection(env, explicit, model, origin):
    # Each consumer must work without the other first populating a model in its inputs.
    chosen = resolve("validator", explicit=explicit.copy(), environ=env.copy())
    selection, origins = selection_with_origin("validator", explicit=explicit, environ=env)
    assert chosen["agent"] == selection["agent"] == "ollama"
    assert chosen["model"] == selection["model"] == model
    assert origins["model"] == (origin, False)
    return chosen


def test_documented_model_reaches_the_validator_command(validator_env, tmp_path):
    chosen = assert_selection(validator_env, {}, "fixture:small", "environment")
    assert resident_program(chosen["agent"], chosen["model"]) == "ollama"
    # The command builder reads FACTORY_LANE_SANDBOX from the process. Give it
    # the same synthetic environment as the resolver, even on a configured host.
    result = run_cli(
        tmp_path,
        validator_env,
        "-c",
        """
import json
from pathlib import Path
from harness.model_settings import resolve
from harness.run_record import resident_command

print(json.dumps(resident_command(**resolve("validator"), prompt="task", root=Path.cwd())))
""",
    )
    assert result.returncode == 0, result.stderr
    argv = json.loads(result.stdout)
    assert argv[0] == "ollama"
    assert argv[argv.index("--model") + 1] == "fixture:small"


@pytest.mark.parametrize(
    "explicit, extra, model, origin",
    [
        ({"model": "argument:large"}, {}, "argument:large", "explicit-run"),
        ({}, {"FACTORY_VALIDATOR_MODEL": "generic:medium"}, "generic:medium", "environment"),
        ({"model": ""}, {}, "", "explicit-run"),
        ({}, {"FACTORY_VALIDATOR_MODEL": ""}, "", "environment"),
        # Repeating the current agent is not a switch that resets a generic choice.
        ({"agent": "ollama"}, {"FACTORY_VALIDATOR_MODEL": "same:tag"}, "same:tag", "environment"),
        ({"agent": "ollama"}, {"FACTORY_VALIDATOR_MODEL": ""}, "", "environment"),
    ],
    ids=["explicit-model", "generic-model", "explicit-clear", "generic-clear",
         "same-agent-model", "same-agent-clear"],
)
def test_dedicated_model_cannot_replace_a_choice_or_clear(
    validator_env, explicit, extra, model, origin
):
    chosen = assert_selection({**validator_env, **extra}, explicit, model, origin)
    if model == "":
        with pytest.raises(RouteSelectionError) as refusal:
            resident_program(chosen["agent"], chosen["model"])
        assert refusal.value.code == "invalid-selection"


@pytest.mark.parametrize(
    "agent_in_env, dedicated",
    [
        (True, "namespace/fixture.v2:tiny-1"),
        (False, "fixture:small"),
        (False, ""),
        # The environment owns the choice even if its value matches the local default.
        (False, "local:default"),
    ],
    ids=["env-agent", "configured-agent", "clear-configured-model", "same-tag-new-origin"],
)
def test_environment_choice_beats_a_local_ollama_default(
    validator_env, tmp_path, agent_in_env, dedicated
):
    # README.md:101 gives environment values precedence over local defaults.
    # An empty choice must not resurrect a model from the configuration file.
    config = tmp_path / "config.toml"
    config.write_text('[roles.validator]\nagent = "ollama"\nmodel = "local:default"\n')
    validator_env["FACTORY_CONFIG"] = str(config)
    if not agent_in_env:
        del validator_env["FACTORY_VALIDATOR_AGENT"]
    del validator_env["FACTORY_VALIDATOR_OLLAMA_MODEL"]
    assert_selection(validator_env, {}, "local:default", "local-config")
    validator_env["FACTORY_VALIDATOR_OLLAMA_MODEL"] = dedicated
    assert_selection(validator_env, {}, dedicated, "environment")


def test_explicit_switch_to_ollama_keeps_its_model_and_drops_codex_effort(validator_env):
    # README.md:111,132. Only the effort belongs to the previous adapter.
    validator_env.update(FACTORY_VALIDATOR_AGENT="codex", FACTORY_VALIDATOR_EFFORT="high")
    chosen = assert_selection(validator_env, {"agent": "ollama"}, "fixture:small", "environment")
    assert chosen["effort"] == ""


@pytest.fixture
def codex_env(validator_env):
    # The switch regression needs a *present* generic choice owned by the old agent.
    return {
        **validator_env,
        "FACTORY_VALIDATOR_AGENT": "codex",
        "FACTORY_VALIDATOR_MODEL": "gpt-fixture",
    }


@pytest.mark.parametrize(
    "explicit, model, origin",
    [
        ({"agent": "ollama"}, "fixture:small", "environment"),
        ({"agent": "ollama", "model": "argument:large"}, "argument:large", "explicit-run"),
        ({"agent": "ollama", "model": ""}, "", "explicit-run"),
    ],
    ids=["discard-codex-model", "replace-on-switch", "clear-on-switch"],
)
def test_switch_discards_codex_model_and_honors_the_new_choice(codex_env, explicit, model, origin):
    # README.md "Choosing models" and the switch finding. A reset does not
    # veto the new agent's setting, but a model supplied with --agent does.
    assert_selection(codex_env, explicit, model, origin)


@pytest.mark.parametrize(
    "role, agent",
    [
        ("validator", "codex"),
        ("orchestrator", "ollama"),
        ("coder", "codex-ollama"),
        ("tester", "claude-ollama"),
    ],
)
def test_other_routes_ignore_the_validator_ollama_setting(validator_env, role, agent):
    validator_env[f"FACTORY_{role.upper()}_AGENT"] = agent
    chosen = resolve(role, explicit={}, environ=validator_env.copy())
    selection, origins = selection_with_origin(role, explicit={}, environ=validator_env)
    assert chosen["agent"] == selection["agent"] == agent
    assert chosen["model"] == selection["model"] == ""
    # Ignoring the setting must also leave the original model provenance intact.
    del validator_env["FACTORY_VALIDATOR_OLLAMA_MODEL"]
    _, original = selection_with_origin(role, explicit={}, environ=validator_env)
    assert origins["model"] == original["model"]


def run_cli(tmp_path, env, *args, executable=True):
    # The only executable on PATH records any attempt to invoke a provider.
    program = tmp_path / "ollama"
    sentinel = b'#!/bin/sh\n: > "$0.called"\nexit 97\n'
    if executable:
        program.write_bytes(sentinel)
        program.chmod(0o700)
    result = subprocess.run(
        [sys.executable, "-B", "-P", *args],
        cwd=env["HOME"],
        env={**env, "PATH": str(tmp_path), "PYTHONPATH": str(ROOT)},
        capture_output=True,
        timeout=10,
        check=False,
    )
    files = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert files == ({program: sentinel} if executable else {})
    return result


@pytest.mark.parametrize(
    "args, generic, expected",
    [
        ((), None, b"ollama\0fixture:small\0\0"),
        (("--model", "argument:large"), "generic:medium", b"ollama\0argument:large\0\0"),
        (("--model", ""), "generic:medium", b"ollama\0\0\0"),
        (("--agent", "codex"), None, b"codex\0\0\0"),
    ],
    ids=["documented-model", "override-both", "clear-both", "switch-to-codex"],
)
def test_startup_cli_preserves_the_model_and_nul_framing(
    validator_env, tmp_path, args, generic, expected
):
    if generic is not None:
        validator_env["FACTORY_VALIDATOR_MODEL"] = generic
    result = run_cli(
        tmp_path, validator_env, ROOT / "harness/model_settings.py", "validator", *args
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == expected


def test_startup_cli_uses_the_ollama_model_after_a_codex_model_reset(codex_env, tmp_path):
    result = run_cli(
        tmp_path, codex_env, ROOT / "harness/model_settings.py", "validator", "--agent", "ollama"
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == b"ollama\0fixture:small\0\0"


@pytest.mark.parametrize("switch", [False, True], ids=["as-configured", "switch-from-codex"])
@pytest.mark.parametrize(
    "model, executable, status, routing, reason",
    [
        ("fixture:small", True, 0, "compatible", None),
        ("fixture:small", False, 1, "refused", "executable-missing"),
        ("bad model", True, 1, "refused", "invalid-selection"),
    ],
)
def test_route_status_reports_selection_and_refusals_without_launching(
    validator_env, codex_env, tmp_path, model, executable, status, routing, reason, switch
):
    env = codex_env if switch else validator_env
    env["FACTORY_VALIDATOR_OLLAMA_MODEL"] = model
    args = ("-m", "factory_runtime.cli", "route-status", "--json", "--role", "validator")
    if switch:
        args += ("--agent", "ollama")
    result = run_cli(tmp_path, env, *args, executable=executable)
    assert result.returncode == status, (result.stdout, result.stderr)
    receipt = json.loads(result.stdout)
    assert receipt["effects"] == {"provider_turns": 0, "writes": 0, "authority_granted": False}
    (route,) = receipt["routes"]
    assert route["role"] == "validator"
    assert route["routing"] == routing
    assert route["reason"] == reason
    assert route["selection"]["agent"]["value"] == "ollama"
    field = route["selection"]["model"]
    assert field["origin"] == "environment"
    assert field["reset_by_agent"] is False
    if reason == "invalid-selection":
        assert field["redacted"] is True
        assert field["value"] is None
    else:
        assert field["value"] == model
        assert field["redacted"] is False
        assert route["executable"]["name"] == "ollama"
        assert route["executable"]["path"] == (str(tmp_path / "ollama") if executable else None)


@pytest.mark.parametrize("dedicated, reset", [(None, True), ("", False)], ids=["absent", "clear"])
def test_route_status_distinguishes_agent_reset_from_intentional_clear(
    validator_env, tmp_path, dedicated, reset
):
    # README.md:111,132. Switching from the default Codex resets the model.
    # An explicitly empty Ollama choice has the same value but supersedes that reset.
    if dedicated is None:
        del validator_env["FACTORY_VALIDATOR_OLLAMA_MODEL"]
    else:
        validator_env["FACTORY_VALIDATOR_OLLAMA_MODEL"] = dedicated
    chosen, origins = selection_with_origin("validator", environ=validator_env)
    assert chosen["model"] == resolve("validator", environ=validator_env)["model"] == ""
    assert origins["model"] == ("environment", reset)

    args = ("-m", "factory_runtime.cli", "route-status", "--json", "--role", "validator")
    result = run_cli(tmp_path, validator_env, *args)
    assert result.returncode == 1, (result.stdout, result.stderr)
    (route,) = json.loads(result.stdout)["routes"]
    assert route["reason"] == "invalid-selection"
    field = route["selection"]["model"]
    assert field["value"] == ""
    assert field["origin"] == "environment"
    assert field["reset_by_agent"] is reset


def start_coordinator(launch, env, *, available=True):
    # Reuse the synthetic run and binaries only. Exercise the real start CLI,
    # including its availability check, with no tmux server or resident processes.
    root, _, binary, *_ = launch
    log = binary / "startup.jsonl"
    log.touch()
    for name, status in (("ollama", 0 if available else 1), ("tmux", 0)):
        program = binary / name
        program.write_text(
            f"#!{sys.executable}\n"
            "import json, sys\n"
            "if 'has-session' in sys.argv: sys.exit(1)\n"
            f"with open({str(log)!r}, 'a') as out:\n"
            f"    print(json.dumps([{name!r}, *sys.argv[1:]]), file=out)\n"
            f"sys.exit({status})\n"
        )
        program.chmod(0o700)
    # A fresh fixture run has no prior processes to wait for.
    (binary / "ps").write_text("#!/bin/sh\nexit 0\n")
    (binary / "ps").chmod(0o700)
    result = subprocess.run(
        [sys.executable, "-B", "-P", "-m", "harness.run_record", "start",
         "--runs", root.parent, "--run", root.name],
        env={**env, "PATH": f"{binary}:/usr/bin:/bin", "PYTHONPATH": str(ROOT)},
        cwd=env["HOME"],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    actions = [
        call for call in calls
        if call[0] == "ollama" or "new-session" in call or "new-window" in call
    ]
    return result, actions


@pytest.mark.parametrize(
    "generic, expected", [(None, "fixture:small"), ("generic:medium", "generic:medium")],
    ids=["dedicated", "generic-wins"],
)
def test_coordinator_checks_and_launches_the_same_validator_model(
    validator_env, launch, generic, expected
):
    if generic is not None:
        validator_env["FACTORY_VALIDATOR_MODEL"] = generic
    result, actions = start_coordinator(launch, validator_env)
    assert result.returncode == 0, result.stderr
    assert actions[0] == ["ollama", "show", expected]
    assert all(call[0] == "tmux" for call in actions[1:])
    # Check the executable arguments in the actual Validator launcher. The
    # model could also appear in a prompt or environment without being used.
    root, _, binary, *_ = launch
    (validator,) = [w for w in actions[1:] if "-n" in w and w[w.index("-n") + 1] == "validator"]
    launcher = Path(shlex.split(validator[-1])[-1])
    assert launcher.parent == root / "validator"
    words = shlex.split(launcher.read_text(), comments=True)
    command = words[words.index("--") + 1:]
    assert command[:5] == [str(binary / "ollama"), "launch", "codex", "--model", expected]
    assert command.count("--model") == 1


def test_coordinator_refuses_unavailable_dedicated_model_without_downloading(validator_env, launch):
    result, actions = start_coordinator(launch, validator_env, available=False)
    assert result.returncode == 70, result.stderr
    assert "never downloads models" in result.stderr
    assert "fixture:small" in result.stderr
    assert actions == [["ollama", "show", "fixture:small"]]


def test_coordinator_respects_generic_clear_before_checking_availability(validator_env, launch):
    validator_env["FACTORY_VALIDATOR_MODEL"] = ""
    result, actions = start_coordinator(launch, validator_env)
    assert result.returncode == 70, result.stderr
    assert "ollama requires an explicit installed model" in result.stderr
    assert actions == []


@pytest.mark.parametrize("setting", ["FACTORY_VALIDATOR_OLLAMA_MODEL", "FACTORY_VALIDATOR_MODEL"])
def test_coordinator_rejects_invalid_model_before_any_probe(validator_env, launch, setting):
    # The same syntax guard applies to either source, even when another model is available.
    validator_env[setting] = "bad model"
    result, actions = start_coordinator(launch, validator_env)
    assert result.returncode == 70, result.stderr
    message = result.stderr.lower()
    assert "invalid" in message and "model" in message
    assert "bad model" not in result.stdout + result.stderr
    assert actions == []
