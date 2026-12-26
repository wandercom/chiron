"""Resolve role choices without approving models or substituting after failures.

User arguments/environment override local defaults, which override shipped defaults.
An empty model delegates to the selected CLI's configuration and built-in default.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tomllib
from collections.abc import Mapping
from pathlib import Path

ROLES = ("validator", "orchestrator", "coder", "tester")
FIELDS = ("agent", "model", "effort")
DEFAULTS = {
    role: {"agent": "agy" if role == "orchestrator" else "codex", "model": "", "effort": ""}
    for role in ROLES
}


def configuration(env: Mapping[str, str]) -> dict:
    path = Path(
        env.get("FACTORY_CONFIG", str(Path(env.get("HOME", "~")) / ".config/factory/config.toml"))
    )
    if path.exists() or "FACTORY_CONFIG" in env:
        with path.open("rb") as stream:
            config = tomllib.load(stream)
        unknown = config.keys() - {"roles", "system_one"}
        roles = config.get("roles", {})
        if unknown or not isinstance(roles, dict) or roles.keys() - set(ROLES):
            raise ValueError(f"invalid role defaults in {path}")
        for name, settings in roles.items():
            if not isinstance(settings, dict) or settings.keys() - set(FIELDS):
                raise ValueError(f"invalid settings for {name} in {path}")
            if any(not isinstance(v, str) or "\0" in v for v in settings.values()):
                raise ValueError(f"role choices must be literal strings in {path}")
        screen = config.get("system_one", {})
        if (not isinstance(screen, dict) or screen.keys() - {"profile"}
                or ("profile" in screen and not isinstance(screen["profile"], bool))):
            raise ValueError(f"invalid System One settings in {path}")
        return config
    return {}


def system_one_profile(environ: Mapping[str, str] | None = None) -> bool:
    """Resolve explicit profile permission; never inspect a profile or credential value."""
    env = os.environ if environ is None else environ
    configured = configuration(env).get("system_one", {}).get("profile", False)
    if "FACTORY_SYSTEM_ONE_PROFILE" in env:
        value = env["FACTORY_SYSTEM_ONE_PROFILE"]
        if value not in {"0", "1"}:
            raise ValueError("FACTORY_SYSTEM_ONE_PROFILE must be 0 or 1")
        return value == "1"
    return configured


def resolve(
    role: str,
    *,
    explicit: Mapping[str, str] | None = None,
    environ: Mapping[str, str] | None = None,
) -> dict[str, str]:
    env = os.environ if environ is None else environ
    chosen = dict(DEFAULTS[role])
    chosen.update(configuration(env).get("roles", {}).get(role, {}))
    overrides = {
        field: env[f"FACTORY_{role.upper()}_{field.upper()}"]
        for field in FIELDS
        if f"FACTORY_{role.upper()}_{field.upper()}" in env
    }
    overrides.update(explicit or {})
    # A model default for one CLI must not accidentally select a model on another.
    if "agent" in overrides and overrides["agent"] != chosen["agent"]:
        chosen.update(model="", effort="")
    chosen.update(overrides)
    if not chosen["agent"] or any("\0" in value for value in chosen.values()):
        raise ValueError("role choices must name an agent and contain no NUL bytes")
    if chosen["effort"] == "persistent":
        author_effort(chosen["agent"], chosen["effort"], chosen["model"])
    return chosen


def author_effort(agent: str, effort: str, model: str = "") -> None:
    """The author-launch syntax, independent of provider availability."""
    # This is the native Codex reasoning option, not the resident-lane flag.
    if effort == "persistent":
        if agent not in {"codex", "codex-interactive"} or model != "gpt-6.3-astra":
            raise ValueError("persistent effort requires hosted Codex and explicit gpt-6.3-astra")
        return
    if effort not in {"", "minimal", "low", "medium", "high", "xhigh", "max"}:
        raise ValueError("--effort must be minimal|low|medium|high|xhigh|max")
    if agent in {"cursor-agent", "codex-ollama"} and effort:
        raise ValueError(f"{agent} takes its effort from the model name or config, not --effort")


def retained_codex_effort(record: object, original_model: str) -> str:
    """Validate metadata only; never authorize or perform session recovery."""
    if not isinstance(record, dict):
        raise ValueError("turn record metadata is malformed")
    effort = record.get("effort", "")
    model = record.get("model", "")
    if not isinstance(effort, str) or not isinstance(model, str):
        raise ValueError("turn record metadata is malformed")
    if effort == "persistent" and (
        record.get("agent") not in ("codex", "codex-interactive")
        or model != original_model
    ):
        raise ValueError("turn record adapter/model differs from original launch")
    author_effort("codex-interactive", effort, model)
    return effort


def read_retained_codex_effort(path: Path, original_model: str) -> str:
    """Read only literal turn metadata; duplicate or non-JSON values are malformed."""
    def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("turn record metadata is malformed")
            result[key] = value
        return result

    def invalid_constant(value: str) -> None:
        raise ValueError("turn record metadata is malformed")

    with path.open(encoding="utf-8") as stream:
        record = json.load(stream, object_pairs_hook=unique, parse_constant=invalid_constant)
    return retained_codex_effort(record, original_model)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=ROLES)
    for field in FIELDS:
        parser.add_argument(f"--{field}")
    args = parser.parse_args()
    try:
        settings = resolve(
            args.role,
            explicit={
                field: vars(args)[field] for field in FIELDS if vars(args)[field] is not None
            },
        )
        for field in FIELDS:
            sys.stdout.buffer.write(settings[field].encode() + b"\0")
    except (OSError, ValueError) as error:
        print(f"model-settings: {error}", file=sys.stderr)
        return 64
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
