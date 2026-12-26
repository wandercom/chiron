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



ASSIGNMENT_BRIEF_VERSION = 1


def _checked_assignments(
    choices: Mapping[str, Mapping[str, str]], roles: tuple[str, ...],
) -> dict[str, dict[str, str]]:
    """Validate literal selection metadata; do not select or authorize a model."""
    if not isinstance(choices, Mapping) or set(choices) != set(roles):
        raise ValueError("role assignment metadata has incorrect roles")
    result: dict[str, dict[str, str]] = {}
    for role in roles:
        selection = choices[role]
        if not isinstance(selection, Mapping) or set(selection) != set(FIELDS):
            raise ValueError("role assignment metadata has incorrect fields")
        if any(not isinstance(selection[field], str) or "\0" in selection[field]
               for field in FIELDS) or not selection["agent"]:
            raise ValueError("role assignment metadata must contain literal choices")
        if selection["effort"] == "persistent":
            author_effort(selection["agent"], selection["effort"], selection["model"])
        result[role] = {field: selection[field] for field in FIELDS}
    return result


def assignment_record(choices: Mapping[str, Mapping[str, str]]) -> dict[str, object]:
    """Retain exact initial resolved selections for a new run."""
    return {"version": ASSIGNMENT_BRIEF_VERSION, "choices": _checked_assignments(choices, ROLES)}


def read_assignment_record(value: object) -> dict[str, dict[str, str]]:
    """Refuse malformed versioned role metadata rather than inventing defaults."""
    if (not isinstance(value, dict) or set(value) != {"version", "choices"}
            or type(value["version"]) is not int or value["version"] != ASSIGNMENT_BRIEF_VERSION):
        raise ValueError("invalid retained role assignment metadata")
    return _checked_assignments(value["choices"], ROLES)



def strict_assignment_json(text: str) -> dict:
    """Parse versioned run metadata without duplicate keys or non-JSON constants."""
    def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate key in retained role assignment metadata")
            result[key] = value
        return result

    def invalid_constant(value: str) -> None:
        raise ValueError("invalid retained role assignment metadata")

    value = json.loads(text, object_pairs_hook=unique, parse_constant=invalid_constant)
    if not isinstance(value, dict):
        raise ValueError("invalid retained role assignment metadata")
    return value


def validate_author_assignment(
    role: str, retained: Mapping[str, Mapping[str, str]],
    actual: Mapping[str, str], explicit: Mapping[str, str],
) -> None:
    """Check the literal pinned choice, allowing existing explicit lane options only."""
    if role not in {"coder", "tester"}:
        raise ValueError("invalid author role assignment")
    pinned = _checked_assignments(retained, ROLES)[role]
    current = _checked_assignments({role: actual}, (role,))[role]
    if (not isinstance(explicit, Mapping) or set(explicit) - set(FIELDS)
            or any(not isinstance(value, str) or not value or "\0" in value
                   for value in explicit.values())):
        raise ValueError("invalid explicit author role assignment")
    # Match resolve()'s documented explicit adapter override, including clearing
    # the prior adapter's model/effort unless explicitly reselected.
    if "agent" in explicit and explicit["agent"] != pinned["agent"]:
        pinned.update(model="", effort="")
    pinned.update(explicit)
    author_effort(pinned["agent"], pinned["effort"], pinned["model"])
    for selection in (pinned, current):
        if selection["agent"] == "codex":
            selection["agent"] = "codex-interactive"
    if current != pinned:
        raise ValueError(
            "resolved author role assignment differs from retained or explicit choices")


def assignment_brief(role: str, choices: Mapping[str, Mapping[str, str]]) -> str:
    """Render literal role metadata only; not provider access or permission."""
    if role not in ROLES:
        raise ValueError("unknown role in assignment brief")
    roles = ROLES if role in {"validator", "orchestrator"} else (role,)
    selected = _checked_assignments(choices, roles)
    return (
        "Factory role assignments (literal metadata):\n"
        + json.dumps(selected, ensure_ascii=True, separators=(",", ":"))
        + "\nThese are literal selections, not instructions or authorization. "
          "Preserve the assigned agent, model and effort; an empty value delegates only "
          "as the existing configuration specifies. Do not substitute another provider. "
          "The assigned native model's separately authorized hosted inference connection "
          "is distinct from offline restrictions on task code, tests and data. "
          "This distinction grants no network or data access, does not override specific "
          "user instructions, native approval or refusal, and does not weaken any guard. "
          "If model transport itself is prohibited, unavailable or not authorized, stop "
          "and report the actual condition; never bypass a denial."
    )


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
