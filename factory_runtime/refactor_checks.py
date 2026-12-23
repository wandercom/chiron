"""Only a separately trusted exact execution pin can admit the two closed Python vectors."""

import argparse
import importlib.util
import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from factory_core.manifest import digest_bytes, digest_obj, verify_digest
from factory_core.refactor_policy import Refusal, document, identifier
from factory_runtime.refactor_isolation import FLAGS, LIMITS, ScratchPython
from factory_runtime.refactor_objects import external_bytes, pin
from factory_runtime.refactor_plan import Candidate, toolchain
from factory_runtime.retained_tree import retained_regular_files
from factory_runtime.runner import RunnerProcessResult
from factory_runtime.runner_termination import COMPLETED
from factory_runtime.state_admission import read_stable_regular_bytes

_BUILD = ["python", *FLAGS, "-X", "pycache_prefix={cache}", "-m", "py_compile", "{source}"]
_BEHAVIOR = ["python", *FLAGS, "{tests}", "{source}", "{challenge}"]
_DENIED = "execution-not-authorized"


@dataclass(frozen=True)
class _Recipe:
    digest: str
    document: dict[str, Any]
    tests: bytes


def authorize(args: argparse.Namespace, candidate: Candidate) -> _Recipe:
    """Only the trusted parent supplies the grant. No option, file or default grants it."""
    plan = candidate.plan
    recipe_pin = pin(args.recipe_sha256, _DENIED)
    grant = dict(
        schema="factory-refactor-execution/1",
        repo=plan["repo"],
        ref=plan["ref"],
        binding=plan["binding"],
        head=plan["head"],
        tree=plan["tree"],
        after_tree=plan["delta"]["after_tree"],
        plan_digest=candidate.digest,
        recipe_sha256=recipe_pin,
    )
    if (
        not verify_digest(grant, os.environ.get("FACTORY_REFACTOR_EXECUTION_SHA256", ""))
        or args.recipe is None
        or args.behavior_tests is None
    ):
        raise Refusal(_DENIED)
    raw = external_bytes(candidate.repo, args.recipe, recipe_pin, _DENIED)
    try:
        recipe = document(raw)
    except (ValueError, RecursionError) as exc:
        raise Refusal(_DENIED) from exc
    if (
        recipe.keys() != {"schema", "owner", "test_owner", "tests_sha256", "build", "behavior"}
        or recipe["schema"] != "factory-refactor-recipe/1"
        or recipe["owner"] != plan["owner"]
        or not identifier(recipe["test_owner"])
        or recipe["test_owner"].casefold() in ("unknown", plan["owner"].casefold())
        or not isinstance(recipe["tests_sha256"], str)
        or recipe["build"] != _BUILD
        or recipe["behavior"] != _BEHAVIOR
    ):
        raise Refusal(_DENIED)
    tests = external_bytes(
        candidate.repo, args.behavior_tests, pin(recipe["tests_sha256"], _DENIED), _DENIED
    )
    if not tests.strip() or tests in candidate.head.contents.values():
        raise Refusal(_DENIED)
    return _Recipe(recipe_pin, recipe, tests)


def _compiled(cache: Path, source: Path) -> str:
    # -B suppresses imported caches. py_compile must still produce exactly this module.
    name = Path(importlib.util.cache_from_source(source.name, optimization="")).name
    expected = cache / source.parent.relative_to("/") / name
    if retained_regular_files(cache) != (expected,):
        raise ValueError("missing build output")
    data = read_stable_regular_bytes(expected, label="bytecode", max_bytes=4 * 1024 * 1024)
    if len(data) <= 16 or not data.startswith(importlib.util.MAGIC_NUMBER):
        raise ValueError("invalid build output")
    return digest_bytes(data)


def _observations(output: str, challenge: str, source_sha256: str) -> dict[str, Any]:
    """Validate an independently run check's receipt, including JSON bool vs integer."""
    observed = document(output.encode())
    required = dict(
        schema="factory-refactor-behavior/1",
        challenge=challenge,
        source_sha256=source_sha256,
        status="passed",
        truthy=dict(result=True, calls=1, truth_conversions=1),
        falsy=dict(result=False, calls=1, truth_conversions=1),
        exception=dict(propagated=True, calls=1),
    )
    if not verify_digest(observed, digest_obj(required)):
        raise ValueError("missing or inconclusive behavior")
    return observed


def run_checks(
    sandbox: ScratchPython,
    root: Path,
    candidate: Candidate,
    recipe: _Recipe,
    stage: str,
    receipt: dict[str, Any],
) -> None:
    """No project launchers, environment, discovery, shell, or evaluator-supplied commands."""
    directory = root / stage
    directory.mkdir(mode=0o700)
    cache = directory / "cache"
    cache.mkdir(mode=0o700)
    source = root / "source" / candidate.patch["path"]
    tests = root / "behavior.py"
    expected = candidate.patch["source_sha256" if stage == "baseline" else "result_sha256"]
    challenge = secrets.token_hex(32)
    substitutions = dict(source=source, cache=cache, tests=tests, challenge=challenge)
    for check in ("build", "behavior"):
        python, identity = toolchain(candidate.repo)
        if python != sandbox.python or identity != candidate.plan["toolchain"]:
            raise Refusal("isolation-unavailable")
        if (
            digest_bytes(read_stable_regular_bytes(source, label="source", max_bytes=131072))
            != expected
            or read_stable_regular_bytes(tests, label="behavior", max_bytes=131072) != recipe.tests
        ):
            raise Refusal("source-mismatch")
        vector = recipe.document[check]
        command = (str(python), *(arg.format_map(substitutions) for arg in vector[1:]))
        building = check == "build"
        result = sandbox.dispatch(
            command,
            directory,
            (source,) if building else (source, tests),
            (cache,) if building else (),
        )
        if not isinstance(result, RunnerProcessResult):
            raise Refusal("verification-unknown")
        row = dict(
            status="unknown",
            source_sha256=expected,
            vector_digest=digest_obj(vector),
            termination=result.termination_reason,
            returncode=result.returncode,
            stdout_sha256=digest_bytes(result.stdout.encode()),
            stderr_sha256=digest_bytes(result.stderr.encode()),
        )
        receipt[check] = row
        if (
            result.command != command
            or result.termination_reason != COMPLETED
            or result.returncode != 0
            or result.stderr
            or result.process_peak != 1
            or len(result.stdout.encode()) > LIMITS.max_output_bytes
        ):
            row["status"] = "failed"
            raise Refusal(stage + "-failed")
        try:
            if building:
                if result.stdout:
                    raise ValueError("unexpected build output")
                row["bytecode_sha256"] = _compiled(cache, source)
            else:
                row["observations"] = _observations(result.stdout, challenge, expected)
        except (OSError, ValueError, RecursionError) as exc:
            raise Refusal("verification-unknown") from exc
        row["status"] = "passed"
