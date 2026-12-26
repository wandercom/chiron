"""Independent fixture-only provider observation contract; no actual accounts/providers."""

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

OBSERVED = "2026-12-25T00:00:00Z"
NOW = "2026-12-25T00:15:00Z"
STALE = "2026-12-25T00:15:01Z"
FUTURE_RESET = 1798171200  # 2026-12-25T04:00:00Z
ELAPSED_RESET = 1798156800  # 2026-12-25T00:00:00Z
ERROR = {"error": "invalid-provider-observation-fixture"}
EFFECTS = {
    "provider_turns": 0,
    "network_calls": 0,
    "writes": 0,
    "authority_granted": False,
}
FIELDS = ("authentication", "billing", "plan", "model", "quota", "credits")
PROVIDERS = {
    "codex_host_quota": "codex",
    "claude_auth_status": "claude",
    "claude_statusline": "claude",
    "cursor_status": "cursor",
    "grok_usage": "grok",
    "agy_login_status": "agy",
    "agy_usage": "agy",
    "muse_usage": "muse",
    "muse_model_profile": "muse",
    "owner_workspace_settings": "owner-workspace",
    "dot_quota": "dot",
    "duet_quota": "duet",
}
TOP = {
    "schema",
    "fixture_only",
    "authority",
    "source",
    "scope",
    "observed_at",
    "evaluated_at",
    "age_seconds",
    "freshness",
    "status",
    "reason",
    "account",
    "effects",
    *FIELDS,
}
WINDOW = {
    "bucket_id",
    "window_kind",
    "used_percent",
    "remaining_percent",
    "window_minutes",
    "resets_at",
    "reset_status",
    "window_status",
    "unit",
    "used_amount",
    "limit_amount",
    "period",
}
ROOT = Path(__file__).resolve().parents[1]


def packet(kind, fields=None, *, status="observed", reason=None, alias=None):
    scope = {"provider": PROVIDERS[kind], "source_kind": kind, "account_alias": alias}
    return {
        "schema": "factory-provider-observation-fixture/1",
        "source": {"kind": kind, "version": "1"},
        "expected_scope": scope,
        "observed_scope": dict(scope),
        "status": status,
        "reason": reason,
        "fields": {} if fields is None and status == "observed" else fields,
    }


def codex_bucket(bucket="codex", used=0, reset=FUTURE_RESET, minutes=10080):
    return {
        "limitId": bucket,
        "limitName": None,
        "primary": {
            "usedPercent": used,
            "windowDurationMins": minutes,
            "resetsAt": reset,
        },
    }


def document_bytes(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False).encode("utf-8")


# Actual command runs with no inherited credential/env.
# Block any outbound/socket/process or file-write audit.
# Imports may read package files; never grant a provider executable or auth access.
GUARD = """import sys, runpy, os

def audit(event,args):
    if event in {'socket.connect','socket.getaddrinfo','subprocess.Popen',
                 'os.system','os.exec','os.spawn'}:
        raise RuntimeError('synthetic guard: forbidden external effect')
    if (event == 'open' and len(args)>2 and args[2] is not None
            and args[2] & (os.O_WRONLY|os.O_RDWR|os.O_CREAT|os.O_TRUNC|os.O_APPEND)):
        raise RuntimeError('synthetic guard: forbidden file mutation')
    if event in {'os.remove','os.rename','os.mkdir','os.rmdir','os.chmod','os.chown'}:
        raise RuntimeError('synthetic guard: forbidden file mutation')
sys.addaudithook(audit)
runpy.run_module('factory_runtime.cli',run_name='__main__')
"""


