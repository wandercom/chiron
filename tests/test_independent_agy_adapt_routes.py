"""Independent synthetic native Agy final-route and workspace metadata regressions."""

from __future__ import annotations

import importlib
import json
import subprocess
import sys

import pytest

from harness import lane_agent
from tests.test_independent_agy_billing import MARKER, ROUTES, SUMMARY, Fixture, H


def direct_from_wrapper(f, wrapper, mode="probe", extra=None):
    command = [
        sys.executable,
        str(H / "protocol_host.py"),
        mode,
        "--protocol",
        "acp",
        "--record",
        str(f.root / (mode + "-host.json")),
        "--workspace",
        str(f.workspace),
    ]
    if mode == "run":
        command += ["--journal", str(f.root / "journal.jsonl"), "--message", "synthetic"]
    command += ["--", str(f.executable), "acp"]
    return subprocess.run(
        command,
        cwd=wrapper,
        env={**f.env, **(extra or {})},
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )


def refused(f, surface, extra=None, wrapper=None):
    if surface == "preflight":
        with pytest.raises(lane_agent.PreflightRefused) as denied:
            f.preflight(model="gemini-fixture", extra=extra)
        assert MARKER not in str(denied.value)
    else:
        out = direct_from_wrapper(f, wrapper or f.workspace, surface, extra)
        assert out.returncode != 0
        assert MARKER not in out.stdout + out.stderr
    assert f.calls() == []


@pytest.mark.parametrize("kind", ["shared", "managed"])
@pytest.mark.parametrize(
    ("data", "reason"),
    [
        ({"userSettings": {"enableAdc": True}, "gateway": None}, "adc-route"),
        ({"userSettings": {"enableAdc": True}, "gateway": ["unknown"]}, "adc-route"),
        ({"gateway": {"url": "https://fixture.invalid"}, "userSettings": None}, "gateway-route"),
        (
            {"gateway": {"apiKey": MARKER}, "userSettings": {"enableAdc": "unknown"}},
            "gateway-route",
        ),
    ],
)
def test_independent_known_route_wins_unknown_metadata(tmp_path, kind, data, reason):
    module = importlib.import_module("agy_billing")
    path = tmp_path / "synthetic.json"
    path.write_text(json.dumps(data))
    original = path.read_bytes()
    result = module.inspect_routing_file(path, kind=kind)
    assert result.state == "incompatible"
    assert reason in result.reasons
    assert MARKER not in repr(result) and "fixture.invalid" not in repr(result)
    assert path.read_bytes() == original


@pytest.mark.parametrize("surface", ["preflight", "probe", "run"])
@pytest.mark.parametrize(
    "data",
    [
        {"userSettings": {"enableAdc": True}, "gateway": None},
        {"gateway": {"apiKey": MARKER}, "userSettings": {"enableAdc": "unknown"}},
    ],
)
def test_known_route_refuses_before_any_provider_even_with_unknown_sibling(tmp_path, surface, data):
    f = Fixture(tmp_path)
    path = f.settings(".gemini/config/config.json", data)
    original = path.read_bytes()
    refused(f, surface)
    assert path.read_bytes() == original


def test_unknown_only_does_not_invent_entitlement_or_refuse_native_status(tmp_path):
    f = Fixture(tmp_path)
    path = f.settings(
        ".gemini/config/config.json", {"gateway": None, "userSettings": {"enableAdc": "unknown"}}
    )
    original = path.read_bytes()
    result = f.preflight()
    assert result == SUMMARY
    assert [x["argv"] for x in f.calls()] == [["login", "--status"]]
    assert path.read_bytes() == original


