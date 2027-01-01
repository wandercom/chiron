"""Bound syntax observations to a pinned pair. No checkout, target runtime or patch writer."""

import argparse
import re
import sys
from codecs import BOM_UTF8
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from factory_core.advisory import Body, Source, compare
from factory_core.advisory_js import inspect_javascript
from factory_core.advisory_python import PythonCompileError, inspect_python
from factory_core.arch_scan import SUFFIXES
from factory_core.manifest import digest_obj
from factory_runtime.git_snapshot import ObjectSnapshot, blobs, commit_pair, inventory, probe_paths
from factory_runtime.host_git import HostGitError

_SUFFIXES = (*SUFFIXES, ".js", ".jsx", ".cjs", ".mjs", ".py")
_LIMITS = dict(
    paths=32,
    files=200,
    file_bytes=128 * 1024,
    total_bytes=4 * 1024 * 1024,
    tree_bytes=4 * 1024 * 1024,
    results=50,
)
_PATH = re.compile(r"[a-zA-Z0-9_.-]+(?:/[a-zA-Z0-9_.-]+)*")
_COOKIE = re.compile(rb"^[ \t\f]*#.*?coding[:=][ \t]*([-\w.]+)")
_PYTHON_BLANK = re.compile(rb"^[ \t\f]*(?:#|$)")


def _portable(path: str) -> bool:
    return (
        len(path) <= 1024
        and bool(_PATH.fullmatch(path))
        and not {".", "..", ".git"}.intersection(path.lower().split("/"))
    )


def _unsupported(source: Source) -> str | None:
    if source.data.startswith(b"version https://git-lfs.github.com/spec/v1\n"):
        return "lfs-pointer"
    if b"\0" in source.data:
        return "binary"
    if source.path.endswith(".py"):
        lines = re.split(rb"\r\n?|\n", source.data.removeprefix(BOM_UTF8), maxsplit=2)
        cookie = _COOKIE.match(lines[0])
        if not cookie and len(lines) > 1 and _PYTHON_BLANK.match(lines[0]):
            cookie = _COOKIE.match(lines[1])
        if cookie and cookie[1].lower() not in (b"utf8", b"utf-8", b"utf_8"):
            return "python-encoding"
    return None


@dataclass
class _Snapshot:
    commit: str
    tree: str
    replacements: dict[tuple[str, int], bytes] | None = None
    bodies: list[Body] = field(default_factory=list)
    branches: dict[str, set[str]] = field(default_factory=dict)
    patches: list[dict[str, Any]] = field(default_factory=list)
    gaps: dict[str, dict[str, str]] = field(default_factory=dict)
    scanned: set[str] = field(default_factory=set)
    absent: dict[str, dict[str, str]] = field(default_factory=dict)
    scope: dict[str, Any] = field(default_factory=dict)
    non_source: dict[str, dict[str, Any]] = field(default_factory=dict)

    def describe(self, roots: tuple[str, ...]) -> dict[str, Any]:
        known = self.scanned | self.gaps.keys() | self.absent.keys() | self.non_source.keys()
        unmatched = [
            root for root in roots if not any(p == root or p.startswith(root + "/") for p in known)
        ]
        status = "partial" if self.gaps or unmatched else "bounded-static-only"
        scope = {
            **self.scope,
            "status": status if self.scanned or self.absent or self.non_source else "unknown",
            "unmatched_paths": unmatched,
            "unknowns": [dict(path=p, **v) for p, v in sorted(self.gaps.items())],
        }
        if self.absent:
            scope["proven_absent"] = [dict(path=p, **v) for p, v in sorted(self.absent.items())]
        if self.non_source:
            scope["non_source"] = list(self.non_source.values())
        return dict(commit=self.commit, tree=self.tree, scope=scope)

    def inspect(self, source: Source, previous: set[str] | None) -> None:
        path, data = source.path, source.data
        if reason := _unsupported(source):
            self.gaps[path] = dict(blob=source.blob, reason=reason)
            return
        try:
            if path.endswith(".py"):
                budget = _LIMITS["results"] + 1 - len(self.patches)
                bodies, self.branches[path], patches = inspect_python(
                    source, previous, budget, replacements=self.replacements
                )
                self.bodies.extend(bodies)
                self.patches.extend(patches)
            else:
                data.decode("utf-8")
                self.bodies.extend(inspect_javascript(source))
            self.scanned.add(path)
        except UnicodeError:
            self.gaps[path] = dict(blob=source.blob, reason="undecodable")
        except (RecursionError, OverflowError, MemoryError):
            self.gaps[path] = dict(blob=source.blob, reason="parser-limit")
        except PythonCompileError:
            self.gaps[path] = dict(blob=source.blob, reason="python-compile")
        except (SyntaxError, ValueError):
            reason = "python-parse" if path.endswith(".py") else "js-lexical-uncertainty"
            self.gaps[path] = dict(blob=source.blob, reason=reason)


