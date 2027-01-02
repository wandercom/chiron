"""U-chiron-2748-1 regression at the work-contract CLI.

K8/A1 count components claiming a fact. The ticket requires first-mention
order in refusals and preserves the original text in each role's brief.
K12/K13 keep guidance private and the revision common to both authors.
"""

import json
import os
import random
import re
import subprocess
import sys
from pathlib import Path

import pytest

CLI = Path(__file__).resolve().parents[1] / "harness" / "work_contract.py"


@pytest.mark.parametrize(
    "mentions",
    [
        ["wing spots", "wing spots"],
        ["wing spots", "  wing   spots ", "wing\tspots"],
    ],
    ids=["ticket", "spacing"],
)
def test_one_owner_keeps_every_mention_in_both_briefs(tmp_path, mentions):
    """A second mention must neither block rendering nor disappear from either brief."""
    path = tmp_path / "contract.json"
    _save(path, _contract(_component("plate", mentions)))
    _render_revision(path)


@pytest.mark.parametrize("seed", range(10))
def test_owner_orders_and_recovery(tmp_path, seed):
    """Catch reordered or duplicate diagnostics, stale refusals and destructive reads."""
    rng = random.Random(seed)
    first, second, third = rng.sample(["plate", "legend", "inset"], 3)
    a, b, c = rng.sample(["wing spots", "tail rings", "eye shade", "edge notches"], 3)
    left = _component(first, [a, b])
    middle = _component(second, [c, "wing span"])
    # The third component challenges a, b, c in reverse. Only a matches verbatim.
    challenges = [c.replace(" ", "  "), b.replace(" ", "\t"), a]
    right = _component(third, ["antenna shape", *challenges])
    contract = _contract(left, middle, right)
    path = tmp_path / "contract.json"

    _save(path, contract)
    _assert_conflicts(path, {a: [first, third], b: [first, third], c: [second, third]})

    right["owns"] = ["antenna shape"]
    _save(path, contract)
    original = _render_revision(path)
    left["owns"].extend([a, f"  {b.replace(' ', '   ')} "])
    middle["owns"].append(c.replace(" ", "\t"))
    right["owns"].append("antenna  shape")  # Still uncontested when all three dispute a.
    _save(path, contract)
    repeated = _render_revision(path)

    for component in contract["components"]:
        component["owns"].reverse()
    _save(path, contract)
    reordered = _render_revision(path)
    assert len({original, repeated, reordered}) == 3
    saved = path.read_bytes()

    # First mentions are now b, a, c. Second claimants arrive in order a, c, b.
    middle["owns"].extend([a, a.replace(" ", "  ")])
    right["owns"].extend(challenges)
    _save(path, contract)
    _assert_conflicts(path, {a: [first, second, third], b: [first, third], c: [second, third]})

    path.write_bytes(saved)
    # Recovery and a second read without an intervening rewrite must agree.
    for _ in range(2):
        assert _render_revision(path) == reordered
    reopened = tmp_path / "reopened" / "moth.json"
    reopened.parent.mkdir()
    reopened.write_bytes(path.read_bytes())
    assert _render_revision(reopened) == reordered


def test_revision_includes_repeats_and_spacing_but_excludes_guidance(tmp_path):
    """K12/K13 forbid sharing advice or computing the revision from deduplicated facts."""
    path = tmp_path / "contract.json"
    mentions = ["wing spots"]
    contract = _contract(_component("plate", mentions))
    _save(path, contract)
    single = _render_revision(path)
    mentions.append("wing spots")
    _save(path, contract)
    repeated = _render_revision(path)
    mentions[1] = "wing  spots"
    _save(path, contract)
    spaced = _render_revision(path)
    assert len({single, repeated, spaced}) == 3

    contract["guidance"] = [{"advice": "Draw a grid.", "reason": "Keep marks aligned."}]
    _save(path, contract)
    assert _render_revision(path) == spaced


def test_distinct_facts_with_shared_words_remain_separate(tmp_path):
    """A shared prefix or different word boundary must not merge two facts."""
    path = tmp_path / "contract.json"
    _save(
        path,
        _contract(
            _component("plate", ["wing spots", "wing bands"]),
            _component("legend", ["wing spot count", "wingspots"]),
        ),
    )
    _render_revision(path)


def test_two_owners_still_block_both_briefs(tmp_path):
    """A1 must fire even when neither component repeats its claim."""
    path = tmp_path / "contract.json"
    _save(
        path,
        _contract(_component("plate", ["wing spots"]), _component("legend", ["wing spots"])),
    )
    _assert_conflicts(path, {"wing spots": ["plate", "legend"]})


