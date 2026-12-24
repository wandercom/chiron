# Architecture feedback fixtures

`factory_core.arch_feedback.evaluate(case)` produces a deterministic,
report-only census and recommendation from normalized **synthetic** fixture
evidence. It does not read a repository, authenticate a human, call a model,
fit a classifier, verify real calibration, grant permission, or run anything.
It is separate from the existing architecture scanner and approval system.
A score or vote does not suppress a deterministic finding.

The current fixture mode is `arch-feedback-fixture-v2`. Earlier v1
development fixtures are not compatible. Use either the Python interface or
the fixture-only CLI; neither is a deployed service.

```sh
factory arch-feedback --fixture /path/to/synthetic-fixture.json
```

The CLI reads a regular file of at most 1 MiB as strict UTF-8 JSON. Duplicate
JSON members, malformed input, oversized or nonregular files are refused
with a nonzero exit and no report on stdout. A successful invocation prints
one JSON report and performs no writes or external calls.

## Evidence identities

- The label key hashes the repository, blob, span, rule, policy pin, family,
  effect target, relevant context pin and clone lineage. An unrelated head
  change alone does not invalidate a label; changed relevant context does.
  A missing context pin is incomplete, not proof of absence.
- The prediction key binds that label to the model, feature schema, scoring
  and calibration pins. Prediction support is supplied fixture data, never
  generated or interpreted as real-world confidence.
- The run digest separately binds the exact base, head, tree and evidence pin.
  An old prediction remains historical if its run or label differs from the
  current observation.
- A fixture evaluator's scope, independence and adapter verification are
  explicit normalized inputs. They are not actual identity or proof of
  historical eligibility. A real verifier would have to establish historical
  author/coauthor, reviewer independence, and evidence provenance.

## Minimal example

This synthetic case nominates a confirmed pattern in a calibrated family
without requiring a per-occurrence human vote. The independently specified
fixture policy owns thresholds **per family and verdict**; the calibration
record contributes measured fixture values rather than choosing its own
passing grade. The outcome is advisory, never authority.

```python
from hashlib import sha256
import json
from factory_core.arch_feedback import evaluate


def digest(value):
    data = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        allow_nan=False,
    )
    return sha256(data.encode()).hexdigest()


def pin(label):
    return digest(label)


observation = {
    "repo": "fixture", "blob": pin("blob"), "span": {"start": 1, "end": 2},
    "rule": "core-effect-boundary", "policy_pin": pin("architecture-policy"),
    "family": "direct-effect", "target": "fixture-effect",
    "context_pin": pin("resolved-context"), "lineage": "fixture-lineage",
    "base": pin("base"), "head": pin("head"), "tree": pin("tree"),
    "evidence_pin": pin("source-evidence"), "author": "fixture-author",
    "hard_finding": True, "prediction": None,
}
label = digest(["arch-label-v1", *(
    observation[key] for key in (
        "repo", "blob", "span", "rule", "policy_pin", "family", "target",
        "context_pin", "lineage",
    )
)])
run = digest(["arch-run-v1", label, *(
    observation[key] for key in ("base", "head", "tree", "evidence_pin")
)])
version = {
    "model_pin": pin("model"), "feature_pin": pin("features"),
    "scoring_pin": pin("scoring"), "calibration_pin": pin("calibration"),
}
observation["prediction"] = {
    "label_key": label, "run_digest": run, **version,
    "verdict": "confirmed", "support_bps": 9000,
}
case = {
    "mode": "arch-feedback-fixture-v2",
    "policy": {
        "pin": pin("fixture-routing-policy"), "reviewer_cap": 3,
        "lineage_cap": 4, "exploration_bps": 0, "seed": pin("fixture-seed"),
        "thresholds": [{
            "family": "direct-effect", "verdict": "confirmed",
            "minimum_n": 40, "minimum_precision_lower_bps": 8000,
            "minimum_coverage_bps": 8000, "minimum_support_bps": 8500,
        }],
    },
    "observations": [observation],
    "reviewers": [], "events": [],
    "calibrations": [{
        "family": "direct-effect", "verdict": "confirmed", **version,
        "reference_pin": pin("synthetic-reference"), "reference_verified": True,
        "effective_n": 50, "precision_lower_bps": 8500, "coverage_bps": 9000,
    }],
}
report = evaluate(case)
print(report["rows"][0]["route"], report["rows"][0]["reason"])
print(report["authority"], report["dispatch"], report["training"])
```

Expected output:

```text
known_confirmed fixture-model-calibrated
none False False
```

To supply normalized reviewer feedback, add a scoped reviewer (for example,
`{"id":"fixture-reviewer","weight":2,"repos":["fixture"]}`) and an event
with the exact label key and historical observed run digest:

```python
case["reviewers"] = [{"id": "fixture-reviewer", "weight": 2, "repos": ["fixture"]}]
case["events"] = [{
    "id": "fixture-review-1", "label_key": label, "evaluator": "fixture-reviewer",
    "kind": "human", "adapter_verified": True, "independent": True,
    "operation": "submit", "predecessor": None, "verdict": "confirmed",
    "evidence_pin": pin("fixture-judgment"), "run_digest": run, "at": 1,
}]
report = evaluate(case)
assert report["rows"][0]["reason"] == "fixture-consensus-calibrated"
```

A subsequent `revise` event names its exact predecessor and new verdict; a
`revoke` names the predecessor and has a null verdict. Each evaluator has
one causal chain per label; exact repeated event bytes are idempotent.
Missing predecessors, forks, replay collisions, unknown or ineligible
evaluators and other rejected evidence are quarantined, not votes.
Contrary or uncertain judgment requires review, regardless of weight.
A legitimate verdict on a hard deterministic finding remains a rule-owner
review question.

## Reading the report

Routes are `known_confirmed`, `known_legitimate`, `review_required` and
`incomplete`, all referring to fixture data. Missing thresholds, insufficient
verdict-specific calibration or support, stale predictions, conflicting
feedback and incomplete context cannot create a known route. No per-item
vote is required for an adequately calibrated synthetic model recommendation,
but feedback disagreement always routes to review.

Every row includes active and weighted vote counts, a descriptive per-label
lineage-capped weight, exact prediction/calibration/threshold and policy
digests, causal and rejected evidence dependencies, reason, selection
probability and decision receipt. Weights are not confidence or training
sample counts. Seeded exploration selects by stable label key, including
otherwise unflagged recommendations; the report preserves the pre-exploration
route and reason. This keeps enriched review selections distinguishable from
the counterfactual population. The report records an outer receipt digest and
quarantine without echoing event payloads. Collision variants bind the full
digest set to each affected known label, including unknown-label variants.
Ordinary rejections bind their own payload to their affected label.

Strict fixture input and digest shapes are required. Each input array is
bounded at 10,000 entries; the global total of projected rejected-dependency
references is bounded at 100,000 inclusive. If rejected-evidence fan-out
would exceed that bound, the entire fixture is refused with `ValueError`
before expansion, never truncated or partly reported. Malformed operational
shapes also refuse; validly shaped events with bad causality are quarantined.

The real learning loop still needs an independent evaluator registry,
verified source observations, representative blinded holdouts by repository,
chronology and clone lineage, and qualified calibration and measurement. No
training, score promotion, approval, merge, deletion, production action or
deployment follows from this fixture interface.
