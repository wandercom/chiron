"""Independent native acceptance/refusal invariant grid, synthetic only."""

import copy
import unittest

import independent as old
from additive import repin_plan
from cross_binding import GRAPHS, KINDS, full_packet, get_plan, mutate, omit

MAX_SAFE = (1 << 53) - 1
BAD_COUNTS = (-1, True, False, None, 1.0, MAX_SAFE + 1)
CLEAN_ONLY = (
    "new",
    "worsened",
    "coverage_lost",
    "rename_ambiguous",
    "policy_introduced",
    "policy_retired",
)


def complete_packet():
    p = full_packet()

    def scope(side, source_bytes=100):
        side["scope"].update(
            status="bounded-static-only",
            excluded_files=0,
            unmatched_paths=[],
            unknowns=[],
            source_bytes=source_bytes,
            comparison_bodies=2,
            proven_absent=[],
            non_source=[],
        )

    def before(raw):
        for side in ("base", "head"):
            scope(raw["evidence"]["advisory"]["snapshots"][side])

    def after(proof):
        for side in ("base", "head"):
            scope(proof["recheck"]["advisory"]["snapshots"][side], 60 if side == "head" else 100)

    repin_plan(p, before)
    old.coherent_verify_change(p, after)
    # 100 original bytes fit the selected 65-byte branch, not a second 43-byte candidate.
    mutate(p, "before", ("advisory", "patch_count"), 1)
    mutate(p, "after", ("advisory", "patch_count"), 0)
    return p


def both(p, path, value):
    for phase in ("before", "after"):
        mutate(p, phase, path, copy.deepcopy(value))


def same_base_tree_packet(which):
    p = complete_packet()
    plan = get_plan(p)
    tree = plan["tree"] if which == "before" else plan["delta"]["after_tree"]
    inventory = plan["delta"][which + "_inventory"]

    def before(raw):
        raw["plan"]["merge_base_tree"] = tree
        raw["evidence"]["subject"]["merge_base_tree"] = tree
        for kind in KINDS:
            side = raw["evidence"][kind]["snapshots"]["base"]
            side["tree"] = tree
            if kind in GRAPHS:
                side["inventory_digest"] = inventory

    def after(proof):
        for kind in KINDS:
            side = proof["recheck"][kind]["snapshots"]["base"]
            side["tree"] = tree
            if kind in GRAPHS:
                side["inventory_digest"] = inventory

    repin_plan(p, before)
    old.coherent_verify_change(p, after)
    if which == "after":
        # Exact measured tree equal to merge-base has zero remaining novel branches.
        for phase in ("before", "after"):
            mutate(p, phase, ("advisory", "snapshots", "base", "scope", "source_bytes"), 60)
        mutate(p, "before", ("advisory", "patch_count"), 1)
        mutate(p, "after", ("advisory", "patch_count"), 0)
    return p


