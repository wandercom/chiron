"""Blind synthetic feedback contract tests, no authority or actual calibration."""

from __future__ import annotations

import copy
import hashlib
import json

import pytest

from factory_core.arch_feedback import evaluate


def sha(value):
    return hashlib.sha256(
        json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode()
    ).hexdigest()


def pin(s):
    return hashlib.sha256(s.encode()).hexdigest()


def label(o):
    return sha(
        [
            "arch-label-v1",
            o["repo"],
            o["blob"],
            o["span"],
            o["rule"],
            o["policy_pin"],
            o["family"],
            o["target"],
            o["context_pin"],
            o["lineage"],
        ]
    )


def run(o):
    return sha(
        ["arch-run-v1", label(o), o["base"], o["head"], o["tree"], o["evidence_pin"]]
    )


def pred_key(p):
    return sha(
        [
            "arch-prediction-v1",
            p["label_key"],
            p["model_pin"],
            p["feature_pin"],
            p["scoring_pin"],
            p["calibration_pin"],
        ]
    )


def prediction(o, verdict="confirmed"):
    return dict(
        label_key=label(o),
        run_digest=run(o),
        model_pin=pin("model"),
        feature_pin=pin("feature"),
        scoring_pin=pin("scoring"),
        calibration_pin=pin("calibration"),
        verdict=verdict,
        support_bps=9200,
    )


def observation():
    o = dict(
        repo="fixture/repo",
        blob=pin("blob"),
        span=dict(start=5, end=9),
        rule="core-rule",
        policy_pin=pin("rule-policy"),
        family="effect",
        target="fixture-effect",
        context_pin=pin("context"),
        lineage="clone-a",
        base=pin("base"),
        head=pin("head"),
        tree=pin("tree"),
        evidence_pin=pin("evidence"),
        author="author",
        hard_finding=False,
    )
    o["prediction"] = prediction(o)
    return o


def threshold(verdict="confirmed"):
    return dict(
        family="effect",
        verdict=verdict,
        minimum_n=25,
        minimum_precision_lower_bps=9000,
        minimum_coverage_bps=8000,
        minimum_support_bps=9000,
    )


def calibration(verdict="confirmed"):
    return dict(
        family="effect",
        verdict=verdict,
        model_pin=pin("model"),
        feature_pin=pin("feature"),
        scoring_pin=pin("scoring"),
        calibration_pin=pin("calibration"),
        reference_pin=pin("independent-reference"),
        reference_verified=True,
        effective_n=30,
        precision_lower_bps=9100,
        coverage_bps=9500,
    )


def case():
    return dict(
        mode="arch-feedback-fixture-v2",
        policy=dict(
            pin=pin("weight-policy"),
            reviewer_cap=5,
            lineage_cap=7,
            exploration_bps=0,
            seed=pin("seed"),
            thresholds=[threshold(), threshold("legitimate")],
        ),
        observations=[observation()],
        reviewers=[
            dict(id="r1", weight=9, repos=["fixture/repo"]),
            dict(id="r2", weight=4, repos=["fixture/repo"]),
            dict(id="author", weight=99, repos=["fixture/repo"]),
            dict(id="outside", weight=2, repos=["different/repo"]),
        ],
        events=[],
        calibrations=[calibration(), calibration("legitimate")],
    )


def event(
    o,
    eid="event-1",
    evaluator="r1",
    *,
    verdict="confirmed",
    operation="submit",
    predecessor=None,
    at=1,
):
    return dict(
        id=eid,
        label_key=label(o),
        evaluator=evaluator,
        kind="human",
        adapter_verified=True,
        independent=True,
        operation=operation,
        predecessor=predecessor,
        verdict=verdict,
        evidence_pin=pin("feedback-" + eid),
        run_digest=run(o),
        at=at,
    )


