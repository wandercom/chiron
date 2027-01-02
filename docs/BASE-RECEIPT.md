# Test evidence for a specific base

Set `HARNESS_BASE_SHA` before invoking `harness/receipt.sh`. The writer captures
the supplied base and Git HEAD before running the command, even for shell
builtins. It uses that same base for the post-command diff and saves it as
`base_sha` before hashing the receipt. Every new row includes the starting
HEAD as both `head_sha` and the existing `git_head`, even when no base is
supplied. Both fields contain `"none"` if HEAD cannot be resolved.
The comparison ignores Git replacement refs and reports paths relative to
the repository root, including non-ignored untracked files anywhere in the
worktree. The wrapped command still runs in the caller's directory.
Supply a full local commit ID (40 or 64 lowercase hex digits). Only a
successful diff and untracked file listing can produce a known path set.
For `changed_paths_digest`, take each distinct path in sorted order, encode it
as UTF-8 and append a NUL byte, as in Git's `-z` output. Hash the resulting
bytes with SHA-256. For example, a single filename containing a newline
gives `a\nb\0`, while two files give `a\0b\0`. A clean comparison records
`[]` and the digest of the empty string. Earlier nonempty digests used
newline separators. Compare the recorded path lists across formats and
leave historical rows unchanged.

With `HARNESS_BASE_SHA` unset, the writer quietly records JSON `null` for
`base_sha`, `changed_paths` and `changed_paths_digest`. An explicitly empty
value, an invalid or unavailable commit, or a failed
comparison produces the same nulls and a warning on stderr. The writer
discards partial results and leaves surface mapping fields null.

Run `bash harness/receipt.sh COMMAND [ARG ...]`. The writer saves combined
command output in `<id>.log` and appends a row to `chain.jsonl` under
`${HARNESS_DIR:-.factory}/receipts/`. It prints `<id> exit=<code>` and
returns the command's exit code even when the comparison fails.
Older entries omit `base_sha`. Treat an omitted or null base as unknown
and verify each hash using only the fields originally stored.

## Comparing complete observations

The six-field comparison below uses a separate object from the chain entry.
A head can stay fixed while its base advances. Capture both commit IDs and the
actual Git tree under test when the run starts. Add the exact command, observed
test count and process exit code when it finishes. Leave missing facts unknown.
Never fill in a historical base from a branch tip read after the run.

```python
from dataclasses import asdict, replace
from harness.base_receipt import BaseReceipt, freshness

run = BaseReceipt("a" * 40, "b" * 40, "c" * 40, "make test", 12, 0)
saved = asdict(run)  # JSON-compatible object
assert freshness(saved, run) == "fresh"
assert freshness(saved, replace(run, base="d" * 40)) == "stale"
```

For a real comparison, supply the current base, head, expected tested tree
and command independently, and verify the count and exit code against the
run output. Copying values from the saved object cannot verify them.

All six fields must match exactly for **fresh**. A valid difference is
**stale**. The saved object must have exactly six keys
(`base`, `head`, `tested_tree`, `command`, `count` and `exit_code`), and
the current record must be a `BaseReceipt`. Extra keys, subclasses of
`BaseReceipt`, or missing or invalid values on either side yield **unknown**.
Use a plain Python `dict` with plain `str` keys. IDs and commands on both
sides must be plain `str` values. Subclasses return **unknown** because
custom equality could hide a changed value. The comparison reads current
fields directly without copying them.

Use full nonzero lowercase Git IDs of the same length (40 or 64 hex digits), a nonblank command,
a nonnegative integer count and an integer exit code.

A failed run or a run with zero tests can still be fresh. This helper only
compares supplied data. It cannot authenticate a run, execute a command,
write a file or authorize a write, release or merge.
