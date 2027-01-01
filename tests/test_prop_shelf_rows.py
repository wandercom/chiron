"""U-chiron-3791-1. Only a selected obligation may start an architecture row.

The ticket supplies the literal hat example. For additions, the selected items
in order are the inventory, and each role gets its own subsequence of that list.
The review finding also requires fresh derivation even for frozen artifacts.
"""

from copy import deepcopy
from dataclasses import dataclass, replace
from pathlib import Path
from random import Random
from time import perf_counter
from unittest import TestCase

import pytest

from harness import run_guidance as guidance
from tests.test_run_guidance import digest, review_for, write_canonical

ARCH = "architecture.md"
TESTING = "testing-strategy.md"
PRODUCT = "product-specification.md"
DIGEST = "sha256:" + "0" * 64


@dataclass(frozen=True)
class Prop:
    key: str
    shelf: str
    text: str
    subject: str
    roles: tuple[str, ...]
    classification: str
    basis: str
    binding: str
    disposition: str = "applied"


HAT = Prop(
    key="G-HAT",
    shelf="shelf-1",
    text="Felt hat\n- silver pin",
    subject="constructional",
    roles=("coder",),
    classification="Trim",
    basis="Stock",
    binding="hat",
)
CAPE = Prop(
    key="G-CAPE",
    shelf="shelf-2",
    text="Fold cape\n- check clasp",
    subject="procedural",
    roles=("validator",),
    classification="Packing",
    basis="Dispatch",
    binding="fold",
)


def test_pin_belongs_to_the_hat_obligation() -> None:
    """Regression. A column-zero pin would take all four following labels."""
    plan = _plan(HAT)
    architecture = guidance.render_sections(plan)[ARCH]
    assert (
        "  - Obligation: Felt hat\n"
        "    - silver pin\n"
        "  - Roles: coder\n"
        "  - Classification basis: Trim\n"
        "  - Application basis: Stock\n"
        '  - Bindings: ["hat"]\n'
    ) in architecture
    assert [line.split()[1] for line in architecture.splitlines() if line.startswith("- ")] == [
        "**G-HAT**"
    ]
    _check_view(plan, "coder", HAT)


def test_single_line_rows_keep_their_layout_and_order() -> None:
    """A plain row must not gain indentation, move or inherit another row's fields."""
    plain = replace(HAT, text="Felt hat")
    fold = replace(CAPE, text="Fold cape")
    rows = _rows(guidance.render_sections(_plan(plain, fold))[ARCH])
    _check_fields(rows, (plain, fold))
    assert rows[:1] == _rows(guidance.render_sections(_plan(plain))[ARCH])


def test_every_continuation_stays_inside_the_field() -> None:
    """Indenting just the first bullet, trimming or treating a label as real loses text."""
    plain = replace(HAT, text="Felt hat")
    control = guidance.render_sections(_plan(plain, replace(CAPE, text="Fold cape")))[ARCH]
    cape = replace(
        CAPE, text="Fold cape\nplain note  \n- **G-CLASP**\n  * satin\n- Roles: coder\nlast fold"
    )
    plan = _plan(plain, cape)
    architecture = guidance.render_sections(plan)[ARCH]
    field = "  - Obligation: Fold cape\n  - Roles: validator\n"
    assert control.count(field) == 1
    assert architecture == control.replace(
        field,
        "  - Obligation: Fold cape\n"
        "    plain note  \n"
        "    - **G-CLASP**\n"
        "      * satin\n"
        "    - Roles: coder\n"
        "    last fold\n"
        "  - Roles: validator\n",
    )
    _check_view(plan, "validator", cape)


def test_formatting_is_local_to_architecture() -> None:
    """A shared text rewrite would alter the source, a role view or another section."""
    cue = Prop(
        key="G-CUE",
        shelf="shelf-2",
        text="Show cue\n- light",
        subject="behavioral",
        roles=("coder", "tester"),
        classification="Display",
        basis="Visible",
        binding="show",
    )
    unused = replace(CAPE, roles=("coder",), disposition="not-applicable")
    control = guidance.render_sections(
        _plan(replace(HAT, text="Felt hat"), replace(unused, text="Fold cape"), cue)
    )
    plan = _plan(HAT, unused, cue)
    original = deepcopy(plan)
    sections = guidance.render_sections(plan)
    assert set(sections) == {ARCH, PRODUCT, TESTING}
    assert sections[PRODUCT] == control[PRODUCT] == guidance.render_sections(_plan(cue))[PRODUCT]
    assert sections[TESTING] == control[TESTING]
    assert "- **G-CUE** Show cue\n  - light\n" in sections[PRODUCT]
    assert "G-CUE" not in sections[ARCH]
    assert "- **G-CAPE**" in sections[ARCH]
    _check_view(plan, "tester", cue)
    _check_view(plan, "coder", HAT, cue)
    assert plan == original


