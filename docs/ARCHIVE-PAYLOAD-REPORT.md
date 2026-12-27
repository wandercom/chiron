# Archive payload accounting report

Issue [#194](https://github.com/wandercom/chiron/issues/194) describes large
projects whose repeated repository copies, source, generated outputs and logs
consume tens of gigabytes before they are archived. This report isolates the
accounting question: what part of the declared logical payload is driving size,
and what still requires a retention decision?

Run `python -m harness.archive_payload_report` with JSON supplied on stdin:

```json
{
  "entries": [
    {"id": 1, "category": "repository-metadata", "logical_bytes": 3200000000,
     "retention": "review-needed"},
    {"id": 2, "category": "generated-artifact", "logical_bytes": 5000000000,
     "retention": "unknown"},
    {"id": 3, "category": "other-evidence", "logical_bytes": null,
     "retention": "retain"}
  ]
}
```

This input is fabricated. The report gives 8,200,000,000 known logical bytes
across three declared entries; the complete logical total is unknown because
one entry has no size. Both category and declared-retention breakdowns reconcile
to the same known subtotal; a category with an unknown size has a null total,
not zero.

Input is a closed explicit metadata shape. Each row represents one disjoint
payload item declared by the receipt producer, with a unique nonnegative
integer ID, one category, size in integer bytes (or null when unknown), and
one declared retention label. IDs and sizes must be integers from 0 through
2^63−1 inclusive; boolean and fractional values are refused. At most 10,000
entries and 256 KiB (262,144 bytes) of stdin are accepted. Categories: `repository-metadata`, `versioned-source`,
`generated-artifact`, `test-log`, `other-evidence`, `other`. Retention labels:
`retain`, `review-needed`, `unknown`. Only these labels are accepted, not an
instruction to exclude or remove anything. Supply no filenames, pathnames,
log contents, credentials, or other source material. Repeated IDs are refused;
equal byte counts across distinct IDs are counted separately.

For example, an invented 59 GB logical payload with ten independently
declared 3.2 GB repository-metadata items would report 32 GB in that category.
If another 20 GB of versioned-source items is marked review-needed by the
caller, the declared review-needed subtotal is 52 GB. This is the amount to
evaluate, **not** estimated savings or a permitted exclusion set. Existing
archive/retention behavior remains unchanged.

The report also exposes a category-by-retention matrix so the two independent
dimensions do not get conflated. Its completeness is limited to the supplied
metadata, not actual filesystem coverage. It does not inspect paths, calculate
physical disk use, estimate compression, infer deduplication/reclaimability,
verify reconstructibility, classify evidence from content, or execute any
archive, retention or deletion operation. Actual archive bytes, actual disk
bytes and reclaimable bytes are always unknown. Any exclusion feature needs a
separate accepted design and verification of retained evidence and restore
behavior. This report is not that feature.

Malformed metadata, duplicate IDs, duplicate JSON object keys or an oversized input return a generic
metadata error without echoing input. No native run, provider or filesystem
inspection is involved.
