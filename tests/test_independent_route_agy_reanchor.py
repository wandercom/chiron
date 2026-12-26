"""Combined native catalog parity; only synthetic child and metadata."""

import importlib.util
import json

import pytest

from harness import lane_agent, route_status
from tests.test_independent_agy_billing import MARKER, ROUTES, Fixture


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    f = Fixture(tmp_path.resolve())
    # #216-only baseline has no Agy metadata module. On the combined tree
    # replace its public managed policy path with a disposable missing file.
    if importlib.util.find_spec("agy_billing") is not None:
        module = importlib.import_module("agy_billing")
        monkeypatch.setattr(module, "managed_policy_path", lambda: f.root / "fixture-admin.json")
    return f


def explicit_route(f, *, name="agy", model="gemini-fixture", check=True, extra=None):
    value = route_status._route(
        "coder",
        {"agent": name, "model": model},
        {**f.env, **(extra or {})},
        f.env["PATH"],
        ("", {}),
        check,
    )
    assert MARKER not in repr(value)
    return value


def probe(f, extra=None, executable=None, name="agy"):
    return lane_agent.probe_native_catalog(
        name,
        str(executable or f.executable),
        environ={**f.env, **(extra or {})},
        cwd=f.workspace,
    )


def test_shared_probe_expands_then_filters_preserving_native_context(fixture):
    f = fixture
    home, gemini = f.root / "selected-home", f.root / "selected-gemini"
    home.mkdir()
    gemini.mkdir()
    f.executable.write_text(
        f.executable.read_text().replace(
            'proxy="HTTP_PROXY" in os.environ, ca="SSL_CERT_FILE" in os.environ,',
            'proxy="HTTP_PROXY" in os.environ, ca="SSL_CERT_FILE" in os.environ,'
            ' allowed=os.environ.get("FIXTURE_ALLOWED")=="exact-benign",',
        )
    )
    carried = json.dumps(
        {
            **dict.fromkeys(ROUTES, MARKER),
            "HOME": str(home),
            "GEMINI_HOME": str(gemini),
            "FIXTURE_ALLOWED": "exact-benign",
        }
    )
    out = probe(f, {**dict.fromkeys(ROUTES, MARKER), "FACTORY_LANE_PROVIDER_ENV": carried})
    assert out.returncode == 0 and "gemini-fixture" in out.stdout
    rows = f.calls()
    assert len(rows) == 1 and rows[0]["argv"] == ["models"]
    assert rows[0]["keys"] == []
    assert rows[0]["cwd"] == str(f.workspace)
    assert rows[0]["home"] == str(home) and rows[0]["gemini_home"] == str(gemini)
    assert rows[0]["proxy"] and rows[0]["ca"] and rows[0]["allowed"]


def test_known_metadata_holds_direct_and_diagnostic_before_child(fixture):
    f = fixture
    path = f.settings(
        ".gemini/config/config.json",
        {
            "userSettings": {"enableAdc": True},
            "gateway": None,
            "unrelated": MARKER,
        },
    )
    before = path.read_bytes()
    # Collect both independent observations even if one fails on the baseline.
    direct = None
    try:
        probe(f)
    except lane_agent.PreflightRefused as exc:
        assert MARKER not in str(exc)
        direct = "refused"
    result = explicit_route(f)
    assert (direct, result["routing"], result["reason"], result["catalog"]["status"]) == (
        "refused",
        "refused",
        "catalog-probe-failed",
        "probe-failed",
    )
    assert f.calls() == []
    assert path.read_bytes() == before


def test_diagnostic_default_and_explicit_listing_keep_minimized_environment(fixture):
    f = fixture
    alternate = f.root / "not-diagnostic-home"
    alternate.mkdir()
    extra = {
        **dict.fromkeys(ROUTES, MARKER),
        "GEMINI_HOME": str(alternate),
        "FACTORY_LANE_PROVIDER_ENV": json.dumps(
            {"HOME": str(alternate), "GEMINI_HOME": str(alternate)}
        ),
    }
    no_check = explicit_route(f, extra=extra, check=False)
    assert no_check["catalog"]["status"] == "not-checked" and f.calls() == []
    checked = explicit_route(f, extra=extra)
    assert checked["routing"] == "compatible" and checked["catalog"]["status"] == "listed"
    assert "gemini-fixture" in checked["catalog"]["models"]
    rows = f.calls()
    assert len(rows) == 1 and rows[0]["argv"] == ["models"]
    assert rows[0]["keys"] == []
    assert rows[0]["home"] == str(f.home) and rows[0]["gemini_home"] is None


def test_cursor_unchanged_and_invalid_native_utf8_typed(fixture):
    f = fixture
    cursor = f.bin / "cursor-agent"
    cursor.write_text(
        f.executable.read_text().replace(
            "gemini-fixture\\tFixture model",
            "composer-fixture - Fixture model",
        )
    )
    cursor.chmod(0o755)
    checked = explicit_route(f, name="cursor-agent", model="composer-fixture")
    assert checked["routing"] == "compatible" and checked["catalog"]["status"] == "listed"
    assert "composer-fixture" in checked["catalog"]["models"]
    f.executable.write_text(
        f.executable.read_text().replace(
            'print("gemini-fixture\\tFixture model");sys.exit(0)',
            "sys.stdout.buffer.write(bytes([255]));sys.exit(0)",
        )
    )
    malformed = explicit_route(f)
    assert (malformed["routing"], malformed["reason"], malformed["catalog"]["status"]) == (
        "refused",
        "catalog-probe-failed",
        "probe-failed",
    )
    assert [r["argv"] for r in f.calls()] == [["models"], ["models"]]