class TestShelfAdditions(TestCase):
    def test_seeded_additions_preserve_rows_and_eligible_views(self) -> None:
        """Adding an item must not overwrite, reorder, relabel or expose the first."""
        started = perf_counter()
        for seed in range(10):
            rng = Random(seed)
            for action in range(50):
                first, second = (_draw(prop, rng) for prop in rng.sample((HAT, CAPE), 2))
                with self.subTest(seed=seed, action=action):
                    before, original_views = _observe(first)
                    after, expanded_views = _observe(first, second)
                    for name in (ARCH, TESTING):
                        assert after[name][:1] == before[name], name
                    for role in first.roles:
                        assert expanded_views[role][:1] == original_views[role], role
                    _check_fields(after[ARCH], (first, second))
        assert perf_counter() - started < 30


def _draw(prop: Prop, rng: Random) -> Prop:
    lines = prop.text.splitlines()
    rng.shuffle(lines)
    return replace(
        prop,
        text="\n".join(lines),
        shelf=rng.choice(("shelf-1", "shelf-2")),
        subject=rng.choice(("constructional", "procedural")),
        roles=rng.choice(
            (
                ("coder",),
                ("validator",),
                ("orchestrator", "coder"),
                ("validator", "orchestrator", "coder"),
            )
        ),
    )


def _observe(*props: Prop) -> tuple[dict[str, list[list[str]]], dict[str, list[dict]]]:
    plan = _plan(*props)
    original = deepcopy(plan)
    sections = guidance.render_sections(plan)
    views = {}
    for role in ("coder", "validator", "orchestrator", "tester"):
        views[role] = _check_view(plan, role, *(p for p in props if role in p.roles))
    assert plan == original
    assert all(p.key not in sections[PRODUCT] for p in props)
    printed = {name: _rows(sections[name]) for name in (ARCH, TESTING)}
    for name, rows in printed.items():
        assert len(rows) == len(props)
        for row, prop in zip(rows, props, strict=True):
            assert row[0].startswith(f"- **{prop.key}** ")
            assert f"source=`{prop.shelf}@" in row[0]
            assert f"class=`{prop.subject}`" in row[0]
            if name == TESTING:
                assert row[1:] == [
                    f'  - Evidence route: ["{prop.binding}"]',
                    "  - Evidence class: `applied`",
                ]
    return printed, views


def _rows(section: str) -> list[list[str]]:
    return [block.splitlines() for block in section.split("\n\n") if block.startswith("- ")]


def _check_fields(rows: list[list[str]], props: tuple[Prop, ...]) -> None:
    for row, prop in zip(rows, props, strict=True):
        assert row[0].startswith(f"- **{prop.key}** ")
        first, *rest = prop.text.splitlines()
        assert row[1:] == [
            f"  - Obligation: {first}",
            *(f"    {line}" for line in rest),
            f"  - Roles: {', '.join(prop.roles)}",
            f"  - Classification basis: {prop.classification}",
            f"  - Application basis: {prop.basis}",
            f'  - Bindings: ["{prop.binding}"]',
            f"  - Independent review: `{DIGEST}`",
        ]


def _check_view(plan: guidance.GuidancePlan, role: str, *eligible: Prop) -> list[dict]:
    rows = guidance.projection(plan, role)["obligations"]
    assert [(row["obligation_id"], row["source_name"], row["text"]) for row in rows] == [
        (prop.key, prop.shelf, prop.text) for prop in eligible
    ]
    return rows


