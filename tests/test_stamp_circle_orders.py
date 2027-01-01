"""Regressions for U-chiron-3786-1 and CONTRACTS.md, "The file".

The ticket supplies the two exact stamp paths. When a group admits several
paths, mutual reachability determines which groups a caller must see.
"""

import json
import os
import random
import subprocess
import sys
import tempfile
import time
import unittest
from itertools import pairwise, product
from pathlib import Path

from harness.work_contract import gaps, revision

CIRCLE = "components depend on each other in a circle: "
INK = CIRCLE + "ink -> gum -> ink"
RIM = CIRCLE + "rim -> foil -> rim"
TYPO = (
    "ink: uses gmu, which no component defines "
    "(write external:gmu for a system outside this work)"
)
SCRIPT = Path(__file__).resolve().parents[1] / "harness" / "work_contract.py"
COMMANDS = (("check",), ("brief", "--role", "coder"), ("brief", "--role", "tester"))


def row(name, *uses):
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


def contract(*rows):
    return {
        "schema": "work-contract/1",
        "outcome": "Index stamps.",
        "done_when": [{"id": "D1", "statement": "Rows appear."}],
        "out_of_scope": [],
        "assumptions": [],
        "questions": [],
        "constraints": [],
        "components": list(rows),
        "guidance": [],
    }


def reverse_keys(document):
    return json.loads(json.dumps(document), object_pairs_hook=lambda pairs: dict(reversed(pairs)))


def stamp_index(swap_groups, reverse):
    ink = [row("ink", "gmu"), row("gum", "ink")]
    rim = [row("rim"), row("foil", "rim")]
    doc = contract(*(rim + ink if swap_groups else ink + rim))
    return reverse_keys(doc) if reverse else doc


def cyclic_groups(rows):
    """Compute the relation 'each can reach the other' without choosing any paths."""
    local = {r["name"] for r in rows if not r["name"].startswith("external:")}
    reach = {r["name"]: local.intersection(r["uses"]) for r in rows}
    # Start with actual edges, so an isolated vertex cannot reach itself.
    for via in reach:
        for destinations in reach.values():
            if via in destinations:
                destinations.update(reach[via])
    groups = []
    for name, destinations in reach.items():
        group = {other for other in destinations if name in reach[other]}
        if group and group not in groups:
            groups.append(group)
    return groups


