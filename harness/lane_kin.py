"""Bring the Coder's and the Tester's changes to the repository's ``.kin`` together.

Each author starts from the ``.kin`` its checkout holds and changes it in its own copy
(``role_inputs.py``, ``lane_kindex.py``). Neither sees the other's while they work. Once the
Validator brings their work together, this does the same for what they recorded. An author's
change is measured from what that author was given, which its input receipt names: knowledge
withheld from one author was not removed by it, and the repository keeps it.

Kindex's knowledge export is a set of records that are only ever added, so nothing in it can
conflict: every record either author added is kept, and one that an author removed is gone. The
index and the code map go through Kindex's own merge. Any other file is taken from the author who
changed it; where both changed it differently it is named, nothing is written, and the choice is
the Validator's. A live graph (``.kin/local``) and the signed events are never read from a lane.
"""

from __future__ import annotations

import argparse
import dataclasses
import importlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from typing import Any

# Direct invocations use the Factory package beside this script.
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from factory_runtime.host_git import run_host_git, run_host_git_bounded  # noqa: E402

record = (importlib.import_module("harness.run_record") if __package__
          else importlib.import_module("run_record"))
role_inputs = (importlib.import_module("harness.role_inputs") if __package__
               else importlib.import_module("role_inputs"))

AUTHORS = ("coder", "tester")
KIN = PurePosixPath(".kin")
#: Never taken from a lane: a live graph, and events that only Kinbase signs.
RUNTIME = (KIN / "local", KIN / "events")
EXPORTS = role_inputs.KNOWLEDGE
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


@dataclasses.dataclass(frozen=True)
class Author:
    """One author's ``.kin`` as it stands now, and what it was given of the repository's."""

    files: Files
    given: frozenset[str] = frozenset()
    withheld: tuple[str, ...] = ()
    #: It was not given all of the source, so a map of the code it made has gaps of its own.
    partial: bool = False

    def start(self, name: str, base: Files) -> bytes | None:
        """This file as the author first had it. What it was never given it cannot remove."""
        if name not in base or name not in self.given:
            return None
        return role_inputs.without_records(name, base[name], list(self.withheld))


def _records(name: str, raw: bytes | None) -> dict[str, dict[str, Any]]:
    rows = role_inputs.knowledge_records(name, raw) if raw else []
    return {role_inputs.record_digest(row): row for row in rows}


def _knowledge(name: str, base: Files, authors: Sequence[Author]) -> tuple[bytes, list[int]]:
    """Every record an author added, without those one removed; and how many each added."""
    original = _records(name, base.get(name))
    kept = dict(original)
    fresh: dict[str, dict[str, Any]] = {}
    added = []
    for author in authors:
        end = _records(name, author.files.get(name))
        # Each record it was given, as it was given it, by the digest the repository has it under.
        given = {role_inputs.record_digest(row): digest
                 for digest, whole in original.items()
                 if name in author.given
                 and (row := role_inputs.visible(whole, list(author.withheld))) is not None}
        # Links to a withheld record were not its to drop: a new version of theirs keeps them.
        # They are read from the repository's record, which the other author may have replaced too.
        unseen = {}
        for shown, digest in given.items():
            if shown not in end:
                kept.pop(digest, None)
                whole = original[digest]
                if shown != digest:
                    unseen[role_inputs.record_name(whole)] = [
                        link for link in whole["connections"]
                        if role_inputs.link_names(link) & set(author.withheld)]
        new = [row for digest, row in end.items() if digest not in given]
        added.append(len(new))
        for row in new:
            if links := unseen.get(role_inputs.record_name(row)):
                row = {**row, "connections": [*(row.get("connections") or []), *links]}
            fresh[role_inputs.record_digest(row)] = row
    rows = list({**kept, **fresh}.items())
    if all(row.get("id") for _, row in rows):  # Kindex's order; otherwise new ones come last
        rows.sort(key=lambda item: (str(item[1]["id"]), item[0]))
    like = base.get(name) or next(raw for author in authors if (raw := author.files.get(name)))
    return role_inputs.knowledge_bytes(name, [row for _, row in rows], like), added


