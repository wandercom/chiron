"""S-chiron-260-1 — version-2 manifest refusals, diagnostics and parsed data."""

import re
import tomllib

import pytest

from factory_core.target import TargetManifestError, load_target_manifest_bytes

VALID = b"""\
schema_version = "factory-target-manifest/2"
target_id = "synthetic-boundary"

[repo]
url = "https://example.invalid/fixture.git"
ref = "main"

[adapters]
repo = "readonly_git"
knowledge = "kin_reader"
compliance = "rules_json"
idp = "oidc"
artifact_sink = "local_fs"

[compliance]
rules_path = "rules.json"

[build]
pattern_catalog_digest = "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
max_attempts = 2
construction_modes = ["regenerate"]
test_command = ["check", "suite"]

[build.signal]
signal_pass_deadline = 2
signal_pass_warn = 1
signal_wall_clock_cap_hours = 24

[[roles]]
name = "reader"
capabilities = ["demo.read"]

[[grants]]
principal = "fixture-01"
role = "reader"

[signature]
key_id = "fixture-key"
"""


@pytest.mark.parametrize(
    ("original", "replacement", "diagnostic"),
    [
        (b"rules.json", b"helper.pyc", "code reference"),
        (b"rules.json", b"import helper", "code reference"),
        (b"rules.json", b"target_packs.helper", "code reference"),
        (b"suite", b"helper.py", "code reference"),
        (b"readonly_git", b"BAD-NAME", "not a registered adapter name"),
    ],
)
def test_refuses_code_references_and_invalid_adapter_names(
    original: bytes, replacement: bytes, diagnostic: str
) -> None:
    with pytest.raises(TargetManifestError, match=diagnostic):
        load_target_manifest_bytes(VALID.replace(original, replacement))


@pytest.mark.parametrize("key_id", [b"   ", b" \\t "], ids=["spaces", "escaped-tab"])
def test_required_signature_rejects_whitespace_only_key_id(key_id: bytes) -> None:
    manifest = VALID.replace(b"fixture-key", key_id)
    with pytest.raises(TargetManifestError, match="no signing key id"):
        load_target_manifest_bytes(manifest, require_signature=True)


def test_invalid_utf8_reports_malformed_manifest() -> None:
    with pytest.raises(TargetManifestError, match="not valid TOML"):
        load_target_manifest_bytes(VALID.replace(b"rules.json", b"rules-\xff.json"))


def test_schema_error_identifies_source_and_nested_field() -> None:
    manifest = VALID.replace(b"max_attempts = 2", b'max_attempts = "two"')
    source = "fixture-42.toml"
    with pytest.raises(TargetManifestError, match="schema violation") as error:
        load_target_manifest_bytes(manifest, source_label=source)
    message = str(error.value)
    assert source in message
    assert re.search(r"(?<![\w/-])build/max_attempts(?![\w/-])", message)


def test_raw_preserves_complete_manifest_including_grants() -> None:
    expected = tomllib.loads(VALID.decode("utf-8"))
    manifest = load_target_manifest_bytes(VALID)
    assert_same_toml(manifest.raw, expected)
    assert manifest.raw["grants"] == [{"principal": "fixture-01", "role": "reader"}]


def assert_same_toml(actual: object, expected: object) -> None:
    # Python equality alone treats 2 and 2.0 as the same TOML value.
    assert type(actual) is type(expected)
    if isinstance(actual, dict) and isinstance(expected, dict):
        assert actual.keys() == expected.keys()
        for key, value in expected.items():
            assert_same_toml(actual[key], value)
    elif isinstance(actual, list) and isinstance(expected, list):
        for item, value in zip(actual, expected, strict=True):
            assert_same_toml(item, value)
    else:
        assert actual == expected
