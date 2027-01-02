"""Independent native-shaped explicit cross-binding matrix, report-only fixtures."""

import copy
import json
import unittest

import independent as old
from additive import repin_plan

KINDS = ("architecture", "advisory", "owner_drift", "reachability")
SCANNERS = KINDS[:2]
GRAPHS = KINDS[2:]
PROJECTED_POLICY = {"sha256": old.h("native-projected-policy").split(":")[1], "revision": "v1"}
BASE_INVENTORY = old.h("base-graph-inventory")


def get_plan(p):
    return json.loads(p["plan_receipt"]["raw"])["plan"]


def get_before(p):
    return json.loads(p["plan_receipt"]["raw"])["evidence"]


def get_after(p):
    return json.loads(p["verified_receipt"]["raw"])["verification"]["evidence"]["recheck"]


def full_packet():
    p = old.fixture()
    # Multi-file native evidence must select a directory, not just the selected file.
    p["context"]["scope_paths"] = ["src"]
    p["witnesses"]["plan_evidence"]["scope_paths"] = ["src"]
    merge_base = old.oid("independent-merge-base-not-requested-base")
    p["context"]["merge_base"] = merge_base

    def before(raw):
        plan = raw["plan"]
        evidence = raw["evidence"]
        plan["paths"] = ["src"]
        evidence["subject"]["paths"] = ["src"]
        plan["merge_base"] = merge_base
        evidence["subject"]["merge_base"] = merge_base
        plan["patch"].update({k: plan[k] for k in ("base", "merge_base", "head", "tree")})
        plan["patch"]["object_id"] = plan["patch"]["blob"]
        for kind in KINDS:
            sides = {
                "base": {"commit": merge_base, "tree": plan["merge_base_tree"]},
                "head": {"commit": plan["head"], "tree": plan["tree"]},
            }
            if kind in GRAPHS:
                sides["base"]["inventory_digest"] = BASE_INVENTORY
                sides["head"]["inventory_digest"] = plan["delta"]["before_inventory"]
            if kind == "architecture":
                for row in sides.values():
                    row.update(
                        policy=copy.deepcopy(PROJECTED_POLICY),
                        scope={"status": "conclusive", "files_scanned": 3, "partial": []},
                    )
            if kind == "advisory":
                for row in sides.values():
                    row["scope"] = {"files_scanned": 3, "python_files": 2}
            evidence[kind]["snapshots"] = sides
        config = {"max_files": 9}
        evidence["architecture"]["scanner"] = {
            "name": "arch-scan",
            "version": "1",
            "config": config,
            "config_sha256": old.obj(config).split(":")[1],
        }
        evidence["architecture"]["summary"] = dict.fromkeys(
            (
                "new",
                "worsened",
                "inherited",
                "resolved",
                "coverage_lost",
                "rename_ambiguous",
                "policy_introduced",
                "policy_retired",
            ),
            0,
        )
        evidence["advisory"]["patch_count"] = 2
        evidence["advisory"]["digest"] = old.h("native-before-advisory")
        evidence["owner_drift"]["policy"] = copy.deepcopy(PROJECTED_POLICY)

    repin_plan(p, before)
    plan, evidence = get_plan(p), get_before(p)

    def after(proof):
        recheck = proof["recheck"]
        for kind in KINDS:
            recheck[kind] = copy.deepcopy(evidence[kind])
            head = recheck[kind]["snapshots"]["head"]
            head["tree"] = plan["delta"]["after_tree"]
            if kind in SCANNERS:
                head["commit"] = "tree:" + plan["delta"]["after_tree"]
                recheck[kind]["digest"] = old.h("native-after-" + kind)
            else:
                head["commit"] = None
                head["inventory_digest"] = plan["delta"]["after_inventory"]
        recheck["advisory"]["patch_count"] = 1

    old.coherent_verify_change(p, after)
    return p


def mutate(p, phase, path, value):
    def edit(container):
        for key in path[:-1]:
            container = container[key]
        container[path[-1]] = value

    if phase == "before":
        repin_plan(p, lambda raw: edit(raw["evidence"]))
    elif phase == "after":
        old.coherent_verify_change(p, lambda proof: edit(proof["recheck"]))
    else:
        repin_plan(p, lambda raw: edit(raw["plan"]))


def omit(p, phase, path):
    def edit(container):
        for key in path[:-1]:
            container = container[key]
        del container[path[-1]]

    if phase == "before":
        repin_plan(p, lambda raw: edit(raw["evidence"]))
    elif phase == "after":
        old.coherent_verify_change(p, lambda proof: edit(proof["recheck"]))
    else:
        repin_plan(p, lambda raw: edit(raw["plan"]))


