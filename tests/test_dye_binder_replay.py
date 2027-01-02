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


def _shipped_dip() -> dict:
    return _delta(
        "ink",
        "shipped",
        nodes=[{"id": "pad", "roles": ["dry"]}],
        flows=[{"source": "tray", "target": "pad", "relation": "dip"}],
    )


def _inventory(ledger: CapabilityLedger) -> dict:
    return {
        "shipped": [entry.to_dict() for entry in ledger.shipped],
        "in_flight": [entry.to_dict() for entry in ledger.in_flight],
    }


def _reload(ledger: CapabilityLedger) -> CapabilityLedger:
    return CapabilityLedger.from_dict(json.loads(json.dumps(_inventory(ledger))))


def _read(kernel, ledger, in_flight=(), *, shipped=(), preview=None):
    """A replay or preview must leave the kernel and both inventories intact."""
    original_kernel = kernel.to_dict()
    # A stage label alone cannot tell us which inventory the caller supplied.
    expected = {"shipped": list(shipped), "in_flight": list(in_flight)}
    entries = [*shipped, *in_flight]
    if preview is not None:
        entries.append(preview)
    candidate_args = () if preview is None else (load_delta(preview),)

    def check_history(kernel, ledger):
        assert kernel.to_dict() == original_kernel
        assert _inventory(ledger) == expected
        assert [entry.to_dict() for entry in ledger.deltas(*candidate_args)] == entries

    def read_model(kernel, ledger):
        model = ledger.replay(kernel, *candidate_args).to_dict()
        assert model["delta_order"] == [entry["id"] for entry in entries]
        check_history(kernel, ledger)
        return model

    def read_analysis(kernel, ledger):
        analysis = analyze(kernel, ledger, *candidate_args)
        result = analysis.to_dict()
        # This D0 rule must block both a proven conflict and an unknown endpoint.
        assert analysis.blocked is (result["status"] != "satisfied")
        assert analysis.satisfied is (result["status"] == "satisfied")
        check_history(kernel, ledger)
        return result

    model = read_model(kernel, ledger)
    result = read_analysis(kernel, ledger)
    assert read_model(kernel, ledger) == model
    assert read_analysis(kernel, ledger) == result

    # A caller loading the history can ask for a verdict without first replaying it.
    restored_kernel = InvariantKernel.from_dict(json.loads(json.dumps(original_kernel)))
    restored_ledger = _reload(ledger)
    for _ in range(2):
        assert read_analysis(restored_kernel, restored_ledger) == result
        assert read_model(restored_kernel, restored_ledger) == model
    return model, result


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
    baseline = CapabilityLedger(shipped=(load_delta(print_run),))
    _assert_active(_read(kernel, baseline, shipped=[print_run]), [print_run], "violated")

    covered = baseline.append(load_delta(cover))
    view = _read(kernel, covered, [cover], shipped=[print_run])
    _assert_active(view, [print_run, cover], "satisfied")
    uncovered = covered.append(load_delta(stop))
    view = _read(kernel, uncovered, [cover, stop], shipped=[print_run])
    _assert_active(view, [print_run], "violated")


def test_mixed_stage_cancellation_cannot_revive_a_defaulted_page_override(kernel):
    """Removing only the explicit edit would hide the shipped conflict (A52, W9)."""
    print_run = _delta("print", "shipped", flows=[_transfer()])
    draft = _delta("cover", "candidate", nodes=[_page("blank", "First proof")])
    revision = _delta("cover", "in_flight", nodes=[_page("dry", "Second proof")])
    stop = _delta("cover", "cancelled")

    # The delta schema defaults an omitted stage to candidate. Both edits are pending.
    submitted = draft.copy()
    del submitted["stage"]
    ledger = CapabilityLedger(shipped=(load_delta(print_run),)).append(load_delta(submitted))
    view = _read(kernel, ledger, [draft], shipped=[print_run])
    _assert_active(view, [print_run, draft], "satisfied")

    ledger = ledger.append(load_delta(revision))
    edits = [draft, revision]
    view = _read(kernel, ledger, edits, shipped=[print_run])
    _assert_active(view, [print_run, *edits], "satisfied")

    cancelled = ledger.append(load_delta(stop))
    view = _read(kernel, cancelled, [*edits, stop], shipped=[print_run])
    repeated = _reload(cancelled).append(load_delta(stop))
    retried = _read(kernel, repeated, [*edits, stop, stop], shipped=[print_run])
    _assert_active(view, [print_run], "violated")
    _assert_active(retried, [print_run], "violated")


