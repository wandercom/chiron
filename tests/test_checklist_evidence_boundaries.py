"""S-chiron-265-1 requires exact observation binding and accurate checklist reports."""

from __future__ import annotations

from dataclasses import replace

from factory_core.checklist import ChecklistItemResult, verify_checklist
from factory_core.evidence import EvidenceIntegrity
from factory_core.manifest import digest_obj

SUBJECT = digest_obj({"candidate": "alpha"})


def _passing_item(item_id: str, recorded_at: int) -> ChecklistItemResult:
    # Bind the canonical ID and both observation fields independently of the verifier.
    detail = f"All samples matched for {item_id}"
    body = {
        "checklist_item_id": item_id,
        "subject_digest": SUBJECT,
        "passed": True,
        "detail": detail,
        "recorded_at": recorded_at,
    }
    return ChecklistItemResult(
        id=item_id,
        passed=True,
        detail=detail,
        recorded_at=recorded_at,
        evidence=EvidenceIntegrity(body=body, claimed_digest=digest_obj(body)),
    )


def test_serialized_result_preserves_observation_detail_and_timestamp() -> None:
    result = _passing_item("checks", 17).to_dict()

    assert result["detail"] == "All samples matched for checks"
    assert result["recorded_at"] == 17


def test_padded_ids_match_independently_bound_observations() -> None:
    build = replace(_passing_item("build", 11), id=" BUILD\t")
    checks = _passing_item("checks", 17)
    report = verify_checklist(("build", " Checks "), (build, checks), SUBJECT)

    assert report.satisfied is True
    assert report.satisfied_item_ids == ("build", "checks")
    assert report.integrity_issues == ()
    assert report.gaps == ()
    assert report.reports == ()


def _assert_rejected(item: ChecklistItemResult, issue: str, subject: str = SUBJECT) -> None:
    report = verify_checklist(("build",), (item,), subject)

    assert issue in report.integrity_issues
    assert report.satisfied is False
    assert report.satisfied_item_ids == ()


def test_changed_detail_cannot_reuse_evidence() -> None:
    changed = replace(_passing_item("build", 11), detail="One sample matched")
    _assert_rejected(changed, "checklist-item-evidence-subject-mismatch:build")


def test_changed_timestamp_cannot_reuse_evidence() -> None:
    changed = replace(_passing_item("build", 11), recorded_at=12)
    _assert_rejected(changed, "checklist-item-evidence-subject-mismatch:build")


def test_mixed_report_preserves_valid_credit_and_all_defects() -> None:
    changed = replace(_passing_item("build", 11), recorded_at=12)
    results = (changed, _passing_item("checks", 17), _passing_item("extra", 23))
    report = verify_checklist(("build", "checks", "review"), results, SUBJECT)

    assert report.satisfied is False
    assert report.satisfied_item_ids == ("checks",)
    assert "checklist-item-evidence-subject-mismatch:build" in report.integrity_issues
    assert "checklist-item-missing:review" in report.gaps
    assert report.reports == ("checklist-item-outside-definition:extra",)


def test_wrong_subject_cannot_earn_credit() -> None:
    other = digest_obj({"candidate": "beta"})
    _assert_rejected(
        _passing_item("build", 11), "checklist-item-evidence-subject-mismatch:build", other
    )


def test_tampered_digest_cannot_earn_credit() -> None:
    item = _passing_item("build", 11)
    assert item.evidence is not None
    tampered = replace(item.evidence, claimed_digest=digest_obj({"unrelated": True}))
    _assert_rejected(
        replace(item, evidence=tampered), "checklist-item-evidence-digest-mismatch:build"
    )


def test_duplicate_normalized_requirements_block_satisfaction() -> None:
    report = verify_checklist(("build", " BUILD "), (_passing_item("build", 11),), SUBJECT)

    assert "checklist-required-item-duplicate" in report.integrity_issues
    assert report.satisfied is False


def test_blank_result_id_blocks_an_otherwise_complete_checklist() -> None:
    blank = replace(_passing_item("", 17), id=" \t ")
    report = verify_checklist(("build",), (_passing_item("build", 11), blank), SUBJECT)

    assert "checklist-item-id-missing" in report.integrity_issues
    assert report.satisfied is False


def test_unknown_item_is_reported_and_cannot_fill_a_gap() -> None:
    report = verify_checklist(("build",), (_passing_item("extra", 17),), SUBJECT)

    assert "checklist-item-outside-definition:extra" in report.reports
    assert "checklist-item-missing:build" in report.gaps
    assert report.satisfied_item_ids == ()
    assert report.satisfied is False


def test_unknown_item_notice_does_not_block_a_complete_checklist() -> None:
    results = (_passing_item("build", 11), _passing_item("extra", 17))
    report = verify_checklist(("build",), results, SUBJECT)

    assert report.satisfied is True
    assert report.satisfied_item_ids == ("build",)
    assert report.reports == ("checklist-item-outside-definition:extra",)
    assert report.gaps == ()
    assert report.integrity_issues == ()
