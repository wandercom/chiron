"""The System One key comes from the process environment, never from a shell start-up file.

Only HTTP transport is replaced in the real-worker test. No test reads the user's HOME or
contacts a provider. A sourced start-up file, or a credential in the normalized output, would
turn these checks red.
"""

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from harness import jev_screen

KEYS = ("TYPESAFE_API_KEY", "JMC_JEV_API_KEY", "VOYAGE_API_KEY")
PAYLOAD = {"model": jev_screen.MODEL_ID, "state": {"literal": "$(not-a-command)\nexact input"},
           "questions": {"q": "Does the builder differ?"}}
ENVELOPE = {"model": jev_screen.MODEL_ID, "answers": {"q": {"type": "noul", "noul": 0.1}}}


@pytest.fixture(autouse=True)
def dummy_home(tmp_path, monkeypatch):
    home = tmp_path / "isolated-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for name in (*KEYS, "FACTORY_SYSTEM_ONE_PROFILE", "BASH_ENV", "ENV"):
        monkeypatch.delenv(name, raising=False)
    return home


def test_no_start_up_file_is_read_for_a_key(dummy_home, monkeypatch):
    sourced = dummy_home / "sourced"
    for name in (".profile", ".bash_profile", ".bashrc", ".zprofile", ".zshrc"):
        (dummy_home / name).write_text(
            f"touch '{sourced}'\nexport JMC_JEV_API_KEY=dummy-jev-key\n")
    monkeypatch.setenv("FACTORY_SYSTEM_ONE_PROFILE", "1")  # An older setting grants nothing.
    monkeypatch.setattr(jev_screen.subprocess, "Popen",
                        lambda *_args, **_kwargs: pytest.fail("a process was started"))
    with pytest.raises(jev_screen.ScreenError, match="missing-key"):
        jev_screen.request(PAYLOAD)
    assert not sourced.exists()


def test_the_environments_key_reaches_only_the_worker_and_the_deadline_holds(
    dummy_home, monkeypatch, capfd,
):
    worker = dummy_home / "recording_http_worker.py"
    worker.write_text(
        "import json, os, sys\n"
        f"assert json.load(sys.stdin) == {PAYLOAD!r}\n"
        "assert os.environ['JMC_JEV_API_KEY'] == 'dummy-jev-key'\n"
        "assert 'VOYAGE_API_KEY' not in os.environ\n"
        f"print({json.dumps(ENVELOPE)!r})\n"
    )
    real_popen = subprocess.Popen

    def recording(args, **kwargs):
        assert args[0] == sys.executable and "-l" not in args
        return real_popen([sys.executable, str(worker)], **kwargs)

    monkeypatch.setattr(jev_screen.subprocess, "Popen", recording)
    monkeypatch.setenv("JMC_JEV_API_KEY", "dummy-jev-key")
    monkeypatch.setenv("VOYAGE_API_KEY", "dummy-unrelated-key")
    assert jev_screen.request(PAYLOAD) == ENVELOPE
    worker.write_text("import time; time.sleep(20)\n")
    monkeypatch.setattr(jev_screen, "TIMEOUT", 0.3)
    started = time.monotonic()
    with pytest.raises(jev_screen.ScreenError, match="deadline"):
        jev_screen.request(PAYLOAD)
    assert time.monotonic() - started < 5
    captured = capfd.readouterr()
    assert "dummy-" not in captured.out + captured.err


def test_real_http_worker_clears_credentials_and_emits_only_validated_envelope(dummy_home):
    harness = Path(__file__).resolve().parents[1] / "harness"
    child_code = f"""
import json, os, sys, urllib.request
sys.path.insert(0, {str(harness)!r})
import jev_screen
class Transport:
    def open(self, request, timeout):
        assert request.get_header('Authorization') == 'Bearer dummy-jev-key'
        assert not set({KEYS!r}) & set(os.environ)
        assert 'dummy-unrelated-key' not in os.environ.values()
        assert json.loads(request.data) == {PAYLOAD!r} and timeout == 5
        return self
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def read(self, limit):
        assert limit == jev_screen.MAX_RESPONSE + 1
        return json.dumps({ENVELOPE!r} | {{'extra': 'dummy-jev-key'}}).encode()
urllib.request.build_opener = lambda *args: Transport()
jev_screen._http_request()
"""
    result = subprocess.run(
        [sys.executable, "-I", "-c", child_code], input=json.dumps(PAYLOAD).encode(),
        env={"HOME": str(dummy_home), "PATH": "/usr/bin:/bin",
             "JMC_JEV_API_KEY": "dummy-jev-key", "VOYAGE_API_KEY": "dummy-unrelated-key"},
        capture_output=True, timeout=8,
    )
    assert result.returncode == 0, result.stderr.decode()
    assert json.loads(result.stdout) == ENVELOPE and result.stderr == b""
    assert b"dummy-jev-key" not in result.stdout and b"dummy-unrelated-key" not in result.stdout
    missing = subprocess.run(
        [sys.executable, "-I", str(harness / "jev_screen.py"), "--request"],
        input=json.dumps(PAYLOAD).encode(), env={"HOME": str(dummy_home), "PATH": "/usr/bin:/bin"},
        capture_output=True, timeout=8,
    )
    assert missing.returncode == 78 and missing.stdout == b""


