"""Regression cases for U-chiron-3625-1, CapabilityLedger replay.

The delta schema gives each spec a stable ID. A cancellation keeps the full
history (A51, W15) and withdraws that ID's earlier in-flight contributions.
Removing an override reveals the last surviving definition (A52).
"""

import json
from contextlib import chdir
from pathlib import Path
from random import Random

import jsonschema
import pytest

from factory_core.invariant_kernel import CapabilityLedger, InvariantKernel, analyze, load_delta


def _page(role: str, description: str) -> dict:
    return {"id": "page", "roles": [role], "description": description}


def _base_nodes() -> list[dict]:
    return [{"id": "tray", "roles": ["loose"]}, _page("bound", "Original leaf")]


@pytest.fixture
def kernel() -> InvariantKernel:
    return InvariantKernel.from_dict(
        {
            "id": "dye-binder",
            "version": "1",
            "nodes": _base_nodes(),
            "invariants": [
                {
                    "id": "keep-apart",
                    "degree": "D0",
                    "start_roles": ["loose"],
                    "forbidden_terminal_roles": ["bound"],
                }
            ],
        }
    )


def _transfer(relation: str = "dye") -> dict:
    return {"source": "tray", "target": "page", "relation": relation}


def _delta(feature: str, stage: str = "in_flight", *, nodes=(), flows=(), summary="") -> dict:
    return {
        "schema_version": "factory-capability-delta/1",
        "id": feature,
        "stage": stage,
        "summary": summary or f"{stage} {feature}",
        "nodes": list(nodes),
        "flows": list(flows),
    }


def _inventory(ledger: CapabilityLedger) -> dict:
    return {
        "shipped": [entry.to_dict() for entry in ledger.shipped],
        "in_flight": [entry.to_dict() for entry in ledger.in_flight],
    }


def _read(kernel, ledger, history, *, preview=None):
    """A replay or preview must leave the kernel and both inventories intact."""
    original_kernel = kernel.to_dict()
    expected = {
        "shipped": [entry for entry in history if entry["stage"] == "shipped"],
        "in_flight": [entry for entry in history if entry["stage"] != "shipped"],
    }
    entries = history if preview is None else [*history, preview]
    candidate_args = () if preview is None else (load_delta(preview),)

    def read_once(kernel, ledger):
        model = ledger.replay(kernel, *candidate_args).to_dict()
        result = analyze(kernel, ledger, *candidate_args).to_dict()
        assert kernel.to_dict() == original_kernel
        assert _inventory(ledger) == expected
        assert [entry.to_dict() for entry in ledger.deltas(*candidate_args)] == entries
        assert model["delta_order"] == [entry["id"] for entry in entries]
        return model, result

    first = read_once(kernel, ledger)
    assert read_once(kernel, ledger) == first
    restored_kernel = InvariantKernel.from_dict(json.loads(json.dumps(original_kernel)))
    restored_ledger = CapabilityLedger.from_dict(json.loads(json.dumps(_inventory(ledger))))
    assert read_once(restored_kernel, restored_ledger) == first
    assert read_once(restored_kernel, restored_ledger) == first
    return first


def _step(entry, flow):
    """Data class and rationale belong to the history, outside the public trace."""
    return {
        "source": flow["source"],
        "target": flow["target"],
        "relation": flow["relation"],
        "delta_id": entry["id"],
    }


def _assert_graph(model, active, context=""):
    """Surviving declarations replace nodes by ID and contribute every flow in order."""
    nodes = {node["id"]: node for node in _base_nodes()}
    flows = []
    for entry in active:
        nodes.update((node["id"], node) for node in entry["nodes"])
        for flow in entry["flows"]:
            flows.append({**_step(entry, flow), "delta_summary": entry["summary"]})

    assert model["flows"] == flows, context
    actual_nodes = sorted(model["nodes"], key=lambda node: node["id"])
    assert actual_nodes == [nodes[k] for k in sorted(nodes)], context


