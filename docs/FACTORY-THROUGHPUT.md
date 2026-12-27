# Factory throughput operating guide (proposed pilot)

**Target:** sustain at least 20 meaningful merged PRs per engineer-hour,
with a separate portfolio target of 100 per hour. These are pilot acceptance
criteria, not an observed throughput guarantee. The unit of work is a scoped,
independently reviewable and testable user or engineering outcome; not a
synthetic PR count. Do not split changes to inflate a metric.

This guide complements [the Factory publishing process](FACTORY-PUBLISHING.md).
It changes no review, release, authority or runtime controls.

## 1. Plan a replenishable portfolio

Before starting a lane, write its exact target repo and base, outcome, testable
acceptance, owner, component IDs, proposed write-resource IDs, prerequisites,
review role and release impact. Use the existing component topology when one
is ratified. Include shared files, schemas, package locks, workflows and
interfaces in the write set. A cross-repo dependency is still a dependency.

A released Constrain advisory work-group report can compare explicit caller
topology and declared write sets. It is not a reservation, execution permission,
or a record of actual prerequisite completion. Unknown ownership, resource
overlap or missing prerequisites are holds, not assumed independent work.

One ready lane per active repo is a minimum planning objective, not an excuse
to make work up. Once the repo has two genuinely independent components with
explicit non-overlapping write sets and ordinary review capacity, run them
concurrently. Prefer delivering an independent usable slice while another
review waits. Do not circumvent a hold through another repo or provider.

### Capacity is a bound, not a task count

Example using a six-slot constrained environment and the desired 10–15 workers:

| Concurrent available slots | Average occupied slot-minutes per meaningful merge that can sustain 20/h |
| --- | ---: |
| 6 | 18 |
| 10 | 30 |
| 15 | 45 |

These are arithmetic ceilings (slots × 60 / 20); real sustainable capacity
is smaller when reviews, tests, rework, releases, or coordination occupy the
same slots. Ten or fifteen workers do not necessarily mean ten or fifteen
independent PR lanes. Count actual available slots and active assignments,
not configured worker names. At 20/h and a 15-minute average cycle time,
the mean work in process is five outcomes; verify this against measured
cycle time rather than assuming the example.

## 2. Track the state of work, not an agent's self-report

Record a timestamped state change and exact evidence pointer for each lane.
These states are separate:

- **Ready:** agreed scope and acceptance, prerequisites actually satisfied,
  owner and write set known; a free eligible lane could take it.
- **Working:** an actual current assignment plus recent observed meaningful
  artifact/activity receipt. A running process is not proof of productive work.
- **Waiting:** exact gate and owner, e.g. current-head CI, named review or
  release verification. No claim the author is working solely because a PR exists.
- **Blocked:** concrete unmet prerequisite with next responsible action.
  Unknown worker attendance is unknown, not idle or working.
- **Merged:** actual unique accepted merge, exact commit and acceptance evidence.
- **Delivered:** promised artifact actually published/installed or user journey
  independently verified. Source merge alone is not this outcome.

Maintain counts for ready, working, waiting, blocked, free slots and recently
completed work. Keep the pending review queue distinct from running authors.
Track missing attendance/evidence explicitly. A status update, retry, draft
PR, green plan, or test run is not itself a meaningful merge.

Review a stalled or blocked lane against the team's 15-minute working window;
flag overdue attention at 30 minutes. These are operational prompts to inspect
what happened, not automatic authority to change scope or bypass controls.

## 3. Preserve the independent handoff

For each accepted outcome, the author delivers the exact immutable candidate
and actual scoped evidence. An independent reviewer checks the intended
behavior and evidence against that exact candidate. New commits supersede
older conclusions; named review only counts on its actual applicable head.
Record each actionable finding, its disposition, and the exact repaired
evidence. Passing tests alone do not establish acceptance.

The Factory Validator follows the existing publishing protocol, including
applicable current CI, review and ordinary approval. No self-approval,
unapproved authority expansion, force merge, skipped required check,
manufactured receipt or implicit approval from silence. Release/installation
is a separate accountable handoff from the reviewed merged commit. Verify
actual published assets or the user-visible acceptance outcome before calling
the delivery complete.

A downstream handoff is complete only when the receiving role acknowledges
the exact artifact and responsibility, not when a message is posted.

## 4. Measure velocity, acceleration and jerk

Use UTC timestamps, unique exact merged PR identities and a definition of
meaningful outcome agreed before work begins. Track raw 15-minute counts
for stall attention, and aggregate four consecutive complete bins into each
non-overlapping UTC hour for the portfolio rate report. Keep separate series
for meaningful merges and actual delivered outcomes.