def _generated(name: str, base: bytes | None, sides: Sequence[bytes]) -> bytes:
    """Kindex's own merge of its index or code map; ValueError where it declines or is missing."""
    lite = os.environ.get("FACTORY_KINDEX_LITE_BIN") or shutil.which("kindex-lite")
    kin = Path(lite).resolve().parent / "kin" if lite else None
    if len(sides) == 2 and kin is not None and os.access(kin, os.X_OK):
        with tempfile.TemporaryDirectory(prefix="factory-kin-") as temporary:
            files = [Path(temporary) / part for part in ("base", "ours", "theirs")]
            for path, content in zip(files, (base or b"", *sides), strict=True):
                path.write_bytes(content)
            done = subprocess.run([kin, "merge-kin", *files, name], capture_output=True,
                                  timeout=120, cwd=temporary,
                                  env={"HOME": temporary, "PATH": "/usr/bin:/bin"})
            if done.returncode == 0:
                return files[1].read_bytes()
    raise ValueError("both authors changed it")


def _side(name: str, before: bytes | None, author: Author) -> bytes | None:
    """The repository's index or code map as this author's change leaves it. One made from a
    part of the source adds to it: what such a map does not hold says nothing of the rest."""
    end = author.files.get(name)
    if not author.partial or before is None:
        return end
    return before if end is None else _generated(name, None, (end, before))


def combine(base: Files, coder: Author, tester: Author
            ) -> tuple[Files, list[str], dict[str, int]]:
    """The ``.kin`` with both authors' changes, the files nobody can settle but the Validator,
    and how many pieces of knowledge each author added.

    An author's change is what differs from the ``.kin`` that author was given, never from the
    repository's: a file or record withheld from it is missing there, not removed by it."""
    merged: Files = {}
    conflicts = []
    added = dict.fromkeys(AUTHORS, 0)
    authors = (coder, tester)
    for name in sorted({*base, *coder.files, *tester.files}):
        before = base.get(name)
        changed = [author for author in authors
                   if author.files.get(name) != author.start(name, base)]
        ends = [author.files.get(name) for author in changed]
        result: bytes | None
        if not changed:
            result = before
        elif name in EXPORTS:
            other = next((each for each in EXPORTS if each != name and each in base), None)
            if before is None and other:
                conflicts.append(f"{name}: the repository keeps its records in {other}")
                continue
            try:
                result, counts = _knowledge(name, base, authors)
            except (ValueError, KeyError, TypeError, AttributeError) as error:
                conflicts.append(f"{name}: {error}")
                continue
            added = {role: added[role] + count for role, count in zip(AUTHORS, counts, strict=True)}
            if not _records(name, result) and None in ends:
                result = None
        elif name in GENERATED:
            try:
                sides = [side for side in dict.fromkeys(
                    _side(name, before, author) for author in changed) if side != before]
                result = (_generated(name, before, [side for side in sides if side is not None])
                          if len(sides) == 2 else next(iter(sides), before))
            except ValueError as error:
                conflicts.append(f"{name}: {error}")
                continue
        elif before is not None and any(author.start(name, base) is None for author in changed):
            conflicts.append(f"{name}: an author it was withheld from wrote one of its own")
            continue
        elif len(set(ends)) > 1:
            conflicts.append(f"{name}: both authors changed it")
            continue
        else:
            result = ends[0]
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
        if merged.get(name) == base.get(name):
            continue  # neither author changed it, so what the candidate holds stays
        now = target.read_bytes() if target.is_file() else None
        if now == merged.get(name):
            continue
        if now != base.get(name):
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
    receipts = [record.read_json(root / "inputs" / f"{role}.json") for role in AUTHORS]
    merged, conflicts, added = combine(base, *(
        Author(_lane(Path(receipt["repository"])), frozenset(receipt["files"]),
               tuple(receipt.get("excluded_records", ())),
               receipt["role"] == "tester" or bool(receipt["excludes"]))
        for receipt in receipts))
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