def _assert_active(view, active, status, *, via=()):
    """A violation must follow the expected route and cite only surviving transfers."""
    model, result = view
    context = f"After {len(model['delta_order'])} entries, verdict was {result['status']}"
    _assert_graph(model, active, context)
    assert result["status"] == status, context
    assert result["checked_invariants"] == ["keep-apart"]
    assert result["unsupported"] == []
    if status == "satisfied":
        assert result["violations"] == []
        return

    (violation,) = result["violations"]
    assert violation["invariant_id"] == "keep-apart"
    assert violation["degree"] == "D0"
    path = ["tray", *via, "page"]
    assert violation["path_nodes"] == path
    # Several surviving transfers can tie for shortest. Any one is valid evidence.
    available = [_step(entry, flow) for entry in active for flow in entry["flows"]]
    trace = violation["trace"]
    for step, source, target in zip(trace, path[:-1], path[1:], strict=True):
        assert (step["source"], step["target"]) == (source, target)
        assert step in available
    assert violation["features"] == [step["delta_id"] for step in trace]


def test_cancel_madder_removes_the_path_but_keeps_both_entries(kernel):
    transfer = _delta("madder", flows=[_transfer()])
    stop = _delta("madder", "cancelled")
    pending = CapabilityLedger().append(load_delta(transfer))
    _assert_active(_read(kernel, pending, [transfer]), [transfer], "violated")

    cancelled = pending.append(load_delta(stop))
    _assert_active(_read(kernel, cancelled, [transfer, stop]), [], "satisfied")
    assert _inventory(pending) == {"shipped": [], "in_flight": [transfer]}


def test_cancel_page_override_exposes_the_shipped_violation(kernel):
    print_run = _delta("print", "shipped", flows=[_transfer()])
    cover = _delta("cover", nodes=[_page("blank", "Temporary leaf")])
    stop = _delta("cover", "cancelled")
    shipped = CapabilityLedger(shipped=(load_delta(print_run),))
    _assert_active(_read(kernel, shipped, [print_run]), [print_run], "violated")

    covered = shipped.append(load_delta(cover))
    history = [print_run, cover]
    _assert_active(_read(kernel, covered, history), history, "satisfied")
    uncovered = covered.append(load_delta(stop))
    _assert_active(_read(kernel, uncovered, [*history, stop]), [print_run], "violated")


def test_tombstone_alone_cannot_introduce_its_own_nodes_or_flows(kernel):
    stop = _delta("madder", "cancelled", nodes=[_page("blank", "Unused")], flows=[_transfer()])
    ledger = CapabilityLedger().append(load_delta(stop))
    _assert_active(_read(kernel, ledger, [stop]), [], "satisfied")


@pytest.mark.parametrize("feature,stage", [("madder-lake", "in_flight"), ("madder", "shipped")])
def test_cancellation_spares_other_ids_and_shipped_work(kernel, feature, stage):
    transfer = _delta(feature, stage, nodes=[_page("bound", "Printed leaf")], flows=[_transfer()])
    stop = _delta("madder", "cancelled")
    ledger = CapabilityLedger.from_dict(
        {
            "shipped": [transfer] if stage == "shipped" else [],
            "in_flight": [transfer] if stage == "in_flight" else [],
        }
    ).append(load_delta(stop))
    _assert_active(_read(kernel, ledger, [transfer, stop]), [transfer], "violated")


