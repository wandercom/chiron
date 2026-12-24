"""One local report on stdout. A failed verification never returns applicable patch bytes."""

import argparse
import json
import sys
from typing import Any, Never

from factory_core.refactor_policy import Refusal
from factory_runtime.refactor_objects import pin
from factory_runtime.refactor_plan import compile_plan

_SCHEMA = "factory-refactor-candidate/1"
_MAX_OUTPUT = 1024 * 1024


class RefactorParser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        # argparse normally echoes offending input, including absolute paths.
        raise Refusal("invalid-request")


def _encode(report: dict[str, Any]) -> str:
    return json.dumps(report, sort_keys=True, separators=(",", ":"), allow_nan=False)


def refactor_command(parser: argparse.ArgumentParser, argv: list[str]) -> int:
    evidence: dict[str, Any] = {}
    verification: dict[str, Any] = {}
    try:
        args = parser.parse_args(argv)
        if not args.verify_in_scratch and any(
            v is not None
            for v in (args.expect_plan, args.recipe, args.recipe_sha256, args.behavior_tests)
        ):
            raise Refusal("invalid-request")
        candidate = compile_plan(args, evidence)
        report = dict(
            schema=_SCHEMA,
            status="plan",
            plan=candidate.plan,
            plan_digest=candidate.digest,
            evidence=evidence,
        )
        if len(_encode(report)) > _MAX_OUTPUT // 2:
            raise Refusal("incomplete-scope")
        if args.verify_in_scratch:
            from factory_runtime.refactor_verify import verify

            if pin(args.expect_plan, "stale-plan") != candidate.digest:
                raise Refusal("stale-plan")
            verify(args, candidate, verification)
            report.update(
                status="verified-patch", verification=verification, patch=candidate.patch["patch"]
            )
        if len(_encode(report)) > _MAX_OUTPUT:
            raise Refusal("incomplete-scope")
    except Refusal as exc:
        reason = str(exc)
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, OverflowError, MemoryError):
        reason = "verification-unknown"
    else:
        print(_encode(report))
        return 0
    evidence.setdefault("owner_drift", dict(status="unknown", reasons=[reason]))
    evidence.setdefault("reachability", dict(status="unknown", disposition="report-only"))
    refused = dict(schema=_SCHEMA, status="refused", reason=reason, evidence=evidence)
    if verification:
        refused["verification"] = verification
    if len(_encode(refused)) > _MAX_OUTPUT:
        refused = dict(
            schema=_SCHEMA,
            status="refused",
            reason=reason,
            evidence=dict(
                owner_drift=dict(status="unknown", reasons=["report-limit"]),
                reachability=dict(
                    status="unknown", disposition="report-only", reason="report-limit"
                ),
            ),
        )
    print(_encode(refused))
    print(f"factory refactor-candidate refused ({reason})", file=sys.stderr)
    return 2