class CrossBindingIndependent(unittest.TestCase):
    invoke = old.Independent.invoke

    def refused(self, p):
        result = self.invoke(p)
        if result is not None:
            self.assertNotEqual(result["stage"], "accepted-source")
            self.assertEqual(result["accepted_scope"], "none")

    def test_native_full_and_partial_positive_and_no_merge_base_conflation(self):
        p = full_packet()
        before, after, plan = get_before(p), get_after(p), get_plan(p)
        self.assertNotEqual(plan["base"], plan["merge_base"])
        self.assertNotEqual(before["advisory"]["digest"], p["context"]["report_digest"])
        self.assertEqual(
            after["architecture"]["snapshots"]["head"]["commit"],
            "tree:" + plan["delta"]["after_tree"],
        )
        self.assertIsNone(after["reachability"]["snapshots"]["head"]["commit"])
        self.assertEqual(self.invoke(p)["stage"], "accepted-source")
        for phase, path in (
            ("plan", ("patch", "object_id")),
            ("plan", ("patch", "head")),
            ("before", ("architecture", "snapshots", "head", "policy")),
            ("after", ("advisory", "snapshots", "head", "scope", "python_files")),
            ("before", ("owner_drift", "snapshots", "base", "inventory_digest")),
            ("after", ("reachability", "snapshots")),
            ("after", ("architecture", "scanner", "config")),
            ("before", ("architecture", "summary", "resolved")),
        ):
            with self.subTest(phase=phase, path=path):
                p = full_packet()
                omit(p, phase, path)
                self.assertEqual(self.invoke(p)["stage"], "accepted-source")
        self.assertEqual(self.invoke(old.fixture())["stage"], "accepted-source")

    def test_patch_explicit_subject_and_dual_blob_bindings(self):
        for field in ("base", "merge_base", "head", "tree", "blob", "object_id"):
            with self.subTest(field=field):
                p = full_packet()
                mutate(p, "plan", ("patch", field), old.oid("foreign-" + field))
                self.refused(p)

    def test_every_native_scanner_and_graph_explicit_snapshot_identity(self):
        for phase in ("before", "after"):
            for kind in KINDS:
                for side in ("base", "head"):
                    for field in ("commit", "tree"):
                        with self.subTest(phase=phase, kind=kind, side=side, field=field):
                            p = full_packet()
                            wrong = old.oid("foreign-" + field)
                            mutate(p, phase, (kind, "snapshots", side, field), wrong)
                            self.refused(p)
        for kind in SCANNERS:
            for wrong in (None, get_plan(full_packet())["head"]):
                with self.subTest(kind=kind, wrong=wrong):
                    p = full_packet()
                    mutate(p, "after", (kind, "snapshots", "head", "commit"), wrong)
                    self.refused(p)
        for kind in GRAPHS:
            with self.subTest(kind=kind):
                p = full_packet()
                mutate(
                    p,
                    "after",
                    (kind, "snapshots", "head", "commit"),
                    "tree:" + get_plan(p)["delta"]["after_tree"],
                )
                self.refused(p)

    def test_graph_inventory_pins_both_phases_and_consistent_optional_base(self):
        for phase in ("before", "after"):
            for kind in GRAPHS:
                for side, wrong in (
                    ("base", old.h("other-base")),
                    ("base", "bad-digest"),
                    ("head", old.h("wrong-head-inventory")),
                ):
                    with self.subTest(phase=phase, kind=kind, side=side, wrong=wrong):
                        p = full_packet()
                        mutate(p, phase, (kind, "snapshots", side, "inventory_digest"), wrong)
                        self.refused(p)

    def test_same_native_whole_report_digest_cannot_measure_different_tree(self):
        for kind in SCANNERS:
            for missing_counts in (False, True):
                with self.subTest(kind=kind, missing_counts=missing_counts):
                    p = full_packet()
                    if missing_counts:
                        omit(p, "before", ("advisory", "patch_count"))
                        omit(p, "after", ("advisory", "patch_count"))
                    mutate(p, "after", (kind, "digest"), get_before(p)[kind]["digest"])
                    self.refused(p)

    def test_native_overlap_scanner_summary_scope_policy_and_reachability(self):
        cases = [
            ("after", ("architecture", "scanner", "version"), "2"),
            ("after", ("architecture", "scanner", "config", "max_files"), 10),
            ("after", ("architecture", "summary", "inherited"), 1),
            ("after", ("architecture", "snapshots", "base", "scope", "files_scanned"), 4),
            ("after", ("architecture", "snapshots", "head", "scope", "files_scanned"), 4),
            ("after", ("architecture", "snapshots", "head", "scope", "status"), "partial"),
            ("before", ("architecture", "snapshots", "head", "policy", "sha256"), "a" * 64),
            ("after", ("architecture", "snapshots", "head", "policy", "revision"), "v2"),
            ("before", ("owner_drift", "policy", "revision"), "v3"),
            ("after", ("owner_drift", "policy", "sha256"), "b" * 64),
            ("after", ("advisory", "snapshots", "head", "scope", "files_scanned"), 4),
            ("after", ("advisory", "snapshots", "head", "scope", "python_files"), 1),
            ("after", ("reachability", "status"), "complete"),
        ]
        for phase, path, value in cases:
            with self.subTest(phase=phase, path=path, value=value):
                p = full_packet()
                mutate(p, phase, path, value)
                self.refused(p)

    def test_explicit_native_shapes_and_strict_types(self):
        for phase in ("before", "after"):
            for kind in KINDS:
                for path in ((kind, "snapshots"), (kind, "snapshots", "head")):
                    with self.subTest(phase=phase, path=path):
                        p = full_packet()
                        mutate(p, phase, path, None)
                        self.refused(p)
            for path, invalid in (
                (("architecture", "scanner"), []),
                (("architecture", "summary"), None),
                (("architecture", "snapshots", "base", "scope"), []),
                (("architecture", "snapshots", "head", "policy"), None),
                (("owner_drift", "policy"), []),
                (("architecture", "snapshots", "head", "policy", "sha256"), old.h("wrong-prefix")),
                (("architecture", "snapshots", "head", "policy", "revision"), None),
                (("advisory", "snapshots", "head", "scope", "files_scanned"), True),
                (("advisory", "snapshots", "head", "scope", "python_files"), -1),
                (("architecture", "snapshots", "head", "scope", "files_scanned"), 3.0),
                (("architecture", "summary", "new"), False),
            ):
                with self.subTest(phase=phase, path=path, invalid=invalid):
                    p = full_packet()
                    mutate(p, phase, path, invalid)
                    self.refused(p)


if __name__ == "__main__":
    unittest.main()
