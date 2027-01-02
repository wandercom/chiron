"""Regression for U-chiron-3991-1. A line feed is never part of a registry key."""

import json
import tomllib
from collections.abc import Iterator, Mapping
from pathlib import Path
from random import Random
from string import ascii_lowercase, digits
from time import perf_counter

import pytest

from factory_core.target import TargetManifestError, load_target_manifest_bytes

SEEDS = (15, 27, 36, 37, 79, 113, 234, 286, 798, 985)
KINDS = ("repo", "knowledge", "compliance", "idp", "artifact_sink")
CLEAN_NAMES = ("a", "z9", "a__b", "tail_", "key_0")
INVALID_NAMES = ("", "_k", "3k", "Upper", "aZ", "a-b", "a ", "a\nb", "a\r\n", "é", "k\uff19")
MANIFEST = """\
schema_version = "factory-target-manifest/2"
target_id = "fixture"
[repo]
url = "https://example.invalid/fixture.git"
ref = "main"
[compliance]
rules_path = "rules.json"
[build]
max_attempts = 2
construction_modes = ["regenerate"]
[build.signal]
signal_pass_deadline = 2
signal_pass_warn = 1
signal_wall_clock_cap_hours = 24
[adapters]
"""


def test_adapter_name_orders() -> None:
    """Accepting a final LF, even after fixing another field, must fail this sequence."""
    started = perf_counter()
    failures = []
    for seed in SEEDS:
        orders = list(_orders(Random(seed)))
        assert len(orders) == 50
        for step, names in enumerate(orders, 1):
            try:
                _check_order(names)
            except AssertionError as error:
                # Exercise all ten histories even on the unfixed loader.
                failures.append(f"{seed=} {step=} {names!r} — {error}")
    assert perf_counter() - started < 30
    if failures:
        pytest.fail(f"{len(failures)} of 500 actions failed. First failure — {failures[0]}")


def _orders(rng: Random) -> Iterator[dict[str, str]]:
    kinds = rng.sample(KINDS, len(KINDS))
    clean = {kind: f"{kind}_{rng.randrange(100)}" for kind in kinds}
    for index, kind in enumerate(kinds):
        for value in ("shard_6\n\n", "shard_6\n", "shard_6"):
            yield clean | {kind: value}

        other = kinds[index - 1]
        peer_error = clean | {kind: "shard_6", other: rng.choice(INVALID_NAMES)}
        yield peer_error
        clean[kind] = CLEAN_NAMES[index]
        both = peer_error | {kind: clean[kind] + "\n"}
        yield both
        yield dict(reversed(both.items()))

        # Repair only the other field. The remaining LF must still prevent acceptance.
        remaining = clean | {kind: clean[kind] + "\n"}
        yield dict(reversed(remaining.items()))
        yield remaining
        yield clean.copy()
        yield dict(reversed(clean.items()))


def _check_order(names: dict[str, str]) -> None:
    # Derive the verdict directly from the ticket's ASCII alphabet.
    invalid = {
        kind: name
        for kind, name in names.items()
        if not name
        or name[0] not in ascii_lowercase
        or any(c not in ascii_lowercase + digits + "_" for c in name[1:])
    }
    raw = _manifest_bytes(names)
    try:
        manifest = load_target_manifest_bytes(raw)
    except TargetManifestError as error:
        # With two bad names either may be reported, but never a trimmed value.
        assert any(
            f"adapter selection {kind}={name!r} is not a registered adapter name" in str(error)
            for kind, name in invalid.items()
        ), str(error)
    else:
        assert not invalid, f"accepted invalid names {invalid!r}"
        assert manifest.adapters == names
        assert manifest.raw["adapters"] == names
    assert list(tomllib.loads(raw.decode())["adapters"].items()) == list(names.items())


def _manifest_bytes(names: Mapping[str, str | int]) -> bytes:
    # TOML basic strings share JSON's escapes for these inputs, including a literal LF.
    fields = "".join(f"{kind} = {json.dumps(name)}\n" for kind, name in names.items())
    return (MANIFEST + fields).encode()


def test_non_string_selection_is_refused_even_with_a_permissive_schema(tmp_path: Path) -> None:
    """Dropping the type guard must not let a number through or leak a TypeError."""
    schema = tmp_path / "schema.json"
    schema.write_text('{"type": "object"}', encoding="utf-8")
    raw = _manifest_bytes(dict.fromkeys(KINDS, "valid") | {"idp": 7})
    with pytest.raises(TargetManifestError, match="idp=7 is not a registered adapter name"):
        load_target_manifest_bytes(raw, schema_path=schema)


@pytest.mark.parametrize("reference", ["module.py", "module.part:load"])
def test_code_references_keep_their_distinct_refusal(reference: str) -> None:
    """A generic name error must not hide a code reference in an adapter selection."""
    raw = _manifest_bytes(dict.fromkeys(KINDS, "valid") | {"knowledge": reference})
    with pytest.raises(TargetManifestError, match="code reference") as refusal:
        load_target_manifest_bytes(raw)
    assert repr(reference) in str(refusal.value)