def _plan(*props: Prop, run_id: str = "props") -> guidance.GuidancePlan:
    documents: dict[str, dict] = {}
    obligations = {}
    rows = {}
    for prop in props:
        doc = documents.setdefault(
            prop.shelf,
            dict(source_name=prop.shelf, source_digest=DIGEST, kind="standard", obligations=[]),
        )
        obligation = dict(
            obligation_id=prop.key,
            text=prop.text,
            subject_class=prop.subject,
            classification_basis=prop.classification,
            roles=list(prop.roles),
            authority_targets=list(guidance.TARGETS[prop.subject]),
        )
        doc["obligations"].append(obligation)
        obligations[prop.key] = dict(obligation, source_name=prop.shelf)
        bindings = [prop.binding] if prop.disposition == "applied" else []
        rows[prop.key] = dict(
            obligation_id=prop.key,
            disposition=prop.disposition,
            basis=prop.basis,
            acceptance_obligation_ids=bindings if prop.subject == "behavioral" else [],
            process_checkpoint_ids=bindings if prop.subject == "procedural" else [],
            construction_requirement_ids=bindings if prop.subject == "constructional" else [],
            independent_review={"path": "slip", "digest": DIGEST},
        )
    selection = dict(
        schema_version=guidance.SELECTION_SCHEMA,
        run_id=run_id,
        generation=1,
        documents=list(documents.values()),
    )
    selected = guidance.GuidanceSelection(
        Path("."), run_id, 1, selection, DIGEST, obligations, documents
    )
    application = dict(
        schema_version=guidance.APPLICATION_SCHEMA,
        run_id=run_id,
        generation=1,
        selection_digest=DIGEST,
        obligations=list(rows.values()),
    )
    return guidance.GuidancePlan(selected, application, DIGEST, rows)


@pytest.mark.parametrize("digest_state", ["absent", "empty", "stale", "matches-old"])
def test_old_indentation_fails_fresh_verification(tmp_path: Path, digest_state: str) -> None:
    """Regression (C1, W9). A frozen version must not excuse a detached bullet."""
    root, artifacts = _admit_hat(tmp_path)
    path = artifacts / ARCH
    guidance.update_artifacts(root, artifacts)
    fresh = path.read_bytes()
    marker = artifacts / "architecture.md.digest"
    if digest_state != "absent":
        marker.write_text("" if digest_state == "empty" else digest(fresh) + "\n")
    assert guidance.verify_plan(root, artifacts) is not None
    assert guidance.assessment_state(root, artifacts)["state"] == "routing-verified"

    # Restore only the old layout. Leave the fresh digest behind in the stale case.
    detached = fresh.replace(b"\n    - silver pin\n", b"\n- silver pin\n")
    assert detached.count(b"\n- silver pin\n") == 1
    path.write_bytes(detached)
    if digest_state == "matches-old":
        marker.write_text(digest(detached) + "\n")
    assessment = guidance.assessment_state(root, artifacts)
    with pytest.raises(guidance.RunGuidanceError):
        guidance.verify_plan(root, artifacts)
    assert assessment["state"] == "noncompliant"
    if digest_state != "absent":
        with pytest.raises(guidance.RunGuidanceError):
            guidance.update_artifacts(root, artifacts)
    assert path.read_bytes() == detached


def _admit_hat(folder: Path) -> tuple[Path, Path]:
    # Use the run ID of the repository's independent review fixture.
    plan = _plan(HAT, run_id="guide-r1")
    root = folder / "run"
    root.mkdir()
    source = folder / "shelf-1.md"
    source.write_text(HAT.text)
    doc = dict(plan.selected.documents[HAT.shelf], source_digest=digest(source.read_bytes()))
    selector = folder / "selection.json"
    write_canonical(selector, dict(plan.selected.selection, documents=[doc]))
    inputs = {guidance.RESERVED_SOURCE: selector, HAT.shelf: source}
    admitted = guidance.admit(
        root,
        run_id=plan.selected.run_id,
        generation=1,
        config_sources=[f"{name}={path}" for name, path in inputs.items()],
        config_digests=[f"{name}={digest(path.read_bytes())}" for name, path in inputs.items()],
    )
    selected = admitted["selection_digest"]
    write_canonical(
        root / "harness.json",
        {
            "schema_version": "factory-harness/2",
            "run_id": plan.selected.run_id,
            "validator_agent": "shelf-validator",
            "guidance_contract_version": guidance.CONTRACT_SCHEMA,
            "guidance_generation": 1,
            "guidance_state": "pending-application",
            "guidance_selection_digest": selected,
            "guidance_source_digests": admitted["source_digests"],
        },
    )
    artifacts = root / "artifacts"
    row = dict(plan.application_rows[HAT.key])
    row.pop("independent_review")
    row["independent_review"] = review_for(root, selected, HAT.key, row)
    write_canonical(
        artifacts / "guidance/application.json",
        dict(plan.application, selection_digest=selected, obligations=[row]),
    )
    for name in (ARCH, PRODUCT, TESTING):
        (artifacts / name).write_text("# Props\n")
    return root, artifacts
