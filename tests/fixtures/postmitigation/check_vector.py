"""Independent closed native vector and selected-source byte lower-bound oracle."""
import json
import unittest

import independent as old
from cross_binding import get_plan, mutate, omit
from native_acceptance import complete_packet, same_base_tree_packet

BUILD = old.obj(
    ["python", "-I", "-B", "-S", "-X", "pycache_prefix={cache}", "-m", "py_compile", "{source}"]
)
BEHAVIOR = old.obj(["python", "-I", "-B", "-S", "{tests}", "{source}", "{challenge}"])
EMPTY = old.h("")
HEAD = ("advisory", "snapshots", "head", "scope")
BASE = ("advisory", "snapshots", "base", "scope")


def check(p, stage, kind, name, value):
    old.coherent_verify_change(
        p, lambda proof: proof["checks"][stage][kind].update({name: value})
    )


class NativeVectorIndependent(unittest.TestCase):
    invoke = old.Independent.invoke

    def refused(self, p):
        result = self.invoke(p)
        if result is not None:
            self.assertNotEqual(result["stage"], "accepted-source")
            self.assertEqual(result["accepted_scope"], "none")

    def test_selected_source_byte_floors(self):
        span = get_plan(complete_packet())["patch"]["span"]
        for phase, floor in (("before", span["end_byte"]), ("after", span["start_byte"] + 1)):
            for value in (1, floor - 1):
                with self.subTest(phase=phase, value=value):
                    p = complete_packet()
                    mutate(p, phase, (*HEAD, "source_bytes"), value)
                    self.refused(p)
            p = complete_packet()
            if phase == "after":
                # The local span floor is only a positive when original aggregate bytes are absent.
                omit(p, "before", (*HEAD, "source_bytes"))
            else:
                # Original total equals span end, so the measured total must shrink too.
                mutate(p, "after", (*HEAD, "source_bytes"), 40)
            positive = floor if phase == "before" else span["start_byte"] + 16
            mutate(p, phase, (*HEAD, "source_bytes"), positive)
            self.assertEqual(self.invoke(p)["stage"], "accepted-source")
            omit(p, phase, (*HEAD, "source_bytes"))
            self.assertEqual(self.invoke(p)["stage"], "accepted-source")

    def test_same_measured_base_cannot_disclaim_selected_source(self):
        floor = get_plan(complete_packet())["patch"]["span"]["start_byte"] + 1
        for phase in ("before", "after"):
            for name, value in (
                ("proven_absent", [{"path": old.SOURCE}]),
                ("non_source", [{"path": old.SOURCE}]),
                ("files_scanned", 0),
                ("python_files", 0),
                ("source_bytes", floor - 1),
            ):
                for missing_after in (False, True):
                    with self.subTest(phase=phase, name=name, missing_after=missing_after):
                        p = same_base_tree_packet("after")
                        mutate(p, phase, (*BASE, name), value)
                        if name == "files_scanned":
                            mutate(p, phase, (*BASE, "python_files"), 0)
                        if missing_after:
                            omit(p, "after", HEAD)
                        self.refused(p)

    def test_same_measured_base_positive_unrelated_paths_and_omitted_values(self):
        p = same_base_tree_packet("after")
        for phase in ("before", "after"):
            mutate(p, phase, (*BASE, "proven_absent"), [{"path": old.SOURCE + ".bak"}])
            mutate(p, phase, (*BASE, "non_source"), [{"path": "README.md"}])
            mutate(p, phase, (*BASE, "source_bytes"), 60)
        self.assertEqual(self.invoke(p)["stage"], "accepted-source")
        for phase in ("before", "after"):
            for field in (
                "source_bytes", "files_scanned", "python_files", "proven_absent", "non_source"
            ):
                omit(p, phase, (*BASE, field))
        self.assertEqual(self.invoke(p)["stage"], "accepted-source")
        p = complete_packet()
        for phase in ("before", "after"):
            mutate(p, phase, (*BASE, "proven_absent"), [{"path": old.SOURCE}])
            for field in ("source_bytes", "files_scanned", "python_files", "comparison_bodies"):
                mutate(p, phase, (*BASE, field), 0)
        self.assertEqual(self.invoke(p)["stage"], "accepted-source")

    def test_native_exact_vector_and_success_output(self):
        for stage in ("baseline", "patched"):
            for kind, field, value in (
                ("build", "vector_digest", BEHAVIOR),
                ("behavior", "vector_digest", BUILD),
                ("build", "vector_digest", old.h("foreign-vector")),
                ("behavior", "vector_digest", old.h("foreign-vector")),
                ("build", "stderr_sha256", old.h("nonempty")),
                ("behavior", "stderr_sha256", old.h("nonempty")),
                ("build", "stdout_sha256", old.h("nonempty")),
                ("behavior", "stdout_sha256", EMPTY),
            ):
                with self.subTest(stage=stage, kind=kind, field=field, value=value):
                    p = complete_packet()
                    check(p, stage, kind, field, value)
                    self.refused(p)

    def test_real_native_metadata_and_behavior_serialization_independent(self):
        p = complete_packet()
        proof = json.loads(p["verified_receipt"]["raw"])["verification"]["evidence"]
        for stage in ("baseline", "patched"):
            self.assertEqual(proof["checks"][stage]["build"]["vector_digest"], BUILD)
            self.assertEqual(proof["checks"][stage]["behavior"]["vector_digest"], BEHAVIOR)
            self.assertEqual(proof["checks"][stage]["build"]["stdout_sha256"], EMPTY)
            for kind in ("build", "behavior"):
                self.assertEqual(proof["checks"][stage][kind]["stderr_sha256"], EMPTY)
        self.assertEqual(self.invoke(p)["stage"], "accepted-source")
        for stage in ("baseline", "patched"):
            check(p, stage, "behavior", "stdout_sha256", old.h("different encoding " + stage))
        self.assertEqual(self.invoke(p)["stage"], "accepted-source")


if __name__ == "__main__":
    unittest.main()
