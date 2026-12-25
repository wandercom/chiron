"""Native Agy plan route checks: withhold alternate billing routes without claiming a seat.

Only documented routing metadata is classified; credentials and unrelated settings are never
decoded or emitted. The vendor's native account and administrative settings stay untouched.
"""
from __future__ import annotations

import json
import os
import re
import stat
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

ROUTE_ENV = (
    "GEMINI_API_KEY", "GOOGLE_API_KEY", "AGY_ADC_AUTH", "GOOGLE_GEMINI_BASE_URL",
    "GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_CLOUD_QUOTA_PROJECT", "GOOGLE_CLOUD_LOCATION",
    "GOOGLE_GENAI_USE_VERTEXAI", "GOOGLE_GENAI_USE_ENTERPRISE",
    "AGY_LLM_GATEWAY_URL", "AGY_LLM_GATEWAY_API_KEY", "AGY_LLM_GATEWAY_WIRE_PROTOCOL",
    "AGY_LLM_GATEWAY_HEADERS", "AGY_LLM_GATEWAY_MODELS", "AGY_LLM_GATEWAY_TIER_FLASH_LITE",
    "AGY_LLM_GATEWAY_TIER_FLASH", "AGY_LLM_GATEWAY_TIER_PRO", "AGY_LLM_GATEWAY_CA_CERT",
    "AGY_LLM_GATEWAY_CLIENT_CERT", "AGY_LLM_GATEWAY_CLIENT_KEY", "AGY_LLM_GATEWAY_PROXY_URL",
)
REMEDIATION = (
    "select the intended native Google account plan in Antigravity; if configured by your "
    "administrator, ask them to resolve the billing route. Factory does not override it."
)
SIGNED_IN = "agy-native-signed-in:billing-entitlement-unknown"

Kind = Literal["cli", "shared", "acp", "managed"]
State = Literal["clear", "incompatible", "unknown"]
MAX_BYTES = 256 * 1024
MAX_DEPTH = 32

# Tokenize JSON without decoding unknown values, including credential strings.
_STRING = re.compile(r'"(?:[^"\\\x00-\x1f]|\\(?:["\\/bfnrt]|u[0-9A-Fa-f]{4}))*"')
_ATOM = re.compile(r'true|false|null|-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?')
_SPACE = re.compile(r"[ \t\r\n]*")


@dataclass(frozen=True)
class RoutingEvidence:
    state: State
    reasons: tuple[str, ...] = ()


def plan_environment(environ: Mapping[str, str]) -> dict[str, str]:
    """Remove Agy billing-specific routing, not the operator's general TLS/proxy/config."""
    return {name: value for name, value in environ.items() if name not in ROUTE_ENV}


def managed_policy_path() -> Path:
    if sys.platform == "darwin":
        return Path("/Library/Application Support/Antigravity/admin_settings.json")
    if sys.platform == "win32":
        return (Path(os.environ.get("ProgramData", r"C:\ProgramData"))
                / "Antigravity/admin_settings.json")
    return Path("/etc/antigravity/admin_settings.json")


def _selectors(kind: Kind) -> dict[tuple[str, ...], tuple[str, str]]:
    gateway: dict[tuple[str, ...], tuple[str, str]] = {
        ("gateway", "url"): ("presence", "gateway-route"),
        ("gateway", "apiKey"): ("presence", "gateway-route"),
    }
    adc: dict[tuple[str, ...], tuple[str, str]] = {
        ("userSettings", "enableAdc"): ("true", "adc-route"),
    }
    if kind == "cli":
        return {("modelProvider",): ("gemini", "api-key-route")}
    if kind == "acp":
        return {("auth", "type"): ("gateway", "gateway-route")}
    return {**gateway, **adc}


