"""Independent report-only synthetic receipt oracle; public layout 89e57fb7."""
import hashlib
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

NOW = 1_798_200_000_000
SOURCE = "src/check.py"
REPO = "fixture/refactor"
REF = "refs/heads/fixture"
SECRET = "fixture-private-diff-sentinel"
PIN = "sha256:"


def obj(x):
    return PIN + hashlib.sha256(json.dumps(x, sort_keys=True, separators=(",", ":"),
                                         allow_nan=False).encode()).hexdigest()


def pin(text):
    return PIN + hashlib.sha256(text.encode()).hexdigest()


def h(x):
    return pin(x)


def oid(x):
    return hashlib.sha1(x.encode()).hexdigest()


def envelope(x):
    raw = json.dumps(x, sort_keys=False, indent=1)
    return {"raw": raw, "sha256": pin(raw)}


def set_receipt(p, kind, raw):
    env = envelope(raw)
    p[kind + "_receipt"] = env
    p["witnesses"][kind + "_sha256"] = env["sha256"]
    return raw


def fixture(stage="accepted", detector="factory-advisory-scan/1", coverage="complete"):
    candidate = h("candidate")
    head, tree, base, after = map(oid, ("head", "tree", "base", "after"))
    owner, test_owner = "owner-fixture", "tester-independent"
    store, policy, apolicy = map(h, ("store", "owner-policy", "architecture-policy"))
    finding = dict(rule_id="simplify-boolean-return", detector_schema=detector,
                   commit=head, tree=tree, blob=oid("blob"), path=SOURCE,
                   span={"start_byte": 15, "end_byte": 80}, classification="new",
                   disposition="observed", candidate_digest=candidate)
    report = dict(schema=detector, repo=REPO, base=base, head=head, tree=tree,
                  policy_sha256=apolicy, coverage_status=coverage, findings=[finding],
                  hard_finding=True, advisory_recommendation="review")
    de = envelope(report)
    context = dict(repo=REPO, base=base, merge_base=base, head=head, tree=tree, ref=REF,
                   store_binding=store, scope_paths=[SOURCE], policy_revision="fixture-v1",
                   owner_policy_sha256=policy, architecture_policy_sha256=apolicy,
                   rule_id=finding["rule_id"], detector_schema=detector,
                   report_digest=de["sha256"], coverage_status=coverage,
                   source_observed_at=NOW-1000, valid_until=NOW+1000,
                   current_pr_head=None, current_pr_tree=None)
    p = dict(schema="postmitigation-packet/1", fixture_only=True, context=context,
             finding={**finding, "report_digest": de["sha256"]}, detector_report=de,
             plan_receipt=None, verified_receipt=None, review_receipt=None,
             witnesses=dict(detector_sha256=de["sha256"], plan_sha256=None,
                            plan_evidence=None, verified_sha256=None, verification_evidence=None,
                            review_sha256=None, review_authority=None))
    if stage == "finding":
        return p
    subject = dict(repo=REPO, binding=store, ref=REF, base=base, merge_base=base,
                   merge_base_tree=oid("base-tree"), head=head, tree=tree, paths=[SOURCE],
                   owner_policy_sha256=policy, owner_policy_revision="fixture-v1",
                   owner_policy_digest=h("owner-policy-object"))
    patch_text = "--- a/src/check.py\n+++ b/src/check.py\n-" + SECRET + "\n+fixture\n"
    patch = dict(kind="simplify-boolean-return", digest=candidate, path=SOURCE,
                 blob=finding["blob"], span=dict(start_byte=15, end_byte=80, line=2, end_line=5),
                 source_sha256=h("before"), result_sha256=h("after"),
                 span_sha256=h("span"), diff_sha256=pin(patch_text),
                 replacement_sha256=h("replacement"))
    delta = dict(path=SOURCE, changed_lines=5, mode="100644", before_blob=finding["blob"],
                 after_blob=oid("after-blob"), after_tree=after,
                 before_inventory=h("before-inventory"), after_inventory=h("after-inventory"))
    evidence = dict(subject=subject, owner_drift=dict(status="complete", new=0, worsened=0),
                    reachability=dict(status="unknown", disposition="report-only"),
                    architecture={"schema": "factory-arch-scan/1", "digest": h("arch")},
                    advisory={"schema": detector, "digest": de["sha256"]})
    plan = dict(schema="factory-refactor-plan/1", **subject, owner=owner,
                toolchain=dict(implementation="cpython", version=[3, 12, 0],
                               executable_sha256=h("python")),
                patch=patch, delta=delta, evidence_digest=obj(evidence))
    plan_digest = obj(plan)
    raw_plan = dict(schema="factory-refactor-candidate/1", status="plan",
                    plan=plan, evidence=evidence, plan_digest=plan_digest)
    set_receipt(p, "plan", raw_plan)
    p["witnesses"]["plan_evidence"] = dict(plan_digest=plan_digest, owner=owner,
        scope_paths=[SOURCE], owner_policy_sha256=policy, architecture_policy_sha256=apolicy,
        authorized_fixture=True)
    if stage == "proposed":
        return p

    def checks(source, stage):
        common = dict(status="passed", source_sha256=source,
                      termination="completed", returncode=0, stderr_sha256=h(""))
        build_vector = obj(["python", "-I", "-B", "-S", "-X", "pycache_prefix={cache}",
                            "-m", "py_compile", "{source}"])
        behavior_vector = obj(["python", "-I", "-B", "-S", "{tests}", "{source}",
                               "{challenge}"])
        observation = dict(schema="factory-refactor-behavior/1", status="passed",
            challenge=hashlib.sha256(stage.encode()).hexdigest(), source_sha256=source,
            truthy=dict(calls=1, truth_conversions=1, result=True),
            falsy=dict(calls=1, truth_conversions=1, result=False),
            exception=dict(calls=1, propagated=True))
        return dict(build={**common, "vector_digest": build_vector, "stdout_sha256": h(""),
                           "bytecode_sha256": h(stage+"byte")},
                    behavior={**common, "vector_digest": behavior_vector,
                              "stdout_sha256": h(stage+"out"), "observations": observation})
    original = dict(repo=REPO, ref=REF, binding=store, head=head)
    verification = dict(schema="factory-refactor-evidence/1", candidate=plan_digest,
        recipe_sha256=h("recipe"), tests_sha256=h("independent-tests"), test_owner=test_owner,
        initial_head=original, pre_edit_head=original, final_head=original,
        checks=dict(baseline=checks(patch["source_sha256"], "baseline"),
                    patched=checks(patch["result_sha256"], "patched")),
        isolation=dict(backend="macos-seatbelt", read_denied=True, write_denied=True,
                       network_denied=True, limits={}),
        delta=delta, recheck=dict(selected_absent=True))
    evidence_pin = obj(verification)
    verified = {**raw_plan, "status": "verified-patch", "patch": patch_text,
                "verification": {"evidence": verification, "evidence_pin": evidence_pin}}
    set_receipt(p, "verified", verified)
    p["witnesses"]["verification_evidence"] = dict(
        evidence_pin=evidence_pin, recipe_sha256=verification["recipe_sha256"],
        tests_sha256=verification["tests_sha256"], test_owner=test_owner,
        plan_digest=plan_digest, after_tree=after, independent_fixture=True)
    if stage == "tested":
        return p
    prhead = oid("prhead")
    context.update(current_pr_head=prhead, current_pr_tree=after)
    if stage == "outstanding":
        return p
    review = dict(schema="postmitigation-review-witness/1", repository=REPO, pr_number=19,
        head_sha=prhead, tree_sha=after, base_sha=head, reviewed_head_sha=prhead,
        review_state="APPROVED", review_actor="fixture-human", review_id="review-1",
        submitted_at=NOW-500, source_readback_at=NOW-100, checks_summary="passed",
        merge_state="MERGED", merged_commit=oid("merged"), merged_tree=after)
    set_receipt(p, "review", review)
    p["witnesses"]["review_authority"] = dict(repository=REPO, pr_number=19,
        head_sha=prhead, tree_sha=after, review_actor=review["review_actor"],
        review_id=review["review_id"], source_sha256=p["review_receipt"]["sha256"],
        eligible_fixture=True)
    return p


