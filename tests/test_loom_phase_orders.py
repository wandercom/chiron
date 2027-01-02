"""U-chiron-965-1. Only applied behavior can supply agreement IDs.

A continuation promoted to a requirement, a lost note or a second rewrite
changing even one byte falsifies the corresponding contract below.
"""

from __future__ import annotations

import json
import random
import shutil
from pathlib import Path

import pytest

from harness import agreement_contract as agreement
from harness import phase_compiler, run_guidance
from tests import test_run_guidance as fixtures

PRODUCT = "product-specification.md"
TESTING = "testing-strategy.md"
ARCH = "architecture.md"
SECTIONS = {
    PRODUCT: ("SEMANTIC-UNION", "RUN-GUIDANCE"),
    TESTING: ("RUN-GUIDANCE-TESTING", "AGREEMENT-CONTRACT"),
    ARCH: ("RUN-GUIDANCE-ARCHITECTURE",),
}
FAMILIES = ["authored-product", "run-guidance"]
BULLETS = [("x\n- **G-A**", "G-A"), ("Twill\n- **G-WEFT** blue | gold ", "G-WEFT")]


def prepare(folder: Path, selected: dict[str, str]) -> Path:
    root = folder / "run"
    root.mkdir()
    selector, sources, data = fixtures.selected_documents(folder)
    standard = data["documents"][-1]
    template = standard["obligations"][0]
    standard["obligations"] = [
        dict(template, obligation_id=key, text=text) for key, text in selected.items()
    ]
    data["documents"] = [standard]
    source = sources["security-standard"]
    source.write_text("\n".join(selected.values()))
    standard["source_digest"] = fixtures.digest(source.read_bytes())
    fixtures.write_canonical(selector, data)
    inputs = {"factory-run-guidance": selector, "security-standard": source}
    admission = run_guidance.admit(
        root,
        run_id="guide-r1",
        generation=1,
        config_sources=[f"{key}={path}" for key, path in inputs.items()],
        config_digests=[
            f"{key}={fixtures.digest(path.read_bytes())}" for key, path in inputs.items()
        ],
    )
    digest = admission["selection_digest"]
    fixtures.write_canonical(
        root / "harness.json",
        {
            "schema_version": "factory-harness/2",
            "run_id": "guide-r1",
            "validator_agent": "codex",
            "guidance_contract_version": run_guidance.CONTRACT_SCHEMA,
            "guidance_generation": 1,
            "guidance_state": "pending-application",
            "guidance_selection_digest": digest,
            "guidance_source_digests": admission["source_digests"],
            "agreement_contract_version": agreement.CONTRACT_SCHEMA,
            "agreement_requirement_region_families": FAMILIES,
        },
    )
    artifacts = root / "artifacts"
    rows = []
    for key in selected:
        row = {
            "obligation_id": key,
            "disposition": "applied",
            "basis": "The pattern is visible in the exported cloth.",
            "acceptance_obligation_ids": [f"accept-{key.lower()}"],
            "process_checkpoint_ids": [],
            "construction_requirement_ids": [],
        }
        row["independent_review"] = fixtures.review_for(root, digest, key, row)
        rows.append(row)
    fixtures.write_canonical(
        artifacts / "guidance/application.json",
        {
            "schema_version": run_guidance.APPLICATION_SCHEMA,
            "run_id": "guide-r1",
            "generation": 1,
            "selection_digest": digest,
            "obligations": rows,
        },
    )
    (artifacts / PRODUCT).write_text("# Product\n\n- **R1.1** Keep explicit root selection.\n")
    (artifacts / ARCH).write_text("# Architecture\n")
    (artifacts / TESTING).write_text("# Testing Strategy\n")
    run_guidance.update_artifacts(root, artifacts)
    return artifacts


def assert_stored(artifacts: Path, selected: dict[str, str]) -> None:
    retained = json.loads((artifacts.parent / "guidance/selection.json").read_bytes())
    assert [
        (row["obligation_id"], row["text"])
        for document in retained["documents"]
        for row in document["obligations"]
    ] == list(selected.items())
    application = json.loads((artifacts / "guidance/application.json").read_bytes())
    assert [(r["obligation_id"], r["disposition"]) for r in application["obligations"]] == [
        (key, "applied") for key in selected
    ]


