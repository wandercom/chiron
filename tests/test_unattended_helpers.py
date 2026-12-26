"""Independent fake-only unattended helper regressions for published v0.8.31."""

import contextlib
import json
import os
import platform
import select
import subprocess
import sys
import time
from pathlib import Path

import pytest

from factory_runtime import isolation

PENDING = b"synthetic-parent-stdin\n"
TOOLS = ["add", "kinbase_sync", "kinbase_explain", "search", "scope_info"]

KIN = r"""
from pathlib import Path
import json,os,select,sys,time
ready=select.select([0],[],[],0.05)[0]
if ready:
    data=os.read(0,4096)
    observed="eof" if not data else data.hex()
else:
    observed="open"
log=Path(sys.argv[0]).parent/"calls.jsonl"
ordinal=len(log.read_text().splitlines()) if log.exists() else 0
with log.open("a",encoding="utf8") as out:
    out.write(json.dumps({"argv":sys.argv[1:],"stdin":observed,"pid":os.getpid()})+"\n")
control=log.with_name("control.json")
if control.exists():
    fault=json.loads(control.read_text())
    if fault["mode"]=="spawn" and ordinal==fault["ordinal"]-1:
        Path(sys.argv[0]).chmod(0o600)
    if fault["mode"]=="timeout" and ordinal==fault["ordinal"]:
        if ordinal:
            (Path(os.environ["KIN_PROJECT_PATH"])/".kin/local/kindex").mkdir(parents=True,exist_ok=True)
        time.sleep(12 if ordinal==0 else 65)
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
print(sys.stdin.buffer.read().hex())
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


def fixture(root):
    bins = root / "fake-bin"
    bins.mkdir()
    kin = fake(bins / "kin", KIN)
    lite = fake(bins / "kindex-lite", MCP)
    repo = root / "repo"
    home = root / "home"
    seed = root / "seed.jsonl"
    (repo / ".kin/events").mkdir(parents=True)
    (repo / ".kin/knowledge.jsonl").write_text('{"title":"synthetic knowledge"}\n')
    (repo / ".kin/events/evidence.json").write_text('{"synthetic":true}\n')
    seed.write_text('{"title":"synthetic seed"}\n')
    return kin, lite, repo, home, seed


def prepare(lite, repo, home, seed=None):
    script = Path(__file__).resolve().parents[1] / "harness/lane_kindex.py"
    argv = [sys.executable, str(script), "prepare", "--repo", str(repo), "--home", str(home)]
    if seed is not None:
        argv += ["--seed", str(seed)]
    env = {
        "HOME": str(repo.parent),
        "PATH": "/usr/bin:/bin",
        "FACTORY_KINDEX_LITE_BIN": str(lite),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    return subprocess.run(argv, env=env, capture_output=True, text=True, timeout=75, check=False)


def assert_terminated(pid):
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def assert_refused(result, prefix):
    assert result.returncode != 0
    assert not result.stdout
    assert prefix in result.stderr


@pytest.mark.parametrize("pending", [b"", PENDING])
def test_version_actual_eof_preserves_parent_pipe(tmp_path, pending):
    kin, lite, repo, home, _ = fixture(tmp_path)
    (repo / ".kin/knowledge.jsonl").unlink()
    (repo / ".kin/events/evidence.json").unlink()
    (repo / ".kin/events").rmdir()
    with inherited_pipe(pending):
        result = prepare(lite, repo, home)
        remaining = unconsumed()
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["kindex_version"] == "0.48.1"
    calls = lines(kin.parent / "calls.jsonl")
    assert [(c["argv"], c["stdin"]) for c in calls] == [(["--version"], "eof")]
    assert remaining == pending


@pytest.mark.parametrize("mode", ["timeout", "spawn"])
def test_version_typed_failure_and_one_finite_call(tmp_path, mode):
    kin, lite, repo, home, seed = fixture(tmp_path)
    if mode == "spawn":
        kin.write_text("#!/nonexistent-synthetic-interpreter\n")
    else:
        (kin.parent / "control.json").write_text(json.dumps({"mode": mode, "ordinal": 0}))
    start = time.monotonic()
    with inherited_pipe(PENDING):
        result = prepare(lite, repo, home, seed)
        assert unconsumed() == PENDING
    elapsed = time.monotonic() - start
    assert_refused(result, "lane-kindex: cannot read the Kindex version")
    calls = lines(kin.parent / "calls.jsonl")
    if mode == "timeout":
        assert len(calls) == 1 and calls[0]["argv"] == ["--version"]
        assert calls[0]["stdin"] == "eof"
        assert "timed out after 10 seconds" in result.stderr
        assert 9 <= elapsed < 15
        assert_terminated(calls[0]["pid"])
    else:
        assert not calls
    assert not home.exists()
    assert not (kin.parent / "protocol.jsonl").exists()


@pytest.mark.parametrize("pending", [b"", PENDING])
def test_actual_three_loads_eof_and_mcp_conversation(tmp_path, pending):
    kin, lite, repo, home, seed = fixture(tmp_path)
    with inherited_pipe(pending):
        result = prepare(lite, repo, home, seed)
        remaining = unconsumed()
    assert result.returncode == 0, result.stderr
    result = json.loads(result.stdout)
    calls = lines(kin.parent / "calls.jsonl")
    assert [c["argv"][0] for c in calls] == ["--version", "import", "import", "kinbase"]
    assert all(c["stdin"] == "eof" for c in calls)
    assert remaining == pending
    assert result["imported_nodes"] == 3
    assert result["seed"]["imported"] == 3
    assert result["kinbase"]["imported"] == 7
    assert result["kinbase_submissions_allowed"] is False
    assert set(result["tools"]) == set(TOOLS)
    assert Path(result["mcp_server"]["command"]) == lite
    methods = ["initialize", "notifications/initialized", "tools/list", "tools/call"]
    assert [m["method"] for m in lines(kin.parent / "protocol.jsonl")] == methods
    assert (home / ".factory-lane-kindex").exists()
    with inherited_pipe(PENDING):
        again = prepare(lite, repo, home, seed)
        assert unconsumed() == PENDING
    assert again.returncode == 0, again.stderr
    assert json.loads(again.stdout)["relaunch"] is True
    all_calls = lines(kin.parent / "calls.jsonl")
    assert all_calls[:-1] == calls
    assert all_calls[-1]["argv"] == ["--version"] and all_calls[-1]["stdin"] == "eof"
    assert [m["method"] for m in lines(kin.parent / "protocol.jsonl")] == methods * 2


@pytest.mark.parametrize("ordinal", [1, 2, 3])
@pytest.mark.parametrize("mode", ["timeout", "spawn"])
def test_load_typed_refusal_cleanup_no_retry(tmp_path, ordinal, mode):
    kin, lite, repo, home, seed = fixture(tmp_path)
    (kin.parent / "control.json").write_text(json.dumps({"mode": mode, "ordinal": ordinal}))
    original = {
        p: p.read_bytes()
        for p in [seed, repo / ".kin/knowledge.jsonl", repo / ".kin/events/evidence.json"]
    }
    start = time.monotonic()
    with inherited_pipe(PENDING):
        result = prepare(lite, repo, home, seed)
        assert unconsumed() == PENDING
    elapsed = time.monotonic() - start
    assert_refused(result, "lane-kindex: loading ")
    assert "failed:" in result.stderr
    calls = lines(kin.parent / "calls.jsonl")
    expected = ["--version", "import", "import", "kinbase"]
    assert [c["argv"][0] for c in calls] == expected[: ordinal + (mode == "timeout")]
    assert all(c["stdin"] == "eof" for c in calls)
    if mode == "timeout":
        assert "timed out after 60 seconds" in result.stderr
        assert 59 <= elapsed < 70
        assert_terminated(calls[-1]["pid"])
    else:
        assert not os.access(kin, os.X_OK)
    assert not home.exists()
    assert not (repo / ".kin/local").exists()
    assert all(p.read_bytes() == raw for p, raw in original.items())
    assert not (kin.parent / "protocol.jsonl").exists()


DARWIN = pytest.mark.skipif(platform.system() != "Darwin", reason="actual macOS constructor")


def sandbox(root):
    # This is a harmless fake wrapper, never the real macOS kernel mechanism.
    wrapper = root / "fake-sandbox"
    wrapper.write_text('#!/bin/sh\nshift 2\nexec "$@"\n')
    wrapper.chmod(0o700)
    return isolation.MacOSSandbox(wrapper, timeout_seconds=7)


@DARWIN
@pytest.mark.parametrize("pending", [b"", PENDING])
def test_sandbox_no_input_actual_eof_and_parent_pipe(tmp_path, pending):
    box = sandbox(tmp_path)
    with inherited_pipe(pending):
        result = box.run([sys.executable, "-c", NOINPUT], cwd=tmp_path, writable_paths=(tmp_path,))
        remaining = unconsumed()
    assert result.returncode == 0
    assert result.stdout == "EOF\n"
    assert result.stderr == "synthetic diagnostic\n"
    assert remaining == pending
    assert not list(tmp_path.glob(".factory-sandbox-*.sb"))


@DARWIN
@pytest.mark.parametrize("given", [b"", b"\x00\xff\x80\nsynthetic"])
def test_sandbox_explicit_binary_including_empty_retains_bytes(tmp_path, given):
    box = sandbox(tmp_path)
    with inherited_pipe(PENDING):
        result = box.run(
            [sys.executable, "-c", BYTES],
            cwd=tmp_path,
            writable_paths=(tmp_path,),
            stdin_bytes=given,
        )
        assert unconsumed() == PENDING
    assert result.returncode == 0
    assert result.stdout == given.hex() + "\n"
    assert result.stderr == "diagnostic\ufffd"
    assert not list(tmp_path.glob(".factory-sandbox-*.sb"))


@DARWIN
@pytest.mark.parametrize("mode", ["timeout", "spawn"])
def test_sandbox_typed_failure_cleanup_and_existing_deadline(tmp_path, mode):
    box = sandbox(tmp_path)
    pid_file = tmp_path / "fixture-child-pid"
    if mode == "spawn":
        (tmp_path / "fake-sandbox").write_text("#!/nonexistent-synthetic-interpreter\n")
    child = (
        "import os,sys,time;from pathlib import Path;"
        "Path(sys.argv[1]).write_text(str(os.getpid()));time.sleep(9)"
    )
    start = time.monotonic()
    with inherited_pipe(PENDING):
        with pytest.raises(
            isolation.IsolationError, match="isolated process execution failed:"
        ) as error:
            box.run(
                [sys.executable, "-c", child, str(pid_file)],
                cwd=tmp_path,
                writable_paths=(tmp_path,),
            )
        assert unconsumed() == PENDING
    if mode == "timeout":
        assert "timed out after 7 seconds" in str(error.value)
        assert 6 <= time.monotonic() - start < 12
        assert_terminated(int(pid_file.read_text()))
    else:
        assert not pid_file.exists()
    assert not list(tmp_path.glob(".factory-sandbox-*.sb"))
