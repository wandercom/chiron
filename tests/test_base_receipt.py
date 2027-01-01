"""A receipt binds the starting revision to the paths observed after the run."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from dataclasses import asdict, replace
from pathlib import Path

import pytest

WRITER = Path(__file__).resolve().parents[1] / "harness" / "receipt.sh"


def environment(root):
    return {
        "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}",
        "HOME": str(root.parent),
        "GIT_CONFIG_NOSYSTEM": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }


def git(root, *args):
    return subprocess.run(
        ["git", *args], cwd=root, env=environment(root), text=True,
        check=True, capture_output=True, timeout=15,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path, request):
    root = tmp_path / "work"
    root.mkdir()
    git(root, "init", "-q", "--object-format=" + getattr(request, "param", "sha1"))
    git(root, "config", "user.name", "fixture")
    git(root, "config", "user.email", "fixture@example.invalid")
    (root / ".gitignore").write_text(".factory/\n*.skip\n")
    (root / "sample").write_text("initial")
    git(root, "add", ".")
    git(root, "commit", "-qm", "initial")
    return root, git(root, "rev-parse", "HEAD")


def body_hash(row):
    fields = {key: value for key, value in row.items() if key != "hash"}
    payload = json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(payload).hexdigest()


def record(root, head, base, *command, code=0, output="", warning=False, cwd=None, extra=None):
    env = environment(root)
    if base is not None:
        env["HARNESS_BASE_SHA"] = base
    env.update(extra or {})
    directory = (cwd or root) / env.get("HARNESS_DIR", ".factory") / "receipts"
    chain = directory / "chain.jsonl"
    before = chain.read_bytes() if chain.exists() else b""
    result = subprocess.run(
        ["bash", str(WRITER), *command], cwd=cwd or root, env=env,
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == code, result.stderr
    if warning:
        assert result.stderr.strip()
    else:
        assert result.stderr == ""
    after = chain.read_bytes()
    assert after.startswith(before)
    [line] = after[len(before):].splitlines()
    row = json.loads(line)
    assert row["id"] and result.stdout == f"{row['id']} exit={code}\n"
    assert row["exit"] == code
    assert (directory / f"{row['id']}.log").read_bytes() == output.encode()
    assert row["hash"] == body_hash(row)
    if before:
        assert row["prev_hash"] == json.loads(before.splitlines()[-1])["hash"]
    assert row["git_head"] == head
    assert row["head_sha"] == head
    assert row["base_sha"] == (None if warning else base)
    return row


def known(row, *paths):
    assert row["changed_paths"] == sorted(paths)
    encoded = b"".join(path.encode() + b"\0" for path in sorted(paths))
    assert row["changed_paths_digest"] == hashlib.sha256(encoded).hexdigest()


def unknown(row):
    for field in ("changed_paths", "changed_paths_digest", "disturbed_surface_ids",
                  "surface_map_digest", "unmapped_paths"):
        assert row[field] is None


def test_starting_head_and_root_relative_post_command_paths(repo):
    root, base = repo
    (root / "added").touch()
    git(root, "add", "added")
    git(root, "commit", "-qm", "advance")
    head = git(root, "rev-parse", "HEAD")
    nested = root / "nested"
    nested.mkdir()
    (root / "outside").touch()
    command = 'git rm -q ../sample && git commit -qm remove && touch "$1" ignored.skip'
    row = record(root, head, base, "bash", "-c", command, "_", "two words",
                 cwd=nested, extra={"HARNESS_DIR": str(root.parent / "evidence")})
    assert git(root, "rev-parse", "HEAD") != head
    known(row, "added", "nested/two words", "outside", "sample")


@pytest.mark.parametrize("repo", ["sha256"], indirect=True)
def test_full_sha256_commit_and_staged_change(repo):
    root, base = repo
    assert len(base) == 64
    (root / "staged").touch()
    git(root, "add", "staged")
    known(record(root, base, base, "true"), "staged")


def test_builtin_cannot_rebind_base(repo):
    root, base = repo
    (root / "sample").write_text("next")
    git(root, "commit", "-qam", "next")
    head = git(root, "rev-parse", "HEAD")
    known(record(root, head, base, "export", f"HARNESS_BASE_SHA={head}"), "sample")


def test_replacement_does_not_hide_change(repo):
    root, base = repo
    (root / "sample").write_text("different")
    git(root, "commit", "-qam", "different")
    head = git(root, "rev-parse", "HEAD")
    git(root, "replace", base, head)
    known(record(root, head, base, "true"), "sample")


def test_retry_keeps_failure_evidence(repo):
    root, base = repo
    script = 'if test -f leftover; then rm leftover && echo recovered; else ' \
             'touch leftover; echo attempted; echo failed >&2; exit 23; fi'
    failure = record(root, base, base, "bash", "-c", script, code=23, output="attempted\nfailed\n")
    known(failure, "leftover")
    assert (root / "leftover").is_file()
    retry = record(root, base, base, "bash", "-c", script, output="recovered\n")
    known(retry)
    assert not (root / "leftover").exists()
    assert retry["id"] != failure["id"]
    assert retry["prev_hash"] == failure["hash"]
    log = root / ".factory" / "receipts" / f"{failure['id']}.log"
    assert log.read_bytes() == b"attempted\nfailed\n"


def test_path_boundaries_and_distinct_names(repo):
    root, base = repo
    (root / "a\nb").touch()
    known(record(root, base, base, "true"), "a\nb")
    (root / "a\nb").unlink()
    (root / "a").touch()
    (root / "b").touch()
    known(record(root, base, base, "true"), "a", "b")
    git(root, "rm", "--cached", "sample")
    (root / "sample").write_text("recreated")
    (root / "λ").touch()
    known(record(root, base, base, "true"), "a", "b", "sample", "λ")


def test_unborn_head_and_omitted_base(tmp_path):
    root = tmp_path / "empty"
    root.mkdir()
    git(root, "init", "-q")
    unknown(record(root, "none", None, "bash", "-c", "echo ran; exit 23",
                   code=23, output="ran\n"))


@pytest.mark.parametrize("kind", ["dangling", "tree", "replaced"])
def test_unavailable_starting_commit_stays_unknown_after_head_repair(repo, kind):
    """Neither a full ID, a replacement nor the repaired HEAD proves a starting commit."""
    root, commit = repo
    branch = git(root, "symbolic-ref", "HEAD")
    target = git(root, "rev-parse", "HEAD^{tree}") if kind == "tree" else "f" * len(commit)
    if kind == "replaced":
        git(root, "update-ref", f"refs/replace/{target}", commit)
        assert git(root, "cat-file", "-t", target) == "commit"
    # Git's normal checkout refuses to create a broken detached HEAD.
    (root / ".git" / "HEAD").write_text(target + "\n")
    assert git(root, "rev-parse", "HEAD") == target

    command = 'git symbolic-ref HEAD "$1" || exit 1; echo ran; echo failed >&2; exit 23'
    unknown(record(root, "none", None, "bash", "-c", command, "_", branch,
                   code=23, output="ran\nfailed\n"))
    assert git(root, "rev-parse", "HEAD") == commit


@pytest.mark.parametrize("kind", ["unset", "empty", "ref", "short", "upper", "missing", "tree"])
def test_unknown_base_keeps_head_and_exit(repo, kind):
    root, head = repo
    base = {"unset": None, "empty": "", "ref": "HEAD", "short": head[:12],
            "upper": head.upper(), "missing": "f" * 40,
            "tree": git(root, "rev-parse", "HEAD^{tree}")}[kind]
    (root / "untracked").touch()
    unknown(record(root, head, base, "bash", "-c", "echo ran; exit 7",
                   warning=base is not None, code=7, output="ran\n"))


@pytest.mark.parametrize("listing", ["diff", "ls-files"])
def test_failed_listing_discards_partial_evidence(repo, listing):
    root, base = repo
    (root / "sample").write_text("modified")
    (root / "new").touch()
    mapping = root.parent / "map.json"
    mapping.write_text(json.dumps({"*": "all"}))
    # Fail after emitting real results, so parsing stdout alone cannot pass.
    shim = root.parent / "git"
    shim.write_text(
        '#!/bin/sh\n"$REAL_GIT" "$@" || exit $?\n'
        'for arg do if [ "$arg" = "$FAIL_LIST" ]; then exit 9; fi; done\n'
    )
    shim.chmod(0o755)
    path = environment(root)["PATH"]
    extra = {"REAL_GIT": shutil.which("git", path=path), "FAIL_LIST": listing,
             "PATH": f"{shim.parent}{os.pathsep}{path}", "HARNESS_SURFACE_MAP": str(mapping)}
    unknown(record(root, base, base, "bash", "-c", "echo ran >&2; exit 19",
                   warning=True, code=19, output="ran\n", extra=extra))


def test_append_preserves_legacy_hash_and_digest(repo):
    root, base = repo
    directory = root / ".factory" / "receipts"
    directory.mkdir(parents=True)
    legacy = {
        "git_head": base, "prev_hash": "0" * 64, "id": "R-legacy", "exit": 0,
        "changed_paths": ["a", "b"], "changed_paths_digest": hashlib.sha256(b"a\nb").hexdigest(),
    }
    legacy["hash"] = body_hash(legacy)
    (directory / "chain.jsonl").write_text(json.dumps(legacy) + "\n")
    known(record(root, base, base, "true"))


def observations():
    from harness.base_receipt import BaseReceipt, freshness

    saved = dict(base="a" * 40, head="b" * 40, tested_tree="c" * 40,
                 command="check all", count=12, exit_code=0)
    current = BaseReceipt("a" * 40, "b" * 40, "c" * 40, "check all", 12, 0)
    return saved, current, freshness


@pytest.mark.parametrize("width,count,code", [(40, 12, 0), (64, 0, 17), (40, 0, -1)])
def test_equal_observations_include_failed_and_empty_runs(width, count, code):
    from harness.base_receipt import BaseReceipt, freshness

    current = BaseReceipt("1" * width, "2" * width, "3" * width, "check", count, code)
    assert freshness(asdict(current), current) == "fresh"


@pytest.mark.parametrize(("key", "value"), [
    ("base", "d" * 40), ("head", "d" * 40), ("tested_tree", "d" * 40),
    ("command", "check  all"), ("count", 13), ("exit_code", 1),
])
def test_each_fact_can_invalidate_evidence(key, value):
    saved, current, freshness = observations()
    assert freshness(saved, replace(current, **{key: value})) == "stale"
    assert freshness({**saved, key: value}, current) == "stale"


class Text(str):
    """A string with the same value is still outside the plain-string contract."""

    def __deepcopy__(self, memo):
        raise AssertionError("current observations must be inspected without copying")


class Number(int):
    pass


@pytest.mark.parametrize(("key", "value"), [
    (field, value)
    for field in ("base", "head", "tested_tree")
    for value in (None, "0" * 40, "A" * 40, "z" * 40, "a" * 39, "a" * 64,
                  "a" * 40 + "\n", Text("a" * 40))
] + [
    ("command", None), ("command", " \t\n"), ("command", Text("check all")),
    ("count", -1), ("count", True), ("count", 12.0), ("count", Number(12)),
    ("exit_code", False), ("exit_code", 0.0), ("exit_code", Number(0)),
    ("exit_code", None),
])
def test_invalid_fact_on_either_side_is_unknown(key, value):
    saved, current, freshness = observations()
    assert freshness({**saved, key: value}, current) == "unknown"
    assert freshness(saved, replace(current, **{key: value})) == "unknown"


@pytest.mark.parametrize(
    "missing", ["base", "head", "tested_tree", "command", "count", "exit_code"]
)
def test_missing_fact_takes_precedence_over_difference(missing):
    saved, current, freshness = observations()
    del saved[missing]
    assert freshness(saved, replace(current, count=5, exit_code=3)) == "unknown"


def test_exact_record_types_and_keys():
    from harness.base_receipt import BaseReceipt

    class Derived(BaseReceipt):
        pass

    class Mapping(dict):
        pass

    saved, current, freshness = observations()
    assert freshness(saved, Derived(**saved)) == "unknown"
    assert freshness(saved, saved) == "unknown"
    assert freshness(current, current) == "unknown"
    assert freshness(Mapping(saved), current) == "unknown"
    assert freshness(dict(saved, extra=True), current) == "unknown"
    assert freshness({Text(k): v for k, v in saved.items()}, current) == "unknown"
