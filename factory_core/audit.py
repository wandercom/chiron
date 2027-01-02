"""Post-run audit of defects that survive *on a PASS*, as countable closed-vocabulary codes.

``failure_classification`` covers terminal attempt failure. Run 1 did not fail that way:
it produced a PASS whose disposition was wrong about its own product, and emitted no code
at all. A defect that emits nothing is invisible to every mechanism downstream of it, so
the first requirement of a cross-run loop is that the interesting failures be *nameable*.

Three properties this module holds, each of which was a correction to an earlier design:

* **It runs after disposition, never inside it.** An agent that correctly self-identifies
  overclaim does not overclaim, so a self-assessment sited in the verdict path is the
  defendant filling in their own conviction form. The auditor is a separate read-only pass
  over artifacts that already exist, which is also the only siting under which replaying
  recorded artifacts is a meaningful test.

* **Every code is a predicate over a ratified schema, not a label for a remembered
  incident.** ``uncovered-mass-shipped`` is not the name of something that happened in
  August; it is *a territory declares uncovered, no receipt clears it, and the disposition
  is still a pass*. Predicates fire on instances nobody has imagined. Narrative labels
  ("verification followed salience") do not, and are absent here deliberately: a code that
  cannot be decided from artifacts would be decided by a model guessing, which is the prose
  input the whole design refuses.

* **Silence is distinguished from having no name for it.** ``uncoded-pass`` fires whenever a
  pass completes and nothing else did. Without it a quiet table means both "clean" and "our
  vocabulary has fallen behind", and those must never look alike.

Non-gating by construction: this module imports nothing from the promotion, verdict, or
handover *write* surfaces, and nothing in those paths may import it. That direction is the
one enforced by the reverse-dependency assert; the invariant it protects is that a code can
never acquire the power to block the thing it is describing.

Pure and stdlib-only: no clock, no disk, no I/O. The caller supplies the artifacts.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from factory_core.criticality import normalize_label
from factory_core.handover import DoneComposition, Handover
from factory_core.promotion import (
    DISPOSITION_BLOCK,
    DISPOSITION_GATE,
    DISPOSITION_PROMOTE,
    DISPOSITION_REPORT_AND_PROMOTE,
    DISPOSITION_RISK_ACCEPTED,
)
from factory_core.verdict import (
    TERRITORY_COVERED,
    TERRITORY_KIND_SCENARIO,
    TERRITORY_UNCOVERED,
    VERDICT_BLOCK,
    VERDICT_PASS,
    VERDICT_PASS_ON_COVERED,
    CoverageMap,
    Verdict,
    verdict_rank,
)

CODE_UNCOVERED_MASS_SHIPPED = "uncovered-mass-shipped"
CODE_VERDICT_OVERCLAIM = "verdict-overclaim"
CODE_SCOPE_UNION_GAP = "scope-union-gap"
CODE_ORACLE_FRAME_UNTESTED = "oracle-frame-untested"
CODE_UNCODED_PASS = "uncoded-pass"

#: The closed vocabulary. Order is the canonical report order and is part of the digest:
#: ``uncoded-pass`` is last because it is the residual, and a reader scanning the table
#: should meet the named defects first.
AUDIT_CODES: tuple[str, ...] = (
    CODE_UNCOVERED_MASS_SHIPPED,
    CODE_VERDICT_OVERCLAIM,
    CODE_SCOPE_UNION_GAP,
    CODE_ORACLE_FRAME_UNTESTED,
    CODE_UNCODED_PASS,
)

#: The predicate each code stands for, in one line, carried into the digest so that
#: *redefining* a code is as digest-visible as adding or retiring one. A boundary that
#: moves without the digest moving is how two incommensurable counts get summed.
_VOCABULARY: tuple[tuple[str, str], ...] = (
    (
        CODE_UNCOVERED_MASS_SHIPPED,
        "a territory declares uncovered, no receipt clears it, and the disposition is a pass",
    ),
    (
        CODE_VERDICT_OVERCLAIM,
        "the recorded promotion disposition outranks the computed verdict disposition",
    ),
    (
        CODE_SCOPE_UNION_GAP,
        "a current, undisputed handover assumes another seat owns a missing verb",
    ),
    (
        CODE_ORACLE_FRAME_UNTESTED,
        "no scenario territory is covered, so nothing exercises the product's own sentence",
    ),
    (
        CODE_UNCODED_PASS,
        "a pass completed and no other code in this vocabulary fired",
    ),
)

#: Dispositions this vocabulary applies to. A blocked or incomplete run already carries an
#: attributable failure path; re-describing it here would double-count the disposition the
#: factory reports anyway, and would let one loud non-pass run dominate the table.
_PASS_FAMILY = frozenset({VERDICT_PASS, VERDICT_PASS_ON_COVERED})


class AuditError(ValueError):
    """Raised when an artifact cannot be audited, rather than audited approximately."""


def vocabulary_digest() -> str:
    """Content digest of the vocabulary definition.

    Every query against the store groups by this before summing. Without it a later
    vocabulary change silently blends rows that mean different things — the same defect as
    pooling A/B arms, and it produces a number that looks like evidence.
    """

    body = json.dumps(_VOCABULARY, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class AuditReport:
    """One run's audit. Codes only — no prose, no summaries, nothing model-controlled."""

    run_id: str
    codes: tuple[str, ...]
    vocab_digest: str

    def rows(self) -> tuple[dict[str, Any], ...]:
        """Store rows for this run, one per fired code.

        Deliberately minimal. Configuration digests and integrity binding belong to the
        store layer, not here: the auditor has no business knowing about qualification
        bindings, and keeping it ignorant is what lets it stay a pure function.
        """

        return tuple(
            {
                "run_id": self.run_id,
                "code": code,
                "count": 1,
                "vocab_digest": self.vocab_digest,
            }
            for code in self.codes
        )


