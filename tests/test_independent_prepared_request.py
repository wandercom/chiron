"""Independent source-free tests: preparation is not approval or execution."""
import copy
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from factory_runtime.prepared_request import prepare_request

ROOT = Path(__file__).resolve().parent.parent
def digest(value):
    encoded = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    ).encode()
    return hashlib.sha256(encoded).hexdigest()

def fixture():
    return {
        "schema": "factory-prepared-request/1",
        "request": {
            "id": "fixture-request-01",
            "source_ref": "fixture-source-01",
            "source_state": "verified",
            "evidence_sha256": "a" * 64,
        },
        "target": {"repository_id": "fixture-repo", "commit": "b" * 40, "tree": "c" * 40},
        "plan": {
            "capability": "Report the exact synthetic fixture state. Café.",
            "architecture": "Use the established Factory handoff boundary; no separate app.",
            "testing": "Validate the fixture with independent positive and refusal controls.",
        },
    }

KEYS = {
    "schema", "disposition", "reason", "request_id", "source_ref", "source_evidence_sha256",
    "target", "task_markdown", "task_sha256", "handoff_sha256", "run_id",
    "authority", "dispatch", "acceptance",
}

def envelope(test, result, doc, disposition, reason):
    test.assertEqual(set(result), KEYS)
    test.assertEqual(result["schema"], "factory-prepared-handoff/1")
    test.assertEqual(result["disposition"], disposition)
    test.assertEqual(result["reason"], reason)
    test.assertEqual(result["request_id"], doc["request"]["id"])
    test.assertEqual(result["source_ref"], doc["request"]["source_ref"])
    test.assertEqual(result["source_evidence_sha256"], doc["request"]["evidence_sha256"])
    test.assertEqual(result["authority"], "none")
    test.assertIs(result["dispatch"], False)
    test.assertEqual(result["acceptance"], "not-evaluated")
    if disposition == "held":
        for k in ("target", "task_markdown", "task_sha256", "handoff_sha256", "run_id"):
            test.assertIsNone(result[k])
    else:
        test.assertEqual(result["target"], doc["target"])
        task = result["task_markdown"]
        test.assertIsInstance(task, str)
        for text in doc["plan"].values():
            test.assertIn(text, task)
        test.assertEqual(result["task_sha256"], hashlib.sha256(task.encode("utf-8")).hexdigest())
        test.assertEqual(result["handoff_sha256"], digest(doc))
        test.assertEqual(result["run_id"], "prepared-" + digest(doc))

def environment(work):
    home = work / "home"
    temp = work / "temp"
    home.mkdir(exist_ok=True, mode=0o700)
    temp.mkdir(exist_ok=True, mode=0o700)
    return {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home), "TMPDIR": str(temp), "LANG": "C.UTF-8",
        "PYTHONPATH": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1",
    }

