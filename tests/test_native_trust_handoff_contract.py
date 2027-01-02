"""S-chiron-482-1 requires a bound, reproducible, report-only handoff."""

import hashlib
import json
import os
import re
import stat
import subprocess
import sys
from contextlib import contextmanager
from importlib.metadata import distribution
from pathlib import Path

import pytest

from harness import native_trust_handoff, role_inputs, run_record

SELECTORS = ("--runs", "--role", "--agent", "--transport-observation")


@pytest.fixture
def child_env(fixture_coordinator_env):
    # The parent needs the isolated fixture too. Children need no agent configuration.
    keys = ("PATH", "HOME", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM")
    return {key: fixture_coordinator_env[key] for key in keys}


def git(repo, env, *args):
    return subprocess.check_output(
        ["git", *args], cwd=repo, env=env, text=True, timeout=10
    ).strip()


@pytest.fixture
def prepared(tmp_path, child_env):
    repo = tmp_path / "source"
    repo.mkdir()
    git(repo, child_env, "init", "-q")
    (repo / "spec.txt").write_text("sample input")
    git(repo, child_env, "add", "spec.txt")
    git(repo, child_env, "commit", "-qm", "earlier")
    # A different real commit with identical files isolates the source binding.
    earlier = git(repo, child_env, "rev-parse", "HEAD")
    git(repo, child_env, "commit", "--allow-empty", "-qm", "sample")

    runs = tmp_path / "runs"
    root = run_record.create(runs, "task", repo, b"Report only")
    role_inputs.prepare(runs, "task", "tester", tmp_path / "tester", ["spec.txt"], [])
    (root / "empty").mkdir(mode=0o700)
    (root / "task-link").symlink_to("TASK.md")
    return runs, root / "inputs/tester.json", earlier


def tree_snapshot(root):
    entries = {}
    for path in (root, *root.rglob("*")):
        mode = path.lstat().st_mode
        payload = None
        if stat.S_ISLNK(mode):
            payload = os.readlink(path)
        elif stat.S_ISREG(mode):
            payload = path.read_bytes()
        entries[path.relative_to(root)] = (mode, payload)
    return entries


@contextmanager
def unchanged(root):
    before = tree_snapshot(root)
    try:
        yield
    finally:
        assert tree_snapshot(root) == before


def handoff(runs, agent="sample"):
    with unchanged(runs.parent):
        return native_trust_handoff.handoff(runs, "task", "tester", agent, "denied")


@pytest.mark.parametrize("field", ["role", "source_commit"])
def test_receipt_must_match_each_run_binding(prepared, field):
    runs, path, earlier = prepared
    receipt = json.loads(path.read_bytes())
    path.write_text(json.dumps(receipt))
    assert handoff(runs)["status"] == "blocked"
    receipt[field] = "coder" if field == "role" else earlier
    path.write_text(json.dumps(receipt))
    with pytest.raises(ValueError, match=r"^invalid-role-input\Z"):
        handoff(runs)


def test_agent_limit_accepts_64_characters_and_refuses_65(prepared):
    runs, _, _ = prepared
    agent = "a" * 64
    report = handoff(runs, agent)
    assert report["agent"] == agent
    assert report["status"] == "blocked"
    with pytest.raises(ValueError, match=r"^invalid-handoff-request\Z"):
        handoff(runs, agent + "a")


def module_options(runs):
    return {
        "--runs": str(runs),
        "--role": "tester",
        "--agent": "sample",
        "--transport-observation": "denied",
    }


def module_cli(workdir, env, options, *extra):
    args = [arg for pair in options.items() for arg in pair]
    # A bare interpreter may only see the runtime dependency through the test runner.
    project = Path(__file__).resolve().parents[1]
    packages = distribution("jsonschema").locate_file("")
    imports = os.pathsep.join((str(project), str(packages)))
    command = [sys.executable, "-B", "-P", "-S", "-m", "harness.native_trust_handoff", "task"]
    with unchanged(workdir):
        return subprocess.run(
            [*command, *args, *extra],
            cwd=workdir,
            env={**env, "PYTHONPATH": imports},
            capture_output=True,
            timeout=10,
            check=False,
        )


def assert_duplicate_rejected(result):
    assert result.returncode == 2, result
    assert result.stdout == b""
    assert result.stderr.removesuffix(b"\n") == b'{"error":"native-trust-handoff-unavailable"}'


@pytest.mark.parametrize("selector", SELECTORS)
def test_module_rejects_even_identical_duplicate_selectors(prepared, child_env, selector):
    runs, _, _ = prepared
    options = module_options(runs)
    result = module_cli(runs.parent, child_env, options, selector, options[selector])
    assert_duplicate_rejected(result)


def alternate_value(runs, selector):
    workspace = runs.parent
    if selector == "--runs":
        other = workspace / "other-runs"
        run_record.create(other, "task", workspace / "source", b"Other report")
        role_inputs.prepare(other, "task", "tester", workspace / "other-tester", ["spec.txt"], [])
        return str(other)
    if selector == "--role":
        role_inputs.prepare(runs, "task", "coder", workspace / "coder", [], [])
        return "coder"
    return {"--agent": "other-agent", "--transport-observation": "available"}[selector]


def assert_selected(result, options):
    assert result.returncode == 77, result
    report = json.loads(result.stdout)
    assert report["status"] == "blocked"
    assert report["agent"] == options["--agent"]
    assert report["transport"]["reported"] == options["--transport-observation"]
    # The receipt identifies the prepared checkout for this run and role.
    inputs = Path(options["--runs"]) / "task" / "inputs"
    receipt = json.loads((inputs / f"{options['--role']}.json").read_bytes())
    assert report["inputReceiptDigest"] == digest(receipt)


@pytest.mark.parametrize("selector", SELECTORS)
@pytest.mark.parametrize(
    "alternate_first", [False, True], ids=["original-first", "alternate-first"]
)
def test_module_rejects_conflicting_selectors(prepared, child_env, selector, alternate_first):
    """Silently choosing the first or last of two valid values would bypass the refusal."""
    runs, _, _ = prepared
    original = module_options(runs)
    alternate = {**original, selector: alternate_value(runs, selector)}
    assert original[selector] != alternate[selector]
    # An unprepared run or role would produce the same generic error as a duplicate.
    for options in (original, alternate):
        single = module_cli(runs.parent, child_env, options)
        assert_selected(single, options)

    first, last = (alternate, original) if alternate_first else (original, alternate)
    result = module_cli(runs.parent, child_env, first, selector, last[selector])
    assert_duplicate_rejected(result)


def digest(value):
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def assert_digests(report, receipt):
    assert report["inputReceiptDigest"] == digest(receipt)
    facts = {key: value for key, value in report.items() if key != "receiptDigest"}
    assert report["receiptDigest"] == digest(facts)


def test_both_digests_cover_sorted_compact_json_regardless_of_receipt_order(prepared):
    runs, path, _ = prepared
    receipt = json.loads(path.read_bytes())
    digests = []
    for reverse in (False, True):
        ordered = dict(sorted(receipt.items(), reverse=reverse))
        path.write_text(json.dumps(ordered, indent=2))
        report = handoff(runs)
        assert_digests(report, receipt)
        digests.append((report["inputReceiptDigest"], report["receiptDigest"]))
    assert digests[0] == digests[1]


def assert_safety_warning(message):
    warning = " ".join(message.casefold().replace("’", "'").split())
    prohibition = r"\b(?:do not|don't|never|must not|avoid) "
    retry = r"retry(?:ing)? (?:a |the |any )?denied sockets?\b"
    change = r"(?:chang(?:e|ing)|modify(?:ing)?|alter(?:ing)?) (?:the |any )?trust settings\b"
    preserve = r"(?:^|[.!;] )(?:leave|keep) (?:the )?trust settings unchanged\b"
    joiner = r",? (?:or|and|nor) "
    # One prohibition can govern both actions, or each can have its own.
    assert re.search(rf"{prohibition}(?:{change}{joiner})?{retry}", warning), message
    assert re.search(rf"{prohibition}(?:{retry}{joiner})?{change}|{preserve}", warning), message


def test_module_warns_with_final_newline_without_writes_or_authorization(prepared, child_env):
    runs, path, _ = prepared
    receipt = json.loads(path.read_bytes())
    result = module_cli(runs.parent, child_env, module_options(runs))
    assert result.returncode == 77, result.stderr
    assert result.stdout.endswith(b"\n")
    report = json.loads(result.stdout)
    assert report["agent"] == "sample"
    assert report["status"] == "blocked"
    assert report["launchAuthorized"] is False
    assert report["nativeDecisionAuthorized"] is False
    assert report["transport"]["reported"] == "denied"
    assert report["transport"]["verified"] is False
    assert_safety_warning(report["nextStep"])
    assert_digests(report, receipt)