@pytest.mark.parametrize("stage", ["candidate", "in_flight", "runtime", "shipped"])
def test_cancellation_distinguishes_inventories_even_with_identical_id_and_stage(kernel, stage):
    """Filtering by stage would drop the shipped return or retain the pending transfer."""
    reverse = {"source": "page", "target": "tray", "relation": "return"}
    base = _delta("madder", stage, nodes=[_page("bound", "Printed leaf")], flows=[reverse])
    transfer = _delta("madder", stage, flows=[_transfer()])
    other = _delta("madder-lake", stage, nodes=[{"id": "pad", "roles": ["dry"]}])
    stop = _delta("madder", "cancelled")
    ledger = CapabilityLedger.from_dict({"shipped": [base], "in_flight": [transfer, other]})
    view = _read(kernel, ledger, [transfer, other], shipped=[base])
    _assert_active(view, [base, transfer, other], "violated")

    cancelled = ledger.append(load_delta(stop))
    view = _read(kernel, cancelled, [transfer, other, stop], shipped=[base])
    _assert_active(view, [base, other], "satisfied")

    # The same ID and label can authorize a new transfer without reviving the old one.
    fresh = _delta("madder", stage, flows=[_transfer("glaze")])
    resumed = _reload(cancelled).append(load_delta(fresh))
    view = _read(kernel, resumed, [transfer, other, stop, fresh], shipped=[base])
    _assert_active(view, [base, other, fresh], "violated")


def test_cancelling_a_reused_definition_reveals_the_intervening_edit(kernel):
    """An entry equal to a shipment can still be a removable in-flight override."""
    proof = _delta("cover", "shipped", nodes=[_page("blank", "Proof")])
    bind = _delta("bind", nodes=[_page("bound", "Bound leaf")], flows=[_transfer()])
    stop = _delta("cover", "cancelled")

    # Even the same object can occupy both positions. JSON reload breaks that alias.
    leaf = load_delta(proof)
    ledger = CapabilityLedger(shipped=(leaf,)).append(load_delta(bind)).append(leaf)
    view = _read(kernel, ledger, [bind, proof], shipped=[proof])
    _assert_active(view, [proof, bind, proof], "satisfied")

    cancelled = ledger.append(load_delta(stop))
    view = _read(kernel, cancelled, [bind, proof, stop], shipped=[proof])
    _assert_active(view, [proof, bind], "violated")


def test_tombstone_alone_cannot_introduce_its_own_nodes_or_flows(kernel):
    stop = _delta("madder", "cancelled", nodes=[_page("blank", "Unused")], flows=[_transfer()])
    ledger = CapabilityLedger().append(load_delta(stop))
    _assert_active(_read(kernel, ledger, [stop]), [], "satisfied")


@pytest.mark.parametrize("feature,stage", [("madder-lake", "in_flight"), ("madder", "shipped")])
def test_cancellation_spares_other_ids_and_shipped_work(kernel, feature, stage):
    transfer = _delta(feature, stage, nodes=[_page("bound", "Printed leaf")], flows=[_transfer()])
    stop = _delta("madder", "cancelled")
    shipped = [transfer] if stage == "shipped" else []
    pending = [transfer] if stage == "in_flight" else []
    ledger = CapabilityLedger.from_dict({"shipped": shipped, "in_flight": pending})
    view = _read(kernel, ledger.append(load_delta(stop)), [*pending, stop], shipped=shipped)
    _assert_active(view, [transfer], "violated")