def test_open_question_remains_the_only_gap(tmp_path):
    """Ignoring repeat mentions must not bypass or add to the K11 refusal."""
    path = tmp_path / "contract.json"
    contract = _contract(_component("plate", ["wing spots", "wing spots"]))
    question = "Which marks are visible?"
    contract["questions"] = [question]
    _save(path, contract)
    for result in _commands(path):
        _assert_refused(result, 1)
        assert question in result.stderr
        assert "is owned by" not in result.stderr
        assert ": 1 to resolve " in result.stderr


@pytest.mark.parametrize("error", ["JSON", "owns"])
def test_malformed_input_is_an_error_not_an_ownership_gap(tmp_path, error):
    """Syntax and field errors must exit 2 without emitting any part of a brief."""
    path = tmp_path / "contract.json"
    if error == "JSON":
        path.write_bytes(b'{"schema":"work-contract/1","components":[')
    else:
        _save(path, _contract(_component("plate", ["wing spots", "wing spots", None])))
    for result in _commands(path):
        _assert_refused(result, 2)
        assert path.name in result.stderr
        assert error in result.stderr


def _render_revision(path):
    """Both briefs must reproduce the saved mentions and share the check revision."""
    contract = json.loads(path.read_bytes())
    results = _commands(path)
    assert [result.returncode for result in results] == [0, 0, 0], [r.stderr for r in results]
    check, tester, coder = results
    assert check.stderr == coder.stderr == ""
    revision = _revision(check.stdout)
    for brief in (tester.stdout, coder.stdout):
        assert _revision(brief) == revision
        assert contract["outcome"] in brief
        assert contract["done_when"][0]["statement"] in brief
        assert _ownership_lists(brief) == [
            (row["name"], row["owns"]) for row in contract["components"]
        ]
    if contract["guidance"]:
        assert "guidance" in tester.stderr.lower()
        for item in contract["guidance"]:
            for text in item.values():
                assert text in coder.stdout
                assert text not in check.stdout
                assert text not in tester.stdout + tester.stderr
    else:
        assert tester.stderr == ""
    return revision


def _revision(output):
    revisions = re.findall(r"\brevision ([0-9a-f]{12})\b", output, re.IGNORECASE)
    assert len(revisions) == 1, output
    return revisions[0]


def _ownership_lists(brief):
    """Keep the actual bullet order and all whitespace inside each fact."""
    claims = []
    for section in brief.split("## Component: ")[1:]:
        name = section.partition(" (")[0]
        ownership = section.partition("Owns:\n")[2].partition("\n\n")[0]
        claims.append((name, [line.removeprefix("- ") for line in ownership.splitlines()]))
    return claims


def _assert_conflicts(path, owners):
    # The scenario supplies the claimants. Only the file supplies their facts' order.
    components = json.loads(path.read_bytes())["components"]
    mentions = (" ".join(text.split()) for row in components for text in row["owns"])
    expected = [
        f"- '{fact}' is owned by {' and '.join(owners[fact])}"
        for fact in dict.fromkeys(mentions)
        if fact in owners
    ]
    for result in _commands(path):
        _assert_refused(result, 1)
        summary, *lines = result.stderr.splitlines()
        assert f": {len(owners)} to resolve " in summary
        reported = [line.partition(";")[0] for line in lines]
        assert reported == expected


def _assert_refused(result, code):
    assert result.returncode == code, (result.args, result.stderr)
    assert result.stdout == ""
    assert result.stderr.strip()
    assert "Traceback" not in result.stderr


def _commands(path):
    return (
        _run(path, "check", path.name),
        _run(path, "brief", path.name, "--role", "tester"),
        _run(path, "brief", path.name, "--role", "coder"),
    )


def _run(path, *args):
    before = path.read_bytes()
    result = subprocess.run(
        [sys.executable, "-B", CLI, *args],
        cwd=path.parent,
        env={"PATH": os.defpath},
        capture_output=True,
        encoding="utf-8",
        timeout=5,
        check=False,
    )
    assert path.read_bytes() == before, result.args
    assert set(path.parent.iterdir()) == {path}, result.args
    return result


def _save(path, contract):
    path.write_text(json.dumps(contract, indent=2) + "\n", encoding="utf-8")


def _contract(*components):
    return {
        "schema": "work-contract/1",
        "outcome": "Show a moth.",
        "done_when": [{"id": "D1", "statement": "Marks appear."}],
        "out_of_scope": [],
        "assumptions": [],
        "questions": [],
        "constraints": [],
        "components": list(components),
        "guidance": [],
    }


def _component(name, owns):
    return {
        "name": name,
        "purpose": "Show marks.",
        "criticality": "Standard",
        "owns": owns,
        "uses": [],
        "invariants": [],
        "operations": [],
    }
