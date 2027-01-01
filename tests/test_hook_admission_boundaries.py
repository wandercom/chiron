"""R-chiron-322-1. Hook admission must check one handler, the exact default and child isolation."""

import json

import pytest

from harness.codex_hook_admission import HookAdmissionError, check_command, validate_listing
from tests.test_codex_hook_admission import fake_codex, listing

GUARD = '{type="command",command="/host/guard"}'
DEFAULT_OVERRIDE = f"hooks.PreToolUse=[{{hooks=[{GUARD}]}}]"
PROOF = {"event": "preToolUse", "trust": "trusted",
         "hash": "sha256:" + "a" * 64, "source": "sessionFlags"}


def test_matching_first_handler_cannot_authorize_a_second(tmp_path):
    response = listing(tmp_path)
    first = '{type="command",command="/host/guard",timeout=25}'
    single = f"hooks.PreToolUse=[{{hooks=[{first}]}}]"
    assert validate_listing(response, single, tmp_path) == PROOF

    extra = '{type="command",command="/host/other"}'
    override = f"hooks.PreToolUse=[{{hooks=[{first},{extra}]}}]"
    with pytest.raises(HookAdmissionError):
        validate_listing(response, override, tmp_path)


def test_omitted_timeout_admits_600(tmp_path):
    response = listing(tmp_path, timeout=600)
    assert validate_listing(response, DEFAULT_OVERRIDE, tmp_path) == PROOF


@pytest.mark.parametrize("seconds", [599, 601])
def test_omitted_timeout_refuses_either_neighbor(tmp_path, seconds):
    response = listing(tmp_path, timeout=seconds)
    with pytest.raises(HookAdmissionError):
        validate_listing(response, DEFAULT_OVERRIDE, tmp_path)


def test_inspection_drops_only_factory_otel_prefix(tmp_path, monkeypatch):
    command = fake_codex(tmp_path, monkeypatch, trust="trusted")
    report = tmp_path / "inspection.json"
    monkeypatch.setenv("ENV_REPORT", str(report))
    for name in ("FACTORY_OTEL", "FACTORY_OTEL_ENDPOINT", "FACTORY_OTELCUSTOM"):
        monkeypatch.setenv(name, "drop")
    keep = {"PATH": "/fixture/bin:/usr/bin:/bin",
            "FACTORY_OTHER": "local", "OTHER_FACTORY_OTEL": "preserved"}
    for name, value in keep.items():
        monkeypatch.setenv(name, value)

    assert check_command(command, tmp_path, timeout=5) == PROOF
    assert json.loads(report.read_text()) == keep
    assert not (tmp_path / "model-started").exists()
