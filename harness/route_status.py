"""Read-only fresh Factory route diagnostics, never a held run or authority receipt."""

from __future__ import annotations

import argparse
import json
import os
import re
from typing import Any

import lane_agent
import model_settings
import native_session
import run_record

from factory_runtime.version import build_identity

SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}")


def _selection(
    chosen: dict[str, str] | None, origins: dict[str, tuple[str, bool]],
) -> dict[str, dict[str, Any]]:
    result = {}
    for field in model_settings.FIELDS:
        value = chosen[field] if chosen is not None else None
        redacted = value is not None and value != "" and SAFE_ID.fullmatch(value) is None
        entry = origins.get(field)
        origin, reset = entry if entry is not None else (None, False)
        result[field] = {
            "value": None if redacted else value,
            "origin": origin,
            "reset_by_agent": reset,
            "redacted": redacted,
        }
    return result


def _catalog_environment(env: dict[str, str], path: str) -> dict[str, str]:
    # Like lane startup, send the selected provider a rebuilt environment, never unrelated
    # credentials, config overrides or telemetry. Certificate trust is explicitly opt-in.
    keys = ("HOME", "USER", "TMPDIR", "TERM", "SHELL", "LANG", "CODEX_HOME")
    given = {key: env[key] for key in keys if key in env}
    given["PATH"] = path
    if env.get("FACTORY_PASS_CA_CERTS") == "1":
        for key in ("NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE",
                    "CURL_CA_BUNDLE", "NIX_SSL_CERT_FILE"):
            if key in env:
                given[key] = env[key]
    return given


