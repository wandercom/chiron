"""Independent fake-only unattended helper regressions for published v0.8.31."""

import contextlib
import json
import os
import select
import subprocess
import sys
from pathlib import Path

import pytest

from factory_runtime import isolation
from harness import lane_kindex

PENDING = b"synthetic-parent-stdin\n"
TOOLS = ["add", "kinbase_sync", "kinbase_explain", "search", "scope_info"]

KIN = r"""
from pathlib import Path
import json,os,select,sys
ready=select.select([0],[],[],0.05)[0]
if ready:
    data=os.read(0,4096)
    observed="eof" if not data else data.hex()
else:
    observed="open"
log=Path(sys.argv[0]).parent/"calls.jsonl"
with log.open("a",encoding="utf8") as out:
    out.write(json.dumps({"argv":sys.argv[1:],"stdin":observed})+"\n")
if sys.argv[1]=="--version":
    print("kin 0.48.1 (Kindex)")
else:
    (Path(os.environ["KIN_PROJECT_PATH"])/".kin/local/kindex").mkdir(parents=True,exist_ok=True)
    if sys.argv[1]=="kinbase":
        print(json.dumps({"imported":7,"quarantined":0}))
    else:
        print("Import complete: 3 created, 0 updated")
"""
MCP = r"""
from pathlib import Path
import json,sys
repo=sys.argv[sys.argv.index("--repo")+1]
log=Path(sys.argv[0]).parent/"protocol.jsonl"
for line in sys.stdin:
    msg=json.loads(line)
    method=msg["method"]
    with log.open("a",encoding="utf8") as out:out.write(json.dumps(msg)+"\n")
    if "id" not in msg:continue
    if method=="initialize":
        result={"protocolVersion":"2025-06-18","capabilities":{}}
    elif method=="tools/list":
        result={"tools":[{"name":k,"inputSchema":{}} for k in
                         ["add","kinbase_sync","kinbase_explain","search","scope_info"]]}
    elif method=="tools/call":
        assert msg["params"]=={"name":"scope_info","arguments":{}}
        result={"structuredContent":{"result":{"ok":True,"repo":repo,
                "data_dir":repo+"/.kin/local/kindex","kinbase_submissions_allowed":False}}}
    else:raise SystemExit(91)
    print(json.dumps({"jsonrpc":"2.0","id":msg["id"],"result":result}),flush=True)
"""
NOINPUT = r"""
import os,select,sys
if select.select([0],[],[],0.05)[0]:
    got=os.read(0,4096)
    print("EOF" if not got else got.hex())
else:
    print("OPEN")
print("synthetic diagnostic",file=sys.stderr)
"""
BYTES = r"""
import sys
sys.stdout.buffer.write(sys.stdin.buffer.read())
sys.stderr.buffer.write(b"diagnostic\xff")
"""


def fake(path, body):
    path.write_text("#!" + sys.executable + "\n" + body, encoding="utf8")
    path.chmod(0o700)
    return path


@contextlib.contextmanager
def inherited_pipe(pending):
    # The write end remains open throughout, so an inherited empty pipe would
    # not be EOF; fake child select is bounded rather than hanging the test.
    saved = os.dup(0)
    rd, wr = os.pipe()
    try:
        if pending:
            os.write(wr, pending)
        os.dup2(rd, 0)
        os.close(rd)
        yield
    finally:
        os.dup2(saved, 0)
        os.close(saved)
        os.close(wr)


def unconsumed():
    return os.read(0, 4096) if select.select([0], [], [], 0)[0] else b""


def lines(path):
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


