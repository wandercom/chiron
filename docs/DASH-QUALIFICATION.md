# Direct Dash qualification

Run this optional utility from the checkout with Python 3.12 or later and its standard
library. It has no Factory entry point, install step or background service. A client name
alone describes the public contract without running a client or opening a socket.

```sh
python3.12 -B -E -s -m scripts.dash_qualification --client cursor
```

| Client | Reference version | Scope available here |
| --- | --- | --- |
| `codex` | 0.179.0 | Named inventory, optional host-directed synthetic proof |
| `claude` | 2.1.352 | Named HTTP health through `mcp list` only |
| `cursor` | 2026.12.15-99da7c2 | Project `.cursor/mcp.json`, list and list-tools capability only |
| `grok` | 2.0.21 | MCP add and list-tools capability only, subject to folder trust |
| `agy` | 1.6.0 | Antigravity scoped `mcp_server` config and ACP HTTP capability only |
| `muse` | 1.5.4 | Project add and ACP HTTP capability only. Discovery can be empty |
| `gemini`, `duet`, `slack-grokbot` | Unqualified | Unsupported |

## Optional native observations with the default fixture

Use only an authorized, disposable test on a host that permits loopback. Supply the absolute
path of the approved native executable. The caller owns executable provenance. A version
check alone cannot authenticate a binary. Replace the example paths as needed.

```sh
python3.12 -B -E -s -m scripts.dash_qualification --client codex \
  --native /absolute/path/to/codex --disposable dash-test-01 --principal test-alice

python3.12 -B -E -s -m scripts.dash_qualification --client claude \
  --native /absolute/path/to/claude --disposable dash-test-01 --principal test-alice
```

Each command starts and tears down the [private MCP fixture](../scripts/dash_qualification/fixture.py).
It implements the synthetic Dash v1 contract locally with a fresh bearer per principal.
It binds its own OS-assigned port on `127.0.0.1` and serves only its operation path.
It has no upstream, URL parameter, redirect responses, external database or credential input.
It accepts streamable HTTP JSON with the client's exact supported MCP version.
No operational Dash installation is involved. If loopback is denied, the result is held.

Names range from `dash-test-00` through `dash-test-99`. The synthetic principals are
`test-alice` in `account-a` and `test-bob` in `account-b`. Each run creates a new scratch
home, profile and working directory, uses a minimal child environment, and discards them
on exit. The config references a process-local bearer variable. Never pass a credential,
profile, endpoint, task sentence or client flags. Readiness creates no queue or tasks.

Codex uses app-server stdio, checks its scratch home and anonymous account state without
refresh, and requests only the named registration. Claude uses a scratch project-local
HTTP registration. A named Claude `Connected` line alone establishes only a CLI claim.
Leave account prompts, Signet refusals, project trust, elicitation and app permissions
with their native controls. No approval, alternate provider, login, hook or fallback is
attempted. An unsupported or blocked client stays that way.

## Explicit Codex queue proof with the default fixture

Only when the caller selects a synthetic write, bind the exact task ID to the instance
and principal. The only accepted ID is their hyphenated concatenation.

```sh
python3.12 -B -E -s -m scripts.dash_qualification --client codex \
  --native /absolute/path/to/codex --disposable dash-test-01 --principal test-alice \
  --host-prove-task dash-test-01-test-alice --timeout 15
```

The host verifies the named URL, bearer authentication, exact tool schemas and server
discovery before starting an ephemeral thread. It rechecks the thread's registration.
The only tool sequence is `list_tasks`, `add_task`, `list_tasks`. All three use
`contract_version=1` and `kind=agent`. Only the add includes the stable ID and fixed
sentence. The server derives ownership from the bearer, checks the session on every
request and permits one call per host authorization. A pre-existing row stops the proof.

The server commits an insert into a private SQLite file. Readback opens a new database
connection. The host checks correlated RPC results, explicit `isError=false`, exact
`structuredContent` and the server's own replies, including owner, account, operation,
task, version 1 and state `queued`. A repeat in a new fixture has the same task ID and
a different operation ID and store. The queue lives only for that probe.

**Queued proves transport only.** The utility never starts a model turn or establishes
model tool use, executor identity, execution, completion or access to a real account.
Never use the direct call to work around a denied model action.

## Opt in to an ordinary disposable Dash

Use this branch only for an authorized local test with an existing reviewed bundle.
Both `--actual-dash-bundle` and `--node` are required. Supply absolute paths to a
regular, non-symlink `.mjs`, a trusted installed `node` 26.15.0 and the trusted installed
native client listed above. Verify the executables and their containing directories
beforehand. The caller owns their provenance. A matching version string cannot establish
that trust. The bundle has a separate, mandatory byte pin.

| Input | Required provenance |
| --- | --- |
| Dash commit | `b45e389edb4fb294b3dc9f01e92d9f2c2abf7a66` |
| Dash tree | `702ae64b07c67533944dcb3ba912b56960199ea7` |
| Bundle | `worker/scripts/local-try.ts` bundled with esbuild 0.28.1 and `--bundle --platform=node --format=esm` |
| SHA-256 | `5c9d7718200f9e015adc3af027eb5643b7c6421937078becab0f0cf9708f57c8` |

