"""Author regression controls for the critical source and baseline invariants.

Do not relax this to permit unproved rewrites. A hidden ancestor or a module that parses
but cannot compile must never authorize a suggestion. Independent acceptance remains separate.
"""

import hashlib
import json
import os
import subprocess
from pathlib import Path

import pytest

from factory_runtime.cli import main


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("new-root", 1),
        ("new-leaf", 1),
        ("changed", 1),
        ("valid-head", 1),
        ("invalid-head", 0),
        ("invalid-base", 0),
        ("inherited", 0),
        ("symlink", 0),
        ("gitlink", 0),
        ("excluded-file", 0),
        ("directory-at-leaf", 0),
        ("unparseable", 0),
        ("missing-tree", None),
    ],
)
def test_suggestion_requires_baseline(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], case: str, expected: int | None
) -> None:
    def git(*args: str, data: str = "") -> str:
        return subprocess.check_output(
            ["git", "-C", str(tmp_path), *args],
            encoding="utf-8",
            input=data,
            stderr=subprocess.PIPE,
            env={
                "PATH": os.environ["PATH"],
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_AUTHOR_NAME": "Diagnostic",
                "GIT_AUTHOR_EMAIL": "local@example.invalid",
                "GIT_AUTHOR_DATE": "2000-01-01T00:00:00Z",
                "GIT_COMMITTER_NAME": "Diagnostic",
                "GIT_COMMITTER_EMAIL": "local@example.invalid",
                "GIT_COMMITTER_DATE": "2000-01-01T00:00:00Z",
            },
        ).strip()

    def tree(entry: str) -> str:
        return git("mktree", "--missing", data=entry + "\n")

    git("init", "--bare", "--quiet")
    # The matched lines have equal byte width. Only the compiler rejects top-level break.
    prefix = {"valid-head": "1 + 1\n", "invalid-head": "break\n", "invalid-base": "1 + 1\n"}
    source = (
        f"# café\n{prefix.get(case, '')}"
        "def guard(flag):\n    if flag:\n        return True\n    else:\n        return False\n"
    )
    blob = git("hash-object", "-w", "--stdin", data=source)
    child = tree(f"100644 blob {blob}\tguard.py")
    after = tree(f"040000 tree {child}\tshadow")
    old_text = {
        "unparseable": "def guard(:\n",
        "symlink": "elsewhere",
        "invalid-base": "break\ndef guard(flag): return flag\n",
    }
    old = git(
        "hash-object", "-w", "--stdin", data=old_text.get(case, "def guard(flag): return flag\n")
    )
    normal_tree = tree(f"100644 blob {old}\tguard.py")
    normal = f"040000 tree {normal_tree}\tshadow"
    sibling = tree(f"100644 blob {old}\tother.py")
    directory = tree(f"040000 tree {sibling}\tguard.py")
    before = {
        "new-root": f"100644 blob {old}\tshadowed",
        "new-leaf": f"040000 tree {sibling}\tshadow",
        "changed": normal,
        "valid-head": normal,
        "invalid-head": normal,
        "invalid-base": normal,
        "inherited": f"040000 tree {child}\tshadow",
        "symlink": f"120000 blob {old}\tshadow",
        "gitlink": f"160000 commit {'8' * len(blob)}\tshadow",
        "excluded-file": f"100644 blob {old}\tshadow",
        "directory-at-leaf": f"040000 tree {directory}\tshadow",
        "unparseable": normal,
        "missing-tree": f"040000 tree {'9' * len(blob)}\tshadow",
    }
    base = git("commit-tree", tree(before[case]), "-m", "base")
    head = git("commit-tree", after, "-p", base, "-m", "head")
    for root in ("shadow", "shadow/guard.py"):
        code = main(
            [
                "advisory-scan",
                "--repo",
                str(tmp_path),
                "--path",
                root,
                "--base",
                base,
                "--head",
                head,
            ]
        )
        out = capsys.readouterr().out
        if expected is None:
            assert code == 2 and not out
            continue
        assert code == 0
        report = json.loads(out)
        patches = report["patch_candidates"]
        assert len(patches) == expected, root
        if case in {"invalid-head", "invalid-base"}:
            side, oid = ("head", blob) if case == "invalid-head" else ("base", old)
            scope = report["snapshots"][side]["scope"]
            assert scope["status"] == "unknown" and scope["files_scanned"] == 0
            assert scope["unknowns"] == [
                {"path": "shadow/guard.py", "blob": oid, "reason": "python-compile"}
            ]
        if case == "valid-head":
            assert not report["snapshots"]["head"]["scope"]["unknowns"]
        if patches:
            assert patches[0]["head"] == head and patches[0]["blob"] == blob
            raw = source.encode()
            start = raw.index(b"    if")
            assert patches[0]["span"]["start_byte"] == start
            assert patches[0]["span"]["end_byte"] == len(raw)
            assert patches[0]["span_sha256"] == "sha256:" + hashlib.sha256(raw[start:]).hexdigest()
