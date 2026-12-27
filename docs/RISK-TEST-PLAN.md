# Advisory risk-weighted test planning

From a repository checkout, supply an explicitly exported Pholus pathway coverage
report (not its input fixture):

```sh
python -m harness.risk_test_plan < coverage-report.json
```

This offline command lists named mandatory cases still unknown or failed. Critical
unknown cases rank first, then critical failures, then the remaining cases; within
each group, known exact weighted per-case shares rank highest first. Ties use
pathway and case identifiers. Unknown weighting uses identifier ordering only,
not zero-imputed traffic. Per-path category gaps count only declared cases;
no undeclared edge cases, durations or additional test obligations are invented.

The original inventory ID, revision, window and coverage ratios accompany the
plan. Evidence references are opaque, not fetched or authenticated. The input is
bounded to 4 MiB; malformed or inconsistent mandatory case projections exit 65
without a plan. Duration remains null because the pathway report has no measured
duration field. This is a planning aid: it neither establishes acceptance nor
changes mandatory checks, runs tests, schedules workers or grants authority.

If a supplied Pholus report contains the optional nested `suite_context`, the
plan preserves its exact declared subject tree and suite receipts, including
matching and nonmatching tree labels, windows, results and opaque evidence
references. This context is explicitly unverified and contributes zero case
credit, even for a matching passed suite. Malformed or inconsistent context
is refused. Without suite context the original plan shape is unchanged. No
coverage, priority, category gap, required check or execution authority is
changed by this additional advisory context.

Explicitly unclassified pathways (`critical: null`) are not noncritical. The
plan reconciles the supplied classified/unclassified projection against the
exact pathway cases and preserves explicit unclassified pathway, case and
unmet lists with counts. Known-priority cases exclude unclassified paths;
category gaps retain their declared classification, including null. Known
relative priorities and caller-supplied coverage/weights are unchanged.
Malformed or inconsistent classification metadata is refused. All-known
reports retain the original shape. No policy, weight, case credit, test
execution or authority is inferred.

An explicit `window: null` marks an unknown traffic measurement interval. It
is accepted only when every pathway's traffic count and all traffic-derived
weights/residual evidence are null, with aggregate coverage unknown. Even a
measured count of zero requires a concrete interval; missing or malformed
windows are refused. The plan preserves the null interval without inventing
coverage or changing individual case evidence, classification, priorities, or
suite context. Suite receipts have their own independent intervals and
confer neither a measurement window nor individual case credit. Concrete
measurement windows retain the existing report behavior.
