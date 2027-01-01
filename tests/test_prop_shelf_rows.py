"""U-chiron-3791-1. A description supplies text, never another shelf row."""

from copy import deepcopy
from dataclasses import dataclass, replace
from pathlib import Path
from random import Random
from typing import Any
from unittest import TestCase

import pytest

from harness.run_guidance import (
    APPLICATION_SCHEMA,
    CONTRACT_SCHEMA,
    SELECTION_SCHEMA,
    TARGETS,
    GuidancePlan,
    GuidanceSelection,
    RunGuidanceError,
    admit,
    projection,
    render_sections,
    update_artifacts,
    verify_plan,
)
from tests.test_run_guidance import digest, review_for, write_canonical

DIGEST = "sha256:" + "0" * 64


@dataclass(frozen=True)
class Prop:
    obligation_id: str
    lines: tuple[str, ...]
    classification_basis: str
    basis: str
    binding: str
    shelf: str = "shelf-1"
    subject_class: str = "constructional"
    roles: tuple[str, ...] = ("coder",)


HAT = Prop("G-HAT", ("Felt hat", "- silver pin"), "Trim", "Stock", "hat")
CAPE = Prop("G-CAPE", ("Velvet cape", "- brass clasp"), "Closure", "Count", "cape")


class TestPropShelfRows(TestCase):
    def test_hat_pin_stays_inside_the_obligation(self):
        """Regression, Done 1. A top-level pin would steal the four following labels."""
        plan = plan_for(HAT)
        architecture = render_sections(plan)["architecture.md"]
        coder = projection(plan, "coder")["obligations"]
        self.assertEqual(
            [(row["obligation_id"], row["text"]) for row in coder],
            [("G-HAT", "Felt hat\n- silver pin")],
        )
        self.assertIn(
            "\n  - Obligation: Felt hat\n"
            "    - silver pin\n"
            "  - Roles: coder\n"
            "  - Classification basis: Trim\n"
            "  - Application basis: Stock\n"
            '  - Bindings: ["hat"]\n',
            architecture,
        )
        rows = printed_rows(architecture)
        self.assertEqual(len(rows), 1)
        self.assert_heading(rows[0][0], HAT)

    def test_single_line_has_no_extra_indentation_or_blank_line(self):
        """Done 1. A plain description must still meet its labels on the next line."""
        plain = replace(HAT, lines=("Felt hat",))
        self.assert_architecture(render_sections(plan_for(plain))["architecture.md"], (plain,))

    def test_adding_a_hat_preserves_the_product_row_and_tester_view(self):
        """Stop. An architecture addition must neither displace nor join a behavioral row."""
        product = replace(CAPE, subject_class="behavioral", roles=("tester",))
        hat = replace(HAT, roles=("coder", "tester"))
        initial = plan_for(product)
        expanded = plan_for(product, hat)
        before = render_sections(initial)["product-specification.md"]
        after = render_sections(expanded)["product-specification.md"]
        self.assertIn(product.obligation_id, before)
        self.assertEqual(after, before)
        self.assert_role_views(initial, expanded, (product, hat))

    def test_adding_a_prop_preserves_printed_rows_and_eligible_views(self):
        """Done 1–2 and Stop. Catch lost, reordered, relabeled or leaked obligations."""
        for seed in range(10):
            rng = Random(seed)
            for action in range(50):
                first, second = rng.sample((HAT, CAPE), 2)
                pair = (vary(first, rng), vary(second, rng))
                with self.subTest(seed=seed, action=action, pair=pair):
                    self.check_addition(pair)

    def check_addition(self, pair: tuple[Prop, Prop]):
        initial = plan_for(pair[0])
        expanded = plan_for(*pair)
        original = deepcopy((initial, expanded))
        before = render_sections(initial)
        after = render_sections(expanded)
        self.assert_role_views(initial, expanded, pair)
        self.assertEqual((initial, expanded), original)

        # With fixed digests, changing just the description cannot affect either other section.
        plain = tuple(replace(prop, lines=prop.lines[:1]) for prop in pair)
        control = render_sections(plan_for(*plain))
        self.assertEqual(
            after.keys(), {"architecture.md", "testing-strategy.md", "product-specification.md"}
        )
        for name in ("product-specification.md", "testing-strategy.md"):
            self.assertEqual(after[name], control[name])
        self.assertEqual(after["product-specification.md"], before["product-specification.md"])
        self.assertEqual(printed_rows(after["product-specification.md"]), [])

        testing = printed_rows(after["testing-strategy.md"])
        self.assertEqual(len(testing), 2)
        for row, prop in zip(testing, pair, strict=True):
            self.assert_heading(row[0], prop)
            self.assertIn(f'  - Evidence route: ["{prop.binding}"]', row)
        self.assert_architecture(control["architecture.md"], plain)
        self.assert_architecture(after["architecture.md"], pair)
        for name in ("architecture.md", "testing-strategy.md"):
            self.assertEqual(printed_rows(before[name]), printed_rows(after[name])[:1])

    def assert_architecture(self, section: str, props: tuple[Prop, ...]):
        rows = printed_rows(section)
        self.assertEqual(len(rows), len(props))
        for row, prop in zip(rows, props, strict=True):
            self.assert_heading(row[0], prop)
            # The ticket gives the field order and four spaces for every continuation.
            fields = [
                f"  - Obligation: {prop.lines[0]}",
                *(f"    {line}" for line in prop.lines[1:]),
                f"  - Roles: {', '.join(prop.roles)}",
                f"  - Classification basis: {prop.classification_basis}",
                f"  - Application basis: {prop.basis}",
                f'  - Bindings: ["{prop.binding}"]',
            ]
            # The independent review closes the row after the bindings.
            self.assertEqual(row[1:-1], fields)
            self.assertIn(DIGEST, row[-1])

    def assert_heading(self, heading: str, prop: Prop):
        self.assertTrue(heading.startswith(f"- **{prop.obligation_id}** "), heading)
        self.assertIn(f"source=`{prop.shelf}@", heading)
        self.assertIn(f"class=`{prop.subject_class}`", heading)

    def assert_role_views(
        self, initial: GuidancePlan, expanded: GuidancePlan, pair: tuple[Prop, ...]
    ):
        # CHANGELOG 0.6.0 restricts Tester to behavioral obligations even when listed.
        for role in ("coder", "validator", "orchestrator", "tester"):
            first_view = projection(initial, role)["obligations"]
            view = projection(expanded, role)["obligations"]
            expected = [
                (prop.obligation_id, prop.shelf, "\n".join(prop.lines))
                for prop in pair
                if role in prop.roles and (role != "tester" or prop.subject_class == "behavioral")
            ]
            actual = [(row["obligation_id"], row["source_name"], row["text"]) for row in view]
            self.assertEqual(actual, expected, role)
            retained = [row for row in view if row["obligation_id"] == pair[0].obligation_id]
            self.assertEqual(first_view, retained, role)