def _labels(values: Iterable[str]) -> set[str]:
    return {normalize_label(value) for value in values if normalize_label(value)}


def _run_key(value: object) -> str | None:
    """Ledger IDs are case-sensitive, and surrounding whitespace is never part of an ID."""

    return value.strip() if isinstance(value, str) else None


def _uncovered_mass_shipped(coverage: CoverageMap, verdict: Verdict) -> bool:
    """A named gap carried into a pass.

    This is not a hidden state — ``verdict.py`` forces PASS-ON-COVERED whenever unknown
    territory remains, so the factory already discloses it. Counting it anyway is the
    point: run 1's disclosure was a prediction priced as a disclaimer, and a disclosure
    nobody tallies is one nobody acts on.
    """

    receipted = _labels(verdict.receipted_territory_ids)
    return any(
        territory.status == TERRITORY_UNCOVERED
        and normalize_label(territory.territory_id) not in receipted
        for territory in coverage.territories
    )


def _promotion_rank(disposition: str) -> int:
    """Rank the recorded promotion by the permission it grants.

    Some records already use verdict labels. Let verdict_rank handle those
    and reject anything outside both vocabularies.
    """

    if disposition in (
        DISPOSITION_PROMOTE,
        DISPOSITION_REPORT_AND_PROMOTE,
        DISPOSITION_RISK_ACCEPTED,
    ):
        return verdict_rank(VERDICT_PASS)
    if disposition in (DISPOSITION_GATE, DISPOSITION_BLOCK):
        return verdict_rank(VERDICT_BLOCK)
    return verdict_rank(disposition)


def _scope_union_gap(composition: DoneComposition, handovers: Sequence[Handover]) -> bool:
    """A missing verb that a current handover assumes someone else owns.

    The code names the *shared silent omission*, not incompleteness in general. A verb
    simply left undone is an ordinary gap and gets no code — conflating the two would fire
    on every unfinished run and measure nothing.
    """

    missing = _labels(composition.missing_verbs)
    if not missing:
        return False

    # compose_done rejects missing evidence for a specific ID. Direct callers
    # can also supply bare scope snapshots alongside unrelated diagnostics.
    reasons = set(composition.reasons)
    snapshots: dict[str, list[Handover]] = {}
    verified: dict[str, list[Handover]] = {}
    for record in handovers:
        key = normalize_label(record.handover_id)
        if record.evidence is not None and record.evidence.present:
            if record.evidence.verifies_binding(record.authority_body()):
                verified.setdefault(key, []).append(record)
        elif f"handover-evidence-missing:{key}" not in reasons:
            snapshots.setdefault(key, []).append(record)

    # A verified history takes precedence even when it ends in a withdrawal
    # or dispute. Read the surviving scope directly because composition's
    # unclaimed reasons can omit a spelling that normalizes to a missing verb.
    histories = snapshots | verified
    return any(missing & _labels(_current_assumptions(history)) for history in histories.values())