def _read(
    repo: Path, paths: tuple[str, ...], snap: _Snapshot, base: _Snapshot | None,
    objects: ObjectSnapshot | None = None,
) -> None:
    entries = (
        inventory(repo, snap.tree, paths=paths, max_bytes=_LIMITS["tree_bytes"])
        if objects is None else objects.entries(paths)
    )
    entries = {p: v for p, v in entries.items() if p not in snap.non_source}
    selected = {p: v for p, v in entries.items() if p.endswith(_SUFFIXES) or v[1] is None}
    if len(selected) > _LIMITS["files"]:
        raise ValueError("advisory-scan: too many source files, narrow --path")
    total = 0
    wanted = {}
    baseline_paths = set()
    for path, (oid, size) in sorted(selected.items()):
        if size is None:
            snap.gaps[path] = dict(object=oid, reason="not-regular")
            continue
        if not _portable(path):
            snap.gaps[path] = dict(blob=oid, reason="nonportable-path")
            continue
        # Baseline tree evidence is independent of the head blob's size.
        baseline_paths.add(path)
        if size > _LIMITS["file_bytes"]:
            snap.gaps[path] = dict(blob=oid, reason="too-large")
            continue
        total += size  # charge repeated blobs once per path
        wanted[oid] = size
    if total > _LIMITS["total_bytes"]:
        raise ValueError("advisory-scan: too many source bytes, narrow --path")
    if base:
        unresolved = baseline_paths - base.scanned - base.gaps.keys()
        proofs = probe_paths(repo, base.tree, unresolved, max_bytes=_LIMITS["tree_bytes"])
        for path in sorted(unresolved):
            proof = proofs[path]
            if proof["status"] == "absent":
                base.absent[path] = proof
            else:
                base.gaps[path] = proof
    contents = dict(blobs(repo, wanted)) if objects is None else objects.contents
    for path, (oid, _) in sorted(selected.items()):
        if path not in snap.gaps:
            # None means abstain. Only a successful read or proven absence permits a patch.
            previous = None
            if base and path in base.scanned:
                previous = base.branches.get(path)
            elif base and path in base.absent:
                previous = set()
            snap.inspect(Source(path, oid, contents[oid]), previous)
    snap.scope = dict(
        files_scanned=len(snap.scanned),
        python_files=len(snap.branches),
        source_bytes=total,
        excluded_files=len(entries) - len(selected),
        comparison_bodies=len(snap.bodies),
    )


def select_patch(candidates: list[dict[str, Any]], expected: str) -> dict[str, Any]:
    """Both CLI surfaces select only from newly computed, fully pinned suggestions."""
    selected = [patch for patch in candidates if patch["digest"] == expected]
    if len(selected) != 1:
        raise ValueError("advisory-scan: stale or unknown patch, rescan the refreshed pair")
    return selected[0]


