"""Independent public product routing CLI; strictly local synthetic fixture."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from factory_runtime.product_routing import resolve
from tests.test_independent_product_routing import assignment, case

ROOT = Path(__file__).resolve().parents[1]
SECRET = "synthetic-route-private-marker"


def execute(tmp_path: Path, args: list[str]):
    before = {p.name: p.lstat().st_mode for p in tmp_path.iterdir()}
    result = subprocess.run(
        [sys.executable, "-m", "factory_runtime.cli", "product-routing", *args],
        cwd=tmp_path,
        env={
            "HOME": str(tmp_path),
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONPATH": str(ROOT),
        },
        capture_output=True,
        timeout=8,
        check=False,
    )
    assert {p.name: p.lstat().st_mode for p in tmp_path.iterdir()} == before
    return result


def write(tmp_path: Path, document):
    path = tmp_path / ("fixture-" + SECRET + ".json")
    raw = json.dumps(document, ensure_ascii=False).encode()
    path.write_bytes(raw)
    return path, hashlib.sha256(raw).hexdigest()


def valid(tmp_path: Path, document):
    path, digest = write(tmp_path, document)
    result = execute(tmp_path, ["--fixture", str(path)])
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stderr == b""
    report = json.loads(result.stdout)
    assert report == resolve(document)
    assert report["authority"] == "none"
    assert report["dispatch"] is False
    assert report["send"] is False
    assert report["acceptance"] == "not-evaluated"
    return result.stdout, report


def refused(tmp_path: Path, args: list[str]):
    result = execute(tmp_path, args)
    assert result.returncode == 2, (result.returncode, result.stdout, result.stderr)
    assert result.stdout == b""
    assert json.loads(result.stderr) == {"error": "invalid-product-routing-fixture"}
    assert SECRET.encode() not in result.stderr
    assert str(tmp_path).encode() not in result.stderr


def test_resolved_parity_and_deterministic_dedup(tmp_path):
    doc = case(assignment(source_ref=SECRET))
    initial, report = valid(tmp_path, doc)
    assert report["status"] == "resolved"
    assert SECRET.encode() not in initial
    assert valid(tmp_path, doc)[0] == initial
    doc["prior_question_keys"] = [report["question_key"]]
    _, replay = valid(tmp_path, doc)
    assert replay["question_state"] == "already-recorded"
    assert replay["question_key"] == report["question_key"]


@pytest.mark.parametrize("status", ["unknown", "conflict"])
def test_valid_nonresolved_reports_are_rc_zero(tmp_path, status):
    records = (
        []
        if status == "unknown"
        else [assignment(), assignment(assignment_id="other-assignment", owner_id="other-person")]
    )
    _, report = valid(tmp_path, case(*records))
    assert report["status"] == status
    assert report["owner_id"] is None and report["question_key"] is None


@pytest.mark.parametrize(
    "raw",
    [
        b'{"schema":"bad"}',
        b'{"schema":"one","schema":"two"}',
        b'{"x":NaN}',
        b'{"x":Infinity}',
        b'{"x":-Infinity}',
        b'{"x":"\xff"}',
        b'{"x":"\\ud800"}',
        b" " * 65537,
    ],
)
def test_bad_document_sanitized(tmp_path, raw):
    path = tmp_path / ("invalid-" + SECRET)
    path.write_bytes(raw)
    refused(tmp_path, ["--fixture", str(path)])
    assert path.read_bytes() == raw


def test_regular_file_only_duplicate_and_exact_size_bound(tmp_path):
    path, pinned = write(tmp_path, case(assignment()))
    duplicate = tmp_path / "duplicate"
    duplicate.write_bytes(path.read_bytes())
    refused(tmp_path, ["--fixture", str(path), "--fixture", str(duplicate)])
    assert hashlib.sha256(path.read_bytes()).hexdigest() == pinned
    symlink = tmp_path / ("symlink-" + SECRET)
    symlink.symlink_to(path)
    fifo = tmp_path / ("fifo-" + SECRET)
    os.mkfifo(fifo)
    for bad in (symlink, fifo, tmp_path, tmp_path / ("missing-" + SECRET)):
        refused(tmp_path, ["--fixture", str(bad)])
    raw = path.read_bytes()
    path.write_bytes(raw + b" " * (65536 - len(raw)))
    assert execute(tmp_path, ["--fixture", str(path)]).returncode == 0
    path.write_bytes(path.read_bytes() + b" ")
    refused(tmp_path, ["--fixture", str(path)])


def test_malformed_syntax_has_no_read_and_no_output(tmp_path):
    fifo = tmp_path / ("fifo-" + SECRET)
    os.mkfifo(fifo)
    for args in ([], [str(fifo)], ["--fixtur", str(fifo)], ["--other", str(fifo)]):
        result = execute(tmp_path, args)
        assert result.returncode == 2
        assert result.stdout == b""
