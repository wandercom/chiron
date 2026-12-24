"""Bounded evidence for one host observation. No Factory or client startup at import."""

import json
import re
import secrets
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal, TypedDict


class Evidence(StrEnum):
    UNSUPPORTED = "unsupported"
    HELD = "held"
    CAPABILITY = "capability_only"
    CONFIGURED = "configured"
    PENDING = "approval_or_trust_pending"
    CONNECTION = "authenticated_connection"
    INVENTORY = "authenticated_inventory"
    QUEUED = "synthetic_task_queued"


# Public contract references. None of these values is a local installation observation.
CLIENTS = {
    "codex": ("0.179.0", "app-server HTTP MCP inventory and explicit host tool call"),
    "claude": ("2.1.352", "named HTTP mcp list health only"),
    "cursor": ("2026.12.15-99da7c2", "project .cursor/mcp.json, mcp list and list-tools"),
    "grok": ("2.0.21", "mcp add and list-tools subject to folder trust"),
    "agy": ("1.6.0", "scoped mcp_server config and ACP HTTP capability"),
    "muse": ("1.5.4", "project add and ACP HTTP capability, discovery can be empty"),
}
UNQUALIFIED = ("gemini", "duet", "slack-grokbot")
ACCOUNTS = {"test-alice": "account-a", "test-bob": "account-b"}
SENTENCE = "Synthetic Dash queue transport check."
TOKEN_ENV = "DASH_QUALIFICATION_BEARER"


class Hold(Exception):
    """Only internal reason codes cross the diagnostic boundary."""

    def __init__(self, code: str, evidence: Evidence = Evidence.HELD):
        self.code, self.evidence = code, evidence


def require(condition: bool, code: str) -> None:
    if not condition:
        raise Hold(code)


def exact(left: Any, right: Any) -> bool:
    # JSON equality must distinguish 1, true and 1.0, including inside tool schemas.
    return json.dumps(left, sort_keys=True, allow_nan=False) == json.dumps(
        right, sort_keys=True, allow_nan=False
    )


def decode(data: bytes) -> dict[str, Any]:
    def invalid_number(_: str) -> None:
        raise Hold("invalid_number")

    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = dict(pairs)
        require(len(result) == len(pairs), "duplicate_field")
        return result

    obj = json.loads(data.decode("utf-8"), object_pairs_hook=unique, parse_constant=invalid_number)
    require(isinstance(obj, dict), "invalid_message")
    return obj


@dataclass(frozen=True)
class Scope:
    """Only synthetic identifiers are accepted. There is no user-supplied task text."""

    client: str
    instance: str
    principal: str
    host_prove_task: str | None = None
    operation_id: str = field(default_factory=lambda: secrets.token_hex(16), init=False)

    def _validate(self, principal_allowed: bool) -> None:
        require(self.client in ("codex", "claude"), "unsupported_probe")
        require(bool(re.fullmatch(r"dash-test-[0-9]{2}", self.instance)), "invalid_instance")
        require(principal_allowed, "invalid_principal")
        if self.host_prove_task is not None:
            require(
                self.client == "codex" and self.host_prove_task == self.task_id,
                "invalid_host_proof",
            )

    @property
    def task_id(self) -> str:
        return f"{self.instance}-{self.principal}"


@dataclass(frozen=True)
class Target(Scope):
    def __post_init__(self) -> None:
        self._validate(self.principal in ACCOUNTS)

    @property
    def account(self) -> str:
        return ACCOUNTS[self.principal]


@dataclass(frozen=True)
class ActualTarget(Scope):
    def __post_init__(self) -> None:
        self._validate(self.principal == self.client)

    @property
    def detail(self) -> str:
        return f"Disposable Dash transport check {self.operation_id}"


@dataclass
class Observation:
    """Produced by the private server, independently of native stdout."""

    instance: str | None = None
    protocol_version: str | None = None
    principal: str | None = None
    account: str | None = None
    initialize_received: bool = False
    initialized: bool = False
    tools_listed: bool = False
    add_received: bool = False
    inserted: bool = False
    readback_received: bool = False
    refused: bool = False


class QueueTask(TypedDict):
    """Exact row projection. There is deliberately no executor or completion claim."""

    task_id: str
    kind: Literal["agent"]
    owner: str
    account: str
    sentence: str
    operation_id: str
    version: Literal[1]
    state: Literal["queued"]


class OrdinaryTask(TypedDict):
    agent: str
    task_id: str
    kind: Literal["agent"]
    sentence: str
    detail: str
    status: Literal["queued"]
    version: Literal[1]


@dataclass
class Report:
    receipt_version: Literal[1] = 1
    client: str = "unknown"
    mode: Literal["capability", "read_only", "codex_host_proof"] | None = None
    evidence: Evidence = Evidence.HELD
    reason: str = "invalid_request"
    reference_version: str | None = None
    capability: str | None = None
    client_version: str | None = None
    target: Scope | None = None
    configured: bool = False
    cli_connected: bool = False
    tools: tuple[str, ...] = ()
    preflight_absent: bool = False
    add_sent: bool = False
    owner_match: bool = False


@dataclass
class Receipt(Report):
    server: Observation = field(default_factory=Observation)
    task: QueueTask | None = None


@dataclass
class ActualReceipt(Report):
    """Ordinary Dash exposes responses, never the fixture's independent insert witness."""

    backend: Literal["actual_dash_b45e389"] = "actual_dash_b45e389"
    source: Literal["codex_app_server", "claude_mcp_list_and_host_tools_list"] | None = None
    task: OrdinaryTask | None = None
