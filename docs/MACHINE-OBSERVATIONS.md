# Machine invocation observations

Ordinary lane process custody (worker receipt, readiness, exits journal) remains authoritative
for wrapper lifecycle. The optional owner-local machine observations under
`machine-invocations/<invocation_id>/` are evidence only, not admission or Validator acceptance.
A begin receipt records exact retained run identity before a tracked process call. Its
publisher has at most a 0.5s wait: a failed or stuck begin is abandoned with an unavailable
marker, and ordinary launch proceeds without that observation. A late begin can leave only its
own open record, never running or terminal evidence. A signal received during setup still
prevents spawning; a timely begin followed by cancellation records stopped, no child return or
elapsed machine time. A constructor that might have spawned but returned no handle is unconfirmed.
For a native controlling-terminal launch the begin publisher is instead a single trusted isolated
Python helper, with no provider environment and a private bounded state handoff. The wrapper must
not create a thread before its controlling-tty preexec. The helper's successful exit is required
before using its receipt; a stalled helper is abandoned and only that owned process is asked to
stop. The 0.5s deadline bounds the post-spawn pipe/exit wait and rejects results arriving after
the deadline. CPython's synchronous Popen exec handshake itself may exceed that deadline before
the wait can be enforced; immediate kernel reap is also not guaranteed during uninterruptible
filesystem I/O. The private handoff is capped at 4096 bytes, including JSON escaping: an unusually
long root path may leave only an open begin and an unavailable marker, never a successor phase.
The wrapper retains its existing child-reaping assumptions; no external SIGCHLD reaper is added
or used as an authority. Non-native begins use the daemon publisher.

The optional running receipt has one daemon publisher, started after the child and ordinary
registration/readiness. It cannot delay observing the child or notifying readiness. After the
ordinary exit journal and readiness notification, the wrapper waits at most 0.5s for the running
publisher. No terminal writer races an unfinished publisher. A failed or stuck publisher leaves
an explicit unavailable marker and open observation; begin/running alone never proves the wrapper
crashed or the child still runs. An ordinary short-lived child still needs no running receipt.

Only after the ordinary exit is durable and any running publisher has completed successfully
does one terminal daemon publish the actual captured return evidence. The wrapper waits at most
0.5s, marks unavailable on timeout/failure and returns its real rc rather than keeping the slot
occupied. A late terminal, if retained, still names only its immutable invocation and captured
exit, never a relaunch. A timed-out writer is not retried or joined again. No queue or competing
phase publisher is introduced.

`launch_to_return_ns` is wall time from immediately before the process call to first observed
child return, not actual kernel exit, provider inference time or CPU. Native persistent drivers
mark the first terminal poll before their final output drain/state save. Unknown observations
remain null; terminal rc and wrapper rc are separate, and cleanup never backdates a later rc.
Actual running/publication and registration happen concurrently with the child; normal scheduler
or mandatory wrapper work is not an exact kernel-runtime accounting mechanism.

Validation `machine_observation.elapsed_ns` is the workflow attempt duration including candidate
materialization/dependency/setup/cleanup. `command_elapsed_ns` separately measures the observed
process-call-to-return interval if a child was obtained and reaped (including a timeout's
termination/reap); null where no command was launched or observed. Neither says tests accepted
the artifact. Model tokens, CPU, cost and human person-hours remain unknown unless measured by
separate qualified evidence.

JSON metadata is bounded at 128 KiB. TASK.md identity is streamed separately in 64 KiB increments,
up to 16 MiB, with regular-file/owner/no-symlink/link-count and before/after identity checks.
No task text is retained in observations. Oversized, changed or unqualified sources suppress
optional evidence without changing ordinary process/validation results.
