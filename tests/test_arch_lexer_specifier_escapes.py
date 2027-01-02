"""S-chiron-429-1: escapes affect dependency names but preserve quoted source spans."""

import pytest

from factory_core.arch_lexer import edges


@pytest.mark.parametrize(
    ("quoted", "kind", "specifier"),
    [
        pytest.param(rb'"a\1b"', "unparseable", None, id="numeric"),
        pytest.param(rb'"a\tb"', "require", "a\tb", id="tab"),
        pytest.param(b'"a\\\r\nb"', "require", "ab", id="crlf"),
    ],
)
def test_require_specifier_escapes(quoted: bytes, kind: str, specifier: str | None) -> None:
    prefix = b"require("
    data = prefix + quoted + b")"

    (edge,) = edges(data, tsx=False)
    actual_kind, actual_specifier, span = edge

    assert actual_kind == kind
    assert actual_specifier == specifier
    assert span["start_byte"] == len(prefix)
    assert span["end_byte"] == len(prefix) + len(quoted)
