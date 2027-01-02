"""Resolve role choices without approving models.

User arguments/environment override local defaults, which override shipped defaults.
An empty model delegates to the selected CLI's configuration and built-in default, except for
Claude Code: a seat that names none runs on ``CLAUDE_MODEL``, so a stronger and dearer model set
up for a person's own work never reaches a run by itself. ``EXCEPTIONAL`` names the families kept
for a job its operator called exceptional; run_policy.py holds each start to it.
What takes over when a model has used up its plan is the operator's choice too: the
``next_best`` list and ``[overage]`` are validated here and applied by next_best.py.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import tomllib
from collections.abc import Mapping
from pathlib import Path

ROLES = ("validator", "orchestrator", "coder", "tester")
FIELDS = ("agent", "model", "effort")
LOCAL_ADAPTERS = frozenset({"ollama", "claude-ollama", "codex-ollama"})
NATIVE_FAMILIES = (
    (("claude", "opus", "sonnet", "haiku", "fable"), ("claude",)),
    (("gpt", "codex", "sol", "o1", "o3", "o4"), ("codex", "codex-interactive")),
    (("gemini", "argon"), ("agy",)),
    # Cursor is the supported route for Grok; the Grok CLI has no adapter (owner, 2026-12-29).
    (("grok",), ("cursor-agent",)),
    (("composer",), ("cursor-agent",)),
    (("muse", "llama"), ("muse",)),
)
#: What Claude Code runs on where nobody named a model.
CLAUDE_MODEL = "claude-opus-5-6"
#: Model families that start only in a run created with a reason (``create --exceptional``).
EXCEPTIONAL = ("fable",)
#: The Claude families any run may use.
ORDINARY_CLAUDE = ("opus", "sonnet", "haiku")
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
        unknown = config.keys() - {"roles", "system_one", "run_rules", "next_best", "overage",
                                   "antigravity"}
        roles = config.get("roles", {})
        if unknown or not isinstance(roles, dict) or roles.keys() - set(ROLES):
            raise ValueError(f"invalid role defaults in {path}")
        for name, settings in roles.items():
            if not isinstance(settings, dict) or settings.keys() - set(FIELDS):
                raise ValueError(f"invalid settings for {name} in {path}")
            if any(not isinstance(v, str) or "\0" in v for v in settings.values()):
                raise ValueError(f"role choices must be literal strings in {path}")
        # Older files may still hold this; nothing reads a shell profile any more.
        screen = config.get("system_one", {})
        if (not isinstance(screen, dict) or screen.keys() - {"profile"}
                or ("profile" in screen and not isinstance(screen["profile"], bool))):
            raise ValueError(f"invalid System One settings in {path}")
        rules = config.get("run_rules")
        if rules is not None and (
                not isinstance(rules, dict) or not {"file"} <= rules.keys() <= {"file", "engine"}
                or any(not isinstance(v, str) or not v.strip() for v in rules.values())):
            raise ValueError(f"[run_rules] needs a file and may name an engine in {path}")
        following = config.get("next_best", [])
        if not isinstance(following, list) or any(
                not isinstance(choice, dict) or not choice.get("agent")
                or choice.keys() - set(FIELDS)
                or any(not isinstance(v, str) or "\0" in v for v in choice.values())
                for choice in following):
            raise ValueError(f"each [[next_best]] names an agent and may name its model and "
                             f"effort in {path}")
        overage = config.get("overage", {})
        approved = overage.get("approved", []) if isinstance(overage, dict) else None
        if (not isinstance(approved, list) or overage.keys() - {"approved"}
                or any(not isinstance(v, str) or not v.strip() for v in approved)):
            raise ValueError(f"[overage] approved lists agents, agent/model names or \"*\" "
                             f"in {path}")
        antigravity = config.get("antigravity", {})
        named = antigravity.get("kindex", []) if isinstance(antigravity, dict) else None
        # A name goes into a permission rule: nothing that could widen one.
        if (not isinstance(named, list) or antigravity.keys() - {"kindex"}
                or any(not isinstance(v, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", v)
                       for v in named)):
            raise ValueError(f"[antigravity] kindex lists connection names in {path}")
        return config
    return {}


def kindex(env: Mapping[str, str]) -> list[str]:
    """The connections the operator says are their Kindex, by Antigravity's names for them.
    Without a list it is ``kindex``, the name `kin setup-antigravity-mcp` gives it."""
    return list(configuration(env).get("antigravity", {}).get("kindex", ["kindex"]))


def settled_model(agent: str, model: str) -> str:
    """The model a seat is started with: the one that was named, or Factory's for Claude Code."""
    return model or (CLAUDE_MODEL if agent == "claude" else "")


