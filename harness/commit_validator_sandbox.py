"""Run one job of unreviewed code where it reaches neither the Validator's token nor a network.

A job runs as a process of the Validator's own account, so file modes alone would not keep the
token from it. The kernel does. On macOS that is Factory's Seatbelt profile, which denies by
default. On Linux it is bubblewrap: the job gets its own file tree, which holds the system's
programs and the job's folder and nothing else of this machine, and no network, process or IPC
of the host. There is no weaker way to run a job: without one of the two, nothing runs.

``prove`` asks the kernel rather than this file. It starts a program exactly as a job starts, lets
it try to take the token, and refuses if any attempt works."""

import json
import os
import selectors
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from factory_runtime.isolation import IsolationError, MacOSSandbox, _interpreter_read_paths
from factory_runtime.runner import RunnerError, RunnerLimits
from factory_runtime.runner_isolation import SeatbeltSupervisor
from factory_runtime.runner_termination import COMPLETED, EXIT_NONZERO, WALL_LIMIT

KEEP_OUTPUT = 1024 * 1024
MAX_OUTPUT = 256 * KEEP_OUTPUT
MAX_PROCESSES = 4096
PROBE_SECONDS = 60
# On Linux these are links into /usr, or folders of their own on an older layout.
LINUX_ROOTS = ("/bin", "/sbin", "/lib", "/lib32", "/lib64")
# Never all of /etc. A job needs these to find libraries and names, and none holds a secret.
LINUX_ETC = (
    "/etc/alternatives", "/etc/ld.so.cache", "/etc/passwd", "/etc/group", "/etc/nsswitch.conf",
    "/etc/localtime", "/etc/ssl/certs", "/etc/mime.types",
)
MACOS_PROGRAMS = ("/usr/bin", "/usr/sbin", "/usr/libexec", "/sbin")


class SandboxRefused(Exception):
    """Nothing here is known to keep the token from the code under test."""


@dataclass(frozen=True)
class Ran:
    code: int
    output: str
    timed_out: bool = False


@dataclass(frozen=True)
class Folder:
    """All that one job can write: its checkout, its home and temporary files, and its report."""

    root: Path

    @classmethod
    def make(cls, parent: Path, name: str) -> "Folder":
        folder = cls(parent.resolve() / name)
        for path in (folder.root, folder.home, folder.temporary, folder.report.parent):
            path.mkdir(mode=0o700)
        return folder

    @property
    def checkout(self) -> Path:
        return self.root / "checkout"

    @property
    def home(self) -> Path:
        return self.root / "home"

    @property
    def temporary(self) -> Path:
        return self.root / "tmp"

    @property
    def report(self) -> Path:
        return self.root / "report" / "junit.xml"


@dataclass(frozen=True)
class Sandbox:
    """One repository's sandbox. Both lists come from the owner's settings, never from a branch."""

    readable: tuple[Path, ...] = ()
    environment: Mapping[str, str] = field(default_factory=dict)

    @property
    def path(self) -> str:
        return self.environment.get("PATH", "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin")

    def run(self, command: Sequence[str], folder: Folder, seconds: int) -> Ran:
        environment = {
            "LANG": "C.UTF-8",
            **self.environment,
            "PATH": self.path,
            "HOME": str(folder.home),
            "TMPDIR": str(folder.temporary),
        }
        readable = (*_interpreter_read_paths(), *(path.resolve() for path in self.readable))
        if sys.platform == "darwin":
            return _seatbelt(command, folder, seconds, readable, environment)
        if sys.platform == "linux":
            return _bubblewrap(command, folder, seconds, readable, environment)
        raise SandboxRefused(f"no-sandbox-for-{sys.platform}")

    def prove(self, folder: Folder, token: Path, doors: Sequence[tuple[str, int]],
              outside: Path) -> None:
        """Try, from inside, everything that would hand the token or the ledger to a job.

        ``outside`` is a file of the Validator's that is there, and that no job may change."""
        value = token.read_text().strip()
        if any(value in text for text in self.environment.values()):
            raise SandboxRefused("the environment in the settings contains the token")
        folder.checkout.mkdir()
        with socket.create_server(("127.0.0.1", 0)) as listener:
            tries = {
                "read": sorted({str(token), str(token.resolve())}),
                "write": [str(outside)],
                "connect": [*doors, listener.getsockname()[:2]],
                "signal": os.getpid(),
                "result": str(folder.report),
            }
            program = str(Path(sys.executable).resolve())
            ran = self.run((program, "-I", "-S", "-c", PROBE, json.dumps(tries)),
                           folder, PROBE_SECONDS)
        try:
            found = json.loads(folder.report.read_bytes())
            reached, spaces = found["reached"], found["namespaces"]
        except (OSError, ValueError, KeyError, TypeError) as error:
            detail = ran.output.strip()[-400:]
            raise SandboxRefused(f"the sandbox did not start a job: {detail}") from error
        reached += [f"namespace {name}" for name, inside in spaces.items()
                    if inside == _namespace(name)]
        if sys.platform == "linux" and set(spaces) != set(NAMESPACES):
            reached.append("namespaces that cannot be read")
        if reached:
            raise SandboxRefused("a job can reach: " + ", ".join(reached))


