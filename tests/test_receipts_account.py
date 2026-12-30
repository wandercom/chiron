"""What `factory receipts` asks of its own account, and who it sends its token to.

Real files, sockets and settings of this one account. ``test_ci_receipts_accounts`` does the same
between two real accounts.
"""

from __future__ import annotations

import http.server
import json
import os
import pwd
import threading

import pytest

from harness import ci_receipts, receipts_account
from harness import commit_validator_separation as separation
from harness.commit_validator_separation import NotSeparate
from harness.keeper_source import Refused, SourceUnavailable

ME = pwd.getpwuid(os.geteuid()).pw_name
SHOP = {"github": "acme/shop", "branch": "main",
        "jobs": {".github/workflows/ci.yml": {"unit": ["Run the tests"]}}}


@pytest.fixture
def settings(tmp_path):
    (tmp_path / "token").write_text("fixture-ci-0123456789")
    path = tmp_path / "ci.json"

    def write(**changed):
        row = {"url": "http://127.0.0.1:9", "token_file": str(tmp_path / "token"), "name": "ci",
               "builders": {"mac-1": "somebody"}, "ledger_account": ME, "repos": {"shop": SHOP},
               **changed}
        path.write_text(json.dumps({key: value for key, value in row.items()
                                    if value is not None}))
        return path

    write.account = lambda **changed: receipts_account.load(
        json.loads(write(**changed).read_text()), path)
    return write


@pytest.mark.parametrize("missing", [
    {"builders": None}, {"builders": {}}, {"name": None},
])
def test_a_missing_name_is_a_refusal_and_not_a_pass(settings, missing, capsys):
    """Without it nothing says who builds, so nothing may be validated."""
    assert ci_receipts.main(["--synedrion", str(settings(**missing)), "--once"]) == 77
    said = capsys.readouterr()
    assert "refused: builders-not-named:" in said.err
    assert json.loads(said.out) == {"separate": False}


def test_recording_only_merges_needs_no_builder_named(settings, capsys):
    path = settings(builders=None, name=None, repos={"shop": {**SHOP, "jobs": None}})
    assert ci_receipts.main(["--synedrion", str(path), "--once"]) == 75
    assert json.loads(capsys.readouterr().out)["reason"] == "service-unreachable"
    assert ci_receipts.main(["--synedrion", str(path), "--check"]) == 77


def test_a_builder_whose_account_is_not_named_is_refused(settings):
    with pytest.raises(NotSeparate, match="^unknown-builder: .*mac-9"):
        settings.account().separate("mac-9")


@pytest.mark.parametrize("wrong", [
    {"builders": {"mac-1": ""}}, {"builders": {"": "somebody"}}, {"builders": ["mac-1"]},
    {"builders": {"mac-1": None}}, {"name": 7}, {"url": "http://ledger.example"},
    {"url": "ledger.example"}, {"url": "file:///tmp"}, {"url": "https://ledger.example:none"},
    {"ledger_account": None}, {"ledger_account": " "},
])
def test_settings_that_leave_it_open_are_refused(settings, wrong, capsys):
    assert ci_receipts.main(["--synedrion", str(settings(**wrong)), "--once"]) == 70
    assert "failed:" in capsys.readouterr().err


def test_a_keeper_that_ran_here_before_shows_whose_account_this_is(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(receipts_account.pwd, "getpwuid",
                        lambda _: type("Row", (), {"pw_dir": str(tmp_path)}))
    receipts_account.no_keeper_was_here()
    state = tmp_path / ".local/state/factory/keeper/keeper.json"
    state.parent.mkdir(parents=True)
    state.write_text("{}")
    with pytest.raises(NotSeparate, match="^same-account: a keeper has run"):
        receipts_account.no_keeper_was_here()


def test_the_settings_of_gh_count_wherever_they_are(tmp_path, monkeypatch):
    monkeypatch.delenv("GH_CONFIG_DIR", raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    assert receipts_account.github_settings()[0] == tmp_path / ".config/gh/config.yml"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "x"))
    assert receipts_account.github_settings()[1] == tmp_path / "x/gh/hosts.yml"
    monkeypatch.setenv("GH_CONFIG_DIR", str(tmp_path / "y"))
    assert receipts_account.github_settings()[1] == tmp_path / "y/hosts.yml"


@pytest.fixture
def heard():
    """A server on this machine that keeps what it is sent."""
    got, answers = [], {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            got.append((self.path, self.headers["Authorization"],
                        json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            self.answer()

        def do_GET(self):
            got.append((self.path, self.headers["Authorization"], None))
            self.answer()

        def answer(self):
            status, body = answers.get(self.path, (200, {"ok": True}))
            self.send_response(status)
            if status == 302:
                self.send_header("Location", "/v1/elsewhere")
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def log_message(self, *_):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", got, answers
    server.shutdown()
    server.server_close()


def test_the_token_goes_only_to_the_account_that_serves_the_ledger(settings, heard, monkeypatch):
    url, got, _ = heard
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")  # It would be handed the token.
    ask = settings.account(url=url).call
    assert ask("views/stopped") == {"ok": True}
    assert ask("task/show", {"task": "alpha"}) == {"ok": True}
    assert got == [("/v1/views/stopped", "Bearer fixture-ci-0123456789", None),
                   ("/v1/task/show", "Bearer fixture-ci-0123456789", {"task": "alpha"})]
    got.clear()
    other = next(row.pw_name for row in pwd.getpwall() if row.pw_uid != os.geteuid())
    with pytest.raises(NotSeparate, match="^another-serves-ledger: "):
        settings.account(url=url, ledger_account=other).call("views/stopped")
    with pytest.raises(NotSeparate, match="^unknown-account: "):
        settings.account(url=url, ledger_account="nobody-of-that-name").call("views/stopped")
    assert got == []


def test_a_port_that_changes_hands_while_connecting_gets_no_token(settings, heard, monkeypatch):
    url, got, _ = heard
    seen = iter([True, False])
    monkeypatch.setattr(separation, "listening", lambda *_: next(seen))
    with pytest.raises(SourceUnavailable):
        settings.account(url=url).call("views/stopped")
    assert got == []


@pytest.mark.parametrize(("path", "status", "raised"), [
    ("receipt/merged", 404, Refused), ("task/show", 404, SourceUnavailable),
    ("task/show", 401, SourceUnavailable), ("task/show", 302, SourceUnavailable),
])
def test_other_answers_mean_what_they_mean_to_the_keeper(settings, heard, path, status, raised):
    url, got, answers = heard
    answers[f"/v1/{path}"] = (status, {"error": "no"})
    with pytest.raises(raised):
        settings.account(url=url).call(path, {})
    assert [row[0] for row in got] == [f"/v1/{path}"], "no redirect is followed"
    answers[f"/v1/{path}"] = (409, {"ok": False, "reason": "no-draft"})
    assert settings.account(url=url).call(path, {})["reason"] == "no-draft"
