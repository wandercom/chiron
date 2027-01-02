# Software Factory

Factory coordinates a task with a Validator, a resident strategic Orchestrator, and independent Coder and Tester conversations. The user chooses the task, repository and agents/models. The Validator owns acceptance. A model-family label is descriptive; Factory does not approve models.

Start with:

```sh
harness/factory.sh my-task 'Describe the required behavior' --repo /absolute/repository
```

A task file may replace the task text. `--runs` chooses the record directory, `--log` chooses optional human-readable logging, and `--budget` provides a ceiling for explicitly metered author lanes. `--exceptional` says why the job needs a model kept for exceptional jobs (Claude Fable), which no other run starts on. The default logging destination is `/dev/null`. Required task inputs, messages, author output and validation results are always retained.

`FACTORY_VALIDATOR_AGENT`, `FACTORY_ORCHESTRATOR_AGENT`, `FACTORY_CODER_AGENT` and `FACTORY_TESTER_AGENT` select CLI adapters. Corresponding `_MODEL` and `_EFFORT` values preserve explicit choices; otherwise local role defaults in `~/.config/factory/config.toml` (or `FACTORY_CONFIG`), shipped role defaults, and the selected CLI's own configuration/defaults apply in that order. Claude Code without a named model runs on `claude-opus-5-6`. Factory ships no model approval list; an operator may hold runs to [their own rules](RUN-RULES.md) and name [who takes over](NEXT-BEST.md) when a model has used up its plan. Adding a new CLI requires an adapter for its actual protocol, not permission to use a model. `FACTORY_VALIDATOR_AGENT=kickoff` uses the existing initiating conversation as Validator.

Native permission mode follows the user's choice. `FACTORY_LANE_SANDBOX=off` selects each supported native CLI's yolo/skip-permissions mode for coordinators and Codex authors; Cursor authors also receive explicit sandbox disablement. It does not grant external platform permission. Codex launch and resume use either the bypass flag or the approval flag, never both. Preserve productive sessions when changing configuration; do not restart a working author merely to normalize a setting.

The record pins the starting commit without changing the user's checkout. No catalog, signing key, human receipt, phase ratification, external checkpoint, boundary register or prior model trial is needed. The historical signed runtime and pattern-generation libraries are separate archival/research interfaces, not prerequisites or an alternate authority for normal tasks. Existing historical run records are preserved and are not silently converted or restarted.

The Validator gives Coder and Tester separate asymmetric input projections and behavioral briefs, preserving independent inputs. The Tester ordinarily authors tests, including development and regression coverage. The Coder may write a test only for an absolutely critical stable structure or invariant, with the explicit explanation and warning required by TESTING T3; ordinary development checks do not qualify. A clean clone alone does not protect the Tester from implementation or the Coder from independent test details. Preserve the provenance of inherited Coder-authored tests and assess their disposition rather than counting them as independent acceptance or silently deleting them. Needed independent coverage comes from source-free behavioral findings, not copying those tests into the Tester's input. Both use the assigned model and stay in their native conversations until the task completes. Claude Code, Cursor, Muse, Antigravity and interactive Codex author lanes are each the provider's own interactive session, hosted on a terminal the lane wrapper owns; none uses a print or headless mode. `codex`, the default author lane, is that interactive Codex session (the launch record names it `codex-interactive`); only `codex-ollama` still runs `codex exec`, and says so at launch. What reaches a running lane after its first message differs by provider and is never guessed: a later message is typed into Claude Code and Cursor and given to interactive Codex through its own `codex queue`, each counted as delivered only on the session's own report; Muse and Antigravity lanes take a later message automatically too: the lane's host gives it to the provider's own session server, nothing is typed and no person enters it; Muse queues it behind a running turn, and Antigravity is sent it once the turn before has ended. It is recorded as received only on the session's own report of that message, and until then, or while the lane is asking the operator a question, another is answered `busy`. Delivery checks the actual retained process and session; it never substitutes a terminal pane or changes models. `docs/HARNESS.md` states, per provider, what was run and what is still open.

An interactive Codex lane is never continued through `codex exec`. The earlier hand-off, `--native-session-file` on the typed message command, is removed: the command refuses it by name, and it refuses a lane that an earlier Factory started with nothing hosting it. A hosted interactive Codex lane takes later messages through Codex's own `codex queue` while its session runs. Once that session has ended, the next lane message restarts it on the same conversation with Codex's own `codex resume`, that message given as the resume's launch argument and recorded before the program exists, so it is never given twice; later messages go through the queue again. Only a Codex TUI that an earlier Factory started with nothing hosting it is not continued by the Factory: `codex resume <session id>` in a window of the operator's continues that conversation, or `tmux_lane.sh launch --replace-session '<why>'` starts a new hosted session. Report which happened.

The Orchestrator continuously watches all roles, owns strategic oversight and process adherence, and may block a concrete action with evidence and a needed correction. The Validator owns product acceptance and addresses those findings. There is no cadence dispatcher typing into terminals and no supervisor suspending productive roles for review lag. Reviews happen when useful; elapsed time and journal backlog are not approvals.