def test_tombstone_in_shipped_history_cannot_erase_a_shipment_or_block_later_work(kernel):
    original = _delta("madder", "shipped", flows=[_transfer("stamp")])
    stop = _delta("madder", "cancelled", nodes=[_page("blank", "Unused")])
    fresh = _delta("madder", flows=[{"source": "page", "target": "tray", "relation": "return"}])
    shipped = [original, stop]
    ledger = CapabilityLedger.from_dict({"shipped": shipped, "in_flight": [fresh]})

    view = _read(kernel, ledger, [fresh], shipped=shipped)
    _assert_active(view, [original, fresh], "violated")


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
    history = [first, other, second]
    _assert_active(_read(kernel, ledger, history, shipped=[base]), [base, *history], "satisfied")

    ledger = ledger.append(load_delta(stop)).append(load_delta(stop))
    history.extend([stop, stop])
    _assert_active(_read(kernel, ledger, history, shipped=[base]), [base, other], "violated")
    ledger = ledger.append(load_delta(fresh))
    history.append(fresh)
    view = _read(kernel, ledger, history, shipped=[base])
    _assert_active(view, [base, other, fresh], "satisfied")

    # Removing a hidden override first must not disturb the top layer. Once both
    # are gone, the shipped leaf still takes precedence over the kernel default.
    unfold = _delta("fold", "cancelled")
    ledger = ledger.append(load_delta(unfold))
    history.append(unfold)
    _assert_active(_read(kernel, ledger, history, shipped=[base]), [base, fresh], "satisfied")
    ledger = ledger.append(load_delta(stop))
    _assert_active(_read(kernel, ledger, [*history, stop], shipped=[base]), [base], "satisfied")


def test_candidate_cancellation_does_not_change_the_underlying_ledger(kernel):
    transfer = _delta("madder", flows=[_transfer()])
    ledger = CapabilityLedger().append(load_delta(transfer))
    stop = _delta("madder", "cancelled")
    _assert_active(_read(kernel, ledger, [transfer], preview=stop), [], "satisfied")
    _assert_active(_read(kernel, ledger, [transfer]), [transfer], "violated")


def test_candidate_can_reuse_a_cancelled_id_to_complete_a_shipped_path(kernel):
    base = _shipped_dip()
    press = {"source": "pad", "target": "page", "relation": "press"}
    stop = _delta("madder", "cancelled")
    ledger = CapabilityLedger(shipped=(load_delta(base),)).append(load_delta(stop))
    fresh = _delta("madder", "candidate", flows=[press])
    preview = _read(kernel, ledger, [stop], shipped=[base], preview=fresh)
    _assert_active(preview, [base, fresh], "violated", via=("pad",))
    _assert_active(_read(kernel, ledger, [stop], shipped=[base]), [base], "satisfied")


def test_cancelling_a_shortcut_still_reports_the_longer_violation(kernel):
    """The verdict alone cannot expose a stale shortcut or a missing shipped hop."""
    dip = _shipped_dip()
    shortcut = _delta("ink", flows=[_transfer("stamp")])
    press = _delta("print", flows=[{"source": "pad", "target": "page", "relation": "press"}])
    stop = _delta("ink", "cancelled")
    pending = [shortcut, press]
    ledger = CapabilityLedger.from_dict({"shipped": [dip], "in_flight": pending})

    # The surviving first hop has the same stable ID as the withdrawn shortcut.
    preview = _read(kernel, ledger, pending, shipped=[dip], preview=stop)
    cancelled = ledger.append(load_delta(stop))
    committed = _read(kernel, cancelled, [*pending, stop], shipped=[dip])
    _assert_active(preview, [dip, press], "violated", via=("pad",))
    _assert_active(committed, [dip, press], "violated", via=("pad",))


def test_withdrawing_the_middle_transfer_preserves_both_ends_of_the_path(kernel):
    dip = _shipped_dip()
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
    view = _read(kernel, ledger, [roll, press], shipped=[dip])
    _assert_active(view, [dip, roll, press], "violated", via=("pad", "plate"))

    # Even a nonempty tombstone cannot replace the withdrawn route with its own.
    stop = _delta("madder", "cancelled", nodes=[_page("blank", "Unused")], flows=[_transfer()])
    ledger = ledger.append(load_delta(stop))
    view = _read(kernel, ledger, [roll, press, stop], shipped=[dip])
    _assert_active(view, [dip, press], "satisfied")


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
