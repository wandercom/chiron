"""Independent bounded route metadata cases; only synthetic disposable files."""
from __future__ import annotations

import importlib
import json

import pytest

from harness import lane_agent
from tests.test_independent_agy_billing import MARKER, SUMMARY, Fixture


@pytest.mark.parametrize(("kind","data","reason"), [
    ("cli", {"modelProvider":"gemini","different":MARKER}, "api-key-route"),
    ("shared", {"userSettings":{"enableAdc":True},"different":MARKER}, "adc-route"),
    ("shared", {"gateway":{"url":"https://fixture.invalid"}}, "gateway-route"),
    ("shared", {"gateway":{"apiKey":MARKER}}, "gateway-route"),
    ("acp", {"auth":{"type":"gateway","apiKey":MARKER}}, "gateway-route"),
    ("managed", {"userSettings":{"enableAdc":True},"unrelated":MARKER}, "adc-route"),
    ("managed", {"gateway":{"url":"https://fixture.invalid","apiKey":MARKER}}, "gateway-route"),
])
def test_bounded_selected_metadata_exact_known_conflict_no_payload(tmp_path,kind,data,reason):
    module=importlib.import_module("agy_billing")
    path=tmp_path/"synthetic.json"
    path.write_text(json.dumps(data))
    original=path.read_bytes()
    result=module.inspect_routing_file(path,kind=kind)
    assert result.state=="incompatible"
    assert reason in result.reasons
    assert set(result.reasons)<={"api-key-route","adc-route","gateway-route"}
    assert MARKER not in repr(result)
    assert "fixture.invalid" not in repr(result)
    assert path.read_bytes()==original


@pytest.mark.parametrize(("kind","text"),[
    ("cli",'{"modelProvider":"gemini","modelProvider":"native"}'),
    ("shared",'{"userSettings":{"enableAdc":true,"enableAdc":false}}'),
    ("managed",'{"gateway":{"url":"https://fixture.invalid","url":""}}'),
    ("acp",'{"auth":{"type":"gateway","type":"native"}}'),
    ("cli",'{"modelProvider":'),
    ("managed",'{"irrelevant":"'+("x"*(256*1024))+'"}'),
])
def test_malformed_duplicate_known_and_overlimit_are_unknown_not_clear(tmp_path,kind,text):
    module=importlib.import_module("agy_billing")
    path=tmp_path/"synthetic.json"
    path.write_text(text)
    before=path.read_bytes()
    result=module.inspect_routing_file(path,kind=kind)
    assert result.state=="unknown"
    assert result.reasons==("metadata-unavailable",)
    assert "fixture.invalid" not in repr(result)
    assert path.read_bytes()==before


def test_missing_or_benign_file_not_entitlement_receipt(tmp_path):
    module=importlib.import_module("agy_billing")
    path=tmp_path/"missing.json"
    absent=module.inspect_routing_file(path,kind="managed")
    assert absent.state=="clear" and not absent.reasons
    assert not path.exists()
    path.write_text(json.dumps({"unrelated":{"apiKey":MARKER,"enableAdc":True},
                                "userSettings":{"enableAdc":False}}))
    original=path.read_bytes()
    clear=module.inspect_routing_file(path,kind="managed")
    assert clear.state=="clear" and not clear.reasons
    assert MARKER not in repr(clear)
    assert path.read_bytes()==original


@pytest.mark.parametrize("settings",[
    {"userSettings":{"enableAdc":True}},
    {"gateway":{"url":"https://fixture.invalid","apiKey":MARKER}},
])
def test_managed_policy_conflict_refuses_real_public_preflight_under_mocked_path(
    tmp_path,monkeypatch,settings,
):
    module=importlib.import_module("agy_billing")
    f=Fixture(tmp_path)
    path=tmp_path/"fixture-admin.json"
    path.write_text(json.dumps(settings))
    original=path.read_bytes()
    # Pure test-only path mapping; production paths and administrative policy untouched.
    monkeypatch.setattr(module,"managed_policy_path",lambda:path)
    with pytest.raises(lane_agent.PreflightRefused) as denied:
        f.preflight()
    assert MARKER not in str(denied.value)
    assert "fixture.invalid" not in str(denied.value)
    assert f.calls()==[]
    assert path.read_bytes()==original


def test_unknown_metadata_does_not_gate_working_native_signin(tmp_path,monkeypatch):
    module=importlib.import_module("agy_billing")
    f=Fixture(tmp_path)
    path=tmp_path/"fixture-malformed-admin.json"
    path.write_text('{"unrelated":')
    monkeypatch.setattr(module,"managed_policy_path",lambda:path)
    assert f.preflight()==SUMMARY
    assert [r["argv"] for r in f.calls()]==[["login","--status"]]


@pytest.mark.parametrize("relative", [
    "antigravity-cli/settings.json", "antigravity-acp/settings.json",
])
@pytest.mark.parametrize("surface",["preflight","probe","run"])
def test_selected_native_gemini_home_conflicts_hold_before_synthetic_provider(
    tmp_path,relative,surface,
):
    f=Fixture(tmp_path)
    selected=tmp_path/"selected-gemini"
    path=selected/relative
    path.parent.mkdir(parents=True)
    data={"modelProvider":"gemini"} if relative.startswith("antigravity-cli") else {
        "auth":{"type":"gateway","apiKey":MARKER}}
    path.write_text(json.dumps(data))
    original=path.read_bytes()
    extra={"GEMINI_HOME":str(selected)}
    if surface=="preflight":
        with pytest.raises(lane_agent.PreflightRefused) as denied:
            f.preflight(extra=extra)
        assert MARKER not in str(denied.value)
    else:
        result=f.direct(surface,extra=extra)
        assert result.returncode!=0
        assert MARKER not in result.stdout+result.stderr
    assert f.calls()==[]
    assert path.read_bytes()==original


def test_selected_benign_native_home_preserved_in_both_status_and_probe(tmp_path):
    f=Fixture(tmp_path)
    selected=tmp_path/"selected-gemini"
    selected.mkdir()
    extra={"GEMINI_HOME":str(selected)}
    assert f.preflight(extra=extra)==SUMMARY
    result=f.direct(extra=extra)
    assert result.returncode==0,result.stdout+result.stderr
    spawns=[r for r in f.calls() if "argv" in r]
    assert [r["argv"] for r in spawns]==[["login","--status"],["acp"]]
    assert all(r["gemini_home"]==str(selected) for r in spawns)
    assert list(selected.iterdir())==[]
