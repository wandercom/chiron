"""Pholus P0 -- deterministic, report-only specification-synthesis compiler.

This module is a pure fixture-level compiler.  It accepts inert JSON-like data
and returns inert JSON-like data.  It performs no file, network, credential,
provider, command, patch, execution, grant or mutation activity, and it never
reads source code or invokes a model.

Public API
----------
``compile_spec(packet)``
    Compile a ``pholus-input/1`` packet into a ``pholus-report/1`` report.

``evaluate_test_intent(intent, observed)``
    Literal oracle reader for the single supported test-intent schema.  It
    compares independently recorded literal expectations with supplied
    observations.  It executes nothing.

Design decisions where the contract leaves latitude
---------------------------------------------------
* ``coverage`` is read as a mapping ``family -> state``.  The single-key form
  ``{"kind": state}`` is also accepted and read as one overall declaration.
* A missing ``issuer`` key on evidence, or a missing ``issuer``/``owner`` key on
  an authority, is read as ``null`` (unknown) instead of a malformed record.
* Every authority cited by relevant normative evidence must pass every check;
  any failing citation (including ``denied``) holds the report as unknown.
* Referential-integrity failures (dangling authority citation, dangling
  supersession endpoint, malformed related record, divergent reuse of an
  immutable identifier) make the scoped report ``invalid-input``.
* A supersession that merely fails to apply (expired, unverified, wrong owner,
  not covering a revision, ...) never removes a clause.  It is preserved in
  ``diagnostics``; it is listed in ``hold_reasons`` only when the report is
  held for another reason.  A supersession cycle holds the report as a conflict.
* The issuer of a ``supersede`` authority must equal the issuer of the
  replacement evidence.
* Non-NFC strings are malformed input; they are not silently normalized.
* Valid unrelated authorities and supersessions are ignored silently; only
  evidence and malformed unrelated records appear in the ``excluded`` audit.
"""

import hashlib
import json
import re
import unicodedata
from datetime import datetime

__all__ = ["compile_spec", "evaluate_test_intent"]

INPUT_SCHEMA = "pholus-input/1"
REPORT_SCHEMA = "pholus-report/1"
COMPILER_VERSION = "pholus-p0/1"
VOCABULARY_VERSION = "stay-date/1"
TEST_INTENT_KIND = "stay-civil-date-comparison/1"
TEST_INTENT_INDEPENDENCE = "literal-calendar-order"

_PACKET_FIELDS = frozenset(
    {"schema", "manifest", "evidence", "authorities", "supersessions"}
)
_MANIFEST_FIELDS = frozenset(
    {
        "scope",
        "owner",
        "evaluation_at",
        "compiler_version",
        "vocabulary_version",
        "required_families",
        "coverage",
    }
)
_SCOPE_TEXT_FIELDS = ("domain", "entity", "field", "operation", "jurisdiction")
_SCOPE_FIELDS = frozenset(_SCOPE_TEXT_FIELDS) | frozenset({"qualifiers"})
_EVIDENCE_FIELDS = frozenset(
    {
        "ref",
        "source",
        "revision",
        "fragment",
        "digest",
        "kind",
        "scope",
        "interval",
        "issuer",
        "authority_refs",
        "proposition",
        "provenance",
    }
)
_AUTHORITY_FIELDS = frozenset(
    {
        "id",
        "issuer",
        "owner",
        "scope",
        "decision_types",
        "applies_to",
        "interval",
        "verification",
    }
)
_SUPERSESSION_FIELDS = frozenset(
    {
        "id",
        "replacement_ref",
        "displaced_refs",
        "authority_ref",
        "scope",
        "interval",
        "verification",
    }
)
_INTENT_FIELDS = frozenset(
    {
        "intent_id",
        "kind",
        "scope",
        "inputs",
        "expected",
        "falsifier",
        "normative_citations",
        "independence",
    }
)

_NORMATIVE_KINDS = frozenset({"specification", "directive"})
_OBSERVATION_KINDS = frozenset({"incident", "trace"})
_EVIDENCE_KINDS = frozenset(
    {"specification", "directive", "incident", "trace", "prior", "note"}
)
_DECISION_TYPES = frozenset({"specification", "directive", "supersede"})
_VERIFICATION_STATES = frozenset({"verified", "unknown", "denied"})
_COVERAGE_STATES = frozenset({"complete", "partial", "unknown"})

# The single typed comparison vocabulary recognized by P0.
_VOCABULARY = {
    "date-kind": frozenset({"civil-date", "utc-instant"}),
    "comparison-basis": frozenset({"stay-local-civil-date", "utc-instant"}),
}
_TERM_ORDER = ("date-kind", "comparison-basis")
# A comparison basis presumes a date kind (the semantic premise of comparison).
_COMPARISON_PREMISE = {
    "stay-local-civil-date": "civil-date",
    "utc-instant": "utc-instant",
}

# Literal independent oracle.  These values come from literal calendar order
# only; they are never derived from candidate output or observed shifts.
_ORACLE_INPUTS = {
    "stay_date": "2026-03-10",
    "fixed_offset": "-07:00",
    "reference_previous": "2026-03-09",
    "reference_equal": "2026-03-10",
}
_ORACLE_EXPECTED = {
    "semantic_key_kind": "civil-date",
    "semantic_key_date": "2026-03-10",
    "equal_reference": True,
    "after_previous": True,
}
_ORACLE_FALSIFIER = {
    "coerced_key_kind": "utc-instant",
    "projected_civil_date": "2026-03-09",
}
_EXPECTED_FIELDS = (
    "semantic_key_kind",
    "semantic_key_date",
    "equal_reference",
    "after_previous",
)

_UTC_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_DIGEST_RE = re.compile(r"[0-9a-f]{64}")

# Marks an identifier whose record exists but cannot be used.
_BROKEN = object()


# ---------------------------------------------------------------------------
# Canonicalization and identity
# ---------------------------------------------------------------------------


