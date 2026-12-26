"""Disposable Git fixtures and independent oracles for arch-scan tests.

Expected identities, blob/tree/commit ids, policy pins and specifier spans are
computed from the bytes the test wrote and from Git plumbing, never from a
scanner run.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]

GIT_AUTHOR_NAME = "Arch Scan Tester"
GIT_AUTHOR_EMAIL = "tester@example.invalid"
GIT_DATE = "2020-01-02T03:04:05+00:00"

RULE_ID = "ui-must-not-reach-db"
DEFAULT_FROM = ["src/ui/"]
DEFAULT_TO = ["src/db/"]
DEFAULT_TO_PACKAGES = ["pg"]

COVERAGE_SIGNALS = (
    "forbidden_dependency",
    "dead_code",
    "redundancy",
    "design_drift",
    "bloat",
    "slop",
    "replicated_authority",
    "fake_state_test_signals",
)

NOT_IMPLEMENTED_SIGNALS = COVERAGE_SIGNALS[1:]


def git_env(home: Path) -> dict[str, str]:
    """Isolated Git environment: no ambient config, fixed identity and dates."""
    return {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "LANG": "C",
        "LC_ALL": "C",
        "GIT_CONFIG_GLOBAL": str(home / "gitconfig-global-absent"),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_SYSTEM": str(home / "gitconfig-system-absent"),
        "GIT_AUTHOR_NAME": GIT_AUTHOR_NAME,
        "GIT_AUTHOR_EMAIL": GIT_AUTHOR_EMAIL,
        "GIT_COMMITTER_NAME": GIT_AUTHOR_NAME,
        "GIT_COMMITTER_EMAIL": GIT_AUTHOR_EMAIL,
        "GIT_AUTHOR_DATE": GIT_DATE,
        "GIT_COMMITTER_DATE": GIT_DATE,
        "GIT_TERMINAL_PROMPT": "0",
    }


def scanner_env(home: Path) -> dict[str, str]:
    """Minimal subprocess environment for the scanner command."""
    env = git_env(home)
    env["PYTHONNOUSERSITE"] = "1"
    return env


def run_git(
    repo: Path,
    args: Sequence[str],
    *,
    home: Path,
    check: bool = True,
    input_bytes: bytes | None = None,
) -> subprocess.CompletedProcess[bytes]:
    cmd = [
        "git",
        "-c",
        "commit.gpgsign=false",
        "-c",
        "init.defaultBranch=main",
        "-c",
        "core.hooksPath=/dev/null",
        *args,
    ]
    return subprocess.run(
        cmd,
        cwd=repo,
        env=git_env(home),
        input=input_bytes,
        capture_output=True,
        check=check,
    )


def git_text(repo: Path, args: Sequence[str], *, home: Path) -> str:
    return run_git(repo, args, home=home).stdout.decode("utf-8").strip()


def init_repo(repo: Path, *, home: Path, bare: bool = False) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    args = ["init", "--bare"] if bare else ["init"]
    run_git(repo, args, home=home)
    if not bare:
        run_git(repo, ["config", "commit.gpgsign", "false"], home=home)


def write_files(repo: Path, files: Mapping[str, bytes | str]) -> None:
    for rel, content in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        data = content.encode("utf-8") if isinstance(content, str) else content
        path.write_bytes(data)


def delete_paths(repo: Path, paths: Sequence[str]) -> None:
    for rel in paths:
        target = repo / rel
        if target.is_file() or target.is_symlink():
            target.unlink()


def commit_all(repo: Path, message: str, *, home: Path) -> str:
    run_git(repo, ["add", "-A"], home=home)
    run_git(repo, ["commit", "--allow-empty", "-m", message], home=home)
    return git_text(repo, ["rev-parse", "HEAD"], home=home)


def commit_id(repo: Path, rev: str, *, home: Path) -> str:
    return git_text(repo, ["rev-parse", rev], home=home)


def tree_id(repo: Path, commit: str, *, home: Path) -> str:
    return git_text(repo, ["rev-parse", f"{commit}^{{tree}}"], home=home)


def blob_id(repo: Path, commit: str, path: str, *, home: Path) -> str:
    return git_text(repo, ["rev-parse", f"{commit}:{path}"], home=home)


def hash_object(repo: Path, data: bytes, *, home: Path) -> str:
    proc = run_git(repo, ["hash-object", "--stdin"], home=home, input_bytes=data)
    return proc.stdout.decode("utf-8").strip()


def merge_base(repo: Path, base: str, head: str, *, home: Path) -> str:
    return git_text(repo, ["merge-base", base, head], home=home)


def checkout(repo: Path, rev: str, *, home: Path) -> None:
    run_git(repo, ["checkout", "-q", rev], home=home)


def create_branch(repo: Path, name: str, start: str, *, home: Path) -> None:
    run_git(repo, ["checkout", "-q", "-b", name, start], home=home)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def default_policy_obj(
    *,
    revision: str = "rev-1",
    rules: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    if rules is None:
        rules = [
            {
                "id": RULE_ID,
                "kind": "forbidden-dependency",
                "from": list(DEFAULT_FROM),
                "to": list(DEFAULT_TO),
                "to_packages": list(DEFAULT_TO_PACKAGES),
            }
        ]
    return {
        "schema": "factory-arch-policy/1",
        "revision": revision,
        "rules": list(rules),
    }


def write_policy(path: Path, policy: Mapping[str, Any] | bytes) -> tuple[Path, str]:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(policy, bytes):
        data = policy
    else:
        data = (json.dumps(policy, indent=2, sort_keys=True) + "\n").encode("utf-8")
    path.write_bytes(data)
    return path, sha256_bytes(data)


def specifier_span(blob: bytes, specifier: str, *, occurrence: int = 0) -> dict[str, int]:
    """Locate the quoted specifier in blob bytes. occurrence is 0-based."""
    quoted_forms = (
        f'"{specifier}"'.encode(),
        f"'{specifier}'".encode(),
    )
    found: list[tuple[int, bytes]] = []
    for quoted in quoted_forms:
        start = 0
        while True:
            idx = blob.find(quoted, start)
            if idx < 0:
                break
            found.append((idx, quoted))
            start = idx + 1
    found.sort(key=lambda item: item[0])
    if occurrence >= len(found):
        raise AssertionError(
            f"specifier {specifier!r} occurrence {occurrence} not in fixture bytes"
        )
    start_byte, quoted = found[occurrence]
    end_byte = start_byte + len(quoted)
    line = blob[:start_byte].count(b"\n") + 1
    line_start = blob.rfind(b"\n", 0, start_byte) + 1
    column = start_byte - line_start + 1
    if blob[start_byte:end_byte] != quoted:
        raise AssertionError("span does not cover the quoted specifier")
    return {
        "start_byte": start_byte,
        "end_byte": end_byte,
        "line": line,
        "column": column,
    }


def identity(
    *,
    source_path: str,
    target: str,
    edge_kind: str,
    rule_id: str = RULE_ID,
) -> dict[str, str]:
    return {
        "rule_id": rule_id,
        "source_path": source_path,
        "target": target,
        "edge_kind": edge_kind,
    }


def occurrence(
    *,
    commit: str,
    tree: str,
    blob: str,
    span: Mapping[str, int],
    specifier: str,
) -> dict[str, Any]:
    return {
        "commit": commit,
        "tree": tree,
        "blob": blob,
        "span": dict(span),
        "specifier": specifier,
    }


def run_scan(
    *,
    repo: Path,
    base: str,
    head: str,
    policy: Path,
    policy_sha256: str,
    home: Path,
    base_policy: Path | None = None,
    base_policy_sha256: str | None = None,
    extra_args: Sequence[str] | None = None,
) -> subprocess.CompletedProcess[str]:
    cmd = [
        sys.executable,
        "-m",
        "factory_runtime.cli",
        "arch-scan",
        "--repo",
        str(repo),
        "--base",
        base,
        "--head",
        head,
        "--policy",
        str(policy),
        "--policy-sha256",
        policy_sha256,
    ]
    if base_policy is not None or base_policy_sha256 is not None:
        if base_policy is None or base_policy_sha256 is None:
            raise AssertionError("base policy path and pin must be passed together")
        cmd.extend(
            [
                "--base-policy",
                str(base_policy),
                "--base-policy-sha256",
                base_policy_sha256,
            ]
        )
    if extra_args:
        cmd.extend(extra_args)
    return subprocess.run(
        cmd,
        cwd=REPO_ROOT,
        env=scanner_env(home),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def parse_report(proc: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    if proc.returncode != 0:
        raise AssertionError(
            f"expected exit 0, got {proc.returncode}; stderr={proc.stderr!r}"
        )
    text = proc.stdout
    if not text.strip():
        raise AssertionError("expected one JSON document on stdout")
    decoder = json.JSONDecoder()
    obj, end = decoder.raw_decode(text.lstrip())
    trailing = text.lstrip()[end:].strip()
    if trailing:
        raise AssertionError("stdout contained more than one JSON document")
    if not isinstance(obj, dict):
        raise AssertionError("report JSON must be an object")
    return obj


def assert_refusal(proc: subprocess.CompletedProcess[str], kind: str) -> None:
    assert proc.returncode == 2, (
        f"refusal {kind} must exit 2, got {proc.returncode}; "
        f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
    )
    assert proc.stdout == "", f"refusal {kind} must print empty stdout, got {proc.stdout!r}"
    token = f"arch-scan: {kind}:"
    assert token in proc.stderr, f"stderr must contain {token!r}, got {proc.stderr!r}"


def findings_by_identity(snapshot: Mapping[str, Any]) -> dict[tuple[str, str, str, str], Any]:
    out: dict[tuple[str, str, str, str], Any] = {}
    for finding in snapshot["findings"]:
        ident = finding["identity"]
        key = (
            ident["rule_id"],
            ident["source_path"],
            ident["target"],
            ident["edge_kind"],
        )
        out[key] = finding
    return out


def differential_by_identity(
    report: Mapping[str, Any],
) -> dict[tuple[str, str, str, str], Any]:
    out: dict[tuple[str, str, str, str], Any] = {}
    for entry in report["differential"]:
        ident = entry["identity"]
        key = (
            ident["rule_id"],
            ident["source_path"],
            ident["target"],
            ident["edge_kind"],
        )
        out[key] = entry
    return out


def identity_key(ident: Mapping[str, str]) -> tuple[str, str, str, str]:
    return (ident["rule_id"], ident["source_path"], ident["target"], ident["edge_kind"])


def assert_sorted_findings(findings: Sequence[Mapping[str, Any]]) -> None:
    keys = [
        (
            f["identity"]["rule_id"],
            f["identity"]["source_path"],
            f["identity"]["target"],
            f["identity"]["edge_kind"],
        )
        for f in findings
    ]
    assert keys == sorted(keys)
    for finding in findings:
        starts = [occ["span"]["start_byte"] for occ in finding["occurrences"]]
        assert starts == sorted(starts)


def assert_summary_counts(report: Mapping[str, Any]) -> None:
    counts = {
        "new": 0,
        "worsened": 0,
        "inherited": 0,
        "resolved": 0,
        "coverage_lost": 0,
        "rename_ambiguous": 0,
        "policy_introduced": 0,
        "policy_retired": 0,
    }
    for entry in report["differential"]:
        status = entry["status"]
        assert status in counts, f"unknown differential status {status!r}"
        counts[status] += 1
    assert report["summary"] == counts


def assert_coverage_map(report: Mapping[str, Any]) -> None:
    entries = report["coverage_map"]
    by_signal = {entry["signal"]: entry for entry in entries}
    assert set(by_signal) == set(COVERAGE_SIGNALS)
    implemented = by_signal["forbidden_dependency"]
    assert implemented["status"] == "implemented"
    evidence = implemented["evidence"]
    assert evidence["verified_live_readback"] == "unavailable"
    for signal in NOT_IMPLEMENTED_SIGNALS:
        entry = by_signal[signal]
        assert entry["status"] == "not_implemented"
        ev = entry["evidence"]
        assert ev["verified_live_readback"] == "unavailable"
        for key in ("static_inspection", "expected_behavior", "verified_live_readback"):
            assert ev[key] != "available"
            assert ev[key] in ("available", "partial", "unavailable")
    for entry in entries:
        ev = entry["evidence"]
        assert ev["verified_live_readback"] == "unavailable"
        for key in ("static_inspection", "expected_behavior", "verified_live_readback"):
            assert ev[key] in ("available", "partial", "unavailable")


def clone_bare(work: Path, bare: Path, *, home: Path) -> None:
    run_git(work, ["clone", "--bare", str(work), str(bare)], home=home)