def test_withdraw_all_matching_edits_then_reactivate_only_new_work(kernel):
    base = _delta(
        "madder", "shipped", nodes=[_page("blank", "Unbound stock")], flows=[_transfer("stamp")]
    )
    first = _delta("madder", flows=[_transfer("wash")])
    other = _delta("fold", nodes=[_page("bound", "Folded leaf")], flows=[_transfer("wash")])
    second = _delta("madder", nodes=[_page("blank", "Mask")])
    stop = _delta("madder", "cancelled")
    fresh = _delta("madder", nodes=[_page("blank", "New leaf")], flows=[_transfer("glaze")])
    ledger = CapabilityLedger(shipped=(load_delta(base),))
    for edit in (first, other, second):
        ledger = ledger.append(load_delta(edit))
    history = [base, first, other, second]
    _assert_active(_read(kernel, ledger, history), history, "satisfied")

    ledger = ledger.append(load_delta(stop)).append(load_delta(stop))
    history.extend([stop, stop])
    _assert_active(_read(kernel, ledger, history), [base, other], "violated")
    ledger = ledger.append(load_delta(fresh))
    _assert_active(_read(kernel, ledger, [*history, fresh]), [base, other, fresh], "satisfied")

    # Removing a hidden override first must not disturb the top layer. Once both
    # are gone, the shipped leaf still takes precedence over the kernel default.
    unfold = _delta("fold", "cancelled")
    ledger = ledger.append(load_delta(unfold))
    history.extend([fresh, unfold])
    _assert_active(_read(kernel, ledger, history), [base, fresh], "satisfied")
    ledger = ledger.append(load_delta(stop))
    _assert_active(_read(kernel, ledger, [*history, stop]), [base], "satisfied")


def test_candidate_cancellation_does_not_change_the_underlying_ledger(kernel):
    transfer = _delta("madder", flows=[_transfer()])
    ledger = CapabilityLedger().append(load_delta(transfer))
    stop = _delta("madder", "cancelled")
    _assert_active(_read(kernel, ledger, [transfer], preview=stop), [], "satisfied")
    _assert_active(_read(kernel, ledger, [transfer]), [transfer], "violated")


def test_candidate_can_reuse_a_cancelled_id_to_complete_a_shipped_path(kernel):
    dip = {"source": "tray", "target": "pad", "relation": "dip"}
    press = {"source": "pad", "target": "page", "relation": "press"}
    base = _delta("ink", "shipped", nodes=[{"id": "pad", "roles": ["dry"]}], flows=[dip])
    stop = _delta("madder", "cancelled")
    ledger = CapabilityLedger(shipped=(load_delta(base),)).append(load_delta(stop))
    fresh = _delta("madder", "candidate", flows=[press])
    preview = _read(kernel, ledger, [base, stop], preview=fresh)
    _assert_active(preview, [base, fresh], "violated", via=("pad",))
    _assert_active(_read(kernel, ledger, [base, stop]), [base], "satisfied")


def test_withdrawing_the_middle_transfer_preserves_both_ends_of_the_path(kernel):
    dip = _delta(
        "ink",
        "shipped",
        nodes=[{"id": "pad", "roles": ["dry"]}],
        flows=[{"source": "tray", "target": "pad", "relation": "dip"}],
    )
    roll = _delta(
        "madder",
        nodes=[{"id": "sample", "roles": ["spare"]}],
        flows=[
            {"source": "pad", "target": "plate", "relation": "roll"},
            {"source": "pad", "target": "sample", "relation": "dab"},
        ],
    )
    press = _delta(
        "print",
        nodes=[{"id": "plate", "roles": ["inked"]}],
        flows=[{"source": "plate", "target": "page", "relation": "press"}],
    )
    ledger = CapabilityLedger(shipped=(load_delta(dip),))
    ledger = ledger.append(load_delta(roll)).append(load_delta(press))
    history = [dip, roll, press]
    _assert_active(_read(kernel, ledger, history), history, "violated", via=("pad", "plate"))

    # Even a nonempty tombstone cannot replace the withdrawn route with its own.
    stop = _delta("madder", "cancelled", nodes=[_page("blank", "Unused")], flows=[_transfer()])
    ledger = ledger.append(load_delta(stop))
    _assert_active(_read(kernel, ledger, [*history, stop]), [dip, press], "satisfied")