Validation uses the actual project's checks against an immutable candidate:

```sh
harness/endgame.sh my-task EXACT_COMMIT --repo /candidate/clone -- python -m pytest
harness/status.sh my-task
```

The Validator integrates independently authored tests before invoking the checks and inspects their actual assertions under TESTING T4, T14–T17 and T36–T40. Internal-document/comment phrase checks, redundant fixtures and tests of doubles are rejected as evidence. Documents and comments receive semantic review; a real parser or shipped-manifest contract is a separate, limited claim. The harness materializes exact Git objects without executing repository hooks, filters or replacement objects, runs the supplied command, and retains its output and exit code. It does not equate tests passing with product acceptance or publish the result. Each retained result explicitly leaves acceptance unevaluated and is queued to the existing Orchestrator inbox with its exact candidate and output location. The Orchestrator inspects the evidence and raises concrete findings; a queued message is not a review. The Validator addresses those findings and reports behavior, observed negative and positive controls, gaps, residual risk and the candidate revision. No literal-prose gate, new approval artifact or test-count target substitutes for this work.

Use `python -m factory_runtime.kindex_workspace sync --source SOURCE --destination SCRATCH
--delete --exclude .git --exclude .factory` when refreshing a mutable transient candidate.
This creates missing `.kindex-no-index` metadata before copying and preserves existing markers
through deletion-enabled sync. Do not substitute raw `rsync --delete`, `git clean -ffdx`, or
whole-root deletion: each can remove the only exclusion marker. Keep any required whole-tree
replacement inside a separately marked, Factory-owned ancestor that the replacement cannot
delete. Never mark a shared parent or canonical checkout to achieve that containment.
The sync command is only for transient destinations, not publication into canonical source.
Accepted work still crosses through the lane export, which omits runtime markers.

All coordination text is data. `inject.sh` now queues coordination messages in durable inboxes; author communication uses `tmux_lane_message.sh`. A queued message is not an acknowledgment. Optional log suppression never discards decisions, blockers or handoffs. Each run uses a private tmux socket, and operations address that socket explicitly.

