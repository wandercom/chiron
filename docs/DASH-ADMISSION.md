# Dash admission for one resident Factory dispatch

This owner opt-in covers the resident coordinators of one run, including a whole restart
and `run_record.py start --seat orchestrator`. Both `factory run` and `harness/factory.sh`
use the same locked start. One task represents the resident assignment. The networked
runner, direct clients, ACP, author launches and subagents have no coverage from this gate.

**Compatibility.** Dash `7c2745e79dfb46c7d515888641e74a28f224616b` lacks the read-only
`admission_identity` tool. Required starts against that version must hold before any
task write or launch. This change defines Chiron's client contract for a future Dash
implementation. It installs and activates nothing. Existing client pins must match the
exact new client bytes for a new pilot.

## Controller inputs

Use one trusted local controller, a trusted Factory checkout and interpreter, and a private
directory outside both the repository and runs tree. Keep it inaccessible to the model,
including through any shared workspace or user account. Mode checks alone cannot protect
against another process with the controller's user privileges. Use an owner-only directory
(mode 0700) and regular, singly linked files (0600) with canonical absolute paths. The
controller must retain this directory across retries and archives. There is no multi-host
coordination, protection against controller rollback or general client enforcement.

Leave the three environment variables below unset for ordinary runs. Explicit
`FACTORY_REQUIRE_DASH=0` also disables selection for new runs. A bound run cannot be
downgraded. Supply the same owner environment at creation, every start and every check.

* `FACTORY_REQUIRE_DASH=1` requires the pilot even if the other selectors were lost.
  Providing a contract or digest without the flag also selects it.
* `FACTORY_DASH_CONTRACT` is the absolute pathname of the owner's policy JSON file.
* `FACTORY_DASH_DIGEST` is the lowercase SHA-256 hex digest of that file's exact bytes.

The policy is a closed JSON object. All values are strings. In the table, hash values
are lowercase hex. Only the task digest has the `sha256:` prefix.

| Key | Value |
| --- | --- |
| `schema`, `transport` | `factory-dash/1`, `dash-mcp-loopback/1` |
| `host` | Exact local `socket.gethostname()` |
| `entrypoint` | Absolute path of this checkout's `harness/run_record.py` |
| `client_sha256` | SHA-256 of the fixed sibling `harness/dash_client.py` |
| `run_root`, `repository` | Canonical absolute run directory including run ID, and repository root |
| `resolved_commit` | Exact repository HEAD commit pinned by run creation |
| `task_digest` | `sha256:` plus SHA-256 of the exact task bytes |
| `role` | `resident` |
| `tenant`, `instance`, `principal`, `assignment_id` | Stable owner names for tenant, Dash instance, token's agent and immutable assignment |
| `endpoint` | Literal `http://127.0.0.1:PORT/mcp`, decimal port 1–65535 |

Use 1–64 ASCII letters, digits, dots, underscores or hyphens for the four names, starting
with a letter or digit. Bind `instance` to one trusted endpoint. Protect the local listener
against substitution. The controller trusts that service to authenticate the principal and
enforce atomic version checks. No proxy, redirect, model-supplied command or fallback is used.

Two files beside the policy complete the owner input. `dash.token` holds the short-lived
bearer alone, with an optional final LF. Keep it out of environment variables, shell
arguments, prompts and run files. `dispatch.json` is a closed JSON object with these fields.

| Key | Value |
| --- | --- |
| `schema` | `factory-dash-dispatch/1` |
| `policy_sha256` | Same digest as `FACTORY_DASH_DIGEST` |
| `token_sha256` | Lowercase SHA-256 hex of the protected token excluding the final LF |
| `generation` | Integer 1 initially, then exactly the last confirmed generation plus one |
| `attempt` | A fresh immutable owner-issued 32-character lowercase hex identifier |
| `seat` | `all` for a whole dispatch, `orchestrator` for a later single-seat restart |
| `expires_at` | Expiration in integer Unix seconds |

Only the controller receives these selectors. After provisioning, use the ordinary launch
command. The shell can still create a retained run if the dispatch grant or service is
unavailable. Creation provisions the ready fence, marker and two ordinary lock files.
At start, rejection of the authenticated identity leaves that provisioned state intact,
including any stop records. It spends no generation, appends no journal row, makes no
task call and starts no process. An owner can correct the authorization and explicitly
start again. There is no automatic retry.

## Read-only MCP contract for Dash implementers

Chiron uses MCP `2025-11-25` over the pinned loopback endpoint. The same bearer is sent
from initialization through readback. The entire exchange has an eight-second deadline
bounded by grant and proof expiry, with a 256 KiB ceiling per response. The server must
issue one fresh, opaque `Mcp-Session-Id` on successful initialization. Use at least 128
bits of randomness encoded as 16–256 characters from `[A-Za-z0-9._~-]`. Chiron sends that
exact ID on the initialized notification and every later request. Any subsequent response
session header must be unique and match. No reinitialization, bearer reload or session
switch is allowed during a claim.

The first tool call is always `admission_identity`. Its only argument is the integer
`contract_version`. The request contains no expected principal, instance, tenant, task
or other caller-supplied identity. The server authenticates the bearer, resolves the
canonical principal and tenant from its authorization state and the instance from its
trusted configuration. The tool must work with an empty inventory and perform no durable
writes. Discovery metadata, sentinel tasks and arbitrary task rows supply no proof.

