"""Drive a fabricated request through the actual source-only Factory boundary.

This developer smoke builds its own disposable Git repository and runs ONLY two
fixed checks. It neither starts a native seat nor accepts a caller's command,
repository, request data, credentials, or provider. Keeps raw receipt evidence
in a fresh private scratch directory for inspection.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def main() -> int:
    if len(sys.argv) != 1:
        print("prepared request smoke takes no arguments", file=sys.stderr)
        return 2
    scratch = Path(tempfile.mkdtemp(prefix="factory-prepared-request-")).resolve()
    home = scratch / "home"
    home.mkdir(mode=0o700)
    repo, runs = scratch / "repo", scratch / "runs"
    repo.mkdir(mode=0o700)
    env = {
        "PATH": os.defpath,
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
        "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
        "PYTHONDONTWRITEBYTECODE": "1",
    }

    def call(argv: list[str], expected: int = 0) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            argv, cwd=ROOT, env=env, capture_output=True, text=True, timeout=45, check=False
        )
        require(
            result.returncode == expected, "synthetic Factory subprocess returned unexpected status"
        )
        return result

    def python(module: str, *args: str, expected: int = 0) -> subprocess.CompletedProcess[str]:
        return call([sys.executable, "-m", module, *args], expected)

    def git(*args: str) -> str:
        return call(["git", "-C", str(repo), *args]).stdout.strip()

    git("init", "-q")
    git("config", "user.name", "Synthetic Fixture")
    git("config", "user.email", "fixture@example.invalid")
    (repo / "value.txt").write_text("fixture value\n", encoding="utf-8")
    git("add", "value.txt")
    git("commit", "-qm", "Synthetic fixture")
    target = {
        "repository_id": "fixture-repository",
        "commit": git("rev-parse", "HEAD"),
        "tree": git("rev-parse", "HEAD^{tree}"),
    }

    def source_request(label: str, state: str, expectation: str) -> dict[str, Any]:
        return {
            "schema": "factory-prepared-request/1",
            "request": {
                "id": f"fixture-{label}",
                "source_ref": f"fixture-root-{label}",
                "source_state": state,
                "evidence_sha256": hashlib.sha256(f"synthetic source {label}".encode()).hexdigest(),
            },
            "target": target,
            "plan": {
                "capability": f"Verify the fabricated file contains {expectation}.",
                "architecture": (
                    "Read the exact committed fixture in disposable validation storage."
                ),
                "testing": (
                    "Run the fixed synthetic file content check; leave acceptance unevaluated."
                ),
            },
        }

    def handoff(label: str, state: str, expectation: str) -> dict[str, Any]:
        seed = scratch / f"request-{label}.json"
        seed.write_text(json.dumps(source_request(label, state, expectation)), encoding="utf-8")
        result = python("factory_runtime.cli", "prepare-request", "--fixture", str(seed))
        (scratch / f"handoff-{label}.json").write_text(result.stdout, encoding="utf-8")
        return json.loads(result.stdout)

    def validate_case(label: str, expectation: str, command_exit: int) -> dict[str, Any]:
        prepared = handoff(label, "verified", expectation)
        require(
            prepared["disposition"] == "prepared" and prepared["dispatch"] is False,
            "synthetic request was not prepared",
        )
        require(
            prepared["acceptance"] == "not-evaluated" and prepared["authority"] == "none",
            "handoff asserted authority or acceptance",
        )
        task = scratch / f"task-{label}.md"
        task.write_bytes(prepared["task_markdown"].encode("utf-8"))
        require(
            hashlib.sha256(task.read_bytes()).hexdigest() == prepared["task_sha256"],
            "task digest mismatch",
        )
        run = prepared["run_id"]
        create_args = [
            "create",
            "--runs",
            str(runs),
            "--run",
            run,
            "--repo",
            str(repo),
            "--task-file",
            str(task),
        ]
        python("harness.run_record", *create_args)
        record = json.loads((runs / run / "harness.json").read_text())
        require(
            record["resolved_commit"] == target["commit"]
            and record["resolved_tree"] == target["tree"],
            "Factory pinned a different exact target",
        )
        require(
            record["task_digest"] == "sha256:" + prepared["task_sha256"], "Factory task pin changed"
        )
        # Repeating the exact prepared task does not create another run. The
        # canonical run root refuses an existing identity without overwriting.
        before = (runs / run / "harness.json").read_bytes()
        duplicate = subprocess.run(
            [sys.executable, "-m", "harness.run_record", *create_args],
            cwd=ROOT,
            env=env,
            capture_output=True,
            timeout=45,
            check=False,
        )
        require(
            duplicate.returncode != 0 and (runs / run / "harness.json").read_bytes() == before,
            "duplicate request unexpectedly changed an existing run",
        )
        check = (
            "from pathlib import Path; import sys; "
            "sys.exit(0 if Path('value.txt').read_text() == sys.argv[1] else 19)"
        )
        # Fixed fixture-only command; no executable from the request.
        python(
            "harness.validate_candidate",
            run,
            target["commit"],
            "--runs",
            str(runs),
            "--repo",
            str(repo),
            "--timeout",
            "15",
            "--",
            sys.executable,
            "-c",
            check,
            expectation + "\n",
            expected=0 if command_exit == 0 else 1,
        )
        results = list((runs / run / "validation").glob("*/result.json"))
        require(len(results) == 1, "expected exactly one actual Factory validation receipt")
        raw = results[0].read_bytes()
        result = json.loads(raw)
        require(
            result["exit_code"] == command_exit and result["acceptance"] == "not-evaluated",
            "Factory result does not match actual check",
        )
        require(
            result["candidate"]["commit"] == target["commit"]
            and result["candidate"]["tree"] == target["tree"],
            "Factory checked different candidate bytes",
        )
        return {
            "run_id": run,
            "handoff_sha256": prepared["handoff_sha256"],
            "task_sha256": prepared["task_sha256"],
            "candidate": target,
            "exit_code": result["exit_code"],
            "status": result["status"],
            "acceptance": result["acceptance"],
            "result_sha256": hashlib.sha256(raw).hexdigest(),
            "duplicate_refused": True,
        }

    held = handoff("held", "unknown", "fixture value")
    require(
        held["disposition"] == "held" and held["run_id"] is None and not runs.exists(),
        "held source created a Factory run",
    )
    passed = validate_case("pass", "fixture value", 0)
    failed = validate_case("fail", "different value", 19)
    require(
        passed["status"] == "tests-passed" and failed["status"] == "tests-failed",
        "Factory check status did not match execution",
    )
    require(
        {p.name for p in runs.iterdir() if p.is_dir()} == {passed["run_id"], failed["run_id"]},
        "unexpected additional Factory run",
    )
    print(
        json.dumps(
            {
                "fixture_only": True,
                "receipt_directory": str(scratch),
                "held_reason": held["reason"],
                "validation": [passed, failed],
                "provider_live": False,
                "native_agents_started": 0,
                "authority": "none",
                "dispatch": False,
                "acceptance": "not-evaluated",
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
