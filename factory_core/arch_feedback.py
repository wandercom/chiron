"""Pure fixture-only feedback census; recommendation weights confer no authority."""

import hashlib
import json
import re
from collections import defaultdict
from typing import Any

_MODE = "arch-feedback-fixture-v2"
_MAX_REJECTED_REFERENCES = 100_000
_VERDICTS = ("confirmed", "legitimate", "uncertain")
_ID = re.compile(r"[A-Za-z0-9_.:/@-]{1,128}")
_PIN = re.compile(r"[0-9a-f]{64}")
_PRED_KEY = ("model_pin", "feature_pin", "scoring_pin", "calibration_pin")
_CAL_KEY = ("family", *_PRED_KEY, "verdict")


def _require(condition: bool) -> None:
    if not condition:
        raise ValueError("malformed architecture feedback fixture")


def _keys(value: Any, names: str) -> None:
    _require(type(value) is dict and set(value) == set(names.split()))


def _id(value: Any) -> bool:
    return type(value) is str and _ID.fullmatch(value) is not None


def _pin(value: Any) -> bool:
    return type(value) is str and _PIN.fullmatch(value) is not None and value != "0" * 64


def _integer(value: Any, low: int = 0, high: int = 10000) -> bool:
    return type(value) is int and low <= value <= high


def _array(value: Any) -> bool:
    return type(value) is list and len(value) <= 10000


def _digest(value: Any) -> str:
    data = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    return hashlib.sha256(data.encode()).hexdigest()


def _calibration_key(value: dict[str, Any]) -> tuple[str, ...]:
    return tuple(value[k] for k in _CAL_KEY)


def _label(obs: dict[str, Any]) -> str:
    return _digest(
        [
            "arch-label-v1",
            *(
                obs[k]
                for k in (
                    "repo",
                    "blob",
                    "span",
                    "rule",
                    "policy_pin",
                    "family",
                    "target",
                    "context_pin",
                    "lineage",
                )
            ),
        ]
    )


def _run(obs: dict[str, Any], label: str) -> str:
    return _digest(
        ["arch-run-v1", label, *(obs[k] for k in ("base", "head", "tree", "evidence_pin"))]
    )


def _validate_observation(obs: Any) -> None:
    _keys(
        obs,
        "repo blob span rule policy_pin family target context_pin lineage base head tree "
        "evidence_pin author hard_finding prediction",
    )
    _require(all(_id(obs[k]) for k in ("repo", "rule", "family", "target", "lineage", "author")))
    _require(
        all(_pin(obs[k]) for k in ("blob", "policy_pin", "base", "head", "tree", "evidence_pin"))
    )
    _require(obs["context_pin"] is None or _pin(obs["context_pin"]))
    _require(type(obs["hard_finding"]) is bool)
    span = obs["span"]
    _keys(span, "start end")
    _require(
        _integer(span["start"], 0, 2**31 - 1)
        and _integer(span["end"], 1, 2**31 - 1)
        and span["start"] < span["end"]
    )
    prediction = obs["prediction"]
    if prediction is not None:
        _keys(
            prediction,
            "label_key run_digest model_pin feature_pin scoring_pin calibration_pin "
            "verdict support_bps",
        )
        _require(all(_pin(prediction[k]) for k in ("label_key", "run_digest", *_PRED_KEY)))
        _require(prediction["verdict"] in _VERDICTS and type(prediction["verdict"]) is str)
        _require(_integer(prediction["support_bps"]))


def _validate_event(event: Any) -> None:
    _keys(
        event,
        "id label_key evaluator kind adapter_verified independent operation predecessor "
        "verdict evidence_pin run_digest at",
    )
    _require(_id(event["id"]) and _id(event["evaluator"]))
    _require(all(_pin(event[k]) for k in ("label_key", "evidence_pin", "run_digest")))
    _require(event["kind"] in ("human", "bot") and type(event["kind"]) is str)
    _require(all(type(event[k]) is bool for k in ("adapter_verified", "independent")))
    _require(
        event["operation"] in ("submit", "revise", "revoke") and type(event["operation"]) is str
    )
    _require(event["predecessor"] is None or _id(event["predecessor"]))
    _require(
        event["verdict"] is None
        or (type(event["verdict"]) is str and event["verdict"] in _VERDICTS)
    )
    operation = event["operation"]
    _require((operation == "submit") == (event["predecessor"] is None))
    _require((operation == "revoke") == (event["verdict"] is None))
    _require(_integer(event["at"], 0, 2**53 - 1))