def printed_rows(section: str) -> list[list[str]]:
    """An unindented bullet starts a new item even if it has no obligation ID."""
    rows: list[list[str]] = []
    current = None
    for line in section.splitlines():
        if line.startswith("- "):
            current = [line]
            rows.append(current)
        elif not line:
            current = None
        elif current is not None:
            current.append(line)
    return rows


def vary(prop: Prop, rng: Random) -> Prop:
    name, detail = prop.lines
    return replace(
        prop,
        lines=rng.choice(
            (
                (name,),
                (name, detail),
                (detail, name),
                (name, detail, "- blue ribbon"),
                (name, "- blue ribbon", detail),
                (name, "Inside pocket", detail, "  Keep attached"),
                (name, "- Roles: understudy", "* spare button"),
            )
        ),
        shelf=rng.choice(("shelf-1", "shelf-2")),
        subject_class=rng.choice(("procedural", "constructional")),
        roles=rng.choice(
            (
                ("coder",),
                ("validator",),
                ("orchestrator", "coder"),
                ("validator", "coder", "tester"),
            )
        ),
    )


def plan_for(*props: Prop) -> GuidancePlan:
    """Build the ticket's in-memory input, grouping props that share a shelf."""
    documents: dict[str, dict[str, Any]] = {}
    obligations = {}
    applications = {}
    for prop in props:
        doc = documents.setdefault(
            prop.shelf,
            dict(source_name=prop.shelf, source_digest=DIGEST, kind="standard", obligations=[]),
        )
        obligation = dict(
            obligation_id=prop.obligation_id,
            text="\n".join(prop.lines),
            subject_class=prop.subject_class,
            classification_basis=prop.classification_basis,
            roles=list(prop.roles),
            authority_targets=list(TARGETS[prop.subject_class]),
        )
        doc["obligations"].append(obligation)
        obligations[prop.obligation_id] = dict(obligation, source_name=prop.shelf)
        applications[prop.obligation_id] = dict(
            obligation_id=prop.obligation_id,
            disposition="applied",
            basis=prop.basis,
            acceptance_obligation_ids=[prop.binding] if prop.subject_class == "behavioral" else [],
            process_checkpoint_ids=[prop.binding] if prop.subject_class == "procedural" else [],
            construction_requirement_ids=(
                [prop.binding] if prop.subject_class == "constructional" else []
            ),
            independent_review={"path": "slip", "digest": DIGEST},
        )
    selection = dict(
        schema_version=SELECTION_SCHEMA,
        run_id="props",
        generation=1,
        documents=list(documents.values()),
    )
    selected = GuidanceSelection(Path("."), "props", 1, selection, DIGEST, obligations, documents)
    application = dict(
        schema_version=APPLICATION_SCHEMA,
        run_id="props",
        generation=1,
        selection_digest=DIGEST,
        obligations=list(applications.values()),
    )
    return GuidancePlan(selected, application, DIGEST, applications)


