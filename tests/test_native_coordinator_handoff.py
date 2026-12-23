"""Author-side inert checks for the coordinator's frozen native handoff."""
import hashlib
import importlib
import json
import os
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

from harness import native_session, run_record


@pytest.mark.parametrize("directory", ["tools with spaces", "tools+version"])
def test_literal_native_launcher_and_pin_are_argv(tmp_path, directory):
    path = tmp_path / directory
    path.mkdir()
    executable = path / "cl"
    executable.write_text("#!/bin/sh\nexit 99\n")
    executable.chmod(0o700)
    chosen = native_session.resolve_launcher({"PATH": str(path)})
    assert chosen.path == str(executable)
    pin = [chosen.name, chosen.via, chosen.path, str(executable.resolve())]
    assert native_session.retained_launcher(pin).command(["literal argument"]) == [
        str(executable), "literal argument",
    ]
    assert native_session.resolve_launcher(
        {"FACTORY_CLAUDE_LAUNCHER": str(executable)},
    ).path == str(executable)
    executable.unlink()
    with pytest.raises(ValueError, match="launcher changed"):
        native_session.retained_launcher(pin)


def test_discovery_uses_seat_context_and_caches_one_bounded_probe(tmp_path, monkeypatch):
    executable = tmp_path / "claude"
    executable.write_text("#!/bin/sh\nexit 99\n")
    executable.chmod(0o700)
    for key in ("FACTORY_CLAUDE_LAUNCHER",):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USER", "fixture-user")
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("SHELL", "/bin/sh")
    monkeypatch.setattr(run_record, "tmux_command", lambda _doc: ["/fixture/tmux"])
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fixture-not-a-key")
    monkeypatch.setenv("GH_TOKEN", "fixture-not-a-token")
    doc = {"tmux_socket": "fixture", "log": "on", "system_one_profile": False}
    choices = {"validator": {"agent": "claude", "model": "fixture", "effort": "high"}}
    seat_env = run_record._coordinator_seat_env(
        tmp_path, doc, tmp_path / "resources", choices, "claude", "", False,
    )
    calls = []

    def shell_probe(command, **kwargs):
        assert command[-1] == "cl"
        assert kwargs["env"] == seat_env
        assert kwargs["env"]["USER"] == "fixture-user"
        assert kwargs["env"]["FACTORY_HOME"] == str(tmp_path / "resources")
        assert kwargs["env"]["FACTORY_VALIDATOR_MODEL"] == "fixture"
        assert "ANTHROPIC_API_KEY" not in kwargs["env"] and "GH_TOKEN" not in kwargs["env"]
        assert kwargs["cwd"] == tmp_path
        assert 0 < kwargs["timeout"] <= 5
        calls.append(command)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", shell_probe)
    cache = {}
    results = [run_record._coordinator_launcher(
        str(executable), "", False, tmp_path, lambda: 5.0, cache, seat_env=seat_env,
    ) for _ in range(5)]
    assert len(calls) == 1 and results[0][0:3] == ("cl", "login-shell", "/bin/sh")
    assert results == [results[0]] * 5
    with pytest.raises(ValueError, match="expired"):
        run_record._coordinator_launcher(str(executable), "", False, tmp_path,
                                         lambda: 0.0, cache, seat_env=seat_env)


