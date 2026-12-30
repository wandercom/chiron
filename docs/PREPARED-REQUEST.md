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

## Revisioned queue receipt and local run admission

Version 1 remains the source-only preparation interface above. Version 2 adds
`revision`, a positive safe integer, to the existing `request` object and
changes `schema` to `factory-prepared-request/2`. The stable `request.id`
is the ticket's identity across its revisions. An authorized operator selects
the local repository and the corresponding opaque repository ID separately
from the document:

```sh
factory prepare-queue-handoff --fixture request-v2.json \
  --repo /path/to/local/repository --repository-id fixture-repository
```

The result is `factory-prepared-handoff/2` and contains `request_revision`
and a `queue_receipt` (`factory-prepared-queue-receipt/1`). The receipt has
`task_id`, `revision`, repository ID, exact commit/tree, task and handoff
digests, and the deterministic run ID. The handoff digest includes the entire
canonical version-2 request, including its revision. The command checks the
specified commit actually exists in the selected local Git repository and
names the exact requested tree using the established closed host-Git reader.
A nonmatching repository ID, missing commit or mismatched tree refuses. Held
requests retain their original held reason with no queue receipt or run ID.
No external source is consulted. The caller's repository-ID selection is
context, not proof of authorization or an authenticated remote identity.

The queue receipt deliberately carries `authority=none`, `dispatch=false`
and `acceptance=not-evaluated`. It is data to be reconciled by an authorized
queue consumer, not a claim to a queue slot, evidence of queue admission, or
permission to launch a native agent. The queue consumer must deduplicate the
same ID/revision and reject conflicting content for that revision. A newly
issued revision has a different handoff digest; the consumer owns whether it
supersedes the old revision. No external queue is written by this command.

For a separate, explicitly authorized **local record creation** operation,
the existing `harness.run_record create` accepts the version-2 request
instead of a separate task file. Use the run ID produced by the prior
projection and the same externally selected repository ID:

```sh
python -m harness.run_record create --runs /path/to/local/runs \
  --run RUN_ID_FROM_RECEIPT --repo /path/to/local/repository \
  --repository-id fixture-repository --prepared-request request-v2.json
```

The command recomputes the handoff; it does not trust an input receipt. It
requires the repository HEAD and retained tree to match the exact prepared
pins and the run ID and task digest to match the handoff before creating run
state. A missing or different checkout is refused; it is never checked out
or repaired by the command. The receipt is retained as `prepared_work` in
`harness.json`. An existing run name is not overwritten. This creates
the local immutable run record only; it does not start a seat or change the
ordinary native Factory launch path, access conditions or acceptance rules.

The version-2 CLI and record creation can be exercised against disposable
synthetic Git repositories with `pytest tests/test_prepared_queue_handoff.py`.
Actual queue admission, cross-machine transport and dispatch require a
separately integrated and authorized consumer and are not proved here.

### Source-bound document and descriptive spec identity (version 3, local only)

Version 3 keeps the version-2 task, target and revision fields intact and
requires two additional fields (both may be null when unknown):

```json
{
  "task_document_ref": {
    "repository_id": "fixture-repository",
    "commit": "3333333333333333333333333333333333333333",
    "path": "requests/task.json",
    "sha256": "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"
  },
  "spec_identity": {
    "goal": "The described goal.",
    "contract": "The described contract.",
    "risk": "The described risk."
  }
}
```

Set the enclosing schema to `factory-prepared-request/3`. The document ref
names an ordinary tracked JSON blob in the externally selected local repository.
The referenced blob is a `factory-prepared-task-document/1` object containing
the exact `request`, `target`, `plan`, and `spec_identity` fields (no self
reference). The document commit need not be the task target commit. No path
from the fixture is used to read the host filesystem: only normalized,
repo-relative Git blob paths are accepted, with full commit IDs and raw
content SHA-256. The selected local repository must supply the exact object.
The strict parsed source document must also match all four declared fields,
including goal, contract and risk. A digest match alone is insufficient.

Use the same preparation and non-starting local record commands as version 2;
the resulting `factory-prepared-queue-receipt/2` adds `task_document_ref`,
`source_ref`, `source_evidence_sha256`, and `spec_identity_sha256` to the
original receipt. The descriptive spec fingerprint is SHA-256 of the canonical
JSON object containing exactly `goal`, `contract`, and `risk`. An authorized
reader can independently retrieve the pinned blob and verify its raw digest
and recompute that fingerprint; the source bytes are not embedded in the queue
receipt. The v3 handoff digest binds the entire v3 request. Missing document
or descriptor metadata holds with no queue receipt; malformed or mismatched
metadata refuses. Versions 1 and 2 retain their original behavior.

The descriptive fingerprint is **not an approved specification, approval
record, entitlement or permission**. The input refuses any claimed approval
field. An authorized consumer must separately consult its existing authenticated
approved-spec state; this adapter neither computes approval nor carries it
forward. Every receipt still asserts only `authority=none`, `dispatch=false`,
`acceptance=not-evaluated`. No queue access, authorization, live transport or
execution is implemented by this source-only interface.
