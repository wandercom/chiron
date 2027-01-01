"""U-chiron-3786-1 regression for docs/standards/CONTRACTS.md, lines 117–121.

Every independent circle remains a gap until repaired. The ticket gives the
two exact paths. For graphs with several possible witnesses, mutual reachability
determines the groups and the submitted uses determine the legal arrows.
"""

import json
import os
import random
import subprocess
import sys
import unittest
from itertools import pairwise, product
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from harness.work_contract import gaps, revision

CLI = Path(__file__).resolve().parents[1] / "harness" / "work_contract.py"
CIRCLE = "components depend on each other in a circle: "
INK = CIRCLE + "ink -> gum -> ink"
RIM = CIRCLE + "rim -> foil -> rim"
TYPO = (
    "ink: uses gmu, which no component defines (write external:gmu for a system outside this work)"
)


def _contract(links):
    return {
        "schema": "work-contract/1",
        "outcome": "Index stamps.",
        "done_when": [{"id": "D1", "statement": "Rows appear."}],
        "out_of_scope": [],
        "assumptions": [],
        "questions": [],
        "constraints": [],
        "components": [_row(name, uses) for name, uses in links.items()],
        "guidance": [],
    }


def _row(name, uses):
    return {
        "name": name,
        "purpose": "Index " + name,
        "criticality": "Standard",
        "owns": [],
        "uses": list(uses),
        "invariants": [],
        "operations": [
            {
                "name": "read",
                "takes": "row",
                "returns": "label",
                "fails": [],
                "cannot_fail": "Fixed list.",
            }
        ],
    }


def _stamps(*, reverse_keys=False, swap_groups=False):
    doc = _contract({"ink": ["gmu"], "gum": ["ink"], "rim": [], "foil": ["rim"]})
    if reverse_keys:
        # Reverse every object, leaving all array positions intact.
        doc = json.loads(json.dumps(doc), object_pairs_hook=lambda items: dict(reversed(items)))
    if swap_groups:
        ink, gum, rim, foil = doc["components"]
        doc["components"] = [rim, foil, ink, gum]
    return doc


def _by_name(doc):
    return {row["name"]: row for row in doc["components"]}