@pytest.mark.parametrize("state", ["observed", "queued", "changed-prompt"])
def test_coordinator_wrapper_refuses_lost_delivery_before_native_process(
    tmp_path, monkeypatch, state,
):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "harness"))
    lane_agent = importlib.import_module("lane_agent")
    native = importlib.import_module("native_session")
    slot = "validator"
    session = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    directory = tmp_path / slot
    directory.mkdir()
    executable = tmp_path / "launcher + pinned"
    executable.write_text("#!/bin/sh\nexit 99\n")
    executable.chmod(0o700)
    prompt = directory / "initial-prompt.txt"
    prompt.write_text("fixture")
    marker = tmp_path / f"{slot}-session-id"
    marker.write_text(session)
    proof = directory / "handoff-factory-ready-validator-0000000000000000.json"
    raw = json.dumps({
        "schema": "factory-native-handoff/1", "root": str(tmp_path.resolve()),
        "slot": slot, "session_id": session,
        "prompt_sha256": hashlib.sha256(b"fixture").hexdigest(),
        "launcher": [executable.name, "executable", str(executable), str(executable.resolve())],
        "delivery": {"session_id": session, "deliveries": {
            "initial": {"state": "queued" if state == "changed-prompt" else state,
                        "message_id": "initial"},
        }},
    }).encode()
    proof.write_bytes(raw)
    proof.chmod(0o600)
    if state == "changed-prompt":
        prompt.write_text("changed fixture")

    def forbidden(*_args, **_kwargs):
        pytest.fail("native process or repeated profile discovery was attempted")

    monkeypatch.setattr(native, "Terminal", forbidden)
    monkeypatch.setattr(native, "resolve_launcher", forbidden)
    log = tmp_path / "seat.log"
    result = lane_agent.run_lane(
        ["claude", "--resume", session], slot=slot, log=log,
        exits=tmp_path / f"{slot}-exits.jsonl", prompt=prompt,
        session_agent="claude", session_file=marker, plan_only=True,
        persistent=True, run_root=tmp_path, coordinator_proof=proof,
        coordinator_proof_sha=hashlib.sha256(raw).hexdigest(),
    )
    assert result != 0
    expected = ("retained coordinator prompt changed before native delivery"
                if state == "changed-prompt" else
                "retained coordinator delivery proof changed or disappeared")
    assert expected in log.read_text()


def test_handoff_digest_and_delivery_identity_are_checked(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "harness"))
    lane = importlib.import_module("persistent_lane")
    directory = tmp_path / "validator"
    directory.mkdir()
    proof = directory / "handoff-factory-ready-validator-0000000000000000.json"
    proof.write_text("{}")
    proof.chmod(0o600)
    with pytest.raises(ValueError, match="handoff changed"):
        lane.read_coordinator_handoff(tmp_path, "validator", proof, "0" * 64)
    prior = {"session_id": "same", "deliveries": {
        "initial": {"state": "queued", "message_id": "initial"},
        "later": {"state": "observed", "token": "one", "text": "not forwarded"},
    }}
    witness = lane.delivery_witness(prior)
    assert "text" not in witness["deliveries"]["later"]
    good = {"session_id": "same", "deliveries": {
        "initial": {"state": "submitted", "message_id": "initial"},
        "later": {"state": "observed", "token": "one"},
    }}
    assert lane.delivery_progress(witness, good)
    good["deliveries"]["later"]["token"] = "different"
    assert not lane.delivery_progress(witness, good)


@pytest.mark.parametrize("shell_name, options", [("bash", ["--noprofile", "--norc"]),
                                                  ("zsh", ["-f"])])
def test_retained_function_rechecks_kind_in_execution_shell(shell_name, options, tmp_path):
    # Use trusted system locations, not the developer's PATH or the fake launcher PATH.
    shell = shutil.which(shell_name, path=os.defpath)
    if shell is None and shell_name == "zsh":
        pytest.skip("zsh is not installed in this runner's system shell directories")
    assert shell is not None, "the mandatory bash execution-shell control requires bash"
    executable = tmp_path / "cl"
    executable.write_text("#!/bin/sh\nprintf 'unexpected executable'\n")
    executable.chmod(0o700)
    launcher = native_session.Launcher("cl", "login-shell", shell=shell)
    script = launcher.command(["literal argument"])[3]
    env = {"PATH": str(tmp_path), "HOME": str(tmp_path)}
    changed = subprocess.run([shell, *options, "-c", script, "cl", "literal argument"],
                             env=env, capture_output=True, text=True)
    assert changed.returncode != 0
    assert not changed.stdout
    good = subprocess.run([shell, *options, "-c",
                           'cl(){ printf "%s" "$1"; }; ' + script, "cl", "literal argument"],
                          env=env, capture_output=True, text=True)
    assert good.returncode == 0
    assert good.stdout == "literal argument"


def test_exact_prompt_bytes_at_consumption(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "harness"))
    lane = importlib.import_module("lane_agent")
    prompt = tmp_path / "initial-prompt.txt"
    raw = b"fixture\n"
    prompt.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    assert lane.argv_prompt(prompt, tmp_path, expected_sha256=digest) == raw.decode()
    prompt.write_bytes(b"fixture\r\n")
    with pytest.raises(ValueError, match="prompt changed"):
        lane.argv_prompt(prompt, tmp_path, expected_sha256=digest)


