#!/usr/bin/env python3
"""check_glossary — the declared definition site stays true (plan 5.2, ruling 5a).

Two EXACT mechanical checks, never semantic paraphrase policing:

1. **single-definition-site** — each glossary term appears as *the* definition
   (the ``- **term** —`` pattern) exactly once across the scanned surfaces.
2. **referent-integrity** — every entry's cited ``module.py::symbol`` exists and
   its source segment re-derives the recorded digest, so a doc goes stale the
   moment its referent changes and the build says so.

Exit 0 green, 1 red, 2 usage. The paraphrase residual keeps its true defense
(fewer surfaces + the doctrine guard's denylist); nothing makes it impossible —
stated, not hidden.
"""

from __future__ import annotations

import ast
import hashlib
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

REPO = Path(__file__).resolve().parent.parent
GLOSSARY = REPO / "docs" / "GLOSSARY.md"

#: The scanned definition surfaces (rglob — new files need no registration).
_SURFACE_GLOBS = ("docs/**/*.md", "prompts/**/*.md", "*.md")
#: Generated and historical surfaces are exempt from the uniqueness scan.
_EXEMPT_PARTS = ("HISTORICAL_MARKDOWN", "ROLE-DOCTRINE.md", "proposals")

# A heading may wrap, but its binding cannot come from the next list item.
_HEADING_START = re.compile(r"^- \*\*.*", re.M)
_DEFINITION = re.compile(
    r"^- \*\*(?P<term>[^*\n]+(?:\n(?!- )[^*\n]+)*)\*\*"
    r"(?:[ \t]+|[ \t]*\n[ \t]*)—(?=[ \t]|$)"
    r"(?P<body>(?:[ \t]*\n(?![ \t]*- ))?.*)$",
    re.M,
)
_SOFT_WRAP = re.compile(r"[ \t]*\n[ \t]*")
_BINDING = re.compile(
    r"(?<=\s)Referent: `([\w/.]+)::(\w+)` @ (sha256:[0-9a-f]{64})[ \t]*$"
)
# A second field immediately after a broken binding must not mask it.
_PRECEDING_FIELD = re.compile(r"(?<=\s)Referent: `[^\s`]+:[^\s`]+`(?: @ [\w:]+)?[ \t]+$")


class Entry(NamedTuple):
    term: str
    module: str
    symbol: str
    digest: str


def definitions(text: str) -> Iterator[tuple[str, str]]:
    """Use the same term for binding and duplicate checks across soft wraps."""
    for match in _DEFINITION.finditer(text):
        term = _SOFT_WRAP.sub(" ", match["term"])
        body = _SOFT_WRAP.sub(" ", match["body"])
        yield term, body


def parse_entries(text: str) -> tuple[list[Entry], list[str]]:
    """Account for every definition, even when unbound."""
    entries: list[Entry] = []
    # Only the glossary reserves bold list items for definitions. Other
    # scanned documents may use bold bullets for ordinary emphasis.
    problems = [
        f"malformed glossary heading: {start[0]!r}"
        for start in _HEADING_START.finditer(text)
        if not _DEFINITION.match(text, start.start())
    ]
    for term, body in definitions(text):
        binding = _BINDING.search(body)
        if (
            not term.strip()
            or binding is None
            or _PRECEDING_FIELD.search(body, 0, binding.start())
        ):
            problems.append(f"term {term!r}: missing or malformed referent or digest")
        else:
            entries.append(Entry(term, binding[1], binding[2], binding[3]))
    if not entries:
        problems.append("glossary has no parseable digest-bound entries")
    return entries, problems


def symbol_digest(module_path: Path, symbol: str) -> str | None:
    """sha256 of the named top-level function/class source segment, or None."""
    try:
        source = module_path.read_text(encoding="utf-8")
        tree = ast.parse(source)
    except (OSError, SyntaxError):
        return None
    for node in tree.body:
        if isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        ) and node.name == symbol:
            segment = ast.get_source_segment(source, node)
            if segment is None:
                return None
            return "sha256:" + hashlib.sha256(segment.encode("utf-8")).hexdigest()
    return None


def referent_problems(entries: list[Entry]) -> list[str]:
    problems: list[str] = []
    for entry in entries:
        module = REPO / entry.module
        recomputed = symbol_digest(module, entry.symbol)
        if recomputed is None:
            problems.append(
                f"term {entry.term!r}: referent "
                f"{entry.module}::{entry.symbol} does not exist "
                f"as a top-level symbol"
            )
        elif recomputed != entry.digest:
            problems.append(
                f"term {entry.term!r}: referent "
                f"{entry.module}::{entry.symbol} changed — the "
                f"definition is STALE (recorded {entry.digest[:19]}..., "
                f"current {recomputed[:19]}...); re-read the symbol and re-derive"
            )

    return problems


def definition_sites() -> dict[str, list[str]]:
    counts: dict[str, list[str]] = {}
    for pattern in _SURFACE_GLOBS:
        for path in sorted(REPO.glob(pattern)):
            if any(part in str(path) for part in _EXEMPT_PARTS):
                continue
            body = path.read_text(encoding="utf-8", errors="ignore")
            for heading, _ in definitions(body):
                term = heading.strip().lower()
                counts.setdefault(term, []).append(str(path.relative_to(REPO)))
    return counts


def duplicate_problems(entries: list[Entry], counts: dict[str, list[str]]) -> list[str]:
    problems: list[str] = []
    glossary_terms = {entry.term.strip().lower() for entry in entries}
    for term in sorted(glossary_terms):
        sites = counts.get(term, [])
        if len(sites) > 1:
            problems.append(
                f"term {term!r} is defined at {len(sites)} sites ({', '.join(sites)}) "
                f"— the glossary is THE definition site, everything else links"
            )

    return problems


def report(count: int, problems: list[str]) -> int:
    if problems:
        print("check_glossary: RED —", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    print(
        f"check_glossary: GREEN — {count} digest-bound entries verified; "
        f"single-definition-site holds across the scanned surfaces"
    )
    return 0


def main() -> int:
    # Opening a named pipe would wait indefinitely for a writer.
    if not GLOSSARY.is_file():
        return report(0, ["docs/GLOSSARY.md is missing or is not a regular file"])
    try:
        entries, problems = parse_entries(GLOSSARY.read_text(encoding="utf-8"))
    except (FileNotFoundError, IsADirectoryError):
        print("check_glossary: RED — docs/GLOSSARY.md is missing", file=sys.stderr)
        return 1
    return report(
        len(entries),
        problems + referent_problems(entries) + duplicate_problems(entries, definition_sites()),
    )


if __name__ == "__main__":
    sys.exit(main())
