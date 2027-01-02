"""An invalid requirement blocks completion without erasing earned item credit."""

import json
from dataclasses import replace
from random import Random

import pytest

from factory_core.checklist import ChecklistItemResult, ChecklistReport, verify_checklist
from factory_core.evidence import EvidenceIntegrity
from factory_core.manifest import digest_obj

BLANK = "checklist-required-item-id-missing"
DUPLICATE = "checklist-required-item-duplicate"
FOLIOS = ("folio-1", "folio-l")


def _pass(item_id: str, recorded_at: int) -> ChecklistItemResult:
    item = ChecklistItemResult(
        id=item_id, passed=True, detail=f"read {item_id}", recorded_at=recorded_at
    )
    body = item.authority_body("shelf")
    return replace(item, evidence=EvidenceIntegrity(body=body, claimed_digest=digest_obj(body)))


def _assert_report(
    report: ChecklistReport,
    *,
    credit: tuple[str, ...],
    gaps: tuple[str, ...],
    issues: tuple[str, ...],
    satisfied: bool,
) -> None:
    display = json.loads(json.dumps(report.to_dict()))
    assert report.satisfied is satisfied
    assert report.integrity_issues == issues
    assert sorted(report.satisfied_item_ids) == sorted(credit)
    assert sorted(report.gaps) == sorted(gaps)
    assert report.failures == ()

    assert display["satisfied"] is satisfied
    assert display["integrity_issues"] == list(issues)
    assert sorted(display["satisfied_item_ids"]) == sorted(credit)
    assert sorted(display["gaps"]) == sorted(gaps)
    assert display["failures"] == []


@pytest.mark.parametrize("blank", [" ", "", "\t\n"])
def test_blank_alone_cannot_complete_an_empty_report(blank: str) -> None:
    report = verify_checklist([blank], [], "shelf")
    _assert_report(report, credit=(), gaps=(), issues=(BLANK,), satisfied=False)


@pytest.mark.parametrize("seed", range(10))
@pytest.mark.parametrize(
    ("pending", "gaps", "issues"),
    [
        ("index", ("checklist-item-missing:index",), ()),
        (" ", (), (BLANK,)),
    ],
    ids=["named", "blank"],
)
def test_pending_requirement_survives_staged_and_batch_passes(
    seed: int, pending: str, gaps: tuple[str, ...], issues: tuple[str, ...]
) -> None:
    """One folio cannot credit its lookalike, and both cannot clear the third obligation."""
    rng = Random(seed)
    first, second = rng.sample(FOLIOS, 2)
    required = [*FOLIOS, pending]
    if seed:
        rng.shuffle(required)
    staged = [_pass(first, rng.randint(1, 100))]
    partial = verify_checklist(required, staged, "shelf")
    staged.append(_pass(second, rng.randint(101, 200)))
    complete_pair = verify_checklist(required, staged, "shelf")
    batch = verify_checklist(required, list(reversed(staged)), "shelf")

    for report in (complete_pair, batch):
        _assert_report(report, credit=FOLIOS, gaps=gaps, issues=issues, satisfied=False)
    _assert_report(
        partial,
        credit=(first,),
        gaps=(*gaps, f"checklist-item-missing:{second}"),
        issues=issues,
        satisfied=False,
    )


def test_padding_preserves_credit_but_cannot_disguise_a_duplicate() -> None:
    results = [_pass("folio-1", 1), _pass("folio-l", 2)]
    required = [" folio-1 ", "\tfolio-l "]
    valid = verify_checklist(required, results, "shelf")
    _assert_report(valid, credit=FOLIOS, gaps=(), issues=(), satisfied=True)

    duplicate = verify_checklist([*required, "folio-1"], results, "shelf")
    assert duplicate.satisfied is False
    assert duplicate.integrity_issues == (DUPLICATE,)


def test_unevidenced_lookalike_cannot_borrow_credit() -> None:
    uncited = replace(_pass("folio-l", 2), evidence=None)
    report = verify_checklist(FOLIOS, [_pass("folio-1", 1), uncited], "shelf")
    _assert_report(
        report,
        credit=("folio-1",),
        gaps=("checklist-item-evidence-missing:folio-l",),
        issues=(),
        satisfied=False,
    )
