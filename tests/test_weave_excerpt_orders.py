"""U-chiron-1133-1: the omitted portion alone determines the marker's width."""

import random

import pytest

from factory_runtime.excerpt import bounded_excerpt


@pytest.mark.parametrize("size", [99, 100, 101])
@pytest.mark.parametrize("limit", range(28, 32))
def test_digit_boundary(size: int, limit: int) -> None:
    """Reject losing Z at 100/29 or admitting it at 101/29."""
    text = "A" + "." * (size - 2) + "Z"
    if limit == 28 or (size, limit) == (101, 29):
        with pytest.raises(ValueError):
            bounded_excerpt(text, limit)
        return
    expected = {
        99: {29: ("", 98, "Z"), 30: ("A", 97, "Z"), 31: ("A", 96, ".Z")},
        100: {29: ("", 99, "Z"), 30: ("A", 98, "Z"), 31: ("A", 98, "Z")},
        101: {30: ("A", 99, "Z"), 31: ("A", 99, "Z")},
    }
    head, count, tail = expected[size][limit]
    result = bounded_excerpt(text, limit)
    assert result == f"{head}\n[... {count} bytes omitted ...]\n{tail}"
    assert len(result.encode()) <= limit


def _check(text: str, limit: int) -> None:
    """Enumerate possible cuts without interpreting any literal marker as metadata."""
    result = bounded_excerpt(text, limit)
    assert len(result.encode()) <= limit
    if len(text.encode()) <= limit:
        assert result == text
        return

    def cut(left: int, right: int) -> str:
        omitted = len(text[left:right].encode())
        return text[:left] + f"\n[... {omitted} bytes omitted ...]\n" + text[right:]

    both = len(cut(1, len(text) - 1).encode()) <= limit
    tail = len(cut(0, len(text) - 1).encode()) <= limit
    for left in range(int(both), min(len(result), len(text)) + 1):
        if not result.startswith(text[:left]):
            break
        right = len(text) - (len(result) - left)
        for end in range(max(left + 1, right), len(text) + 1 - int(tail)):
            if result == cut(left, end):
                return
    pytest.fail(f"Invalid cut for {text=}, {limit=}, {result=}")


@pytest.mark.parametrize("seed", range(10))
def test_excerpt_sequence(seed: int) -> None:
    """Catch split characters, invented bytes, lost fitting ends and needless cuts."""
    rng = random.Random(seed)
    literal = "\n[... 99 bytes omitted ...]\n"
    for step in range(50):
        last = rng.choice("Zé雪🌊")
        middle = "".join(rng.choices("aé雪🌊", k=10))
        prefix = rng.choice("Aé雪🌊") + literal + middle
        size = rng.choice((100, 1000))
        text = prefix.ljust(len(prefix) + size - len((prefix + literal + last).encode()), ".")
        text += literal + last
        minimum = len(f"\n[... {size - len(last.encode())} bytes omitted ...]\n{last}".encode())
        limits = (minimum, minimum + 1, minimum + 4, rng.randrange(125, 170), size)
        _check(text, limits[step % len(limits)])
