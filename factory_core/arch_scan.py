"""Each occurrence is attested to its snapshot, independently of finding identity."""

import posixpath
from collections import defaultdict
from collections.abc import Callable, Iterable
from typing import Any, NamedTuple

from factory_core.arch_functional_core import CoreEvidence
from factory_core.arch_lexer import edges
from factory_core.arch_policy import forbids, matches

CONFIG = {"max_files": 50000, "max_file_bytes": 1048576}
SUFFIXES = (".ts", ".tsx", ".mts", ".cts")


class Identity(NamedTuple):
    rule_id: str
    source_path: str
    target: str
    edge_kind: str


class Edge(NamedTuple):
    """One lexical observation before any forbidden-dependency rule filters it."""

    source: str
    kind: str
    specifier: str | None
    span: dict[str, int]
    target: str | None


def _resolve(path: str, spec: str, regular: set[str]) -> str | None:
    if spec not in (".", "..") and not spec.startswith(("./", "../")):
        return "package:" + spec
    # Normalization erases a trailing slash or dot segment that requires a directory.
    directory_only = posixpath.basename(spec) in ("", ".", "..")
    p = posixpath.normpath(posixpath.join(posixpath.dirname(path), spec))
    if p == ".." or p.startswith("../"):
        return None
    candidates: list[str] = []
    if not directory_only:
        stem, ext = posixpath.splitext(p)
        swaps = {
            ".js": (".ts", ".tsx"), ".jsx": (".ts", ".tsx"), ".mjs": (".mts",), ".cjs": (".cts",)
        }
        candidates = [p, *(stem + s for s in swaps.get(ext, ()))]
        if p != ".":
            candidates.extend(p + s for s in (*SUFFIXES, ".d.ts"))
    candidates.extend(posixpath.join(p, s) for s in ("index.ts", "index.tsx"))
    for name in candidates:
        if posixpath.normpath(name) in regular:
            return "path:" + posixpath.normpath(name)
    return None


def scan(
    commit: str,
    tree: str,
    entries: dict[str, tuple[str, int | None]],
    contents: Iterable[tuple[str, bytes]],
    policy: dict[str, Any],
    *,
    observe: Callable[[Edge], None] | None = None,
) -> dict[str, Any]:
    core_evidence = CoreEvidence(entries, policy, SUFFIXES) if "functional_core" in policy else None
    regular = {p for p, (_, size) in entries.items() if size is not None}
    partial: list[dict[str, Any]] = []
    groups: dict[Identity, list[dict[str, Any]]] = defaultdict(list)
    paths: dict[str, list[str]] = defaultdict(list)
    for path, (oid, size) in entries.items():
        if not path.endswith(SUFFIXES):
            continue
        if size is None or size > CONFIG["max_file_bytes"]:
            reason = "not-regular" if size is None else "too-large"
            partial.append(dict(path=path, blob=oid, reason=reason, span=None))
        else:
            paths[oid].append(path)
    for oid, data in contents:
        try:
            data.decode()
        except UnicodeDecodeError:
            for path in paths[oid]:
                partial.append(dict(path=path, blob=oid, reason="undecodable", span=None))
            continue
        # Lex once per blob and dialect, resolve separately at every importing path.
        observations = {
            tsx: list(edges(data, tsx=tsx)) for tsx in {p.endswith(".tsx") for p in paths[oid]}
        }
        for path in paths[oid]:
            rules = [r for r in policy["rules"] if matches(path, r["from"])]
            for kind, spec, span in observations[path.endswith(".tsx")]:
                target = _resolve(path, spec, regular) if spec is not None else None
                if observe is not None:
                    observe(Edge(path, kind, spec, span, target))
                if core_evidence is not None:
                    core_evidence.observe(path, kind, spec, span, target)
                if spec is None:
                    partial.append(dict(path=path, blob=oid, reason=kind, span=span))
                    continue
                if target is None:
                    partial.append(
                        dict(path=path, blob=oid, reason="unresolved-relative", span=span)
                    )
                    continue
                for rule in rules:
                    if forbids(rule, target):
                        key = Identity(rule["id"], path, target, kind)
                        groups[key].append(
                            dict(
                                commit=commit,
                                tree=tree,
                                blob=oid,
                                span=span.copy(),
                                specifier=spec,
                            )
                        )
    partial.sort(key=lambda item: item["path"])
    report = dict(
        commit=commit,
        tree=tree,
        policy=dict(sha256=policy["sha256"], revision=policy["revision"]),
        scope=dict(
            status="partial" if partial else "conclusive",
            files_scanned=sum(map(len, paths.values())),
            partial=partial,
        ),
        findings=[dict(identity=k._asdict(), occurrences=groups[k]) for k in sorted(groups)],
    )
    if core_evidence is not None:
        report["functional_core"] = core_evidence.report(partial)
    return report