def fixture(root, monkeypatch):
    bins = root / "fake-bin"
    bins.mkdir()
    kin = fake(bins / "kin", KIN)
    lite = fake(bins / "kindex-lite", MCP)
    monkeypatch.setenv("FACTORY_KINDEX_LITE_BIN", str(lite))
    repo = root / "repo"
    home = root / "home"
    seed = root / "seed.jsonl"
    (repo / ".kin/events").mkdir(parents=True)
    (repo / ".kin/knowledge.jsonl").write_text('{"title":"synthetic knowledge"}\n')
    (repo / ".kin/events/evidence.json").write_text('{"synthetic":true}\n')
    seed.write_text('{"title":"synthetic seed"}\n')
    return kin, lite, repo, home, seed


@pytest.mark.parametrize("pending", [b"", PENDING])
def test_version_actual_eof_preserves_parent_pipe(tmp_path, monkeypatch, pending):
    kin, _, _, _, _ = fixture(tmp_path, monkeypatch)
    with inherited_pipe(pending):
        assert lane_kindex._version(kin) == "0.48.1"
        remaining = unconsumed()
    assert lines(kin.parent / "calls.jsonl") == [{"argv": ["--version"], "stdin": "eof"}]
    assert remaining == pending


@pytest.mark.parametrize(
    "error", [subprocess.TimeoutExpired("fake-version", 10), OSError("synthetic spawn")]
)
def test_version_typed_failure_and_one_finite_call(tmp_path, monkeypatch, error):
    kin, _, _, _, _ = fixture(tmp_path, monkeypatch)
    calls = []

    def failed(argv, **kw):
        calls.append((argv, kw))
        raise error

    monkeypatch.setattr(lane_kindex.subprocess, "run", failed)
    with pytest.raises(SystemExit, match="lane-kindex: cannot read the Kindex version"):
        lane_kindex._version(kin)
    assert len(calls) == 1 and calls[0][0] == [str(kin), "--version"]
    assert calls[0][1]["timeout"] == 10
    assert calls[0][1]["stdin"] == subprocess.DEVNULL


@pytest.mark.parametrize("pending", [b"", PENDING])
def test_actual_three_loads_eof_and_mcp_conversation(tmp_path, monkeypatch, pending):
    kin, lite, repo, home, seed = fixture(tmp_path, monkeypatch)
    # Separate _version control prevents prior version call masking a load-site
    # stdin failure by draining the same synthetic parent pipe first.
    monkeypatch.setattr(lane_kindex, "_version", lambda path: "0.48.1")
    with inherited_pipe(pending):
        result = lane_kindex.prepare(repo, home, seed)
        remaining = unconsumed()
    calls = lines(kin.parent / "calls.jsonl")
    assert [c["argv"][0] for c in calls] == ["import", "import", "kinbase"]
    assert all(c["stdin"] == "eof" for c in calls)
    assert remaining == pending
    assert result["imported_nodes"] == 3
    assert result["seed"]["imported"] == 3
    assert result["kinbase"]["imported"] == 7
    assert result["kinbase_submissions_allowed"] is False
    assert set(result["tools"]) == set(TOOLS)
    assert Path(result["mcp_server"]["command"]) == lite
    assert lines(kin.parent / "protocol.jsonl")[0]["method"] == "initialize"
    assert [m["method"] for m in lines(kin.parent / "protocol.jsonl")] == [
        "initialize",
        "notifications/initialized",
        "tools/list",
        "tools/call",
    ]
    assert (home / ".factory-lane-kindex").exists()
    with inherited_pipe(PENDING):
        again = lane_kindex.prepare(repo, home, seed)
        assert unconsumed() == PENDING
    assert again["relaunch"] is True
    assert lines(kin.parent / "calls.jsonl") == calls


