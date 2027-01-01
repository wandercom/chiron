"""Public regression controls: inert launchers and receipts, never model or terminal input."""

import subprocess

import pytest

from harness import native_session


def test_literal_launcher_path_and_target_binding(tmp_path):
    directory = tmp_path / "Application + Helpers"
    directory.mkdir()
    command = directory / "cl"
    target = directory / "original"
    alternate = directory / "alternate"
    for executable in (target, alternate):
        executable.write_bytes(b"fixture only")
        executable.chmod(0o700)
    command.symlink_to(target)
    selected = native_session.resolve_launcher({"PATH": str(directory)})
    pin = list(selected.pin())
    assert native_session.retained_launcher(pin).command(["--name", "fixture"]) == [
        str(command), "--name", "fixture",
    ]
    command.unlink()
    command.symlink_to(alternate)
    with pytest.raises(ValueError, match="launcher changed"):
        native_session.retained_launcher(pin)


def test_a_launcher_is_looked_up_without_starting_a_shell(tmp_path, monkeypatch):
    # The start-up files would leave a mark, and would name a launcher, if anything read them.
    shell = tmp_path / "shell"
    shell.write_text("#!/bin/sh\n: > '" + str(tmp_path / "shell-started") + "'\n")
    shell.chmod(0o700)
    for name in (".profile", ".bash_profile", ".bashrc", ".zprofile", ".zshrc"):
        (tmp_path / name).write_text("cl() { :; }\n")
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "claude").write_text("#!/bin/sh\n")
    (tools / "claude").chmod(0o700)
    env = {"HOME": str(tmp_path), "SHELL": str(shell), "PATH": str(tools)}
    monkeypatch.setattr(subprocess, "Popen", lambda *_a, **_k: pytest.fail("a process started"))
    assert native_session.resolve_launcher(env).path == str(tools / "claude")
    with pytest.raises(ValueError, match="start-up file is not used"):
        native_session.resolve_launcher({**env, "FACTORY_CLAUDE_LAUNCHER": "cl"})
    assert not (tmp_path / "shell-started").exists()


def test_a_pin_of_a_login_shell_launcher_is_refused():
    for pin in (["cl", "login-shell", "/bin/sh", ""],
                ["cl", "login-shell-executable", "/bin/sh", "/bin/sh"]):
        with pytest.raises(ValueError):
            native_session.retained_launcher(pin)
