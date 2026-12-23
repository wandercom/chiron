"""One bounded source audit on stdout. No verdict, patch, publication or permission."""

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Never

from factory_core.manifest import digest_obj
from factory_core.refactor_policy import Refusal, literal
from factory_runtime.advisory_scan import _LIMITS
from factory_runtime.host_git import OBJECT_ID
from factory_runtime.mutation_policy import MutationPolicy
from factory_runtime.review_lenses import advisory, architecture, portfolio
from factory_runtime.review_mutations import mutations
from factory_runtime.review_objects import read_pair
from factory_runtime.review_policy import Authority, public_id, rule_manifest
from factory_runtime.review_scope import ReviewScope

_OUTPUT_LIMIT = 1024 * 1024


class ReviewParser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        # Never reflect invalid options, policy data or host paths.
        raise Refusal("invalid-request")


def _payload(args: argparse.Namespace) -> tuple[Path, dict[str, Any]]:
    ids = (args.base, args.expect_merge_base, args.head, args.anchor_blob)
    if (
        not public_id(args.repo_id)
        or not all(map(OBJECT_ID.fullmatch, ids))
        or len(set(map(len, ids))) != 1
        or not literal(args.anchor_path)
        or not 1 <= len(args.path) <= _LIMITS["paths"]
        or not all(map(literal, args.path))
        or any(p.count("/") >= 64 for p in (*args.path, args.anchor_path))
        or len(set(map(str.casefold, args.path))) != len(args.path)
        or args.repo.is_symlink()
    ):
        raise Refusal("invalid-request")
    repo = args.repo.resolve(strict=True)
    tip_tree, base, head = read_pair(repo, args.base, args.expect_merge_base, args.head)
    authority = Authority.read(repo, args, base)
    mutation_policy = MutationPolicy.read(repo, args, base, head)
    scope = ReviewScope.read(tuple(sorted(args.path)), base, head)
    arch = architecture(args.base, scope, authority)
    advice = advisory(repo, args.base, scope, authority, include_matched=args.mode == "portfolio")
    writes = mutations(scope, mutation_policy) if mutation_policy else scope.not_run()
    packet = dict(
        schema="factory-review-scan/1",
        mode=args.mode,
        disposition="report-only",
        subject=dict(
            repo_id=args.repo_id,
            base=args.base,
            base_tree=tip_tree,
            merge_base=base.commit,
            merge_base_tree=base.tree,
            head=head.commit,
            head_tree=head.tree,
            paths=scope.roots,
        ),
        policy=authority.evidence,
        repo_rules={
            label: rule_manifest(snapshot, args.anchor_path)
            for label, snapshot in scope.snapshots.items()
        },
        inventory=scope.inventory(),
        lenses=dict(
            architecture=arch,
            advisory=advice,
            runtime_write_authority=writes,
            test_quality=scope.not_run(),
        ),
        limitations=[
            "Only lexical dependencies and syntax in the declared scope are reported.",
            "An empty list cannot establish repository-wide absence or repair.",
            "No target execution, runtime authority, test correctness or deletion inference.",
        ],
    )
    if args.mode == "portfolio":
        packet["candidates"] = portfolio(arch, advice, writes)
    return repo, packet


def _render(payload: dict[str, Any]) -> str:
    packet = dict(payload, packet_digest=digest_obj(payload))
    return json.dumps(packet, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _receipt_values(argv: list[str]) -> list[str]:
    # Bind single-dash receipt data before checking for clustered help flags.
    receipt_options = {
        "--kindex-manifest",
        "--kindex-evidence-id",
        "--kindex-as-of",
        "--kindex-max-age-seconds",
    }
    result: list[str] = []
    for value in argv:
        if (
            value.startswith("-")
            and not value.startswith("--")
            and result
            and result[-1] in receipt_options
        ):
            result[-1] += "=" + value
        else:
            result.append(value)
    return result


def review_command(parser: argparse.ArgumentParser, argv: list[str]) -> int:
    try:
        argv = _receipt_values(argv)
        # argparse accepts clustered short options (-hh, -hX) and can print help
        # before validating the rest of a request. Only standalone help may do so.
        if argv[1:] not in (["-h"], ["--help"]) and any(
            a == "--help" or a.startswith("-h") for a in argv[1:]
        ):
            raise Refusal("invalid-request")
        args = parser.parse_args(argv)
        repo, payload = _payload(args)
        data = _render(payload)
        if len(data) + 1 > _OUTPUT_LIMIT:
            raise Refusal("report-limit")
        if args.kindex is not None:
            from factory_runtime.review_kindex import kindex_context

            # Keep the exact original packet, including its digest, if metadata won't fit.
            context = kindex_context(repo, args.kindex)
            attached = _render(dict(payload, kindex_context=context))
            if len(attached) + 1 <= _OUTPUT_LIMIT:
                data = attached
    except Refusal as exc:
        reason = str(exc)
    except (OSError, ValueError, RuntimeError, TypeError, LookupError, OverflowError, MemoryError):
        reason = "invalid-input-or-object"
    else:
        print(data)
        return 0
    print(f"factory review-scan refused ({reason})", file=sys.stderr)
    return 2