class _RouteParser:
    """Walk a bounded JSON document, extracting only known route boolean/enum/presence."""

    def __init__(self, text: str, selected: dict[tuple[str, ...], tuple[str, str]]) -> None:
        self.text = text
        self.index = 0
        self.selected = selected
        self.prefixes = {path[:length] for path in selected for length in range(len(path))}
        self.reasons: dict[tuple[str, ...], str] = {}
        self.duplicates: set[tuple[str, ...]] = set()
        self.ambiguous = False

    def _space(self) -> None:
        match = _SPACE.match(self.text, self.index)
        assert match is not None
        self.index = match.end()

    def _peek(self) -> str:
        self._space()
        return self.text[self.index:self.index + 1]

    def _eat(self, expected: str) -> None:
        if self._peek() != expected:
            raise ValueError("metadata")
        self.index += 1

    def _string(self) -> str:
        self._space()
        match = _STRING.match(self.text, self.index)
        if match is None:
            raise ValueError("metadata")
        self.index = match.end()
        return match.group()

    def _scalar(self, path: tuple[str, ...] | None) -> None:
        selector = self.selected.get(path) if path is not None else None
        if self._peek() == '"':
            token = self._string()
            if selector is not None:
                assert path is not None
                expected, reason = selector
                if expected == "presence":
                    # URL/key presence is enough: never decode or return its value.
                    if token != '""':
                        self.reasons[path] = reason
                elif expected in ("gemini", "gateway"):
                    # Only these documented enum values have meaning. An unexpected string
                    # is not a route assertion; never emit it.
                    if len(token) <= 64 and json.loads(token) == expected:
                        self.reasons[path] = reason
                else:
                    self.ambiguous = True
        else:
            match = _ATOM.match(self.text, self.index)
            if match is None:
                raise ValueError("metadata")
            self.index = match.end()
            if selector is not None:
                assert path is not None
                expected, reason = selector
                if expected == "true" and match.group() == "true":
                    self.reasons[path] = reason
                elif (expected == "true" and match.group() != "false"
                        or expected != "true" and match.group() != "null"):
                    self.ambiguous = True

    def _value(self, path: tuple[str, ...] | None, depth: int) -> None:
        if depth > MAX_DEPTH:
            raise ValueError("metadata")
        first = self._peek()
        if first == "{":
            if path in self.selected:
                self.ambiguous = True
            self._eat("{")
            seen: set[str] = set()
            if self._peek() != "}":
                while True:
                    key = self._string()
                    child = None
                    if path in self.prefixes:
                        # Decode property names only on selected prefixes; never unknown values.
                        name = json.loads(key)
                        assert path is not None
                        follow = (*path, name)
                        if follow in self.prefixes or follow in self.selected:
                            if name in seen:
                                self.ambiguous = True
                                self.duplicates.add(follow)
                            seen.add(name)
                            child = follow
                    self._eat(":")
                    self._value(child, depth + 1)
                    if self._peek() != ",":
                        break
                    self._eat(",")
            self._eat("}")
        elif first == "[":
            if path in self.selected or path in self.prefixes:
                self.ambiguous = True
            self._eat("[")
            if self._peek() != "]":
                while True:
                    self._value(None, depth + 1)
                    if self._peek() != ",":
                        break
                    self._eat(",")
            self._eat("]")
        else:
            if path in self.prefixes:
                self.ambiguous = True
            self._scalar(path)

    def read(self) -> RoutingEvidence:
        if self._peek() != "{":
            raise ValueError("metadata")
        self._value((), 0)
        if self._peek():
            return RoutingEvidence("unknown", ("metadata-unavailable",))
        # A duplicate selector or ancestor makes only that indicator ambiguous.
        # A distinct, unambiguous positive route is still an explicit mismatch.
        reasons = {reason for path, reason in self.reasons.items()
                   if not any(path[:len(prefix)] == prefix for prefix in self.duplicates)}
        if reasons:
            return RoutingEvidence("incompatible", tuple(sorted(reasons)))
        if self.ambiguous:
            return RoutingEvidence("unknown", ("metadata-unavailable",))
        return RoutingEvidence("clear")


def inspect_routing_file(path: Path, *, kind: Kind) -> RoutingEvidence:
    """Known rule indicators only; fail to unknown on invalid or unbounded metadata."""
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
                             | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(descriptor, "rb") as handle:
            metadata = os.fstat(handle.fileno())
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > MAX_BYTES:
                return RoutingEvidence("unknown", ("metadata-unavailable",))
            raw = handle.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            return RoutingEvidence("unknown", ("metadata-unavailable",))
        return _RouteParser(raw.decode("utf-8"), _selectors(kind)).read()
    except FileNotFoundError:
        return RoutingEvidence("clear")
    except (OSError, UnicodeError, ValueError, RecursionError):
        return RoutingEvidence("unknown", ("metadata-unavailable",))


def inspect_plan_routes(environ: Mapping[str, str], *, cwd: Path | None = None) -> RoutingEvidence:
    """Inspect selected metadata relative to the actual provider workspace."""
    workspace = Path.cwd() if cwd is None else cwd
    home = environ.get("HOME")
    gemini = environ.get("GEMINI_HOME")
    routes = [inspect_routing_file(managed_policy_path(), kind="managed")]
    if home:
        routes.append(inspect_routing_file(
            workspace / home / ".gemini/config/config.json", kind="shared"))
    else:
        routes.append(RoutingEvidence("unknown", ("metadata-unavailable",)))
    if gemini or home:
        selected = workspace / gemini if gemini else workspace / (home or "") / ".gemini"
        routes.extend((
            inspect_routing_file(selected / "antigravity-cli/settings.json", kind="cli"),
            inspect_routing_file(selected / "antigravity-acp/settings.json", kind="acp"),
        ))
    reasons = tuple(sorted({reason for item in routes for reason in item.reasons}))
    if any(item.state == "incompatible" for item in routes):
        return RoutingEvidence("incompatible", reasons)
    if any(item.state == "unknown" for item in routes):
        return RoutingEvidence("unknown", reasons)
    return RoutingEvidence("clear")


def mismatch(evidence: RoutingEvidence) -> str:
    return "Agy billing route mismatch (" + ", ".join(evidence.reasons) + "). " + REMEDIATION


def status_route(text: str) -> RoutingEvidence:
    """Recognize only explicit known alternate authentication labels, not account identity."""
    labels = {
        "gemini api key": "api-key-route",
        "enterprise gateway": "gateway-route",
        "authenticated via enterprise gateway": "gateway-route",
        "application default credentials": "adc-route",
        "authenticated via application default credentials": "adc-route",
    }
    reasons = set()
    for line in text.splitlines():
        label = line.strip().casefold()
        if label.startswith("authentication:"):
            label = label.removeprefix("authentication:").strip()
        if label in labels:
            reasons.add(labels[label])
    if reasons:
        return RoutingEvidence("incompatible", tuple(sorted(reasons)))
    return RoutingEvidence("unknown", ("metadata-unavailable",))
