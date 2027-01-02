# First draft: setup and qualification

This is a portable handoff from the installation guide to one first **draft**
pull request. It assumes the operator has a permitted sandbox repository and a
small task. It is not a new installer, access-grant mechanism, or approval
rule. The [installation guide](../README.md#install), the host's own setup
kit, and [the normal Factory workflow](SOFTWARE-FACTORY.md) remain authoritative
for their respective surfaces.

## 1. Prepare the account and a safe target

Follow the host's setup kit from a clean account, rather than importing another
engineer's dotfiles or agent sessions. The operator performs their own sign-ins,
accepts required invitations, and inspects and answers any native trust prompt.
Use their own Git/hosting and agent identities, the supported package, and the
selected models. If installation requires a device administrator, their device
administrator owns that step. Do not borrow credentials or switch off native
permission checks to make a missing prerequisite disappear.

Choose one named, approved sandbox project and a reversible task with no
customer records, production endpoint, money or access-policy change. A tiny
README correction or an isolated pure-function behavior with an explicit finish
test is a good first task. The initiating person decides the goal, target and
risk; the Validator records them in the brief. Use the target's actual rules.
If shared knowledge is expected, prove a scoped read as the same operator in
the intended agent; an installed tool or a cached result is not that proof.
Account enrollment, Kindex/Kinbase connectivity, a Signet policy check and a
native model session are distinct observations, not interchangeable receipts.

## 2. Read-only preflight

Run this from the new account's intended terminal after its approved setup.
It does not change configuration, start a model, create a run, push, or approve
anything. Keep the output local and share only the relevant, redacted facts.

```sh
(
  for tool in git gh factory tmux; do
    if command -v "$tool" >/dev/null 2>&1; then
      printf '%s present\n' "$tool"
    else
      printf '%s missing\n' "$tool"
    fi
  done
  if command -v factory >/dev/null 2>&1; then
    factory version --json
    factory run --help
    if factory --help | grep -q 'route-status'; then
      factory route-status --json
    else
      printf '%s\n' 'route-status unavailable in this installed build; native routing not shown'
    fi
  fi
)
```

`version` reports what the actual launcher runs, which may differ from the
source checkout or package pin. Keep the package/build revision alongside the
version if the revision is absent. Compare against the setup kit's intended
pin, not simply the newest version on offer. `route-status` (where supported)
inspects the selected roles without launching them; do not add the optional
catalog probe to this preflight. A compatible executable selection is not
proof of sign-in, available budget or a running conversation. The preflight
prints observations, not an aggregate readiness verdict; its exit status is
not proof that every prerequisite passed. Keep the exact failed step visible.

With the operator already signed into their own GitHub account, these separate
read-only checks show the actual identity and repository permission metadata.
Set `PILOT_REPO` to the assigned `OWNER/REPO`; never guess or broaden it.

```sh
: "${PILOT_REPO:?set the assigned sandbox OWNER/REPO}"
gh api user --jq .login
gh api "repos/$PILOT_REPO" --jq '{repository:.full_name,read:.permissions.pull,write_reported:.permissions.push}'
```

A reported write grant is not proof of successful publication or of review or
merge eligibility. If any prerequisite is missing, report the exact failed
step, what it prevented, and its owner. Keep unaffected work moving; a green
preflight is not the finished qualification.

## 3. Source-only qualification before any native run

This is a source qualification rehearsal, not an added gate on ordinary
Factory work. Reuse the exact-source receipt when already available. From an
isolated checkout of the intended Factory source revision, using its
already-provisioned Python environment (3.12+ and the declared dependencies),
run the existing [prepared-request smoke](PREPARED-REQUEST.md#actual-source-only-smoke):

```sh
python scripts/prepared_request_smoke.py
```

The script takes no arguments and creates its own private disposable Git
fixture, not a real work repository. Expect exit 0 plus `fixture_only: true`,
`held_reason: source-unverified`, one `tests-passed` receipt (exit 0), one
`tests-failed` receipt (exit 19), and `duplicate_refused: true` in both. The
exact commit/tree, task and validation-result hashes are retained. All cases
leave `acceptance: not-evaluated`, `authority: none`, `dispatch: false`,
`provider_live: false`, and `native_agents_started: 0`. Keep this evidence
separate from the later operator-run test. A failed or unavailable result is
reported, not silently treated as a passed native setup.

## 4. One permitted first draft

Only the authorized operator performs this pilot in their own account and
assigned sandbox, after the prerequisites above have been resolved. This is an
actual model run, not a continuation of the no-provider fixture.

1. Prepare `TASK` as a task file stating goal, exclusions, affected contract,
   acceptance test and risk, with the approved source request reference.
   Record the sandbox checkout's `git rev-parse HEAD` and
   `git rev-parse 'HEAD^{tree}'`. Resolve unrelated working changes rather than
   overwriting them. Set `PROJECT` to its absolute path and `RUN` to a new,
   unique run name; do not reuse a stopped or unrelated run.
2. From the verified terminal, follow the existing entry point:

   ```sh
   factory run "$RUN" "$TASK" --repo "$PROJECT"
   ```

   Retain the printed run directory and exact attachment instructions. Inspect
   the selected model and native role records rather than inferring liveness
   from a tmux window. For a packaged install use its documented status/resume
   commands; for a standalone checkout use the corresponding
   [harness instructions](HARNESS.md#start-and-inspect-a-task). Do not start a
   second run merely because the first result is uncertain.
3. The Validator prepares asymmetric Coder/Tester inputs; separate identities
   and independent tests must be shown by actual records. The Orchestrator
   inspects the evidence; the Validator runs the applicable project checks
   against the exact committed candidate and judges the result. A failed test,
   absent role, missing receipt or held prompt remains visible, not complete.
4. Once the task and evidence are accepted and the operator's scope permits
   publication, use the normal Factory publishing procedure in
   [Software Factory](SOFTWARE-FACTORY.md#builder-attribution-on-generated-artifacts)
   to create a **draft** PR for the exact candidate (the `pr` command supports
   `--draft` on create). Read back the actual draft URL and head. If the create
   succeeded but readback failed, inspect the existing PR before retrying; do
   not treat a candidate commit as a published draft. Stop at the draft. This
   pilot grants no merge, release, or permission-change authority.

## 5. Evidence checklist and status

| Claim | Evidence to retain | Does not establish |
| --- | --- | --- |
| Clean account ready | Account identity, package pin, own sign-in and scoped read, without tokens or credentials | That a model ran |
| Request acknowledged | Task/source reference, goal, target pin, next owner and explicit blockers | That the run was launched |
| Native run active | Run ID, exact commit/tree/task digest, role/session receipts for Coder, Tester, Validator and Orchestrator | That the candidate passed tests |
| Validated candidate | Exact new commit and tree, independent test provenance, test result/output and required review | That a draft was created |
| Draft delivered | Actual PR URL, draft state, head equals the validated commit, requester can open evidence under own identity | Merge, production release, or another account's readiness |

A second engineer's own first draft passes only when they follow this guide
under their own account and machine, independently access the receipts, and do
not require a rescue through someone else's session. Retain which steps needed
help, who owned the missing capability, and the exact error or `not shown`.
Report setup feedback to the team's designated support/intake channel with the
failed step and sanitized receipt. The closed-loop fix becomes a separate
bounded task, not a hidden workaround in this session.

This document and its source-only smoke can be reviewed before that laptop is
available; the new-account native run and independent recipient access must
remain **not shown** until the operator completes the real pilot. A teammate's
successful dry run, fixture or draft does not qualify a different account.
