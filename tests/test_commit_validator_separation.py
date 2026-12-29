"""Each way a builder could be the Validator is seen in the file system and process table.

Real files, sockets and processes of this one account, which stands in turn for the builder's and
the Validator's. ``test_commit_validator_accounts`` does the same between two real accounts.
"""

from __future__ import annotations

import json
import os
import pwd
import socket
import subprocess
import sys

import pytest

from harness import commit_validator_separation as separation
from harness.commit_validator_separation import Builders, NotSeparate

ME = Builders(("builds",), frozenset({os.geteuid()}), frozenset({os.getegid()}))
OTHER = Builders(("builds",), frozenset({64001}), frozenset({64001}))
pytestmark = pytest.mark.isolation_integration


def refused(reason):
    return pytest.raises(NotSeparate, match=f"^{reason}: ")


@pytest.fixture
def token(tmp_path):
    path = tmp_path.resolve() / "token"
    path.write_text("fixture-token-0123456789")
    path.chmod(0o600)
    return path


def test_a_private_token_passes(token):
    separation.private(token)


@pytest.mark.parametrize("change", [
    lambda path: path.chmod(0o604), lambda path: path.chmod(0o620),
    lambda path: os.link(path, path.with_name("again")),
    lambda path: path.rename(path.with_name("real")) and path.symlink_to("real"),
])
def test_a_token_with_another_way_in_is_refused(token, change):
    change(token)
    with refused("token-exposed"):
        separation.private(token)


def test_a_missing_token_is_refused(token):
    token.unlink()
    with refused("token-unreadable"):
        separation.private(token)


def test_what_a_builder_may_write_can_be_changed(token):
    separation.unchangeable(token, ME)
    token.chmod(0o620)
    separation.unchangeable(token, OTHER)
    with refused("builder-can-change"):
        separation.unchangeable(token, ME)
    token.chmod(0o602)
    with refused("builder-can-change"):
        separation.unchangeable(token, OTHER)


def test_the_way_to_a_file_counts_too(tmp_path):
    """A builder who can write the folder can put another file there under the same name."""
    folder = tmp_path.resolve() / "open"
    folder.mkdir()
    (folder / "program").write_text("")
    folder.chmod(0o777)
    link = folder.parent / "link"
    link.symlink_to(folder / "program")
    for path in (folder / "program", link):
        with refused("builder-can-change"):
            separation.unchangeable(path, OTHER)
    folder.chmod(0o755)
    separation.unchangeable(link, OTHER)


@pytest.mark.parametrize("name", ["PATH", "HOME"])
def test_a_folder_that_decides_what_runs_counts_as_the_program(tmp_path, monkeypatch, name):
    folder = tmp_path.resolve() / "open"
    folder.mkdir()
    folder.chmod(0o777)
    value = f"{folder / 'not-there-yet'}{os.pathsep}{os.environ['PATH']}"
    monkeypatch.setenv(name, value if name == "PATH" else str(folder))
    with pytest.raises(NotSeparate, match=f"^builder-can-change: {folder} "):
        separation.own_program(OTHER, [], [])


def test_the_account_that_serves_a_port_is_known():
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
        assert separation.listening(port, os.geteuid()) is True
        with refused("another-serves-ledger"):
            separation.listening(port, 64001)
    assert separation.listening(port, os.geteuid()) is False


def test_a_builder_never_serves_the_ledger():
    name = pwd.getpwuid(os.geteuid()).pw_name
    assert separation.ledger_account(name, OTHER) == os.geteuid()
    with refused("builder-serves-ledger"):
        separation.ledger_account(name, ME)
    with refused("unknown-account"):
        separation.ledger_account("nobody-of-that-name", OTHER)


NEWER = ("Active Internet connections (including servers)\n"
         "Proto Recv-Q Send-Q  Local Address  Foreign Address  (state)  rxbytes txbytes rhiwat "
         "shiwat process:pid state options\n")
OLDER = ("Proto Recv-Q Send-Q  Local Address  Foreign Address  (state)  rhiwat shiwat pid epid "
         "state options\n")


@pytest.mark.parametrize("listing, found", [
    (NEWER + "tcp4 0 0 127.0.0.1.8787 *.* LISTEN 0 0 131072 131072 Python:4711 00100 00000006\n"
     "tcp4 0 0 127.0.0.1.87 *.* LISTEN 0 0 131072 131072 other:1 00100 00000006\n"
     "tcp4 0 0 127.0.0.1.8787 127.0.0.1.50 ESTABLISHED 0 0 1 1 x:9 00102 00000006\n", {"4711"}),
    (NEWER + "tcp6 0 0 ::1.8787 *.* LISTEN 0 0 131072 131072 my evil:4712 00100 00000006\n",
     {"4712"}),
    (NEWER + "tcp6 0 0 ::1.8787 *.* LISTEN 0 0 1 1 a:1 00100 b:4713 00100 00000006\n", {"4713"}),
    (OLDER + "tcp4 0 0 *.8787 *.* LISTEN 131072 131072 4714 0 00100 00000006\n", {"4714"}),
    (NEWER, set()),
])
def test_who_listens_on_macos_is_read_from_either_layout(listing, found):
    """A process picks its own name. These lines are written after the systems' own output."""
    assert separation.macos_processes(listing, 8787) == found


@pytest.mark.parametrize("listing", [
    NEWER + "tcp4 0 0 *.8787 *.* LISTEN 0 0 1 1 nameless 00100 00000006\n",
    "tcp4 0 0 *.8787 *.* LISTEN 0 0 1 1 4711 00100 00000006\n",
])
def test_a_listener_that_cannot_be_read_is_refused(listing):
    with refused("cannot-check"):
        separation.macos_processes(listing, 8787)


def test_a_keeper_on_an_account_the_settings_do_not_name_is_refused(tmp_path):
    script = tmp_path / "keeper_cli.py"
    script.write_text("print('up', flush=True); input()")
    with subprocess.Popen([sys.executable, str(script), "run"], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE) as keeper:
        assert keeper.stdout.readline() == b"up\n"
        with refused("same-account"):
            separation.keepers_are_known(OTHER)
        keeper.communicate(b"\n")


class Named:
    """A ledger that knows one token, and answers about its name as documented."""

    def __init__(self, name, *, binds=True):
        self.name, self.binds, self.asked = name, binds, []

    def __call__(self, path, body):
        self.asked.append((path, json.loads(body["jobs"])))
        if self.name is None:
            return 401, {"error": "unauthenticated"}
        if self.binds and body["by"] != self.name:
            return 403, {"error": "identity mismatch"}
        return 400, {"error": "usage", "message": f"unknown id {body['task']}"}


def test_its_name_in_the_ledger_is_its_own():
    separation.identity(Named("validator-1"), "validator-1", ["builder-1"])


@pytest.mark.parametrize("ledger, name, reason", [
    (Named("builder-1"), " Builder-1", "same-name"),
    (Named("builder-1"), "validator-1", "another-name"),
    (Named(None), "validator-1", "unknown-token"),
    (Named("validator-1", binds=False), "validator-1", "cannot-check"),
    (lambda path, body: (200, {"ok": True}), "validator-1", "cannot-check"),
    (lambda path, body: (404, {"error": "not found"}), "validator-1", "cannot-check"),
])
def test_a_name_that_is_not_its_own_is_refused(ledger, name, reason):
    with refused(reason):
        separation.identity(ledger, name, ["builder-1"])
