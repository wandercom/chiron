"""Portable CLI controls for a caller-selected, nonauthoritative receipt."""

import hashlib
import json
import os
import sqlite3

import pytest

from factory_runtime import review_scan
from factory_runtime.cli import main
from factory_runtime.review_kindex import kindex_context
from tests.arch_scan_support import (
    blob_id,
    commit_all,
    default_policy_obj,
    git_text,
    init_repo,
    tree_id,
    write_files,
    write_policy,
)

ANCHOR = ".rule-review/rules/arch.json"
SOURCE = "src/ui/app.ts"
UNSELECTED = "src/ui/unselected.ts"
GIT_BODY = '// café ☃\nimport { client } from "../db/client";\n'.encode()
SPECIFIER = b'"../db/client"'
SCHEMA = "kindex.selected_evidence_manifest/1"
EVAL = "2026-01-02T03:04:05.123456Z"
IDS = ("00000000-0000-0000-0000-000000000001", "00000000-0000-0000-0000-000000000002")
NODE = r'inert-node \"{[}] never emitted'


def _json(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _frame(ids=IDS, *, node=NODE):
    return {
        "schema": SCHEMA,
        "status": "complete",
        "evaluated_at": EVAL,
        "requested_count": len(ids),
        "entries": [
            {
                "evidence_id": uid,
                "node_id": node,
                "start_byte": 3,
                "end_byte": 9,
                "source_sha256": _sha(b"unrelated synthetic source"),
                "metadata_sha256": _sha(b"unrelated synthetic provenance"),
                "span_sha256": _sha(b"unrelated span"),
            }
            for uid in sorted(ids)
        ],
    }


def _wire(frame, *, digest=None):
    payload_digest = _sha(_json(frame)) if digest is None else digest
    return _json({**frame, "manifest_sha256": payload_digest}), payload_digest


def _flags(path, ids=IDS):
    return ["--kindex-manifest", str(path), *[
        token for uid in ids for token in ("--kindex-evidence-id", uid)
    ]]


@pytest.fixture
def fixture_review(tmp_path):
    repo = tmp_path / "fixture"
    init_repo(repo, home=tmp_path)
    arch, pin = write_policy(tmp_path / "arch.json", default_policy_obj())
    write_files(repo, {
        ANCHOR: arch.read_bytes(), SOURCE: "export const empty = 1;\n",
        UNSELECTED: "export const empty = 2;\n", "src/db/client.ts": "export const client = 1;\n",
    })
    base = commit_all(repo, "synthetic base", home=tmp_path)
    write_files(repo, {SOURCE: GIT_BODY, UNSELECTED: GIT_BODY})
    head = commit_all(repo, "synthetic head", home=tmp_path)
    return repo, base, head, [
        "review-scan", "--mode", "pr", "--repo", str(repo), "--repo-id", "local",
        "--base", base, "--expect-merge-base", base, "--head", head, "--path", SOURCE,
        "--policy", str(arch), "--policy-sha256", pin, "--anchor-path", ANCHOR,
        "--anchor-blob", blob_id(repo, base, ANCHOR, home=tmp_path), "--anchor-sha256", pin,
    ]


def _invoke(capsys, argv):
    assert main(argv) == 0
    out = capsys.readouterr()
    assert not out.err and out.out.endswith("\n") and out.out.count("\n") == 1
    return out.out


def _payload(out):
    packet = json.loads(out)
    assert packet.pop("packet_digest") == "sha256:" + _sha(_json(packet))
    return packet


def test_captured_attachment_preserves_exact_git_and_policy_evidence(
    fixture_review, tmp_path, capsys, monkeypatch,
):
    repo, base, head, argv = fixture_review
    wire, pin = _wire(_frame())
    receipt = tmp_path / "manifest.json"
    receipt.write_bytes(wire + b"\n")
    fake_home = tmp_path / "fake-home"
    fake_graph = fake_home / ".kindex" / "only-a-test-sentinel"
    fake_graph.parent.mkdir(parents=True)
    fake_graph.write_bytes(b"no actual graph")
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("XDG_DATA_HOME", str(fake_home))
    before_names = sorted(p.relative_to(fake_home) for p in fake_home.rglob("*"))
    before_ref = git_text(repo, ["rev-parse", "HEAD"], home=tmp_path)

    def forbidden_graph_access(*args, **kwargs):
        pytest.fail("the local receipt must not open a graph connection")

    monkeypatch.setattr(sqlite3, "connect", forbidden_graph_access)
    without_raw = _invoke(capsys, argv)
    without = _payload(without_raw)
    assert "kindex_context" not in without
    raw = _invoke(capsys, argv + _flags(receipt, IDS[::-1]))
    attached = _payload(raw)
    assert attached.pop("kindex_context") == {"status": "captured", "manifest_sha256": pin}
    assert attached == without
    assert attached["disposition"] == "report-only"
    assert attached["subject"] == {
        "repo_id": "local", "base": base, "merge_base": base, "head": head,
        "base_tree": tree_id(repo, base, home=tmp_path),
        "merge_base_tree": tree_id(repo, base, home=tmp_path),
        "head_tree": tree_id(repo, head, home=tmp_path), "paths": [SOURCE],
    }
    architecture = attached["lenses"]["architecture"]
    finding, = architecture["findings"]
    assert finding["status"] == "new" and finding["head_selected"]
    assert architecture["omitted_findings"] == 1
    assert finding["head"]["commit"] == head
    assert finding["head"]["tree"] == tree_id(repo, head, home=tmp_path)
    occurrence, = finding["head"]["occurrences"]
    assert occurrence["path"] == SOURCE
    assert occurrence["blob"] == blob_id(repo, head, SOURCE, home=tmp_path)
    start = GIT_BODY.index(SPECIFIER)
    assert occurrence["span"]["start_byte"] == start
    assert occurrence["span"]["end_byte"] == start + len(SPECIFIER)
    assert occurrence["span_sha256"] == "sha256:" + _sha(SPECIFIER)
    assert "kindex_context" not in attached["policy"]
    assert all(value not in raw for value in (*IDS, "inert-node", str(receipt)))
    assert before_ref == head == git_text(repo, ["rev-parse", "HEAD"], home=tmp_path)
    assert sorted(p.relative_to(fake_home) for p in fake_home.rglob("*")) == before_names
    assert fake_graph.read_bytes() == b"no actual graph"
    assert receipt.read_bytes() == wire + b"\n"


@pytest.mark.parametrize("fault", [
    "incomplete", "short-selection", "wrong-selection", "unsorted-entries", "duplicate-selection",
    "stale-source-hash", "stale-metadata-hash", "empty-span", "duplicate-key",
    "noncanonical-frame", "multiple-lfs", "missing-file", "repeated-single-option",
])
def test_unavailable_or_inconsistent_receipt_is_only_unknown(tmp_path, fault):
    repo = tmp_path / "fixture"
    repo.mkdir()
    receipt = tmp_path / "manifest.json"
    frame = _frame()
    _, original_digest = _wire(frame)
    selection = list(IDS)
    options = {"--kindex-manifest": [str(receipt)], "--kindex-evidence-id": selection}
    if fault == "incomplete":
        frame["status"] = "partial"
    elif fault == "short-selection":
        selection.pop()
    elif fault == "wrong-selection":
        selection[1] = "00000000-0000-0000-0000-000000000003"
    elif fault == "unsorted-entries":
        frame["entries"].reverse()
    elif fault == "duplicate-selection":
        selection[1] = selection[0]
    elif fault in ("stale-source-hash", "stale-metadata-hash"):
        key = "source_sha256" if fault == "stale-source-hash" else "metadata_sha256"
        frame["entries"][0][key] = _sha(b"different synthetic provenance")
    elif fault == "empty-span":
        frame["entries"][0]["end_byte"] = frame["entries"][0]["start_byte"]
    elif fault == "repeated-single-option":
        options["--kindex-manifest"].append(str(receipt))
    wire, _ = _wire(frame, digest=original_digest if fault.startswith("stale-") else None)
    if fault == "duplicate-key":
        wire = wire.replace(b'"status":"complete"', b'"status":"complete","status":"complete"')
    elif fault == "noncanonical-frame":
        wire = b" " + wire
    elif fault == "multiple-lfs":
        wire += b"\n\n"
    if fault != "missing-file":
        receipt.write_bytes(wire)
    assert kindex_context(repo, options) == {"status": "unknown"}


@pytest.mark.parametrize("location", ["inside", "leaf-symlink", "hardlink", "external-regular"])
def test_receipt_requires_a_single_link_regular_file_outside_store(tmp_path, location):
    repo = tmp_path / "fixture"
    repo.mkdir()
    external = tmp_path / "manifest.json"
    wire, pin = _wire(_frame())
    external.write_bytes(wire)
    receipt = tmp_path / "linked.json"
    if location == "inside":
        receipt = repo / external.name
        receipt.write_bytes(wire)
    elif location == "leaf-symlink":
        receipt.symlink_to(external)
    elif location == "hardlink":
        os.link(external, receipt)
    else:
        receipt = external
    options = {"--kindex-manifest": [str(receipt)], "--kindex-evidence-id": list(IDS)}
    expected = {"status": "captured", "manifest_sha256": pin}
    assert kindex_context(repo, options) == (
        expected if location == "external-regular" else {"status": "unknown"}
    )


@pytest.mark.parametrize(("at", "max_age", "captured"), [
    (EVAL, "0", True),
    ("2026-01-02T03:05:05.123456Z", "60", True),
    ("2026-01-02T03:05:05.123457Z", "60", False),
    ("2026-01-02T03:04:05.123455Z", "60", False),
    (EVAL, None, False),
])
def test_explicit_age_window_is_inclusive_and_never_implied(tmp_path, at, max_age, captured):
    repo = tmp_path / "fixture"
    repo.mkdir()
    receipt = tmp_path / "manifest.json"
    wire, pin = _wire(_frame())
    receipt.write_bytes(wire)
    options = {
        "--kindex-manifest": [str(receipt)], "--kindex-evidence-id": list(IDS),
        "--kindex-as-of": [at],
    }
    if max_age is not None:
        options["--kindex-max-age-seconds"] = [max_age]
    expected = {"status": "captured", "manifest_sha256": pin} if captured else {"status": "unknown"}
    assert kindex_context(repo, options) == expected


def test_receipt_body_and_selection_limits(tmp_path):
    repo = tmp_path / "fixture"
    repo.mkdir()
    receipt = tmp_path / "manifest.json"
    ids = [f"00000000-0000-0000-0000-{i:012d}" for i in range(1, 14)]
    options = {"--kindex-manifest": [str(receipt)], "--kindex-evidence-id": ids[:12]}
    frame = _frame(ids[:12])
    wire, _ = _wire(frame)
    frame["entries"][0]["node_id"] += "a" * (8192 - len(wire))
    wire, pin = _wire(frame)
    assert len(wire) == 8192
    receipt.write_bytes(wire + b"\n")
    assert kindex_context(repo, options) == {"status": "captured", "manifest_sha256": pin}
    frame["entries"][0]["node_id"] += "b"
    wire, _ = _wire(frame)
    assert len(wire) == 8193
    receipt.write_bytes(wire)
    assert kindex_context(repo, options) == {"status": "unknown"}
    wire, _ = _wire(_frame(ids))
    assert len(wire) < 8192
    receipt.write_bytes(wire)
    options["--kindex-evidence-id"] = ids
    assert kindex_context(repo, options) == {"status": "unknown"}


def test_one_lf_counts_toward_outbound_limit_and_cannot_change_base_packet(
    fixture_review, tmp_path, capsys, monkeypatch,
):
    _, _, _, argv = fixture_review
    receipt = tmp_path / "manifest.json"
    wire, _ = _wire(_frame())
    receipt.write_bytes(wire)
    baseline = _invoke(capsys, argv)
    attached = _invoke(capsys, argv + _flags(receipt))
    limit = len(attached.encode())
    assert len(baseline.encode()) < limit
    monkeypatch.setattr(review_scan, "_OUTPUT_LIMIT", limit)
    assert _invoke(capsys, argv + _flags(receipt)) == attached
    monkeypatch.setattr(review_scan, "_OUTPUT_LIMIT", limit - 1)
    assert _invoke(capsys, argv + _flags(receipt)) == baseline
    monkeypatch.setattr(review_scan, "_OUTPUT_LIMIT", len(baseline.encode()) - 1)
    assert main(argv + _flags(receipt)) == 2
    out = capsys.readouterr()
    assert not out.out and out.err == "factory review-scan refused (report-limit)\n"


def test_receipt_cannot_supply_or_override_git_policy_pins(fixture_review, tmp_path, capsys):
    _, _, _, argv = fixture_review
    receipt = tmp_path / "manifest.json"
    wire, _ = _wire(_frame())
    receipt.write_bytes(wire)
    argv[argv.index("--anchor-sha256") + 1] = _sha(b"not the merge-base anchor")
    assert main(argv + _flags(receipt)) == 2
    out = capsys.readouterr()
    assert not out.out and receipt.name not in out.err
    assert out.err == "factory review-scan refused (anchor-mismatch)\n"
