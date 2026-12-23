"""Small bounded transports. Only stdout can supply a native result."""

import json
import os
import select
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import IO, Any

from . import Evidence, Hold, decode, require

LIMIT = 256 * 1024


def remaining(deadline: float) -> float:
    seconds = deadline - time.monotonic()
    require(seconds > 0, "timeout")
    return seconds


@contextmanager
def child(
    argv: list[str], work: Path, env: dict[str, str], deadline: float, *, rpc: bool = False
) -> Iterator[subprocess.Popen[bytes]]:
    remaining(deadline)
    proc = subprocess.Popen(
        argv,
        cwd=work,
        env=env,
        bufsize=0,
        start_new_session=True,
        stdin=subprocess.PIPE if rpc else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL if rpc else subprocess.PIPE,
    )
    try:
        yield proc
    finally:
        if proc.stdin:
            proc.stdin.close()
        try:
            proc.wait(timeout=0.3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=0.5)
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

    def _read(self) -> dict[str, Any]:
        while b"\n" not in self.buffer:
            ready, _, _ = select.select([self.reader], [], [], remaining(self.deadline))
            require(bool(ready), "timeout")
            chunk = os.read(self.reader.fileno(), 8192)
            require(bool(chunk), "native_closed")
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