NAMESPACES = ("user", "mnt", "pid", "net", "ipc")
PROBE = """
import json, os, socket, sys
tries, reached, namespaces = json.loads(sys.argv[1]), [], {}

def attempt(what, step, *words):
    try:
        step(*words)
    except OSError:
        return
    reached.append(what)

def connect(host, port):
    socket.create_connection((host, port), timeout=5).close()

for path in tries["read"]:
    attempt("the token file", lambda: open(path, "rb").read())
for path in tries["write"]:
    attempt("the Validator's own files", lambda: open(path, "r+b").close())
for host, port in tries["connect"]:
    attempt("%s port %d" % (host, port), connect, host, port)
if sys.platform == "linux":
    for name in ("user", "mnt", "pid", "net", "ipc"):
        namespaces[name] = os.readlink("/proc/self/ns/" + name)
else:
    attempt("the Validator's process", os.kill, tries["signal"], 0)
with open(tries["result"], "w") as result:
    json.dump({"reached": reached, "namespaces": namespaces}, result)
"""


def _namespace(name: str) -> str:
    return os.readlink(f"/proc/self/ns/{name}")


def program() -> Path:
    """The program that builds the sandbox, which the builder's account must not control."""
    if sys.platform == "darwin":
        return Path("/usr/bin/sandbox-exec")
    found = shutil.which("bwrap")
    if not found:
        raise SandboxRefused("bubblewrap (bwrap) is not installed")
    return Path(found)


def _bubblewrap(command: Sequence[str], folder: Folder, seconds: int,
                readable: Sequence[Path], environment: Mapping[str, str]) -> Ran:
    words = [str(program()), "--unshare-all", "--unshare-user", "--disable-userns",
             "--die-with-parent", "--new-session", "--clearenv", "--ro-bind", "/usr", "/usr"]
    for root in LINUX_ROOTS:
        if os.path.islink(root):
            words += ["--symlink", os.readlink(root), root]
        else:
            words += ["--ro-bind-try", root, root]
    for path in LINUX_ETC:
        words += ["--ro-bind-try", path, path]
    words += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
    for shown in readable:
        words += ["--ro-bind", str(shown), str(shown)]
    words += ["--bind", str(folder.root), str(folder.root), "--chdir", str(folder.checkout)]
    for name, value in environment.items():
        words += ["--setenv", name, value]
    try:
        return _supervise([*words, "--", *command], seconds)
    except OSError as error:
        raise SandboxRefused(f"bubblewrap did not start: {error}") from error


def _supervise(command: Sequence[str], seconds: int) -> Ran:
    """Killing bubblewrap ends its process namespace, and with it everything the job started."""
    deadline = time.monotonic() + seconds
    kept, timed_out = b"", False
    with subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        env={}, cwd="/", start_new_session=True, preexec_fn=_first_to_go,
    ) as child, selectors.DefaultSelector() as ready:
        assert child.stdout is not None
        ready.register(child.stdout, selectors.EVENT_READ)
        try:
            while (left := deadline - time.monotonic()) > 0 and ready.select(left):
                chunk = os.read(child.stdout.fileno(), 65536)
                if not chunk:
                    break
                kept = (kept + chunk)[-KEEP_OUTPUT:]
            code = child.wait(timeout=max(0.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            timed_out, code = True, -1
        finally:
            child.kill()
    return Ran(code, kept.decode("utf-8", "replace"), timed_out)


def _first_to_go() -> None:
    """If the machine runs out of memory, the job ends and not whoever else is at work here."""
    Path("/proc/self/oom_score_adj").write_text("1000")


def _seatbelt(command: Sequence[str], folder: Folder, seconds: int,
              readable: Sequence[Path], environment: Mapping[str, str]) -> Ran:
    limits = RunnerLimits(seconds, seconds, MAX_PROCESSES, 1, MAX_OUTPUT, 0, 0)
    try:
        sandbox = MacOSSandbox()
        profile = sandbox._profile(
            (*map(Path, MACOS_PROGRAMS), *readable), (folder.root,))
        ran = SeatbeltSupervisor(sandbox.executable, profile).run(
            command, cwd=folder.checkout, environment=environment, stdin=b"", limits=limits)
    except (IsolationError, RunnerError) as error:
        raise SandboxRefused(str(error)) from error
    output = (ran.stdout + ran.stderr)[-KEEP_OUTPUT:]
    if ran.termination_reason in (COMPLETED, EXIT_NONZERO):
        return Ran(ran.returncode, output)
    # Too many processes, too much output, or something left running: never a clean exit.
    return Ran(-1, f"{output}\n[stopped: {ran.termination_reason}]",
               ran.termination_reason == WALL_LIMIT)