@pytest.mark.parametrize("ordinal", [1, 2, 3])
@pytest.mark.parametrize(
    "error", [subprocess.TimeoutExpired("fake-load", 60), OSError("synthetic spawn")]
)
def test_load_typed_refusal_cleanup_no_retry(tmp_path, monkeypatch, ordinal, error):
    kin, _, repo, home, seed = fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(lane_kindex, "_version", lambda path: "0.48.1")
    original = {
        p: p.read_bytes()
        for p in [seed, repo / ".kin/knowledge.jsonl", repo / ".kin/events/evidence.json"]
    }
    calls = []
    real_run = subprocess.run

    def forced(argv, **kw):
        assert argv[0] == str(kin)
        calls.append((argv, kw))
        if len(calls) == ordinal:
            # A fake interrupted child could already have created its local store.
            (repo / ".kin/local/kindex").mkdir(parents=True, exist_ok=True)
            raise error
        return real_run(argv, **kw)

    monkeypatch.setattr(lane_kindex.subprocess, "run", forced)
    with inherited_pipe(PENDING):
        with pytest.raises(SystemExit, match=r"lane-kindex: loading .* failed:"):
            lane_kindex.prepare(repo, home, seed)
        assert unconsumed() == PENDING
    assert len(calls) == ordinal
    assert all(c[1]["timeout"] == 60 and c[1]["stdin"] == subprocess.DEVNULL for c in calls)
    assert not home.exists()
    assert not (repo / ".kin/local").exists()
    assert all(p.read_bytes() == raw for p, raw in original.items())
    assert not (kin.parent / "protocol.jsonl").exists()


def sandbox(root, monkeypatch):
    # This is a harmless fake wrapper, never the real macOS kernel mechanism.
    wrapper = root / "fake-sandbox"
    wrapper.write_text('#!/bin/sh\nshift 2\nexec "$@"\n')
    wrapper.chmod(0o700)
    monkeypatch.setattr(isolation.platform, "system", lambda: "Darwin")
    return isolation.MacOSSandbox(wrapper, timeout_seconds=7)


@pytest.mark.parametrize("pending", [b"", PENDING])
def test_sandbox_no_input_actual_eof_and_parent_pipe(tmp_path, monkeypatch, pending):
    box = sandbox(tmp_path, monkeypatch)
    with inherited_pipe(pending):
        result = box.run([sys.executable, "-c", NOINPUT], cwd=tmp_path, writable_paths=(tmp_path,))
        remaining = unconsumed()
    assert result.returncode == 0
    assert result.stdout == "EOF\n"
    assert result.stderr == "synthetic diagnostic\n"
    assert remaining == pending
    assert not list(tmp_path.glob(".factory-sandbox-*.sb"))


@pytest.mark.parametrize("given", [b"", b"\x00\xff\x80\nsynthetic"])
def test_sandbox_explicit_binary_including_empty_retains_bytes(tmp_path, monkeypatch, given):
    box = sandbox(tmp_path, monkeypatch)
    with inherited_pipe(PENDING):
        result = box.run(
            [sys.executable, "-c", BYTES],
            cwd=tmp_path,
            writable_paths=(tmp_path,),
            stdin_bytes=given,
        )
        assert unconsumed() == PENDING
    assert result.returncode == 0
    assert result.stdout == given.decode("utf8", errors="replace")
    assert result.stderr == "diagnostic\ufffd"
    assert not list(tmp_path.glob(".factory-sandbox-*.sb"))


@pytest.mark.parametrize(
    "error", [subprocess.TimeoutExpired("fake-isolation", 7), OSError("synthetic spawn")]
)
def test_sandbox_typed_failure_cleanup_and_existing_deadline(tmp_path, monkeypatch, error):
    box = sandbox(tmp_path, monkeypatch)
    calls = []

    def forced(argv, **kw):
        assert Path(argv[2]).is_file()
        calls.append((argv, kw))
        raise error

    monkeypatch.setattr(isolation.subprocess, "run", forced)
    with pytest.raises(isolation.IsolationError, match="isolated process execution failed:"):
        box.run([sys.executable, "-c", NOINPUT], cwd=tmp_path, writable_paths=(tmp_path,))
    assert len(calls) == 1
    assert calls[0][1]["timeout"] == 7
    assert calls[0][1]["stdin"] == subprocess.DEVNULL
    assert not list(tmp_path.glob(".factory-sandbox-*.sb"))
