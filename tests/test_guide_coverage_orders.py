"""U-chiron-3932-1 regression. Only required families can create coverage gaps.

With no evidence, each incomplete requirement explains one diagnostic. One
or more gaps produce a single hold. Zero gaps leave only a hypothesis.
"""

import json
import os
import random
import subprocess
import sys
from operator import itemgetter
from pathlib import Path

import pytest

from factory_runtime.pholus_spec import compile_spec

SEEDS = (0, 1, 2, 3, 4, 5, 6, 7, 8, 52)
FAMILIES = ("directive", "specification", "trace", "incident")
INCOMPLETE = (("partial", "coverage-partial"), ("unknown", "coverage-unknown"))


def _packet(required, coverage):
    return {
        "schema": "pholus-input/1",
        "manifest": {
            "scope": {
                "domain": "guide",
                "entity": "plate",
                "field": "caption",
                "operation": "compare",
                "jurisdiction": "folio",
                "qualifiers": {},
            },
            "owner": "catalog",
            "evaluation_at": "2031-06-01T00:00:00Z",
            "compiler_version": "pholus-p0/1",
            "vocabulary_version": "stay-date/1",
            "required_families": list(required),
            "coverage": dict(coverage),
        },
        "evidence": [],
        "authorities": [],
        "supersessions": [],
    }


def _assert_report(report, coverage, gaps):
    # An omitted requirement has unknown coverage but a distinct explanation.
    undeclared = {name: "unknown" for name, why in gaps.items() if why == "coverage-undeclared"}
    assert report["coverage"] == coverage | undeclared
    assert isinstance(report["diagnostics"], list)
    assert sorted(report["diagnostics"], key=itemgetter("subject")) == [
        {"reason": "coverage-incomplete", "subject": family, "detail": detail}
        for family, detail in sorted(gaps.items())
    ]
    assert report["hold_reasons"] == (["coverage-incomplete"] if gaps else [])
    assert report["disposition"] == ("held-unknown" if gaps else "hypothesis-only")


@pytest.mark.parametrize(("state", "detail"), INCOMPLETE)
def test_removing_last_requirement_clears_hold(state, detail):
    """A real gap must disappear without turning the shorthand key into a family."""
    for coverage in ({"prior": state}, {"kind": state}):
        before = compile_spec(_packet(["prior"], coverage))["scoped_report"]
        _assert_report(before, coverage, {"prior": detail})
        after = compile_spec(_packet([], coverage))["scoped_report"]
        _assert_report(after, coverage, {})


def _declarations(required):
    complete = dict.fromkeys(required, "complete")
    yield {"kind": "complete"}, {}
    yield complete, {}
    yield {**complete, "prior": "partial"}, {}
    if required:
        missing, *covered = required
        yield dict.fromkeys(covered, "complete"), {missing: "coverage-undeclared"}

    # Count gaps from the edited requirements before choosing either spelling.
    for state, detail in INCOMPLETE:
        gaps = dict.fromkeys(required, detail)
        yield dict.fromkeys(required, state), gaps
        yield {"kind": state}, gaps


def _check_orders(required, coverage, gaps):
    forward = compile_spec(_packet(required, coverage))["scoped_report"]
    reversed_packet = _packet(reversed(required), reversed(coverage.items()))
    reverse = compile_spec(reversed_packet)["scoped_report"]
    _assert_report(forward, coverage, gaps)
    _assert_report(reverse, coverage, gaps)
    assert forward["diagnostics"] == reverse["diagnostics"]


def test_mixed_gaps_keep_their_explanations():
    """Each explanation must stay with its family even when two look unknown."""
    coverage = {
        "trace": "unknown",
        "directive": "partial",
        "incident": "complete",
        "prior": "unknown",
    }
    gaps = {
        "directive": "coverage-partial",
        "trace": "coverage-unknown",
        "specification": "coverage-undeclared",
    }
    _check_orders(FAMILIES, coverage, gaps)


@pytest.mark.parametrize("seed", SEEDS)
def test_coverage_follows_required_family_edits(seed):
    """Omissions must hold, optional entries must not, and order cannot change the gaps."""
    rng = random.Random(seed)
    required = []
    for _ in range(50):
        family = rng.choice(FAMILIES)
        if family in required:
            required.remove(family)
        else:
            required.append(family)

        for coverage, gaps in _declarations(required):
            _check_orders(required, coverage, gaps)


def _compile_cli(tmp_path, source, raw):
    args = [sys.executable, "-B", "-P", "-m", "factory_runtime.cli", "pholus-spec", "compile"]
    fixture = tmp_path / "guide.json"
    if source == "fixture":
        fixture.write_bytes(raw)
        args.extend(["--fixture", str(fixture)])
    else:
        args.append("--stdin")
    result = subprocess.run(
        args,
        cwd=tmp_path,
        env={
            "PATH": os.defpath,
            "HOME": str(tmp_path),
            "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
        },
        input=raw if source == "stdin" else b"",
        capture_output=True,
        timeout=10,
    )
    if source == "fixture":
        assert list(tmp_path.iterdir()) == [fixture]
        assert fixture.read_bytes() == raw
    else:
        assert not list(tmp_path.iterdir())
    return result


@pytest.mark.parametrize("source", ["stdin", "fixture"])
@pytest.mark.parametrize(
    ("required", "coverage", "gaps"),
    [
        ([], {"kind": "partial"}, {}),
        ([], {"kind": "unknown"}, {}),
        (["trace"], {"kind": "partial"}, {"trace": "coverage-partial"}),
    ],
    ids=["empty-partial", "empty-unknown", "required-partial"],
)
def test_cli_writes_valid_reports_only_to_stdout(tmp_path, source, required, coverage, gaps):
    """A held report is still a successful compilation on either transport."""
    result = _compile_cli(tmp_path, source, json.dumps(_packet(required, coverage)).encode())
    assert result.returncode == 0, result.stderr
    assert result.stderr == b""
    _assert_report(json.loads(result.stdout)["scoped_report"], coverage, gaps)


@pytest.mark.parametrize("source", ["stdin", "fixture"])
def test_cli_rejects_kind_as_a_required_family(tmp_path, source):
    """Accepting the shorthand key as a requirement would hide an invalid packet."""
    packet = _packet(["kind"], {"kind": "partial"})
    result = _compile_cli(tmp_path, source, json.dumps(packet).encode())
    assert result.returncode == 2, result.stderr
    assert result.stderr == b""
    report = json.loads(result.stdout)["scoped_report"]
    assert report["disposition"] == "invalid-input"
    assert [issue["reason"] for issue in report["diagnostics"]] == ["invalid-input"]


@pytest.mark.parametrize("source", ["stdin", "fixture"])
def test_cli_rejects_malformed_fixture_without_a_report(tmp_path, source):
    """Malformed JSON must produce the fixture error on stderr and no report."""
    result = _compile_cli(tmp_path, source, b'{"manifest":')
    assert result.returncode == 2, result.stderr
    assert result.stdout == b""
    assert json.loads(result.stderr) == {"error": "invalid-pholus-fixture"}