def inspect(c):
    original = copy.deepcopy(c)
    r = evaluate(c)
    assert c == original
    assert set(r) == {
        "mode",
        "policy_pin",
        "rows",
        "quarantine",
        "summary",
        "authority",
        "dispatch",
        "training",
        "production_qualified",
        "receipt_digest",
    }
    assert r["mode"] == c["mode"] and r["policy_pin"] == c["policy"]["pin"]
    assert r["authority"] == "none"
    assert r["dispatch"] is r["training"] is r["production_qualified"] is False
    assert r["receipt_digest"] == sha(
        {k: v for k, v in r.items() if k != "receipt_digest"}
    )
    assert [x["label_key"] for x in r["rows"]] == sorted(
        x["label_key"] for x in r["rows"]
    )
    assert r["quarantine"] == sorted(
        r["quarantine"], key=lambda x: (x["event_id"], x["reason"], x["event_digest"])
    )
    for x in r["rows"]:
        assert set(x) == {
            "label_key",
            "run_digest",
            "prediction_key",
            "family",
            "lineage",
            "hard_finding",
            "active_votes",
            "weighted_votes",
            "lineage_capped_weight",
            "dependencies",
            "calibration_status",
            "route",
            "reason",
            "exploration_selected",
            "exploration_bps",
            "decision_receipt",
            "prediction_digest",
            "calibration_digest",
            "policy_context_digest",
            "rejected_dependencies",
            "threshold_digest",
            "would_have_route",
            "would_have_reason",
        }
        assert x["decision_receipt"] == sha(
            {k: v for k, v in x.items() if k != "decision_receipt"}
        )
        canonical_policy = dict(
            c["policy"],
            thresholds=sorted(
                c["policy"]["thresholds"], key=lambda t: (t["family"], t["verdict"])
            ),
        )
        assert x["policy_context_digest"] == sha(canonical_policy)
        assert [d["event_id"] for d in x["dependencies"]] == sorted(
            d["event_id"] for d in x["dependencies"]
        )
        assert x["exploration_bps"] == c["policy"]["exploration_bps"]
    assert evaluate(c) == r
    return r


def only(c):
    r = inspect(c)
    (x,) = r["rows"]
    return x, r


@pytest.mark.parametrize("verdict", ["confirmed", "legitimate"])
def test_current_generalization_without_per_item_feedback_is_fixture_only(verdict):
    c = case()
    o = c["observations"][0]
    o["prediction"] = prediction(o, verdict)
    x, r = only(c)
    assert x["label_key"] == label(o) and x["run_digest"] == run(o)
    assert x["prediction_key"] == pred_key(o["prediction"])
    assert x["prediction_digest"] == sha(o["prediction"])
    assert x["calibration_digest"] == sha(
        next(cal for cal in c["calibrations"] if cal["verdict"] == verdict)
    )
    assert x["route"] == "known_" + verdict
    assert x["reason"] == "fixture-model-calibrated"
    assert x["calibration_status"] == "fixture-adequate"
    assert (
        x["active_votes"]
        == x["weighted_votes"]
        == dict(confirmed=0, legitimate=0, uncertain=0)
    )
    assert x["lineage_capped_weight"] == 0
    assert r["summary"]["active_votes"] == 0


def test_independent_agreement_weights_are_descriptive_and_capped():
    c = case()
    o = c["observations"][0]
    e1, e2 = event(o), event(o, "event-2", "r2")
    c["events"] = [e2, e1, copy.deepcopy(e1)]
    x, r = only(c)
    assert x["route"] == "known_confirmed"
    assert x["reason"] == "fixture-consensus-calibrated"
    assert x["active_votes"] == dict(confirmed=2, legitimate=0, uncertain=0)
    assert x["weighted_votes"] == dict(confirmed=9, legitimate=0, uncertain=0)
    assert x["lineage_capped_weight"] == 7
    assert x["dependencies"] == [
        dict(event_id=e["id"], event_digest=sha(e)) for e in [e1, e2]
    ]
    c["events"] = [e1, e2]
    c["reviewers"].reverse()
    assert inspect(c) == r