def _claude_tier(tier: str, env: Mapping[str, str]) -> set[str]:
    """What Claude Code's short name for a tier can mean here. The operator's environment and
    their Claude Code settings can each point one at another model."""
    variable = f"ANTHROPIC_DEFAULT_{tier.upper()}_MODEL"
    profile = Path(env.get("CLAUDE_CONFIG_DIR") or Path(env.get("HOME") or Path.home()) / ".claude")
    try:
        settings = json.loads((profile / "settings.json").read_bytes())
    except FileNotFoundError:
        settings = {}
    kept = settings.get("env", {}) if isinstance(settings, dict) else {}
    named = (env.get(variable), kept.get(variable) if isinstance(kept, dict) else None)
    return {str(model) for model in named if model} or {tier}


def needs_reason(agent: str, model: str, env: Mapping[str, str]) -> str:
    """Why this model starts only in a run created with a reason, or "" when any run may use it.

    It goes by the model the seat would really run on, so a short name that stands for another
    model is that model, and a Claude name that says no family Factory knows (``best``,
    ``default``, a provider's own id) is not taken for an ordinary one."""
    short = re.fullmatch(r"(opus|sonnet|haiku)(\[1m\])?", model.lower())
    names = {model}
    if agent == "claude" and short:
        try:
            names = _claude_tier(short[1], env)
        except (OSError, ValueError):
            return f"the Claude Code settings that say what {model} means cannot be read"
    for name in sorted(names):
        words = set(re.split(r"[^a-z]+", name.lower()))
        known = model if name == model or short and name == short[1] else f"{model} ({name} here)"
        if not words.isdisjoint(EXCEPTIONAL):
            return f"{known} is kept for exceptional jobs"
        if agent == "claude" and words.isdisjoint(ORDINARY_CLAUDE):
            return f"{known} does not say which Claude model it is"
    return ""


def _native_adapter(agent: str) -> str:
    # "codex" is the same hosted native terminal adapter as its explicit
    # "codex-interactive" spelling. A spelling change is not a provider change.
    return "codex" if agent == "codex-interactive" else agent