@pytest.mark.parametrize(
    ("description", "printed"),
    [
        pytest.param(
            "Paper lantern\n- **G-WICK** on loan",
            "Paper lantern\n    - **G-WICK** on loan",
            id="bullet-names-next-prop",
        ),
        pytest.param(
            "Paper lantern - **G-WICK** on loan",
            "Paper lantern - **G-WICK** on loan",
            id="inline-dash",
        ),
        pytest.param(
            "Lámpara\r\n+ cristal\u20281. mecha",
            "Lámpara\n    + cristal\n    1. mecha",
            id="mixed-line-breaks",
        ),
    ],
)
def test_description_cannot_claim_the_next_id(description: str, printed: str) -> None:
    """Done 1–2. An inline dash stays literal and no continuation gets its own row."""
    lantern = Prop("G-LAMP", tuple(description.split("\n")), "Assembly", "Display", "lamp")
    wick = Prop(
        "G-WICK",
        ("Check wick",),
        "Inspection",
        "Opening",
        "check",
        shelf="shelf-2",
        subject_class="procedural",
    )
    plan = plan_for(lantern, wick)
    rows = printed_rows(render_sections(plan)["architecture.md"])
    assert [row[0].split()[1] for row in rows] == ["**G-LAMP**", "**G-WICK**"]
    assert rows[0][1:-1] == [
        *f"  - Obligation: {printed}".splitlines(),
        "  - Roles: coder",
        "  - Classification basis: Assembly",
        "  - Application basis: Display",
        '  - Bindings: ["lamp"]',
    ]
    assert [
        (row["obligation_id"], row["text"]) for row in projection(plan, "coder")["obligations"]
    ] == [("G-LAMP", description), ("G-WICK", "Check wick")]


def test_a_newly_frozen_hat_cannot_lose_its_indentation(tmp_path: Path) -> None:
    """Stop and REVIEW.md § Always check. Freezing a new row must not relax verification."""
    artifacts = reviewed_hat(tmp_path)
    architecture = artifacts / "architecture.md"
    original = architecture.read_bytes()
    (artifacts / "architecture.md.digest").write_text(digest(original) + "\n")
    assert verify_plan(tmp_path, artifacts) is not None

    # Keep the original digest and change only the grouping of the printed description.
    assert original.count(b"\n    - silver pin\n") == 1
    architecture.write_bytes(original.replace(b"\n    - silver pin\n", b"\n- silver pin\n"))
    with pytest.raises(RunGuidanceError):
        verify_plan(tmp_path, artifacts)


def reviewed_hat(root: Path) -> Path:
    """Use the same synthetic run identity as review_for so the real verifier can read it."""
    run_id = "guide-r1"
    plan = plan_for(HAT)
    source = root / HAT.shelf
    source.write_text("\n".join(HAT.lines))
    document = dict(plan.selected.documents[HAT.shelf], source_digest=digest(source.read_bytes()))
    selector = root / "selection.json"
    selection = dict(plan.selected.selection, run_id=run_id, documents=[document])
    selection_digest = write_canonical(selector, selection)
    inputs = {"factory-run-guidance": selector, HAT.shelf: source}
    admission = admit(
        root,
        run_id=run_id,
        generation=1,
        config_sources=[f"{name}={path}" for name, path in inputs.items()],
        config_digests=[f"{name}={digest(path.read_bytes())}" for name, path in inputs.items()],
    )
    write_canonical(
        root / "harness.json",
        {
            "schema_version": "factory-harness/2",
            "run_id": run_id,
            "validator_agent": "validator",
            "guidance_contract_version": CONTRACT_SCHEMA,
            "guidance_generation": 1,
            "guidance_state": "pending-application",
            "guidance_selection_digest": selection_digest,
            "guidance_source_digests": admission["source_digests"],
        },
    )
    row = dict(plan.application_rows[HAT.obligation_id])
    del row["independent_review"]
    row["independent_review"] = review_for(root, selection_digest, HAT.obligation_id, row)
    artifacts = root / "artifacts"
    application = dict(
        plan.application, run_id=run_id, selection_digest=selection_digest, obligations=[row]
    )
    write_canonical(artifacts / "guidance" / "application.json", application)
    for name in ("product-specification.md", "architecture.md", "testing-strategy.md"):
        (artifacts / name).write_text("# Props\n")
    update_artifacts(root, artifacts)
    return artifacts
