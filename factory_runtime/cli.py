"""Command-line boundary for the executable Factory runtime."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from factory_core.manifest import digest_bytes, digest_obj
from factory_core.target import load_target_manifest_bytes
from factory_runtime.schema import SCHEMA_NAMES, validate_document
from factory_runtime.state_admission import (
    read_stable_regular_bytes,
)

_MAX_BOUNDARY_FILE_BYTES = 5_242_880
_MAX_FEEDBACK_FIXTURE_BYTES = 1_048_576
_MAX_PHOLUS_FIXTURE_BYTES = 262_144


class _VersionAction(argparse.Action):
    def __call__(self, parser: argparse.ArgumentParser, namespace: argparse.Namespace,
                 values: object, option_string: str | None = None) -> None:
        from factory_runtime.version import format_version
        print(format_version())
        parser.exit()


class _SinglePin(argparse.Action):
    """Do not let a second value silently replace a trusted input."""

    def __call__(self, parser: argparse.ArgumentParser, namespace: argparse.Namespace,
                 values: object, option_string: str | None = None) -> None:
        if getattr(namespace, self.dest, None) is not None:
            parser.error("repeated refactor argument")
        setattr(namespace, self.dest, values)


class _PholusSingleInput(argparse.Action):
    """Reject repeated explicit input selectors as command syntax, before any read."""

    def __call__(self, parser: argparse.ArgumentParser, namespace: argparse.Namespace,
                 values: object, option_string: str | None = None) -> None:
        if getattr(namespace, self.dest, None) is not None:
            parser.error(f"repeated {option_string} selector")
        setattr(namespace, self.dest, True if self.nargs == 0 else values)


class _ReceiptOption(argparse.Action):
    """Defer optional input checks until the scanner has a deliverable report."""

    def __call__(self, parser: argparse.ArgumentParser, namespace: argparse.Namespace,
                 values: object, option_string: str | None = None) -> None:
        if namespace.kindex is None:
            namespace.kindex = {}
        items = namespace.kindex.setdefault(option_string, [])
        if len(items) <= 12:  # Retain one excess value so overflow can never look complete.
            items.append(values)


def _parser(
    parser_type: type[argparse.ArgumentParser] = argparse.ArgumentParser,
) -> argparse.ArgumentParser:
    parser = parser_type(
        prog="factory",
        description="Run Factory tasks and inspect task evidence.",
    )
    parser.add_argument("--version", action=_VersionAction, nargs=0)
    commands = parser.add_subparsers(dest="command", required=True)
    arch = commands.add_parser("arch-scan", help="report forbidden TypeScript dependencies")
    feedback = commands.add_parser(
        "arch-feedback", allow_abbrev=False, help="report synthetic architecture feedback fixtures",
    )
    feedback.add_argument("--fixture", required=True, type=Path, action="append",
                          help="one regular synthetic JSON file")
    prepared = commands.add_parser(
        "prepare-request", allow_abbrev=False, help="render a synthetic source-bound task handoff",
    )
    prepared.add_argument("--fixture", required=True, type=Path, action="append",
                          help="one regular synthetic prepared request JSON file")
    prepared_queue = commands.add_parser(
        "prepare-queue-handoff", allow_abbrev=False,
        help="render a revisioned queue receipt for an exact local repository commit",
    )
    prepared_queue.add_argument("--fixture", required=True, type=Path, action="append")
    prepared_queue.add_argument("--repo", required=True, type=Path)
    prepared_queue.add_argument("--repository-id", required=True)
    routing = commands.add_parser(
        "product-routing", allow_abbrev=False, help="report synthetic product routing advice",
    )
    routing.add_argument("--fixture", required=True, type=Path, action="append",
                         help="one regular synthetic product routing JSON file")
    pholus = commands.add_parser(
        "pholus-spec", allow_abbrev=False,
        help="compile or evaluate synthetic specification reports",
    )
    pholus_operations = pholus.add_subparsers(dest="pholus_operation", required=True)
    for operation in ("compile", "evaluate"):
        report = pholus_operations.add_parser(operation, allow_abbrev=False)
        source = report.add_mutually_exclusive_group(required=True)
        source.add_argument("--fixture", type=Path, action=_PholusSingleInput,
                            help="one regular JSON file")
        source.add_argument("--stdin", action=_PholusSingleInput, nargs=0,
                            help="one explicit noninteractive JSON stream")
    layer = commands.add_parser(
        "arch-layer-scan", allow_abbrev=False, help="report declared TypeScript layer direction",
    )
    layer.register("action", None, _SinglePin)
    advisory = commands.add_parser("advisory-scan", help="review changed code and test patterns")
    review = commands.add_parser(
        "review-scan", allow_abbrev=False, help="report pinned PR or portfolio evidence",
    )
    review.register("action", None, _SinglePin)
    refactor = commands.add_parser(
        "refactor-candidate", allow_abbrev=False,
        help="plan one pinned advisory edit or verify it in private scratch",
    )
    refactor.register("action", None, _SinglePin)
    for scanner in (arch, layer, advisory, refactor, review):
        scanner.add_argument("--repo", type=Path, required=True)
        scanner.add_argument("--base", required=True)
        scanner.add_argument("--head", required=True)
    arch.add_argument("--policy", type=Path, required=True)
    arch.add_argument("--policy-sha256", required=True)
    arch.add_argument("--base-policy", type=Path)
    arch.add_argument("--base-policy-sha256")
    layer.add_argument("--declaration", type=Path, required=True)
    layer.add_argument("--declaration-sha256", required=True)
    layer.add_argument("--base-declaration", type=Path)
    layer.add_argument("--base-declaration-sha256")
    advisory.add_argument("--path", action="append", required=True, help="literal file or dir")
    advisory.add_argument("--expect-patch", help="refuse unless this suggestion digest recurs")
    review.add_argument("--repo-id", required=True, help="opaque public repository identifier")
    review.add_argument("--mode", choices=("pr", "portfolio"), required=True)
    review.add_argument("--expect-merge-base", required=True)
    review.add_argument("--path", action="append", required=True, help="literal file or dir")
    review.add_argument("--policy", type=Path, required=True, help="external baseline policy")
    review.add_argument("--policy-sha256", required=True)
    review.add_argument("--anchor-path", required=True, help="merge-base architecture policy file")
    review.add_argument("--anchor-blob", required=True, help="exact policy blob object ID")
    review.add_argument("--anchor-sha256", required=True, help="independent rule file byte pin")
    mutation = review.add_argument_group("optional mutation evidence (supply all five pins)")
    mutation.add_argument("--mutation-policy", type=Path, help="external callsite policy")
    mutation.add_argument("--mutation-policy-sha256")
    mutation.add_argument("--mutation-anchor-path", help="merge-base callsite policy file")
    mutation.add_argument("--mutation-anchor-blob")
    mutation.add_argument("--mutation-anchor-sha256")
    # Document the separate v3 gate in REVIEW-SCAN.md. Preserve the legacy usage bytes.
    mutation.add_argument("--mutation-parser", type=Path, help=argparse.SUPPRESS)
    mutation.add_argument("--mutation-parser-sha256", help=argparse.SUPPRESS)
    receipt = review.add_argument_group("optional Kindex observation (report only)")
    for option, metavar, help_text in (
        ("--kindex-manifest", "FILE", "external selected-evidence manifest"),
        ("--kindex-evidence-id", "LOWERCASE_UUID", "repeat for the exact selection of 1-12 IDs"),
        ("--kindex-as-of", "UTC", "explicit comparison time, paired with maximum age"),
        ("--kindex-max-age-seconds", "INT", "0-86400, paired with comparison time"),
    ):
        receipt.add_argument(option, action=_ReceiptOption, dest="kindex", nargs="?", const="",
                             metavar=metavar, help=help_text)
    refactor.add_argument("--repo-id", required=True, help="owner policy repository identity")
    refactor.add_argument("--ref", required=True, help="full canonical local ref")
    refactor.add_argument("--expect-merge-base", required=True)
    refactor.add_argument("--path", action="append", required=True, help="literal file or dir")
    refactor.add_argument("--expect-patch", required=True, help="one advisory-scan digest")
    refactor.add_argument("--owner-policy", "--policy", type=Path, required=True)
    refactor.add_argument("--owner-policy-sha256", "--policy-sha256", required=True)
    refactor.add_argument("--verify-in-scratch", action="store_true")
    refactor.add_argument("--expect-plan", help="exact plan digest for verification")
    refactor.add_argument("--recipe", type=Path, help="external build and behavior recipe")
    refactor.add_argument("--recipe-sha256")
    refactor.add_argument("--behavior-tests", type=Path, help="independent, recipe-pinned file")
    version = commands.add_parser("version", help="identify the installed Factory build")
    version.add_argument("--json", action="store_true")
    route_status = commands.add_parser(
        "route-status", allow_abbrev=False, help="inspect fresh native roles without launching",
    )
    route_status.add_argument("--json", action="store_true")
    route_status.add_argument("--role", choices=("validator", "orchestrator", "coder", "tester"))
    for field in ("agent", "model", "effort"):
        route_status.add_argument(f"--{field}")
    route_status.add_argument("--runtime-dir", action="append", default=[])
    route_status.add_argument("--check-catalog", action="store_true")
    trust = commands.add_parser(
        "native-trust-handoff", allow_abbrev=False,
        help="read-only prepared author trust handoff; never grants launch or native trust",
    )
    trust.add_argument("run")
    trust.add_argument("--runs", required=True, action=_PholusSingleInput)
    trust.add_argument("--role", required=True, choices=("coder", "tester"),
                       action=_PholusSingleInput)
    trust.add_argument("--agent", required=True, action=_PholusSingleInput)
    trust.add_argument("--transport-observation", required=True,
                       choices=("unknown", "denied", "available"), action=_PholusSingleInput)
    observation = commands.add_parser(
        "provider-observation", allow_abbrev=False,
        help="normalize one bounded synthetic provider observation from stdin",
    )
    observation.add_argument("--fixture", action="store_true", required=True)
    observation.add_argument("--json", action="store_true", required=True)
    observation.add_argument("--observed-at", required=True)
    observation.add_argument("--now", required=True)
    cleanup = commands.add_parser("cleanup", help="inspect, compact or archive completed runs")
    cleanup.add_argument("--runs", type=Path, default=Path(".factory/runs"))
    cleanup.add_argument("--run")
    disposition = cleanup.add_mutually_exclusive_group()
    disposition.add_argument("--archive", action="store_true")
    disposition.add_argument("--compact", action="store_true")
    cleanup.add_argument("--archive-dir", type=Path)
    cleanup.add_argument("--completed", action="store_true")
    cleanup.add_argument("--apply", action="store_true")
    disposition.add_argument("--restore", type=Path)
    cleanup.add_argument("--destination", type=Path)
    ordinary = commands.add_parser("run", help="start a task with assigned native agents")
    ordinary.add_argument("run")
    ordinary.add_argument("task")
    ordinary.add_argument("--repo", required=True)
    ordinary.add_argument("--runs", help="runs directory (default: $FACTORY_RUNS_DIR, "
                          "else .factory/runs in the current directory)")
    ordinary.add_argument("--log")
    ordinary.add_argument("--budget", type=float)
    ordinary.add_argument("--max-minutes", type=int,
                          help="stop the run's own processes after this many elapsed minutes")
    ordinary.add_argument("--exceptional", metavar="WHY",
                          help="why this job needs a model kept for exceptional jobs")
    commands.add_parser("keeper", help="maintain a pool of local Factory runs")
    commands.add_parser("receipts", help="tell a Synedrion ledger which builds passed and merged")
    commands.add_parser("report", help="say what this machine's Factory runs show")
    resume = commands.add_parser("resume", help="restart an incomplete Factory run")
    resume.add_argument("run")
    resume.add_argument("--runs", help="runs directory")
    resume.add_argument("--seat", choices=["orchestrator"],
                        help="start only this seat again, in the run's live session")
    hand_on = commands.add_parser(
        "hand-on", help="move a role whose model has used up its plan to the next best model")
    hand_on.add_argument("run")
    hand_on.add_argument("--slot", required=True,
                         help="validator, orchestrator, or the author lane's slot")
    hand_on.add_argument("--from", dest="sender", default="host",
                         help="the role that asks")
    hand_on.add_argument("--runs", help="runs directory")
    attach = commands.add_parser("attach", help="open a run's private tmux session")
    attach.add_argument("run")
    attach.add_argument("--runs", help="runs directory (default: $FACTORY_RUNS_DIR, "
                        "else .factory/runs in the current directory)")

    context = commands.add_parser(
        "validator-context", help="index compact exact-head evidence for a resumed Validator",
    )
    context.add_argument("run")
    context.add_argument("--runs", help="runs directory (default: $FACTORY_RUNS_DIR, "
                         "else .factory/runs in the current directory)")
    context.add_argument("--candidate", required=True, help="exact tracked candidate SHA")
    context.add_argument("--expect-digest", help="refuse if the retained context has changed")


    validate = commands.add_parser(
        "validate-document",
        help="validate one runtime JSON artifact against its closed schema",
    )
    validate.add_argument("--schema", required=True, choices=sorted(SCHEMA_NAMES))
    validate.add_argument("--input", required=True)

    digest = commands.add_parser(
        "digest-json",
        help="print the canonical content address of a JSON object",
    )
    digest.add_argument("--input", required=True)

    inspect_target = commands.add_parser(
        "inspect-target",
        help="validate a target manifest and print its content/source addresses and build ABI",
    )
    inspect_target.add_argument("--manifest", required=True)


    delta = commands.add_parser(
        "context-delta", help="compare retained same-role capsules without granting admission",
    )
    delta.add_argument("--previous", required=True)
    delta.add_argument("--current", required=True)


    preflight = commands.add_parser(
        "preflight",
        help="feasibility preflight: the early NO from declared facts (plan 1.1) — "
        "read-only, writes nothing, exit 2 on a hard NO",
    )
    preflight.add_argument("--coverage", help="coverage-map JSON")
    preflight.add_argument("--profile", help="criticality profile JSON")
    preflight.add_argument("--policy", help="segregation policy JSON")
    preflight.add_argument("--target-manifest", help="target manifest TOML (build/signal knobs)")
    preflight.add_argument("--build-plan", help="build plan JSON (max_build_attempts)")
    preflight.add_argument("--runs", help="runs root for the dead-run liveness probe")
    preflight.add_argument("--run-id", help="run id for the dead-run liveness probe")


    verdict = commands.add_parser(
        "verdict",
        help="compute the mechanically unpersuadable global verdict over a declared "
        "coverage map; with handovers, compose the reserved completion token",
    )
    verdict.add_argument("--coverage", required=True, help="coverage-map JSON")
    verdict.add_argument(
        "--promotion",
        required=True,
        help="the promotion_verdict.json Gate L wrote (the floor the verdict may only narrow)",
    )
    verdict.add_argument(
        "--frame-check",
        default="",
        help="frame-check result JSON; absent means the first line is not demonstrated",
    )
    verdict.add_argument("--receipts", default="", help="characterization-receipt JSON array")
    verdict.add_argument(
        "--deliverables",
        default="",
        help=(
            "JSON array enumerating what the request asked for: "
            "[{deliverable_id, directive_ref, summary}]. Supplying it enables the "
            "fidelity channel; omitting it caps the verdict at INCOMPLETE."
        ),
    )
    verdict.add_argument(
        "--assessments",
        default="",
        help=(
            "JSON array of the lanes' own typed judgment per deliverable: "
            "[{deliverable_id, disposition, divergence, fix_scope}]"
        ),
    )
    verdict.add_argument(
        "--attributions",
        default="",
        help=(
            "JSON array binding built work to what it served: "
            "[{artifact_ref, deliverable_id}]. Work attributed to nothing is scope drift."
        ),
    )
    verdict.add_argument(
        "--utterances",
        default="",
        help=(
            "JSON array of the transcript slice the request came from: "
            "[{utterance_id, speaker, position, line_digest, surfaced, references}]. "
            "Required with --deliverables. The tier is DERIVED from the declared speaker "
            "rather than chosen by the lane, but the digest is NOT yet checked against "
            "any transcript: no extractor exists, so this records a claim, not proof."
        ),
    )
    verdict.add_argument(
        "--fidelity-history",
        default="",
        help="JSON array of prior fidelity dispositions, for the risk-acceptance rate signal",
    )
    verdict.add_argument("--assumptions", default="", help="assumption-record JSON array")
    verdict.add_argument(
        "--handovers",
        default="",
        help="lane-handover JSON array; enables completion-token composition",
    )
    verdict.add_argument("--candidate", required=True, help="candidate digest (sha256:<hex>)")
    verdict.add_argument(
        "--evaluated-position",
        required=True,
        type=int,
        help="this evaluation's ledger position (receipts at or after it are retroactive)",
    )
    verdict.add_argument("--validator", required=True, help="the validator seat identity")


    audit = commands.add_parser(
        "audit",
        help="emit closed-vocabulary codes for defects that survive on a PASS "
        "(non-gating; runs after disposition)",
    )
    audit.add_argument("--run-id", required=True, help="the run this audit describes")
    audit.add_argument("--coverage", required=True, help="coverage-map JSON")
    audit.add_argument("--promotion", required=True, help="the promotion_verdict.json floor")
    audit.add_argument("--frame-check", default="", help="frame-check result JSON")
    audit.add_argument("--receipts", default="", help="characterization-receipt JSON array")
    audit.add_argument("--assumptions", default="", help="assumption-record JSON array")
    audit.add_argument("--handovers", default="", help="lane-handover JSON array")
    audit.add_argument("--candidate", required=True, help="candidate digest (sha256:<hex>)")
    audit.add_argument("--evaluated-position", required=True, type=int)
    audit.add_argument("--validator", required=True, help="the validator seat identity")
    audit.add_argument("--deliverables", default="", help="enumerated request JSON array")
    audit.add_argument("--assessments", default="", help="per-deliverable self-assessment array")
    audit.add_argument("--attributions", default="", help="artifact-to-deliverable array")
    audit.add_argument("--utterances", default="", help="transcript slice behind the request")

    audit_table = commands.add_parser(
        "audit-table",
        help="frequency table over accumulated audit rows, every count carrying its "
        "denominator and grouped by vocabulary digest",
    )
    audit_table.add_argument(
        "--rows", required=True, help="JSON array of audit rows, or a .jsonl file"
    )


    return parser


def _read_regular_bytes(path: str | Path, *, label: str) -> bytes:
    return read_stable_regular_bytes(
        path,
        label=label,
        max_bytes=_MAX_BOUNDARY_FILE_BYTES,
    )


def _object_from_bytes(raw: bytes, *, label: str) -> dict[str, Any]:
    try:
        document = json.loads(raw)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{label} is not valid UTF-8 JSON") from exc
    if not isinstance(document, dict):
        raise ValueError(f"{label} must be a JSON object")
    return document


def _feedback_fixture(path: Path) -> dict[str, Any]:
    """Admit one bounded strict JSON fixture; never interpret it as real authority."""
    from factory_core.arch_feedback import evaluate

    def unique_object(items: list[tuple[str, Any]]) -> dict[str, Any]:
        if len(dict(items)) != len(items):
            raise ValueError("duplicate JSON member")
        return dict(items)

    def reject_constant(_value: str) -> Any:
        raise ValueError("nonfinite JSON constant")

    raw = read_stable_regular_bytes(
        path, label="architecture feedback fixture", max_bytes=_MAX_FEEDBACK_FIXTURE_BYTES,
    )
    try:
        case = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object,
                          parse_constant=reject_constant)
    except (ValueError, RecursionError) as exc:
        raise ValueError("architecture feedback fixture is not strict UTF-8 JSON") from exc
    return evaluate(case)


def _product_routing_fixture(paths: list[Path]) -> int:
    """Admit one synthetic file and invoke the pure advisory resolver."""
    from factory_runtime.product_routing import resolve

    def unique_object(items: list[tuple[str, Any]]) -> dict[str, Any]:
        if len(dict(items)) != len(items):
            raise ValueError("duplicate JSON member")
        return dict(items)

    def reject_number(_value: str) -> Any:
        raise ValueError("unsupported JSON number")

    try:
        if len(paths) != 1:
            raise ValueError("one fixture required")
        raw = read_stable_regular_bytes(
            paths[0], label="product routing fixture", max_bytes=65_536,
        )
        case = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object,
                          parse_constant=reject_number, parse_float=reject_number)
        # JSON escape sequences can decode to lone Unicode surrogates. Refuse
        # them even in otherwise ignored foreign fixture evidence.
        json.dumps(case, ensure_ascii=False, allow_nan=False).encode("utf-8", errors="strict")
        report = json.dumps(resolve(case), sort_keys=True, allow_nan=False)
    except (OSError, ValueError, RecursionError):
        print('{"error":"invalid-product-routing-fixture"}', file=sys.stderr)
        return 2
    print(report)
    return 0


def _pholus_fixture(arguments: argparse.Namespace) -> int:
    """Explicit fixture-only ingress for the pure specification and oracle reports."""
    from factory_runtime.pholus_spec import compile_spec, evaluate_test_intent

    def unique_object(items: list[tuple[str, Any]]) -> dict[str, Any]:
        if len(dict(items)) != len(items):
            raise ValueError("duplicate JSON member")
        return dict(items)

    def reject_constant(_value: str) -> Any:
        raise ValueError("nonfinite JSON number")

    def encode(value: Any) -> bytes:
        return json.dumps(value, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False, allow_nan=False).encode("utf-8", errors="strict")

    try:
        path = arguments.fixture
        stdin_selected = arguments.stdin is True
        if (path is not None) == stdin_selected:
            raise ValueError("one explicit input required")
        if path is not None:
            raw = read_stable_regular_bytes(
                path, label="Pholus fixture", max_bytes=_MAX_PHOLUS_FIXTURE_BYTES,
            )
        else:
            stream = sys.stdin
            if stream is None or stream.isatty():
                raise ValueError("noninteractive stream required")
            reader = getattr(stream, "buffer", None)
            if reader is None:
                raise ValueError("binary input stream required")
            raw = reader.read(_MAX_PHOLUS_FIXTURE_BYTES + 1)
        if len(raw) > _MAX_PHOLUS_FIXTURE_BYTES:
            raise ValueError("fixture too large")
        packet = json.loads(raw.decode("utf-8", errors="strict"), object_pairs_hook=unique_object,
                            parse_constant=reject_constant)
        if not isinstance(packet, dict):
            raise ValueError("fixture object required")
        # Reject nonfinite numbers and lone surrogates even in ignored input fields.
        encode(packet)
        if arguments.pholus_operation == "compile":
            report = compile_spec(packet)
            disposition = report["scoped_report"]["disposition"]
        else:
            if set(packet) != {"intent", "observed"}:
                raise ValueError("evaluate fixture envelope")
            report = evaluate_test_intent(packet["intent"], packet["observed"])
            disposition = report["disposition"]
        rendered = encode(report)
    except (OSError, ValueError, TypeError, RecursionError):
        print('{"error":"invalid-pholus-fixture"}', file=sys.stderr)
        return 2
    sys.stdout.buffer.write(rendered + b"\n")
    return 2 if disposition == "invalid-input" else 0


def _read_object(path: str) -> dict[str, Any]:
    source = Path(path)
    return _object_from_bytes(
        _read_regular_bytes(source, label="JSON payload"),
        label=f"JSON payload {source}",
    )


def _read_array(path: str) -> list[dict[str, Any]]:
    """Load an optional JSON array of objects; an empty path is an empty array."""

    if not path:
        return []
    source = Path(path)
    raw = json.loads(
        _read_regular_bytes(source, label="JSON payload").decode("utf-8")
    )
    if not isinstance(raw, list) or any(not isinstance(item, dict) for item in raw):
        raise ValueError(f"JSON payload {source} must be an array of objects")
    return raw


def _emit(value: Any) -> None:
    if hasattr(value, "to_dict"):
        value = value.to_dict()
    print(json.dumps(value, sort_keys=True, indent=2))


def _execute(arguments: argparse.Namespace) -> None:
    if arguments.command == "validate-document":
        document = _read_object(arguments.input)
        validate_document(arguments.schema, document)
        _emit(
            {
                "schema": arguments.schema,
                "input": str(Path(arguments.input)),
                "digest": digest_obj(document),
                "valid": True,
            }
        )
        return
    if arguments.command == "digest-json":
        _emit({"digest": digest_obj(_read_object(arguments.input))})
        return
    if arguments.command == "inspect-target":
        manifest_path = Path(arguments.manifest)
        manifest_bytes = _read_regular_bytes(manifest_path, label="target manifest")
        manifest = load_target_manifest_bytes(
            manifest_bytes,
            source_label=str(manifest_path),
        )
        _emit(
            {
                "target_id": manifest.target_id,
                "source_digest": digest_bytes(manifest_bytes),
                "repo": dict(manifest.repo),
                "build": dict(manifest.build),
            }
        )
        return
    if arguments.command == "context-delta":
        from factory_runtime.state_admission import state_dependency_delta

        _emit(state_dependency_delta(
            _read_object(arguments.previous), _read_object(arguments.current),
        ))
        return

    if arguments.command == "preflight":
        from factory_core.build_plan import BuildPlan
        from factory_core.criticality import CriticalityProfile
        from factory_core.target import load_target_manifest
        from factory_core.verdict import CoverageMap
        from factory_runtime.preflight import run_preflight
        from factory_runtime.promotion_gate import _policy_from_dict

        preflight_coverage = (
            CoverageMap.from_dict(_read_object(arguments.coverage))
            if arguments.coverage
            else None
        )
        preflight_profile = (
            CriticalityProfile.from_dict(_read_object(arguments.profile))
            if arguments.profile
            else None
        )
        preflight_policy = (
            _policy_from_dict(_read_object(arguments.policy))
            if arguments.policy
            else None
        )
        preflight_target_build = (
            dict(load_target_manifest(arguments.target_manifest).build)
            if arguments.target_manifest
            else None
        )
        preflight_plan = (
            BuildPlan.from_dict(_read_object(arguments.build_plan))
            if arguments.build_plan
            else None
        )
        from factory_runtime.preflight import (
            LivenessFacts,
            SignalDeadlineFacts,
            probe_liveness,
            probe_signal_deadline,
        )

        preflight_liveness: LivenessFacts | None = (
            probe_liveness(arguments.runs, arguments.run_id)
            if arguments.runs and arguments.run_id
            else None
        )
        preflight_signal: SignalDeadlineFacts | None = (
            probe_signal_deadline(arguments.runs, arguments.run_id)
            if arguments.runs and arguments.run_id
            else None
        )
        preflight_report = run_preflight(
            coverage=preflight_coverage,
            profile=preflight_profile,
            policy=preflight_policy,
            target_build=preflight_target_build,
            plan_max_build_attempts=(
                preflight_plan.max_build_attempts if preflight_plan else None
            ),
            plan=preflight_plan,
            liveness=preflight_liveness,
            signal_deadline=preflight_signal,
        )
        print(json.dumps(preflight_report.to_dict(), indent=2))
        if not preflight_report.go:
            raise SystemExit(2)
        return
    if arguments.command == "verdict":
        from factory_core.directive_authority import (
            STATED,
        )
        from factory_core.directive_authority import (
            receipts as authority_receipts,
        )
        from factory_core.fidelity import (
            risk_acceptance_available,
            risk_acceptance_is_systematic,
        )
        from factory_core.handover import Handover, compose_done, done_attestation_subject
        from factory_core.verdict import (
            AssumptionRecord,
            CharacterizationReceipt,
            CoverageMap,
            FrameCheckResult,
            PromotionFloor,
            compute_verdict,
            render_headline,
            verdict_attestation_subject,
        )

        coverage = CoverageMap.from_dict(_read_object(arguments.coverage))
        promotion = PromotionFloor.from_dict(_read_object(arguments.promotion))
        frame_check = (
            FrameCheckResult.from_dict(_read_object(arguments.frame_check))
            if arguments.frame_check
            else None
        )
        receipts = tuple(
            CharacterizationReceipt.from_dict(item)
            for item in _read_array(arguments.receipts)
        )
        assumptions = tuple(
            AssumptionRecord.from_dict(item) for item in _read_array(arguments.assumptions)
        )
        fidelity, authorities, assessments = _fidelity_channel(arguments)
        computed = compute_verdict(
            coverage,
            promotion,
            frame_check,
            candidate_digest=arguments.candidate,
            evaluated_position=arguments.evaluated_position,
            receipts=receipts,
            assumptions=assumptions,
            validator=arguments.validator,
            fidelity=fidelity,
        )
        payload: dict[str, Any] = {
            "verdict": computed.to_dict(),
            "headline": render_headline(computed),
            "attestation_subject_digest": digest_obj(
                verdict_attestation_subject(computed, coverage)
            ),
        }
        if fidelity is not None:
            payload["fidelity"] = {
                "disposition": fidelity.disposition,
                "reason": fidelity.reason,
                "unserved": list(fidelity.unserved),
                "unasked": list(fidelity.unasked),
                "shortfalls": list(fidelity.shortfalls),
                "uncited": list(fidelity.uncited),
                "risk_acceptance_available": risk_acceptance_available(assessments),
            }
            payload["directive_receipts"] = [
                dict(row) for row in authority_receipts(authorities)
            ]
            payload["fidelity"]["stated_refs"] = sorted(
                a.utterance_id for a in authorities if a.tier == STATED
            )
            history = [str(item) for item in _read_array(arguments.fidelity_history)]
            if history:
                payload["fidelity"]["risk_acceptance_is_systematic"] = (
                    risk_acceptance_is_systematic([*history, fidelity.disposition])
                )
        handover_items = _read_array(arguments.handovers)
        if handover_items:
            handovers = tuple(Handover.from_dict(item) for item in handover_items)
            composition = compose_done(
                coverage, handovers, computed, validator=arguments.validator
            )
            payload["composition"] = composition.to_dict()
            if composition.reachable:
                payload["done_attestation_subject_digest"] = digest_obj(
                    done_attestation_subject(composition, coverage, computed)
                )
        _emit(payload)
        return
    if arguments.command == "audit":
        from factory_core.audit import AuditReport, audit_run, vocabulary_digest
        from factory_core.handover import Handover, compose_done
        from factory_core.verdict import (
            AssumptionRecord,
            CharacterizationReceipt,
            CoverageMap,
            FrameCheckResult,
            PromotionFloor,
            compute_verdict,
        )

        coverage = CoverageMap.from_dict(_read_object(arguments.coverage))
        promotion = PromotionFloor.from_dict(_read_object(arguments.promotion))
        frame_check = (
            FrameCheckResult.from_dict(_read_object(arguments.frame_check))
            if arguments.frame_check
            else None
        )
        audit_fidelity, _audit_authorities, _audit_assessments = _fidelity_channel(
            arguments
        )
        computed = compute_verdict(
            coverage,
            promotion,
            frame_check,
            candidate_digest=arguments.candidate,
            evaluated_position=arguments.evaluated_position,
            fidelity=audit_fidelity,
            receipts=tuple(
                CharacterizationReceipt.from_dict(item)
                for item in _read_array(arguments.receipts)
            ),
            assumptions=tuple(
                AssumptionRecord.from_dict(item)
                for item in _read_array(arguments.assumptions)
            ),
            validator=arguments.validator,
        )
        handovers = tuple(
            Handover.from_dict(item) for item in _read_array(arguments.handovers)
        )
        composition = compose_done(
            coverage, handovers, computed, validator=arguments.validator
        )
        audit_report: AuditReport = audit_run(
            run_id=arguments.run_id,
            coverage=coverage,
            verdict=computed,
            composition=composition,
            handovers=handovers,
        )
        _emit(
            {
                "run_id": audit_report.run_id,
                "codes": list(audit_report.codes),
                "vocab_digest": vocabulary_digest(),
                "rows": list(audit_report.rows()),
                "gating": "none — this audit runs after disposition and narrows nothing",
            }
        )
        return
    if arguments.command == "audit-table":
        from factory_core.audit import AuditError, frequency_table

        try:
            table = frequency_table(_read_array(arguments.rows))
        except AuditError as error:
            raise SystemExit(f"audit-table: {error}") from error
        _emit({"table": list(table)})
        return
    raise ValueError(f"unsupported command: {arguments.command}")


def _fidelity_channel(arguments: Any) -> tuple[Any, tuple[Any, ...], Any]:
    """The fidelity channel for a verdict, plus the authorities behind it.

    Shared by `verdict` and `audit` deliberately. `audit` previously called
    compute_verdict with no fidelity argument, which pinned every audited verdict
    to INCOMPLETE and returned an empty code set — silencing the entire audit
    vocabulary. One helper, two callers, so that cannot recur by omission.

    Returns ``(fidelity, authorities, assessments)``; ``(None, (), ())`` when the
    caller supplied no enumeration.
    """

    from factory_core.directive_authority import (
        ENGAGED,
        DirectiveAuthorityError,
        Utterance,
        tier_rank,
    )
    from factory_core.directive_authority import (
        derive as derive_authority,
    )
    from factory_core.fidelity import (
        Assessment,
        Attribution,
        Deliverable,
        FidelityError,
    )
    from factory_core.fidelity import (
        render as render_fidelity,
    )

    if not getattr(arguments, "deliverables", ""):
        return None, (), ()
    if not getattr(arguments, "utterances", ""):
        raise ValueError(
            "--deliverables requires --utterances: a citation the factory cannot "
            "check against the transcript is a claim, not authority"
        )
    try:
        utterances = tuple(
            Utterance(
                utterance_id=str(item["utterance_id"]),
                speaker=str(item["speaker"]),
                position=int(item["position"]),
                line_digest=str(item["line_digest"]),
                surfaced=bool(item.get("surfaced", True)),
                references=tuple(str(r) for r in item.get("references", ())),
            )
            for item in _read_array(arguments.utterances)
        )
        seen_ids = [u.utterance_id for u in utterances]
        if len(set(seen_ids)) != len(seen_ids):
            # A duplicate id lets one human row authorize every agent row sharing
            # it, and lets a self-reference manufacture ENGAGED.
            raise ValueError("duplicate utterance_id: a citation must address one line")
        authorities = tuple(derive_authority(u, utterances) for u in utterances)
        authorized_refs = frozenset(
            a.utterance_id for a in authorities if tier_rank(a.tier) >= tier_rank(ENGAGED)
        )
    except (DirectiveAuthorityError, KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"directive authority input refused: {exc}") from exc
    try:
        deliverables = tuple(
            Deliverable(
                deliverable_id=str(item["deliverable_id"]),
                directive_ref=str(item["directive_ref"]),
                summary=str(item.get("summary", "")),
            )
            for item in _read_array(arguments.deliverables)
        )
        assessments = tuple(
            Assessment(
                deliverable_id=str(item["deliverable_id"]),
                disposition=str(item["disposition"]),
                divergence=str(item.get("divergence", "")),
                fix_scope=str(item.get("fix_scope", "")),
            )
            for item in _read_array(arguments.assessments)
        )
        attributions = tuple(
            Attribution(
                artifact_ref=str(item["artifact_ref"]),
                deliverable_id=str(item.get("deliverable_id", "")),
            )
            for item in _read_array(arguments.attributions)
        )
        fidelity = render_fidelity(deliverables, assessments, attributions, authorized_refs)
    except (FidelityError, KeyError, TypeError) as exc:
        raise ValueError(f"fidelity input refused: {exc}") from exc
    return fidelity, authorities, assessments


def main(argv: list[str] | None = None) -> int:
    """Run one command; all refused controls exit non-zero with no traceback laundering."""

    raw = sys.argv[1:] if argv is None else argv
    if raw[:1] in (["keeper"], ["receipts"], ["report"]):
        name = {"keeper": "keeper_cli.py", "receipts": "ci_receipts.py",
                "report": "run_report.py"}[raw[0]]
        script = Path(__file__).resolve().parents[1] / "harness" / name
        os.execv(sys.executable, [sys.executable, str(script), *raw[1:]])
    if raw[:1] == ["review-scan"]:
        from factory_runtime.review_scan import ReviewParser, review_command

        return review_command(_parser(ReviewParser), raw)
    if raw[:1] == ["refactor-candidate"]:
        from factory_runtime.refactor_candidate import RefactorParser, refactor_command

        return refactor_command(_parser(RefactorParser), raw)
    arguments: argparse.Namespace | None = None
    try:
        arguments = _parser().parse_args(argv)
        if arguments.command == "advisory-scan":
            from factory_runtime.advisory_scan import advisory_report
            print(json.dumps(advisory_report(arguments), sort_keys=True))
            return 0
        if arguments.command == "product-routing":
            return _product_routing_fixture(arguments.fixture)
        if arguments.command == "pholus-spec":
            return _pholus_fixture(arguments)
        if arguments.command == "prepare-request":
            if len(arguments.fixture) != 1:
                raise ValueError("prepare-request requires exactly one --fixture")
            from factory_runtime.prepared_request import prepare_request, read_fixture
            print(json.dumps(prepare_request(read_fixture(arguments.fixture[0])),
                             sort_keys=True, allow_nan=False))
            return 0
        if arguments.command == "prepare-queue-handoff":
            if len(arguments.fixture) != 1:
                raise ValueError("prepare-queue-handoff requires exactly one --fixture")
            from factory_runtime.prepared_request import prepare_queue_handoff, read_fixture

            print(json.dumps(prepare_queue_handoff(
                read_fixture(arguments.fixture[0]), repository=arguments.repo,
                repository_id=arguments.repository_id,
            ), sort_keys=True, allow_nan=False))
            return 0
        if arguments.command == "arch-feedback":
            if len(arguments.fixture) != 1:
                raise ValueError("arch-feedback requires exactly one --fixture")
            print(json.dumps(
                _feedback_fixture(arguments.fixture[0]), sort_keys=True, allow_nan=False,
            ))
            return 0
        if arguments.command == "arch-scan":
            from factory_runtime.arch_scan import report
            print(json.dumps(report(arguments), sort_keys=True))
            return 0
        if arguments.command == "arch-layer-scan":
            from factory_runtime.arch_layers import report as layer_report
            print(json.dumps(layer_report(arguments), sort_keys=True))
            return 0
        if arguments.command == "version":
            from factory_runtime.version import format_version
            print(format_version(as_json=arguments.json))
            return 0
        if arguments.command == "provider-observation":
            from factory_runtime.provider_observation import (
                MAX_BYTES,
                normalize_fixture,
            )
            from factory_runtime.provider_observation import read_fixture as read_provider_fixture
            try:
                document = read_provider_fixture(sys.stdin.buffer.read(MAX_BYTES + 1))
                receipt = normalize_fixture(document, arguments.observed_at, arguments.now)
            except (OSError, ValueError, OverflowError, RecursionError):
                print('{"error":"invalid-provider-observation-fixture"}', file=sys.stderr)
                return 2
            print(json.dumps(receipt, sort_keys=True, allow_nan=False))
            return 0
        if arguments.command == "native-trust-handoff":
            import subprocess

            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", arguments.run):
                raise ValueError("invalid run name")

            root = Path(__file__).resolve().parents[1]
            script = root / "harness/native_trust_handoff.py"
            if not script.is_file():
                raise ValueError("native-trust-handoff requires the installed Factory harness")
            command = [sys.executable, str(script), arguments.run,
                       f"--runs={arguments.runs}", f"--role={arguments.role}",
                       f"--agent={arguments.agent}",
                       f"--transport-observation={arguments.transport_observation}"]
            env = {
                **os.environ,
                "PYTHONSAFEPATH": "1",
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONPATH": os.pathsep.join(
                    str(item) for item in (root / "harness/trusted_startup", root / "harness", root)
                ),
            }
            return subprocess.run(command, check=False, env=env).returncode
        if arguments.command == "route-status":
            import subprocess

            root = Path(__file__).resolve().parents[1]
            script = root / "harness/route_status.py"
            if not script.is_file():
                raise ValueError("route-status requires the installed Factory harness checkout")
            env = {
                **os.environ,
                "PYTHONSAFEPATH": "1",
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONPATH": os.pathsep.join(
                    str(item) for item in (root / "harness/trusted_startup", root / "harness", root)
                ),
            }
            command = [sys.executable, str(script)]
            for field in ("role", "agent", "model", "effort"):
                value = getattr(arguments, field)
                if value is not None:
                    # Values beginning with '-' remain data, not inner parser options.
                    command.append(f"--{field}={value}")
            for directory in arguments.runtime_dir:
                command.append(f"--runtime-dir={directory}")
            if arguments.check_catalog:
                command.append("--check-catalog")
            return subprocess.run(command, check=False, env=env).returncode
        if arguments.command == "cleanup":
            from factory_runtime.storage import archive_run, inventory, restore_archive
            if arguments.restore is not None:
                if (arguments.destination is None or arguments.run or arguments.archive
                        or arguments.archive_dir):
                    raise ValueError("restore requires --destination and no --run/--archive")
                result = restore_archive(arguments.restore, arguments.destination,
                                         apply=arguments.apply)
            elif arguments.compact:
                from factory_runtime.compaction import compact_run
                if not arguments.run or arguments.destination or arguments.archive_dir:
                    raise ValueError("compact requires --run and no archive/destination")
                result = compact_run(arguments.runs, arguments.run,
                                     completed=arguments.completed, apply=arguments.apply)
            elif arguments.archive:
                if not arguments.run or arguments.destination is not None:
                    raise ValueError("archive requires --run and no --destination")
                result = archive_run(arguments.runs, arguments.run,
                                     completed=arguments.completed, apply=arguments.apply,
                                     archive_dir=arguments.archive_dir)
            else:
                if (arguments.run or arguments.apply or arguments.completed
                        or arguments.destination or arguments.archive_dir):
                    raise ValueError("inventory takes only --runs; use --archive to select a run")
                result = inventory(arguments.runs)
            print(json.dumps(result, sort_keys=True))
            return 0
        if arguments.command == "validator-context":
            from factory_runtime.validator_context import validator_context

            context_runs = Path(
                arguments.runs or os.environ.get("FACTORY_RUNS_DIR") or ".factory/runs",
            )
            result = validator_context(context_runs, arguments.run, arguments.candidate,
                                       expected_digest=arguments.expect_digest)
            print(json.dumps(result, sort_keys=True, separators=(",", ":")))
            return 0
        if arguments.command in {"attach", "resume", "hand-on"}:
            script = Path(__file__).resolve().parents[1] / "harness/run_record.py"
            runs = arguments.runs or os.environ.get("FACTORY_RUNS_DIR") or ".factory/runs"
            seat = getattr(arguments, "seat", None)
            os.execv(sys.executable, [sys.executable, str(script), arguments.command,
                                     "--runs", runs, "--run", arguments.run,
                                     *(["--seat", seat] if seat else []),
                                     *(["--slot", arguments.slot, "--from", arguments.sender]
                                       if arguments.command == "hand-on" else [])])
        if arguments.command == "run":
            import importlib.util
            import subprocess

            script = Path(__file__).resolve().parents[1] / "harness/factory.sh"
            # FACTORY_RUNS_DIR, when set, names the runs directory; the default is unchanged.
            runs = arguments.runs or os.environ.get("FACTORY_RUNS_DIR") or ".factory/runs"
            command = ["bash", str(script), arguments.run, arguments.task,
                       "--repo", arguments.repo, "--runs", runs]
            for key in ("log", "budget", "max-minutes", "exceptional"):
                value = getattr(arguments, key.replace("-", "_"))
                if value is not None:
                    command.extend([f"--{key}", str(value)])
            # Selects the public CLI in run_record's printed hint only.
            env = {**os.environ, "FACTORY_PYTHON": sys.executable, "FACTORY_ATTACH_VIA_CLI": "1"}
            # Capacity previews are local. Admission itself stays at the shared start seam.
            if (env.get("FACTORY_HOST_CAPACITY", "off") != "off"
                    or not env.get("FACTORY_OTEL_ENDPOINT") or env.get("FACTORY_OTEL") == "off"):
                return subprocess.run(command, check=False, env=env).returncode
            import time

            # Only run_record selects and verifies the contract. Even a partial
            # selector defers this optional exporter until the launcher succeeds.
            completed = None
            if env.get("FACTORY_REQUIRE_DASH") != "0" and any(key in env for key in (
                    "FACTORY_REQUIRE_DASH", "FACTORY_DASH_CONTRACT", "FACTORY_DASH_DIGEST")):
                start_ns = time.time_ns()
                completed = subprocess.run(command, check=False, env=env)
                if completed.returncode:
                    return completed.returncode
            name = "harness.telemetry"
            telemetry_path = script.with_name("telemetry.py")
            telemetry = sys.modules.get(name)
            if telemetry is None or getattr(telemetry, "__file__", None) != str(telemetry_path):
                # Editable installs can expose the CLI package without adding the checkout to
                # sys.path. Load the sibling of the launcher from the same trusted location.
                telemetry = None
                spec = importlib.util.spec_from_file_location(name, telemetry_path)
                if spec is not None and spec.loader is not None:
                    try:
                        module = importlib.util.module_from_spec(spec)
                        spec.loader.exec_module(module)
                    except (ImportError, OSError):
                        pass
                    else:
                        sys.modules[name] = telemetry = module
            if telemetry is None or not telemetry.enabled():
                if completed is not None:
                    return completed.returncode
                return subprocess.run(command, check=False, env=env).returncode

            if completed is None:
                start_ns = time.time_ns()
            exit_code = 1
            telemetry.count("factory.cli.invocations", attributes={"factory.command": "run"})
            try:
                exit_code = (completed if completed is not None else
                             subprocess.run(command, check=False, env=env)).returncode
                return exit_code
            except (OSError, ValueError):
                exit_code = 2
                raise
            finally:
                telemetry.record_span(
                    "factory.cli", start_ns, time.time_ns(),
                    {"factory.command": "run", "factory.exit_code": exit_code},
                    "OK" if exit_code == 0 else "ERROR",
                )
        _execute(arguments)
    except (OSError, ValueError) as exc:
        print(f"factory: refused: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