# A fresh subprocess loads the real component and standard-library date parser
# before installing a read/effect audit. Audit covers pathlib/io/builtins opens,
# not Python's environment reads; two isolated synthetic environments verify
# result independence without replacing any runtime dependency (T16/T28).
PURE_GUARD = """import json, sys, pathlib
from datetime import datetime
from factory_runtime.provider_observation import normalize_fixture
datetime.strptime("2026-12-25T00:00:00Z", "%Y-%m-%dT%H:%M:%SZ")
packet, observed, now = json.load(sys.stdin)
before = json.dumps(packet, sort_keys=True)
violations = []
def audit(event,args):
    if (event == 'open' or event.startswith(('socket.','subprocess.'))
            or event in {'os.system','os.exec','os.spawn','os.remove','os.rename',
                         'os.mkdir','os.rmdir','os.chmod','os.chown'}):
        violations.append(event)
        raise RuntimeError('synthetic guard: forbidden read/effect')
sys.addaudithook(audit)
result = normalize_fixture(packet, observed, now)
try:
    normalize_fixture({'invalid': True}, observed, now)
except ValueError:
    invalid_rejected = True
else:
    invalid_rejected = False
if violations:
    raise RuntimeError('synthetic guard: forbidden read/effect')
print(json.dumps({'receipt': result, 'invalid_rejected': invalid_rejected,
                  'unchanged': json.dumps(packet, sort_keys=True) == before}))
"""


