"""Regression U-chiron-1040-1: a byte bound must not erase an end that fits."""

import random
import re
from collections.abc import Iterator

import pytest

from factory_runtime.excerpt import bounded_excerpt


@pytest.mark.parametrize(
    ("limit", "expected"),
    [
        (29, "\n[... 30 bytes omitted ...]\nZ"),
        (30, "A\n[... 29 bytes omitted ...]\nZ"),
        (31, "A" + "." * 29 + "Z"),
    ],
)
def test_adjacent_limits(limit: int, expected: str) -> None:
    """One spare byte keeps the existing tail, two keep both ends, 31 need no cut."""
    text = "A" + "." * 29 + "Z"
    result = bounded_excerpt(text, limit)
    assert result == expected
    assert len(result.encode("utf-8")) == limit


def _minimum_excerpt(text: str) -> str:
    """Keeping just the two outer characters drops exactly the interior bytes."""
    omitted = len(text[1:-1].encode("utf-8"))
    return f"{text[0]}\n[... {omitted} bytes omitted ...]\n{text[-1]}"


@pytest.mark.parametrize("middle", ["界" * 9 + "é", "界" * 15], ids=["one-over", "long"])
@pytest.mark.parametrize("first", "Aé界🟢")
@pytest.mark.parametrize("last", "Zø雪🟣")
def test_complete_characters_at_exact_fit(first: str, middle: str, last: str) -> None:
    """Losing either character or counting interior characters as bytes fails."""
    # The shorter interior occupies 29 bytes, just one more than its marker.
    text = first + middle + last
    expected = _minimum_excerpt(text)
    assert bounded_excerpt(text, len(expected.encode("utf-8"))) == expected


@pytest.mark.parametrize("omitted", [99, 999])
def test_marker_width_uses_only_omitted_bytes(omitted: int) -> None:
    """Budgeting a digit for the full input size would squeeze out an end."""
    text = "A" + "." * omitted + "Z"
    expected = _minimum_excerpt(text)
    assert bounded_excerpt(text, len(expected.encode("utf-8"))) == expected


def _assert_excerpt(text: str, limit: int) -> None:
    source = text.encode("utf-8")
    result = bounded_excerpt(text, limit).encode("utf-8")
    assert len(result) <= limit
    if len(source) <= limit:
        assert result == source
        return

    both_fit = len(_minimum_excerpt(text).encode("utf-8")) <= limit
    # Literal markers can survive on either side, even sharing a newline.
    # Only a split that explains every byte of the original is evidence.
    for match in re.finditer(rb"(?=(\n\[\.\.\. ([1-9][0-9]*) bytes omitted \.\.\.\]\n))", result):
        head = result[: match.start(1)]
        tail = result[match.end(1) :]
        if both_fit and (not head or not tail):
            continue
        if source.startswith(head) and source.endswith(tail):
            if len(source) == len(head) + int(match[2]) + len(tail):
                return
    pytest.fail(f"No valid omission for {limit=}, {both_fit=}, {result=}, {text=}")


_LITERAL = "\n[... 29 bytes omitted ...]\n"


@pytest.mark.parametrize("limit", [34, 220, None], ids=["exact-fit", "wide", "uncut"])
def test_literal_markers_are_output_data(limit: int | None) -> None:
    """Removing or rewriting marker-shaped input breaks prefix or suffix identity."""
    text = "é" + _LITERAL * 3 + "x" * 300 + _LITERAL * 3 + "雪"
    _assert_excerpt(text, len(text.encode("utf-8")) if limit is None else limit)


def _actions() -> Iterator[tuple[int, int, str, int]]:
    for seed in range(10):
        rng = random.Random(seed)
        for action in range(50):
            middle = "".join(rng.choices("abcé界🟣", k=rng.randint(40, 150)))
            markers = _LITERAL * rng.randrange(3)
            text = rng.choice("Aé界🟢") + markers + middle + markers + rng.choice("Zø雪🟣")
            minimum = len(_minimum_excerpt(text).encode("utf-8"))
            size = len(text.encode("utf-8"))
            limits = (minimum - 1, minimum, minimum + 1, rng.randrange(minimum, size), size)
            yield seed, action, text, limits[action % len(limits)]


@pytest.mark.parametrize(
    ("text", "limit"),
    [
        pytest.param(text, limit, id=f"seed-{seed}-action-{action}")
        for seed, action, text, limit in _actions()
    ],
)
def test_seeded_excerpt(text: str, limit: int) -> None:
    """Reject lost ends, invented bytes, miscounted omissions and needless cuts."""
    _assert_excerpt(text, limit)
