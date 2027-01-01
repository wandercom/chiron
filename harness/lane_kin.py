"""Bring the Coder's and the Tester's changes to the repository's ``.kin`` together.

Each author starts from the ``.kin`` its checkout holds and changes it in its own copy
(``role_inputs.py``, ``lane_kindex.py``). Neither sees the other's while they work. Once the
Validator brings their work together, this does the same for what they recorded, against the
commit both started from.

Kindex's knowledge export is a set of records that are only ever added, so nothing in it can
conflict: every record either author added is kept, and one that an author removed is gone. The
index and the code map go through Kindex's own merge. Any other file is taken from the author who
changed it; where both changed it differently it is named, nothing is written, and the choice is
the Validator's. A live graph (``.kin/local``) and the signed events are never read from a lane.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any

# Direct invocations use the Factory package beside this script.
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from factory_runtime.host_git import run_host_git, run_host_git_bounded  # noqa: E402

record = (importlib.import_module("harness.run_record") if __package__
          else importlib.import_module("run_record"))

AUTHORS = ("coder", "tester")
KIN = PurePosixPath(".kin")
#: Never taken from a lane: a live graph, and events that only Kinbase signs.
RUNTIME = (KIN / "local", KIN / "events")
EXPORTS = (".kin/knowledge.jsonl", ".kin/knowledge.json")
GENERATED = (".kin/index.json", ".kin/code-map.json")
MAX_FILE = 64 * 1024 * 1024
MAX_FILES = 10_000

Files = dict[str, bytes]


def _shared(name: str) -> bool:
    path = PurePosixPath(name)
    return KIN in path.parents and not any(
        path == item or item in path.parents for item in RUNTIME)


def _base(repository: Path, commit: str) -> Files:
    """The ``.kin`` both authors started from, as the pinned commit holds it."""
    listing = run_host_git(repository, ["ls-tree", "-rz", commit, "--", ".kin"])
    found: Files = {}
    for entry in filter(None, listing.split(b"\0")):
        meta, name = entry.split(b"\t", 1)
        mode, _, digest = meta.decode().split()
        path = os.fsdecode(name)
        if mode in ("100644", "100755") and _shared(path):
            found[path] = run_host_git_bounded(repository, ["cat-file", "blob", digest],
                                               max_bytes=MAX_FILE)
    return found


def _lane(repository: Path) -> Files:
    """One author's ``.kin`` as it stands. What a lane wrote is data: no link is followed."""
    found: Files = {}
    root = repository / ".kin"
    if root.is_symlink():
        raise ValueError(f"{root} is a link")
    for base, folders, names in os.walk(root, followlinks=False):
        here = Path(base)
        folders[:] = [name for name in folders if not (here / name).is_symlink()
                      and _shared((here / name).relative_to(repository).as_posix())]
        for name in names:
            path = here / name
            relative = path.relative_to(repository).as_posix()
            if not _shared(relative) or not stat.S_ISREG(path.lstat().st_mode):
                continue
            if len(found) == MAX_FILES:
                raise ValueError(f"{root} holds more than {MAX_FILES} files")
            with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
                found[relative] = stream.read(MAX_FILE + 1)
            if len(found[relative]) > MAX_FILE:
                raise ValueError(f"{path} is larger than {MAX_FILE} bytes")
    return found


