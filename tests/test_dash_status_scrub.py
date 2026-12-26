"""Scrubbing of Dash status summaries.

Oracle: Dash status contract ``scrub`` rules. All values are obviously fake.
Authority: normative.
"""

from __future__ import annotations

import pytest

from harness import dash_status

FAKE_PATH = "/tmp/factory-dash-fixture/secret.txt"
FAKE_HOME_PATH = "~/factory-dash-fixture/token.txt"
FAKE_URL = "https://example.invalid/dash-fixture/status"
FAKE_EMAIL = "fixture.user@example.invalid"
FAKE_PEM = (
    "-----BEGIN FAKE KEY-----\n"
    "ZmFrZS1wZW0tYmxvY2stZm9yLWRhcy10ZXN0cw==\n"
    "-----END FAKE KEY-----"
)
FAKE_OPAQUE = "abcdEFGHijklMNOP1234qrstUVWX"
ORDINARY = "seat is writing independent tests"


def test_ordinary_text_survives_scrub() -> None:
    # Claim: text with none of the listed secret kinds is unchanged except whitespace/limit.
    # Falsifier: ordinary progress is redacted or rewritten, so the board loses the real status.
    assert dash_status.scrub(ORDINARY) == ORDINARY


def test_newlines_and_tabs_become_one_line() -> None:
    # Claim: recorded status is one line with no control characters.
    # Falsifier: a multiline summary is stored intact and later breaks the JSONL record.
    scrubbed = dash_status.scrub("first line\nsecond\tline")
    assert "\n" not in scrubbed and "\t" not in scrubbed
    assert "first line" in scrubbed and "second" in scrubbed and "line" in scrubbed
    assert all(ord(char) >= 32 for char in scrubbed)


@pytest.mark.parametrize(
    "raw,hidden",
    [
        (f"wrote {FAKE_PATH}", FAKE_PATH),
        (f"read {FAKE_HOME_PATH}", FAKE_HOME_PATH),
        (f"see {FAKE_URL}", FAKE_URL),
        (f"mail {FAKE_EMAIL}", FAKE_EMAIL),
        (FAKE_PEM, "ZmFrZS1wZW0tYmxvY2stZm9yLWRhcy10ZXN0cw=="),
        ("api_key=fake-fixture-value", "fake-fixture-value"),
        ("Authorization: fake-fixture-auth", "fake-fixture-auth"),
        ("password: fake-fixture-pass", "fake-fixture-pass"),
        ("Bearer fakebearertoken", "fakebearertoken"),
        (f"digest {FAKE_OPAQUE}", FAKE_OPAQUE),
        ("cookie=fake-cookie-value", "fake-cookie-value"),
        ("credential: fake-cred-value", "fake-cred-value"),
        ("passwd=fake-passwd-value", "fake-passwd-value"),
        ("secret=fake-secret-value", "fake-secret-value"),
        ("token=fake-token-value", "fake-token-value"),
        ("apikey=fake-apikey-value", "fake-apikey-value"),
    ],
)
def test_listed_secret_kinds_are_redacted(raw: str, hidden: str) -> None:
    # Claim: each listed kind is replaced by the literal [redacted] and does not remain.
    # Falsifier: a path, link, email, PEM, credential pair, Bearer word or opaque run is recorded.
    scrubbed = dash_status.scrub(raw)
    assert hidden not in scrubbed
    assert "[redacted]" in scrubbed
    assert dash_status.scrub(scrubbed) == scrubbed


def test_short_or_letter_only_runs_are_not_treated_as_opaque() -> None:
    # Claim: the opaque-run rule needs 24 characters and both a letter and a digit.
    # Falsifier: ordinary identifiers or 23-character tokens are redacted, or a
    # 24-character mixed run survives.
    assert "shortid123" in dash_status.scrub("kept shortid123")
    letters = "abcdefghijklmnopqrstuvwx"
    assert letters in dash_status.scrub(f"kept {letters}")
    mixed_23 = "abcdEFGHijklMNOP1234qrs"
    assert len(mixed_23) == 23
    assert mixed_23 in dash_status.scrub(f"kept {mixed_23}")
    mixed_24 = "abcdEFGHijklMNOP1234qrst"
    assert len(mixed_24) == 24
    assert mixed_24 not in dash_status.scrub(f"hide {mixed_24}")


