"""Independent mutation-sensitive, report-only routing fixtures; no live sender."""

import hashlib
import json

from tests import test_independent_product_routing as routing
from tests.test_independent_product_routing import assignment, case, digest
from tests.test_independent_product_routing_cli import SECRET, refused, valid


def predecessor(row):
    return {k: row[k] for k in ("assignment_id", "revision", "digest")}


def test_resealed_wrong_predecessor_is_unknown_without_owner():
    old = assignment()
    valid_link = predecessor(old)
    wrong = {**valid_link, "digest": digest("synthetic wrong predecessor")}
    successor = assignment(
        revision=2,
        owner_id="new-person",
        recorded_at=995000,
        observed_at=995000,
        supersedes=wrong,
    )
    routing.Routing().report(case(old, successor), "unknown")
    positive = assignment(
        revision=2,
        owner_id="new-person",
        recorded_at=995000,
        observed_at=995000,
        supersedes=valid_link,
    )
    result = routing.Routing().report(case(old, positive), "resolved")
    assert result["owner_id"] == "new-person"


def test_future_effective_fork_conflicts_without_owner():
    old = assignment()
    link = predecessor(old)
    active = assignment(
        revision=2,
        owner_id="new-person",
        recorded_at=995000,
        observed_at=995000,
        effective_from=996000,
        supersedes=link,
    )
    future = assignment(
        revision=3,
        owner_id="future-person",
        recorded_at=995000,
        observed_at=995000,
        effective_from=1000001,
        supersedes=link,
    )
    for records in ((old, active, future), (future, old, active)):
        routing.Routing().report(case(*records), "conflict")
    assert routing.Routing().report(case(old, active), "resolved")["owner_id"] == "new-person"


def test_duplicate_mode_in_otherwise_valid_json_is_refused(tmp_path):
    doc = case(assignment(source_ref=SECRET))
    _, report = valid(tmp_path, doc)
    assert report["status"] == "resolved"
    original = json.dumps(doc, ensure_ascii=False).encode()
    marker = b'"mode": "fixture-only"'
    assert original.count(marker) == 1
    raw = original.replace(marker, marker + b", " + marker, 1)
    # Without rejecting duplicate keys, this is precisely the otherwise-valid input.
    assert json.loads(raw) == doc
    p = tmp_path / ("duplicate-mode-" + SECRET + ".json")
    p.write_bytes(raw)
    before = hashlib.sha256(raw).hexdigest()
    refused(tmp_path, ["--fixture", str(p)])
    assert hashlib.sha256(p.read_bytes()).hexdigest() == before
