"""Show that the Validator is somebody else than whoever builds, or refuse to go on.

A validation is worth something only if the account that builds could not have given it. So the
Validator looks for every way that account could be or become the Validator: the same account, an
administrator, a readable token, a file of the Validator's program that it can change, a server of
its own where the ledger should answer, or its own name in the ledger. What cannot be looked at
counts as found. There is no fallback and no switch that skips a check."""

import errno
import grp
import json
import os
import pwd
import re
import shutil
import stat
import subprocess
import sys
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from harness.validator_boundary import BoundaryError, _alias_links

Call = Callable[[str, dict[str, str]], tuple[int, dict[str, Any]]]

FACTORY = Path(__file__).resolve().parents[1]
PROGRAM = ("harness", "factory_runtime", "factory_core")
# Any member of these can read every file, or can start a program that does.
ADMINISTRATORS = {
    "wheel", "sudo", "admin", "disk", "docker", "lxd", "incus-admin", "libvirt",
}
KEEPER = "keeper_cli.py run"
# An address in /proc/net/tcp, its port in hex, any peer, the state LISTEN, and the owner.
LINUX_LISTENER = re.compile(r"\s*\d+: [0-9A-F]+:([0-9A-F]{4}) \S+ 0A \S+ \S+ \S+\s+(\d+) ")
MACOS_LISTENER = re.compile(
    r"tcp\S*\s+\d+\s+\d+\s+\S+\.(\d+)\s+\S+\s+LISTEN\s+(?:\d+\s+){4}(?:\S*?:)?(\d+)\s")


class NotSeparate(Exception):
    """The Validator could be the builder, or nobody can tell that it is not."""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(f"{reason}: {detail}")
        self.reason = reason


@dataclass(frozen=True)
class Builders:
    """The accounts that build here, and every group they are in."""

    names: tuple[str, ...]
    users: frozenset[int]
    groups: frozenset[int]


def builders(accounts: Iterable[str]) -> Builders:
    """Look the builders' accounts up. None may be this account or an administrator."""
    names = tuple(sorted(set(accounts)))
    users: set[int] = set()
    groups: set[int] = set()
    me = os.geteuid()
    if me == 0 or os.getuid() != me:
        raise NotSeparate("runs-as-root", "start the Validator from its own ordinary account")
    for name in names:
        try:
            account = pwd.getpwnam(name)
        except KeyError as error:
            raise NotSeparate(
                "unknown-account", f"this machine has no account {name}") from error
        if account.pw_uid == me:
            raise NotSeparate("same-account", f"{name} builds, and this is {name}'s account")
        its = set(os.getgrouplist(name, account.pw_gid))
        powers = sorted(row.gr_name for row in grp.getgrall()
                        if row.gr_name in ADMINISTRATORS and row.gr_gid in its)
        if account.pw_uid == 0 or powers:
            raise NotSeparate(
                "builder-is-administrator",
                f"{name} can become any account ({', '.join(powers) or 'root'}), and so read "
                "the token")
        users.add(account.pw_uid)
        groups |= its
    return Builders(names, frozenset(users), frozenset(groups))


def keepers_are_known(by: Builders) -> None:
    """The settings say which accounts build. A keeper on any other one shows they are wrong."""
    listed = _output("ps", "-A", "-ww", "-o", "uid=", "-o", "command=")
    for line in listed.splitlines():
        user, _, command = line.strip().partition(" ")
        if KEEPER in command and int(user) == os.geteuid():
            raise NotSeparate("same-account", "a keeper runs on this account")
        # Root's own line is the sudo or service manager that started one for somebody.
        if KEEPER in command and int(user) not in {0, *by.users}:
            raise NotSeparate("unknown-account", f"a keeper runs on account number {user}, which "
                              "the settings don't name")