def test_unrelated_head_change_preserves_label_but_requires_current_prediction():
    c = case()
    o = c["observations"][0]
    e = event(o)
    c["events"] = [e]
    original, _ = only(c)
    o["head"], o["tree"], o["evidence_pin"] = (
        pin("head-2"),
        pin("tree-2"),
        pin("evidence-2"),
    )
    stale, _ = only(c)
    assert stale["label_key"] == original["label_key"]
    assert stale["run_digest"] != original["run_digest"]
    assert stale["active_votes"]["confirmed"] == 1
    assert stale["route"] == "review_required" and stale["reason"] == "stale-prediction"
    o["prediction"] = prediction(o)
    refreshed, _ = only(c)
    assert refreshed["prediction_key"] == original["prediction_key"]
    assert refreshed["prediction_digest"] != original["prediction_digest"]
    assert refreshed["dependencies"] == original["dependencies"]
    assert refreshed["route"] == "known_confirmed"
    assert refreshed["decision_receipt"] != original["decision_receipt"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("blob", pin("other-blob")),
        ("span", dict(start=6, end=10)),
        ("rule", "other-rule"),
        ("policy_pin", pin("other-policy")),
        ("family", "other-family"),
        ("target", "other-effect"),
        ("context_pin", pin("other-context")),
        ("lineage", "clone-b"),
    ],
)
def test_relevant_context_change_never_transfers_old_label_vote(field, value):
    c = case()
    o = c["observations"][0]
    c["events"] = [event(o)]
    old = label(o)
    o[field] = value
    o["prediction"] = prediction(o)
    x, r = only(c)
    assert x["label_key"] != old
    assert x["active_votes"]["confirmed"] == 0
    assert x["dependencies"] == []
    assert (
        dict(
            event_id="event-1", reason="unknown-label", event_digest=sha(c["events"][0])
        )
        in r["quarantine"]
    )


def test_null_context_abstains_even_when_prediction_and_feedback_supplied():
    c = case()
    o = c["observations"][0]
    o["context_pin"] = None
    o["prediction"] = prediction(o)
    c["events"] = [event(o)]
    x, r = only(c)
    assert x["route"] == "incomplete" and x["reason"] == "incomplete-context"
    assert x["active_votes"]["confirmed"] == 0
    assert (
        dict(
            event_id="event-1",
            reason="incomplete-context",
            event_digest=sha(c["events"][0]),
        )
        in r["quarantine"]
    )


@pytest.mark.parametrize(
    "field,value,reason",
    [
        ("kind", "bot", "nonhuman"),
        ("adapter_verified", False, "unverified"),
        ("independent", False, "not-independent"),
        ("evaluator", "author", "author"),
        ("evaluator", "outside", "scope"),
        ("evaluator", "unknown", "unknown-reviewer"),
    ],
)
def test_rejected_feedback_cannot_manufacture_support(field, value, reason):
    c = case()
    o = c["observations"][0]
    e = event(o)
    e[field] = value
    c["events"] = [e]
    c["calibrations"][0]["effective_n"] = 0
    x, r = only(c)
    assert x["active_votes"]["confirmed"] == 0 and x["dependencies"] == []
    assert r["quarantine"] == [
        {"event_id": "event-1", "reason": reason, "event_digest": sha(e)}
    ]
    assert x["route"] == "review_required" and x["reason"] == "insufficient-calibration"


def test_causal_revision_and_revocation_bind_all_history():
    c = case()
    o = c["observations"][0]
    first = event(o)
    c["events"] = [first]
    initial, _ = only(c)
    revise = event(
        o,
        "event-2",
        verdict="legitimate",
        operation="revise",
        predecessor=first["id"],
        at=2,
    )
    c["events"] = [revise, first]
    after, _ = only(c)
    assert after["active_votes"] == dict(confirmed=0, legitimate=1, uncertain=0)
    assert (
        after["route"] == "review_required"
        and after["reason"] == "prediction-disagreement"
    )
    assert after["decision_receipt"] != initial["decision_receipt"]
    revoke = event(
        o, "event-3", verdict=None, operation="revoke", predecessor=revise["id"], at=3
    )
    c["events"].insert(0, revoke)
    revoked, _ = only(c)
    assert revoked["active_votes"] == dict(confirmed=0, legitimate=0, uncertain=0)
    assert (
        revoked["route"] == "known_confirmed"
    )  # model evidence, NOT retained human vote
    assert revoked["reason"] == "fixture-model-calibrated"
    assert revoked["dependencies"] == [
        dict(event_id=e["id"], event_digest=sha(e)) for e in [first, revise, revoke]
    ]
    assert revoked["decision_receipt"] not in {
        initial["decision_receipt"],
        after["decision_receipt"],
    }