class TestStampCircles(unittest.TestCase):
    def test_neither_edit_hides_the_other_circle_in_either_row_order(self):
        for rim_first, swap, reverse in product((False, True), repeat=3):
            with self.subTest(rim_first=rim_first, swap_groups=swap, reverse_keys=reverse):
                doc = stamp_index(swap, reverse)
                rows = {r["name"]: r for r in doc["components"]}
                self.assertEqual(gaps(doc), [TYPO])

                if rim_first:
                    rows["rim"]["uses"] = ["foil"]
                    self.assertEqual(gaps(doc), [TYPO, RIM])
                    rows["ink"]["uses"] = ["gum"]
                else:
                    rows["ink"]["uses"] = ["gum"]
                    self.assertEqual(gaps(doc), [INK])
                    rows["rim"]["uses"] = ["foil"]
                with self.subTest(stage="both closed"):
                    self.assertEqual(gaps(doc), [RIM, INK] if swap else [INK, RIM])

                first, last = ("rim", "ink") if rim_first else ("ink", "rim")
                rows[first]["uses"] = []
                self.assertEqual(gaps(doc), [INK] if rim_first else [RIM])
                rows[last]["uses"] = []
                self.assertEqual(gaps(doc), [])

    def test_blank_locations_and_unresolved_uses_survive_both_circles(self):
        for swap, reverse in product((False, True), repeat=2):
            with self.subTest(swap_groups=swap, reverse_keys=reverse):
                doc = stamp_index(swap, reverse)
                rows = {r["name"]: r for r in doc["components"]}
                rows["gum"]["purpose"] = " "
                rows["gum"]["owns"] = ["coating", ""]
                rows["gum"]["operations"][0]["returns"] = ""
                doc["done_when"][0]["statement"] = ""
                index = 3 if swap else 1
                fields = [
                    "done_when[0].statement",
                    f"components[{index}].purpose",
                    f"components[{index}].owns[1]",
                    f"components[{index}].operations[0].returns",
                ]
                if reverse:
                    fields.reverse()
                # The blanks occur in document order, before the undefined use.
                before = gaps(doc)
                self.assertEqual([gap.split(":")[0] for gap in before[:-1]], fields)
                self.assertEqual(before[-1], TYPO)
                rows["ink"]["uses"].append("gum")
                rows["rim"]["uses"].append("foil")
                circles = [RIM, INK] if swap else [INK, RIM]
                self.assertEqual(gaps(doc), before + circles)

    def test_a_shared_dependency_is_not_a_circle_but_a_self_reference_is(self):
        doc = contract(row("tab", "ink", "gum"), row("ink", "gum"), row("gum", "external:ink"))
        self.assertEqual(gaps(doc), [])
        doc["components"][2]["uses"].extend(["gum", "gum"])
        self.assertEqual(gaps(doc), [CIRCLE + "gum -> gum"])

    def test_an_external_self_reference_cannot_displace_a_local_circle(self):
        # Seed 0, step 25 reduced to the two competing references. Counting
        # messages alone misses a false external circle replacing the real one.
        doc = contract(row("external:dry", "external:dry"), row("rim", "rim"))
        self.assertEqual(gaps(doc), [CIRCLE + "rim -> rim"])

    def test_a_one_way_link_does_not_merge_groups_or_change_their_order(self):
        # The first row reaches a *later* group. The two loops through gum
        # belong together even though no simple circle visits all three rows.
        foil = row("foil", "edge")
        doc = contract(
            row("tab", "rim"),
            row("ink", "gum", "rim"),
            row("rim", "foil"),
            row("gum", "ink", "dye"),
            foil,
            row("dye", "gum"),
            row("edge", "rim"),
            row("seal", "seal"),
        )
        ink = {"ink", "gum", "dye"}
        rim = {"rim", "foil", "edge"}
        with self.subTest(link="one way"):
            self.assert_closed_paths(doc, [ink, rim, {"seal"}])
        foil["uses"].append("ink")
        with self.subTest(link="both ways"):
            self.assert_closed_paths(doc, [ink | rim, {"seal"}])

    def assert_closed_paths(self, doc, groups):
        edges = {r["name"]: tuple(r["uses"]) for r in doc["components"]}
        messages = gaps(doc)
        self.assertEqual(len(messages), len(groups), (messages, groups))
        for message, group in zip(messages, groups, strict=True):
            self.assertTrue(message.startswith(CIRCLE), message)
            path = message.removeprefix(CIRCLE).split(" -> ")
            self.assertGreaterEqual(len(path), 2, message)
            self.assertEqual(path[0], path[-1], message)
            self.assertLessEqual(set(path), group, message)
            for source, target in pairwise(path):
                self.assertIn(target, edges[source], message)

    def test_seeded_edits_never_drop_duplicate_or_invent_a_group(self):
        start = time.perf_counter()
        for seed in range(10):
            rng = random.Random(seed)
            doc = contract(
                row("ink", "gum"),
                row("gum", "ink"),
                row("rim"),
                row("foil", "rim"),
                row("seal"),
                row("dry"),
                row("external:dry", "ink"),
            )
            names = [r["name"] for r in doc["components"]]
            for step in range(50):
                rows = doc["components"]
                action = rng.randrange(5)
                if action == 0:
                    rng.shuffle(rows)
                elif action == 1:
                    doc = reverse_keys(doc)
                else:
                    rng.choice(rows)["uses"] = rng.sample(names, rng.randrange(4))
                with self.subTest(seed=seed, step=step):
                    self.assert_closed_paths(doc, cyclic_groups(doc["components"]))
        self.assertLess(time.perf_counter() - start, 30)


