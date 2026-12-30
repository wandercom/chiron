# Test a change against the current base

Run this from a checkout that already contains both commits. The checker uses
local refs, so confirm that the base reflects the latest main before relying
on the result. Repeat the check if either commit moves.

```sh
python3 harness/integrated_check.py . main topic -- python3 -m unittest discover
```

Arguments are the local repository, base, head and command with its arguments.
The checker resolves both commits, makes a temporary clone without hard links,
removes its remote, and merges head into the detached base without committing.
It records the index tree before running the command in the clone. Uncommitted
files stay behind. The checker never pushes and removes its temporary directory
on exit. Use trusted commands and code only. A clone is no sandbox.

Standard error carries diagnostics, including Git's conflict messages, and
command output. Standard output contains
one JSON object with base and head commit IDs, merged_tree, command, count,
exit_code and status. Missing results are null. The checker resolves base
first, then head. If resolution fails, only IDs already resolved appear as
strings. The command does not run. exit_code reports the command outcome
with the unittest exception below.
The checker itself uses these codes.

| Code | Status | Meaning |
| --- | --- | --- |
| 0 | passed | Command exited zero with a positive count |
| 1 | failed | Command exited nonzero, except for exit 5 with a zero count |
| 2 | conflict | Git left unresolved entries and the command never ran |
| 3 | zero_tests | Summary reported zero executed tests and the command exited 0 or 5 |
| 4 | unknown_count | Command succeeded without a recognized count |
| 5 | error | Setup, merge infrastructure or command launch failed |

Use one plain-text unittest or pytest summary. The last recognized summary
wins. Skips and deselections do not count. A unittest method with one or
more completed or failed subtests counts once, even if another subtest skips.
A method that fails or raises an error after a skipped subtest also counts
once. A method containing only skipped subtests counts zero. Fixture skips do not
subtract from the number of executed methods. If a broken class fixture
prevents any method from running, the checker reports failed with count 0
and exit_code 1. Python 3.12 can exit 5 in this case. When unittest reports
zero tests and FAILED with errors, the checker normalizes that 5 to 1 and
includes raw_exit_code 5 to preserve the process result. Otherwise exit 5
with a zero count means no tests were collected.

Even verbose unittest output can omit successful subtests. The checker
prepends a temporary directory to the command's PYTHONPATH. Its sitecustomize
module observes standard unittest.TextTestResult callbacks and writes counts
outside the clone. It forwards the callbacks to the original implementation.
The checker sets PYTHONDONTWRITEBYTECODE=1 for the command to keep Python
from writing bytecode caches outside the temporary directory.
This can shadow an existing sitecustomize module. Use one runner per command.

If Python ignores the observer (for example with -I or -S), the checker
falls back to text. Keep default or verbose progress output for this case.
The fallback groups verbose subtest skips and named ERROR or FAIL reports
by enclosing method. A method with both counts once. Progress markers for
successful methods also give a lower bound. Avoid
logging lines that look like progress markers. Text alone cannot reliably
distinguish a passing subtest beside a skip from a fully skipped method.
For exact counts in that situation, use a wrapper that reports executed
methods explicitly.

For pytest, a warning-only summary with
exit 5 means no tests were collected. An error-only summary with a failing
exit remains a failure with a null count because collection errors do not
establish how many tests ran. For another runner, wrap it to
print a final line such as `12 passed` with the actual count and preserve
its exit code. The checker trusts the reported numbers.
