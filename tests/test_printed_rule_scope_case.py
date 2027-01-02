"""U-chiron-3974-1 regression. Folding opaque scope IDs can authorize a different scope."""

from functools import partial
from random import Random

import pytest

from factory_core.tool_policy import (
    DenialProbe,
    ToolAuthorization,
    ToolInvocationDecision,
    ToolPolicy,
    ToolRule,
    authorize_tool_invocation,
)
from tests.test_tool_policy import _bundle, _policy, _roster


@pytest.mark.parametrize("seed", range(10))
def test_printed_rules_preserve_exact_scope_sets(seed: int) -> None:
    """Neither input order nor a retry may merge, drop or invent a spelling."""
    rng = Random(seed)
    actions = []
    for tier in ("allowed", "sign-off-required"):
        # Per tier, retry each of five examples and add 15 generated rules (50 actions per seed).
        for scopes in (
            ["leaf-7X", "leaf-7x"],
            ["leaf-7x", "leaf-7X"],
            ["LeAf-7X"],
            ["LeAf-7X", "LeAf-7X"],
            [],
        ):
            raw = {"tool_id": "clip", "tier": tier, "scope_ids": scopes}
            actions.extend([(raw, tier, frozenset(scopes))] * 2)

        for size in range(15):
            stem = f"Node-{rng.randrange(10_000)}"
            pool = [stem, stem.swapcase(), stem + "X", stem + "x", stem + "ß", stem + "ss"]
            ids = rng.choices(pool, k=size)
            printed = [f" {scope}\t" for scope in ids] + ["", "   "]
            rng.shuffle(printed)
            raw = {"tool_id": " CLiP ", "tier": f" {tier.upper()} ", "scope_ids": printed}
            actions.append((raw, tier, frozenset(ids)))

    # Exercise both tiers even when the very first input reproduces the regression.
    parsed = [ToolRule.from_dict(raw) for raw, _, _ in actions]
    for step, (raw, tier, expected) in enumerate(actions):
        rule = parsed[step]
        assert rule.scope_ids == expected, (step, raw)
        assert (rule.tool_id, rule.tier) == ("clip", tier)
        assert sorted(rule.to_dict()["scope_ids"]) == sorted(expected)


def test_printed_authorization_keeps_both_scope_spellings() -> None:
    """An approval must retain each distinct scope and only exact duplicates may merge."""
    (authorization,) = _bundle().authorizations
    raw = authorization.to_dict()
    raw["scope_ids"] = [" leaf-7X ", "leaf-7x", "leaf-7X", ""]
    assert ToolAuthorization.from_dict(raw).scope_ids == {"leaf-7X", "leaf-7x"}


def test_printed_denial_probe_keeps_the_attempted_scope() -> None:
    """Lowercasing a probe would record a refusal for a different scope."""
    (probe,) = _bundle().denial_probes
    raw = probe.to_dict()
    raw["scope_id"] = " leaf-7X "
    assert DenialProbe.from_dict(raw).scope_id == "leaf-7X"


@pytest.mark.parametrize(
    ("tool_id", "declared", "other_case"),
    [("repo", "leaf-7X", "leaf-7x"), ("release", "staging", "Staging")],
)
def test_invocation_rejects_a_case_only_scope_mismatch(
    tool_id: str, declared: str, other_case: str
) -> None:
    """A valid invocation must fail specifically at the scope check when only case changes."""
    invoke = _invoker(tool_id, [declared])
    assert invoke(scope_id=declared).allowed is True
    refused = invoke(scope_id=other_case)
    assert refused.allowed is False
    assert refused.reason == "tool-scope-outside-policy"


def test_signoff_does_not_transfer_between_two_declared_scopes() -> None:
    """The fixture approves only 'staging', even when the policy lists both spellings."""
    invoke = _invoker("release", ["staging", "Staging"])
    assert invoke(scope_id="staging").allowed is True
    refused = invoke(scope_id="Staging")
    assert refused.allowed is False
    assert refused.reason != "tool-scope-outside-policy"


def _invoker(tool_id: str, scopes: list[str]) -> partial[ToolInvocationDecision]:
    """Build fresh evidence for the printed policy so only the requested scope varies."""
    body = _policy().body()
    for rule in body["rules"]:
        if rule["tool_id"] == tool_id:
            rule["scope_ids"] = scopes
    bundle = _bundle(policy=ToolPolicy.from_dict(body))
    (authorization,) = bundle.authorizations
    return partial(
        authorize_tool_invocation,
        bundle=bundle,
        identity_policy=_roster(),
        principal=authorization.principal,
        tool_id=tool_id,
        invocation_id=authorization.invocation_id,
        attempted_at=authorization.issued_at + 1,
    )