@pytest.mark.parametrize(
    "fault", ["fork", "missing", "collision", "same-time", "post-revoke", "two-root"]
)
def test_invalid_causal_groups_quarantine_and_force_review(fault):
    c = case()
    o = c["observations"][0]
    e1 = event(o)
    e2 = event(o, "event-2", operation="revise", predecessor=e1["id"], at=2)
    items = [e1, e2]
    expected = "invalid-chain"
    if fault == "fork":
        items.append(
            event(o, "event-3", operation="revise", predecessor=e1["id"], at=3)
        )
    elif fault == "missing":
        e2["predecessor"] = "absent"
    elif fault == "collision":
        duplicate = copy.deepcopy(e1)
        duplicate["verdict"] = "legitimate"
        items.append(duplicate)
        expected = "duplicate-conflict"
    elif fault == "same-time":
        e2["at"] = e1["at"]
    elif fault == "post-revoke":
        e2.update(operation="revoke", verdict=None)
        items.append(
            event(o, "event-3", operation="revise", predecessor=e2["id"], at=3)
        )
    elif fault == "two-root":
        e2.update(operation="submit", predecessor=None)
    c["events"] = items
    x, r = only(c)
    assert x["route"] == "review_required" and x["reason"] == "conflicting-feedback"
    assert x["active_votes"]["confirmed"] == 0 and x["lineage_capped_weight"] == 0
    assert any(q["reason"] == expected for q in r["quarantine"])
    c["events"].reverse()
    assert inspect(c) == r


@pytest.mark.parametrize(
    "mutation,reason",
    [
        ("human-disagreement", "conflicting-feedback"),
        ("uncertainty", "uncertain-feedback"),
        ("human-prediction-conflict", "prediction-disagreement"),
        ("hard-human", "hard-rule-disagreement"),
        ("hard-prediction", "hard-rule-disagreement"),
        ("uncertain-prediction", "prediction-disagreement"),
    ],
)
def test_disagreement_and_hard_rule_not_weighted_away(mutation, reason):
    c = case()
    o = c["observations"][0]
    wanted_hard = mutation.startswith("hard")
    o["hard_finding"] = wanted_hard
    if mutation == "human-disagreement":
        c["events"] = [event(o), event(o, "event-2", "r2", verdict="legitimate")]
    elif mutation == "uncertainty":
        c["events"] = [event(o, verdict="uncertain")]
    elif mutation in {"human-prediction-conflict", "hard-human"}:
        c["events"] = [event(o, verdict="legitimate")]
    elif mutation == "hard-prediction":
        o["prediction"] = prediction(o, "legitimate")
    else:
        o["prediction"] = prediction(o, "uncertain")
    x, _ = only(c)
    assert x["route"] == "review_required" and x["reason"] == reason
    assert x["hard_finding"] is wanted_hard


@pytest.mark.parametrize(
    "fault,reason",
    [
        ("no-prediction", "missing-prediction"),
        ("stale", "stale-prediction"),
        ("missing", "missing-calibration"),
        ("reference", "insufficient-calibration"),
        ("sample", "insufficient-calibration"),
        ("precision", "insufficient-calibration"),
        ("coverage", "insufficient-calibration"),
        ("support", "insufficient-calibration"),
    ],
)
def test_calibration_independent_of_all_agreeing_votes(fault, reason):
    c = case()
    o = c["observations"][0]
    c["events"] = [event(o), event(o, "event-2", "r2")]
    cal = c["calibrations"][0]
    if fault == "no-prediction":
        o["prediction"] = None
    elif fault == "stale":
        o["prediction"]["run_digest"] = pin("old-run")
    elif fault == "missing":
        c["calibrations"] = []
    elif fault == "reference":
        cal["reference_verified"] = False
    elif fault == "sample":
        cal["effective_n"] = c["policy"]["thresholds"][0]["minimum_n"] - 1
    elif fault == "precision":
        cal["precision_lower_bps"] = (
            c["policy"]["thresholds"][0]["minimum_precision_lower_bps"] - 1
        )
    elif fault == "coverage":
        cal["coverage_bps"] = c["policy"]["thresholds"][0]["minimum_coverage_bps"] - 1
    else:
        o["prediction"]["support_bps"] = (
            c["policy"]["thresholds"][0]["minimum_support_bps"] - 1
        )
    x, _ = only(c)
    assert x["active_votes"]["confirmed"] == 2
    assert x["route"] == "review_required" and x["reason"] == reason


