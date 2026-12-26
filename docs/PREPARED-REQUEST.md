# Prepared task handoff (source-only fixture)

This is a small executable bridge from a request-intake/planning **skill** to the
existing Factory task record. It is not a separate application, a provider
reader, an allocator, or an agent coordinator. The upstream skill supplies the
source witness, explicit target and all three existing Factory task concerns.
This adapter neither invents missing Product values nor interprets intake as
permission. It makes a typed handoff whose task bytes can be inspected before
using the existing Factory workflow.

## Closed input and result

`factory prepare-request --fixture FILE` reads one bounded regular strict UTF-8
JSON document, writes nothing and emits one JSON result. Example shape (fabricated
identifiers and pins; use the actual smoke below for an exact repository):

```json
{
  "schema": "factory-prepared-request/1",
  "request": {
    "id": "fixture-request",
    "source_ref": "fixture-root",
    "source_state": "verified",
    "evidence_sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
  },
  "target": {
    "repository_id": "fixture-repository",
    "commit": "1111111111111111111111111111111111111111",
    "tree": "2222222222222222222222222222222222222222"
  },
  "plan": {
    "capability": "The actual requested behavior.",
    "architecture": "The target-specific architecture guidance.",
    "testing": "The required independent checks and observed consequences."
  }
}
```

`source_ref` is an opaque scoped source pointer, not message content or customer
identity. `source_state` is `verified`, `unknown`, `conflict`, `unavailable` or
`tombstone`; the evidence SHA-256 is either a lowercase 64-hex digest or null.
The witness is provided by the upstream skill, not authenticated by this adapter.
Target pins are full lowercase commit and tree object IDs of the same Git object
format; `repository_id` is an opaque identifier, not a host path. `target` and
`plan` may be null while unresolved; all three plan concerns must be present and
nonblank when a plan is supplied. No arbitrary execution command is accepted.

The result `factory-prepared-handoff/1` has `disposition` (`prepared` or `held`),
fixed `reason`, request ID/source reference/evidence SHA, exact target, exact
`task_markdown`, raw `task_sha256`, canonical input `handoff_sha256`, deterministic
`run_id` (`prepared-` plus the full hash), `dispatch=false`, `authority=none` and
`acceptance=not-evaluated`. Held cases have no task, pins, or run identity and are
`source-unverified`, `target-missing` or `plan-missing`. They are not failures of
Factory or permission to fabricate a complete plan. Malformed input refuses.
Identical input yields identical task bytes and handoff identity; a revised plan
is not the prior unchanged handoff. The upstream intake/Validator owns duplicate
source request reconciliation across differing plan revisions. This does not add
an approval ceremony or alter ordinary `factory run` behavior.

For real authorized work, the skill may save the exact returned task bytes and
use the existing native Factory workflow (see `docs/HARNESS.md`); the Validator
must check the chosen repository's actual commit/tree against the handoff before
using it. The handoff is a data artifact only, not authorization to run a command,
start an agent, or write an external system. This fixture does not read Slack,
CRM, Linear, actual customer data, credentials or live stores.

## Actual source-only smoke

From the Factory checkout with its existing Python environment:

```sh
python scripts/prepared_request_smoke.py
```

The script creates its own fresh private scratch Git repository with a fabricated
file. It invokes the public prepared-request CLI on two fixed synthetic briefs,
checks the returned task digest, invokes the existing `harness.run_record create`
without starting, verifies the retained exact commit/tree/task digest, and calls
the existing `harness.validate_candidate` against that immutable commit with two
fixed tests (one passes and one genuinely fails). Repeated creation refuses and
an unknown source produces no run. JSON output contains normalized actual statuses,
exit codes and retained receipt digests plus the private scratch location for
raw evidence. The local Orchestrator notice is queued by the existing validation
boundary, not delivered or reviewed. The fixture does not launch native seats,
connect providers or grant authority, and never reports product acceptance from
a check result. Scratch evidence is retained; no existing Factory run is touched.