def assert_membership(artifacts: Path, selected: dict[str, str]) -> None:
    spec = artifacts / PRODUCT
    regions = agreement.derive_regions(spec, FAMILIES)
    assert [(r.family, sorted(key for key, _ in r.requirements)) for r in regions] == [
        ("authored-product", ["R1.1"]),
        ("run-guidance", sorted(selected)),
    ]
    lines = spec.read_text().splitlines()
    for key, text in selected.items():
        first, *rest = text.splitlines()
        start = lines.index(f"- **{key}** {first}")
        for offset, value in enumerate(rest, 1):
            line = lines[start + offset]
            assert line.startswith(" ") and line.strip() == value.strip()


def bind_inventory(artifacts: Path, ids: list[str]) -> None:
    root = artifacts.parent
    evidence = root / "evidence/agreement/routes.txt"
    evidence.parent.mkdir(exist_ok=True)
    expected = {"authored-product": ["R1.1"], "run-guidance": ids}
    evidence.write_text("\n".join(["R1.1", *ids]) + "\n")
    ref = fixtures.reference(root, evidence)
    regions = []
    entries = []
    for region in agreement.derive_regions(artifacts / PRODUCT, FAMILIES):
        requirements = []
        for key in expected[region.family]:
            requirements.append({
                "requirement_id": key,
                "criticality": "critical",
                "derivation": "mechanical",
                "derivation_evidence": ref,
                "basis": f"One export path recorded in {ref['digest']}.",
                "limitations": [],
                "participants": [f"path-{key.lower().replace('.', '-')}"],
            })
            entries.append({
                "requirement_id": key,
                "single_path_basis": f"Inventory {ref['digest']} binds one export path.",
                "shared_authority": None,
                "semantic_residue": None,
                "agreement_oracle": None,
                "producer_mismatch": None,
                "consumer_mismatch": None,
                "axes": [],
            })
        regions.append({
            "family": region.family,
            "region_digest": region.region_digest,
            "requirements": requirements,
        })
    digest = fixtures.write_canonical(
        artifacts / "agreement/participant-inventory.json",
        {
            "schema_version": agreement.INVENTORY_SCHEMA,
            "run_id": "guide-r1",
            "requirement_regions": regions,
        },
    )
    fixtures.write_canonical(
        artifacts / "agreement/contract.json",
        {
            "schema_version": agreement.CONTRACT_SCHEMA,
            "run_id": "guide-r1",
            "participant_inventory_digest": digest,
            "entries": entries,
        },
    )


@pytest.mark.parametrize("text", [
    *(case[0] for case in BULLETS),
    "x - **G-A**", "x\n  - **G-A**", "x\nplain", "blue | gold", "blue ",
    "x\nblue | gold ", "x\n- ordinary", "x",
])
def test_free_text_cannot_add_requirements(tmp_path: Path, text: str) -> None:
    selected = {"G-WARP": text}
    artifacts = prepare(tmp_path, selected)
    assert_stored(artifacts, selected)
    assert_membership(artifacts, selected)
    fixtures._write_closed_semantic_union(artifacts, artifacts / PRODUCT)
    bind_inventory(artifacts, list(selected))
    check_generation(artifacts, selected)


@pytest.mark.parametrize(("text", "phantom"), BULLETS)
def test_phantom_inventory_is_rejected(tmp_path: Path, text: str, phantom: str) -> None:
    artifacts = prepare(tmp_path, {"G-WARP": text})
    fixtures._write_closed_semantic_union(artifacts, artifacts / PRODUCT)
    bind_inventory(artifacts, ["G-WARP", phantom])
    accepted = []
    for operation in (phase_compiler.update, phase_compiler.verify):
        try:
            operation(artifacts.parent, artifacts)
        except RuntimeError as error:
            assert type(error).__name__ == "AgreementContractError"
            assert "membership" in str(error) and "run-guidance" in str(error)
        else:
            accepted.append(operation.__name__)
    assert not accepted, f"Phantom {phantom} accepted by {accepted}"


