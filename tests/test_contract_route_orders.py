"""U-chiron-2626-1 regression tests for root URLs with slashes in query or fragment data."""

import json
from pathlib import Path
from random import Random
from urllib.parse import urlsplit

import pytest

from factory_core.contract import CallEdge, ContractReport, Endpoint, check_contract


@pytest.mark.parametrize(
    "url",
    [
        pytest.param("https://tram.invalid?via=/rail", id="query"),
        pytest.param("https://tram.invalid#/rail", id="fragment"),
        pytest.param("https://tram.invalid/?via=/rail", id="explicit-root"),
        pytest.param("https://tram.invalid/#/rail", id="explicit-fragment"),
        pytest.param("https://tram.invalid", id="bare-host"),
    ],
)
@pytest.mark.parametrize("provider_path", ["/rail", "/"], ids=["rail", "root"])
def test_absolute_root_coverage(url: str, provider_path: str) -> None:
    """Treating /rail as the path hides both gaps and leaves a real root unused."""
    call = CallEdge(method="GET", path=url, caller="tram")
    endpoint = Endpoint(method="GET", path=provider_path, provider="station")

    report = check_contract([call], [endpoint], classifier=None)

    if provider_path == "/rail":
        assert_coverage(
            report, breaks=[("tram", ("GET", "/"))], orphans=[("station", ("GET", "/rail"))]
        )
    else:
        assert_coverage(report, breaks=[], orphans=[])
    assert call.resolved is True
    assert call.key == ("GET", "/")


@pytest.mark.parametrize("seed", range(10))
def test_route_orders_and_reopened_inventories(tmp_path: Path, seed: int) -> None:
    """Reordering or rereading either inventory must never transfer coverage between rows."""
    rng = Random(seed)
    fixture = tmp_path / "routes.json"
    histories = []
    for calls, endpoints in inventories(seed):
        expected = route_gaps(calls, endpoints)
        rng.shuffle(calls)
        rng.shuffle(endpoints)
        fixture.write_text(json.dumps({"calls": calls, "endpoints": endpoints}), encoding="utf-8")

        # Reversing each side guarantees a different order even for two providers.
        reports = read_twice(calls, endpoints)
        reports.extend(read_twice(calls[::-1], endpoints))
        reports.extend(read_twice(calls, endpoints[::-1]))
        reopened = json.loads(fixture.read_text(encoding="utf-8"))
        reports.extend(read_twice(**reopened))
        histories.append((expected, reports))

    for expected, reports in histories:
        for report in reports:
            assert_coverage(report, **expected)


def inventories(seed: int):
    """Compare the three root spellings with the decoy, the root and both together."""
    scheme = "http" if seed % 3 == 1 else "https"
    host = "https://tram.invalid" if seed == 0 else f"{scheme}://tram-{seed}.invalid"
    rail = "/rail" if seed == 0 else f"/rail/{seed}"
    stop = f"/stop/{seed}"
    query = f"?next={rail}#stop" if seed % 2 else f"?via={rail}"
    fragment = f"#exit={rail}" if seed % 2 else f"#{rail}"
    calls = [
        {"caller": "query", "method": "GET", "path": host + query},
        {"caller": "fragment", "method": "GET", "path": host + fragment},
        {"caller": "explicit", "method": "GET", "path": host + "/" + query},
        {"caller": "stop", "method": "GET", "path": f"{host}{stop}?via={rail}#{rail}"},
    ]
    decoy = {"provider": "rail", "method": "GET", "path": rail}
    root = {"provider": "root", "method": "GET", "path": "/"}
    served = {"provider": "stop", "method": "GET", "path": stop}
    yield calls.copy(), [decoy, served]
    yield calls.copy(), [root, served]

    # No other POST caller can mask a blank incorrectly covering POST /.
    blank = {"caller": "blank", "method": "POST", "path": " \t " if seed % 2 else ""}
    unused = {"provider": "post-root", "method": "POST", "path": "/"}
    yield [*calls, blank], [root, decoy, served, unused]


def route_gaps(calls, endpoints):
    """For these literal routes, match a method and the URL path component alone."""
    wanted = {row["caller"]: route(row) for row in calls}
    offered = {row["provider"]: route(row) for row in endpoints}
    return {
        "breaks": sorted(
            (caller, key)
            for caller, key in wanted.items()
            if key is not None and key not in offered.values()
        ),
        "orphans": sorted(
            (provider, key) for provider, key in offered.items() if key not in wanted.values()
        ),
        "unresolved": sorted(caller for caller, key in wanted.items() if key is None),
    }


def route(row: dict[str, str]) -> tuple[str, str] | None:
    """Only a nonblank URL can imply a root when its path component is empty."""
    if not row["path"].strip():
        return None
    return row["method"], urlsplit(row["path"]).path or "/"


def read_twice(calls, endpoints) -> list[ContractReport]:
    edges = [CallEdge.from_dict(row) for row in calls]
    providers = [Endpoint.from_dict(row) for row in endpoints]
    return [check_contract(edges, providers, classifier=None) for _ in range(2)]


def assert_coverage(report: ContractReport, *, breaks, orphans, unresolved=()) -> None:
    forward, reverse = report.forward, report.reverse
    missing = sorted((edge.caller, edge.key) for edge in forward.breaks)
    unused = sorted((gap.endpoint.provider, gap.endpoint.key) for gap in reverse.orphans)
    assert (missing, unused) == (breaks, orphans)
    assert sorted(edge.caller for edge in forward.unresolved) == list(unresolved)
    assert all(edge.resolved is False for edge in forward.unresolved)
    assert sorted((gap.endpoint.provider, gap.endpoint.key) for gap in reverse.unexcused) == orphans
    assert all(gap.excused is False for gap in reverse.orphans)
    assert reverse.excused == ()
    assert forward.ok is (not breaks)
    assert reverse.ok is (not orphans)
    assert report.ok is (not breaks and not orphans)

    payload = report.to_dict()
    assert payload["ok"] is report.ok
    assert payload["forward"]["ok"] is forward.ok
    assert payload["reverse"]["ok"] is reverse.ok
    assert sorted((row["caller"], route(row)) for row in payload["forward"]["breaks"]) == breaks
    blanks = payload["forward"]["unresolved"]
    assert sorted((row["caller"], route(row)) for row in blanks) == [(c, None) for c in unresolved]
    for field in ("orphans", "unexcused"):
        gaps = payload["reverse"][field]
        assert all(gap["excused"] is False for gap in gaps)
        providers = [gap["endpoint"] for gap in gaps]
        assert sorted((row["provider"], route(row)) for row in providers) == orphans
