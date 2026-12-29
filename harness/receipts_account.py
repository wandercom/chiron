"""The account that `factory receipts` runs on, and its one way to the ledger.

A `validated` receipt is worth something only if whoever built could not have given it. The
settings name each builder in the ledger with its account on this machine. That its keeper runs
there shows that they are right. The checks of the commit validator then show that this account is
none of them, and that none of them can read its token or change what it runs. Whatever is not
named or can't be looked at refuses the receipt."""

import http.client
import json
import os
import pwd
import shutil
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from harness import commit_validator_separation as separation
from harness import keeper_settings as defaults
from harness.commit_validator_separation import Builders, NotSeparate
from harness.keeper_source import Refused, SourceUnavailable

MAX_ANSWER = 64 * 1024 * 1024
# With no builder there is no account that may not serve the ledger.
NOBODY = Builders((), frozenset(), frozenset())


@dataclass(frozen=True)
class Account:
    """What the owner of this machine decided. ``settings`` is the file that says it."""

    url: str
    token_file: Path
    settings: Path
    name: str | None = None  # This caller's name in the ledger.
    builders: Mapping[str, str] | None = None  # A builder's name there, and its account here.
    ledger_account: str | None = None  # Who runs the ledger here. Only an http address needs it.

    @property
    def plain(self) -> bool:
        return urlsplit(self.url).scheme != "https"

    def separate(self, builder: str | None = None) -> None:
        """Raise unless this account is not a builder's, and ``builder`` is one that is known."""
        if not self.builders or not self.name:
            raise NotSeparate("builders-not-named", "to validate, the settings need this caller's "
                              "name in the ledger, and each builder's name with its account here")
        accounts = {separation.plain(name): account for name, account in self.builders.items()}
        if builder is not None and separation.plain(builder) not in accounts:
            raise NotSeparate("unknown-builder", f"the settings don't name {builder}'s account")
        by = separation.builders(self.builders.values())
        try:
            separation.keepers_are_known(by)
            keepers_run_on(accounts.values() if builder is None
                           else [accounts[separation.plain(builder)]])
            no_keeper_was_here()
            separation.private(self.token_file)
            # What gh is told in its settings decides where its answers come from.
            separation.own_program(
                by, [self.token_file, self.settings, github(), *github_settings()], [])
        except OSError as error:
            raise NotSeparate("cannot-check", str(error)) from error
        separation.identity(self._ask(by), self.name, self.builders)

    def call(self, path: str, body: dict[str, str] | None = None) -> dict[str, Any]:
        """One authenticated request, with the answers and refusals of the keeper's own."""
        status, answer = self._ask(NOBODY)(path, body)
        if status == 404 and path.startswith("receipt/"):
            # An unknown task is a 400, so this service has no such command.
            raise Refused("receipts-unsupported")
        if status not in (200, 409) or not isinstance(answer, dict):
            raise SourceUnavailable(cause="service-unreachable")
        return answer

    def _ask(self, by: Builders) -> Callable[[str, dict[str, str] | None], tuple[int, Any]]:
        """Send the token only to who is known to serve there, through no proxy or redirect.

        Without TLS nothing else shows who answers. So the port's owner is looked at before
        and after connecting, and nobody can have stepped in between."""
        parts = urlsplit(self.url)
        port = parts.port or (80 if self.plain else 443)
        owner = separation.ledger_account(self.ledger_account or "", by) if self.plain else 0

        def serving() -> None:
            if self.plain and not separation.listening(port, owner):
                raise ConnectionError(f"no account is seen to serve port {port}")

        def ask(path: str, body: dict[str, str] | None) -> tuple[int, Any]:
            kind = http.client.HTTPConnection if self.plain else http.client.HTTPSConnection
            connection = kind(parts.hostname or "", port, timeout=defaults.SOCKET_TIMEOUT)
            try:
                serving()
                connection.connect()
                serving()
                connection.request(
                    "GET" if body is None else "POST", f"{parts.path.rstrip('/')}/v1/{path}",
                    None if body is None else json.dumps(body).encode(),
                    {"Authorization": "Bearer " + self.token_file.read_text().strip(),
                     "Content-Type": "application/json"})
                answered = connection.getresponse()
                return answered.status, json.loads(answered.read(MAX_ANSWER))
            except (OSError, ValueError, RecursionError, http.client.HTTPException) as error:
                raise SourceUnavailable(cause="service-unreachable") from error
            finally:
                connection.close()

        return ask


def keepers_run_on(accounts: Iterable[str]) -> None:
    """The settings could name an account that never built. Its keeper is seen on the right one,
    and has to run there anyway to finish the build."""
    listed = separation._output("ps", "-A", "-ww", "-o", "uid=", "-o", "command=")
    seen = {int(line.split(None, 1)[0]) for line in listed.splitlines()
            if separation.KEEPER in line}
    for account in accounts:
        if pwd.getpwnam(account).pw_uid not in seen:
            raise NotSeparate("keeper-not-seen", f"no keeper runs on {account}'s account now, so "
                              "nothing shows that it is the one that builds")


def no_keeper_was_here() -> None:
    """A keeper that only starts now and then is not in the process table, but leaves its state."""
    homes = {Path.home(), Path(pwd.getpwuid(os.geteuid()).pw_dir)}
    for home in homes:
        state = home / defaults.DEFAULT_HOME.relative_to("~") / defaults.STATE
        if os.path.lexists(state):
            raise NotSeparate("same-account", f"a keeper has run on this account: {state}")


def github() -> Path:
    found = shutil.which("gh")
    if not found:
        raise NotSeparate("cannot-check", "gh is not installed")
    return Path(os.path.abspath(found))


def github_settings() -> list[Path]:
    """The files that `gh` reads its own settings from, whether or not they are there yet."""
    shared = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    folder = Path(os.path.abspath(os.environ.get("GH_CONFIG_DIR") or Path(shared) / "gh"))
    return [folder / name for name in ("config.yml", "hosts.yml")]


def load(row: Mapping[str, Any], path: Path) -> Account:
    """Read the account's part of the settings. An address that would show the token is refused."""
    named = [row.get(key) for key in ("name", "ledger_account")]
    builders = row.get("builders")
    account = Account(row["url"], Path(os.path.abspath(Path(row["token_file"]).expanduser())),
                      Path(os.path.abspath(path)), named[0], builders, named[1])
    if builders is not None and not all(map(_word, [*builders, *builders.values()])):
        raise TypeError
    if not all(value is None or _word(value) for value in named):
        raise TypeError
    parts = urlsplit(account.url)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.port == 0:
        raise ValueError("the Synedrion address must start with https:// or http://")
    if account.plain and parts.hostname not in defaults.LOOPBACK:
        raise ValueError("the Synedrion address needs https unless it is on this machine")
    if account.plain and not account.ledger_account:
        raise ValueError("an http address needs ledger_account, the account that serves it here")
    return account


def _word(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())
