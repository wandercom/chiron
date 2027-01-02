"""Independent fake-local helper tests. No actual provider, Kindex or sandbox execution."""

import contextlib
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
import unittest.mock as mock

from factory_runtime import isolation as I
from harness import lane_kindex as K

P = pathlib.Path
PY = P(sys.executable).resolve()


@contextlib.contextmanager
def parent_pipe(payload=None):
    r, w = os.pipe()
    saved = os.dup(0)
    os.dup2(r, 0)
    os.close(r)
    try:
        if payload is not None:
            os.write(w, payload)
        yield
        if payload is not None:
            os.set_blocking(0, False)
            try:
                assert os.read(0, len(payload)) == payload, "inherited parent bytes consumed"
            finally:
                os.set_blocking(0, True)
    finally:
        os.dup2(saved, 0)
        os.close(saved)
        os.close(w)


class F:
    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = P(self.tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.home = self.root / "home"
        self.kin = self.root / "kin"
        self.lite = self.root / "kindex-lite"
        self.log = self.root / "log"
        self.sandbox = self.root / "fake-sandbox"
        self.seed = self.root / "seed.jsonl"
        self.seed.write_text('{"id":"fixture","title":"fixture"}\n')
        self.target = self.root / "brief"
        self.target.write_text("stale")
        self.repo.joinpath(".kin").mkdir()
        self.repo.joinpath(".kin/knowledge.jsonl").write_text(
            '{"id":"fixture","title":"fixture"}\n'
        )
        self.repo.joinpath(".kin/events").mkdir()
        self.write(
            self.kin,
            f"""
import sys,select,os,json,pathlib
a=sys.argv[1:];f=pathlib.Path({str(self.log)!r})
ready=bool(select.select([sys.stdin.buffer],[],[],.12)[0])
b=os.read(0,4096) if ready else None
with f.open('a') as o:o.write(json.dumps([a[0],None if b is None else b.hex()])+'\\n')
if a[0]=='--version':print('kin 0.48.7')
elif a[0]=='prime':print('fixture briefing')
elif a[0]=='import':
 pathlib.Path(os.environ['KIN_PROJECT_PATH'],'.kin','local').mkdir(exist_ok=True)
 print('1 created')
elif a[0]=='kinbase':print('{{"imported":2,"quarantined":0}}')
else:raise SystemExit(5)
""",
        )
        self.write(
            self.lite,
            """
import sys,json,pathlib
repo=sys.argv[-1]
for line in sys.stdin:
 q=json.loads(line)
 if 'id' not in q:continue
 if q['method']=='initialize':v={}
 elif q['method']=='tools/list':
  v={'tools':[{'name':x} for x in ('kinbase_sync','kinbase_explain','search','add','scope_info')]}
 elif q['method']=='tools/call':
  v={'structuredContent':{'ok':True,'kinbase_submissions_allowed':False,'repo':repo,
       'data_dir':str(pathlib.Path(repo,'.kin','local','kindex'))}}
 else:raise SystemExit(3)
 print(json.dumps({'jsonrpc':'2.0','id':q['id'],'result':v}),flush=True)
""",
        )
        self.write(
            self.sandbox,
            """
import sys,os
assert sys.argv[1]=='-f'
os.execv(sys.argv[3],sys.argv[3:])
""",
        )
        self.child = self.root / "child"
        self.write(
            self.child,
            """
import sys,os,select
ready=bool(select.select([sys.stdin.buffer],[],[],.12)[0])
print('blocked' if not ready else os.read(0,4096).hex())
""",
        )

    def write(self, p, text):
        p.write_text("#!" + str(PY) + "\n" + text)
        p.chmod(0o700)

    def records(self):
        return (
            [json.loads(line) for line in self.log.read_text().splitlines()]
            if self.log.exists()
            else []
        )

    def prepare(self):
        with mock.patch.dict(os.environ, {"FACTORY_KINDEX_LITE_BIN": str(self.lite)}):
            return K.prepare(self.repo, self.home, seed=self.seed, briefing=self.target)

    def mac(self, timeout=120):
        # The executable is our synthetic wrapper, not sandbox-exec; Linux CI exercises
        # only subprocess input/cleanup semantics, never a real kernel sandbox.
        assert self.sandbox.parent == self.root and self.sandbox.name == "fake-sandbox"
        with mock.patch.object(I.platform, "system", return_value="Darwin"):
            return I.MacOSSandbox(self.sandbox, timeout_seconds=timeout)

    def invoke(self, stdin=None):
        return self.mac().run(
            [str(self.child)],
            cwd=self.root,
            writable_paths=[self.root],
            stdin_bytes=stdin,
        )

    def clean_profile(self):
        assert not list(self.root.glob(".factory-sandbox-*.sb"))


class Test(unittest.TestCase):
    def f(self):
        f = F()
        self.addCleanup(f.tmp.cleanup)
        return f

    def test_open_pipe_version_load_brief_and_protocol(self):
        f = self.f()
        with parent_pipe():
            r = f.prepare()
        self.assertEqual(r["kindex_version"], "0.48.7")
        self.assertEqual(r["imported_nodes"], 1)
        self.assertEqual(r["seed"]["imported"], 1)
        self.assertEqual(r["kinbase"]["imported"], 2)
        self.assertEqual(
            f.records(),
            [
                ["--version", ""],
                ["import", ""],
                ["import", ""],
                ["kinbase", ""],
                ["prime", ""],
            ],
        )
        self.assertEqual(f.target.read_text(), "fixture briefing\n")

    def test_pending_parent_bytes_not_consumed(self):
        f = self.f()
        with parent_pipe(b"parent-only"):
            r = K._version(f.kin)
        self.assertEqual(r, "0.48.7")
        self.assertEqual(f.records(), [["--version", ""]])

    def test_version_timeout_typed_and_finite(self):
        f = self.f()
        calls = []

        def run(argv, **kw):
            calls.append(kw)
            raise subprocess.TimeoutExpired(argv, kw.get("timeout", 999))

        with mock.patch.object(K.subprocess, "run", side_effect=run):
            with self.assertRaisesRegex(SystemExit, "lane-kindex: cannot read the Kindex version"):
                K._version(f.kin)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].get("timeout"), 10)
        self.assertEqual(calls[0].get("stdin"), subprocess.DEVNULL)

    def test_version_oserror_typed(self):
        f = self.f()
        with mock.patch.object(K.subprocess, "run", side_effect=OSError("fixture")):
            with self.assertRaisesRegex(SystemExit, "lane-kindex: cannot read the Kindex version"):
                K._version(f.kin)

    def test_load_timeout_and_cleanup(self):
        for command in ("import", "kinbase"):
            f = self.f()
            real = K.subprocess.run
            calls = []

            def run(argv, *, f=f, command=command, calls=calls, real=real, **kw):
                if P(argv[0]).resolve() == f.kin.resolve() and argv[1] == command:
                    calls.append(kw)
                    (f.repo / ".kin/local").mkdir(exist_ok=True)
                    raise subprocess.TimeoutExpired(argv, kw.get("timeout", 999))
                return real(argv, **kw)

            with mock.patch.object(K.subprocess, "run", side_effect=run):
                with self.assertRaisesRegex(SystemExit, "lane-kindex: loading .* failed:"):
                    f.prepare()
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0].get("timeout"), 60)
            self.assertEqual(calls[0].get("stdin"), subprocess.DEVNULL)
            self.assertFalse(f.home.exists())
            self.assertFalse((f.repo / ".kin/local").exists())
            self.assertTrue((f.repo / ".kin/knowledge.jsonl").is_file())

    def test_load_oserror_cleanup(self):
        f = self.f()
        real = K.subprocess.run

        def run(argv, **kw):
            if P(argv[0]).resolve() == f.kin.resolve() and argv[1] == "import":
                (f.repo / ".kin/local").mkdir(exist_ok=True)
                raise OSError("fixture")
            return real(argv, **kw)

        with mock.patch.object(K.subprocess, "run", side_effect=run):
            with self.assertRaisesRegex(SystemExit, "lane-kindex: loading .* failed:"):
                f.prepare()
        self.assertFalse(f.home.exists())
        self.assertFalse((f.repo / ".kin/local").exists())

    def test_brief_timeout_advisory_removes_stale(self):
        f = self.f()
        calls = []

        def run(argv, **kw):
            calls.append(kw)
            raise subprocess.TimeoutExpired(argv, kw.get("timeout", 999))

        with mock.patch.object(K.subprocess, "run", side_effect=run):
            r = K._brief(f.kin, {}, f.repo, f.target)
        self.assertEqual(r["path"], None)
        self.assertIn("failed", r["error"])
        self.assertFalse(f.target.exists())
        self.assertEqual(calls[0].get("timeout"), 60)
        self.assertEqual(calls[0].get("stdin"), subprocess.DEVNULL)

    def test_sandbox_no_stdin_and_explicit_bytes(self):
        f = self.f()
        with parent_pipe():
            self.assertEqual(f.invoke().stdout.strip(), "")
        with parent_pipe(b"parent-only"):
            self.assertEqual(f.invoke(b"").stdout.strip(), "")
            self.assertEqual(f.invoke(b"\x00abc\xff").stdout.strip(), "00616263ff")
        f.clean_profile()

    def test_sandbox_no_pending_parent_consumption(self):
        f = self.f()
        with parent_pipe(b"parent-only"):
            self.assertEqual(f.invoke().stdout.strip(), "")
        f.clean_profile()

    def test_sandbox_timeout_cleanup(self):
        f = self.f()
        calls = []

        def run(argv, **kw):
            calls.append(kw)
            raise subprocess.TimeoutExpired(argv, kw.get("timeout", 999))

        with mock.patch.object(I.subprocess, "run", side_effect=run):
            with self.assertRaisesRegex(I.IsolationError, "isolated process execution failed"):
                f.mac(timeout=7).run([str(f.child)], cwd=f.root, writable_paths=[f.root])
        self.assertEqual(calls[0].get("timeout"), 7)
        self.assertEqual(calls[0].get("stdin"), subprocess.DEVNULL)
        f.clean_profile()