The following synthetic exchange fixes the wire format. The example session ID is
`lab-session-0000000000000001`. The JSON-RPC request ID is a fresh 128-bit lowercase
hex string on each call. The server must compute `binding_sha256` as lowercase SHA-256
hex of the ASCII session ID, one zero byte and the ASCII request ID, in that order.

```json
{
  "jsonrpc": "2.0",
  "id": "0123456789abcdef0123456789abcdef",
  "method": "tools/call",
  "params": {"name": "admission_identity", "arguments": {"contract_version": 1}}
}
```

```json
{
  "jsonrpc": "2.0",
  "id": "0123456789abcdef0123456789abcdef",
  "result": {
    "structuredContent": {
      "contract_version": 1,
      "authenticated": true,
      "tenant": "lab",
      "instance": "loop-one",
      "principal": "robot-a",
      "binding_sha256": "eb08ae8c7016b4922187ee7dd0fec9d24fc78caba13a3c0f4981bf4d926395bc",
      "issued_at": 1800000000,
      "expires_at": 1800000030
    }
  }
}
```

The eight receipt fields are mandatory and closed. Names must exactly match the owner's
case-sensitive canonical names. `authenticated` must be the JSON boolean `true`. Both
times are integer Unix seconds. Issue time must fall between the start of the request
(rounded down to seconds) and receipt on this local host. Expiry must be in the future
and at most 30 seconds after issue. The example times are fixed for reproducibility.
The result may also include `isError: false` and a single `content` block with only
`type="text"` and `text` containing the identical JSON object. The RPC envelope has only
`jsonrpc`, `id` and `result`. Duplicate keys, errors in a successful HTTP response,
ambiguous replies, mismatched or unavailable proofs all cause a held start.

**Server invariant.** The digest correlates the reply to one session and request.
Authentication rests on the trusted service. It must pin the bearer and authenticated
scope to the session and recheck that binding and expiry inside each mutation before
writing. Refuse a revoked, expired, missing, reassigned or changed binding without any
write. Readback must use the same scope. A server without session binding would need an
explicit atomic server-side identity precondition on both mutations. This v1 profile
has no stateless fallback and refuses such a server. A post-write identity check cannot
protect a different principal's store.

## Task identity and evidence

Canonical JSON here sorts keys, uses comma and colon separators without spaces and encodes
the ASCII inputs as UTF-8. The task ID is `dash-` followed by the first 48 lowercase SHA-256
hex digits of the canonical object with `namespace` set to `factory/1` and the policy's
`tenant`, `instance`, `principal`, `assignment_id` and `role`. The operation ID is the full
digest of the canonical array `[task_id, generation, attempt]`. A changed attempt alone
cannot authorize another launch. The receipt hashes all four creation arguments. Only the
fixed assignment sentence and task digest go into the sentence field. Task text stays local.

Only after identity succeeds, task contract version 1 uses `add_task`,
`update_task` with the returned queued version and
`status="in_progress"`, then `list_tasks` with `kind="agent"` and `include_completed=true`.
The caller never supplies the agent. A running or completed task cannot be claimed.
A restart needs a separately authorized requeue at a newer version. Factory never requeues.

Use correlated JSON-RPC replies in JSON or one SSE message with a single data line and
a terminating blank line. For task tools use `structuredContent` or a single JSON text
block. If both appear they must agree. Add and update return `task`. The list returns
`tasks`. A task carries `agent`
(or `agent_id`), `task_id` (or `id`), `kind`, `sentence`, a positive integer `version` and
`status`. All supplied identities must agree. The transition increments exactly once and
the list must contain exactly one matching row. RPC, tool and business errors all refuse.

The existing storage and lifecycle locks serialize the controller. Inspect the run's
`events.jsonl` for the following sequence.

1. After read-only verification, `dash-admission-attempt` fences the generation before
   `add_task`. It includes the SHA-256 of the canonical identity receipt and its issue
   and expiry times. The session ID, bearer and raw proof stay out of the journal.
2. `dash-receipt` records the verified scope, policy and reference hashes, ID, operation,
   creation digest, versions, status and times. Launch requires a current grant,
   unexpired identity and readback at most 30 seconds old.
3. `dash-dispatch-attempt` precedes the external start. The controller checks the journal
   again at the actual launch boundary.
4. `dash-process-start` records fresh worker identities after all selected seats register.
   This establishes process registration only. Provider consent and task completion remain
   separate.

The latest start record is mirrored in `lifecycle-dash.json` and the controller's
`<task_id>.json`. Keep both. An unresolved attempt, missing evidence, `dash-held` or
`dash-unknown` requires reconciliation of the named task and exact processes. An interrupted
write may leave only the last durable attempt. Never delete a fence or blind-retry a POST.
There is no automatic recovery or reset of an uncertain generation.

Both starters see a short declaration naming the same task. For a subsequent decision,
the owner can run `python harness/run_record.py dash-check --runs RUNS --run RUN` with
the same current authorization. A new session must first prove the same identity.
On identity failure the journal stays unchanged. After that check, the controller
reads only the named list and journals `dash-progress` on exact readback or
`dash-blocked` on a failed readback of a confirmed dispatch. It cannot start a
process or set remote completion or blocked status.
Kindex remains available for memory. There is no parallel native or Kindex task for the
assignment, new Signet target, provider permission, hook installation or global prompt.

## Qualification

Run `python -m pytest --noconftest tests/test_dash_admission.py` with project dependencies
available. The Coder probes use synthetic HTTP bytes, run records and process identities.
The wire profile and real provider behavior still require separate qualification before
a live pilot. Neither a reminder nor an MCP tool listing establishes a claim.
