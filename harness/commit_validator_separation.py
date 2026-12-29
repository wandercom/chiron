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
    listed = _output("ps", "-A", "-ww", "-o", "uid=", "-o", "pid=", "-o", "command=")
    rows = [line.split(None, 2) for line in listed.splitlines()]
    if not any(row[1] == "1" for row in rows):
        raise NotSeparate("cannot-check", "this account does not see other accounts' processes")
    for user, _, command in (row for row in rows if len(row) == 3):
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
    """Fine if it is root's or this account's own, and open to no builder."""
    mode = info.st_mode
    if info.st_uid in (0, os.geteuid()):
        # In a folder like /tmp nobody can replace what somebody else put there.
        if stat.S_ISLNK(mode) or (stat.S_ISDIR(mode) and mode & stat.S_ISVTX):
            return
        # On Linux the group's bit also stands for whatever an access list adds.
        shared = mode & stat.S_IWGRP and (info.st_gid in by.groups or _grants(path))
        if not mode & stat.S_IWOTH and not shared:
            return
    raise NotSeparate(
        "builder-can-change", f"{path} must belong to root or this account, and be closed to "
        f"{' and '.join(by.names)}")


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


def own_program(by: Builders, more: Iterable[Path], folders: Iterable[Path]) -> None:
    """Whoever can change a file that this program runs can have the token read out to them, and
    whoever can change what a job runs decides its result. ``folders`` are checked throughout."""
    git = shutil.which("git")
    if not git:
        raise NotSeparate("cannot-check", "git is not installed")
    imported = [Path(os.path.abspath(entry)) for entry in sys.path]
    trees = [*(FACTORY / name for name in PROGRAM), *imported, *folders]
    # Git's own settings are in the home folder, and PATH says which programs git and this start.
    places = [Path.home(), *(Path(os.path.abspath(entry)) for entry in os.get_exec_path())]
    # An entry that isn't there yet would be imported from as soon as somebody makes it.
    for path in dict.fromkeys(
            [*map(_existing, [*places, *trees, *more]), Path(sys.executable), Path(git)]):
        unchangeable(path, by)
    for tree in {path.resolve() for path in trees if os.path.isdir(path)}:
        if sys.platform == "darwin" and " allow " in _output("/bin/ls", "-leR", str(tree)):
            raise NotSeparate("builder-can-change", f"something in {tree} has an access list")
        for folder, below, files in os.walk(tree):
            for name in (*below, *files):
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


def ledger_account(name: str, by: Builders) -> int:
    try:
        user = pwd.getpwnam(name).pw_uid
    except KeyError as error:
        raise NotSeparate("unknown-account", f"this machine has no account {name}") from error
    if user in by.users:
        raise NotSeparate("builder-serves-ledger", f"{name} builds, and runs the ledger")
    return user


def listening(port: int, owner: int) -> bool:
    """Without TLS nothing shows who answers on this machine, so see who holds the port.

    While the ledger is down, any account could take its port and be sent the token. A builder
    can also act under further numbers that the system lends it, so only the ledger's own
    account will do. False means that nobody is seen there, and nothing may be sent either."""
    owners = _linux_listeners(port) if sys.platform == "linux" else _macos_listeners(port)
    if owners - {owner}:
        raise NotSeparate("another-serves-ledger", f"account number "
                          f"{min(owners - {owner})} holds port {port}, and not the ledger's")
    return bool(owners)


def _linux_listeners(port: int) -> set[int]:
    tables = [Path(f"/proc/net/{name}") for name in ("tcp", "tcp6")]
    lines = [line for table in tables if table.exists() for line in table.read_text().splitlines()]
    return {int(found[2]) for found in map(LINUX_LISTENER.match, lines)
            if found and int(found[1], 16) == port}


def _macos_listeners(port: int) -> set[int]:
    processes = macos_processes(_output("netstat", "-anv", "-p", "tcp"), port)
    return {int(_output("ps", "-o", "uid=", "-p", process)) for process in processes}


def macos_processes(listing: str, port: int) -> set[str]:
    """The processes that listen on a port. A line that can't be read is an error, never skipped.

    A process chooses its own name, which can hold spaces, colons and numbers. So its number is
    the last one before the socket's state, or a column of its own on an older system."""
    lines = listing.splitlines()
    head = next((line.partition("(state)")[2] for line in lines if "(state)" in line), "")
    found = set()
    for line in lines:
        before, listens, after = line.partition(" LISTEN ")
        if not listens or before.split()[3].rpartition(".")[2] != str(port):
            continue
        if "process:pid" in head:
            named = re.match(r"\s*(?:\d+\s+){4}.*:(\d+)\s+[0-9a-f]{5}\s", after)
            process = named[1] if named else ""
        else:
            columns = head.split()
            process = after.split()[columns.index("pid")] if "pid" in columns else ""
        if not process.isdigit():
            raise NotSeparate("cannot-check", f"netstat does not say who holds port {port}")
        found.add(process)
    return found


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
