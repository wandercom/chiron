"""Synthetic selected-leaf consistency grid; no scanner, provider, graph or authority."""

import unittest

import independent as old
from check_vector import BASE, HEAD
from joint_constraints_independent import clear, leaf, put
from native_acceptance import same_base_tree_packet
from native_scan_budget_independent import counts, directory, scope, totals


class LeafPredicateIndependent(unittest.TestCase):
    invoke = old.Independent.invoke

    def denied(self, packet):
        result = self.invoke(packet)
        if result is not None:
            self.assertNotEqual(result["stage"], "accepted-source")
            self.assertEqual(result["accepted_scope"], "none")

    def accepted(self, packet):
        result = self.invoke(packet)
        self.assertEqual(result["stage"], "accepted-source")
        self.assertEqual(result["production_acceptance"], "not-evaluated")
        self.assertEqual(result["authority"], "none")

    def test_sole_python_zero_positive_bytes_same_and_split(self):
        for phase in ("before", "after"):
            other = "after" if phase == "before" else "before"
            for where in (phase, other):
                for field in ("source_bytes", "comparison_bodies"):
                    for value in (0, 1):
                        p = leaf()
                        clear(p, BASE)
                        put(p, phase, BASE, "python_files", 0)
                        put(p, where, BASE, field, value)
                        with self.subTest(phase=phase, where=where, field=field, value=value):
                            (self.denied if value else self.accepted)(p)
            p = leaf()
            clear(p, BASE)
            put(p, phase, BASE, "python_files", 0)
            self.accepted(p)

    def test_js_only_directory_and_multiselect_remain_valid(self):
        for selectors in (["src"], [old.SOURCE, "src/fixture.js"]):
            p = directory()
            scope(p, selectors)
            clear(p, BASE)
            put(p, "before", BASE, "python_files", 0)
            put(p, "after", BASE, "files_scanned", 1)
            put(p, "before", BASE, "source_bytes", 100)
            put(p, "after", BASE, "comparison_bodies", 1)
            put(p, "before", BASE, "proven_absent", [{"path": old.SOURCE, "status": "absent"}])
            self.accepted(p)

    def test_proper_ancestor_absent_cannot_coexist_with_selected_present(self):
        rows = [
            {"path": "src"},
            {"path": "src", "status": "absent"},
            {"path": old.SOURCE, "component": "src", "status": "absent"},
        ]
        for phase in ("before", "after"):
            for row in rows:
                for side in (HEAD, BASE):
                    p = directory() if side == HEAD else same_base_tree_packet("after")
                    put(p, phase, side, "proven_absent", [row])
                    with self.subTest(phase=phase, side=side, row=row):
                        self.denied(p)
            for row in (
                {"path": "src2"},
                {"path": old.SOURCE + ".bak", "status": "absent"},
                {"path": "src-other", "status": "absent"},
                {"path": "src/other.py"},
            ):
                p = directory()
                put(p, phase, HEAD, "proven_absent", [row])
                self.accepted(p)

    def test_genuine_historical_ancestor_absence_and_split_positive_counts(self):
        for phase in ("before", "after"):
            other = "after" if phase == "before" else "before"
            for row in (
                {"path": "src"},
                {"path": old.SOURCE, "status": "absent", "component": "src"},
            ):
                p = leaf()
                clear(p, BASE)
                put(p, phase, BASE, "proven_absent", [row])
                self.accepted(p)
                counts(p, BASE, 0, 0)
                totals(p, BASE, 0, 0)
                put(p, other, BASE, "comparison_bodies", 0)
                self.accepted(p)
                for field in ("files_scanned", "python_files", "source_bytes", "comparison_bodies"):
                    p = leaf()
                    clear(p, BASE)
                    put(p, phase, BASE, "proven_absent", [row])
                    put(p, other, BASE, field, 1)
                    self.denied(p)

    def test_absence_row_native_existing_entry_fields_refused(self):
        for phase in ("before", "after"):
            for side in (BASE, HEAD):
                for extra in (
                    {"mode": "100644"},
                    {"mode": "040000"},
                    {"object": "a" * 40},
                    {"mode": "100644", "object": "a" * 40, "status": "absent"},
                    {"status": "unknown"},
                    {"status": "present"},
                    {"component": ""},
                    {"component": "src2"},
                ):
                    p = directory()
                    row = {"path": "src/unrelated.py", **extra}
                    put(p, phase, side, "proven_absent", [row])
                    with self.subTest(phase=phase, side=side, extra=extra):
                        self.denied(p)
                for extra in (
                    {},
                    {"status": "absent"},
                    {"component": "src"},
                    {"component": "src/unrelated.py", "status": "absent"},
                ):
                    # Historical base may prove unrelated ancestor absent only if
                    # it does not contradict selected present.
                    p = directory()
                    path = (
                        "other/unrelated.py"
                        if extra.get("component") == "src"
                        else "src/unrelated.py"
                    )
                    if extra.get("component") == "src":
                        # This exact component is selected's ancestor; head must refuse.
                        continue
                    row = {"path": path, **extra}
                    put(p, phase, side, "proven_absent", [row])
                    self.accepted(p)


if __name__ == "__main__":
    unittest.main()