class NativeAcceptanceIndependent(unittest.TestCase):
    invoke = old.Independent.invoke

    def refused(self, packet):
        result = self.invoke(packet)
        if result is not None:
            self.assertNotEqual(result["stage"], "accepted-source")
            self.assertEqual(result["accepted_scope"], "none")

    def test_explicit_accepted_native_advisory_scope_not_partial_or_excluded(self):
        values = (
            ("status", "partial"),
            ("status", "unknown"),
            ("status", None),
            ("status", True),
            ("excluded_files", 1),
            ("excluded_files", -1),
            ("excluded_files", False),
            ("excluded_files", 0.0),
            ("excluded_files", None),
            ("unmatched_paths", ["src/unknown.py"]),
            ("unmatched_paths", None),
            ("unmatched_paths", {}),
            ("unknowns", [{"path": "src/unknown.py"}]),
            ("unknowns", None),
            ("unknowns", {}),
            ("proven_absent", {}),
            ("non_source", None),
        )
        for phase in ("before", "after"):
            for side in ("base", "head"):
                for field, value in values:
                    with self.subTest(phase=phase, side=side, field=field, value=value):
                        p = complete_packet()
                        mutate(p, phase, ("advisory", "snapshots", side, "scope", field), value)
                        self.refused(p)

    def test_native_advisory_cardinality_strict_and_selected_head_nonzero(self):
        for phase in ("before", "after"):
            for side in ("base", "head"):
                for field in ("files_scanned", "python_files", "source_bytes", "comparison_bodies"):
                    for value in BAD_COUNTS:
                        with self.subTest(phase=phase, side=side, field=field, value=value):
                            p = complete_packet()
                            mutate(p, phase, ("advisory", "snapshots", side, "scope", field), value)
                            self.refused(p)
                with self.subTest(phase=phase, side=side, field="python-subset"):
                    p = complete_packet()
                    mutate(p, phase, ("advisory", "snapshots", side, "scope", "python_files"), 4)
                    self.refused(p)
        # Match both phases so prior scope-count equality cannot explain denial.
        for field in ("files_scanned", "python_files"):
            with self.subTest(field=field):
                p = complete_packet()
                both(p, ("advisory", "snapshots", "head", "scope", field), 0)
                self.refused(p)

    def test_architecture_clean_drift_and_code_differential_summary_counts(self):
        for key in CLEAN_ONLY:
            for phase in ("before", "after", "both"):
                with self.subTest(key=key, phase=phase):
                    p = complete_packet()
                    if phase == "both":
                        both(p, ("architecture", "summary", key), 1)
                    else:
                        mutate(p, phase, ("architecture", "summary", key), 1)
                    self.refused(p)
        for key in (*CLEAN_ONLY, "inherited", "resolved"):
            for value in BAD_COUNTS:
                with self.subTest(key=key, value=value):
                    p = complete_packet()
                    both(p, ("architecture", "summary", key), value)
                    self.refused(p)

    def test_architecture_scope_status_and_partial_consistency_no_global_blanket_deny(self):
        for side in ("base", "head"):
            for field, value in (
                ("status", "unknown"),
                ("status", None),
                ("partial", None),
                ("partial", {}),
                ("status", "partial"),
                ("partial", [{"path": "other.py"}]),
                ("files_scanned", -1),
                ("files_scanned", False),
                ("files_scanned", None),
                ("files_scanned", MAX_SAFE + 1),
            ):
                with self.subTest(side=side, field=field, value=value):
                    p = complete_packet()
                    both(p, ("architecture", "snapshots", side, "scope", field), value)
                    self.refused(p)
        for phase in ("before", "after"):
            with self.subTest(phase=phase):
                p = complete_packet()
                mutate(p, phase, ("reachability", "disposition"), "enforce")
                self.refused(p)

    def test_benign_native_scope_and_summary_positives_and_optional_omission(self):
        self.assertEqual(self.invoke(complete_packet())["stage"], "accepted-source")
        p = complete_packet()
        # Native base may have no Python/source at all; selected refactor is on head.
        for field in ("files_scanned", "python_files", "source_bytes", "comparison_bodies"):
            both(p, ("advisory", "snapshots", "base", "scope", field), 0)
        both(
            p,
            ("advisory", "snapshots", "base", "scope", "proven_absent"),
            [{"path": "src/check.py"}],
        )
        both(
            p,
            ("advisory", "snapshots", "base", "scope", "non_source"),
            [{"path": "README.md", "status": "not-source", "blob": old.oid("readme")}],
        )
        both(p, ("architecture", "summary", "inherited"), 2)
        both(p, ("architecture", "summary", "resolved"), 1)
        # Partial outside the applicable architecture rule paths is not owner drift.
        for side in ("base", "head"):
            both(p, ("architecture", "snapshots", side, "scope", "status"), "partial")
            both(
                p,
                ("architecture", "snapshots", side, "scope", "partial"),
                [{"path": "other/outside.py"}],
            )
        self.assertEqual(self.invoke(p)["stage"], "accepted-source")
        for phase, path in (
            ("before", ("advisory", "snapshots", "base", "scope", "status")),
            ("after", ("advisory", "snapshots", "head", "scope", "unknowns")),
            ("before", ("advisory", "snapshots", "head", "scope", "python_files")),
            ("after", ("architecture", "summary", "new")),
            ("before", ("architecture", "snapshots", "head", "scope", "partial")),
            ("after", ("reachability", "disposition")),
        ):
            with self.subTest(phase=phase, path=path):
                p = complete_packet()
                omit(p, phase, path)
                self.assertEqual(self.invoke(p)["stage"], "accepted-source")

    def test_same_tree_global_inventory_identity_with_different_commit_roles(self):
        for which in ("before", "after"):
            p = same_base_tree_packet(which)
            plan = get_plan(p)
            self.assertNotEqual(plan["merge_base"], plan["head"])
            if which == "before":
                self.refused(p)  # original selected novelty requires a distinct base tree
            else:
                self.assertEqual(self.invoke(p)["stage"], "accepted-source")
            for phase in ("before", "after"):
                for kind in GRAPHS:
                    for missing_tree in (False, True):
                        with self.subTest(
                            which=which, phase=phase, kind=kind, missing_tree=missing_tree
                        ):
                            p = same_base_tree_packet(which)
                            if missing_tree:
                                omit(p, phase, (kind, "snapshots", "base", "tree"))
                            mutate(
                                p,
                                phase,
                                (kind, "snapshots", "base", "inventory_digest"),
                                old.h("different-inventory"),
                            )
                            self.refused(p)
            for phase in ("before", "after"):
                for kind in GRAPHS:
                    with self.subTest(which=which, phase=phase, kind=kind, control="omitted-tree"):
                        p = same_base_tree_packet(which)
                        omit(p, phase, (kind, "snapshots", "base", "tree"))
                        if which == "before":
                            self.refused(p)
                        else:
                            self.assertEqual(self.invoke(p)["stage"], "accepted-source")
            # Coherent all graphs share a wrong base pin: old cross-graph checks pass,
            # but seeded plan+delta inventory proves this same tree has a different pin.
            with self.subTest(which=which, control="wrong-shared-inventory"):
                p = same_base_tree_packet(which)
                for phase in ("before", "after"):
                    for kind in GRAPHS:
                        mutate(
                            p,
                            phase,
                            (kind, "snapshots", "base", "inventory_digest"),
                            old.h("wrong-shared-inventory"),
                        )
                self.refused(p)
            for selected_phase in ("before", "after"):
                for selected_kind in GRAPHS:
                    for missing_tree in (False, True):
                        with self.subTest(
                            which=which,
                            selected_phase=selected_phase,
                            selected_kind=selected_kind,
                            missing_tree=missing_tree,
                            control="sole-explicit-inventory",
                        ):
                            p = same_base_tree_packet(which)
                            for phase in ("before", "after"):
                                for kind in GRAPHS:
                                    path = (kind, "snapshots", "base", "inventory_digest")
                                    if (phase, kind) == (selected_phase, selected_kind):
                                        mutate(p, phase, path, old.h("wrong-sole-base-pin"))
                                        if missing_tree:
                                            omit(p, phase, (kind, "snapshots", "base", "tree"))
                                    else:
                                        omit(p, phase, path)
                            self.refused(p)


if __name__ == "__main__":
    unittest.main()