class RouteSelectionError(ValueError):
    """A startup refusal with a stable diagnostic code, and the original operator reason."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def startup_explicit(role: str, explicit: Mapping[str, str]) -> dict[str, str]:
    """Match tmux author argument forwarding; empty CLI fields are omitted.

    Coordinator role selection and the direct resolver retain explicit empty fields.
    Empty config/environment fields are also retained in either role.
    """
    if role in {"coder", "tester"}:
        return {key: value for key, value in explicit.items() if value}
    return dict(explicit)


def selection_with_origin(
    role: str,
    *,
    explicit: Mapping[str, str] | None = None,
    environ: Mapping[str, str] | None = None,
) -> tuple[dict[str, str], dict[str, tuple[str, bool]]]:
    """Evaluate the same layers used by startup, retaining only selected field provenance."""
    env = os.environ if environ is None else environ
    chosen = dict(DEFAULTS[role])
    origins = {field: ("shipped-default", False) for field in FIELDS}
    for origin, layer in (
        ("local-config", configuration(env).get("roles", {}).get(role, {})),
        ("environment", {
            field: env[f"FACTORY_{role.upper()}_{field.upper()}"]
            for field in FIELDS
            if f"FACTORY_{role.upper()}_{field.upper()}" in env
        }),
        ("explicit-run", explicit or {}),
    ):
        # Clear only inherited values, at each precedence boundary. An explicit
        # agent cannot inherit a different CLI's model or reasoning flags.
        if "agent" in layer and _native_adapter(layer["agent"]) != _native_adapter(chosen["agent"]):
            chosen.update(model="", effort="")
            origins.update(model=(origin, True), effort=(origin, True))
        chosen.update(layer)
        origins.update({field: (origin, False) for field in layer})

    # A switch to Ollama discards the previous agent's model. A surviving
    # --model or FACTORY_VALIDATOR_MODEL wins even when deliberately empty.
    model_origin, reset_by_agent = origins["model"]
    if (
        role == "validator"
        and chosen["agent"] == "ollama"
        and "FACTORY_VALIDATOR_OLLAMA_MODEL" in env
        and (reset_by_agent or model_origin in {"local-config", "shipped-default"})
    ):
        chosen["model"] = env["FACTORY_VALIDATOR_OLLAMA_MODEL"]
        origins["model"] = ("environment", False)
    settled = settled_model(chosen["agent"], chosen["model"])
    if settled != chosen["model"]:
        chosen["model"] = settled
        origins["model"] = ("shipped-default", False)
    return chosen, origins


def validate_selection(chosen: Mapping[str, str], role: str | None = None) -> None:
    if not chosen["agent"] or any("\0" in value for value in chosen.values()):
        raise RouteSelectionError(
            "invalid-selection", "role choices must name an agent and contain no NUL bytes",
        )
    require_native_model(chosen["agent"], chosen["model"])
    if role in {"coder", "tester"} or chosen["effort"] == "persistent":
        author_effort(chosen["agent"], chosen["effort"], chosen["model"])


def resolve(
    role: str,
    *,
    explicit: Mapping[str, str] | None = None,
    environ: Mapping[str, str] | None = None,
) -> dict[str, str]:
    chosen, _ = selection_with_origin(role, explicit=explicit, environ=environ)
    validate_selection(chosen, role)
    return chosen


def executable_on_path(name: str, path: str) -> str | None:
    """The OS traversal spelling used by native launch, without normpath across links."""
    found = shutil.which(name, path=path)
    if found is None:
        return None
    return found if os.path.isabs(found) else os.path.join(os.getcwd(), found)


def author_effort(agent: str, effort: str, model: str = "") -> None:
    """The author-launch syntax, independent of provider availability."""
    # This is the native Codex reasoning option, not the resident-lane flag.
    if effort == "persistent":
        if agent not in {"codex", "codex-interactive"} or model != "gpt-6.3-astra":
            raise RouteSelectionError(
                "invalid-selection",
                "persistent effort requires hosted Codex and explicit gpt-6.3-astra",
            )
        return
    if effort not in {"", "minimal", "low", "medium", "high", "xhigh", "max"}:
        raise RouteSelectionError(
            "invalid-selection", "--effort must be minimal|low|medium|high|xhigh|max",
        )
    if agent in {"cursor-agent", "codex-ollama"} and effort:
        raise RouteSelectionError(
            "invalid-selection",
            f"{agent} takes its effort from the model name or config, not --effort",
        )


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


def author_local_model(agent: str, model: str, legacy: str = "") -> str:
    """Resolve only the local author model declaration, never pull or check availability."""
    if agent == "codex-ollama":
        if model and legacy and model != legacy:
            raise RouteSelectionError(
                "invalid-selection",
                f"--model {model} contradicts FACTORY_LANE_OLLAMA_MODEL={legacy}",
            )
        model = model or legacy
        if not model:
            raise RouteSelectionError(
                "invalid-selection", "set FACTORY_LANE_OLLAMA_MODEL to an Ollama model "
                "this machine already has; the factory never picks or downloads a model",
            )
    elif agent == "claude-ollama" and not model:
        raise RouteSelectionError(
            "invalid-selection",
            "claude-ollama needs --model (an Ollama model, e.g. glm-5.3:cloud)",
        )
    # Both author adapters send this identifier to Ollama. Apply the same coarse
    # name grammar as the existing model availability guard, not a model catalog.
    if agent in {"codex-ollama", "claude-ollama"} and not re.fullmatch(r"[A-Za-z0-9._:/-]+", model):
        label = "FACTORY_LANE_OLLAMA_MODEL" if agent == "codex-ollama" else "claude-ollama model"
        raise RouteSelectionError(
            "invalid-selection", f"{label} is not a valid Ollama model name: {model}",
        )
    return model


def resident_program(agent: str, model: str) -> str:
    """The program and minimum syntax the coordinator command builder supports."""
    require_native_model(agent, model)
    if agent == "ollama":
        if not model:
            raise RouteSelectionError(
                "invalid-selection", "ollama requires an explicit installed model",
            )
        if not re.fullmatch(r"[A-Za-z0-9._:/-]+", model):
            raise RouteSelectionError("invalid-selection", "invalid Ollama model name")
        return "ollama"
    if agent in {"codex", "claude", "agy", "muse", "cursor-agent", "prime-agent"}:
        return agent
    raise RouteSelectionError(
        "native-adapter-unsupported",
        f"no resident CLI adapter for {agent}; add its invocation syntax, not a model approval",
    )


def require_native_model(agent: str, model: str) -> None:
    """Reject known cross-family routing, never select a replacement model/CLI.

    Unknown IDs remain provider-owned; this is not a model availability catalog.
    An explicitly local Ollama route is separate from hosted family routing.
    """
    if agent == "grok":
        raise RouteSelectionError(
            "native-adapter-unsupported",
            f"the Grok CLI has no Factory adapter; run Grok model {model!r} on cursor-agent"
        )
    if agent in LOCAL_ADAPTERS or agent == "kickoff" or not model:
        return
    name = model.lower().rsplit("/", 1)[-1]
    for prefixes, native in NATIVE_FAMILIES:
        if (any(name == prefix or name.startswith(prefix + "-") for prefix in prefixes)
                and agent not in native):
            route = " or ".join(native)
            raise RouteSelectionError(
                "native-route-mismatch",
                f"model {model!r} cannot run on {agent!r}; use native {route}; "
                "no model or harness was substituted"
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