def _validate_calibration(cal: Any) -> None:
    _keys(
        cal,
        "family model_pin feature_pin scoring_pin calibration_pin verdict reference_pin "
        "reference_verified effective_n precision_lower_bps coverage_bps",
    )
    _require(_id(cal["family"]) and all(_pin(cal[k]) for k in (*_PRED_KEY, "reference_pin")))
    _require(type(cal["verdict"]) is str and cal["verdict"] in ("confirmed", "legitimate"))
    _require(type(cal["reference_verified"]) is bool)
    _require(_integer(cal["effective_n"], 0, 1_000_000))
    _require(all(_integer(cal[k]) for k in ("precision_lower_bps", "coverage_bps")))


def _validate_threshold(threshold: Any) -> None:
    _keys(
        threshold,
        "family verdict minimum_n minimum_precision_lower_bps minimum_coverage_bps "
        "minimum_support_bps",
    )
    _require(
        _id(threshold["family"])
        and type(threshold["verdict"]) is str
        and threshold["verdict"] in ("confirmed", "legitimate")
    )
    _require(_integer(threshold["minimum_n"], 1, 1_000_000))
    _require(
        all(
            _integer(threshold[k])
            for k in ("minimum_precision_lower_bps", "minimum_coverage_bps", "minimum_support_bps")
        )
    )


def _eligible(
    event: dict[str, Any], obs: dict[str, Any] | None, reviewer: dict[str, Any] | None
) -> str | None:
    if obs is None:
        return "unknown-label"
    if obs["context_pin"] is None:
        return "incomplete-context"
    if not event["adapter_verified"]:
        return "unverified"
    if event["kind"] != "human":
        return "nonhuman"
    if not event["independent"]:
        return "not-independent"
    if event["evaluator"] == obs["author"]:
        return "author"
    if reviewer is None:
        return "unknown-reviewer"
    if obs["repo"] not in reviewer["repos"]:
        return "scope"
    return None


def _chain(events: list[dict[str, Any]]) -> dict[str, Any] | None:
    """A valid chain has one root and one chronological successor at most."""
    if not events:
        return None
    by_id = {event["id"]: event for event in events}
    successors: dict[str, list[dict[str, Any]]] = defaultdict(list)
    roots = []
    for event in events:
        predecessor = event["predecessor"]
        operation = event["operation"]
        if operation == "submit":
            if predecessor is not None or event["verdict"] is None:
                return None
            roots.append(event)
        else:
            parent = by_id.get(predecessor)
            if (
                parent is None
                or parent["at"] >= event["at"]
                or parent["operation"] == "revoke"
                or (operation == "revoke") != (event["verdict"] is None)
            ):
                return None
            successors[predecessor].append(event)
    if len(roots) != 1 or any(len(children) != 1 for children in successors.values()):
        return None
    head = roots[0]
    count = 1
    while head["id"] in successors:
        head = successors[head["id"]][0]
        count += 1
    return head if count == len(events) else None


def _check_projection_bound(groups: list[tuple[dict[str, str], set[str]]]) -> None:
    """Count compact references before expanding any label's projection."""
    _require(sum(len(labels) for _projection, labels in groups) <= _MAX_REJECTED_REFERENCES)