def coherent_verify_change(p, mutate):
    raw = json.loads(p["verified_receipt"]["raw"])
    proof = raw["verification"]["evidence"]
    mutate(proof)
    new = obj(proof)
    raw["verification"]["evidence_pin"] = new
    p["witnesses"]["verification_evidence"]["evidence_pin"] = new
    # Even a coherently repinned invalid assertion must not count.
    set_receipt(p, "verified", raw)


def coherent_review_change(p, mutate):
    raw = json.loads(p["review_receipt"]["raw"])
    mutate(raw)
    set_receipt(p, "review", raw)
    p["witnesses"]["review_authority"]["source_sha256"] = p["review_receipt"]["sha256"]


class Independent(unittest.TestCase):
    def invoke(self, p, now=NOW):
        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            path = d / "packet.json"
            raw = p if isinstance(p, bytes) else json.dumps(p).encode()
            path.write_bytes(raw)
            command = [sys.executable, os.environ["POSTMITIGATION_SCRIPT"],
                       "--fixture", str(path), "--now", str(now)]
            output = subprocess.run(command, capture_output=True, timeout=10,
                env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(d),
                     "PYTHONDONTWRITEBYTECODE": "1"}, cwd=d)
            self.assertEqual(path.read_bytes(), raw)
            self.assertEqual([x.name for x in d.iterdir()], ["packet.json"])
        self.assertNotIn(SECRET.encode(), output.stdout + output.stderr)
        if output.returncode == 2:
            self.assertEqual(output.stdout, b"")
            return None
        self.assertEqual(output.returncode, 0, output.stderr)
        report = json.loads(output.stdout)
        for k, v in dict(schema="postmitigation-report/1", fixture_only=True,
                         production_acceptance="not-evaluated", authority="none",
                         effects=0, worker_activity="unconfirmed").items():
            self.assertEqual(report[k], v)
        self.assertEqual(report["report_digest"], obj(
            {k: v for k, v in report.items() if k != "report_digest"}))
        self.assertEqual(report["accepted_scope"],
            "source-only" if report["stage"] == "accepted-source" else "none")
        return report

    def test_positive_progression_deterministic_and_minimized(self):
        for stage, expected in [("finding", "finding-observed"), ("proposed", "proposed"),
              ("tested", "tested"), ("outstanding", "review-outstanding"),
              ("accepted", "accepted-source")]:
            with self.subTest(stage=stage):
                p = fixture(stage)
                a = self.invoke(p)
                self.assertEqual(a["stage"], expected)
                self.assertEqual(a, self.invoke(p))
                self.assertEqual(a["context_ref"], obj(p["context"]))
                self.assertEqual(a["finding_ref"], obj(p["finding"]))
                for key, field in [("plan_ref", "plan_receipt"),
                    ("verification_ref", "verified_receipt"), ("review_ref", "review_receipt")]:
                    self.assertEqual(a[key], p[field]["sha256"] if p[field] else None)

    def test_report_only_and_partial_never_promoted(self):
        for schema in [
            "factory-arch-scan/1", "factory-arch-layer-scan/1", "arch-feedback-fixture-v2",
        ]:
            p = fixture("finding", schema)
            self.assertEqual(self.invoke(p)["stage"], "report-only")
        for coverage in ("partial", "unknown", "static-only", "not-core"):
            p = fixture("finding", coverage=coverage)
            self.assertIn(self.invoke(p)["stage"], {"report-only", "held", "unknown"})

    def test_exact_expiry_and_source_binding(self):
        p = fixture()
        self.assertEqual(self.invoke(p, NOW+1000)["source_freshness"], "stale")
        self.assertEqual(self.invoke(p, NOW+999)["stage"], "accepted-source")
        for field, value in {"head": oid("foreign"), "tree": oid("foreign"),
              "owner_policy_sha256": h("other"), "scope_paths": ["src/else.py"],
              "report_digest": h("altered")}.items():
            p = fixture()
            p["context"][field] = value
            self.assertNotEqual(self.invoke(p)["stage"], "accepted-source")
        p = fixture()
        p["detector_report"]["raw"] += " "
        self.assertNotIn(self.invoke(p)["stage"], {"tested", "accepted-source"})

    def test_plan_missing_owner_and_receipt_digest(self):
        for field in ["plan_sha256", "plan_evidence"]:
            p = fixture()
            p["witnesses"][field] = None
            self.assertNotIn(self.invoke(p)["stage"], {"proposed", "tested", "accepted-source"})
        p = fixture()
        p["plan_receipt"]["raw"] += " "
        self.assertNotIn(self.invoke(p)["stage"], {"proposed", "tested", "accepted-source"})

    def test_verified_semantic_invalid_even_with_coherent_new_bytes(self):
        mutations = [
            lambda v: v["checks"]["baseline"]["behavior"]["observations"]["truthy"].update(calls=2),
            lambda v: v["checks"]["patched"]["build"].update(returncode=1),
            lambda v: v["checks"]["patched"]["behavior"].update(status="unknown"),
            lambda v: v["checks"]["patched"]["behavior"]["observations"].update(
                challenge=v["checks"]["baseline"]["behavior"]["observations"]["challenge"]),
            lambda v: v["checks"]["patched"]["behavior"].update(source_sha256=h("foreign")),
            lambda v: v["delta"].update(after_tree=oid("foreign")),
            lambda v: v["isolation"].update(network_denied=False),
            lambda v: v["recheck"].update(selected_absent=False),
        ]
        for i, mutate in enumerate(mutations):
            with self.subTest(i=i):
                p = fixture()
                coherent_verify_change(p, mutate)
                self.assertNotIn(self.invoke(p)["stage"], {"tested", "accepted-source"})
        p = fixture()
        p["witnesses"]["verification_evidence"]["independent_fixture"] = False
        self.assertNotIn(self.invoke(p)["stage"], {"tested", "accepted-source"})

    def test_review_authority_current_head_and_merge(self):
        for change in [dict(reviewed_head_sha=oid("old")), dict(tree_sha=oid("different")),
              dict(merge_state="OPEN", merged_commit=None, merged_tree=None),
              dict(review_state="CHANGES_REQUESTED"), dict(checks_summary="failed"),
              dict(source_readback_at=NOW+1), dict(repository="fixture/foreign")]:
            p = fixture()
            coherent_review_change(p, lambda v, change=change: v.update(change))
            self.assertNotEqual(self.invoke(p)["stage"], "accepted-source")
        p = fixture()
        p["witnesses"]["review_authority"]["eligible_fixture"] = False
        self.assertNotEqual(self.invoke(p)["stage"], "accepted-source")

    def test_strict_boundary(self):
        p = fixture()
        p["unknown_key"] = "unexpected"
        self.assertIsNone(self.invoke(p))
        self.assertIsNone(self.invoke(b'{"schema":"x","schema":"y"}'))
        self.assertIsNone(self.invoke(b'{"data":NaN}'))
        self.assertIsNone(self.invoke(b' ' * (4*1024*1024+1)))