def check_generation(artifacts: Path, selected: dict[str, str]) -> dict[str, bytes]:
    phase_compiler.update(artifacts.parent, artifacts)
    first = {name: (artifacts / name).read_bytes() for name in SECTIONS}
    phase_compiler.verify(artifacts.parent, artifacts)
    assert_membership(artifacts, selected)
    assert_stored(artifacts, selected)
    phase_compiler.update(artifacts.parent, artifacts)
    assert first == {name: (artifacts / name).read_bytes() for name in SECTIONS}
    phase_compiler.verify(artifacts.parent, artifacts)
    return first


def scenario(seed: int) -> tuple[dict[str, str], dict[str, list[str]]]:
    rng = random.Random(seed)
    selected = {"G-WARP": BULLETS[seed % 2][0]}
    notes = {name: [] for name in SECTIONS}
    for step in range(50):
        action = rng.choices(
            ["select", "revise", "remove", "note", "move"], weights=[3, 3, 2, 5, 2]
        )[0]
        name = rng.choice(list(notes))
        key = f"G-YARN-{rng.randrange(8)}"
        if action == "select":
            selected[key] = f"Thread {step} | blue "
        elif action == "revise":
            selected[key] = f"Stripe {step} - **G-INLINE**"
        elif action == "remove":
            selected.pop(key, None)
        elif action == "note":
            notes[name].append(f"Handwritten {seed}/{step} | amber")
        else:
            rng.shuffle(notes[name])
    return dict(sorted(selected.items())), notes


def reorder(path: Path, reverse: bool) -> None:
    document = path.read_text()
    blocks = []
    for section in SECTIONS[path.name]:
        begin = f"<!-- FACTORY-{section}:BEGIN -->"
        end = f"<!-- FACTORY-{section}:END -->"
        assert document.count(begin) == document.count(end) == 1
        before, _, remainder = document.partition(begin)
        body, _, after = remainder.partition(end)
        blocks.append(begin + body + end)
        document = before + after
    if reverse:
        blocks.reverse()
    parts = [document.strip(), *blocks]
    path.write_text("\n\n".join(parts) + "\n")


@pytest.mark.parametrize("seed", range(1, 11))
def test_phase_order_preserves_notes_and_sections(tmp_path: Path, seed: int) -> None:
    selected, notes = scenario(seed)
    # Exercise the entire ordering path even on a base that rejects the faithful inventory.
    for label, text in (("inline", "x - **G-A**"), ("multiline", selected["G-WARP"])):
        folder = tmp_path / label
        folder.mkdir()
        check_orders(folder, seed, {**selected, "G-WARP": text}, notes)


def check_orders(
    folder: Path, seed: int, selected: dict[str, str], notes: dict[str, list[str]]
) -> None:
    artifacts = prepare(folder, selected)
    for name, lines in notes.items():
        path = artifacts / name
        path.write_text("\n".join([*lines, path.read_text()]))
    fixtures._write_closed_semantic_union(artifacts, artifacts / PRODUCT)
    bind_inventory(artifacts, list(selected))
    assert_stored(artifacts, selected)
    phase_compiler.update(artifacts.parent, artifacts)
    expected = {name: (artifacts / name).read_bytes() for name in SECTIONS}
    for name, sections in SECTIONS.items():
        for section in sections:
            for boundary in ("BEGIN", "END"):
                marker = f"<!-- FACTORY-{section}:{boundary} -->".encode()
                assert expected[name].count(marker) == 1
    # Each copy reverses one or both pairs of generated sections.
    orders = [(True, False), (False, True), (True, True)]
    for copy, order in enumerate(random.Random(seed).sample(orders, 2)):
        root = shutil.copytree(artifacts.parent, folder / f"copy-{copy}")
        for name, reverse in zip((PRODUCT, TESTING), order, strict=True):
            reorder(root / "artifacts" / name, reverse)
        actual = check_generation(root / "artifacts", selected)
        for name, lines in notes.items():
            assert actual[name].decode().splitlines()[:len(lines)] == lines
        assert actual == expected