def _encoded(value: Any) -> str:
    """A record as Kindex writes it, which is also what its digest is taken of."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _records(name: str, raw: bytes | None) -> dict[str, dict[str, Any]]:
    if raw is None:
        return {}
    text = raw.decode("utf-8")
    rows = ([json.loads(line) for line in text.splitlines() if line.strip()]
            if name.endswith(".jsonl") else list(json.loads(text)["records"].values()))
    if not all(isinstance(row, dict) and isinstance(row.get("id"), str) for row in rows):
        raise ValueError("a record has no id")
    return {hashlib.sha256(_encoded(row).encode()).hexdigest(): row for row in rows}


def _knowledge(name: str, base: bytes | None, sides: list[bytes | None]
               ) -> tuple[bytes, list[int]]:
    """Every record an author added, without those one removed; and how many each added."""
    start = _records(name, base)
    ends = [_records(name, side) for side in sides]
    kept = {digest: row for digest, row in start.items() if all(digest in end for end in ends)}
    for end in ends:
        kept.update({digest: row for digest, row in end.items() if digest not in start})
    added = [len(end.keys() - start.keys()) for end in ends]
    if name.endswith(".jsonl"):
        ordered = sorted(kept.items(), key=lambda item: (item[1]["id"], item[0]))
        return "".join(_encoded(row) + "\n" for _, row in ordered).encode(), added
    envelope = json.loads((base or next(filter(None, sides))).decode("utf-8"))
    return (json.dumps({**envelope, "records": kept}, indent=2, sort_keys=True,
                       ensure_ascii=False) + "\n").encode(), added


def _generated(name: str, base: bytes | None, sides: list[bytes | None]) -> bytes | None:
    """Kindex's own merge of its index or code map; None where it declines or is missing."""
    lite = os.environ.get("FACTORY_KINDEX_LITE_BIN") or shutil.which("kindex-lite")
    kin = Path(lite).resolve().parent / "kin" if lite else None
    if kin is None or not os.access(kin, os.X_OK):
        return None
    with tempfile.TemporaryDirectory(prefix="factory-kin-") as temporary:
        files = [Path(temporary) / part for part in ("base", "ours", "theirs")]
        for path, content in zip(files, (base, *sides), strict=True):
            path.write_bytes(content or b"")
        done = subprocess.run([kin, "merge-kin", *files, name], capture_output=True, timeout=120,
                              cwd=temporary, env={"HOME": temporary, "PATH": "/usr/bin:/bin"})
        return files[1].read_bytes() if done.returncode == 0 else None


def combine(base: Files, coder: Files, tester: Files) -> tuple[Files, list[str], dict[str, int]]:
    """The ``.kin`` with both authors' changes, the files nobody can settle but the Validator,
    and how many pieces of knowledge each author added."""
    merged: Files = {}
    conflicts = []
    added = dict.fromkeys(AUTHORS, 0)
    for name in sorted({*base, *coder, *tester}):
        before, sides = base.get(name), [coder.get(name), tester.get(name)]
        result: bytes | None
        if name in EXPORTS and any(side != before for side in sides):
            try:
                result, counts = _knowledge(name, before, sides)
            except (ValueError, KeyError, TypeError, AttributeError) as error:
                conflicts.append(f"{name}: {error}")
                continue
            added = {role: added[role] + count for role, count in zip(AUTHORS, counts, strict=True)}
            if not result.strip() and None in sides:
                result = None
        elif sides[0] == sides[1] or sides[1] == before:
            result = sides[0]
        elif sides[0] == before:
            result = sides[1]
        else:
            result = (_generated(name, before, sides)
                      if name in GENERATED and None not in sides else None)
            if result is None:
                conflicts.append(f"{name}: both authors changed it")
                continue
        if result is not None:
            merged[name] = result
    return merged, conflicts, added


def _write(candidate: Path, base: Files, merged: Files) -> list[str]:
    """Put the result into the candidate's ``.kin``; the changed files, for the commit."""
    changed = []
    for name in sorted({*base, *merged}):
        target = candidate / name
        for folder in [target, *target.parents]:
            if folder == candidate:
                break
            if folder.is_symlink():
                raise ValueError(f"{folder} is a link")
        now = target.read_bytes() if target.is_file() else None
        if now == merged.get(name):
            continue
        if now not in (None, base.get(name)):
            raise ValueError(f"{target} already differs from the commit both authors started from")
        changed.append(name)
    for name in changed:
        target = candidate / name
        if name in merged:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(merged[name])
        else:
            target.unlink()
    return changed


def run(runs: Path, name: str, candidate: Path | None) -> dict[str, Any]:
    root, task = record.load(runs, name)
    base = _base(Path(task["repository"]), task["resolved_commit"])
    lanes = [_lane(Path(record.read_json(root / "inputs" / f"{role}.json")["repository"]))
             for role in AUTHORS]
    merged, conflicts, added = combine(base, *lanes)
    result: dict[str, Any] = {
        "added": added, "conflicts": conflicts,
        "changed": sorted(name for name in {*base, *merged} if base.get(name) != merged.get(name)
                          and not any(item.startswith(f"{name}: ") for item in conflicts))}
    if candidate is not None and not conflicts:
        result["written"] = _write(candidate.resolve(strict=True), base, merged)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=["combine"])
    parser.add_argument("--runs", type=Path, required=True)
    parser.add_argument("--run", required=True)
    parser.add_argument("--into", type=Path, help="the candidate's checkout to write the result to")
    arguments = parser.parse_args(argv)
    try:
        result = run(arguments.runs, arguments.run, arguments.into)
    except (OSError, ValueError, KeyError) as error:
        print(f"lane-kin: {error}", file=sys.stderr)
        return 70
    print(json.dumps(result, indent=2))
    return 65 if result["conflicts"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