class StrictWitnessIndependent(unittest.TestCase):
    """Additional independent receipt semantics; baseline fixture remains unchanged."""

    invoke = Independent.invoke

    def test_verified_embedded_plan_digest_not_python_numeric_equality(self):
        p = fixture()
        raw = json.loads(p["verified_receipt"]["raw"])
        old_digest = raw["plan_digest"]
        self.assertEqual(raw["plan"]["delta"]["changed_lines"], 5)
        raw["plan"]["delta"]["changed_lines"] = 5.0
        self.assertNotEqual(obj(raw["plan"]), old_digest)
        # Preserve legitimate plan receipt, its witness and both claimed digests.
        # Repin exact outer raw bytes only. Python == must not collapse JSON types.
        set_receipt(p, "verified", raw)
        self.assertNotIn(self.invoke(p)["stage"], {"tested", "accepted-source"})

    def test_independent_owner_identity_not_case_variant_or_unknown(self):
        for test_owner in ("OWNER-FIXTURE", "unknown", "UnKnOwN"):
            with self.subTest(test_owner=test_owner):
                p = fixture()
                coherent_verify_change(p, lambda v, who=test_owner: v.update(test_owner=who))
                p["witnesses"]["verification_evidence"]["test_owner"] = test_owner
                self.assertNotIn(self.invoke(p)["stage"], {"tested", "accepted-source"})

    def test_same_original_commit_cannot_bind_different_measured_tree(self):
        for field in ("head", "merge"):
            with self.subTest(field=field):
                p = fixture()
                original = p["context"]["head"]
                self.assertNotEqual(p["context"]["tree"], p["context"]["current_pr_tree"])
                if field == "head":
                    p["context"]["current_pr_head"] = original
                    coherent_review_change(p, lambda r, original=original: r.update(
                        head_sha=original, reviewed_head_sha=original))
                    p["witnesses"]["review_authority"]["head_sha"] = original
                else:
                    coherent_review_change(
                        p, lambda r, original=original: r.update(merged_commit=original),
                    )
                self.assertNotEqual(self.invoke(p)["stage"], "accepted-source")

    def test_three_fixture_witnesses_require_literal_json_true(self):
        fields = (("plan_evidence", "authorized_fixture"),
                  ("verification_evidence", "independent_fixture"),
                  ("review_authority", "eligible_fixture"))
        for field, key in fields:
            with self.subTest(field=field):
                p = fixture()
                p["witnesses"][field][key] = 1
                result = self.invoke(p)
                self.assertIsNotNone(result)
                forbidden = {"accepted-source"}
                if field == "plan_evidence":
                    forbidden.update({"proposed", "tested"})
                elif field == "verification_evidence":
                    forbidden.add("tested")
                self.assertNotIn(result["stage"], forbidden)

    def test_literal_true_distinct_owner_and_exact_commit_positive_retained(self):
        p = fixture()
        self.assertEqual(self.invoke(p)["stage"], "accepted-source")
        proof = json.loads(p["verified_receipt"]["raw"])["verification"]["evidence"]
        self.assertNotEqual(proof["test_owner"].casefold(),
                            json.loads(p["plan_receipt"]["raw"])["plan"]["owner"].casefold())


if __name__ == "__main__":
    unittest.main()