def _output(*command: str) -> str:
    try:
        done = subprocess.run(
            command, capture_output=True, text=True, timeout=30, check=True,
            env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C"})
    except (OSError, subprocess.SubprocessError) as error:
        raise NotSeparate("cannot-check", f"{command[0]} did not answer") from error
    return done.stdout


def private(path: Path) -> None:
    """Only this account can read the token, whatever name leads to it."""
    try:
        info = path.lstat()
    except OSError as error:
        raise NotSeparate("token-unreadable", f"{path}: {error.strerror}") from error
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise NotSeparate("token-exposed", f"{path} must be one regular file with one name")
    if info.st_uid != os.geteuid() or info.st_mode & 0o077 or _grants(path):
        raise NotSeparate(
            "token-exposed", f"{path} must belong to this account, with mode 600 and no other "
            "access list")


def unchangeable(path: Path, by: Builders) -> None:
    """No builder can change the file, or put another in its place anywhere on the way to it."""
    try:
        links = _alias_links(path)
        ends = {path, path.resolve(strict=True), *links}
    except (OSError, BoundaryError, RuntimeError) as error:
        raise NotSeparate("cannot-check", f"{path}: {error}") from error
    for step in sorted({step for end in ends for step in (end, *end.parents)}):
        _check(step, step.lstat(), by)
        if _grants(step):
            raise NotSeparate("builder-can-change", f"{step} has an access list")


def _check(path: Path, info: os.stat_result, by: Builders) -> None:
    mode = info.st_mode
    if info.st_uid not in by.users:
        # In a folder like /tmp nobody can replace what somebody else put there.
        if stat.S_ISLNK(mode) or (stat.S_ISDIR(mode) and mode & stat.S_ISVTX):
            return
        # On Linux the group's bit also stands for whatever an access list adds.
        shared = mode & stat.S_IWGRP and (info.st_gid in by.groups or _grants(path))
        if not mode & stat.S_IWOTH and not shared:
            return
    raise NotSeparate(
        "builder-can-change", f"{path} can be changed by {' or '.join(by.names)}")


def _grants(path: Path) -> bool:
    """Whether an access list opens the path further than its mode shows."""
    if sys.platform == "darwin":
        return " allow " in _output("/bin/ls", "-lde", str(path))
    try:
        return "system.posix_acl_access" in os.listxattr(path, follow_symlinks=False)
    except OSError as error:
        if error.errno == errno.ENOTSUP:
            return False  # This file system has none.
        raise NotSeparate("cannot-check", f"{path}: {error.strerror}") from error


def own_program(by: Builders, *more: Path) -> None:
    """Whoever can change a file that this program runs can have the token read out to them."""
    git = shutil.which("git")
    if not git:
        raise NotSeparate("cannot-check", "git is not installed")
    imported = [Path(os.path.abspath(entry)) for entry in sys.path]
    trees = [*(FACTORY / name for name in PROGRAM), *imported]
    # An entry that isn't there yet would be imported from as soon as somebody makes it.
    for path in {Path(sys.executable), Path(git), *more, *map(_existing, trees)}:
        unchangeable(path, by)
    for tree in {path.resolve() for path in trees if os.path.isdir(path)}:
        if sys.platform == "darwin" and " allow " in _output("/bin/ls", "-leR", str(tree)):
            raise NotSeparate("builder-can-change", f"something in {tree} has an access list")
        for folder, folders, files in os.walk(tree):
            for name in (*folders, *files):
                path = Path(folder, name)
                info = path.lstat()
                _check(path, info, by)
                if stat.S_ISLNK(info.st_mode) and path.exists():
                    unchangeable(path, by)


def _existing(path: Path) -> Path:
    """The path, or the closest folder above it that is there."""
    while not os.path.lexists(path):
        path = path.parent
    return path


def listening(port: int, by: Builders) -> bool:
    """Without TLS nothing shows who answers on this machine, so see who holds the port.

    While the ledger is down, any account could take its port and be sent the token. False
    means that no account is seen there, so nothing may be sent either."""
    if sys.platform == "linux":
        tables = [Path(f"/proc/net/{name}") for name in ("tcp", "tcp6")]
        lines = [line for table in tables if table.exists()
                 for line in table.read_text().splitlines()]
        owners = {int(found[2]) for found in map(LINUX_LISTENER.match, lines)
                  if found and int(found[1], 16) == port}
    else:
        rows = map(MACOS_LISTENER.match, _output("netstat", "-anv", "-p", "tcp").splitlines())
        processes = {found[2] for found in rows if found and int(found[1]) == port}
        owners = {int(_output("ps", "-o", "uid=", "-p", process)) for process in processes}
    if owners & by.users:
        raise NotSeparate("builder-serves-ledger", f"a builder's account holds port {port}")
    return bool(owners)


def identity(call: Call, name: str, builder_names: Iterable[str]) -> None:
    """The token has its own name in the ledger, and the ledger holds callers to their names.

    It is asked about a task that cannot exist, so nothing is ever recorded."""
    if plain(name) in map(plain, builder_names):
        raise NotSeparate("same-name", f"{name} builds in the ledger")
    question = {
        "task": f"no-such-task-{uuid.uuid4().hex}", "commit": "0" * 40,
        "jobs": json.dumps([{"name": "identity", "result": "passed"}]),
    }
    status, answer = call("receipt/validated", {**question, "by": name})
    if status == 401:
        raise NotSeparate("unknown-token", "the ledger does not know this token")
    if status == 403:
        raise NotSeparate("another-name", f"the ledger knows this token by another name than "
                          f"{name}")
    if status != 400 or answer.get("error") != "usage":
        raise NotSeparate("cannot-check", f"the ledger answered {status} when asked for the "
                          "token's name")
    status, _ = call("receipt/validated", {**question, "by": f"not-{name}"})
    if status != 403:
        raise NotSeparate("cannot-check", "the ledger lets a caller use another name")


def plain(name: str) -> str:
    """Names that the ledger takes for the same one."""
    return name.strip().casefold()