def test_receipt_binds_actual_support_calibration_policy_and_hard_finding():
    c = case()
    original, _ = only(c)
    for field in ("support", "calibration", "policy", "hard"):
        altered = copy.deepcopy(c)
        if field == "support":
            altered["observations"][0]["prediction"]["support_bps"] += 1
        elif field == "calibration":
            altered["calibrations"][0]["effective_n"] += 1
        elif field == "policy":
            altered["policy"]["reviewer_cap"] += 1
        else:
            altered["observations"][0]["hard_finding"] = True
        updated, _ = only(altered)
        assert updated["prediction_key"] == original["prediction_key"]
        assert updated["decision_receipt"] != original["decision_receipt"]


def test_seeded_exploration_stable_by_label_and_includes_unflagged_negative():
    c = case()
    c["policy"]["exploration_bps"] = 2500
    o = c["observations"][0]
    # A deterministic test-owned seed sample; no production search or redraw.
    observations = []
    for i in range(16):
        item = copy.deepcopy(o)
        item["blob"] = pin("fixture-blob-" + str(i))
        item["prediction"] = prediction(item, "legitimate")
        observations.append(item)
    c["observations"] = observations
    r = inspect(c)
    by_key = {x["label_key"]: x for x in r["rows"]}
    selections = {}
    for item in observations:
        k = label(item)
        selected = int(
            sha(["arch-exploration-v1", c["policy"]["seed"], k]), 16
        ) * 10000 < (c["policy"]["exploration_bps"] * 2**256)
        selections[k] = selected
        assert by_key[k]["exploration_selected"] is selected
        assert by_key[k]["route"] == (
            "review_required" if selected else "known_legitimate"
        )
        if selected:
            assert by_key[k]["reason"] == "exploration"
    assert any(selections.values()) and not all(selections.values())
    for item in observations:
        item["head"], item["tree"] = pin("new-head"), pin("new-tree")
        item["prediction"] = prediction(item, "legitimate")
    observations.reverse()
    later = inspect(c)
    assert {
        x["label_key"]: x["exploration_selected"] for x in later["rows"]
    } == selections
    assert later["summary"]["unique_lineages"] == 1
    assert later["receipt_digest"] != r["receipt_digest"]


@pytest.mark.parametrize(
    "fault",
    [
        "mode",
        "boolean-weight",
        "zero-pin",
        "bad-span",
        "duplicate-label",
        "duplicate-reviewer",
        "duplicate-calibration",
        "event-extra",
        "prediction-support",
        "policy-extra",
        "bad-operation",
    ],
)
def test_malformed_inputs_refuse(fault):
    c = case()
    o = c["observations"][0]
    if fault == "mode":
        c["mode"] = "production"
    elif fault == "boolean-weight":
        c["reviewers"][0]["weight"] = True
    elif fault == "zero-pin":
        o["blob"] = "0" * 64
    elif fault == "bad-span":
        o["span"] = {"start": 3, "end": 3}
    elif fault == "duplicate-label":
        c["observations"].append(copy.deepcopy(o))
    elif fault == "duplicate-reviewer":
        c["reviewers"].append(copy.deepcopy(c["reviewers"][0]))
    elif fault == "duplicate-calibration":
        c["calibrations"].append(copy.deepcopy(c["calibrations"][0]))
    elif fault == "event-extra":
        c["events"] = [dict(event(o), actual_authority=True)]
    elif fault == "prediction-support":
        o["prediction"]["support_bps"] = 10001
    elif fault == "policy-extra":
        c["policy"]["dispatch"] = True
    else:
        c["events"] = [event(o, operation="revoke", predecessor=None)]
    with pytest.raises(ValueError):
        evaluate(c)