@pytest.mark.parametrize("signed_out", [False, True])
def test_final_expansion_never_reintroduces_any_metered_route_names(tmp_path, signed_out):
    f = Fixture(tmp_path)
    home = tmp_path / "selected-home"
    gemini = tmp_path / "selected-gemini"
    home.mkdir()
    gemini.mkdir()
    # Observe only a benign exact synthetic sentinel boolean; never log any route value.
    source = f.executable.read_text().replace(
        'proxy="HTTP_PROXY" in os.environ, ca="SSL_CERT_FILE" in os.environ,',
        'proxy="HTTP_PROXY" in os.environ, ca="SSL_CERT_FILE" in os.environ,'
        ' allowed=os.environ.get("FIXTURE_ALLOWED")=="exact-benign",',
    )
    f.executable.write_text(source)
    expansion = json.dumps(
        {
            **dict.fromkeys(ROUTES, MARKER),
            "HOME": str(home),
            "GEMINI_HOME": str(gemini),
            "FIXTURE_ALLOWED": "exact-benign",
        }
    )
    extra = {"FACTORY_LANE_PROVIDER_ENV": expansion, "FIXTURE_ALLOWED": "old-value"}
    if signed_out:
        (f.bin / "signed-out").touch()
        with pytest.raises(lane_agent.PreflightRefused) as denied:
            f.preflight("gemini-fixture", extra=extra)
        assert MARKER not in str(denied.value)
    else:
        assert f.preflight("gemini-fixture", extra=extra) == SUMMARY
    rows = f.calls()
    assert [r["argv"] for r in rows] == (
        [["login", "--status"]] if signed_out else [["login", "--status"], ["models"]]
    )
    assert all(r["keys"] == [] for r in rows)
    assert all(
        r["cwd"] == str(f.workspace) and r["home"] == str(home) and r["gemini_home"] == str(gemini)
        for r in rows
    )
    assert all(r["proxy"] and r["ca"] and r["allowed"] for r in rows)


@pytest.mark.parametrize("surface", ["preflight", "probe", "run"])
@pytest.mark.parametrize("selected", ["gemini-no-home", "relative-gemini", "relative-home"])
def test_exact_selected_workspace_configuration_no_child(tmp_path, monkeypatch, surface, selected):
    f = Fixture(tmp_path)
    wrapper = tmp_path / "different-wrapper"
    wrapper.mkdir()
    monkeypatch.chdir(wrapper)
    if selected == "gemini-no-home":
        del f.env["HOME"]
        folder = tmp_path / "selected-gemini" / "antigravity-acp"
        extra = {"GEMINI_HOME": str(folder.parent)}
        data = {"auth": {"type": "gateway", "apiKey": MARKER}}
    elif selected == "relative-gemini":
        folder = f.workspace / "selected-relative" / "antigravity-acp"
        extra = {"GEMINI_HOME": "selected-relative"}
        data = {"auth": {"type": "gateway", "apiKey": MARKER}}
    else:
        folder = f.workspace / "selected-relative" / ".gemini" / "config"
        extra = {"HOME": "selected-relative"}
        data = {"userSettings": {"enableAdc": True}}
    folder.mkdir(parents=True)
    path = folder / ("config.json" if selected == "relative-home" else "settings.json")
    path.write_text(json.dumps(data))
    original = path.read_bytes()
    refused(f, surface, extra, wrapper=wrapper)
    assert path.read_bytes() == original


def test_benign_relative_workspace_and_absolute_native_paths_remain_eligible(tmp_path, monkeypatch):
    f = Fixture(tmp_path)
    wrapper = tmp_path / "different-wrapper"
    wrapper.mkdir()
    monkeypatch.chdir(wrapper)
    selected = f.workspace / "benign-relative"
    selected.mkdir()
    extra = {"HOME": "benign-relative", "GEMINI_HOME": str(selected)}
    assert f.preflight("gemini-fixture", extra=extra) == SUMMARY
    result = direct_from_wrapper(f, wrapper, "probe", extra)
    assert result.returncode == 0, result.stdout + result.stderr
    rows = [r for r in f.calls() if "argv" in r]
    assert [r["argv"] for r in rows] == [["login", "--status"], ["models"], ["acp"]]
    assert all(
        r["cwd"] == str(f.workspace)
        and r["home"] == "benign-relative"
        and r["gemini_home"] == str(selected)
        for r in rows
    )
