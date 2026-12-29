"""Each way a builder could be the Validator is seen in the file system and process table.

Real files, sockets and processes of this one account, which stands in turn for the builder's and
the Validator's. ``test_commit_validator_accounts`` does the same between two real accounts.
"""

from __future__ import annotations

import json
import os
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


def test_what_a_builder_owns_or_may_write_can_be_changed(token):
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


def test_the_account_that_serves_a_port_is_known():
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
        assert separation.listening(port, OTHER) is True
        with refused("builder-serves-ledger"):
            separation.listening(port, ME)
    assert separation.listening(port, OTHER) is False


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
