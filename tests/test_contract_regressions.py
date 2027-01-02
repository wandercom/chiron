"""Regression tests for S-chiron-247-1. Only resolved calls cover provider operations."""

from dataclasses import replace

import pytest

from factory_core.contract import (
    CallEdge,
    Endpoint,
    ExcuseClassifier,
    ExcuseRule,
    check_contract,
    normalize_path,
)


def test_normalization_removes_fragment_without_query() -> None:
    assert normalize_path("/items/list#details") == "/items/list"


def test_normalization_replaces_both_named_parameters() -> None:
    assert normalize_path("/groups/{groupId}/items/{itemId}") == "/groups/{}/items/{}"


@pytest.mark.parametrize("path", ["", " \t "], ids=["empty", "whitespace"])
def test_blank_caller_stays_unresolved_and_leaves_root_unused(path: str) -> None:
    call = CallEdge(method="GET", path=path)
    root = Endpoint(method="GET", path="/")

    report = check_contract([call], [root], classifier=None)

    assert call.resolved is False
    assert report.forward.unresolved == (call,)
    assert report.forward.breaks == ()
    assert [gap.endpoint for gap in report.reverse.unexcused] == [root]
    assert report.reverse.ok is False


def test_explicit_root_caller_covers_root_even_with_an_unresolved_call() -> None:
    blank = CallEdge(method="GET", path=" ")
    root_call = CallEdge(method="GET", path="/")
    root = Endpoint(method="GET", path="/")

    report = check_contract(iter([blank, root_call]), iter([root]), classifier=None)

    assert root_call.resolved is True
    assert report.forward.unresolved == (blank,)
    assert report.forward.breaks == ()
    assert report.reverse.orphans == ()


def test_excuse_requires_matching_raw_path_and_provider() -> None:
    rule = ExcuseRule(
        label="internal",
        excused=True,
        path_prefix="/internal/",
        providers=frozenset({"svc_a"}),
        methods=frozenset({"GET"}),
    )
    endpoint = Endpoint(
        method="GET", path="/items", raw_path="/internal/items", provider="svc_a"
    )

    assert rule.matches(endpoint) is True
    assert rule.matches(replace(endpoint, provider="svc_b")) is False
    assert rule.matches(replace(endpoint, path="/internal/items", raw_path="/items")) is False


def test_forward_break_alone_fails_contract_with_generator_inventories() -> None:
    calls = (CallEdge(method="GET", path=path) for path in ("/used", "/missing"))
    endpoints = (Endpoint(method="GET", path=path) for path in ("/used",))

    report = check_contract(calls, endpoints, classifier=None)

    assert report.forward.ok is False
    assert [edge.key for edge in report.forward.breaks] == [("GET", "/missing")]
    assert report.reverse.ok is True
    assert report.reverse.orphans == ()
    assert report.ok is False
    assert report.to_dict()["ok"] is False


def test_reverse_gap_alone_fails_contract_and_serializes_only_unexcused_gaps() -> None:
    rule = ExcuseRule(label="internal", excused=True, path_prefix="/internal/")
    calls = (CallEdge(method="GET", path=path) for path in ("/used",))
    paths = ("/used", "/internal/status", "/unused")
    endpoints = (Endpoint(method="GET", path=path) for path in paths)

    report = check_contract(calls, endpoints, ExcuseClassifier(rules=(rule,)))
    payload = report.to_dict()

    assert report.forward.ok is True
    assert report.reverse.ok is False
    assert [gap.endpoint.path for gap in report.reverse.unexcused] == ["/unused"]
    assert report.ok is False
    assert payload["ok"] is False
    reverse = payload["reverse"]
    assert sorted(
        (row["endpoint"]["path"], row["excused"]) for row in reverse["orphans"]
    ) == [("/internal/status", True), ("/unused", False)]
    assert [row["endpoint"]["path"] for row in reverse["unexcused"]] == ["/unused"]
    assert reverse["unexcused"][0]["excused"] is False
