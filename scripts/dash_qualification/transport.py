"""Small bounded transports. Only stdout can supply a native result."""

import ctypes
import errno
import json
import os
import select
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import IO, Any

from . import Evidence, Hold, decode, require

LIMIT = 256 * 1024
_PROC_PGRP_ONLY = 2  # Darwin sys/proc_info.h


def remaining(deadline: float) -> float:
    seconds = deadline - time.monotonic()
    require(seconds > 0, "timeout")
    return seconds


def _darwin_only_unreaped_leader(pid: int) -> bool:
    # libproc's PROC_PGRP_ONLY reports only the selected group, including
    # zombies. A full or failed query proves nothing. Never enumerate other groups.
    proc_listpids = ctypes.CDLL(None, use_errno=True).proc_listpids
    proc_listpids.argtypes = (ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_int)
    proc_listpids.restype = ctypes.c_int
    members = (ctypes.c_int * 8)()
    count = proc_listpids(_PROC_PGRP_ONLY, pid, members, ctypes.sizeof(members))
    return count == ctypes.sizeof(ctypes.c_int) and members[0] == pid


class OwnedProcess:
    """Keep the detached group pinned by the unreaped leader until after the signal."""

    def __init__(self, proc: subprocess.Popen[bytes]):
        self._proc = proc
        self.pid = proc.pid
        self.stdin, self.stdout, self.stderr = proc.stdin, proc.stdout, proc.stderr
        self._released = False
        self._lost = False

    @property
    def returncode(self) -> int | None:
        return self._proc.returncode

    def _exit_ready(self, timeout: float) -> bool:
        if self.returncode is not None:
            return True
        if sys.platform == "darwin":
            # NOTE_EXIT is non-reaping. ESRCH while adding the filter can mean
            # the exclusively owned leader already exited and is still unreaped.
            with closing(select.kqueue()) as queue:
                flags = select.KQ_EV_ADD | select.KQ_EV_ONESHOT
                note = select.kevent(
                    self.pid, filter=select.KQ_FILTER_PROC, flags=flags, fflags=select.KQ_NOTE_EXIT
                )
                events = queue.control([note], 1, timeout)
                if not events:
                    return False
                event = events[0]
                if event.flags & select.KQ_EV_ERROR:
                    if event.data == errno.ESRCH:
                        return True
                    raise Hold("process_exit_unconfirmed")
                require(bool(event.fflags & select.KQ_NOTE_EXIT), "process_exit_unconfirmed")
                return True
        deadline = time.monotonic() + timeout
        while True:
            try:
                if os.waitid(os.P_PID, self.pid, os.WEXITED | os.WNOWAIT | os.WNOHANG) is not None:
                    return True
            except ChildProcessError:
                self._lost = True
                raise Hold("process_ownership_lost") from None
            budget = deadline - time.monotonic()
            if budget <= 0:
                return False
            time.sleep(min(0.01, budget))

    def exited(self) -> bool:
        return self._exit_ready(0)

    def wait(self, timeout: float) -> int:
        require(self._exit_ready(timeout), "timeout")
        return self.release()

    def release(self) -> int:
        if self._released:
            require(self.returncode is not None, "process_ownership_lost")
            returncode = self.returncode
            assert returncode is not None
            return returncode
        self._released = True
        require(not self._lost and self.returncode is None, "process_ownership_lost")
        try:
            os.killpg(self.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except PermissionError:
            # Darwin rejects a group signal if its only member is the retained
            # zombie. Prove that exact state or refuse; do not retry by numeric
            # group ID after reaping, even for apparently benign errors.
            if not (
                sys.platform == "darwin"
                and self.exited()
                and _darwin_only_unreaped_leader(self.pid)
            ):
                raise Hold("process_group_unconfirmed") from None
        finally:
            code = self._proc.wait(timeout=0.5)
        return code


@contextmanager
def child(
    argv: list[str], work: Path, env: dict[str, str], deadline: float, *, rpc: bool = False
) -> Iterator[OwnedProcess]:
    remaining(deadline)
    require(
        signal.getsignal(signal.SIGCHLD) is signal.SIG_DFL
        and (sys.platform == "darwin" or hasattr(os, "waitid")),
        "unsupported_process_lifecycle",
    )
    proc = OwnedProcess(subprocess.Popen(
        argv,
        cwd=work,
        env=env,
        bufsize=0,
        start_new_session=True,
        stdin=subprocess.PIPE if rpc else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL if rpc else subprocess.PIPE,
    ))
    try:
        yield proc
    finally:
        try:
            if proc.stdin:
                proc.stdin.close()
        finally:
            try:
                proc.release()
            finally:
                for stream in (proc.stdout, proc.stderr):
                    if stream:
                        stream.close()


def command(
    argv: list[str], work: Path, env: dict[str, str], deadline: float
) -> tuple[int, str, str]:
    """No shell, terminal, ambient environment, output files or unbounded capture."""
    with child(argv, work, env, deadline) as proc:
        assert proc.stdout and proc.stderr
        pipes = [proc.stdout, proc.stderr]
        out = {pipe: bytearray() for pipe in pipes}
        while pipes:
            ready, _, _ = select.select(pipes, [], [], remaining(deadline))
            require(bool(ready), "timeout")
            for pipe in ready:
                data = os.read(pipe.fileno(), 8192)
                if not data:
                    pipes.remove(pipe)
                else:
                    out[pipe].extend(data)
                    require(len(out[pipe]) <= LIMIT, "output_limit")
        code = proc.wait(timeout=remaining(deadline))
        return code, out[proc.stdout].decode(), out[proc.stderr].decode()


class Rpc:
    """One outstanding stdio request. No server requests are answered."""

    def __init__(self, reader: IO[bytes], writer: IO[bytes], deadline: float, instance: str):
        self.reader, self.writer = reader, writer
        self.deadline, self.instance = deadline, instance
        self.buffer = bytearray()
        self.counter = self.total = 0

    def _send(self, data: dict[str, Any]) -> None:
        # Process already queued interpositions and duplicate replies before another send.
        self.drain()
        remaining(self.deadline)
        line = (json.dumps(data) + "\n").encode()
        os.set_blocking(self.writer.fileno(), False)
        require(os.write(self.writer.fileno(), line) == len(line), "incomplete_request")

    def initialized(self) -> None:
        self._send({"method": "initialized", "params": {}})

    def _read(self, *, finishing: bool = False) -> dict[str, Any] | None:
        while b"\n" not in self.buffer:
            ready, _, _ = select.select([self.reader], [], [], remaining(self.deadline))
            require(bool(ready), "timeout")
            chunk = os.read(self.reader.fileno(), 8192)
            if not chunk:
                if finishing:
                    require(not self.buffer, "partial_native_frame")
                    return None
                raise Hold("native_closed")
            self.total += len(chunk)
            require(self.total <= LIMIT, "output_limit")
            self.buffer.extend(chunk)
        line, _, self.buffer = self.buffer.partition(b"\n")
        msg = decode(bytes(line))
        require(msg.get("jsonrpc", "2.0") == "2.0", "unexpected_protocol")
        return msg

    def drain(self) -> None:
        while self.buffer or select.select([self.reader], [], [], 0)[0]:
            message = self._read()
            if message is None or "method" not in message:
                raise Hold("unsolicited_result")
            self._notice(message)

    def finish(self) -> None:
        # EOF can provoke pending server requests. Never send another frame;
        # drain the same strict decoder until a proved, complete stdout EOF.
        self.writer.close()
        while (message := self._read(finishing=True)) is not None:
            require("method" in message, "unsolicited_result")
            self._notice(message)

    def _notice(self, msg: dict[str, Any]) -> None:
        method = msg["method"]
        if method in (
            "mcpServer/elicitation/request",
            "item/commandExecution/requestApproval",
            "item/fileChange/requestApproval",
            "item/permissions/requestApproval",
            "item/tool/requestUserInput",
            "applyPatchApproval",
            "execCommandApproval",
        ):
            raise Hold("native_approval", Evidence.PENDING)
        if method.startswith(("account/", "modelProvider/auth", "mcpServer/oauth")):
            raise Hold("account_interposition")
        require("id" not in msg, "unexpected_server_request")
        require("error" not in msg and "result" not in msg, "ambiguous_notification")
        if method == "mcpServer/startupStatus/updated":
            info = msg["params"]
            require(
                info["name"] == self.instance
                and info.get("environmentId") is None
                and info["status"] in ("starting", "ready")
                and info.get("error") is None,
                "mcp_startup",
            )
        elif method == "remoteControl/status/changed":
            require(
                msg["params"]["status"] in ("disabled", "disconnected", "notConnected"),
                "unexpected_remote_control",
            )
        else:
            require(
                method
                in (
                    "thread/started",
                    "thread/status/changed",
                    "thread/readState/changed",
                    "thread/environment/connected",
                    "item/mcpToolCall/progress",
                ),
                "unexpected_notification",
            )

    def send(self, method: str, params: dict[str, Any]) -> None:
        self.counter += 1
        self._send({"method": method, "params": params, "id": self.counter})

    def result(self) -> dict[str, Any]:
        while True:
            msg = self._read()
            if msg is None:
                raise Hold("native_closed")
            if "method" in msg:
                self._notice(msg)
                continue
            require(type(msg.get("id")) is int and msg["id"] == self.counter, "stale_response")
            require("error" not in msg, "rpc_error")
            require(msg.keys() <= {"jsonrpc", "id", "result"}, "ambiguous_response")
            require(isinstance(msg.get("result"), dict), "invalid_response")
            return msg["result"]

    def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.send(method, params)
        return self.result()