Let `q[t]` be the meaningful merge count in one 15-minute bin. Its raw
hourly-equivalent rate is `4*q[t]` (merges/hour); this is not a measured
full-hour count. Let `m[h]` be merges in completed hour `h`. The raw
hourly rate is `m[h] / 1 hour`. The operational three-hour trailing rate
and its derivatives use **hourly** endpoints:

```text
V[h] = (m[h-2] + m[h-1] + m[h]) / 3 hours   merges/hour
A[h] = (V[h] - V[h-1]) / 1 hour             merges/hour²
J[h] = (A[h] - A[h-1]) / 1 hour             merges/hour³
```

Three contiguous complete hourly bins give the first V, four give the first A,
and five give the first J (three overlapping three-hour rates). In a continuous
series, initial unavailable derivatives stay unavailable. A standalone
three-hour scored pilot cannot generate a jerk measurement from its own three
hourly bins. To report J at the first scored hourly endpoint, retain four
complete contiguous antecedent hourly bins as measurement-only warmup. Do not
credit any warmup merges or delivery toward the scored pilot. If this history
is missing, mark A/J unavailable until the required evidence exists; do not
interpolate or substitute zero. Do not compute a 15-minute derivative and label
it the hourly one. Raw 15-minute stall signals remain separate.

Show raw counts, completed-hour rates and smooth series; missing evidence or a
partial hour is unavailable, not zero. Smooth rates lag actual completion,
and derivatives amplify noise. Report stalled occupancy and review wait
alongside V/A/J so a falling rate is not misdiagnosed as slow authors.

Log queue time, author working time (when evidenced), validation time, named
review wait, rework, merge and delivery wait separately. Report median and
90th percentile per category. Record actual resource/seat limitations and
unresolved dependencies. Do not silently exclude slow or failed outcomes.

## 5. Refill deliberately

At each actual completion, free eligible slot, or materially negative jerk,
check the ready queue and the reason for declining throughput. Negative jerk
is a diagnostic signal, not an automatic dispatch rule. If independent,
accepted ready work and a free slot exist, replenish via the ordinary
authorized workflow. If named review or CI is saturated, address that actual
queue instead of adding authors to an already blocked component. If the queue
is empty or ownership/resource declarations are missing, prepare or clarify
real next slices; do not manufacture tasks or run held work.

Prioritize meaningful accepted deliverables with user-visible acceptance,
not the easiest micro-PR. Keep one active owner for each competing write set;
after merge, update the base and plan before another conflicting slice starts.
Use separate owners for source acceptance and release verification.

## 6. Reproducible pilot

Run three separately measured three-hour pilot windows with ordinary controls
intact. Record four complete antecedent hours for measurement-only warmup (or
report unavailable initial derivatives as above). These are proposed measurement
criteria, not proof we are at target:

1. Define an initial ready backlog of meaningful outcomes, component/write
   ownership, prerequisites and acceptance with genuine review capacity.
2. Record starting occupied slots, ready work and committed review/delivery
   roles; run only separately authorized work. Preserve exact state evidence.
3. Each full three-hour participant needs at least 60 unique meaningful merged
   PRs (20/h), without artificial splitting, warmup credit or unmeasured
   carry-in credit. Record actual staffed participation intervals, including
   waiting and blocked time, and sum them as engineer-hours. For partial
   participation report attributed meaningful merges / measured engineer-hours
   separately; it does not qualify as a full three-hour pilot or its 60-outcome
   threshold. Report merged and delivered counts, attributing each outcome to
   one responsible engineer to avoid double counting.
4. Publish raw 15-minute counts, completed-hour counts, hourly three-hour
   smooth V/A/J (with unavailable initial derivatives), state occupancy,
   queue times, p50/p90 cycle and review wait, failure/rework and unresolved
   acceptance/production outcomes. Show total and per-engineer values.
5. Confirm no weakening of required tests/review, no increased unresolved
   defects or hidden rework, and no false acceptance. If evidence is missing,
   the pilot result is unknown rather than successful.
6. Compare the next window to the first and identify the bottleneck actually
   limiting throughput. The portfolio target of 100/h would require five
   engineer-equivalents *at sustained 20/h* or another measured equivalent;
   arithmetic does not establish capacity.

### Current implementation gaps

The guide assumes an authoritative ledger with exact work/receipt identities,
timestamps and current-head gate state; a verified cross-repo component/write
ownership map; actual slot/worker attendance evidence; and a separate accepted
merge and delivery receipt. A planner can report explicit topology, and a
source/receipt inspection can report recorded evidence, but neither alone
establishes live activity or a complete portfolio measurement. A persistent
accepted instrumentation/operational workflow and actual pilot outcomes remain
necessary. No new scheduler, monitor, provider session or security policy is
introduced in this document.
