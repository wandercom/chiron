"""Opt-in host qualification. Never accepts a profile, URL, bearer or task sentence."""

import argparse
import json
import os
import sqlite3
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path
from typing import NoReturn

from . import (
    CLIENTS,
    UNQUALIFIED,
    ActualReceipt,
    ActualTarget,
    Evidence,
    Hold,
    Receipt,
    Target,
    require,
)
from .native import probe


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        # argparse normally repeats rejected argv, which might include a pasted credential.
        raise Hold("invalid_request")


def qualify(argv: list[str]) -> Receipt | ActualReceipt:
    flags = [arg.split("=", 1)[0] for arg in argv if arg.startswith("--")]
    actual = "--actual-dash-bundle" in flags or "--node" in flags
    report = ActualReceipt() if actual else Receipt()
    parser = Parser(
        prog="python3.12 -m scripts.dash_qualification", description=__doc__, allow_abbrev=False
    )
    parser.add_argument("--client", required=True, help=", ".join((*CLIENTS, *UNQUALIFIED)))
    parser.add_argument("--native", type=Path, help="absolute path to approved codex or claude")
    parser.add_argument("--disposable", help="private fixture name, dash-test-00 to dash-test-99")
    parser.add_argument(
        "--principal", help="test-alice or test-bob, or exact client for actual Dash"
    )
    parser.add_argument("--actual-dash-bundle", type=Path, help="absolute pinned local-try.mjs")
    parser.add_argument("--node", type=Path, help="absolute trusted Node for actual Dash")
    parser.add_argument("--timeout", type=int, default=15, help="1 to 30 seconds")
    parser.add_argument("--host-prove-task", help="Codex only, exact <disposable>-<principal>")
    try:
        require(len(flags) == len(set(flags)), "duplicate_option")
        args = parser.parse_args(argv)
        if args.client in CLIENTS or args.client in UNQUALIFIED:
            report.client = args.client
        if args.client not in CLIENTS:
            raise Hold("unqualified_client", Evidence.UNSUPPORTED)
        report.reference_version, report.capability = CLIENTS[args.client]
        require(1 <= args.timeout <= 30, "invalid_timeout")
        if not actual and all(
            value is None
            for value in (args.native, args.disposable, args.principal, args.host_prove_task)
        ):
            report.mode = "capability"
            report.evidence, report.reason = Evidence.CAPABILITY, "public_contract_only"
            return report
        if args.client not in ("codex", "claude"):
            raise Hold("capability_only", Evidence.UNSUPPORTED)
        require(bool(args.native and args.disposable and args.principal), "incomplete_scope")
        if isinstance(report, ActualReceipt):
            from .ordinary import probe_actual

            require(bool(args.actual_dash_bundle and args.node), "incomplete_backend")
            require(
                not any(key.startswith("DASH_ADMISSION_") for key in os.environ), "admission_labels"
            )
            ordinary = ActualTarget(
                args.client, args.disposable, args.principal, args.host_prove_task
            )
            report.target = ordinary
            report.mode = "codex_host_proof" if ordinary.host_prove_task else "read_only"
            probe_actual(
                ordinary, args.native, args.timeout, report, args.actual_dash_bundle, args.node
            )
        else:
            target = Target(args.client, args.disposable, args.principal, args.host_prove_task)
            report.target = target
            report.mode = "codex_host_proof" if target.host_prove_task else "read_only"
            probe(target, args.native, args.timeout, report)
    except Hold as exc:
        report.evidence, report.reason = exc.evidence, exc.code
    except (TimeoutError, subprocess.TimeoutExpired):
        report.evidence, report.reason = Evidence.HELD, "timeout"
    except (OSError, sqlite3.Error, RuntimeError):
        report.evidence, report.reason = Evidence.HELD, "local_failure"
    except (ValueError, TypeError, KeyError, IndexError, AttributeError):
        report.evidence, report.reason = Evidence.HELD, "malformed_response"
    if report.evidence != Evidence.QUEUED:
        report.task = None
    return report


def main() -> int:
    report = qualify(sys.argv[1:])
    print(json.dumps(asdict(report), sort_keys=True, separators=(",", ":")))
    return (
        0
        if report.evidence
        in (Evidence.CAPABILITY, Evidence.CONNECTION, Evidence.INVENTORY, Evidence.QUEUED)
        else 2
    )


if __name__ == "__main__":
    sys.exit(main())
