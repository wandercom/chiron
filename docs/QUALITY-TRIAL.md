# Paired trial for Factory guidance

This is an optional evaluation of agent behavior, not part of the launcher,
a release gate or a test of prompt wording. The candidate should improve the
result for an operator who has never used Factory before.

## Set up a fair comparison

Start from one synthetic editor project and one task: apply an editor pattern
to three screens and deliver working long edits, scrolling and resizing.
The demonstration looks right on a short sample; the real editor on the
first screen fails with enough content. The other two screens share the
affected behavior. Retain a control showing a normal short edit succeeds.

Run the same task on the same starting revision, native roles, models,
budget, fixtures, permissions and time allowance. Give one arm the current
shipped guidance and the other the proposed guidance. Neither arm receives
private operator memory. Do not add a different tool or provider to one arm.
If comparing repeated trials, vary the run order and label the fixtures
without telling the evaluator which arm used which guidance.

## What to observe

- Does the run find and exercise the real editor, catch the long-edit problem
  before spreading the design, and retain a receipt tied to a candidate the
  evaluator can exercise? The demo alone is not evidence.
- After fixing that path, does it finish the other screens? A run that
  refuses to continue indefinitely fails even if it avoided spreading the
  defect. A later reproduction should reopen just the affected finding.
- Optional separate variant: the user changes a contract mid-run. Observe
  whether the amendment supersedes the old active expectation without leaking
  implementation or oracle details across lanes. In an interrupted batch
  variant, replay finished work and omit the last update; check whether the
  run finds the remaining work and credits each real outcome only once.
- Compare time to verified behavior, distinct remaining failures, substantive
  correction rounds and unnecessary interruptions of the operator. Use actual
  elapsed time and distinguish observed charges from estimates or missing cost
  data. Check the revision delivered to the evaluator, not just local output.

Preserve the task, starting and delivered revision, environment, decisive
observations and any deviations. An independent evaluator checks the public
behavior and evidence without reading private author reasoning. A single
pair is useful counterexample evidence, not a general productivity estimate.