class ProviderObservationIndependent(unittest.TestCase):
    def invoke(self, value, *, observed=OBSERVED, now=NOW, invalid=False, fixture=True):
        raw = value if isinstance(value, bytes) else document_bytes(value)
        with tempfile.TemporaryDirectory(prefix="provider-observation-fixture-") as d:
            root = Path(d)
            env = {
                "HOME": d,
                "TMPDIR": d,
                "PATH": "/usr/bin:/bin",
                "PYTHONPATH": str(ROOT),
                "PYTHONDONTWRITEBYTECODE": "1",
            }
            result = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-c",
                    GUARD,
                    "provider-observation",
                    *(["--fixture"] if fixture else []),
                    "--json",
                    "--observed-at",
                    observed,
                    "--now",
                    now,
                ],
                check=False,
                input=raw,
                capture_output=True,
                env=env,
                cwd=root,
                timeout=10,
            )
            self.assertEqual(list(root.iterdir()), [])
        if not fixture:
            self.assertEqual(result.returncode, 2, (result.returncode, result.stderr))
            self.assertEqual(result.stdout, b"")
            self.assertIn(b"--fixture", result.stderr)
            return None
        if invalid:
            self.assertEqual(result.returncode, 2, (result.returncode, result.stderr))
            self.assertEqual(result.stdout, b"")
            self.assertEqual(json.loads(result.stderr), ERROR)
            return None
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, b"")
        receipt = json.loads(result.stdout)
        self.assertEqual(set(receipt), TOP)
        self.assertEqual(receipt["schema"], "factory-provider-observation/1")
        self.assertIs(receipt["fixture_only"], True)
        self.assertEqual(receipt["authority"], "none")
        self.assertEqual(receipt["effects"], EFFECTS)
        self.assertEqual(receipt["observed_at"], observed)
        self.assertEqual(receipt["evaluated_at"], now)
        for field in FIELDS:
            self.assertEqual(
                set(receipt[field]), {"status", "value", "reason", "observed_at"}
            )
            self.assertEqual(receipt[field]["observed_at"], observed)
        return receipt

    def unknown(self, r, *names):
        for n in names:
            self.assertEqual(r[n]["status"], "unknown", n)
            self.assertIsNone(r[n]["value"], n)

    def windows(self, r):
        self.assertEqual(r["quota"]["status"], "observed")
        windows = r["quota"]["value"]
        for w in windows:
            self.assertEqual(set(w), WINDOW)
        ids = [(w["bucket_id"], w["window_kind"]) for w in windows]
        self.assertEqual(ids, sorted(set(ids)))
        return windows

    def test_codex_legacy_exact_percent_credits_unknown_account(self):
        b = codex_bucket()
        b.update(
            credits={"hasCredits": True, "unlimited": False, "balance": "15000.0"},
            planType="team",
        )
        r = self.invoke(
            packet("codex_host_quota", {"rateLimits": b, "accountId": None})
        )
        self.assertEqual(
            r["account"], {"identity_status": "unknown", "scope_alias": None}
        )
        self.assertEqual(r["status"], "observed")
        self.assertEqual(r["age_seconds"], 900)
        self.assertEqual(r["freshness"], "current")
        self.assertEqual(r["plan"]["value"], "team")
        self.assertEqual(
            r["credits"]["value"],
            {
                "has_credits": True,
                "unlimited": False,
                "balance": "15000.0",
                "unit": "credits",
            },
        )
        self.assertEqual(
            self.windows(r),
            [
                {
                    "bucket_id": "codex",
                    "window_kind": "primary",
                    "used_percent": 0,
                    "remaining_percent": 100,
                    "window_minutes": 10080,
                    "resets_at": FUTURE_RESET,
                    "reset_status": "future",
                    "window_status": "current",
                    "unit": "percent",
                    "used_amount": None,
                    "limit_amount": None,
                    "period": None,
                }
            ],
        )
        self.unknown(r, "authentication", "billing", "model")

    def test_codex_multibucket_precedence_partial_and_conflicts(self):
        a, b = codex_bucket(used=25), codex_bucket("codex_other", 100, None, 60)
        a["secondary"] = {"usedPercent": 1.5, "windowDurationMins": 300}
        a["planType"], b["planType"] = "team", "pro"
        a["credits"] = {"hasCredits": True, "unlimited": False, "balance": "1.20"}
        b["credits"] = {"hasCredits": True, "unlimited": False, "balance": "2.20"}
        d = packet(
            "codex_host_quota",
            {
                "rateLimitsByLimitId": {"codex_other": b, "codex": a},
                "rateLimits": codex_bucket(used=99),
            },
            alias="fixture-account-1",
        )
        r = self.invoke(d)
        self.assertEqual(
            r["account"],
            {"identity_status": "synthetic-bound", "scope_alias": "fixture-account-1"},
        )
        w = self.windows(r)
        self.assertEqual(
            [(x["bucket_id"], x["window_kind"], x["remaining_percent"]) for x in w],
            [
                ("codex", "primary", 75),
                ("codex", "secondary", 98.5),
                ("codex_other", "primary", 0),
            ],
        )
        self.assertEqual(w[-1]["reset_status"], "unknown")
        self.unknown(r, "plan", "credits")
        self.assertEqual(r["plan"]["reason"], "conflicting-plan")
        self.assertEqual(r["credits"]["reason"], "conflicting-credits")
        d["fields"]["rateLimitsByLimitId"] = {}
        self.unknown(self.invoke(d), "quota", "plan", "credits")

    def test_claude_auth_statusline_distinct_fields_and_spend(self):
        r = self.invoke(
            packet(
                "claude_auth_status",
                {
                    "loggedIn": True,
                    "authMethod": "claude.ai",
                    "apiProvider": "firstParty",
                },
            )
        )
        self.assertEqual(
            r["authentication"]["value"],
            {
                "signed_in": True,
                "auth_method": "claude.ai",
                "api_provider": "firstParty",
            },
        )
        self.unknown(r, "billing", "plan", "model", "quota", "credits")
        r = self.invoke(
            packet(
                "claude_statusline",
                {
                    "model": {"id": "fixture-claude"},
                    "rate_limits": {
                        "five_hour": {"used_percentage": 25, "resets_at": FUTURE_RESET},
                        "seven_day": None,
                        "spend_limit": {
                            "used_percentage": 60,
                            "used_usd": 3,
                            "limit_usd": 5,
                            "period": "monthly",
                        },
                    },
                },
            )
        )
        self.assertEqual(
            r["model"]["value"], {"id": "fixture-claude", "kind": "actual-session"}
        )
        self.unknown(r, "authentication", "billing", "plan", "credits")
        short, spend = self.windows(r)
        self.assertEqual(
            (short["window_minutes"], short["remaining_percent"]), (300, 75)
        )
        self.assertEqual(
            (
                spend["window_kind"],
                spend["unit"],
                spend["used_amount"],
                spend["limit_amount"],
                spend["period"],
            ),
            ("spend_limit", "USD", 3, 5, "monthly"),
        )
        self.unknown(self.invoke(packet("claude_statusline", {})), *FIELDS)

    def test_signin_is_not_billing_or_quota_and_safe_unknown_enums(self):
        for kind, data in (
            ("cursor_status", {"isAuthenticated": False, "status": "unauthenticated"}),
            ("agy_login_status", {"signed_in": True}),
        ):
            with self.subTest(kind=kind):
                r = self.invoke(packet(kind, data))
                self.assertIs(
                    r["authentication"]["value"]["signed_in"],
                    kind == "agy_login_status",
                )
                self.unknown(r, "billing", "plan", "model", "quota", "credits")
        r = self.invoke(
            packet(
                "claude_auth_status",
                {
                    "loggedIn": True,
                    "authMethod": "unknown-safe",
                    "apiProvider": "not-known",
                },
            )
        )
        self.assertIsNone(r["authentication"]["value"]["auth_method"])
        self.assertIsNone(r["authentication"]["value"]["api_provider"])
        b = codex_bucket()
        b["planType"] = "unknown-safe"
        self.unknown(self.invoke(packet("codex_host_quota", {"rateLimits": b})), "plan")

    def test_unavailable_sources_and_owner_refusal_never_filled(self):
        for kind in (
            "grok_usage",
            "agy_usage",
            "muse_usage",
            "muse_model_profile",
            "dot_quota",
            "duet_quota",
        ):
            with self.subTest(kind=kind):
                r = self.invoke(packet(kind, status="not-probed", reason="not-probed"))
                self.assertEqual(r["status"], "not-probed")
                self.unknown(r, *FIELDS)
                self.invoke(packet(kind), invalid=True)
        owner = packet(
            "owner_workspace_settings", status="refused", reason="permission-refused"
        )
        for now in (NOW, STALE):
            r = self.invoke(owner, now=now)
            self.assertEqual(r["status"], "refused")
            for n in FIELDS:
                self.assertEqual(r[n]["status"], "refused")
                self.assertIsNone(r[n]["value"])
        self.invoke(packet("owner_workspace_settings"), invalid=True)
        self.invoke(
            packet(
                "owner_workspace_settings", status="unavailable", reason="not-exposed"
            ),
            invalid=True,
        )
        self.invoke(packet("codex_host_quota", {"rateLimits": codex_bucket()}))
        self.assertEqual(self.invoke(owner)["status"], "refused")

    def test_scope_binding_mismatch_freshness_and_elapsed_reset(self):
        p = packet(
            "codex_host_quota",
            {"rateLimits": codex_bucket()},
            alias="fixture-account-1",
        )
        p["observed_scope"]["account_alias"] = "fixture-account-foreign"
        r = self.invoke(p)
        self.assertEqual(r["status"], "scope-mismatch")
        self.assertEqual(r["scope"], p["expected_scope"])
        self.assertEqual(
            r["account"], {"identity_status": "unknown", "scope_alias": None}
        )
        self.assertNotIn("fixture-account-foreign", json.dumps(r))
        self.unknown(r, *FIELDS)
        # Falsifier: matching account and provider do not bind the source kind.
        # These two equal scopes both name agy_usage, not agy_login_status.
        p = packet("agy_login_status", {"signed_in": True})
        self.assertEqual(self.invoke(p)["status"], "observed")
        p["expected_scope"]["source_kind"] = "agy_usage"
        p["observed_scope"]["source_kind"] = "agy_usage"
        r = self.invoke(p)
        self.assertEqual(r["status"], "scope-mismatch")
        self.assertEqual(r["scope"], p["expected_scope"])
        self.unknown(r, *FIELDS)
        p = packet(
            "codex_host_quota", {"rateLimits": codex_bucket(reset=ELAPSED_RESET)}
        )
        (w,) = self.windows(self.invoke(p))
        self.assertEqual(
            (w["window_status"], w["reset_status"], w["resets_at"]),
            ("elapsed", "elapsed", ELAPSED_RESET),
        )
        self.assertIsNone(w["used_percent"])
        self.assertIsNone(w["remaining_percent"])
        r = self.invoke(p, now=STALE)
        self.assertEqual(
            (r["status"], r["freshness"], r["age_seconds"]), ("stale", "stale", 901)
        )
        self.assertEqual(r["quota"]["status"], "stale")
        self.assertIsNone(r["quota"]["value"])
        for bad in (
            "2026-12-24T23:59:59Z",
            "2026-12-25T00:00:00+00:00",
            "2026-12-25T00:15:00.0Z",
            "not-time",
        ):
            self.invoke(p, now=bad, invalid=True)

    def test_malformed_and_privacy_closed_schema(self):
        base = packet("codex_host_quota", {"rateLimits": codex_bucket()})
        mutations = [
            ("usedPercent", True),
            ("usedPercent", -1),
            ("usedPercent", 101),
            ("windowDurationMins", False),
            ("windowDurationMins", 0),
            ("windowDurationMins", 525601),
            ("resetsAt", -1),
            ("resetsAt", True),
            ("resetsAt", 253402300800),
        ]
        for k, value in mutations:
            p = copy.deepcopy(base)
            p["fields"]["rateLimits"]["primary"][k] = value
            self.invoke(p, invalid=True)
        for balance in ("-1", "NaN", "1e2", 1, "1.1234567890123"):
            p = copy.deepcopy(base)
            p["fields"]["rateLimits"]["credits"] = {
                "hasCredits": True,
                "unlimited": False,
                "balance": balance,
            }
            self.invoke(p, invalid=True)
        for extra, value in (
            ("authority", "admin"),
            ("fixture_only", False),
            ("effects", {}),
            ("token", "SYNTHETIC_RAW_PRIVATE_MARKER"),
        ):
            p = copy.deepcopy(base)
            p[extra] = value
            self.invoke(p, invalid=True)
        p = copy.deepcopy(base)
        p["fields"]["accountId"] = "synthetic@example.invalid"
        self.invoke(p, invalid=True)
        p = copy.deepcopy(base)
        p["fields"]["extra"] = "https://example.invalid/secret"
        self.invoke(p, invalid=True)
        p = copy.deepcopy(base)
        p["expected_scope"]["account_alias"] = "synthetic@example.invalid"
        self.invoke(p, invalid=True)
        p = copy.deepcopy(base)
        p["source"]["kind"] = "invalid-source"
        self.invoke(p, invalid=True)
        for bad in (
            b"\xff",
            b"[]",
            b"{}{}",
            b'{"source":1,"source":2}',
            b'{"a":NaN}',
            b'{"a":Infinity}',
            b" " * 16385,
            b"[" * 10 + b"0" + b"]" * 10,
        ):
            self.invoke(bad, invalid=True)

    def test_valid_packet_still_requires_fixture_and_bounded_unique_json(self):
        # Each negative would successfully normalize if its own ingress
        # protection were removed; do not use otherwise invalid seed packets.
        p = packet("agy_login_status", {"signed_in": True})
        raw = document_bytes(p)
        expected = self.invoke(raw)
        self.invoke(raw, fixture=False)
        duplicate = raw[:-1] + b', "status": "observed"}'
        self.assertEqual(json.loads(duplicate), p)
        self.invoke(duplicate, invalid=True)
        at_limit = raw + b" " * (16384 - len(raw))
        self.assertEqual(self.invoke(at_limit), expected)
        self.invoke(at_limit + b" ", invalid=True)

    def test_pure_entrypoint_no_environment_or_side_effects(self):
        # Falsifier: an actual pathlib.read_text (or another audited open),
        # provider connection or child process from the pure entry point.
        p = packet("agy_login_status", {"signed_in": True})
        expected = self.invoke(p)
        for marker in ("fixture-environment-A", "fixture-environment-B"):
            with self.subTest(marker=marker), tempfile.TemporaryDirectory() as d:
                root = Path(d)
                result = subprocess.run(
                    [sys.executable, "-B", "-c", PURE_GUARD],
                    check=False,
                    input=document_bytes([p, OBSERVED, NOW]),
                    capture_output=True,
                    env={
                        "HOME": d, "TMPDIR": d, "PATH": "/usr/bin:/bin",
                        "PYTHONPATH": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1",
                        "AGY_FIXTURE_CANARY": marker,
                    },
                    cwd=root,
                    timeout=10,
                )
                self.assertEqual(list(root.iterdir()), [])
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr, b"")
                self.assertEqual(
                    json.loads(result.stdout),
                    {"receipt": expected, "invalid_rejected": True, "unchanged": True},
                )


if __name__ == "__main__":
    unittest.main()
