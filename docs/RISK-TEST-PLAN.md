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
