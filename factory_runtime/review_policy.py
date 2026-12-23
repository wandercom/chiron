"""The external policy and an independently pinned merge-base rule file must agree.

Only the caller's pinned policy supplies ownership. Other repository rule files
are byte evidence, including any change to the anchor on the proposed head.
"""

import argparse
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from factory_core.advisory import Source
from factory_core.arch_policy import parse_policy
from factory_core.manifest import digest_bytes, digest_obj
from factory_core.refactor_policy import (
    Refusal,
    document,
    identifier,
    literal,
    owner_of,
    parse_owner_policy,
    projection,
)
from factory_runtime.refactor_objects import external_bytes, pin
from factory_runtime.review_objects import Catalog

_PACKAGE = re.compile(r"(?:@[\w.-]+/)?[\w.-]+", re.ASCII)
_CREDENTIAL = re.compile(
    r"gh[oprsu]_|github_pat_|glpat-|sk-|xox[baprs]-|(?:AKIA|ASIA)[A-Z0-9]{16}|"
    r"eyJ[\w-]+\.|(?:bearer|token|password|secret)[._-]",
    re.I,
)


def public_id(value: str) -> bool:
    return identifier(value) and ".." not in value and not _CREDENTIAL.match(value)


def _validate(arch: dict[str, Any]) -> None:
    if len(arch["rules"]) > 64 or not public_id(arch["revision"]):
        raise Refusal("policy-invalid")
    for rule in arch["rules"]:
        if not public_id(rule["id"]):
            raise Refusal("policy-invalid")
        for name in ("from", "to", "to_packages"):
            values = rule.get(name, [])
            if len(values) > 64 or len(set(values)) != len(values):
                raise Refusal("policy-invalid")
            for value in values:
                if name == "to_packages":
                    if not _PACKAGE.fullmatch(value) or not literal(value.removeprefix("@")):
                        raise Refusal("policy-invalid")
                elif not literal(value.removesuffix("/")):
                    raise Refusal("policy-invalid")


def rule_witnesses(source: Source, rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Locate exact JSON objects after schema validation, retaining the original whitespace."""
    decoder = json.JSONDecoder()
    text = source.data.decode("utf-8")
    pos = text.index("{") + 1

    def advance(start: int) -> int:
        while text[start] in " \t\n\r,:":
            start += 1
        return start

    while True:
        key, pos = decoder.raw_decode(text, advance(pos))
        if key == "rules":
            pos = advance(pos) + 1  # opening array bracket
            break
        _, pos = decoder.raw_decode(text, advance(pos))
    result = []
    for rule in rules:
        start = advance(pos)
        actual, pos = decoder.raw_decode(text, start)
        if actual != rule:
            raise Refusal("anchor-mismatch")
        first = len(text[:start].encode())
        last = first + len(text[start:pos].encode())
        result.append(
            dict(rule_id=rule["id"], rule_digest=digest_obj(rule), **source.evidence(first, last))
        )
    return result


def pinned_files(
    repo: Path, base: Catalog, external: Path, expected: str, path: str, blob: str, anchor_pin: str
) -> tuple[bytes, Source]:
    """Read a host policy and its independently pinned regular merge-base object."""
    # Also catch a host alias for the checkout followed by an outward link.
    if any(parent.samefile(repo) for parent in external.absolute().parents):
        raise Refusal("policy-inside-repository")
    data = external_bytes(repo, external, expected, "policy-digest-mismatch")
    oid = base.objects.get(path)
    if not oid or oid != blob or oid not in base.contents:
        raise Refusal("anchor-mismatch")
    raw = base.contents[oid]
    if len(raw) > 131072 or digest_bytes(raw) != anchor_pin:
        raise Refusal("anchor-mismatch")
    return data, Source(path, oid, raw)


@dataclass(frozen=True)
class Authority:
    policy: dict[str, Any]
    arch: dict[str, Any]
    evidence: dict[str, Any]

    def owner(self, path: str) -> str:
        return owner_of(self.policy, path) or "unknown"

    @classmethod
    def read(cls, repo: Path, args: argparse.Namespace, base: Catalog) -> "Authority":
        expected = pin(args.policy_sha256, "policy-digest-mismatch")
        anchor_pin = pin(args.anchor_sha256, "anchor-mismatch")
        data, anchor = pinned_files(
            repo, base, args.policy, expected, args.anchor_path, args.anchor_blob, anchor_pin
        )
        declared = document(data)
        policy: dict[str, Any]
        arch: dict[str, Any]
        if declared.get("schema") == "factory-arch-policy/1":
            policy = dict(owners=[], architecture=parse_policy(data))
            arch = {**policy["architecture"], "sha256": expected.removeprefix("sha256:")}
        else:
            policy = parse_owner_policy(data, args.repo_id, base.commit)
            if not public_id(policy["revision"]) or any(
                row["owner"] is not None and not public_id(row["owner"]) for row in policy["owners"]
            ):
                raise Refusal("policy-invalid")
            arch = projection(policy)
        _validate(arch)
        if parse_policy(anchor.data) != policy["architecture"]:
            raise Refusal("anchor-mismatch")
        evidence = dict(
            schema=declared["schema"],
            revision=declared["revision"],
            sha256=expected,
            projection_sha256="sha256:" + arch["sha256"],
            projection_digest=digest_obj(policy["architecture"]),
            owners_digest=digest_obj(policy["owners"]),
            anchor=dict(
                commit=base.commit,
                tree=base.tree,
                sha256=anchor_pin,
                **anchor.evidence(0, len(anchor.data)),
            ),
            rules=rule_witnesses(anchor, arch["rules"]),
        )
        return cls(policy, arch, evidence)


def rule_manifest(snapshot: Catalog, anchor: str) -> dict[str, Any]:
    """Mirror repo-rules/1 selection on Git names. Never walk a checkout or emit prose."""
    files = []
    missing = []
    for path, oid in sorted(snapshot.objects.items()):
        parts = path.split("/")
        if path != anchor and (
            "node_modules" in parts
            or (
                parts[-1]
                not in {
                    "AGENTS.md",
                    "CLAUDE.md",
                    "CONTRIBUTING.md",
                    "ARCHITECTURE.md",
                    "CODEOWNERS",
                }
                and not path.startswith((".claude/rules/", ".rule-review/rules/"))
            )
        ):
            continue
        if oid not in snapshot.contents:
            missing.append(dict(path=path, blob=oid, status="missing-object"))
            continue
        data = snapshot.contents[oid]
        files.append(
            dict(
                path=path,
                blob=oid,
                bytes=len(data),
                sha256=digest_bytes(data).removeprefix("sha256:"),
            )
        )
    manifest = dict(schema="repo-rules/1", files=files)
    return dict(
        commit=snapshot.commit,
        tree=snapshot.tree,
        manifest=manifest,
        digest=digest_obj(manifest),
        missing=missing,
        status="partial" if missing or snapshot.missing_trees else "observed",
        anchor=snapshot.describe(anchor),
    )
