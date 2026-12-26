"""A resident run is either ordinary or bound at creation to one local Dash controller.

The controller and its short-lived authorization are outside both target and runs.
Only the run's immutable assignment selects a task. A new attempt cannot change it.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
import socket
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from dash_client import Dash

HERE = Path(__file__).resolve().parent
MARKER = "lifecycle-dash.json"
SUBJECT = ("tenant", "instance", "principal", "assignment_id", "role")


class DashError(ValueError):
    """Only local diagnostics cross the boundary, never an HTTP or MCP error body."""

    def __init__(self, reason: str, state: str = "held"):
        self.state = state
        self.reason = reason
        super().__init__(f"Dash admission {state}: {reason}")


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value = dict(pairs)
    if len(pairs) != len(value):
        raise ValueError("duplicate JSON field")
    return value


def decode(raw: bytes) -> dict[str, Any]:
    def invalid(_: str) -> None:
        raise ValueError("invalid number")

    value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=invalid)
    if not isinstance(value, dict):
        raise ValueError("expected JSON object")
    return value


def port(endpoint: str) -> int:
    match = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/mcp", endpoint)
    if not match or int(match[1]) > 65535:
        raise DashError("expected a literal loopback Dash /mcp endpoint")
    return int(match[1])


def canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def private(path: Path) -> bytes:
    """Read one bounded owner-only file. Refuse links, devices and partial reads."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_nlink != 1 or info.st_mode & 0o077 or info.st_size > 16384):
            raise DashError("unsafe controller file")
        raw = stream.read(16385)
        if len(raw) != info.st_size or os.fstat(fd).st_mtime_ns != info.st_mtime_ns:
            raise DashError("controller file changed during read")
        return raw


@dataclass(frozen=True)
class Policy:
    directory: Path
    endpoint: str
    binding: dict[str, Any]
    creation: dict[str, Any]

    @property
    def fence(self) -> Path:
        return self.directory / (self.binding["task_id"] + ".json")

    @property
    def declaration(self) -> str:
        b = self.binding
        return (f"Dash task {b['task_id']} ({b['tenant']}/{b['instance']}/{b['principal']}). "
                "Only the Validator reports on this existing task. The Orchestrator only "
                "checks delivery. No native or Kindex task for this assignment. "
                "Kindex remains available for memory.")

    def authorize(self, only: str) -> dict[str, Any]:
        try:
            grant = decode(private(self.directory / "dispatch.json"))
            if (set(grant) != {"schema", "policy_sha256", "generation", "attempt", "seat",
                               "expires_at", "token_sha256"}
                    or grant["schema"] != "factory-dash-dispatch/1"
                    or grant["policy_sha256"] != self.binding["policy_sha256"]
                    or only not in ("", "orchestrator") or grant["seat"] != (only or "all")
                    or type(grant["generation"]) is not int or not 1 <= grant["generation"] < 2**53
                    or not isinstance(grant["attempt"], str)
                    or not re.fullmatch("[0-9a-f]{32}", grant["attempt"])
                    or not isinstance(grant["token_sha256"], str)
                    or not re.fullmatch("[0-9a-f]{64}", grant["token_sha256"])
                    or type(grant["expires_at"]) is not int
                    or not time.time() < grant["expires_at"] < 2**53):
                raise DashError("expired, unsupported or mismatched dispatch authorization")
            return grant
        except DashError:
            raise
        except (OSError, ValueError, RecursionError):
            raise DashError("missing or invalid dispatch authorization") from None

    def session(self, grant: dict[str, Any]) -> Dash:
        # Only load the fixed sibling after validating its pin. Never interpret a command,
        # token path, tool name or request body from a run record or provider.
        client = importlib.import_module("harness.dash_client")
        if client.__file__ != str(HERE / "dash_client.py"):
            raise DashError("unexpected Dash client path")
        try:
            token = private(self.directory / "dash.token").decode("ascii").removesuffix("\n")
        except (ValueError, OSError):
            raise DashError("protected Dash token unavailable") from None
        if (not re.fullmatch(r"[A-Za-z0-9._~+/-]{1,4096}={0,2}", token)
                or digest(token.encode()) != grant["token_sha256"]):
            raise DashError("invalid or replaced protected Dash token")
        return client.Dash(self.endpoint, token, self.binding, self.creation, grant["expires_at"])


def policy(root: Path, doc: dict[str, Any]) -> Policy:
    """Validate the exact owner reference on every use. Never discover it in the checkout."""
    try:
        path = Path(os.environ.get("FACTORY_DASH_CONTRACT", ""))
        expected = os.environ.get("FACTORY_DASH_DIGEST", "")
        if (os.environ.get("FACTORY_REQUIRE_DASH", "1") != "1" or not path.is_absolute()
                or not re.fullmatch("[0-9a-f]{64}", expected)):
            raise DashError("required owner contract and digest are missing or disabled")
        directory = path.parent
        info = directory.stat()
        if (path != path.resolve(strict=True) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077 or directory.is_relative_to(doc["repository"])
                or directory.is_relative_to(root.parent)):
            raise DashError("use a private controller directory outside repository and runs")
        raw = private(path)
        if digest(raw) != expected:
            raise DashError("owner contract digest mismatch")
        data = decode(raw)
        source = HERE / "dash_client.py"
        if source.is_symlink() or not source.is_file():
            raise DashError("fixed Dash client unavailable")
        fixed = {
            "schema": "factory-dash/1", "transport": "dash-mcp-loopback/1",
            "entrypoint": str(HERE / "run_record.py"), "host": socket.gethostname(),
            "run_root": str(root), "role": "resident", "repository": doc["repository"],
            "resolved_commit": doc["resolved_commit"], "task_digest": doc["task_digest"],
            "client_sha256": digest(source.read_bytes()),
        }
        if (set(data) != set(fixed) | set(SUBJECT) | {"endpoint"}
                or any(data[key] != value for key, value in fixed.items())
                or not all(isinstance(v, str) for v in data.values())
                or any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", data[k])
                       for k in SUBJECT)):
            raise DashError("unsupported policy or wrong host, client, entrypoint or assignment")
        port(data["endpoint"])
        subject = {"namespace": "factory/1", **{key: data[key] for key in SUBJECT}}
        task_id = "dash-" + digest(canonical(subject))[:48]
        creation = {
            "contract_version": 1, "kind": "agent", "task_id": task_id,
            "sentence": f"Coordinate Factory assignment {data['assignment_id']} "
                        f"({data['task_digest']}).",
        }
        binding = {
            **subject, "task_id": task_id, "creation_sha256": digest(canonical(creation)),
            "policy_sha256": expected, "ref_sha256": digest(os.fsencode(path)),
        }
        return Policy(directory, data["endpoint"], binding, creation)
    except DashError:
        raise
    except (OSError, KeyError, ValueError, RuntimeError, TypeError):
        raise DashError("required Dash owner contract unavailable or invalid") from None
