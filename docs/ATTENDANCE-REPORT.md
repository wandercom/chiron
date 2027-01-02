# Factory attendance receipt report

Run `python -m harness.attendance_report < metadata.json` from the accepted
source checkout. It is a read-only JSON projection of explicitly exported
nonsecret metadata, not a new status collector or a worker monitor.

For an installed distribution (v0.8.36 or later), run the module using the
Python interpreter from the **same environment as Factory**. This report is
not a subcommand of `factory`, so it is not listed in `factory --help`.
The normal install must include its declared dependencies; a bare
`--no-deps` wheel installation is not a complete installation.

For example, from an activated installed environment, this fabricated
metadata demonstrates the report without starting a worker:

```sh
factory --version
printf '%s\n' '{"seats":{"coder":{"phase":"started","process_state":"running","session_started":true}}}' |
  python -m harness.attendance_report
```

The coder has recorded phase `started` and process `running`, but actual
inference activity, idleness and last observation remain unknown. Use only
an already authorized nonsecret receipt export for actual reporting.

Input is a closed subset of the existing run-record status fields: optional
`seats` keyed by role (phase, process_state, session_started), `dash` keyed by
role (last_observed with state and ts), and `validation` entries (status,
finished_at, candidate.commit or requested_commit). Export only these fields
from an already authorized receipt source. The v0.8.35 status producer does
not export `dash`; observations require a separate compatible receipt source.
Without that source, observations remain unknown. Do not pipe a full run record,
pane, prompt, dialogue, or report summary. Those fields are refused.

The result separates recorded process/phase, last explicit observed state/time,
and latest terminal validation result with exact commit. A running process,
prompt observation, stop report or started event does not establish current
inference, meaningful work or idleness. Those remain unknown without a trusted
source capable of establishing them. The report makes no acceptance claim.
No native session, provider call, timer, credential access or write is made.

Equal latest finish instants with conflicting status or commit produce explicit
conflict and no selected commit; identical receipt retries are not conflicts.

A later terminal failure or unavailable receipt supersedes an older pass even
when no candidate commit was resolved. Its commit remains null when
unidentified; the report does not claim a validated artifact. A passed receipt
with a valid finish time but no valid commit is rejected. Scalar fields accept
only strings or null (session_started accepts only booleans or null); structured
values and unrepresentable UTC instants are rejected.
