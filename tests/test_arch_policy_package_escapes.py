"""U-chiron-3970-1 regression for literal package selectors (docs/ARCH-SCAN.md).

JSON may spell a Unicode scalar as two escapes. A leftover surrogate cannot
name a UTF-8 target and must invalidate the entire policy.
"""

import json
from pathlib import Path
from random import Random

import pytest

from factory_core.arch_policy import parse_policy
from tests.arch_scan_support import (
    assert_refusal,
    commit_all,
    init_repo,
    parse_report,
    run_scan,
    write_files,
    write_policy,
)


def _policy(package: str) -> dict:
    return {
        "schema": "factory-arch-policy/1",
        "revision": "r",
        "rules": [
            {
                "id": "u",
                "kind": "forbidden-dependency",
                "from": ["lesson/"],
                "to_packages": [package],
            }
        ],
    }


@pytest.mark.parametrize("prefix", ["page-", "@leaf/page-"], ids=["bare", "scoped"])
@pytest.mark.parametrize(
    "units", ["\udcc4\ud83d", "\ud83d", "\udcc4"], ids=["reversed", "high", "low"]
)
def test_reject_unpaired_package_escapes(prefix: str, units: str) -> None:
    """Returning a repaired selector or leaking an encoding error both break the contract."""
    data = json.dumps(_policy(prefix + units), ensure_ascii=True).encode("ascii")
    with pytest.raises(ValueError, match=r"\Ainvalid selector\Z"):
        parse_policy(data)


@pytest.mark.parametrize("prefix", ["page-", "@leaf/page-"], ids=["bare", "scoped"])
def test_paired_escapes_and_literal_utf8_preserve_the_package(prefix: str) -> None:
    """Rejecting all surrogate escapes or replacing the pair loses a valid package name."""
    escaped = json.dumps(_policy(prefix + "\ud83d\udcc4"), ensure_ascii=True).encode("ascii")
    literal = json.dumps(_policy(prefix + "📄"), ensure_ascii=False).encode("utf-8")
    for data in (escaped, literal):
        assert parse_policy(data)["rules"][0]["to_packages"] == [prefix + "📄"]


def _edits(rng: Random) -> list[tuple[str, bytes, list[dict]]]:
    """Shuffle three edits, add blank lines to the last document, then retry it verbatim."""
    template = rng.choice(["page-{}", "{}-page", "@leaf/page-{}", "@le{}af/page"])
    text = rng.choice(["📄", "é", "e\u0301", "\ud7ff", "\ue000", "\U00010000"])
    unit = rng.choice(["\ud800", "\udbff", "\udc00", "\udfff", chr(rng.randrange(0xD800, 0xE000))])
    valid = template.format(text)
    broken = template.format(rng.choice([unit + text, text + unit]))
    edits = []
    for case, package in [("valid", valid), ("unpaired", broken), ("duplicate", valid)]:
        policy = _policy(package)
        rules = policy["rules"]
        rules[0]["to"] = ["sheets/"]
        rules[0]["to_packages"].insert(0, "ink")
        rules.insert(
            0,
            {
                "id": "u" if case == "duplicate" else "z",
                "kind": "forbidden-dependency",
                "from": ["notes/"],
                "to": ["pages/", "index-📄.ts"],
            },
        )
        data = json.dumps(policy, indent=2).encode("ascii")
        edits.append((case, data, rules))
    rng.shuffle(edits)
    case, data, rules = edits[-1]
    padded = (case, data.replace(b"\n", b"\n\n"), rules)
    return [*edits, padded, padded]


@pytest.mark.parametrize("seed", [1, 8, 14, 17, 23, 25, 29, 31, 37, 43])
def test_selector_edits_and_retries(seed: int) -> None:
    """All 50 actions must check every package and preserve paths and rule order."""
    rng = Random(seed)
    accepted = []
    for _ in range(10):
        for case, data, rules in _edits(rng):
            if case == "valid":
                assert parse_policy(data)["rules"] == rules
            elif case == "duplicate":
                # Duplicate IDs alone are malformed (test_arch_scan_policy.py).
                with pytest.raises(ValueError):
                    parse_policy(data)
            else:
                try:
                    parse_policy(data)
                except ValueError as error:
                    assert str(error) == "invalid selector", data
                else:
                    accepted.append(rules[-1]["to_packages"][-1])
    assert not accepted, f"Seed {seed} accepted {len(accepted)} unpaired selectors"


def test_arch_scan_refuses_unpaired_selector_without_a_report(tmp_path: Path) -> None:
    """A pinned malformed policy must exit 2 with policy-malformed, never a clean scan."""
    home = tmp_path / "home"
    home.mkdir()
    repo = tmp_path / "repo"
    init_repo(repo, home=home)
    write_files(repo, {"lesson/read.ts": 'import "@leaf/page-📄";\n'})
    revision = commit_all(repo, "package import", home=home)

    def scan(package: str):
        path, pin = write_policy(tmp_path / "policy.json", _policy(package))
        return run_scan(
            repo=repo, base=revision, head=revision, policy=path, policy_sha256=pin, home=home
        )

    report = parse_report(scan("@leaf/page-📄"))
    (finding,) = report["snapshots"]["head"]["findings"]
    assert finding["identity"]["target"] == "package:@leaf/page-📄"
    assert_refusal(scan("@leaf/page-\udcc4\ud83d"), "policy-malformed")