class TestStampCircles(unittest.TestCase):
    def test_edit_orders_keep_both_circles_in_component_order(self):
        """Correcting gmu must never displace rim, even if the groups trade places."""
        for correct_first, keys, swap in product((False, True), repeat=3):
            with self.subTest(correct_first=correct_first, reversed_keys=keys, swap_groups=swap):
                doc = _stamps(reverse_keys=keys, swap_groups=swap)
                rows = _by_name(doc)
                self.assertEqual(gaps(doc), [TYPO])
                if correct_first:
                    rows["ink"]["uses"] = ["gum"]
                    self.assertEqual(gaps(doc), [INK])
                    rows["rim"]["uses"] = ["foil"]
                else:
                    rows["rim"]["uses"] = ["foil"]
                    self.assertEqual(gaps(doc), [TYPO, RIM])
                    rows["ink"]["uses"] = ["gum"]
                with self.subTest(stage="both circles"):
                    self.assertEqual(gaps(doc), [RIM, INK] if swap else [INK, RIM])
                # Resolve in creation order, keeping the same document throughout.
                first, last = ("gum", "foil") if correct_first else ("foil", "gum")
                rows[first]["uses"].clear()
                self.assertEqual(gaps(doc), [RIM] if correct_first else [INK])
                rows[last]["uses"].clear()
                self.assertEqual(gaps(doc), [])

    def test_only_the_single_circle_blocks_an_otherwise_acyclic_index(self):
        """Neither an external reference nor two chains reaching one row make a circle."""
        doc = _contract({"ink": ["external:gmu"], "gum": ["ink"], "rim": ["ink"], "foil": ["rim"]})
        rows = _by_name(doc)
        self.assertEqual(gaps(doc), [])
        rows["rim"]["uses"].append("foil")
        self.assertEqual(gaps(doc), [RIM])
        rows["foil"]["uses"].clear()
        self.assertEqual(gaps(doc), [])

    def test_blank_locations_follow_the_rows_across_edits(self):
        """A blank in a component or its operation must not move to a different row."""
        for swap in (False, True):
            with self.subTest(swap_groups=swap):
                doc = _stamps(reverse_keys=True, swap_groups=swap)
                rows = _by_name(doc)
                doc["outcome"] = ""
                rows["gum"]["purpose"] = "  "
                rows["foil"]["operations"][0]["takes"] = ""
                # Array positions are zero-based in the submitted contract.
                purpose = f"components[{3 if swap else 1}].purpose"
                takes = f"components[{1 if swap else 3}].operations[0].takes"
                rows["ink"]["uses"] = []
                blanks = gaps(doc)
                self.assertCountEqual(
                    blanks, ["outcome: is empty", f"{purpose}: is empty", f"{takes}: is empty"]
                )
                rows["rim"]["uses"] = ["foil"]
                rows["ink"]["uses"] = ["gmu"]
                self.assertEqual(gaps(doc), [*blanks, TYPO, RIM])
                rows["ink"]["uses"] = ["gum"]
                circles = [RIM, INK] if swap else [INK, RIM]
                self.assertEqual(gaps(doc), [*blanks, *circles])

    def test_one_way_links_do_not_merge_groups_or_set_their_order(self):
        """An incoming link reaches rim first. Two cycles through ink still count once."""
        links = {
            "sheet": ["rim"],
            "ink": ["gum", "pad", "rim"],
            "rim": ["foil"],
            "gum": ["ink"],
            "foil": ["trim"],
            "pad": ["ink"],
            "trim": ["rim"],
            "seal": ["seal"],
        }
        self._assert_paths(links, [{"ink", "gum", "pad"}, {"rim", "foil", "trim"}, {"seal"}])

    def test_seeded_link_edits_and_row_orders(self):
        """Catch stale, missing, extra or impossible paths as groups split and join."""
        start = perf_counter()
        for seed in range(10):
            rng = random.Random(seed)
            # Start without edges so the histories also reach zero circles.
            names = ["ink", "gum", "rim", "foil", "pad", "seal"]
            links = {name: [] for name in names}
            for step in range(50):
                if step % 5 == 4:
                    rng.shuffle(names)
                    links = {name: links[name] for name in names}
                else:
                    uses = links[rng.choice(names)]
                    target = rng.choice(names)
                    if target in uses:
                        uses.remove(target)
                    else:
                        uses.append(target)
                with self.subTest(seed=seed, step=step):
                    self._assert_paths(links, _cyclic_groups(links))
        self.assertLess(perf_counter() - start, 30)

    def test_correcting_a_name_then_removing_one_of_two_identical_links(self):
        """Duplicate links must neither repeat a circle nor hide the independent self-loop."""
        doc = _contract({"paper": ["cafe"], "wax": ["wax"], "café": ["paper"]})
        links = doc["components"][0]["uses"]
        typo = (
            "paper: uses cafe, which no component defines "
            "(write external:cafe for a system outside this work)"
        )
        pair = CIRCLE + "paper -> café -> paper"
        stamp = CIRCLE + "wax -> wax"
        self.assertEqual(gaps(doc), [typo, stamp])
        links[0] = "café"
        self.assertEqual(gaps(doc), [pair, stamp])
        links.append("café")
        self.assertEqual(gaps(doc), [pair, stamp])
        links.pop()
        self.assertEqual(gaps(doc), [pair, stamp])
        links.clear()
        self.assertEqual(gaps(doc), [stamp])

    def test_correcting_a_shortcut_into_a_long_chain_does_not_close_it(self):
        """The two routes to the last row have no path back to the cover."""
        pages = [f"page-{n}" for n in range(1200)]
        links = {"cover": ["pgae-0", pages[-1]]}
        links.update({page: [following] for page, following in pairwise(pages)})
        links[pages[-1]] = []
        self.assertEqual(
            gaps(_contract(links)),
            [
                "cover: uses pgae-0, which no component defines "
                "(write external:pgae-0 for a system outside this work)"
            ],
        )
        links["cover"][0] = pages[0]
        self.assertEqual(gaps(_contract(links)), [])

    def test_return_link_changes_which_group_contains_the_first_row(self):
        """A bridge must not set group order until it is part of a circle."""
        links = {
            "bridge": ["pear"],
            "reed": ["reed"],
            "oak": ["ash", "bridge"],
            "pear": ["plum"],
            "ash": ["oak"],
            "plum": ["pear"],
        }
        separate = [{"reed"}, {"oak", "ash"}, {"pear", "plum"}]
        self._assert_paths(links, separate)
        # The return link now puts the bridge in the merged group, ahead of reed.
        links["plum"].append("oak")
        self._assert_paths(links, [{"bridge", "oak", "ash", "pear", "plum"}, {"reed"}])
        links["plum"].remove("oak")
        self._assert_paths(links, separate)

    def _assert_paths(self, links, groups):
        reported = gaps(_contract(links))
        self.assertEqual(len(reported), len(groups), (reported, groups))
        for message, group in zip(reported, groups, strict=True):
            self.assertTrue(message.startswith(CIRCLE), message)
            path = message.removeprefix(CIRCLE).split(" -> ")
            self.assertGreaterEqual(len(path), 2)
            self.assertEqual(path[0], path[-1])
            self.assertLessEqual(set(path), group)
            for source, target in pairwise(path):
                self.assertIn(target, links[source], message)