def test_withdrawing_a_node_keeps_the_unrelated_flow_and_fails_closed(kernel):
    node = _delta("rack", nodes=[{"id": "peg", "roles": ["dry"]}])
    hang = _delta("hang", flows=[{"source": "tray", "target": "peg", "relation": "hang"}])
    stop = _delta("rack", "cancelled")
    ledger = CapabilityLedger().append(load_delta(node)).append(load_delta(hang))
    _assert_active(_read(kernel, ledger, [node, hang]), [node, hang], "satisfied")
    ledger = ledger.append(load_delta(stop))
    model, result = _read(kernel, ledger, [node, hang, stop])
    _assert_graph(model, [hang], f"After withdrawing rack, verdict was {result['status']}")
    assert ledger.replay(kernel).unknown_endpoints() == ("peg",)
    assert result["status"] == "unsupported"
    assert result["violations"] == []
    (reason,) = result["unsupported"]
    assert reason["invariant_id"] == "keep-apart"
    assert reason["reason"] == "undeclared_graph_endpoint"
    assert "peg" in reason["detail"]

    unhang = _delta("hang", "cancelled")
    cleared = ledger.append(load_delta(unhang))
    _assert_active(_read(kernel, cleared, [node, hang, stop, unhang]), [], "satisfied")
    assert cleared.replay(kernel).unknown_endpoints() == ()


def test_cancelled_payload_still_requires_a_valid_flow():
    with pytest.raises(jsonschema.ValidationError) as error:
        load_delta(_delta("madder", "cancelled", flows=[{"source": "tray"}]))
    assert list(error.value.absolute_path) == ["flows", 0]
    assert error.value.validator == "required"


def test_reactivation_after_reload_uses_only_the_fresh_transfer(kernel, tmp_path: Path):
    old_flow = {**_transfer("wash"), "data_class": "pigment", "rationale": "Tint the proof"}
    transfer = _delta("madder", nodes=[_page("blank", "Proof")], flows=[old_flow])
    stop = _delta("madder", "cancelled")
    pending = CapabilityLedger().append(load_delta(transfer))
    _assert_active(_read(kernel, pending, [transfer]), [transfer], "satisfied")
    saved = json.dumps(_inventory(pending.append(load_delta(stop))))
    fresh = _delta("madder", flows=[_transfer("finish")], summary="Final pass")

    # The JSON history alone must suffice to resume in a clean working directory.
    with chdir(tmp_path):
        restored = CapabilityLedger.from_dict(json.loads(saved))
        resumed = restored.append(load_delta(fresh))
        view = _read(kernel, resumed, [transfer, stop, fresh])
        previous = _read(kernel, restored, [transfer, stop])
        assert list(tmp_path.iterdir()) == []
    _assert_active(view, [fresh], "violated")
    _assert_active(previous, [], "satisfied")


def _edits(seed: int):
    rng = Random(seed)
    for step in range(50):
        feature = rng.choice(("madder", "madder-lake", "woad", "weld"))
        action = rng.choice(("transfer", "override", "both", "cancel", "cancel"))
        if action == "cancel":
            yield _delta(feature, "cancelled")
        else:
            leaf = _page(rng.choice(("bound", "blank")), f"Leaf {step}")
            yield _delta(
                feature,
                nodes=[leaf] if action != "transfer" else [],
                flows=[_transfer(f"dye-{step}")] if action != "override" else [],
                summary=f"Pass {step}",
            )


@pytest.mark.parametrize("seed", range(10))
def test_replay_after_each_of_50_actions(kernel, seed):
    """An old flow, a lost override or an overbroad withdrawal breaks a history prefix."""
    ledger = CapabilityLedger()
    history = []
    active = []
    checkpoints = []
    for edit in _edits(seed):
        if edit["stage"] == "cancelled":
            active = [entry for entry in active if entry["id"] != edit["id"]]
        else:
            active.append(edit)
        history.append(edit)
        ledger = ledger.append(load_delta(edit))

        # In this two-node graph, the latest surviving leaf and any live transfer
        # decide reachability independently of the analyzer and its path search.
        leaves = [node for entry in active for node in entry["nodes"]]
        bound = not leaves or "bound" in leaves[-1]["roles"]
        conflict = bound and any(entry["flows"] for entry in active)
        view = _read(kernel, ledger, history)
        checkpoints.append((view, tuple(active), "violated" if conflict else "satisfied"))

    # Exercise all 50 actions even when an early cancellation leaves stale capabilities.
    for view, surviving, status in checkpoints:
        _assert_active(view, surviving, status)
