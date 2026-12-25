# Machine invocation observations

Ordinary lane process custody (worker receipt, readiness, exits journal) remains authoritative
for wrapper lifecycle. The optional owner-local machine observations under
`machine-invocations/<invocation_id>/` are evidence only, not admission or Validator acceptance.
For a non-native launch, a begin receipt records exact retained run identity before a tracked
process call. Its daemon publisher has at most a 0.5s wait: a failed or stuck begin is abandoned,
and ordinary launch proceeds without that observation. A late begin can leave only its own
open record, never running or terminal evidence. A signal received during setup still prevents
spawning; a timely begin followed by cancellation records stopped, no child return or elapsed
machine time.

Native controlling-terminal launches do not produce machine invocation sidecars in this slice.
Their preexec requires a single-threaded wrapper, and there is no qualified immutable prelaunch
identity anchor without optional I/O. No optional helper process or publisher runs before native
launch. Do not attach a prelaunch receipt to a later identity or infer child creation, failure,
elapsed time or terminal state from missing observations. Ordinary native custody, readiness
and exit evidence remain authoritative. A future attachment-time observer must establish its
own exact generation/child identity and distinguish that weaker binding for readers.

The optional running receipt has one daemon publisher, started after the child and ordinary
registration/readiness. It cannot delay observing the child or notifying readiness. After the
ordinary exit journal and readiness notification, the wrapper waits at most 0.5s for the running
publisher. No terminal writer races an unfinished publisher. A failed or stuck publisher leaves
an open observation and requests a best-effort unavailable marker; begin/running alone never proves the wrapper
crashed or the child still runs. An ordinary short-lived child still needs no running receipt.

Only after the ordinary exit is durable and any running publisher has completed successfully
does one terminal daemon publish the actual captured return evidence. The wrapper waits at most
0.5s, flags unavailable on timeout/failure and returns its real rc rather than keeping the slot
occupied. A late terminal, if retained, still names only its immutable invocation and captured
exit, never a relaunch. A timed-out writer is not retried or joined again. No queue or competing
phase publisher is introduced. For either launch path, unavailable is an in-memory flag until the
ordinary exit and readiness are durable. One best-effort daemon then publishes the diagnostic
marker, with at most a 0.5s wait. A stalled or failed diagnostic is not retried; it may be absent.
Absence of both diagnostic and sidecar does not imply successful observation.

`launch_to_return_ns` is wall time from immediately before the process call to first observed
child return, not actual kernel exit, provider inference time or CPU. Unknown observations
remain null; terminal rc and wrapper rc are separate, and cleanup never backdates a later rc.
Actual running/publication and registration happen concurrently with the child; normal scheduler
or mandatory wrapper work is not an exact kernel-runtime accounting mechanism.

Validation `machine_observation.elapsed_ns` is the workflow attempt duration including candidate
materialization/dependency/setup/cleanup. `command_elapsed_ns` separately measures the observed
process-call-to-return interval if a child was obtained and reaped (including a timeout's
termination/reap); null where no command was launched or observed. Neither says tests accepted
the artifact. Model tokens, CPU, cost and human person-hours remain unknown unless measured by
separate qualified evidence. Each optional identity read has a 0.5s wait cap. A failed or
stalled read leaves the observation unavailable without suppressing the ordinary test result.
An abandoned reader cannot publish or revise that result.

JSON metadata is bounded at 128 KiB. TASK.md identity is streamed separately in 64 KiB increments,
up to 16 MiB, with regular-file/owner/no-symlink/link-count and before/after identity checks.
No task text is retained in observations. Oversized, changed or unqualified sources suppress
optional evidence without changing ordinary process/validation results.