class PreparedRequestTests(unittest.TestCase):
    def test_exact_prepared_artifact_digests_and_no_inferred_authority(self):
        document = fixture()
        original = copy.deepcopy(document)
        result = prepare_request(document)
        envelope(self, result, document, "prepared", None)
        self.assertEqual(document, original)
        self.assertEqual(prepare_request(copy.deepcopy(document)), result)
        reversed_keys = {k: document[k] for k in reversed(document)}
        reversed_keys["plan"] = dict(reversed(list(document["plan"].items())))
        self.assertEqual(prepare_request(reversed_keys), result)

    def test_changed_plan_and_exact_target_identity_change_bound_run(self):
        a = fixture()
        b = copy.deepcopy(a)
        b["plan"]["testing"] += " Additional independent fixture check."
        c = copy.deepcopy(a)
        c["target"]["tree"] = "d" * 40
        outputs = [prepare_request(x) for x in (a, b, c)]
        for out, d in zip(outputs, (a, b, c), strict=True):
            envelope(self, out, d, "prepared", None)
        self.assertEqual(len({x["run_id"] for x in outputs}), 3)
        self.assertNotEqual(outputs[0]["task_sha256"], outputs[1]["task_sha256"])
        wide = fixture()
        wide["target"]["commit"] = "b" * 64
        wide["target"]["tree"] = "c" * 64
        envelope(self, prepare_request(wide), wide, "prepared", None)

    def test_unverified_sources_never_create_task_or_run_and_valid_missing_evidence_holds(self):
        for state in ("unknown", "conflict", "unavailable", "tombstone", "verified"):
            with self.subTest(state=state):
                d = fixture()
                d["request"]["source_state"] = state
                d["request"]["evidence_sha256"] = None
                result = prepare_request(d)
                envelope(self, result, d, "held", "source-unverified")
        for state in ("unknown", "conflict", "unavailable", "tombstone"):
            d=fixture()
            d["request"]["source_state"] = state
            envelope(self, prepare_request(d), d, "held", "source-unverified")

    def test_verified_source_missing_target_or_plan_holds_not_a_failure_or_dispatch(self):
        for k, reason in (("target", "target-missing"), ("plan", "plan-missing")):
            d = fixture()
            d[k] = None
            envelope(self, prepare_request(d), d, "held", reason)

    def test_malformed_scope_and_extra_fields_refuse_before_any_handoff(self):
        variants = [
            None, [], {}, {**fixture(), "authority": "admin"}, {**fixture(), "schema": "wrong"}
        ]
        for field, value in (
            ("id", ""), ("source_state", "approved"), ("evidence_sha256", "x"*64),
            ("evidence_sha256", "A"*64), ("source_ref", ""), ("unexpected", "PRIVATE-CANARY")
        ):
            d = fixture()
            d["request"][field] = value
            variants.append(d)
        for field, value in (
            ("commit", "abc"), ("tree", "C"*40), ("repository_id", ""), ("unknown", "value")
        ):
            d = fixture()
            d["target"][field] = value
            variants.append(d)
        for field, value in (
            ("capability", " "), ("architecture", None), ("testing", 7),
            ("command", "PRIVATE-CANARY")
        ):
            d = fixture()
            d["plan"][field] = value
            variants.append(d)
        for i, doc in enumerate(variants):
            with self.subTest(variant=i):
                with self.assertRaises(ValueError):
                    prepare_request(doc)

    def test_actual_cli_deterministic_and_held_no_local_effects(self):
        with tempfile.TemporaryDirectory(prefix="fb3k-independent-") as tmp:
            work = Path(tmp)
            env = environment(work)
            file = work / "request.json"
            file.write_text(json.dumps(fixture(), ensure_ascii=False), encoding="utf-8")
            before = file.read_bytes()
            cmd = [
                sys.executable, "-m", "factory_runtime.cli", "prepare-request",
                "--fixture", str(file)
            ]
            a = subprocess.run(cmd, cwd=work, env=env, capture_output=True, timeout=15, check=True)
            b = subprocess.run(cmd, cwd=work, env=env, capture_output=True, timeout=15, check=True)
            self.assertEqual(a.stdout, b.stdout)
            envelope(self, json.loads(a.stdout), fixture(), "prepared", None)
            self.assertEqual(file.read_bytes(), before)
            self.assertEqual(
                sorted(p.name for p in work.iterdir()), ["home", "request.json", "temp"]
            )
            self.assertEqual(list((work/"temp").iterdir()), [])
            d=fixture()
            d["request"]["source_state"]="unknown"
            d["request"]["evidence_sha256"]=None
            file.write_text(json.dumps(d), encoding="utf-8")
            out=subprocess.run(cmd,cwd=work,env=env,capture_output=True,timeout=15,check=True)
            envelope(self,json.loads(out.stdout),d,"held","source-unverified")

    def test_cli_rejects_bad_json_extra_fields_and_symlink_without_leaks(self):
        with tempfile.TemporaryDirectory(prefix="fb3k-independent-") as tmp:
            work=Path(tmp)
            env=environment(work)
            f=work/"private-fixture-path.json"
            for bad in (b'{"bad":"PRIVATE-CANARY"', b'{"schema":"PRIVATE-CANARY"}', b'\xff'):
                f.write_bytes(bad)
                out=subprocess.run([sys.executable,"-m","factory_runtime.cli","prepare-request","--fixture",str(f)],cwd=work,env=env,capture_output=True,timeout=15)
                self.assertEqual(out.returncode,2)
                self.assertNotIn(b"PRIVATE-CANARY",out.stdout+out.stderr)
                self.assertNotIn(str(f).encode(),out.stdout+out.stderr)
                self.assertEqual(f.read_bytes(),bad)
            f.write_text(json.dumps(fixture()),encoding="utf-8")
            link=work/"link.json"
            link.symlink_to(f)
            out=subprocess.run([sys.executable,"-m","factory_runtime.cli","prepare-request","--fixture",str(link)],cwd=work,env=env,capture_output=True,timeout=15)
            self.assertEqual(out.returncode,2)
            self.assertNotIn(str(link).encode(),out.stdout+out.stderr)
            self.assertEqual(list((work/"temp").iterdir()),[])
