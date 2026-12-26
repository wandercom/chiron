"""Independent synthetic native count/schema/digest custody controls."""
import unittest

import independent as old
from additive import repin_plan

MISSING = object()


def counts(before=MISSING, after=MISSING):
    p = old.fixture()
    if before is not MISSING:
        repin_plan(p, lambda raw: raw["evidence"]["advisory"].update(patch_count=before))
    if after is not MISSING:
        old.coherent_verify_change(
            p, lambda proof: proof["recheck"].update(advisory={"patch_count": after}),
        )
    return p


class NativeCountSchemaIndependent(unittest.TestCase):
    invoke = old.Independent.invoke

    def refused(self, p):
        result = self.invoke(p)
        if result is not None:
            self.assertNotEqual(result["stage"], "accepted-source")
            self.assertEqual(result["accepted_scope"], "none")

    def test_exact_selected_count_reduction_and_no_invented_optional_counts(self):
        for before, after in (
            (MISSING, MISSING), (1, 0), (2, 1), (2, MISSING), (MISSING, 0), (MISSING, 2),
        ):
            with self.subTest(before=before, after=after):
                self.assertEqual(self.invoke(counts(before, after))["stage"], "accepted-source")
        for before, after in ((1, 1), (2, 3), (2, 0), (1, 2), (3, 1)):
            with self.subTest(before=before, after=after):
                self.refused(counts(before, after))

    def test_strict_positive_before_and_nonnegative_after_json_integers(self):
        for value in (0, -1, True, False, None, 1.0):
            with self.subTest(before=value, type=type(value).__name__):
                self.refused(counts(value, 0))
        for value in (-1, True, False, None, 0.0, 1.0):
            with self.subTest(after=value, type=type(value).__name__):
                self.refused(counts(1, value))
                self.refused(counts(MISSING, value))

    def test_explicit_schema_and_digest_both_pre_and_post_native_receipt(self):
        for phase in ("before", "after"):
            for kind, schema in (
                ("architecture", "factory-arch-scan/1"),
                ("advisory", "factory-advisory-scan/1"),
            ):
                for key, value in (
                    ("schema", None), ("schema", "foreign-schema/1"),
                    ("digest", None), ("digest", "sha256:bad"),
                    ("digest", "sha256:" + "A" * 64),
                    ("digest", "A" * 64),
                ):
                    with self.subTest(phase=phase, kind=kind, key=key, value=value):
                        p = old.fixture()
                        if phase == "before":
                            repin_plan(
                                p, lambda raw, k=kind, f=key, v=value:
                                raw["evidence"][k].update({f: v}),
                            )
                        else:
                            field = {"schema": schema, "digest": old.h("after-native")}
                            field[key] = value
                            old.coherent_verify_change(
                                p, lambda proof, k=kind, f=field:
                                proof["recheck"].update({k: f}),
                            )
                        self.refused(p)

    def test_actual_native_schema_digest_shape_and_minimized_recheck_retained(self):
        p = counts(2, 1)
        old.coherent_verify_change(
            p, lambda proof: proof["recheck"].update(
                architecture={"schema": "factory-arch-scan/1", "digest": old.h("after-arch")},
                advisory={"schema": "factory-advisory-scan/1",
                          "digest": old.h("after-advisory"), "patch_count": 1},
            ),
        )
        self.assertEqual(self.invoke(p)["stage"], "accepted-source")
        self.assertEqual(self.invoke(old.fixture())["stage"], "accepted-source")


if __name__ == "__main__":
    unittest.main()