def _ledger(
    events: list[dict[str, Any]],
    observations: dict[str, dict[str, Any]],
    reviewers: dict[str, dict[str, Any]],
) -> tuple[
    dict[str, list[dict[str, Any]]],
    dict[str, list[dict[str, str]]],
    set[str],
    list[dict[str, str]],
    dict[str, list[dict[str, str]]],
]:
    by_event: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    for event in events:
        _validate_event(event)
        by_event[event["id"]][_digest(event)] = event
    rejected: list[dict[str, str]] = []
    rejected_dependencies: dict[str, list[dict[str, str]]] = defaultdict(list)
    projections: list[tuple[dict[str, str], set[str]]] = []

    def reject(event: dict[str, Any], reason: str, affected: set[str] | None = None) -> None:
        projection = dict(event_id=event["id"], reason=reason, event_digest=_digest(event))
        rejected.append(projection)
        labels = affected if affected is not None else {event["label_key"]} & observations.keys()
        projections.append((projection, labels))

    invalid: set[tuple[str, str]] = set()
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for payloads in by_event.values():
        if len(payloads) > 1:
            affected = {event["label_key"] for event in payloads.values()} & observations.keys()
            for event in payloads.values():
                reject(event, "duplicate-conflict", affected)
                invalid.add((event["label_key"], event["evaluator"]))
            continue
        event = next(iter(payloads.values()))
        label, evaluator = event["label_key"], event["evaluator"]
        reason = _eligible(event, observations.get(label), reviewers.get(evaluator))
        if reason is not None:
            reject(event, reason)
        else:
            grouped[label, evaluator].append(event)
    votes: dict[str, list[dict[str, Any]]] = defaultdict(list)
    dependencies: dict[str, list[dict[str, str]]] = defaultdict(list)
    for group, chain in sorted(grouped.items()):
        label, _evaluator = group
        head = _chain(chain) if group not in invalid else None
        if head is None:
            invalid.add(group)
            for event in chain:
                reject(event, "invalid-chain")
            continue
        dependencies[label].extend(dict(event_id=e["id"], event_digest=_digest(e)) for e in chain)
        if head["verdict"] is not None:
            votes[label].append(head)

    _check_projection_bound(projections)
    for projection, labels in projections:
        for label in labels:
            # Edits to quarantine or other rows must leave this row's receipt valid.
            rejected_dependencies[label].append(projection.copy())

    def rejection_key(row: dict[str, str]) -> tuple[str, str, str]:
        return row["event_id"], row["reason"], row["event_digest"]

    return (
        votes,
        dependencies,
        {label for label, _ in invalid},
        sorted(rejected, key=rejection_key),
        {label: sorted(items, key=rejection_key) for label, items in rejected_dependencies.items()},
    )


def _route(
    obs: dict[str, Any],
    label: str,
    run: str,
    active: dict[str, int],
    conflict: bool,
    cal: dict[str, Any] | None,
    threshold: dict[str, Any] | None,
) -> tuple[str, str, str]:
    prediction = obs["prediction"]
    current = (
        prediction is not None
        and prediction["label_key"] == label
        and prediction["run_digest"] == run
    )
    status = "missing"
    if prediction is not None and not current:
        status = "stale"
    elif prediction is not None and prediction["verdict"] != "uncertain" and threshold is None:
        status = "missing-threshold"
    elif cal is not None and threshold is not None:
        adequate = (
            cal["reference_verified"]
            and cal["effective_n"] >= threshold["minimum_n"]
            and cal["precision_lower_bps"] >= threshold["minimum_precision_lower_bps"]
            and cal["coverage_bps"] >= threshold["minimum_coverage_bps"]
            and prediction["support_bps"] >= threshold["minimum_support_bps"]
        )
        status = "fixture-adequate" if adequate else "insufficient"
    if obs["context_pin"] is None:
        return "incomplete", "incomplete-context", status
    if conflict or (active["confirmed"] and active["legitimate"]):
        return "review_required", "conflicting-feedback", status
    if obs["hard_finding"] and (
        active["legitimate"] or (current and prediction["verdict"] == "legitimate")
    ):
        return "review_required", "hard-rule-disagreement", status
    if active["uncertain"]:
        return "review_required", "uncertain-feedback", status
    if prediction is None:
        return "review_required", "missing-prediction", status
    if not current:
        return "review_required", "stale-prediction", status
    if prediction["verdict"] == "uncertain":
        return "review_required", "prediction-disagreement", status
    if status == "missing-threshold":
        return "review_required", "missing-threshold", status
    if status == "missing":
        return "review_required", "missing-calibration", status
    if status != "fixture-adequate":
        return "review_required", "insufficient-calibration", status
    verdict = prediction["verdict"]
    if any(active[v] for v in _VERDICTS if v != verdict):
        return "review_required", "prediction-disagreement", status
    reason = "fixture-consensus-calibrated" if active[verdict] else "fixture-model-calibrated"
    return "known_" + verdict, reason, status