def _route(
    role: str, explicit: dict[str, str], env: dict[str, str],
    lane_path: str | None, binding: tuple[str, dict[str, str]] | None, check_catalog: bool,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "role": role,
        "selection": _selection(None, {}),
        "routing": "compatible",
        "reason": None,
        "executable": {"name": None, "path": None, "provenance": "not-evaluated"},
        "catalog": {"status": "not-checked", "models": []},
    }

    def refuse(reason: str, routing: str = "refused") -> dict[str, Any]:
        result.update(routing=routing, reason=reason)
        return result

    try:
        chosen, origins = model_settings.selection_with_origin(
            role, explicit=model_settings.startup_explicit(role, explicit), environ=env,
        )
    except (OSError, ValueError):
        return refuse("configuration-invalid", "configuration-invalid")
    result["selection"] = _selection(chosen, origins)
    try:
        model_settings.validate_selection(chosen)
    except model_settings.RouteSelectionError as error:
        return refuse(error.code)
    if binding is None:
        return refuse("entrypoint-binding-invalid")
    directory, entries = binding
    coordinator = role in {"validator", "orchestrator"}
    agent_name = chosen["agent"]
    ambient = env.get("PATH", os.defpath)
    if coordinator:
        if role == "validator" and agent_name == "kickoff":
            if check_catalog:
                result["catalog"]["status"] = "not-applicable"
            return result
        try:
            program = model_settings.resident_program(agent_name, chosen["model"])
        except model_settings.RouteSelectionError as error:
            return refuse(error.code)
        executable = run_record.coordinator_executable_on_path(program, directory, entries, ambient)
        path = os.pathsep.join((directory, ambient)) if directory else ambient
    else:
        try:
            program = lane_agent.agent(agent_name).executable
        except lane_agent.PreflightRefused:
            return refuse("native-adapter-unsupported")
        try:
            model_settings.author_effort(agent_name, chosen["effort"])
            local_model = model_settings.author_local_model(
                agent_name, chosen["model"], env.get("FACTORY_LANE_OLLAMA_MODEL", ""),
            )
        except model_settings.RouteSelectionError as error:
            return refuse(error.code)
        if local_model != chosen["model"]:
            chosen["model"] = local_model
            origins["model"] = ("environment", False)
            result["selection"] = _selection(chosen, origins)
        if lane_path is None:
            return refuse("runtime-path-invalid")
        path = os.pathsep.join((directory, lane_path)) if directory else lane_path
        executable = model_settings.executable_on_path(program, path)

    result["executable"]["name"] = program
    bound = bool(directory and program in entries and executable)
    provenance = "entrypoint-binding" if bound else "path-lookup" if executable else "not-found"
    if agent_name == "claude":
        # A retained dedicated entrypoint takes precedence over a configured launcher;
        # otherwise use the existing launcher selector, without executing a login profile.
        launch_env = _catalog_environment(env, path)
        requested = "claude" if bound else env.get(native_session.LAUNCHER_ENV, "")
        if requested:
            launch_env[native_session.LAUNCHER_ENV] = requested
        name = os.path.basename(requested or native_session.DEFAULT_LAUNCHER)
        try:
            launcher = native_session.resolve_launcher(
                launch_env, executable=executable or program, allow_login_shell=False,
            )
        except native_session.LauncherSelectionError as error:
            result["executable"]["name"] = name if SAFE_ID.fullmatch(name) else None
            if error.code == "launcher-not-evaluated":
                return refuse(error.code, "not-evaluated")
            if error.code == "executable-missing":
                result["executable"]["provenance"] = "not-found"
            return refuse(error.code)
        executable = launcher.path
        result["executable"]["name"] = launcher.name
        provenance = ("entrypoint-binding" if bound else
                      "native-launcher" if requested or launcher.name != program else "path-lookup")
    result["executable"].update(path=executable, provenance=provenance)
    if not executable:
        if check_catalog:
            result["catalog"]["status"] = "unavailable"
        return refuse("executable-missing")
    if not check_catalog:
        return result
    if not chosen["model"] or agent_name not in {"agy", "cursor-agent"}:
        result["catalog"]["status"] = "not-applicable"
        return result

    # Never pass an unsafe selection to a provider, even a listing does not need it.
    if any(field["redacted"] for field in result["selection"].values()):
        return refuse("invalid-selection")
    try:
        observed = lane_agent.probe_native_catalog(
            agent_name, executable, environ=_catalog_environment(env, path), cwd=None,
        )
    except lane_agent.PreflightRefused:
        result["catalog"]["status"] = "probe-failed"
        return refuse("catalog-probe-failed")
    if observed.returncode != 0:
        result["catalog"]["status"] = "probe-failed"
        return refuse("catalog-probe-failed")
    ids = lane_agent.native_catalog_ids(agent_name, observed)
    result["catalog"]["models"] = lane_agent.native_catalog_choices(agent_name, ids)
    if chosen["model"] not in ids:
        result["catalog"]["status"] = "not-listed"
        return refuse("catalog-not-listed")
    result["catalog"]["status"] = "listed"
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--role", choices=model_settings.ROLES)
    for field in model_settings.FIELDS:
        parser.add_argument(f"--{field}")
    parser.add_argument("--runtime-dir", action="append", default=[])
    parser.add_argument("--check-catalog", action="store_true")
    args = parser.parse_args()
    explicit = {
        field: vars(args)[field] for field in model_settings.FIELDS
        if vars(args)[field] is not None
    }
    if explicit and not args.role:
        parser.error("explicit selection requires exactly one --role")
    env = dict(os.environ)
    try:
        path = lane_agent.lane_environment([], args.runtime_dir).path(env.get("PATH", os.defpath))
    except (OSError, ValueError):
        path = None
    try:
        binding = run_record.fresh_agent_bin(env.get("FACTORY_AGENT_BIN", ""))
    except (OSError, ValueError):
        binding = None
    roles = (args.role,) if args.role else model_settings.ROLES
    routes = [_route(role, explicit, env, path, binding, args.check_catalog) for role in roles]
    receipt = {
        "schema": "factory-native-route/1",
        "build": build_identity(),
        "scope": "fresh-invocation",
        "routes": routes,
        # These describe Factory-owned effects, not a provider CLI's private cache behavior.
        "effects": {"provider_turns": 0, "writes": 0, "authority_granted": False},
    }
    print(json.dumps(receipt, sort_keys=True))
    return int(any(route["routing"] != "compatible" for route in routes))


if __name__ == "__main__":
    raise SystemExit(main())
