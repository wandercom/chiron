#!/usr/bin/env python3
"""Smoke the installed Factory distribution without importing the source checkout."""

from __future__ import annotations

import importlib.metadata
import importlib.util
import subprocess
import sys
from pathlib import Path

import jsonschema

import factory_core
from factory_runtime.schema import SCHEMA_NAMES, load_schema


def main() -> int:
    installed_version = importlib.metadata.version("factory-core")
    if factory_core.__version__ != installed_version:
        raise RuntimeError("installed package and runtime versions differ")

    for name in sorted(SCHEMA_NAMES):
        jsonschema.Draft202012Validator.check_schema(load_schema(name))
    if load_schema("runner-receipt-v2")["$id"] != "factory://schemas/runner-receipt/2":
        raise RuntimeError("historical runner-receipt/2 schema is not addressable")
    if load_schema("runner-receipt")["$id"] != "factory://schemas/runner-receipt/3":
        raise RuntimeError("current runner-receipt/3 schema is not addressable")

    # Resolve the same installed resource root used by the run entry point.
    # This checks the actual wheel layout without starting a native job.
    spec = importlib.util.find_spec("factory_runtime.cli")
    if spec is None or spec.origin is None:
        raise RuntimeError("installed factory CLI module is not addressable")
    root = Path(spec.origin).resolve().parents[1]
    required = (
        "harness/factory.sh", "harness/factory_python.sh", "harness/run_record.py",
        "harness/trusted_startup/sitecustomize.py",
        "prompts/validate.md", "prompts/orchestrate.md", "prompts/engineer.md",
        "prompts/test.md", "docs/SOFTWARE-FACTORY.md", "docs/standards/TESTING.md",
    )
    for relative in required:
        if not (root / relative).is_file():
            raise RuntimeError(f"installed native resource missing: {relative}")

    factory_cli = Path(sys.executable).with_name("factory")
    for help_args in (["--help"], ["run", "--help"]):
        completed = subprocess.run(
            [str(factory_cli), *help_args],
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
        if completed.returncode != 0 or "usage:" not in completed.stdout.lower():
            raise RuntimeError(f"installed factory help failed: {completed.stderr.strip()}")

    print(
        f"installed distribution verified: factory-core {installed_version}; "
        f"{len(SCHEMA_NAMES)} schemas"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
