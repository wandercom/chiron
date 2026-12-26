"""Fail closed on incomplete hosted owner-HTTP provenance or pytest receipts."""

import json
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

# Exact signed public-cache closure matching the already-qualified parser.
NAR_HASHES = {
    "/nix/store/4z852ls75wryn1ngv1wz99vfidx1m7ic-sqlite-3.54.1":
        "sha256-2rsHJe3ZatzmEhkBqoSPkC1pjdxOIzuaYC5P+ojx/CA=",
    "/nix/store/9rjkbsd1d6w9gaahx61sfsdm7d7nmvlv-libffi-40":
        "sha256-kG39ZNPtkqi4T0wlDy7dKoro1yQIcnico/bcEwMimWg=",
    "/nix/store/ahca5csav9rkcvjqczk86pf7r5pii8c4-zstd-1.6.0":
        "sha256-adZnSFZVO0Jo2ewnGZo4D+5U4dWy9WYzhuZEdT7ZWEs=",
    "/nix/store/jgvhxsrshvrdzpngx3hbsllzzybqrxw5-deno-2.9.8":
        "sha256-F0ru9d4RipQOgj37A65h4O5tti3n+YCfynu2QqLFc1M=",
    "/nix/store/lpl5lasi5fpb0dg80phrf8cgl7qcak3d-lcms2-2.19.1":
        "sha256-Lh7beJo2c2dQ1LfHosNiolqWmQpFixzyRxiDGeXGEWY=",
    "/nix/store/q5hl53cyi57m980lynvz7p0mvx0wsrrm-zlib-1.4":
        "sha256-CfCSVkY2LMnujo91hi14RAWbhZN+ryCdlIWmHQYpVC4=",
    "/nix/store/qmdcygwcaii0qj55zvz3zqc3m82lgnca-aws-lc-5.15.0":
        "sha256-WYiBHDGdRs+H/Z1+/vEActDOOSLDVS9RFnTE8gfT+M8=",
    "/nix/store/rh8fwh2cwxm9sbvzjpy0lwmq1sjn0qgw-libiconv-115.100.1":
        "sha256-Z8T+ynGieWEuT3bxuRKh/DwMf2jkmU5l7DG1MpSW8+A=",
}
CASES = {
    "test_static_headers_and_unique_named_binding_keep_body_evidence": 4,
    "test_headers_that_do_not_prove_a_closed_map_still_abstain": 4,
    "test_unrelated_default_does_not_relax_the_actual_binding_guard": 1,
    "test_unpaired_caller_does_not_hide_identity_exchange": 2,
    "test_complex_http_call_identity_ignores_only_external_trivia": 4,
    "test_receiver_checks_other_declared_methods_without_emitting_out_of_scope_rule": 1,
    "test_http_projected_literal_and_shorthand_comparison_is_exact": 15,
    "test_unqualified_eval_outside_proven_shorthand_keeps_scope_guard": 2,
}
TEST_CLASS = "tests.test_owner_http_regressions"
MAX_RECEIPT = 1024 * 1024


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def verify_closure(data: bytes) -> bool:
    """Check exact closure identity; Nix independently verifies signatures/contents."""
    try:
        entries = json.loads(data, object_pairs_hook=_unique_object)
        if type(entries) is not dict or set(entries) != set(NAR_HASHES):
            return False
        for path, expected in NAR_HASHES.items():
            entry = entries[path]
            if type(entry) is not dict or entry.get("narHash") != expected:
                return False
            signatures = entry.get("signatures")
            if not isinstance(signatures, list) or not any(
                isinstance(sig, str) and sig.startswith("cache.nixos.org-1:")
                and len(sig) > len("cache.nixos.org-1:") for sig in signatures
            ):
                return False
        return True
    except (ValueError, TypeError, UnicodeError, RecursionError):
        return False


def verify_receipt(data: bytes) -> bool:
    # pytest's normal JUnit output has no DTD/entity declarations.
    if len(data) > MAX_RECEIPT or b"<!" in data or b"\0" in data:
        return False
    try:
        root = ET.fromstring(data)
        if (root.tag != "testsuites" or root.attrib not in ({}, {"name": "pytest tests"})
                or len(root) != 1):
            return False
        suite = root[0]
        if (suite.tag != "testsuite" or suite.get("name") != "pytest"
                or suite.get("tests") != str(sum(CASES.values()))
                or any(suite.get(name) != "0" for name in ("errors", "failures", "skipped"))):
            return False
        names: set[str] = set()
        counts: Counter[str] = Counter()
        for case in suite:
            name = case.get("name", "")
            if (case.tag != "testcase" or case.get("classname") != TEST_CLASS or len(case)
                    or name in names or not name):
                return False
            names.add(name)
            function, separator, suffix = name.partition("[")
            if function not in CASES:
                return False
            if CASES[function] == 1 and separator:
                return False
            if CASES[function] > 1 and (
                not separator or not suffix.endswith("]") or len(suffix) <= 1
            ):
                return False
            counts[function] += 1
        return dict(counts) == CASES
    except (ET.ParseError, ValueError, RecursionError):
        return False


def main() -> int:
    if len(sys.argv) != 3 or sys.argv[1] not in ("closure", "receipt"):
        return 2
    try:
        with Path(sys.argv[2]).open("rb") as stream:
            data = stream.read(MAX_RECEIPT + 1)
        if len(data) > MAX_RECEIPT:
            return 1
        checker = verify_closure if sys.argv[1] == "closure" else verify_receipt
        if checker(data):
            print("Owner-HTTP " + sys.argv[1] + " qualified")
            return 0
    except OSError:
        pass
    print("Owner-HTTP qualification incomplete", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
