"""Hook admission requires a single matching command and an isolated inspection."""

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from harness.codex_hook_admission import HookAdmissionError, validate_listing

ROOT = Path(__file__).resolve().parents[1]
HASH = "sha256:" + "b" * 64
HANDLER = '{type="command",command="/fixture/guard"}'
TIMED_HANDLER = '{type="command",command="/fixture/guard",timeout=25}'


def override(*handlers):
    return f"hooks.PreToolUse=[{{hooks=[{','.join(handlers)}]}}]"


def listing(cwd, timeout):
    hook = {
        "eventName": "preToolUse",
        "command": "/fixture/guard",
        "enabled": True,
        "source": "sessionFlags",
        "trustStatus": "trusted",
        "matcher": None,
        "timeoutSec": timeout,
        "currentHash": HASH,
    }
    return {"result": {"data": [{"cwd": str(cwd), "errors": [], "hooks": [hook]}]}}


def test_rejects_second_handler(tmp_path):
    second = '{type="command",command="/fixture/extra"}'
    with pytest.raises(HookAdmissionError):
        validate_listing(listing(tmp_path, 25), override(TIMED_HANDLER, second), tmp_path)


def test_omitted_timeout_accepts_600(tmp_path):
    proof = validate_listing(listing(tmp_path, 600), override(HANDLER), tmp_path)
    assert proof == {
        "event": "preToolUse",
        "trust": "trusted",
        "hash": HASH,
        "source": "sessionFlags",
    }


def test_omitted_timeout_rejects_599(tmp_path):
    with pytest.raises(HookAdmissionError):
        validate_listing(listing(tmp_path, 599), override(HANDLER), tmp_path)


# Record the environment at the executable boundary before replying to inspection.
INSPECTOR = """
import json
import os
import sys
from pathlib import Path

if "app-server" not in sys.argv:
    raise SystemExit(1)
Path("observed.json").write_text(json.dumps(dict(os.environ)))
for line in sys.stdin:
    request = json.loads(line)
    if request["method"] == "initialize":
        response = {"result": {}}
    elif request["method"] == "hooks/list":
        response = json.loads(Path("listing.json").read_text())
    else:
        continue
    response["id"] = request["id"]
    print(json.dumps(response), flush=True)
"""

# A fresh interpreter keeps synthetic telemetry out of the pytest process.
INSPECT = """
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from harness.codex_hook_admission import check_command

check_command([sys.argv[2], "exec", "-c", sys.argv[3]], Path.cwd(), timeout=5)
"""


def test_inspection_environment(tmp_path):
    executable = tmp_path / "codex"
    # A shebang cannot quote an interpreter path containing spaces.
    (tmp_path / "inspector.py").write_text(INSPECTOR)
    executable.write_text(
        f'#!/bin/sh\nexec {shlex.quote(sys.executable)} inspector.py "$@"\n'
    )
    executable.chmod(0o700)
    (tmp_path / "listing.json").write_text(json.dumps(listing(tmp_path, 25)))
    command = [sys.executable, "-I", "-B", "-c", INSPECT]
    subprocess.run(
        [*command, str(ROOT), str(executable), override(TIMED_HANDLER)],
        cwd=tmp_path,
        env={
            "PATH": os.defpath,
            "FACTORY_OTEL": "root",
            "FACTORY_OTEL_ENDPOINT": "synthetic",
            "FACTORY_OTELX": "suffix",
            "INSPECTION_SENTINEL": "preserved",
        },
        check=True,
        timeout=10,
    )
    observed = json.loads((tmp_path / "observed.json").read_text())
    assert observed["INSPECTION_SENTINEL"] == "preserved"
    assert not [key for key in observed if key.startswith("FACTORY_OTEL")]
