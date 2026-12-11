"""The resumed Validator can locate bounded exact-head evidence without taking authority."""
from __future__ import annotations

import hashlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from factory_runtime.cli import main
from harness.run_record import SCHEMA

_RUN = "resume-fixture"
_BASE = "a" * 40
_HEAD = "b" * 40
_OLDER = "c" * 40
_VALIDATION = "validation"


def _digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def fixture(directory: Path, old: int = 0) -> Path:
    root = directory / _RUN
    root.mkdir()
    task = b"Recover the Validator's exact candidate evidence."
    (root / "TASK.md").write_bytes(task)
    _write(root / "harness.json", {
        "schema_version": SCHEMA, "run_id": _RUN, "resolved_commit": _BASE,
        "task_digest": _digest(task), "repository": str(directory),
        "tmux_socket": "factory-" + hashlib.sha256(str(root).encode()).hexdigest()[:20],
    })
    _write(root / "lifecycle-pr.json", {
        "head": _HEAD, "url": "https://github.com/example/project/pull/17",
        "expected_checks": ["verify/unit"],
    })
    for sub in ("validator", "orchestrator", "dialogue"):
        (root/sub).mkdir()
    (root/"validator/inbox.jsonl").write_text('{"text":"inbox-content-not-inlined"}\n')
    (root/"orchestrator/reports.jsonl").write_text('{"text":"raw-review-not-inlined"}\n')
    for index, head, status, code in [
        (0, _HEAD, "tests-passed", 0), (1, _HEAD, "tests-failed", 1),
        *((num+2, _OLDER, "tests-passed", 0) for num in range(old)),
    ]:
        attempt = root / _VALIDATION / f"{index:032x}"
        attempt.mkdir(parents=True)
        _write(attempt/"result.json", {
            "run": _RUN, "candidate": {"commit": head},
            "status": status, "exit_code": code, "acceptance": "not-evaluated",
            "finished_at": f"2026-01-10T12:00:{index:02}+00:00",
            "command": "retained-command-not-inlined",
            "example_provenance": "synthetic metadata" * 240,
        })
        (attempt/"output.log").write_text("full-test-output-not-inlined\n")
    return root


def _write(path: Path, value: object) -> None:
    path.write_text(json.dumps(value), encoding="utf-8")


def invoke(root: Path, *options: str, head: str = _HEAD) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(["validator-context", _RUN, "--runs", str(root.parent),
                     "--candidate", head, *options])
    return code, out.getvalue(), err.getvalue()


class TestValidatorContext(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = fixture(Path(scratch.name), old=2)

    def test_exact_candidate_and_real_raw_receipt_recovery(self) -> None:
        code, raw, err = invoke(self.root)
        self.assertEqual((code, err), (0, ""))
        packet = json.loads(raw)
        self.assertEqual(packet["tracked_candidate"], _HEAD)
        self.assertEqual(packet["acceptance"], "not-evaluated")
        for value in ("inbox-content-not-inlined", "raw-review-not-inlined",
                      "retained-command-not-inlined", "full-test-output-not-inlined", _OLDER):
            self.assertNotIn(value, raw)
        self.assertEqual(
            [(row["status"], row["exit_code"]) for row in packet["validation"]],
            [("tests-passed", 0), ("tests-failed", 1)],
        )
        for row in packet["validation"]:
            original = (self.root / row["result"]).read_bytes()
            parsed = json.loads(original)
            self.assertEqual(row["receipt_digest"], _digest(original))
            self.assertEqual(parsed["candidate"]["commit"], _HEAD)
            self.assertEqual(row["exit_code"], parsed["exit_code"])
            self.assertEqual(row["status"], parsed["status"])
            self.assertTrue((self.root / row["output"]).is_file())
        for item in ("validator/inbox.jsonl", "orchestrator/reports.jsonl"):
            self.assertEqual(packet["raw_context"][item], _digest((self.root / item).read_bytes()))
        self.assertEqual(invoke(self.root, "--expect-digest", packet["digest"]), (0, raw, ""))

    def test_changed_evidence_or_check_policy_is_not_reused(self) -> None:
        _, raw, _ = invoke(self.root)
        digest = json.loads(raw)["digest"]
        tracked = self.root/"lifecycle-pr.json"
        doc = json.loads(tracked.read_text())
        _write(tracked, {**doc, "expected_checks": ["verify/other"]})
        code, out, err = invoke(self.root, "--expect-digest", digest)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("retained context changed", err)
        _write(tracked, doc)
        with (self.root/"validator/inbox.jsonl").open("a") as stream:
            stream.write('{"text":"new review finding"}\n')
        code, out, err = invoke(self.root, "--expect-digest", digest)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("retained context changed", err)

    def test_terminal_transition_refuses_cached_context(self) -> None:
        _, raw, _ = invoke(self.root)
        _write(self.root/"lifecycle-terminal.json", {"outcome": "incomplete"})
        code, out, err = invoke(self.root, "--expect-digest", json.loads(raw)["digest"])
        self.assertEqual((code, out), (2, ""))
        self.assertIn("retained context changed", err)

    def test_stale_head_is_not_an_evidence_packet(self) -> None:
        code, out, err = invoke(self.root, head=_OLDER)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("does not match", err)

    def test_incomplete_or_symlinked_record_does_not_produce_a_packet(self) -> None:
        attempt = self.root / _VALIDATION / f"{0:032x}" / "result.json"
        content = attempt.read_bytes()
        attempt.unlink()
        code, out, err = invoke(self.root)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("validation is incomplete", err)
        outside = self.root.parent/"outside.json"
        outside.write_bytes(content)
        attempt.symlink_to(outside)
        code, out, _ = invoke(self.root)
        self.assertEqual((code, out), (2, ""))

    def test_validation_unavailable_before_materialization_is_not_a_pass(self) -> None:
        attempt = self.root / _VALIDATION / f"{0:032x}" / "result.json"
        record = json.loads(attempt.read_text())
        del record["candidate"]
        _write(attempt, {**record, "requested_commit": _HEAD, "exit_code": 70,
                         "status": "validation-unavailable"})
        code, raw, err = invoke(self.root)
        self.assertEqual((code, err), (0, ""))
        packet = json.loads(raw)
        row = packet["validation"][0]
        self.assertEqual((row["status"], row["exit_code"]), ("validation-unavailable", 70))
        self.assertFalse(row["materialized"])
        self.assertEqual(packet["acceptance"], "not-evaluated")

    def test_pending_notice_is_raw_and_non_authoritative(self) -> None:
        path = self.root/"validator/notices.jsonl"
        path.write_text('{"op":"post","id":"decision-owed","text":"do not recycle consent"}\n')
        code, raw, _ = invoke(self.root)
        self.assertEqual(code, 0)
        value = json.loads(raw)
        self.assertEqual(value["raw_context"]["validator/notices.jsonl"],
                         _digest(path.read_bytes()))
        self.assertEqual(value["acceptance"], "not-evaluated")
        self.assertNotIn("decision-owed", raw)
        path.write_text('{"op":"post"')
        code, out, err = invoke(self.root)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("incomplete retained", err)