The carrier neither builds nor installs anything. It rejects every caller
`DASH_ADMISSION_*` label, including an empty one. Leave admission settings alone.
Only the exact ordinary principal matching the client is eligible. These examples are
read-only and use separate fresh stores.

```sh
python3.12 -B -E -s -m scripts.dash_qualification --client codex \
  --native /absolute/path/to/codex --disposable dash-test-01 --principal codex \
  --actual-dash-bundle /absolute/path/to/local-try.mjs --node /absolute/path/to/node

python3.12 -B -E -s -m scripts.dash_qualification --client claude \
  --native /absolute/path/to/claude --disposable dash-test-01 --principal claude \
  --actual-dash-bundle /absolute/path/to/local-try.mjs --node /absolute/path/to/node
```

The host bounds the input at 64 MiB, verifies its digest, writes a private read-only
copy, verifies it again and executes that copy with `--try --real`. Only the owned
child receives `DASH_DEMO_DIR` pointing to an empty private store and `DASH_DEMO_PORT=0`.
It receives no native profile, credentials or admission labels. The host reads at most
64 KiB of private startup output and needs a single `http://127.0.0.1:<port>/mcp`
route and a unique bearer record for the exact client. The bearer stays in memory
and the necessary native child environment. Scratch registrations contain only a
variable reference. No keys, store contents or profiles are imported.

The trusted system `lsof` must be available at `/usr/sbin/lsof` on macOS or
`/usr/bin/lsof` on Linux. The host checks the live child PID and its sole matching TCP
listener before supplying a bearer and rechecks ownership through the operation.
An unavailable witness, an unexpected endpoint, an ambiguous response or a timeout
holds the result. There is no alternate endpoint, backend or retry. Cleanup targets
only the carrier's own children and scratch directory.

Actual receipts have `backend=actual_dash_b45e389`. Both read-only paths require
exactly `ack`, `add_task`, `heartbeat`, `list_tasks`, `needs_attention`, `post_update`,
`resolve` and `update_task`. Admission tools fail the check.

- `source=codex_app_server` identifies the anonymous scratch app server's named,
  bearer-authenticated inventory. Readiness opens no thread.
- `source=claude_mcp_list_and_host_tools_list` combines Claude's exact named native
  HTTP health line with a separate authenticated `tools/list` by the host using the
  same endpoint and bearer. `cli_connected` records the Claude line only. The helper
  enumeration is the host's observation. Claude never requests a task proof here.

For an explicitly authorized ordinary Codex queue observation, add
`--host-prove-task dash-test-01-codex` to the first ordinary command. The required
ID is exactly `<disposable>-codex`. The host validates the add and list schemas
against its fixed v1 agent inputs and rechecks the named registration on a new
ephemeral, zero-turn thread. It checks for an absent ID, sends one add with the
fixed sentence and a fresh operation marker in `detail`, then lists once. It supplies
no actor, principal or intake. The add and readback must agree on the entire row.
The receipt projects only the checked `agent`, `task_id`, `kind`, `sentence`, `detail`,
`status=queued` and `version=1`.

**An ordinary queue receipt means the row was observed for this operation.**
An ordinary add can replay. A matched marker and readback establish transport only.
They cannot establish who caused an insert, uniqueness, execution, model use,
work-account access, pilot eligibility or Factory admission. A held result after
`add_sent` leaves the write outcome uncertain.

## Read the receipt

One bounded JSON object goes to stdout. `reference_version` comes from the table.
`client_version` comes from a version probe. `target.operation_id` correlates the native
operation with this test. Only the default fixture has `server` observations separate from
`cli_connected`. The default deadline is 15 seconds, configurable from 1 to 30, plus
bounded process and listener cleanup. Native output and error payloads are never relayed.

| Evidence | Interpretation | Exit |
| --- | --- | --- |
| `capability_only` | Public surface only, no installation check | 0 |
| `configured` | Scratch config and an uncorroborated CLI claim | 2 |
| `approval_or_trust_pending` | Native control intervened and was left unanswered | 2 |
| `unsupported`, `held` | Outside scope, refused, failed or uncertain. See `reason` | 2 |
| `authenticated_connection` | Named Claude health and authenticated initialization | 0 |
| `authenticated_inventory` | Corroborated server discovery and tool inventory | 0 |
| `synthetic_task_queued` | Same-owner queued row observed for this operation | 0 |

Check the category for the requested claim. A zero exit alone says little.
`add_sent` and `owner_match` are separate signals. Only the default fixture supplies
`server.add_received`, `server.inserted` and `server.readback_received`.
A timeout after sending may conceal a commit.
Keep the held result. The utility never retries a write or treats uncertainty as absence.

## Author checks

```sh
python3.12 -B -E -s -m unittest -v tests.test_dash_qualification tests.test_dash_ordinary
```

These checks use scripted client replies, private socket pairs, the HTTP handler and real
SQLite transactions. They need no native installation or TCP listener. They exercise
authorization, replay, malformed replies, account and approval interruptions, lost
acknowledgments, wrong readback and redaction. They provide Coder evidence only.
The ordinary tests use inert stand-in bytes, scripted startup and listener output,
scripted native responses and private socket pairs. They never execute a Dash bundle.
Only a separate native invocation above can qualify an installed client's behavior.
The pinned Codex RPC schema can be regenerated in a fresh scratch home with
`codex app-server generate-json-schema --out <empty-scratch-directory>`.