def _normalize(value):
    """Return a copy with every string (keys included) in Unicode NFC."""
    if isinstance(value, str):
        return unicodedata.normalize("NFC", value)
    if isinstance(value, dict):
        return {
            (unicodedata.normalize("NFC", key) if isinstance(key, str) else key): _normalize(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_normalize(item) for item in value]
    return value


def _canonical_json(value):
    return json.dumps(
        _normalize(value),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def _identity(kind, value):
    payload = _canonical_json({"kind": kind, "version": 1, "value": value})
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _fingerprint(raw):
    """Address malformed JSON without normalizing away distinct invalid variants."""
    # Malformed records are not canonical evidence. In particular, an NFC
    # scope and its invalid NFD spelling must not share a deduplication key.
    # ASCII escapes preserve the exact JSON code points, even lone surrogates.
    payload = json.dumps(
        {"kind": "unidentified-record", "version": 1, "value": raw},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )
    return "sha256:" + hashlib.sha256(payload.encode("ascii")).hexdigest()


def _clone(value):
    if isinstance(value, dict):
        return {key: _clone(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_clone(item) for item in value]
    return value


def _sorted_unique(entries):
    keyed = {}
    for entry in entries:
        keyed[_canonical_json(entry)] = entry
    return [keyed[key] for key in sorted(keyed)]


def _effects():
    return {"external_calls": 0, "mutations": 0, "grants": 0, "executed_tests": 0}


# ---------------------------------------------------------------------------
# Primitive validators
# ---------------------------------------------------------------------------


def _is_text(value, allow_empty=False):
    if not isinstance(value, str):
        return False
    if not allow_empty and value == "":
        return False
    if unicodedata.normalize("NFC", value) != value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeError:
        return False
    return True


def _is_utc(value):
    if not isinstance(value, str) or _UTC_RE.fullmatch(value) is None:
        return False
    try:
        datetime(
            int(value[0:4]),
            int(value[5:7]),
            int(value[8:10]),
            int(value[11:13]),
            int(value[14:16]),
            int(value[17:19]),
        )
    except ValueError:
        return False
    return True


def _is_civil_date(value):
    if not isinstance(value, str) or _DATE_RE.fullmatch(value) is None:
        return False
    try:
        datetime(int(value[0:4]), int(value[5:7]), int(value[8:10]))
    except ValueError:
        return False
    return True


def _is_member(value, allowed):
    return isinstance(value, str) and value in allowed


def _norm_scope(raw):
    """Return the canonical scope, or None when the scope is malformed."""
    if not isinstance(raw, dict) or set(raw.keys()) != _SCOPE_FIELDS:
        return None
    scope = {}
    for name in _SCOPE_TEXT_FIELDS:
        if not _is_text(raw[name]):
            return None
        scope[name] = raw[name]
    qualifiers = raw["qualifiers"]
    if not isinstance(qualifiers, dict):
        return None
    collected = {}
    for key, value in qualifiers.items():
        if not _is_text(key, allow_empty=True) or not _is_text(value, allow_empty=True):
            return None
        collected[key] = value
    scope["qualifiers"] = {key: collected[key] for key in sorted(collected)}
    return scope


def _norm_interval(raw):
    """Return (canonical interval, None) or (None, error token)."""
    if not isinstance(raw, dict) or set(raw.keys()) != {"from", "to"}:
        return None, "interval-malformed"
    start = raw["from"]
    end = raw["to"]
    if not _is_utc(start) or not _is_utc(end):
        return None, "interval-malformed"
    if not start < end:
        return None, "interval-bounds-invalid"
    return {"from": start, "to": end}, None


def _contains(interval, instant):
    # Half-open interval over fixed-width canonical UTC strings.
    return interval["from"] <= instant < interval["to"]


def _intersect(intervals):
    return {
        "from": max(interval["from"] for interval in intervals),
        "to": min(interval["to"] for interval in intervals),
    }


def _norm_text_set(raw, allowed=None):
    """Return a sorted, de-duplicated list of strings, or None if malformed."""
    if not isinstance(raw, list):
        return None
    items = set()
    for item in raw:
        if not _is_text(item):
            return None
        if allowed is not None and item not in allowed:
            return None
        items.add(item)
    return sorted(items)


def _norm_assertions(raw):
    """Return (canonical proposition, None) or (None, error token)."""
    if not isinstance(raw, dict) or set(raw.keys()) != {"assertions"}:
        return None, "proposition-invalid"
    items = raw["assertions"]
    if not isinstance(items, list):
        return None, "proposition-invalid"
    seen = {}
    for item in items:
        if not isinstance(item, dict) or set(item.keys()) != {"term", "value"}:
            return None, "proposition-invalid"
        term = item["term"]
        value = item["value"]
        if not _is_member(term, _VOCABULARY):
            return None, "proposition-invalid"
        if not _is_member(value, _VOCABULARY[term]):
            return None, "proposition-invalid"
        if term in seen and seen[term] != value:
            return None, "assertion-conflict"
        seen[term] = value
    assertions = [{"term": term, "value": seen[term]} for term in sorted(seen)]
    return {"assertions": assertions}, None


def _norm_observation(raw):
    """Return (canonical proposition, None) or (None, error token)."""
    fields = {"observation", "reported_civil_date", "projected_civil_date"}
    if not isinstance(raw, dict) or set(raw.keys()) != fields:
        return None, "proposition-invalid"
    observation = raw["observation"]
    if not (isinstance(observation, str) and observation == "date-shift"):
        return None, "proposition-invalid"
    reported = raw["reported_civil_date"]
    projected = raw["projected_civil_date"]
    if not _is_civil_date(reported) or not _is_civil_date(projected):
        return None, "proposition-invalid"
    return (
        {
            "observation": "date-shift",
            "reported_civil_date": reported,
            "projected_civil_date": projected,
        },
        None,
    )


# ---------------------------------------------------------------------------
# Record normalizers.  Each returns (canonical record or None, error tokens).
# ---------------------------------------------------------------------------


def _norm_evidence(raw):
    if not isinstance(raw, dict):
        return None, ["record-not-object"]
    errors = []
    keys = set(raw.keys())
    if keys != _EVIDENCE_FIELDS and keys != _EVIDENCE_FIELDS - {"issuer"}:
        errors.append("fields-not-exact")

    parts = []
    for name in ("source", "revision", "fragment"):
        value = raw.get(name)
        if _is_text(value):
            parts.append(value)
        else:
            errors.append(name + "-invalid")

    ref = raw.get("ref")
    if not _is_text(ref):
        errors.append("ref-invalid")
    elif len(parts) == 3 and ref != parts[0] + "@" + parts[1] + "#" + parts[2]:
        errors.append("ref-mismatch")

    digest = raw.get("digest")
    if not isinstance(digest, str) or _DIGEST_RE.fullmatch(digest) is None:
        errors.append("digest-invalid")

    kind = raw.get("kind")
    kind_ok = _is_member(kind, _EVIDENCE_KINDS)
    if not kind_ok:
        errors.append("kind-invalid")

    scope = _norm_scope(raw.get("scope"))
    if scope is None:
        errors.append("scope-invalid")

    interval, interval_error = _norm_interval(raw.get("interval"))
    if interval_error is not None:
        errors.append(interval_error)

    issuer = raw.get("issuer")
    if issuer is not None and not _is_text(issuer):
        errors.append("issuer-invalid")

    authority_refs = _norm_text_set(raw.get("authority_refs"))
    if authority_refs is None:
        errors.append("authority-refs-invalid")

    provenance = raw.get("provenance")
    if not _is_text(provenance):
        errors.append("provenance-invalid")

    proposition = None
    if kind_ok:
        if kind in _OBSERVATION_KINDS:
            proposition, proposition_error = _norm_observation(raw.get("proposition"))
        else:
            proposition, proposition_error = _norm_assertions(raw.get("proposition"))
        if proposition_error is not None:
            errors.append(proposition_error)

    if errors:
        return None, sorted(set(errors))
    return (
        {
            "ref": ref,
            "source": parts[0],
            "revision": parts[1],
            "fragment": parts[2],
            "digest": digest,
            "kind": kind,
            "scope": scope,
            "interval": interval,
            "issuer": issuer,
            "authority_refs": authority_refs,
            "proposition": proposition,
            "provenance": provenance,
        },
        [],
    )


def _norm_authority(raw):
    if not isinstance(raw, dict):
        return None, ["record-not-object"]
    errors = []
    keys = set(raw.keys())
    if not (keys <= _AUTHORITY_FIELDS and (_AUTHORITY_FIELDS - keys) <= {"issuer", "owner"}):
        errors.append("fields-not-exact")

    identifier = raw.get("id")
    if not _is_text(identifier):
        errors.append("id-invalid")

    issuer = raw.get("issuer")
    if issuer is not None and not _is_text(issuer):
        errors.append("issuer-invalid")

    owner = raw.get("owner")
    if owner is not None and not _is_text(owner):
        errors.append("owner-invalid")

    scope = _norm_scope(raw.get("scope"))
    if scope is None:
        errors.append("scope-invalid")

    decision_types = _norm_text_set(raw.get("decision_types"), _DECISION_TYPES)
    if decision_types is None:
        errors.append("decision-types-invalid")

    applies_to = _norm_text_set(raw.get("applies_to"))
    if applies_to is None:
        errors.append("applies-to-invalid")

    interval, interval_error = _norm_interval(raw.get("interval"))
    if interval_error is not None:
        errors.append(interval_error)

    verification = raw.get("verification")
    if not _is_member(verification, _VERIFICATION_STATES):
        errors.append("verification-invalid")

    if errors:
        return None, sorted(set(errors))
    return (
        {
            "id": identifier,
            "issuer": issuer,
            "owner": owner,
            "scope": scope,
            "decision_types": decision_types,
            "applies_to": applies_to,
            "interval": interval,
            "verification": verification,
        },
        [],
    )


def _norm_supersession(raw):
    if not isinstance(raw, dict):
        return None, ["record-not-object"]
    errors = []
    if set(raw.keys()) != _SUPERSESSION_FIELDS:
        errors.append("fields-not-exact")

    identifier = raw.get("id")
    if not _is_text(identifier):
        errors.append("id-invalid")

    replacement_ref = raw.get("replacement_ref")
    if not _is_text(replacement_ref):
        errors.append("replacement-ref-invalid")

    displaced_refs = _norm_text_set(raw.get("displaced_refs"))
    if displaced_refs is None:
        errors.append("displaced-refs-invalid")

    authority_ref = raw.get("authority_ref")
    if not _is_text(authority_ref):
        errors.append("authority-ref-invalid")

    scope = _norm_scope(raw.get("scope"))
    if scope is None:
        errors.append("scope-invalid")

    interval, interval_error = _norm_interval(raw.get("interval"))
    if interval_error is not None:
        errors.append(interval_error)

    verification = raw.get("verification")
    if not _is_member(verification, _VERIFICATION_STATES):
        errors.append("verification-invalid")

    if errors:
        return None, sorted(set(errors))
    return (
        {
            "id": identifier,
            "replacement_ref": replacement_ref,
            "displaced_refs": displaced_refs,
            "authority_ref": authority_ref,
            "scope": scope,
            "interval": interval,
            "verification": verification,
        },
        [],
    )


def _norm_coverage(raw):
    """Return the declared coverage mapping, or None when malformed."""
    if not isinstance(raw, dict):
        return None
    declared = {}
    for key, state in raw.items():
        if not isinstance(key, str) or not _is_member(state, _COVERAGE_STATES):
            return None
        if key != "kind" and key not in _EVIDENCE_KINDS:
            return None
        declared[key] = state
    if "kind" in declared and len(declared) > 1:
        return None
    return declared


def _coverage_view(required, declared):
    """Return (effective coverage, [(family, detail token)] gaps)."""
    gaps = []
    if "kind" in declared:
        # Single overall declaration applying to every required family.
        state = declared["kind"]
        view = {"kind": state}
        if state != "complete":
            subjects = list(required) if required else ["kind"]
            gaps = [(family, "coverage-" + state) for family in subjects]
        return view, gaps
    view = {family: declared[family] for family in sorted(declared)}
    for family in required:
        if family not in declared:
            view[family] = "unknown"
            gaps.append((family, "coverage-undeclared"))
        elif declared[family] != "complete":
            gaps.append((family, "coverage-" + declared[family]))
    return {family: view[family] for family in sorted(view)}, gaps


def _norm_manifest(raw):
    """Return (canonical manifest or None, error tokens, partial fields)."""
    partial = {"scope": None, "evaluation_at": None, "coverage": None}
    if not isinstance(raw, dict):
        return None, ["manifest-not-object"], partial
    errors = []
    if set(raw.keys()) != _MANIFEST_FIELDS:
        errors.append("manifest-fields-not-exact")

    scope = _norm_scope(raw.get("scope"))
    if scope is None:
        errors.append("manifest-scope-invalid")
    partial["scope"] = scope

    owner = raw.get("owner")
    if not _is_text(owner):
        errors.append("manifest-owner-invalid")

    evaluation_at = raw.get("evaluation_at")
    if _is_utc(evaluation_at):
        partial["evaluation_at"] = evaluation_at
    else:
        errors.append("manifest-evaluation-at-invalid")

    compiler_version = raw.get("compiler_version")
    if not (isinstance(compiler_version, str) and compiler_version == COMPILER_VERSION):
        errors.append("compiler-version-unsupported")

    vocabulary_version = raw.get("vocabulary_version")
    if not (isinstance(vocabulary_version, str) and vocabulary_version == VOCABULARY_VERSION):
        errors.append("vocabulary-version-unsupported")

    required = _norm_text_set(raw.get("required_families"), _EVIDENCE_KINDS)
    if required is None:
        errors.append("manifest-required-families-invalid")

    coverage = _norm_coverage(raw.get("coverage"))
    if coverage is None:
        errors.append("manifest-coverage-invalid")

    if required is not None and coverage is not None:
        partial["coverage"] = _coverage_view(required, coverage)[0]

    if errors:
        return None, sorted(set(errors)), partial
    return (
        {
            "scope": scope,
            "owner": owner,
            "evaluation_at": evaluation_at,
            "required_families": required,
            "coverage": coverage,
        },
        [],
        partial,
    )


# ---------------------------------------------------------------------------
# Report assembly helpers
# ---------------------------------------------------------------------------


def _diag(reason, subject, detail, **extra):
    entry = {"reason": reason, "subject": subject, "detail": detail}
    entry.update(extra)
    return entry


def _classified_entry(ref, kind, standing, reason, details):
    return {
        "ref": ref,
        "kind": kind,
        "standing": standing,
        "reason": reason,
        "details": sorted(set(details)),
    }


def _citation_list(pairs):
    return [
        {"evidence_ref": evidence_ref, "authority_ref": authority_ref}
        for evidence_ref, authority_ref in sorted(pairs)
    ]


def _assemble(
    scope,
    evaluation_at,
    coverage,
    disposition,
    hold_reasons,
    classified,
    clauses,
    candidate,
    support,
    hypotheses,
    test_intents,
    conflicts,
    superseded,
    diagnostics,
):
    body = _clone(
        {
            "scope": scope,
            "evaluation_at": evaluation_at,
            "compiler_version": COMPILER_VERSION,
            "vocabulary_version": VOCABULARY_VERSION,
            "coverage": coverage,
            "disposition": disposition,
            "hold_reasons": sorted(set(hold_reasons)),
            "classified": classified,
            "clauses": clauses,
            "candidate": candidate,
            "support": support,
            "hypotheses": hypotheses,
            "test_intents": test_intents,
            "conflicts": conflicts,
            "superseded": superseded,
            "diagnostics": _sorted_unique(diagnostics),
        }
    )
    scoped_report = {"report_id": _identity("scoped-report", body)}
    scoped_report.update(body)
    return scoped_report


def _report(scoped_report, excluded_pairs):
    return {
        "schema": REPORT_SCHEMA,
        "scoped_report": scoped_report,
        "excluded": [
            {"ref": ref, "reason": reason} for ref, reason in sorted(set(excluded_pairs))
        ],
        "effects": _effects(),
    }


def _invalid_packet(scope, evaluation_at, coverage, details):
    diagnostics = [
        _diag("invalid-input", "packet", token) for token in sorted(set(details))
    ]
    scoped_report = _assemble(
        scope=scope,
        evaluation_at=evaluation_at,
        coverage=coverage if coverage is not None else {},
        disposition="invalid-input",
        hold_reasons=["invalid-input"],
        classified=[],
        clauses=[],
        candidate=None,
        support=None,
        hypotheses=[],
        test_intents=[],
        conflicts=[],
        superseded=[],
        diagnostics=diagnostics,
    )
    return _report(scoped_report, [])


def _group_records(records, normalizer, id_field):
    """Group records by identifier; exact duplicates collapse per group.

    Returns ``{identifier: {fingerprint: (canonical, errors, scope, raw)}}``.
    ``scope`` is the well-formed scope of the record, or None when the scope
    cannot be established.
    """
    groups = {}
    for raw in records:
        canonical, errors = normalizer(raw)
        if canonical is not None:
            key = canonical[id_field]
            fingerprint = _canonical_json(canonical)
            scope = canonical["scope"]
        else:
            fingerprint = _fingerprint(raw)
            identifier = raw.get(id_field) if isinstance(raw, dict) else None
            key = identifier if _is_text(identifier) else "unidentified:" + fingerprint
            scope = _norm_scope(raw.get("scope")) if isinstance(raw, dict) else None
        groups.setdefault(key, {})[fingerprint] = (canonical, errors, scope, raw)
    return groups


def _raw_supersession_refs(raw):
    refs = set()
    if isinstance(raw, dict):
        replacement = raw.get("replacement_ref")
        if isinstance(replacement, str):
            refs.add(replacement)
        displaced = raw.get("displaced_refs")
        if isinstance(displaced, list):
            for item in displaced:
                if isinstance(item, str):
                    refs.add(item)
    return refs


def _authority_failures(authority, decision, refs, issuer, owner, target, at, check_issuer=True):
    """Return the set of reasons an authority cannot back a decision."""
    failures = set()
    verification = authority["verification"]
    if verification == "unknown":
        failures.add("authority-unverified")
    elif verification == "denied":
        failures.add("authority-denied")
    if authority["owner"] is None:
        failures.add("authority-owner-missing")
    elif authority["owner"] != owner:
        failures.add("owner-mismatch")
    if check_issuer:
        if authority["issuer"] is None:
            failures.add("authority-issuer-missing")
        elif issuer is not None and authority["issuer"] != issuer:
            failures.add("issuer-mismatch")
    if authority["scope"] != target:
        failures.add("authority-scope-mismatch")
    if decision not in authority["decision_types"]:
        failures.add("decision-type-mismatch")
    if any(ref not in authority["applies_to"] for ref in refs):
        failures.add("revision-not-covered")
    if not _contains(authority["interval"], at):
        failures.add("authority-outside-interval")
    return failures


def _build_test_intent(scope, citations):
    body = {
        "kind": TEST_INTENT_KIND,
        "scope": _clone(scope),
        "inputs": dict(_ORACLE_INPUTS),
        "expected": dict(_ORACLE_EXPECTED),
        "falsifier": dict(_ORACLE_FALSIFIER),
        "normative_citations": _clone(citations),
        "independence": TEST_INTENT_INDEPENDENCE,
    }
    intent = {"intent_id": _identity("test-intent", body)}
    intent.update(body)
    return intent


# ---------------------------------------------------------------------------
# Compiler
# ---------------------------------------------------------------------------


def compile_spec(packet):
    """Compile a ``pholus-input/1`` packet into an inert ``pholus-report/1``.

    Deterministic, does not mutate ``packet`` and never raises for malformed
    plain data: malformed input yields an explicit ``invalid-input`` report.
    """
    try:
        return _compile(packet)
    except Exception:
        return _invalid_packet(None, None, None, ["unprocessable-input"])


def _candidate_partition(packet, target, at, interval, clauses, groups):
    """Retain the contiguous support cell; re-evaluate only semantic boundaries.

    A compatible additional citation need not invalidate existing support.
    Observation-only and unrelated evidence cannot shorten this interval.
    """
    before, after = interval["from"], interval["to"]
    boundaries = {before, after}
    for record_groups in groups:
        for variants in record_groups.values():
            for record, _errors, scope, _raw in variants.values():
                if record is not None and scope == target:
                    if "kind" in record and record["kind"] not in _NORMATIVE_KINDS:
                        continue
                    for boundary in record["interval"].values():
                        if before < boundary < after:
                            boundaries.add(boundary)
    ordered = sorted(boundaries)
    current = next(i for i in range(len(ordered) - 1)
                   if ordered[i] <= at < ordered[i + 1])

    def semantics(items):
        return {
            (clause["term"], clause["value"]): {
                (pair["evidence_ref"], pair["authority_ref"])
                for pair in clause["citations"]
            }
            for clause in items
        }

    expected = semantics(clauses)

    def supported(boundary):
        # The compiler's interval-relevant inputs are constant inside each
        # half-open cell; evaluating its first instant is sufficient.
        probe = {**packet, "manifest": {**packet["manifest"], "evaluation_at": boundary}}
        report = _compile(probe, partition=False)["scoped_report"]
        if report["disposition"] != "supported-candidate":
            return False
        observed = semantics(report["clauses"])
        return expected.keys() == observed.keys() and all(
            expected[key] <= observed[key] for key in expected
        )

    left = current
    while left > 0 and supported(ordered[left - 1]):
        left -= 1
    right = current + 1
    while right < len(ordered) - 1 and supported(ordered[right]):
        right += 1
    return {"from": ordered[left], "to": ordered[right]}


def _compile(packet, *, partition=True):
    if not isinstance(packet, dict):
        return _invalid_packet(None, None, None, ["packet-not-object"])

    details = []
    if set(packet.keys()) != _PACKET_FIELDS:
        details.append("packet-fields-not-exact")
    schema = packet.get("schema")
    if not (isinstance(schema, str) and schema == INPUT_SCHEMA):
        details.append("schema-unsupported")
    manifest, manifest_errors, partial = _norm_manifest(packet.get("manifest"))
    details.extend(manifest_errors)
    for name in ("evidence", "authorities", "supersessions"):
        if not isinstance(packet.get(name), list):
            details.append(name + "-not-list")
    if details or manifest is None:
        return _invalid_packet(
            partial["scope"], partial["evaluation_at"], partial["coverage"], details
        )

    target = manifest["scope"]
    at = manifest["evaluation_at"]
    owner = manifest["owner"]
    coverage, gaps = _coverage_view(manifest["required_families"], manifest["coverage"])

    excluded = set()
    diagnostics = []
    classified = {}
    invalid = False
    supersession_failed = False

    # ---- 1. Evidence: validate, collapse duplicates, partition ------------
    evidence_groups = _group_records(packet["evidence"], _norm_evidence, "ref")
    relevant = {}
    for key in sorted(evidence_groups):
        variants = list(evidence_groups[key].values())
        if len(variants) > 1:
            # One immutable reference with divergent content.
            if any(scope is None or scope == target for _c, _e, scope, _r in variants):
                invalid = True
                classified[key] = _classified_entry(
                    key, None, "invalid", "invalid-input", ["conflicting-immutable-ref"]
                )
                diagnostics.append(_diag("invalid-input", key, "conflicting-immutable-ref"))
            else:
                excluded.add((key, "invalid-unrelated"))
            continue
        canonical, errors, scope, _raw = variants[0]
        if canonical is None:
            if scope is not None and scope != target:
                # Known unrelated malformed content: audit only.
                excluded.add((key, "invalid-unrelated"))
            else:
                invalid = True
                classified[key] = _classified_entry(
                    key, None, "invalid", "invalid-input", errors
                )
                for token in errors:
                    diagnostics.append(_diag("invalid-input", key, token))
            continue
        if scope != target:
            excluded.add((key, "scope-mismatch"))
            continue
        if not _contains(canonical["interval"], at):
            excluded.add((key, "outside-effective-interval"))
            continue
        relevant[key] = canonical

    relevant_refs = set(relevant)

    # ---- 2. Supersessions: validate and decide relatedness ----------------
    supersession_groups = _group_records(
        packet["supersessions"], _norm_supersession, "id"
    )
    related_supersessions = {}
    for key in sorted(supersession_groups):
        variants = list(supersession_groups[key].values())
        related_flags = []
        for canonical, _errors, scope, raw in variants:
            if canonical is not None:
                refs = set(canonical["displaced_refs"])
                refs.add(canonical["replacement_ref"])
            else:
                refs = _raw_supersession_refs(raw)
            related_flags.append(
                scope is None or scope == target or bool(refs & relevant_refs)
            )
        if len(variants) > 1:
            if any(related_flags):
                invalid = True
                supersession_failed = True
                diagnostics.append(_diag("invalid-input", key, "conflicting-immutable-id"))
                diagnostics.append(
                    _diag("invalid-supersession", key, "conflicting-immutable-id")
                )
            else:
                excluded.add((key, "invalid-unrelated"))
            continue
        canonical, errors, _scope, _raw = variants[0]
        if canonical is None:
            if related_flags[0]:
                invalid = True
                supersession_failed = True
                for token in errors:
                    diagnostics.append(_diag("invalid-input", key, token))
                diagnostics.append(
                    _diag("invalid-supersession", key, "malformed-supersession")
                )
            else:
                excluded.add((key, "invalid-unrelated"))
            continue
        if related_flags[0]:
            related_supersessions[key] = canonical
        # A well-formed supersession for another scope is ignored.

    # ---- 3. Authorities: validate; only cited authorities matter ----------
    cited = set()
    for record in relevant.values():
        if record["kind"] in _NORMATIVE_KINDS:
            cited.update(record["authority_refs"])
    for record in related_supersessions.values():
        cited.add(record["authority_ref"])

    authority_groups = _group_records(packet["authorities"], _norm_authority, "id")
    authorities = {}
    for key in sorted(authority_groups):
        variants = list(authority_groups[key].values())
        if len(variants) > 1:
            authorities[key] = _BROKEN
            if key in cited or any(
                scope is None or scope == target for _c, _e, scope, _r in variants
            ):
                invalid = True
                diagnostics.append(_diag("invalid-input", key, "conflicting-immutable-id"))
            else:
                excluded.add((key, "invalid-unrelated"))
            continue
        canonical, errors, scope, _raw = variants[0]
        if canonical is None:
            authorities[key] = _BROKEN
            if key in cited or scope is None or scope == target:
                invalid = True
                for token in errors:
                    diagnostics.append(_diag("invalid-input", key, token))
            else:
                excluded.add((key, "invalid-unrelated"))
            continue
        authorities[key] = canonical

    # ---- 4. Authority determination for relevant normative evidence -------
    eligible = {}  # ref -> [verified applicable authority records]
    unknown = {}  # ref -> set(detail tokens)
    broken = {}  # ref -> set(detail tokens)
    for ref in sorted(relevant):
        record = relevant[ref]
        kind = record["kind"]
        if kind not in _NORMATIVE_KINDS:
            continue
        reasons = set()
        defects = set()
        verified = []
        if record["issuer"] is None:
            reasons.add("issuer-missing")
        if not record["authority_refs"]:
            reasons.add("authority-missing")
        for authority_id in record["authority_refs"]:
            authority = authorities.get(authority_id)
            if authority is None:
                defects.add("dangling-authority-ref")
            elif authority is _BROKEN:
                defects.add("authority-record-invalid")
            else:
                failures = _authority_failures(
                    authority, kind, [ref], record["issuer"], owner, target, at
                )
                if failures:
                    reasons |= failures
                else:
                    verified.append(authority)
        if defects:
            broken[ref] = defects | reasons
        elif reasons:
            unknown[ref] = reasons
        else:
            eligible[ref] = verified

    # ---- 5. Supersession reconciliation -----------------------------------
    failed = {}  # supersession id -> set(detail tokens)
    viable = {}
    for sid in sorted(related_supersessions):
        sup = related_supersessions[sid]
        failures = set()
        dangling = set()
        if sup["scope"] != target:
            failures.add("supersession-scope-mismatch")
        if sup["verification"] == "unknown":
            failures.add("supersession-unverified")
        elif sup["verification"] == "denied":
            failures.add("supersession-denied")
        if not _contains(sup["interval"], at):
            failures.add("supersession-outside-interval")

        replacement = sup["replacement_ref"]
        replacement_known = False
        if replacement not in evidence_groups:
            dangling.add("replacement-ref-dangling")
        elif replacement not in relevant:
            failures.add("replacement-not-relevant")
        elif relevant[replacement]["kind"] not in _NORMATIVE_KINDS:
            failures.add("replacement-not-normative")
        else:
            replacement_known = True
            if replacement not in eligible:
                failures.add("replacement-not-eligible")

        for displaced_ref in sup["displaced_refs"]:
            if displaced_ref not in evidence_groups:
                dangling.add("displaced-ref-dangling")
            elif displaced_ref not in relevant:
                failures.add("displaced-not-relevant")
            elif relevant[displaced_ref]["kind"] not in _NORMATIVE_KINDS:
                failures.add("displaced-not-normative")

        authority = authorities.get(sup["authority_ref"])
        if authority is None:
            dangling.add("authority-ref-dangling")
        elif authority is _BROKEN:
            dangling.add("authority-record-invalid")
        else:
            issuer = relevant[replacement]["issuer"] if replacement_known else None
            failures |= _authority_failures(
                authority,
                "supersede",
                [replacement] + list(sup["displaced_refs"]),
                issuer,
                owner,
                target,
                at,
                check_issuer=replacement_known,
            )

        if dangling:
            invalid = True
            for token in sorted(dangling):
                diagnostics.append(_diag("invalid-input", sid, token))
            failures |= dangling
        if failures:
            failed[sid] = failures
        else:
            viable[sid] = sup

    # Cycles among otherwise-valid supersessions: no winner.
    edges = {}
    for sup in viable.values():
        edges.setdefault(sup["replacement_ref"], set()).update(sup["displaced_refs"])

    def _reaches(start, goal):
        seen = set()
        stack = [start]
        while stack:
            node = stack.pop()
            if node == goal:
                return True
            if node in seen:
                continue
            seen.add(node)
            stack.extend(sorted(edges.get(node, ())))
        return False

    cyclic = [
        sid
        for sid in sorted(viable)
        if any(
            _reaches(displaced_ref, viable[sid]["replacement_ref"])
            for displaced_ref in viable[sid]["displaced_refs"]
        )
    ]
    cycle = bool(cyclic)
    for sid in cyclic:
        failed[sid] = {"supersession-cycle"}
        del viable[sid]

    for sid in sorted(failed):
        sup = related_supersessions[sid]
        for token in sorted(failed[sid]):
            diagnostics.append(
                _diag(
                    "invalid-supersession",
                    sid,
                    token,
                    replacement_ref=sup["replacement_ref"],
                    displaced_refs=list(sup["displaced_refs"]),
                    authority_ref=sup["authority_ref"],
                )
            )
    if failed:
        supersession_failed = True

    displaced = set()
    superseded = []
    supersession_bounds = []
    for sid in sorted(viable):
        sup = viable[sid]
        authority = authorities[sup["authority_ref"]]
        # Every named evidence endpoint must remain relevant for this
        # supersession to stay viable. Bound the whole relationship by the
        # intervals of all endpoints, not only its own authority.
        effective = _intersect(
            [sup["interval"], authority["interval"], relevant[sup["replacement_ref"]]["interval"]]
            + [item["interval"] for item in eligible[sup["replacement_ref"]]]
            + [relevant[ref]["interval"] for ref in sup["displaced_refs"]]
        )
        if sup["displaced_refs"]:
            supersession_bounds.append(effective)
        for displaced_ref in sup["displaced_refs"]:
            displaced.add(displaced_ref)
            superseded.append(
                {
                    "supersession_id": sid,
                    "replacement_ref": sup["replacement_ref"],
                    "displaced_ref": displaced_ref,
                    "authority_ref": sup["authority_ref"],
                    "interval": dict(sup["interval"]),
                    "effective_interval": dict(effective),
                }
            )
    superseded.sort(
        key=lambda item: (
            item["displaced_ref"],
            item["replacement_ref"],
            item["supersession_id"],
        )
    )

    # ---- 6. Classification -------------------------------------------------
    authority_unknown = False
    for ref in sorted(relevant):
        record = relevant[ref]
        kind = record["kind"]
        if kind in _OBSERVATION_KINDS:
            classified[ref] = _classified_entry(
                ref, kind, "observation", "observation-only", []
            )
        elif kind == "prior":
            classified[ref] = _classified_entry(
                ref, kind, "advisory", "advisory-prior", ["no-normative-standing"]
            )
        elif kind == "note":
            classified[ref] = _classified_entry(
                ref,
                kind,
                "non-authoritative",
                "non-authoritative-note",
                ["override-unsupported"],
            )
        elif ref in broken:
            invalid = True
            classified[ref] = _classified_entry(
                ref, kind, "invalid", "invalid-input", broken[ref]
            )
            for token in sorted(broken[ref]):
                diagnostics.append(_diag("invalid-input", ref, token))
        elif ref in displaced:
            classified[ref] = _classified_entry(
                ref, kind, "superseded", "superseded", ["explicit-verified-supersession"]
            )
        elif ref in unknown:
            authority_unknown = True
            classified[ref] = _classified_entry(
                ref, kind, "unknown", "authority-unknown", unknown[ref]
            )
            for token in sorted(unknown[ref]):
                diagnostics.append(_diag("authority-unknown", ref, token))
        else:
            classified[ref] = _classified_entry(
                ref, kind, "normative", "verified-authority", []
            )

    # ---- 7. Clause synthesis from eligible, non-displaced evidence --------
    active = {ref: eligible[ref] for ref in eligible if ref not in displaced}
    asserted = {}  # (term, value) -> set(refs)
    for ref in sorted(active):
        for assertion in relevant[ref]["proposition"]["assertions"]:
            asserted.setdefault((assertion["term"], assertion["value"]), set()).add(ref)

    def _pairs(refs):
        return {
            (ref, authority["id"]) for ref in refs for authority in active[ref]
        }

    def _bounds(refs):
        intervals = []
        for ref in refs:
            intervals.append(relevant[ref]["interval"])
            for authority in active[ref]:
                intervals.append(authority["interval"])
        return _intersect(intervals)

    values_by_term = {
        term: sorted(value for (name, value) in asserted if name == term)
        for term in _TERM_ORDER
    }

    clauses = []
    for term in _TERM_ORDER:
        for value in values_by_term[term]:
            supporters = set(asserted[(term, value)])
            if term == "comparison-basis":
                # The semantic premise must support the comparison.
                supporters |= asserted.get(
                    ("date-kind", _COMPARISON_PREMISE[value]), set()
                )
            interval = _bounds(supporters)
            body = {
                "term": term,
                "value": value,
                "scope": _clone(target),
                "interval": interval,
            }
            clause = {"clause_id": _identity("clause", body)}
            clause.update(body)
            clause["citations"] = _citation_list(_pairs(supporters))
            clauses.append(clause)

    # ---- 8. Conflict detection (never selects a winner) -------------------
    def _conflict(term, basis, alternatives):
        ordered = sorted(alternatives, key=lambda item: item[0])
        all_refs = set()
        for _value, refs in ordered:
            all_refs |= refs
        body = {
            "term": term,
            "basis": basis,
            "values": [value for value, _refs in ordered],
            "evidence_refs": sorted(all_refs),
            "citations": _citation_list(_pairs(all_refs)),
            "alternatives": [
                {
                    "value": value,
                    "evidence_refs": sorted(refs),
                    "citations": _citation_list(_pairs(refs)),
                }
                for value, refs in ordered
            ],
        }
        record = {"conflict_id": _identity("conflict", body)}
        record.update(body)
        return record

    conflicts = []
    for term in _TERM_ORDER:
        values = values_by_term[term]
        if len(values) > 1:
            conflicts.append(
                _conflict(
                    term,
                    "direct-assertion",
                    [(value, set(asserted[(term, value)])) for value in values],
                )
            )
            diagnostics.append(
                _diag("normative-conflict", term, "mutually-exclusive-values")
            )
    if not conflicts:
        kinds = values_by_term["date-kind"]
        bases = values_by_term["comparison-basis"]
        if len(kinds) == 1 and len(bases) == 1:
            premise = _COMPARISON_PREMISE[bases[0]]
            if premise != kinds[0]:
                # The uncontested comparison basis presumes a date kind that
                # contradicts the uncontested asserted date kind.
                conflicts.append(
                    _conflict(
                        "date-kind",
                        "comparison-premise",
                        [
                            (kinds[0], set(asserted[("date-kind", kinds[0])])),
                            (premise, set(asserted[("comparison-basis", bases[0])])),
                        ],
                    )
                )
                diagnostics.append(
                    _diag("normative-conflict", "date-kind", "comparison-premise-mismatch")
                )

    # ---- 9. Hypotheses (observation-only; never clauses) -------------------
    observations = {}
    for ref in sorted(relevant):
        record = relevant[ref]
        if record["kind"] in _OBSERVATION_KINDS:
            key = _canonical_json(record["proposition"])
            observations.setdefault(key, (record["proposition"], []))[1].append(ref)
    hypotheses = []
    for key in sorted(observations):
        proposition, refs = observations[key]
        body = {
            "kind": "observation-only",
            "proposition": dict(proposition),
            "evidence_refs": sorted(refs),
        }
        hypothesis = {"hypothesis_id": _identity("hypothesis", body)}
        hypothesis.update(body)
        hypotheses.append(hypothesis)

    # ---- 10. Holds and disposition ------------------------------------------
    for family, detail in gaps:
        diagnostics.append(_diag("coverage-incomplete", family, detail))

    holds = set()
    if invalid:
        holds.add("invalid-input")
    if authority_unknown:
        holds.add("authority-unknown")
    if gaps:
        holds.add("coverage-incomplete")
    if conflicts or cycle:
        holds.add("normative-conflict")
    if supersession_failed and holds:
        holds.add("invalid-supersession")

    if invalid:
        disposition = "invalid-input"
    elif conflicts or cycle:
        disposition = "held-conflict"
    elif holds:
        disposition = "held-unknown"
    elif clauses:
        disposition = "supported-candidate"
    else:
        disposition = "hypothesis-only"

    # ---- 11. Candidate, support and independent test intent ----------------
    candidate = None
    support = None
    test_intents = []
    if disposition == "supported-candidate":
        candidate_interval = _intersect(
            [clause["interval"] for clause in clauses] + supersession_bounds
        )
        if partition:
            candidate_interval = _candidate_partition(
                packet, target, at, candidate_interval, clauses,
                (evidence_groups, authority_groups, supersession_groups),
            )
        candidate_body = {
            "clause_ids": [clause["clause_id"] for clause in clauses],
            "interval": candidate_interval,
        }
        candidate = {"candidate_id": _identity("candidate", candidate_body)}
        candidate.update(candidate_body)

        pairs = set()
        for clause in clauses:
            for citation in clause["citations"]:
                pairs.add((citation["evidence_ref"], citation["authority_ref"]))
        citations = _citation_list(pairs)
        evidence_records = [
            _clone(relevant[ref]) for ref in sorted({ref for ref, _a in pairs})
        ]
        authority_records = [
            _clone(authorities[authority_id])
            for authority_id in sorted({authority_id for _r, authority_id in pairs})
        ]
        support_id = _identity(
            "support",
            {
                "candidate_id": candidate["candidate_id"],
                "citations": citations,
                "authority_records": authority_records,
                "evidence_records": evidence_records,
            },
        )
        support = {
            "support_id": support_id,
            "candidate_id": candidate["candidate_id"],
            "citations": citations,
        }

        asserted_pairs = {(clause["term"], clause["value"]) for clause in clauses}
        if asserted_pairs == {
            ("date-kind", "civil-date"),
            ("comparison-basis", "stay-local-civil-date"),
        }:
            # The only vocabulary combination with an independent oracle.
            test_intents.append(_build_test_intent(target, citations))

    scoped_report = _assemble(
        scope=target,
        evaluation_at=at,
        coverage=coverage,
        disposition=disposition,
        hold_reasons=sorted(holds),
        classified=[classified[ref] for ref in sorted(classified)],
        clauses=clauses,
        candidate=candidate,
        support=support,
        hypotheses=hypotheses,
        test_intents=test_intents,
        conflicts=conflicts,
        superseded=superseded,
        diagnostics=diagnostics,
    )
    return _report(scoped_report, excluded)


# ---------------------------------------------------------------------------
# Literal oracle reader
# ---------------------------------------------------------------------------


def _same(left, right):
    """Exact typed equality: booleans never coerce to numbers."""
    if isinstance(right, dict):
        if not isinstance(left, dict) or set(left.keys()) != set(right.keys()):
            return False
        return all(_same(left[key], right[key]) for key in right)
    return type(left) is type(right) and left == right


def _evaluation(disposition, violations, unknown, diagnostics, intent_id=None):
    return {
        "disposition": disposition,
        "violations": sorted(violations),
        "unknown": sorted(unknown),
        "diagnostics": sorted(set(diagnostics)),
        "intent_id": intent_id,
        "effects": _effects(),
    }


def _intent_errors(intent):
    if not isinstance(intent, dict):
        return ["intent-not-object"]
    errors = []
    if set(intent.keys()) != _INTENT_FIELDS:
        errors.append("intent-fields-not-exact")
    if not _is_text(intent.get("intent_id")):
        errors.append("intent-id-invalid")
    kind = intent.get("kind")
    if not (isinstance(kind, str) and kind == TEST_INTENT_KIND):
        errors.append("oracle-unsupported")
    if _norm_scope(intent.get("scope")) is None:
        errors.append("intent-scope-invalid")
    if not _same(intent.get("inputs"), _ORACLE_INPUTS):
        errors.append("intent-inputs-unsupported")
    if not _same(intent.get("expected"), _ORACLE_EXPECTED):
        errors.append("intent-expected-unsupported")
    if not _same(intent.get("falsifier"), _ORACLE_FALSIFIER):
        errors.append("intent-falsifier-unsupported")
    independence = intent.get("independence")
    if not (isinstance(independence, str) and independence == TEST_INTENT_INDEPENDENCE):
        errors.append("intent-independence-unsupported")
    citations = intent.get("normative_citations")
    if not isinstance(citations, list):
        errors.append("intent-citations-invalid")
    else:
        for citation in citations:
            if (
                not isinstance(citation, dict)
                or set(citation.keys()) != {"evidence_ref", "authority_ref"}
                or not _is_text(citation["evidence_ref"])
                or not _is_text(citation["authority_ref"])
            ):
                errors.append("intent-citations-invalid")
                break
    if not errors:
        body = {key: value for key, value in intent.items() if key != "intent_id"}
        if intent["intent_id"] != _identity("test-intent", body):
            errors.append("intent-id-mismatch")
    return errors


def evaluate_test_intent(intent, observed):
    """Read a supported test intent against supplied observations.

    This is a pure literal comparison, not an execution engine.  The expected
    values are the fixed literal calendar-order oracle; candidate output,
    incident or trace output, source code, timezone conversion and models are
    never consulted.  An absent or null property is ``unknown``, a
    contradicting property is ``violated`` (violation takes precedence), and
    a malformed intent or unsupported oracle is ``invalid-input``.
    """
    try:
        return _evaluate(intent, observed)
    except Exception:
        return _evaluation("invalid-input", [], [], ["unprocessable-input"])


def _evaluate(intent, observed):
    errors = _intent_errors(intent)
    if errors:
        return _evaluation("invalid-input", [], [], errors)
    intent_id = intent["intent_id"]
    if not isinstance(observed, dict):
        return _evaluation("invalid-input", [], [], ["observed-not-object"], intent_id)
    for key in observed.keys():
        if not (isinstance(key, str) and key in _ORACLE_EXPECTED):
            return _evaluation(
                "invalid-input", [], [], ["observed-field-unsupported"], intent_id
            )

    violations = []
    unknown = []
    for field in _EXPECTED_FIELDS:
        if field not in observed or observed[field] is None:
            unknown.append(field)
        elif not _same(observed[field], _ORACLE_EXPECTED[field]):
            violations.append(field)

    if violations:
        disposition = "violated"
    elif unknown:
        disposition = "unknown"
    else:
        disposition = "satisfied"
    return _evaluation(disposition, violations, unknown, [], intent_id)