def _current_assumptions(history: Sequence[Handover]) -> tuple[str, ...]:
    """Only the undisputed latest claim for one ID can contribute assumptions."""

    latest = max(history, key=lambda record: record.ledger_position)
    if latest.retracts:
        return ()

    # Replays agree on the authority body. A disputed highest position leaves
    # no current claim, even if there was an undisputed claim at a lower one.
    if any(
        record.authority_body() != latest.authority_body()
        for record in history
        if record is not latest and record.ledger_position == latest.ledger_position
    ):
        return ()
    return latest.scope.assumed_in_scope_by_others


def _oracle_frame_untested(coverage: CoverageMap) -> bool:
    """Nothing covered exercises the product's own one-sentence purpose.

    Run 1 shipped with zero tests of "a reservation drifts; someone is told" while its
    oracle and surface territories were green. Scenario coverage is the frame check this
    predicate stands in for.
    """

    return not any(
        territory.kind == TERRITORY_KIND_SCENARIO and territory.status == TERRITORY_COVERED
        for territory in coverage.territories
    )


def audit_run(
    *,
    run_id: str,
    coverage: CoverageMap,
    verdict: Verdict,
    composition: DoneComposition,
    handovers: Sequence[Handover] = (),
) -> AuditReport:
    """Audit one completed run and return its codes.

    The report and its rows preserve the case of the run ID and trim surrounding whitespace.

    Read-only over every argument. Fails closed on an unrecognised disposition rather than
    skipping the run: a run that cannot be audited must be visible as an error, because a
    silent skip is indistinguishable from a clean result in the store.
    """

    run_key = _run_key(run_id)
    if not run_key:
        raise AuditError("audit requires a run_id")

    # Validate both labels even when a non-pass would otherwise return an empty report.
    disposition_rank = verdict_rank(verdict.disposition)
    promotion_rank = _promotion_rank(verdict.promotion_disposition)

    if verdict.disposition not in _PASS_FAMILY:
        return AuditReport(run_id=run_key, codes=(), vocab_digest=vocabulary_digest())

    fired: list[str] = []
    if _uncovered_mass_shipped(coverage, verdict):
        fired.append(CODE_UNCOVERED_MASS_SHIPPED)
    if promotion_rank > disposition_rank:
        fired.append(CODE_VERDICT_OVERCLAIM)
    if _scope_union_gap(composition, handovers):
        fired.append(CODE_SCOPE_UNION_GAP)
    if _oracle_frame_untested(coverage):
        fired.append(CODE_ORACLE_FRAME_UNTESTED)
    if not fired:
        fired.append(CODE_UNCODED_PASS)

    ordered = tuple(code for code in AUDIT_CODES if code in fired)
    return AuditReport(run_id=run_key, codes=ordered, vocab_digest=vocabulary_digest())


def frequency_table(
    rows: Iterable[Mapping[str, Any]],
) -> tuple[dict[str, Any], ...]:
    """Counts with their denominators attached, grouped by vocabulary digest.

    Older exports lost the original case of run IDs. Regenerate those exports from the
    original ledger IDs and replace the old rows. Appending the new rows can count a run
    twice because the table cannot distinguish a replay from two IDs that differ by case.

    There is no minimum-N gate and there must not be one. Withholding a count until it is
    "significant" starves the runs that would produce significance, and hides the signal
    during exactly the window when acting on it is cheapest. The honest control is the
    denominator: ``k firings across n runs`` is a fact at n=1. A rank with the n stripped
    off is what turns two observations into the costume of a measurement, so this never
    emits one.
    """

    by_digest: dict[str, dict[str, set[str]]] = {}
    runs_by_digest: dict[str, set[str]] = {}
    for row in rows:
        digest = row.get("vocab_digest")
        code = str(row.get("code", ""))
        run = _run_key(row.get("run_id"))
        if not isinstance(digest, str) or not digest.strip() or code not in AUDIT_CODES or not run:
            raise AuditError(f"refusing to count a malformed row: {dict(row)!r}")
        by_digest.setdefault(digest, {}).setdefault(code, set()).add(run)
        runs_by_digest.setdefault(digest, set()).add(run)

    table: list[dict[str, Any]] = []
    for digest in sorted(by_digest):
        total_runs = len(runs_by_digest[digest])
        for code in AUDIT_CODES:
            runs = by_digest[digest].get(code)
            if not runs:
                continue
            table.append(
                {
                    "vocab_digest": digest,
                    "code": code,
                    "firings": len(runs),
                    "runs_observed": total_runs,
                    "label": f"{code} — {len(runs)} firings across {total_runs} runs",
                }
            )
    return tuple(table)