def _cyclic_groups(links):
    """Transitive closure over six rows. Only nonempty paths count, even to self."""
    reach = {name: set(uses) for name, uses in links.items()}
    for via in links:
        for targets in reach.values():
            if via in targets:
                targets.update(reach[via])
    groups = []
    for name, targets in reach.items():
        group = {other for other in targets if name in reach[other]}
        if group and group not in groups:
            groups.append(group)
    return groups


class TestStampCommands(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "stamps.json"

    def test_every_gap_blocks_both_briefs_until_repaired(self):
        """A successful exit, partial list or leaked brief on a gap must fail."""
        doc = _stamps()
        ink, gum, rim, foil = doc["components"]
        rim["uses"] = ["foil"]
        self._assert_refusal(doc, [TYPO, RIM])
        ink["uses"] = ["gum"]
        self._assert_refusal(doc, [INK, RIM])
        gum["uses"].clear()
        self._assert_refusal(doc, [RIM])
        foil["uses"].clear()
        self.path.write_text(json.dumps(doc), encoding="utf-8")
        for role in (None, "coder", "tester"):
            with self.subTest(role=role):
                result = self._run(role)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr, "")
                self.assertIn(f"revision {revision(doc)}", result.stdout.lower())
                if role:
                    self.assertIn(doc["outcome"], result.stdout)
                    self.assertIn(doc["done_when"][0]["statement"], result.stdout)

    def test_commands_include_unrelated_gaps_alongside_both_circles(self):
        """A two-item limit or reordering at the file boundary would hide a gap."""
        doc = _stamps(reverse_keys=True, swap_groups=True)
        rows = _by_name(doc)
        rows["rim"]["uses"] = ["foil"]
        rows["ink"]["uses"].append("gum")
        rows["gum"]["purpose"] = ""
        self._assert_refusal(doc, ["components[3].purpose: is empty", TYPO, RIM, INK])

    def test_an_external_reference_cannot_create_or_join_local_circles(self):
        """Renaming a row nobody uses locally must leave the independent circles intact."""
        # The ticket's undefined-reference message reserves external: for outside systems.
        for name in ("dry", "external:dry"):
            with self.subTest(name=name):
                doc = _contract(
                    {"ink": ["gum"], "gum": ["ink"], "rim": ["external:dry"], name: ["rim"]}
                )
                self._assert_refusal(doc, [INK])
                doc = _contract(
                    {
                        "ink": ["gum", "external:dry"],
                        "gum": ["ink"],
                        "rim": ["foil"],
                        "foil": ["rim", "ink"],
                        name: ["rim"],
                    }
                )
                self._assert_refusal(doc, [INK, RIM])

    def test_unreadable_or_malformed_contracts_exit_two(self):
        """Missing input, broken JSON and malformed uses must withhold the brief."""
        malformed = _stamps()
        malformed["components"][0]["uses"] = "gum"
        for content, reason in (
            (None, "cannot be read"),
            ("{", "JSON"),
            (json.dumps(malformed), "uses"),
        ):
            if content is not None:
                self.path.write_text(content, encoding="utf-8")
            for role in (None, "coder", "tester"):
                with self.subTest(role=role, reason=reason):
                    result = self._run(role)
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertEqual(result.stdout, "")
                    self.assertIn(self.path.name, result.stderr)
                    self.assertIn(reason, result.stderr)
                    self.assertNotIn("Traceback", result.stderr)

    def _assert_refusal(self, doc, expected):
        self.path.write_text(json.dumps(doc), encoding="utf-8")
        for role in (None, "coder", "tester"):
            with self.subTest(role=role, expected=expected):
                result = self._run(role)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(result.stdout, "")
                summary, *lines = result.stderr.splitlines()
                self.assertEqual(lines, [f"- {gap}" for gap in expected])
                self.assertIn(f": {len(expected)} to resolve ", summary)

    def _run(self, role):
        before = self._files()
        args = ["brief", self.path.name, "--role", role] if role else ["check", self.path.name]
        result = subprocess.run(
            [sys.executable, "-B", CLI, *args],
            cwd=self.path.parent,
            env={"PATH": os.defpath},
            capture_output=True,
            encoding="utf-8",
            timeout=5,
            check=False,
        )
        self.assertEqual(self._files(), before, args)
        return result

    def _files(self):
        return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.path.parent.iterdir()}
