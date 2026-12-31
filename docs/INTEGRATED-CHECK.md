# Test a change against the current base

Run this from a checkout that already contains both commits. The checker uses
local refs, so confirm that the base reflects the latest main before relying
on the result. Repeat the check if either commit moves.

```sh
python3 harness/integrated_check.py . main topic -- python3 -m unittest discover
```

Pass the local repository, base and head, then `--` and the command with its
arguments. Use `-h` or `--help` for usage. The checker runs the command directly
without a shell. To run a shell script, supply the shell as the command.
The checker resolves both commits, makes a temporary clone without hard links,
removes its remote, and merges head into the detached base without committing.
It records the index tree before running the command in the clone. Uncommitted
files stay behind. The checker never pushes and removes its temporary directory
on exit. Use trusted commands and code only. A clone is no sandbox.

The checker restricts its own Git operations to local file transport and
ignores global and system Git configuration. The command inherits the caller's
Git identity, configuration and transport policy. The checker removes Git
environment overrides for the repository, work tree, common directory, index
and object directories so Git operates in the clone.

## Output and exit codes

Standard error carries Git diagnostics and the command's combined output.
For a valid invocation, standard output contains one JSON object with the
commit IDs `base` and `head`, the tree ID `merged_tree`, the argument list
`command`, the execution `count`, the command's `exit_code` and the checker's
`status`. Missing results are null. The checker resolves base first, then
head. If resolution fails, only IDs already resolved appear as strings.

A missing repository or a loop in its symlinks is a setup error. An
unresolved merge is a conflict even when the file names contain characters
outside the current locale. Neither case runs the command. A launch error
retains the tree ID because the merge completed.

| Code | Status | Meaning |
| --- | --- | --- |
| 0 | passed | Command exited zero with a positive count |
| 1 | failed | Command exited nonzero, except for exit 5 with a zero count |
| 2 | conflict | Git left unresolved entries and the command never ran |
| 3 | zero_tests | Summary reported zero executed tests and the command exited 0 or 5 |
| 4 | unknown_count | Command succeeded without a recognized count |
| 5 | error | Setup, merge infrastructure or command launch failed |

Missing arguments produce a usage message on standard error and exit 2
without a JSON report.

## How the checker counts tests

Use one plain-text unittest or pytest summary. The last recognized summary
wins. Counts must contain 1 to 18 ASCII digits. A timing field must give
seconds such as `0.02s`. Pytest can append a clock duration such as
`(0:01:05)`. A unittest summary requires the timed `Ran` line followed by
`OK`, `FAILED` or `NO TESTS RAN`, with any standard result details.
A log line such as `1 passed in 1st round` supplies no count.

Skips and deselections do not count. Unittest counts apply to each invocation
of a method. Selecting the same method twice counts two executions if both
finish successfully and zero if both skip. One or more completed or failed
subtests count once for the enclosing invocation, even if another subtest
skips. A method that fails or raises an error after a skipped subtest also
counts once. A method containing only skipped subtests counts zero.
Fixture skips do not subtract from the number of executed methods.

If a broken class fixture prevents any method from running, the checker
reports `failed` with count 0 and `exit_code` 1. Python 3.12 can exit 5 in
this case. When unittest reports zero tests and `FAILED` with errors, the
checker normalizes that 5 to 1 and includes `raw_exit_code` 5 to preserve
the process result. Otherwise exit 5 with a zero count means no tests
were collected.

Even verbose unittest output can omit successful subtests. The checker
prepends a temporary `observer` directory to the command's `PYTHONPATH`.
Its `sitecustomize.py` forwards standard `unittest.TextTestResult` callbacks
and writes a `counts` file when the run includes skips. Both files live
beside the clone in the checker's temporary directory. The command receives
`PYTHONDONTWRITEBYTECODE=1` to prevent Python bytecode caches.
The observer can shadow an existing `sitecustomize` module. Use one runner
per command.

If Python ignores the observer (for example with `-I` or `-S`), the checker
falls back to text. Keep default or verbose progress output for this case.
With `-v`, adjacent errors from repeated selections count separately.
Multiple failures within a group of subtests count once. A method's
docstring may start with `skipped` or contain `... ok` and a Unicode line
separator. It remains part of the description. A row of dots inside a
multiline subtest label supplies no progress markers. Only named class
or module setup and teardown skips count as fixture skips.

The checker reads dot progress separately from verbose output. A dot row
must account for the reported skips. If verbose output implies more methods
or skips than unittest reports, the checker falls back to the number run
minus the number skipped, with a minimum of zero.

Avoid logging lines that look like progress markers. Text alone can omit
a passing subtest beside a skip. Multiple errors during cleanup can also
look like repeated selections. For exact counts in those situations, use
the observer or a wrapper that reports executed methods explicitly.

For pytest, `20 passed, 7 subtests passed` counts 20 executed tests.
Subtest totals never increase the count. A warning-only summary with
exit 5 means no tests were collected. An error-only summary with a failing
exit remains a failure with a null count because collection errors do not
establish how many tests ran. For example, a final `1 error in 0.03s`
supersedes an earlier `91 passed` printed during import.

For another runner, wrap it to print a final line such as `12 passed` with
the actual count and preserve its exit code. The checker trusts the
reported numbers.