def advisory_report(
    args: argparse.Namespace, *,
    objects: tuple[ObjectSnapshot, ObjectSnapshot] | None = None,
    replacements: dict[tuple[str, int], bytes] | None = None,
    all_leads: dict[str, list[dict[str, Any]]] | None = None,
    complete_head_inventory: bool = False,
    non_sources: tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    if not 1 <= len(args.path) <= _LIMITS["paths"] or not all(map(_portable, args.path)):
        raise ValueError("advisory-scan: provide 1–32 literal repository-relative paths")
    paths = tuple(sorted(set(args.path)))
    try:
        repo = args.repo.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ValueError("advisory-scan: repository-invalid: expected repository root") from exc
    pair = (
        commit_pair(repo, args.base, args.head, command="advisory-scan")
        if objects is None else [(obj.label, obj.tree) for obj in objects]
    )
    base, head = (_Snapshot(*p) for p in pair)
    head.replacements = replacements
    if non_sources is not None:
        if objects is None or not complete_head_inventory:
            raise ValueError("advisory-scan: non-source proof requires verified complete objects")
        base.non_source, head.non_source = non_sources
    try:
        _read(repo, paths, base, None, objects[0] if objects else None)
        _read(repo, paths, head, base, objects[1] if objects else None)
    except HostGitError as exc:
        raise ValueError("advisory-scan: cannot read exact source objects") from exc

    if complete_head_inventory:
        if objects is None:
            raise ValueError("advisory-scan: complete inventory requires verified objects")
        before, after = objects
        # Both trees are complete and verified, including a measured scratch tree.
        # Record a root present on only one side without inventing source on the other.
        for present, opposing, missing in ((before, after, head), (after, before, base)):
            for root in paths:
                parts = root.split("/")
                if (
                    present.entries((root,))
                    and not opposing.entries((root,))
                    and not any(
                        "/".join(parts[:i]) in opposing.objects for i in range(1, len(parts))
                    )
                ):
                    missing.absent.setdefault(
                        root, dict(status="absent", component=root, tree=opposing.tree),
                    )

    limit = _LIMITS["results"]
    reports = compare(base.bodies, head.bodies, set(base.gaps), limit)
    if all_leads is not None:
        # Keep the portfolio projection separate from the original report and
        # digest. Reuse the same parsed bodies and real multiset baseline.
        all_leads.update(
            compare(base.bodies, head.bodies, set(base.gaps), limit, include_matched=True)
        )
    reports["patch_candidates"] = head.patches
    truncated = {
        k: len(v) > limit or any(row.get("omitted_matches") for row in v)
        for k, v in reports.items()
    }
    for items in reports.values():
        del items[limit:]
    for patch in head.patches:
        patch.update(base=args.base, merge_base=base.commit, head=head.commit, tree=head.tree)
        patch["digest"] = digest_obj(patch)
    if args.expect_patch is not None:
        select_patch(head.patches, args.expect_patch)

    return dict(
        schema="factory-advisory-scan/1",
        mode="advisory-only",
        requested=dict(base=args.base, head=args.head, paths=paths),
        snapshots=dict(base=base.describe(paths), head=head.describe(paths)),
        scanner=dict(limits=_LIMITS, suffixes=_SUFFIXES, python=list(sys.version_info[:3])),
        **reports,
        truncated=truncated,
        coverage_map=[
            dict(signal="python_patterns", status="ast-only" if head.branches else "unknown"),
            dict(
                signal="js_ts_patterns",
                status="lexical-only"
                if head.scope["files_scanned"] > len(head.branches)
                else "unknown",
            ),
            dict(
                signal="dead_code",
                status="unknown",
                reason="unresolved-dynamic-external-and-public-entrypoints",
            ),
            *[
                dict(signal=s, status="unknown", reason="syntax-insufficient")
                for s in (
                    "redundancy",
                    "replicated_authority",
                    "test_quality",
                    "design_drift",
                    "bloat",
                    "slop",
                    "runtime_behavior",
                )
            ],
        ],
        limitations=[
            "Only matched syntax in selected objects. No target execution or deletion advice.",
            "Path/name changes can look new. Unknown coverage cannot establish absence or repair.",
            "Identical bodies can have different owners, global bindings or valid test contexts.",
            "JS/TS uses a lexer, without a parser, type resolution or test discovery.",
            "Python suggestions exclude tracing, introspection, bytecode and line observations.",
            "Review each suggestion independently against a freshly pinned head. Never compose.",
        ],
    )