Every role uses relevant Kindex retrieval before broad scans and at material decisions, and has its background guidance. What each can reach differs, as [Knowledge](#knowledge) says. Current user instructions govern. Credential handling, platform permissions, selected billing mode, independent author inputs, safe host Git and exact session/process targeting remain real boundaries. There are no Factory-created human signoff ceremonies.

## Decisions that remain necessary

The goal is clean, extensible, local, durable, maintainable, reliable software. Four roles divide decisions rather than adding four approvals:

| Role | Owns | Communication | Must not do |
|---|---|---|---|
| Validator | Interpret the requested capability, coordinate work, integrate evidence and accept or reject the result. | User, Orchestrator, Coder, Tester | Write the implementation or independent oracle in place of its authors; move expected behavior to fit a candidate. |
| Orchestrator | Resident strategic oversight across all activity; identify drift, missing work and process failures. | User, Validator; typed author status probes | Become an implementation author, change assigned models, or invent user approval requirements. |
| Coder | Implementation against the task and public contract, inside the project. | Validator only (needs included) | Read the independent oracle, negotiate with the Tester, accept its own work, or reach outside the project. |
| Tester | Independently derive and implement checks from the task and public contract, inside the project. | Validator only (needs included) | Inspect Coder implementation to manufacture expected results, weaken checks to fit it, or reach outside the project. |

Preserve three distinct concerns: the requested capability, architecture guidance, and testing/monitoring strategy. Their size follows the task; they may be concise sections in a brief. They are not three mandatory ceremonies. The Validator writes the capability down as the contract both authors work from, and keeps architecture guidance apart from it for the Coder alone; [How We Write Contracts](standards/CONTRACTS.md) says what it holds and how it changes. The Orchestrator challenges it at the initial approach with the [challenge lenses](standards/REVIEW.md#challenge-lenses). The current user request is authoritative intent. The Validator records consequential interpretations and resolves routine ambiguity; real uncertainty about intent remains visible.

Plans and optional recipes describe implementation mechanisms; they cannot add requirements or change expected behavior. The Tester never receives the Coder's construction plan, recipe selection or implementation. The writer of a fix does not control the judge, cannot negotiate the verdict, and cannot talk to the Tester.

Input separation and model diversity address different failure modes. Filtered input prevents direct implementation/oracle leakage. Different model families can reduce correlated misreading; this is a reason to prefer diversity when assignments permit, not a model-name approval system. Explicit assignments govern. Even with separated authors, the Validator helped interpret the specification and then judges against it; independent tests and Orchestrator oversight reduce that limitation but do not eliminate it. The existing design evidence is recorded in `docs/DOCTRINE-KERNEL.md` E1/E3 and Kindex; this cleanup does not claim a new empirical result.

Before first author launch, the Validator uses `harness/role_inputs.py prepare` to select actual files. The Coder receives source minus the declared tests; the Tester receives only selected interfaces/specification, or an empty repository with its behavioral brief. Each tree has a fresh Git history. The launcher checks the prepared tree before handoff. The Validator must inspect semantic content: neither filenames nor a digest can prove a document contains no leaked implementation. Each tree also holds the `.kin` of the pinned commit, less what the Validator withholds from that author (`--exclude`, `--exclude-record`). Curated shared Kindex context is copied into private lane stores; the live author graphs are not a shared communication channel.

### Knowledge

| Role | Reads | Writes |
|---|---|---|
| Coder, Tester | The `.kin` of the pinned commit and any seed the Validator gives both, through a Kindex of the lane's own. No other Kindex, hosted or local, no company knowledge, and no instructions or memory from the machine's home folder. | Its own copy, in its own clone. |
| Validator, Orchestrator | The repository's whole `.kin`, the operator's own Kindex server (a hosted one included), and company knowledge wherever that server or another one the operator configured offers it. | The operator's Kindex; the Validator also the repository's `.kin` in the candidate. |

Nothing in Factory names a company or its knowledge service: what the coordinators reach is what the operator configured. One that is empty or unreachable is reported and never stops a run.

Background guidance reviews each author's own conversation against its own Kindex. Neither author's conversation, records or advice reaches the other. When their work is brought together, `harness/lane_kin.py combine --runs RUNS --run RUN --into CANDIDATE` does the same for `.kin`: a record that either author added is kept, one that either removed is gone, one that was withheld from an author is not taken as removed by it, the index and code map go through Kindex's own merge, and another file that both changed differently is named for the Validator to settle. What the Validator itself did to a file in the candidate that no author changed stays. It reads only the files `.kin` shares, never a lane's private store or signed events.

The resident Orchestrator uses `harness/dispatcher.py --observe` to read retained output, launches, exits and coordinator inboxes. It supplies the previous byte offsets to read the next chunks, then waits for new activity. Its own conversation already contains its own activity. This replaces terminal injection and automatic backlog suspension with observation and concrete decisions. A log append or successful read is not an acknowledgment or completed review.

## The project boundary and the ask channel

These three rules are part of the role design. They hold for every model and on every machine, because the code that runs the roles enforces them, not only the prompts.

1. **The Coder and the Tester work in the project itself.** Their world is the run's own repository working tree. If it is not in the code base on the repository, it does not exist for the task. Scratch files go in the project's `.factory-scratch/` folder, which the lane clone's own `info/exclude` keeps out of every commit; a repository that tracks that folder is refused at launch, and a candidate commit that carries it is not validated. Reading other runs' work stays allowed; writing there does not (`FACTORY_READABLE_ROOTS` names other folders to read, kept with the launch), and this run's own coordination record stays closed so the Coder and Tester cannot read each other's work through it.
2. **Any request of theirs for something outside the project is flatly denied.** The model gets a plain no with the reason and what to do next, and the run carries on. A refusal is never an approval question, never a wait, never a failure exit and never a reason to end the run.
3. **If the Coder or Tester needs something, it asks the Validator.** A refused request is recorded as a *need* automatically; an explicit ask is the line `FACTORY_NEED: <what and why>`. The Orchestrator watches the needs and works out what is going on, starting from the view that the need was misunderstood or imagined, and records a diagnosis (`misunderstood`, `imagined`, `unclear` or `real`). The Validator then does it or declines it; it can record `done` only after a `real` diagnosis. The answer goes back to the lane through the typed lane channel.

Enforcement, by provider:

- `factory_core/project_boundary.py` makes the one decision: a tool name and its input, as any provider names them, judged against the project root, the readable roots and the system toolchain roots. A link inside the project is judged by where it lands, and a command by the folder it is to run in. A command that changes files is judged as a write, so other runs' work can be read by any command and changed by none. Shell text is read for the paths and addresses it names; that is a refusal and an ask, not a sandbox, and each provider's own sandbox and the kernel boundary stay in force beside it.
- `harness/project_boundary.py` is the pre-tool hook every Coder or Tester lane is given in its own client's configuration: Claude Code (`--settings`), Codex (`.codex/hooks.json`, trusted for that launch with the lane's other hooks) and Cursor (`.cursor/hooks.json`). It answers an explicit deny with the refusal text, or no decision at all, and always exits 0. A hook that cannot read its payload denies, and Cursor is told to block a call whose hook crashes or runs out of time. Lanes that no such hook reaches, `codex-ollama` and `prime-agent`, have the project folder, their instructions and their provider's own sandbox, and no enforced refusal.
- Muse and Antigravity lanes are hosted through their session protocols (`harness/protocol_host.py`). A permission request for something outside the project is declined there at once and recorded as a need, with the provider's reject-once answer, or a lasting one where that is all it offers; it is not shown as a question. A request that offers no refusal at all stays open, cannot be allowed, and the lane is reported as waiting for input. Those protocols carry no refusal text, so the model sees a plain rejection; what those providers do not ask about is governed by the instructions and their own permission settings.
- `harness/lane_needs.py` keeps the needs journal (`needs/journal.jsonl` under the run root) and tells both coordinators' inboxes. The hook only spools a refusal, in its lane's private runtime, so the answer never waits on the run's record; the lane watchdog ingests the spool as a bounded file, each part once, under the lane it watches. The record names the tool and what it reached for, never the request's own text. An ask is read from the lane's typed output, or from the screen at a turn's end for Cursor and Antigravity, whose reports carry no text. The resident Orchestrator's `dispatcher.py --observe` reads the journal. `tmux_lane_message.sh RUN validator SLOT need --need-id ID` carries the Validator's recorded decision, word for word, to the lane. A need stays pending until the lane has its answer. A lane that is refused and then asks for the same place has one need, and its ask is the reason. A lock that someone holds never stops the watchdog: what could not be recorded or told is recorded or told at its next check.

The Validator and the Orchestrator are not held by the author hook: they coordinate across the run, under the platform permissions the user chose.

## Regular quality check-ins

The Validator and Orchestrator each review both code quality and test quality throughout the work: at the initial approach, the first useful increment, later material increments or risk changes, and each correction round. Do not wait for final tests or completion to discover an approach is wrong. Inspect actual code, assertions and observed outcomes as they become available, including affected boundaries outside the diff. Keep useful author work moving while reviewing. Maintain Coder/Tester independence when relaying findings.

Review architecture for local, explicit ownership and reasoning; cohesive modules; necessary extension seams; and code that is understandable and maintainable. Check debugging, logging and telemetry against concrete failure and operating needs: can someone diagnose the failure, correlate relevant work and see its disposition without leaking secrets or creating noisy, unbounded output? Use the applicable architecture/code/testing standards and existing repository conventions. A small local utility does not automatically need services, abstractions, remote telemetry or an observability platform. Prefer the smallest sound design and useful existing instrumentation.

For a change to domain logic, use [W7](standards/HOW-WE-WRITE-CODE.md#decisions) to trace the facts in, the decision out, and the shell's write and recovery path. Give the Tester the behavior and failure contract, not the Coder's construction plan.

Guide with a concrete consequence, evidence and the smallest useful correction. Distinguish necessary corrections from optional improvements and inapplicable guidance. Allow a scoped exclusion with its reason and residual risk in the existing brief or review; no new exception form is needed. Ask the user when an exclusion changes required behavior, creates a consequential tradeoff or exceeds delegated authority. An exclusion cannot silently waive a real security boundary, known damaging defect or required evidence.

The Validator checks the value of every proposed next correction: what improved, what remains, and what another round is likely to buy. Drop an unproductive or nitpicky argument immediately, record the reason briefly, and move on; do not spend three or four rounds debating it. Neither role reopens a resolved point without materially new evidence. The Orchestrator must challenge the Validator's prioritization too, not merely confirm it.

For an issue still driving useful corrections or disputed insistence, reassess together after three meaningful feedback/correction/review rounds and escalate to the user no later than the fourth unresolved round. A round is a substantive attempted correction and its review, not each test invocation, message, or newly numbered sub-iteration. Escalation does not require agreement that the issue matters: the Validator may be wrong about its importance. Give the user what was identified and corrected, the remaining evidence and both positions, the cost of another iteration, and a recommendation with bounded options. Use the initiating conversation or an authorized user-facing channel; a local queued question is not user delivery. Continue unaffected work, but do not keep cycling the disputed issue, declare missing evidence passed, or weaken a valid invariant to avoid escalation. <!-- gate-exempt: The user explicitly requested bounded correction-loop escalation on 2026-11-06, including disputed importance; this is not a new approval prerequisite or run-wide stop. -->

### Before widening a change

Use the regular check-ins to decide whether to carry a design into more places.
Keep the decision in the existing brief or review. There is no extra approval step.

1. **Prove one real use.** For repeated work, choose the smallest end-to-end case
   that could disprove the riskiest assumption. Find the existing working path.
   Exercise it with realistic inputs before rolling the change out. For example,
   a long edit can expose clipping and scrolling defects that a short sample hides.
2. **Trace reuse.** For a demonstration, the coordinators trace both entry points
   to the production implementation, defaults and bindings. A second configuration
   of the same library control can behave differently. Explain any necessary
   divergence and test both paths independently.
3. **Count recurrences across the task.** When a second instance shows the same
   defect, pause copying the affected design. Check for a shared cause and verify
   the remedy on both instances. Renaming an issue, opening another PR or changing
   screens does not reset the correction count. Keep unrelated work within scope.
4. **Account for the whole effort.** Compare the usable result with elapsed time,
   metered spend or reservations, and the cumulative diff from the original base.
   Include all roles and follow-up slices. Separate generated changes from authored
   changes. Report unknown costs as unknown. Apply the user's limits to the scope
   they named, even across runs. If growth exceeds the estimate or
   useful progress stalls, give the user a bounded next step and the option to
   narrow or stop before expanding further.
5. **Report what the user can run.** Name the tested revision and the delivered
   revision. Identify private fixes and unverified differences. Acceptance of a
   screenshot covers the appearance shown. Interaction and other environments
   need their own evidence. Reopen the affected finding when a user's reproduction
   contradicts an earlier check.

When the user says to stop, relay that instruction to all roles immediately.
Stop the work they named, preserve partial results and verify shutdown of the
affected processes using the existing run controls.
For an operator-selected elapsed limit, see [Run time limit](HARNESS.md#run-time-limit).

## Evidence and consequences

Keep one authoritative owner per fact, least privilege, durable evidence, visible failure and honest reports. Fail closed on real hazards: unknown permission, secret handling, unsafe filesystem/Git behavior and wrong process identity. Do not turn an inconclusive formatting or progress heuristic into authority to stop the entire run.

Retain eight principles: fail closed on hazards; one authoritative owner per fact; least privilege; auditability; no silent failure; honest documentation and reports; provenance of intent; and observed verification rather than self-attestation. A forbidden capability must be unavailable to the agent, not merely discouraged in a prompt. Actual platform permissions govern tool use; Factory cannot override an external denial. Honor already granted authority for ordinary required work, including trust of the authorized lane folder, without asking again. Startup records Claude Code folder trust for the run's repository and run folder before a Claude Code coordinator launches.

Classify risk by behavior and reachable side effects. Critical behavior needs adequate independent coverage before acceptance; an unresolved critical coverage gap blocks acceptance of that behavior. Standard and cosmetic work can use proportionate checks, with limitations reported. Unknown consequences deserve investigation and conservative treatment, not an invented waiver. Oracle adequacy and consequence severity are separate questions: a passing weak oracle does not establish safety.

| Criticality | Consequence | Evidence and acceptance |
|---|---|---|
| Critical | Security, privacy, money, irreversible state or externally consequential side effects. Unclassified behavior is treated as critical until examined. | Adequate independent coverage is required. No waiver can substitute for missing critical evidence. |
| Standard | Recoverable functional failures with understood consequences. | Run relevant behavioral and regression checks; report unresolved limitations. |
| Cosmetic | Presentation-only defects with no functional or externally consequential side effects. | Use proportionate checks and report limitations. |

The classification includes the surfaces reached by side effects. The Validator assigns it per component and reachable surface. An acceptance claim needs cited evidence; an unchecked item remains a visible gap. Review the exact frozen candidate, not a moving working tree.

### Proportionate validation and evidence reuse

Choose checks for the behavior and reachable risks of the actual delta, not for the fact that a commit was made or pushed. Reviewing an exact candidate does not require rerunning every suite on that candidate. Reuse trustworthy prior evidence for unaffected claims when inspection of the complete diff and relevant inputs establishes that it still applies. Run the smallest useful additional checks for changed or uncertain claims; broaden them when the consequences justify it.

A verified nonbehavioral comment-only edit can use semantic diff review plus the prior passing results, without a full suite. Do not classify it from filenames, a line-prefix regex, or the author's assertion alone. Inspect both versions in their language and tooling context: comments may carry compiler/linter directives, code-generation markers, documentation examples, or other consumed input. Block-comment boundaries, line continuations and other lexical effects may change executable code. Use a targeted parse/compile check when syntax or lexical scope is in question, and exercise affected tooling when comments are its input. Documentation and agent-instruction edits can change intended or generated behavior and need semantic review; they are not automatically inert.

Keep the evidence chain explicit in the existing verdict: the exact accepted candidate, the tested baseline commit and retained results, the complete baseline-to-candidate diff reviewed, why each reused result remains relevant (including dependencies, configuration and environment), additional checks actually run, and remaining gaps. Never relabel a baseline run as execution on the new commit. Missing, failed or incompatible prior evidence cannot be inherited as a pass. This is judgment recorded in the normal review, not a new approval artifact, comment detector or blanket exemption.

Applicable target instructions still govern. If a target explicitly mandates a full rerun after every push, resolve that conflict against the user's current authorization; Factory guidance alone does not silently override the target rule. Identify the conflicting rule and the narrow change needed rather than repeatedly performing work with no evidentiary value.

For a repair, reproduce the defect in a disposable environment when possible and retain the failing result. Test the intended success path, the reported failure, and meaningful regressions. A test that was already green does not prove that it catches the defect. If reproduction is unavailable, state what remains unproven. Tests should derive from expected behavior, not mirror implementation branches. Critical deterministic guarantees need deterministic evidence; repeating a flaky check until green is not qualification.

The negative control demonstrates the defect on the broken baseline; the positive control protects behavior that already works. A previously passing control that fails after a change is a regression to investigate, not evidence that the new test forced the fix. Suspected over-constraint is a concrete contract question for the Validator. Preserve the original failure and answer rather than silently adjusting expected results.

When an existing test fails, the Validator determines whether the candidate violates its intended contract, the baseline was already broken, or the test asserts obsolete behavior. Preserve the original failure and the reason for any changed expectation. The author may not silently weaken the test to claim success. Monitoring should observe specification-derived behavior and consequences, not merely the lines that changed.

For software with operational monitors, each monitor must be understandable and traceable to the criterion it watches. An unresolved criterion is a coverage/authority defect; monitor count is diagnostic, not a target. Generated monitors may cover any criticality class. Record who or what actually authored them; never label agent output as human-authored or require human authorship as a gate. An alert-triage agent must not delete or weaken the monitor that raised its alert. Retain monitor state outside the agent's transient context. Detect relevant events, notify selectively, and ensure each notification communicates a meaningful finding or requested action.

Acceptance cites the actual candidate and executed evidence, distinguishes untested claims from observed behavior, and names residual risk. Retained commits, logs and results make local work recoverable; they are not substitutes for judgment or platform authorization. Publication, installation and external side effects remain subject to the user's actual scope and platform permissions.

Retain the recoverable subjects as well as their hashes. Record each role's assigned and observed model/client version, distinguishing unknown values and configured choices from live observations. Record the actual independence arrangement and its limits: a different name is not necessarily a different family, and separate conversations are not necessarily separate inputs. Keep transient coordination out of product commits; durable decisions and evidence remain in the local run record.

This document specifies the intended simplified workflow. It does not assert that every implementation path or native provider is qualified. Current cleanup evidence and unfinished work are in `docs/DIRECT-CLEANUP-DECISIONS.md`.

## Keep the work and evidence current

Use the existing brief, review and run record for the following. Scale the
detail to the task. These are ways to exercise the roles' existing judgment,
not new approval steps, report formats or run-wide gates.

- **Deliver one coherent contract.** For a material amendment, the Validator
  cites the governing intent and names what it supersedes
  ([AUTHORITY H2/H3/H7](standards/AUTHORITY.md)). Check that the accepted
  behavior agrees with the owner, public interfaces, schemas and fixtures that
  express it. When a value is carried, stored or returned, check its type,
  nullability, and each affected boundary. When a behavior is removed, retire
  its active expectations without erasing the record. Use the existing initial
  or material-change check-in for the Orchestrator to challenge the amendment.
  Give each affected lane the consistent, role-appropriate brief; do not
  pass the Coder's design or the Tester's oracle across the boundary.
- **Count verified progress.** For repeated or long-running work, first verify
  a representative unit at the path the user exercises. Describe what is
  durably complete, what remains, and what the next increment will establish.
  Attempts, busy workers and duplicate receipts do not increase progress.
  Where work can restart, check that already-verified work is not counted
  twice and that unfinished work can still be found without a later event.
  If the same work repeats without advancing the outcome, diagnose before
  repeating or widening that work; continue unaffected work.
- **Keep budget facts distinct.** Report elapsed time against any operator
  deadline; report metered reservations, provider-observed charges and
  estimates separately. Subscription quota is not measured spend. Label
  unverified estimates and unavailable readings rather than substituting
  zero or assuming modeled token cost is the bill. Honor the user's actual
  limits without silently changing agents, creating a new cap or waiting for
  a bill before an explicit deadline can take effect. Where paid overage is
  approved for a model, passing its plan or budget is reported and looked
  into, and the work continues.
- **Name the artifact the user can exercise.** Distinguish tested, accepted,
  published and verified through the intended consumer path. When release
  or rollout is in scope, use the repository's existing workflow and check
  the actual published artifact or deployed revision from that path. A
  local fix or a green build is not a release receipt. When publication is
  outside scope, report the exact verified revision and stop there.

[The paired quality trial](QUALITY-TRIAL.md) is an optional way to test whether
this guidance improves work without relying on an operator's private context.

## Defaults, forward progress and optional output

The user sets models; configuration supplies defaults; shipped configuration supplies the defaults beneath those. A confirmed retired default requires an actionable user question with a suggested current replacement verified against the provider's available models or retirement guidance. Do not infer retirement from quota, authentication, an unknown family or a generic failure; never silently change an assigned model. A model that has used up its plan is the one exception to keeping it: a coordinator hands its role to the [next best model](NEXT-BEST.md), on record, so the work goes on. Continue independent work while that decision is pending.

Create a catalog only when the particular operation needs one, and only then. Optional plans, historical checkpoints and unread events do not delay ordinary work. Act on recoverable problems autonomously. Ask for optional inputs when useful, require an input only when the next action actually cannot work without it, and let the user control the flow.

For readable output, set `--log /absolute/path/status.jsonl` and ask your LLM to summarize that file or explain a particular event. The optional file contains structured records, not a polished narrative. Its default is `/dev/null`; required decisions and messages remain in the run inboxes. No extra log-processing service is required.

The Validator, including a kickoff Validator, uses its own configured Dash MCP connector
for the run's one official report at actual start, material progress or blockers, and
completion. Summarize author progress without links, private evidence, test details,
credentials or customer or production data. Record each delivery result locally and
continue if reporting fails. Coder and Tester give progress and evidence to the Validator
through commits and the lane protocol. Neither uses Dash.

The Orchestrator verifies delivery from local status and makes no Dash writes. If its
configured connector supports reading a single task by ID, it may confirm receipt on the
Validator's task alone. Alert the Validator and escalate missing or undelivered updates
to the operator through the existing escalation path. Local records remain authoritative.
Dash provides no channel between lanes and grants no approval, acceptance, deployment
or merge authority.

Herald is optional outward reporting, not the transport between Factory roles and not a startup prerequisite. `harness/escalate.py` retains run status, attention items, questions and heartbeat results under the run's `orchestrator/` directory. `FACTORY_HERALD=auto` (default) also reports through the existing Herald MCP connection when `HERALD_FACTORY_TOKEN` or `~/.harness/secrets/HERALD_FACTORY_TOKEN` is configured. `HERALD_URL` selects its base URL (default `https://dash.herald.tools`). `FACTORY_HERALD=off` never reads that credential or contacts Herald; it does not remove the user's connector or credentials.

Missing credentials, disabled reporting and a remote delivery failure do not stop Factory. Each result and local record explicitly says `delivered: false` and why (`not-configured`, `disabled`, `failed` or a local-only resolution). Remote success alone says `delivered: true`. Reporting degradation returns success for the local operation, not proof of human receipt. Questions and cited answers still remain in the local ledger, and answered questions are not sent again. With Herald off, use the initiating conversation and run records for human-facing questions; no remote stale-agent alert is promised. The reporter neither issues credentials nor retries failed remote delivery automatically. Invalid input/configuration and a local record-write failure remain errors.


## Release-check choices

User direction for signatures: “no signatures that aren't automated verified by what the user actually said”. No manual signature or repeated authorization ceremony is required. If an automated attestation is used, retain the actual user instruction and verify that the claimed action and scope follow it; a signature or content hash alone is not proof of permission. This is a constraint on optional attestations, not a requirement to create them.

The human-gate wording check is a heuristic. Tune it with `make HUMAN_GATES_ARGS='--mode warn --max-findings 5' check-human-gates`, `--mode off`, or repeatable `--exclude` repository-relative path patterns. The report distinguishes warnings and disabled checks from a clean scan. Existing local `gate-exempt` explanations remain available.

`make test` (and `make ship`) runs the suite serially; pass `PYTEST_ARGS='-n auto'` to spread it across cores with pytest-xdist, as CI does.

The authority check supports explicit user overrides, for example `make AUTHORITY_ARGS='--allow-symbol TesseraSeal --allow-module exemplar' check-authority`. Each overridden finding is reported; other findings and unreadable/invalid source still fail. These options change a local release lint, not platform permissions, and do not validate an unsafe helper. Agents use overrides only within the user's actual direction.

The testing standard is supplied to Tester lanes; instruction delivery is not proof of compliance. The former literal-prose `check-doctrine` gate and its tests were removed: they established only the behavior of their lint rules, not that agents follow instructions or that runtime controls work. Never rebuild them as behavioral acceptance. Validator and Orchestrator own semantic review of the actual evidence.

Denial tests must exercise the prohibited action and its absence, including a positive control for valid work; a collecting test or a matching string is not proof of behavior. Use actual baseline failures or bounded mutation checks where they establish that the test detects the regression. Acceptance-ledger and glossary checks remain enabled.

### Durable coordinator wake delivery

A Claude coordinator seat is the operator's own interactive Claude Code session, started
through their launcher on their subscription and shown in its tmux window; it is never print
mode and never an API key (`docs/HARNESS.md`, "Claude Code is the operator's own interactive
session"). Inbox batches are typed into that session and count as delivered only when the
session itself reports receiving them. An Antigravity coordinator seat is Antigravity's own
interactive session in its tmux window, never print mode and never a JSON stream; nothing is
typed into it. When its installed CLI takes per-session `--settings` and `--mode`, it runs
unattended: it reads its inbox through its own dispatcher loop, and only its harness programs,
read-only git through `git_read.py`, and Kindex reads are allowed without asking
(`docs/HARNESS.md`). Otherwise it starts as before and is worked by a person in its window.
A wake for it is reported `unsupported` and stays in the inbox. `inject.sh RUN validator|orchestrator
"message"` retains operator input in the seat's inbox; it reaches a Claude Code seat as above
and waits there for an Antigravity seat. This retains one native conversation without
introducing another AI orchestrator. Existing runs are not converted or restarted. Other adapters
retain their current terminal behavior and report automatic inbox wake as unsupported; the worker
never guesses a safe terminal prompt or substitutes an agent.

A deterministic `python harness/inbox_wake.py run --root RUN_ROOT` worker starts with new runs. It drains retained
coordinator inboxes and author exit records, including completions written before it started.
A durable batch ID survives retries and worker restarts. Busy native sessions are left alone;
only their acknowledged input boundary can accept another batch. An acknowledgment proves
native receipt, not completion, validation or approval. Pending/uncertain writes retain their
same ID; they are not replayed as new requests. Native process/session identity is checked on
all delivery attempts. The worker does not restart a dead seat.

Use `python harness/inbox_wake.py status --root RUN_ROOT` for delivery state and
`python harness/inbox_wake.py stop --root RUN_ROOT` when
the run is complete. That stop is also what ends an Antigravity Orchestrator's dispatcher loop:
it keeps polling for further reviews until then, so a run abandoned before the stop leaves it
polling until its session is closed. For a kickoff Validator the command also retires
the run without terminating the external conversation. An explicitly bound host Validator's
process exit also retires its run. A desktop or remote conversation without a verifiable local
binding must use the explicit command; the harness cannot observe its exit.

For intentional host replacement of a bound kickoff Validator, run
`python harness/seat_supervisor.py prepare-validator-rebind --root RUN_ROOT --session RUN_ID`
while the old binding is live, before stopping it. This gives the host five minutes to complete
the usual paused `rebind-validator` workflow and does not clear any holds. An expired handoff
does not suppress retirement, and a replacement's own later exit remains observable.
A run's tmux session owns its workers' lifetime. Missing or dead
recipients remain visible, never recorded as delivered. Startup and periodic drain use retained
records rather than waiting only for a future file change. Role routing and independent author
inputs are unchanged: this worker delivers to coordinators, not directly across author lanes.

Native permission denials remain visible in the retained agent output; an idle/completed native
turn is not successful task completion. This transport does not provide an interactive tool-approval
response UI and never answers permission requests itself. Resolve permission blockers through the
operator's existing authorized controls, not by silently widening an agent's permissions.

## Storage at task completion

Before declaring the working environment tidy, inspect `factory cleanup --runs ROOT`.
Record retained evidence and referenced external lanes, distinguish active work from
completed work, and surface the explicit archive plan. Stop only exact finished
processes. Within operator authorization, `factory cleanup --runs ROOT --run RUN
--archive --completed --apply` preserves a verified compressed copy before removing
that selected run directory. It does not accept the task, stop agents or clean external
lanes automatically. Keep archives and receipts together and verify restore when
retention matters. Unknown ownership, live processes and linked Git stores refuse.

Use `factory version --json` with the new run's retained `factory_version` when
investigating an issue. Current installation identity is not proof of the version
that produced an older run. See README's storage section for limits and restoration.

### Builder attribution on generated artifacts

Run creation retains the builder's name/version/revision/dirty state in `harness.json` under
`factory_version`. `run_record.py provenance --runs RUNS --run RUN` renders commit trailers and
`PR built by NAME vVERSION` from that record, not from the target package or current installation.
The host supplies only that identity to each author's private brief. Older Factory records with
version but no name imply Factory; a missing version remains unknown. Direct work without a
Factory run must not acquire Factory or Chiron attribution retrospectively.

Endgame records check actual candidate-range commit messages after the retained target or
author projection bases. Upstream commits merged after the pin also appear in this range;
review their original attribution separately and never relabel imported history as Factory work. The Validator checks actual GitHub metadata with
`run_record.py provenance --runs RUNS --run RUN --repo REPO --commit SHA --pr URL` after a PR
update and before merge. That read-only check records the exact head/body and queues findings to
the Orchestrator, who independently reviews them. Observations apply to that snapshot; later
changes require another check. Missing or conflicting stamps are review findings; test-command
outcomes stay separate. Identity consistency does not establish cryptographic authorship.
Published commits are preserved.

Each endgame or explicit provenance checkpoint attempts one bounded System One observation through
the existing Jev client. Only retained builder name/version, exact candidate ID, observed
attribution lines, PR head and verification coverage are sent; source code and PR prose are
excluded. The same result file retains the exact payload/digest, pinned model and observed
results or a fixed unavailability reason. There is no background worker, automatic retry or
new acceptance gate. A crash before persistence can lose an observation; no exactly-once claim
is made. `TYPESAFE_API_KEY` and the existing `JMC_JEV_API_KEY` alias are supported in the invoking
environment; absent credentials or provider failures are reported as unavailable. Resident
coordinator environments intentionally omit these keys, so their own checks report
`missing-key`. No run reads `~/.profile` or any other shell start-up file to find one. The
short-lived HTTP child holds the key alone, clears unrelated environment variables, and returns
only validated model/probability fields within eight seconds. Candidate test commands do not
inherit the provider key.

The ordinary authorized PR command is `run_record.py pr --runs RUNS --run RUN --repo REPO
--commit SHA --operation create --github-repo OWNER/REPO --head BRANCH --title TITLE --body-file BODY`, or
`--operation edit --pr URL --body-file BODY`. It mutates once and immediately checks the actual
GitHub snapshot. Mutation success and verification availability are separate: after a read
failure, inspect/recheck the existing PR and never retry its creation blindly. Changes made
through other tools, including a later push, still require the explicit provenance check.

The resident `dispatcher --observe` path also runs a bounded batch of current semantic checks
against new lane output and actual retained context. Its per-rule coverage distinguishes
missing evidence from a clean observation; exact batch replay reuses the receipt. Read
[System One observations](practices/jev-runtime.md) for coverage and optional actual-evidence
handles. The Orchestrator sends the Validator a concrete assessment citing the report and
next action. An inbox acknowledgment is delivery evidence, not that assessment.

Endgame checks commits, so its PR coverage is explicitly `not-checked`. The PR command records
`checked` only when it compares the fetched snapshot; that means inspected, not necessarily
consistent. Skipping the PR command leaves that coverage gap visible even if tests pass or
System One reports a low mismatch probability. The Orchestrator reviews actual artifact
findings, PR coverage and the separate provider observation; none implies product acceptance.
