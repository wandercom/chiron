"""Compare source patterns at their own paths without inferring intent or ownership."""

import re
from bisect import bisect_right
from collections import Counter, defaultdict
from typing import Any, NamedTuple

from factory_core.manifest import digest_bytes


class Source:
    """Keep exact byte ranges even when a character spans several bytes."""

    def __init__(self, path: str, blob: str, data: bytes):
        self.path, self.blob, self.data = path, blob, data
        newline = rb"\r\n?|\n" if path.endswith(".py") else rb"\r\n?|\n|\xe2\x80[\xa8\xa9]"
        self.lines = [0, *(m.end() for m in re.finditer(newline, data))]

    def evidence(self, start: int, end: int) -> dict[str, Any]:
        return dict(
            path=self.path,
            blob=self.blob,
            span=dict(
                start_byte=start,
                end_byte=end,
                line=bisect_right(self.lines, start),
                end_line=bisect_right(self.lines, end - 1),
            ),
            span_sha256=digest_bytes(self.data[start:end]),
        )


class Body(NamedTuple):
    name: str
    syntax: str
    fingerprint: str
    evidence: dict[str, Any]
    test: bool = False
    signal: str | None = None

    def identity(self) -> tuple[str, str, str]:
        return self.evidence["path"], self.name, self.fingerprint


def _occurrence(body: Body) -> tuple[tuple[str, str, str], tuple[int, int, int, int], str]:
    span = body.evidence["span"]
    bounds = (span["start_byte"], span["end_byte"], span["line"], span["end_line"])
    return body.identity(), bounds, body.evidence["span_sha256"]


def _matched_indices(base: list[Body], head: list[Body]) -> set[int]:
    """Reserve unchanged occurrences before an earlier copy can take their match."""
    exact = Counter(_occurrence(body) for body in base)
    matched = set()
    for index, body in enumerate(head):
        occurrence = _occurrence(body)
        if exact[occurrence]:
            exact[occurrence] -= 1
            matched.add(index)

    remaining = Counter(identity for identity, _, _ in exact.elements())
    for index, body in enumerate(head):
        key = body.identity()
        if index not in matched and remaining[key]:
            remaining[key] -= 1
            matched.add(index)
    return matched


def compare(
    base: list[Body], head: list[Body], gaps: set[str], limit: int, *, include_matched: bool = False
) -> dict[str, list[dict[str, Any]]]:
    """Match a multiset so repeated names survive, and a line shift alone is inert."""
    matched = _matched_indices(base, head)
    groups: dict[tuple[bool, str, str], list[dict[str, Any]]] = defaultdict(list)
    evidence = []
    for index, body in enumerate(head):
        status = "unknown" if body.evidence["path"] in gaps else "not-observed"
        if index in matched:
            status = "matched"
        member = dict(**body.evidence, name=body.name, baseline=status)
        groups[body.test, body.syntax, body.fingerprint].append(member)
        if body.signal and (include_matched or status != "matched"):
            evidence.append(
                dict(kind=body.signal, syntax=body.syntax, disposition="candidate", **member)
            )

    clones: list[dict[str, Any]] = []
    tests: list[dict[str, Any]] = []
    for (test, syntax, fingerprint), matches in sorted(groups.items()):
        if len(matches) < 2 or (
            not include_matched and all(m["baseline"] == "matched" for m in matches)
        ):
            continue
        # Even a capped group must show why it was retained.
        matches.sort(key=lambda m: m["baseline"] == "matched")
        (tests if test else clones).append(
            dict(
                disposition="candidate",
                syntax=syntax,
                fingerprint=fingerprint,
                matches=matches[:limit],
                omitted_matches=max(0, len(matches) - limit),
            )
        )
    return dict(clone_leads=clones, duplicate_test_leads=tests, test_evidence=evidence)