def evaluate(case: dict[str, Any]) -> dict[str, Any]:
    """Census normalized fixture evidence; no actual identity, confidence or grant."""
    _keys(case, "mode policy observations reviewers events calibrations")
    _require(case["mode"] == _MODE and type(case["mode"]) is str)
    policy = case["policy"]
    _keys(policy, "pin reviewer_cap lineage_cap exploration_bps seed thresholds")
    _require(_pin(policy["pin"]) and _pin(policy["seed"]))
    _require(all(_integer(policy[k], 1) for k in ("reviewer_cap", "lineage_cap")))
    _require(_integer(policy["exploration_bps"]) and _array(policy["thresholds"]))
    thresholds = {}
    for threshold in policy["thresholds"]:
        _validate_threshold(threshold)
        key = (threshold["family"], threshold["verdict"])
        _require(key not in thresholds)
        thresholds[key] = threshold
    _require(all(_array(case[k]) for k in ("observations", "reviewers", "events", "calibrations")))
    observations = {}
    for obs in case["observations"]:
        _validate_observation(obs)
        label = _label(obs)
        _require(label not in observations)
        observations[label] = obs
    reviewers = {}
    for reviewer in case["reviewers"]:
        _keys(reviewer, "id weight repos")
        _require(
            _id(reviewer["id"])
            and _integer(reviewer["weight"], 1)
            and reviewer["id"] not in reviewers
        )
        repos = reviewer["repos"]
        _require(
            _array(repos)
            and bool(repos)
            and all(_id(r) for r in repos)
            and len(set(repos)) == len(repos)
        )
        reviewers[reviewer["id"]] = reviewer
    calibrations = {}
    for cal in case["calibrations"]:
        _validate_calibration(cal)
        calibration_key = _calibration_key(cal)
        _require(calibration_key not in calibrations)
        calibrations[calibration_key] = cal
    votes, dependencies, conflicts, quarantined, rejected_dependencies = _ledger(
        case["events"], observations, reviewers
    )
    rows = []
    summary = dict(
        known_confirmed=0,
        known_legitimate=0,
        review_required=0,
        incomplete=0,
        unique_lineages=len({o["lineage"] for o in observations.values()}),
        active_votes=0,
        quarantined_events=len({e["event_id"] for e in quarantined}),
    )
    policy_digest = _digest({**policy, "thresholds": [thresholds[k] for k in sorted(thresholds)]})
    for label, obs in sorted(observations.items()):
        run = _run(obs, label)
        prediction = obs["prediction"]
        cal = (
            calibrations.get(
                (obs["family"], *(prediction[k] for k in _PRED_KEY), prediction["verdict"])
            )
            if prediction is not None
            else None
        )
        threshold = (
            thresholds.get((obs["family"], prediction["verdict"]))
            if prediction is not None
            else None
        )
        active = dict.fromkeys(_VERDICTS, 0)
        weighted = dict.fromkeys(_VERDICTS, 0)
        for event in votes[label]:
            verdict = event["verdict"]
            active[verdict] += 1
            weighted[verdict] += min(
                reviewers[event["evaluator"]]["weight"], policy["reviewer_cap"]
            )
        route, reason, cal_status = _route(
            obs, label, run, active, label in conflicts, cal, threshold
        )
        would_have_route, would_have_reason = route, reason
        sample = int(_digest(["arch-exploration-v1", policy["seed"], label]), 16)
        selected = sample * 10000 < policy["exploration_bps"] * 2**256
        if selected and route.startswith("known_"):
            route, reason = "review_required", "exploration"
        row = dict(
            label_key=label,
            run_digest=run,
            prediction_key=(
                _digest(
                    [
                        "arch-prediction-v1",
                        prediction["label_key"],
                        *(prediction[k] for k in _PRED_KEY),
                    ]
                )
                if prediction is not None
                else None
            ),
            prediction_digest=_digest(prediction) if prediction is not None else None,
            calibration_digest=_digest(cal) if cal is not None else None,
            threshold_digest=_digest(threshold) if threshold is not None else None,
            policy_context_digest=policy_digest,
            family=obs["family"],
            lineage=obs["lineage"],
            hard_finding=obs["hard_finding"],
            active_votes=active,
            weighted_votes=weighted,
            lineage_capped_weight=min(sum(weighted.values()), policy["lineage_cap"]),
            dependencies=sorted(dependencies[label], key=lambda e: e["event_id"]),
            rejected_dependencies=rejected_dependencies.get(label, []),
            calibration_status=cal_status,
            route=route,
            reason=reason,
            would_have_route=would_have_route,
            would_have_reason=would_have_reason,
            exploration_selected=selected,
            exploration_bps=policy["exploration_bps"],
        )
        row["decision_receipt"] = _digest(row)
        rows.append(row)
        summary[route] += 1
        summary["active_votes"] += sum(active.values())
    output = dict(
        mode=_MODE,
        policy_pin=policy["pin"],
        rows=rows,
        quarantine=quarantined,
        summary=summary,
        authority="none",
        dispatch=False,
        training=False,
        production_qualified=False,
    )
    output["receipt_digest"] = _digest(output)
    return output
