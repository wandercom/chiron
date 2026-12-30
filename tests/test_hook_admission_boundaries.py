"""S-chiron-412-1 requires unambiguous admission and telemetry-free inspection."""

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from harness.codex_hook_admission import HookAdmissionError, validate_listing

DEFAULT = 'hooks.PreToolUse=[{hooks=[{type="command",command="/sample/check"}]}]'
EXPLICIT = 'hooks.PreToolUse=[{hooks=[{type="command",command="/sample/check",timeout=25}]}]'
EVIDENCE = {
    "event": "preToolUse",
    "trust": "trusted",
    "source": "sessionFlags",
    "hash": "sha256:" + "b" * 64,
}


def listing(cwd, seconds):
    hook = {
        "eventName": "preToolUse",
        "command": "/sample/check",
        "enabled": True,
        "source": "sessionFlags",
        "trustStatus": "trusted",
        "matcher": None,
        "timeoutSec": seconds,
        "currentHash": "sha256:" + "b" * 64,
    }
    return {"result": {"data": [{"cwd": str(cwd), "errors": [], "hooks": [hook]}]}}


def test_rejects_second_handler_even_when_first_matches(tmp_path):
    override = (
        'hooks.PreToolUse=[{hooks=[{type="command",command="/sample/check",timeout=25},'
        '{type="command",command="/sample/other",timeout=25}]}]'
    )
    response = listing(tmp_path, 25)
    assert validate_listing(response, EXPLICIT, tmp_path) == EVIDENCE
    with pytest.raises(HookAdmissionError):
        validate_listing(response, override, tmp_path)


def test_omitted_timeout_admits_600_with_evidence(tmp_path):
    assert validate_listing(listing(tmp_path, 600), DEFAULT, tmp_path) == EVIDENCE


def test_omitted_timeout_refuses_599(tmp_path):
    with pytest.raises(HookAdmissionError):
        validate_listing(listing(tmp_path, 599), DEFAULT, tmp_path)


INSPECTOR = """
import json
import os
import sys
from pathlib import Path

root = Path(__file__).parent
(root / "environment.json").write_text(json.dumps(dict(os.environ)))
for line in sys.stdin:
    request = json.loads(line)
    if request["method"] == "initialize":
        response = {"result": {}}
    elif request["method"] == "hooks/list":
        response = json.loads((root / "listing.json").read_text())
    else:
        continue
    response["id"] = request["id"]
    print(json.dumps(response), flush=True)
"""

CALLER = """
import json
import sys
from pathlib import Path
from harness.codex_hook_admission import check_command

command = [sys.argv[1], "exec", "-c", sys.argv[2]]
print(json.dumps(check_command(command, Path.cwd())))
"""


def test_inspection_strips_only_factory_telemetry(tmp_path):
    inspector = tmp_path / "fake inspector.py"
    inspector.write_text(INSPECTOR)
    (tmp_path / "listing.json").write_text(json.dumps(listing(tmp_path, 25)))
    launcher = tmp_path / "codex"
    # A shebang cannot reliably represent an interpreter path containing spaces.
    launch = shlex.join([sys.executable, "-I", "-B", str(inspector)])
    launcher.write_text(f'#!/bin/sh\nexec {launch} "$@"\n')
    launcher.chmod(0o700)

    result = subprocess.run(
        [sys.executable, "-B", "-P", "-c", CALLER, str(launcher), EXPLICIT],
        cwd=tmp_path,
        env={
            "PATH": os.defpath,
            "HOME": str(tmp_path),
            "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
            "FACTORY_OTEL": "enabled",
            "FACTORY_OTEL_ENDPOINT": "synthetic",
            "FACTORY_OTELX": "suffix",
            "FACTORY_SENTINEL": "preserved",
            "OTHER_FACTORY_OTEL": "embedded",
        },
        capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == EVIDENCE
    child = json.loads((tmp_path / "environment.json").read_text())
    assert not [key for key in child if key.startswith("FACTORY_OTEL")]
    assert child["FACTORY_SENTINEL"] == "preserved"
    assert child["OTHER_FACTORY_OTEL"] == "embedded"