def test_scrub_enforces_the_summary_limit_and_is_idempotent() -> None:
    # Claim: scrub returns at most SUMMARY_LIMIT characters and scrub(scrub(x)) == scrub(x).
    # Falsifier: a long summary is stored past the limit, or a second scrub changes the text.
    long_ordinary = "status " + ("word " * 80)
    scrubbed = dash_status.scrub(long_ordinary)
    assert len(scrubbed) <= dash_status.SUMMARY_LIMIT
    mixed = f"{ORDINARY} {FAKE_URL} {FAKE_EMAIL} {FAKE_PATH}"
    once = dash_status.scrub(mixed)
    assert dash_status.scrub(once) == once
    assert FAKE_URL not in once and FAKE_EMAIL not in once and FAKE_PATH not in once


@pytest.mark.parametrize("private_header", [
    "Authorization: Basic fixtureAlphabetOnly",
    "pRoXy-AuThOrIzAtIoN: Digest user=fixtureName, response=fixtureReply",
    "Authorization: FixtureScheme fixtureOpaque trailingFixturePart",
    "Authorization:\r\n\tBasic fixtureFolded",
    "X-API-Key: fixtureHyphen",
    "X_API_KEY=fixtureUnderscore",
    '"XApiKey": "fixtureQuoted"',
])
def test_authentication_headers_are_removed_before_update(private_header):
    raw = f"Validation advanced\n{private_header}\nTests remain queued"
    update = dash_status.update("fixture", "validator", "progress", raw)["progress"]
    row = dash_status.scrub(raw)
    assert row == update == "Validation advanced [redacted] Tests remain queued"
    assert dash_status.scrub(row) == row


@pytest.mark.parametrize("separator", ["; ", " | ", ", "])
def test_header_scrub_preserves_explicit_progress_separator(separator):
    summary = f"started Authorization: Basic fixtureCredential{separator}remaining tests queued"
    expected = f"started [redacted]{separator}remaining tests queued"
    assert dash_status.scrub(summary) == expected
    assert dash_status.scrub(expected) == expected


def test_header_scrub_retains_only_progress_after_full_auth_parameter_list():
    summary = ('Started Authorization: Digest username="fixture; faux progress", '
               'response=fixtureSecret; nonce=fixtureContinuation; tests queued')
    expected = "Started [redacted]; tests queued"
    assert dash_status.scrub(summary) == expected
    assert dash_status.update("fixture", "validator", "progress", summary)["progress"] == expected


def test_header_scrub_does_not_release_ambiguous_opaque_suffix():
    summary = "Started Authorization: Fixture fixtureFirst fixtureSecond, fixtureThird"
    assert dash_status.scrub(summary) == "Started [redacted]"


@pytest.mark.parametrize("separator", ["; ", " | ", ", "])
def test_unknown_auth_scheme_does_not_release_opaque_delimited_continuation(separator):
    raw = f"Started Authorization: Fixture fixtureFirst{separator}fixtureContinuation"
    expected = "Started [redacted]"
    assert dash_status.scrub(raw) == expected
    assert dash_status.update("fixture", "validator", "progress", raw)["progress"] == expected


def test_explicit_quoted_header_scalar_can_keep_structured_benign_neighbor():
    raw = '{"Authorization": "Basic fixtureSecret", "status": "tests queued"}'
    result = dash_status.scrub(raw)
    assert 'tests queued' in result and 'fixtureSecret' not in result
    assert dash_status.scrub(result) == result


def test_incomplete_digest_does_not_claim_closed_parameter_boundary():
    raw = 'Started Authorization: Digest username="fixture response=fake", nonce=sample | opaque'
    assert dash_status.scrub(raw) == "Started [redacted]"

@pytest.mark.parametrize("header", [
    "Cookie: session=fixtureBirch; preference=fixturePine",
    "cOoKiE: session=fixtureBirch;\r\n\tpreference=fixturePine; option=fixtureMaple",
    "Cookie: session=fixtureBirch",
])
def test_cookie_header_scrubs_its_full_folded_value_without_losing_other_status(header):
    raw = f"Validation advanced\n{header}\nChecks stay queued; progress remains visible"
    scrubbed = dash_status.scrub(raw)
    assert scrubbed.startswith("Validation advanced") and "[redacted]" in scrubbed
    assert scrubbed.endswith("Checks stay queued; progress remains visible")
    assert all(word not in scrubbed for word in ("fixtureBirch", "fixturePine", "fixtureMaple"))
    assert dash_status.update("fixture", "validator", "progress", raw)["progress"] == scrubbed
    assert dash_status.scrub(scrubbed) == scrubbed
    assert dash_status.scrub("Fixture cookies checked; ordinary progress") == (
        "Fixture cookies checked; ordinary progress"
    )
