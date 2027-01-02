"""Regression for U-chiron-3795-1. Only components may start checklist items."""

import json
import random
import unittest
from collections.abc import Iterator
from pathlib import Path

from harness.run_guidance import GuidancePlan, GuidanceSelection, render_sections

_DIGEST = "sha256:" + "a" * 64
# Each component has its own original basis, ordered checkpoints and review.
_PAPER = {
    "cover": ("Stock", ("cover",), _DIGEST),
    "spine": ("Thread", ("stitch", "fold", "stitch"), "sha256:" + "b" * 64),
    "insert": ("Margin", ("trim", "align"), "sha256:" + "c" * 64),
}


def _plan(notes: dict[str, tuple[str, ...]]) -> GuidancePlan:
    obligations = {}
    rows = {}
    for name, continuations in notes.items():
        key = f"G-{name}"
        basis, checkpoints, review = _PAPER[name]
        obligations[key] = {
            "obligation_id": key,
            "source_name": "paper",
            "subject_class": "procedural",
            "text": f"Check {name}",
            "roles": ["coder"],
            "classification_basis": "Layout",
            "authority_targets": ["architecture", "testing-strategy"],
        }
        rows[key] = {
            "obligation_id": key,
            "disposition": "applied",
            "basis": "\n".join((basis, *continuations)),
            "acceptance_obligation_ids": [],
            "process_checkpoint_ids": list(checkpoints),
            "construction_requirement_ids": [],
            "independent_review": {"digest": review},
        }
    documents = {"paper": {"source_digest": _DIGEST, "kind": "recipe"}}
    selection = GuidanceSelection(Path("paper"), "layout", 1, {}, _DIGEST, obligations, documents)
    return GuidancePlan(selection, {}, _DIGEST, rows)


def _edits(rng: random.Random) -> Iterator[tuple[str, tuple[str, ...]]]:
    # Five rounds of ten edits exercise both restoration orders in every seed.
    for _ in range(5):
        first, second = rng.sample(("cover", "spine"), 2)
        note = rng.choice(("- Missing tab", "- **G-insert**", "- Check fold"))
        yield first, (note,)
        yield second, (note,)
        yield first, ()
        yield second, ()

        yield "insert", ("    - Existing tab",)
        yield first, ("Check the edge", note, "  - Inner fold", note)
        yield second, (note, note)
        yield second, ()
        yield first, ()
        yield "insert", ()


def _items(section: str) -> list[tuple[str, list[str]]]:
    # Count *every* top-level bullet, even one without a bold obligation ID.
    items: list[tuple[str, list[str]]] = []
    details: list[str] | None = None
    for line in section.splitlines():
        if line.startswith("- "):
            details = []
            items.append((line, details))
        elif not line:
            details = None
        elif details is not None:
            details.append(line)
    return items


class TestPaperDetailOrders(unittest.TestCase):
    def test_cover_note_stays_before_its_binding(self) -> None:
        """The ticket's missing tab must not become a new top-level item."""
        notes = {"cover": ("- Missing tab",)}
        sections = render_sections(_plan(notes))
        self.assertEqual(
            sections["architecture.md"].splitlines()[11:14],
            ["  - Application basis: Stock", "    - Missing tab", '  - Bindings: ["cover"]'],
        )
        self._assert_checklists(sections, notes)

    def test_detail_owners_survive_either_restoration(self) -> None:
        """Editing one basis must never move another component's evidence or review."""
        for seed in range(10):
            rng = random.Random(seed)
            order = rng.sample(list(_PAPER), len(_PAPER))
            notes: dict[str, tuple[str, ...]] = dict.fromkeys(order, ())
            original = render_sections(_plan(notes))
            self._assert_checklists(original, notes)
            for step, (name, lines) in enumerate(_edits(rng), 1):
                notes[name] = lines
                with self.subTest(seed=seed, step=step, component=name, notes=lines):
                    sections = render_sections(_plan(notes))
                    for other in ("product-specification.md", "testing-strategy.md"):
                        self.assertEqual(sections[other], original[other])
                    self._assert_checklists(sections, notes)
                    if not any(notes.values()):
                        self.assertEqual(sections["architecture.md"], original["architecture.md"])

    def _assert_checklists(
        self, sections: dict[str, str], notes: dict[str, tuple[str, ...]]
    ) -> None:
        self.assertEqual(
            set(sections), {"product-specification.md", "architecture.md", "testing-strategy.md"}
        )
        architecture = _items(sections["architecture.md"])
        testing = _items(sections["testing-strategy.md"])
        headers = [header for header, _ in architecture]
        self.assertEqual(
            [header.partition(" — ")[0] for header in headers],
            [f"- **G-{name}**" for name in notes],
        )
        self.assertEqual(headers, [header for header, _ in testing])
        for name, (_, details), (_, evidence) in zip(notes, architecture, testing, strict=True):
            basis, checkpoints, review = _PAPER[name]
            bindings = json.dumps(checkpoints)
            self.assertEqual(
                details,
                [
                    f"  - Obligation: Check {name}",
                    "  - Roles: coder",
                    "  - Classification basis: Layout",
                    f"  - Application basis: {basis}",
                    *(f"    {line}" for line in notes[name]),
                    f"  - Bindings: {bindings}",
                    f"  - Independent review: `{review}`",
                ],
                name,
            )
            self.assertEqual(
                evidence,
                [f"  - Evidence route: {bindings}", "  - Evidence class: `applied`"],
                name,
            )
