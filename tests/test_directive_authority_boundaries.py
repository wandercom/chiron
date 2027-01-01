"""S-chiron-252-1 regression tests for citation integrity and human engagement."""

import pytest

from factory_core import directive_authority as da
from factory_core.engagement import IRREVERSIBLE, EngagementError


@pytest.mark.parametrize(
    ("utterance_id", "digest"),
    [
        pytest.param("", "sha256:abc", id="empty-id"),
        pytest.param(" \t ", "sha256:abc", id="blank-id"),
        pytest.param("h1", " \t ", id="blank-digest"),
    ],
)
def test_citation_rejects_blank_fields(utterance_id: str, digest: str) -> None:
    with pytest.raises(da.DirectiveAuthorityError):
        da.Utterance(
            utterance_id=utterance_id,
            speaker=da.SPEAKER_HUMAN,
            position=1,
            line_digest=digest,
        )


def statement(utterance_id: str, position: int, digest: str) -> da.Utterance:
    return da.Utterance(
        utterance_id=utterance_id,
        speaker=da.SPEAKER_AGENT,
        position=position,
        line_digest=digest,
        surfaced=True,
    )


def reply(position: int, references: tuple[str, ...] = ()) -> da.Utterance:
    return da.Utterance(
        utterance_id="h1",
        speaker=da.SPEAKER_HUMAN,
        position=position,
        line_digest="sha256:ccc",
        references=references,
    )


@pytest.mark.parametrize(
    ("position", "references", "tier", "allowed"),
    [
        pytest.param(2, ("a2",), da.DISCLOSED, False, id="earlier-matching"),
        pytest.param(3, ("a2",), da.DISCLOSED, False, id="same-position"),
        pytest.param(4, ("a1",), da.DISCLOSED, False, id="later-unrelated"),
        pytest.param(4, ("a2",), da.ENGAGED, True, id="later-matching"),
        pytest.param(4, ("a1", "a2"), da.ENGAGED, True, id="later-matching-second"),
    ],
)
def test_only_a_later_matching_reference_establishes_engagement(
    position: int, references: tuple[str, ...], tier: str, allowed: bool
) -> None:
    other = statement("a1", 1, "sha256:aaa")
    target = statement("a2", 3, "sha256:bbb")
    transcript = [other, target, reply(position, references)]

    authority = da.derive(target, transcript)
    assert authority.tier == tier
    verdict = da.authorizes(authority, reversibility=IRREVERSIBLE, critical=False)
    assert verdict.allowed is allowed
    if not allowed:
        assert verdict.outcome == "escalate"


def test_stated_authority_cannot_bypass_reversibility_validation() -> None:
    authority = da.derive(reply(1))
    assert authority.tier == da.STATED
    with pytest.raises(EngagementError):
        da.authorizes(authority, reversibility="unknown", critical=False)


def test_receipt_sorting_keeps_each_digest_with_its_citation() -> None:
    """Copying the first digest or sorting IDs alone would misattribute evidence."""
    disclosed = da.derive(statement("a1", 1, "sha256:aaa"))
    stated = da.derive(reply(2))

    rows = da.receipts([disclosed, stated])
    assert [(row["utterance_id"], row["line_digest"]) for row in rows] == [
        ("h1", "sha256:ccc"),
        ("a1", "sha256:aaa"),
    ]