class TestStampCommands(unittest.TestCase):
    def invoke(self, command, contents):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "stamps.json"
            if contents is not None:
                path.write_bytes(contents)
                modified = path.stat().st_mtime_ns
            verb, *options = command
            result = subprocess.run(
                [sys.executable, "-B", "-s", SCRIPT, verb, path, *options],
                cwd=directory,
                env={"PATH": os.defpath},
                capture_output=True,
                text=True,
                timeout=5,
            )
            self.assertEqual(list(path.parent.iterdir()), [] if contents is None else [path])
            if contents is not None:
                self.assertEqual(path.read_bytes(), contents)
                self.assertEqual(path.stat().st_mtime_ns, modified)
            return result

    def assert_refused(self, doc, expected):
        for command in COMMANDS:
            with self.subTest(command=command, gaps=len(expected)):
                result = self.invoke(command, json.dumps(doc).encode())
                self.assertEqual(result.returncode, 1, result)
                self.assertEqual(result.stdout, "")
                self.assertNotIn(doc["outcome"], result.stderr)
                # The summary names the temporary file. Compare every listed gap in order.
                summary, *lines = result.stderr.splitlines()
                self.assertIn("stamps.json", summary)
                self.assertEqual([line.removeprefix("- ") for line in lines], expected)
                self.assertIn(str(len(expected)), summary.split())

    def assert_consistent(self, doc):
        expected_revision = revision(doc)
        self.assertTrue(expected_revision)
        for command in COMMANDS:
            with self.subTest(command=command):
                result = self.invoke(command, json.dumps(doc).encode())
                self.assertEqual(result.returncode, 0, result)
                self.assertIn(expected_revision, result.stdout)
                self.assertNotIn(CIRCLE, result.stderr)
                if command[0] == "brief":
                    self.assertIn(doc["outcome"], result.stdout)
                    self.assertIn(doc["done_when"][0]["statement"], result.stdout)
                    for component in doc["components"]:
                        self.assertIn(component["purpose"], result.stdout)
                else:
                    self.assertNotIn(doc["outcome"], result.stdout)
                for item in doc["guidance"]:
                    for text in item.values():
                        if command[-1] == "coder":
                            self.assertIn(text, result.stdout)
                        else:
                            self.assertNotIn(text, result.stdout + result.stderr)

    def test_check_and_both_briefs_report_all_remaining_gaps_until_the_last_repair(self):
        doc = contract(
            row("ink"),
            row("gum", "ink"),
            row("rim", "foil"),
            row("foil", "rim"),
        )
        doc["guidance"] = [{"advice": "Use bands.", "reason": "Bands stay flat."}]
        self.assert_refused(doc, [RIM])
        doc["components"][0]["uses"] = ["gum"]
        self.assert_refused(doc, [INK, RIM])
        doc["components"][0]["uses"].append("gmu")
        self.assert_refused(doc, [TYPO, INK, RIM])
        doc["components"][0]["uses"] = ["gmu"]
        self.assert_refused(doc, [TYPO, RIM])
        doc["components"][3]["uses"] = []
        self.assert_refused(doc, [TYPO])
        doc["components"][0]["uses"] = []
        self.assert_consistent(doc)

    def test_an_external_reference_cannot_create_or_join_local_circles(self):
        # A18/C1. Neither the complete external reference nor its suffix is a local edge.
        clean = contract(row("ink", "external:dry"), row("external:dry", "ink"), row("dry", "ink"))
        self.assert_consistent(clean)
        # Following the external reference would add a return path from rim to ink.
        linked = contract(
            row("ink", "gum", "rim"),
            row("gum", "ink"),
            row("rim", "foil"),
            row("foil", "external:dry", "rim"),
            row("external:dry", "ink"),
        )
        self.assert_refused(linked, [INK, RIM])

    def test_unreadable_and_malformed_files_report_input_errors_without_a_brief(self):
        for command, contents in product(COMMANDS, (None, b"{")):
            with self.subTest(command=command, contents=contents):
                result = self.invoke(command, contents)
                self.assertEqual(result.returncode, 2, result)
                self.assertEqual(result.stdout, "")
                self.assertIn("stamps.json", result.stderr)
                self.assertIn("read" if contents is None else "JSON", result.stderr)
                self.assertNotIn("Traceback", result.stderr)
