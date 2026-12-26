"""Qualify and supervise the same offline Python boundary for every scratch check."""

import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from factory_runtime.isolation import IsolatedProcessResult, IsolationError, MacOSSandbox
from factory_runtime.runner import RunnerLimits, RunnerProcessResult
from factory_runtime.runner_isolation import SeatbeltSupervisor, _filter, _scheme_string
from factory_runtime.runner_termination import COMPLETED

LIMITS = RunnerLimits(15, 10, 1, 1, 65536, 0, 0)
FLAGS = ["-I", "-B", "-S"]


class ScratchPython(MacOSSandbox):
    """Use the Factory denial probes without granting model networking or ambient tools."""

    def __init__(self, python: Path, repo: Path) -> None:
        super().__init__()
        self.python = python
        self.runtime = Path(sys.base_prefix).resolve(strict=True)
        if (
            self.runtime.parent == self.runtime
            or self.runtime.is_relative_to(repo)
            or repo.is_relative_to(self.runtime)
        ):
            raise IsolationError("unsafe Python runtime grant")

    def run(
        self,
        command: Sequence[str],
        *,
        cwd: str | Path,
        readable_paths: Sequence[str | Path] = (),
        writable_paths: Sequence[str | Path] = (),
        environment: Mapping[str, str] | None = None,
        stdin_bytes: bytes | None = None,
    ) -> IsolatedProcessResult:
        """MacOSSandbox.qualify dispatches its own trusted Python probe through this method."""
        if not command or command[0] != sys.executable or stdin_bytes is not None:
            raise IsolationError("unexpected qualification command")
        result = self.dispatch(
            (str(self.python), *FLAGS, *command[1:]),
            Path(cwd),
            tuple(map(Path, readable_paths)),
            tuple(map(Path, writable_paths)),
            environment,
        )
        if result.termination_reason != COMPLETED:
            raise IsolationError("incomplete qualification")
        return IsolatedProcessResult(
            result.command, result.returncode, result.stdout, result.stderr
        )

    def dispatch(
        self,
        command: tuple[str, ...],
        cwd: Path,
        readable: tuple[Path, ...],
        writable: tuple[Path, ...] = (),
        probe_env: Mapping[str, str] | None = None,
    ) -> RunnerProcessResult:
        if command[:4] != (str(self.python), *FLAGS):
            raise IsolationError("unqualified executable or Python options")
        reads = " ".join(_filter(p) for p in (self.python, self.runtime, *readable, *writable))
        writes = " ".join(_filter(p) for p in writable)
        profile = f"""(version 1)
(deny default)
(import "system.sb")
(deny network*)
(deny process-fork)
(deny file-write*)
(allow process-exec (literal {_scheme_string(str(self.python))}))
(allow file-read-metadata)
(allow file-read* file-map-executable
    (subpath "/System")
    (subpath "/usr/lib")
    (subpath "/usr/share")
    (subpath "/private/var/db/dyld")
    (literal "/dev/null")
    (literal "/dev/urandom")
    {reads})
(allow file-write* (literal "/dev/null") {writes})
"""
        return SeatbeltSupervisor(self.executable, profile).run(
            command,
            cwd=cwd,
            stdin=b"",
            limits=LIMITS,
            environment={
                "HOME": str(cwd),
                "TMPDIR": str(cwd),
                "LANG": "C.UTF-8",
                "LC_ALL": "C.UTF-8",
                **(probe_env or {}),
            },
        )