@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.parametrize("relative", [False, True])
@pytest.mark.parametrize("shell_name, options", [("bash", ["--noprofile", "--norc"]),
                                                  ("zsh", ["-f"])])
def test_login_profile_path_executable_retains_kind_and_target(
    tmp_path, explicit, relative, shell_name, options,
):
    # Only an inert shell fixture sources this private test file. Neither login
    # discovery nor execution can source the operator's real profile.
    shell_path = shutil.which(shell_name, path=os.defpath)
    if shell_path is None and shell_name == "zsh":
        pytest.skip("zsh is not installed in this runner's system shell directories")
    assert shell_path is not None
    profile = tmp_path / "profile"
    shell = tmp_path / "shell"
    prefix = shlex.join([shell_path, *options, "-c"])
    shell.write_text(
        "#!/bin/sh\nscript=$3; shift 3\n"
        f'exec {prefix} ' + '\' . "$SYNTHETIC_PROFILE"; \'"$script" "$@"\n'
    )
    shell.chmod(0o700)
    home = tmp_path / "home"
    home.mkdir()
    direct = tmp_path / "direct"
    direct.mkdir()
    hidden = tmp_path / "profile bin + hidden"
    hidden.mkdir()
    alternate = tmp_path / "other-bin"
    alternate.mkdir()
    for executable, text in ((direct / "claude", "wrong fallback"),
                             (hidden / "cl", "correct profile"),
                             (alternate / "cl", "wrong profile path")):
        executable.write_text(f"#!/bin/sh\nprintf '%s %s' '{text}' \"$1\"\n")
        executable.chmod(0o700)
    def select(directory):
        if relative:
            # The shell starts in home, then the login profile changes cwd. A
            # relative lookup must resolve here, never against the wrapper cwd.
            profile.write_text(f'cd {shlex.quote(str(tmp_path))}\n'
                               f'export PATH="./{directory.name}:$PATH"\n')
        else:
            profile.write_text(f'export PATH="{directory}:$PATH"\n')

    select(hidden)
    env = {"HOME": str(home), "SHELL": str(shell), "PATH": str(direct),
           "SYNTHETIC_PROFILE": str(profile)}
    if explicit:
        env["FACTORY_CLAUDE_LAUNCHER"] = "cl"
    chosen = native_session.resolve_launcher(env, timeout=2, cwd=home)
    assert chosen.via == "login-shell-executable"
    assert chosen.path == str(hidden / "cl")
    retained = native_session.retained_launcher(list(chosen.pin()))
    command = retained.command(["argument"])
    correct = subprocess.run(command, env=env, capture_output=True, text=True, timeout=2, cwd=home)
    assert correct.returncode == 0 and correct.stdout == "correct profile argument"
    select(alternate)
    changed = subprocess.run(command, env=env, capture_output=True, text=True, timeout=2, cwd=home)
    assert changed.returncode != 0 and not changed.stdout
    if relative:
        # Even keeping the same relative PATH string cannot switch the executable
        # by changing the login shell's cwd.
        other_root = tmp_path / "other-root"
        other = other_root / hidden.name
        other.mkdir(parents=True)
        shutil.copy2(alternate / "cl", other / "cl")
        profile.write_text(f'cd {shlex.quote(str(other_root))}\n'
                           f'export PATH="./{hidden.name}:$PATH"\n')
        changed_cwd = subprocess.run(
            command, env=env, capture_output=True, text=True, timeout=2, cwd=home,
        )
        assert changed_cwd.returncode != 0 and not changed_cwd.stdout
    profile.write_text('cl(){ printf "wrong function"; }\n')
    changed_kind = subprocess.run(
        command, env=env, capture_output=True, text=True, timeout=2, cwd=home,
    )
    assert changed_kind.returncode != 0 and not changed_kind.stdout
    select(hidden)
    (hidden / "cl").unlink()
    (hidden / "cl").symlink_to(alternate / "cl")
    with pytest.raises(ValueError, match="launcher|executable changed"):
        native_session.retained_launcher(list(chosen.pin()))
    changed_target = subprocess.run(
        command, env=env, capture_output=True, text=True, timeout=2, cwd=home,
    )
    assert changed_target.returncode != 0 and not changed_target.stdout
