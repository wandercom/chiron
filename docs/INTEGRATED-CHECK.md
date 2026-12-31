# Test a change against the current base

Run this with Python 3.12 or later from a checkout that already contains
both commits. The checker uses local refs, so confirm that the base reflects
the latest main before relying on the result. Repeat the check if either
commit moves.

```sh
python3 harness/integrated_check.py . main topic -- python3 -m unittest discover
python3 harness/integrated_check.py . main topic -- python3 -m pytest -vv -s -rx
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
| 3 | zero_tests | Zero tests executed and the command exited 0 or 5 |
| 4 | unknown_count | Command succeeded without a recognized count |
| 5 | error | Setup, merge infrastructure or command launch failed, or the checker received SIGTERM |

Missing arguments produce a usage message on standard error and exit 2
without a JSON report.

If the checker receives `SIGTERM` while waiting for the command, it stops
and reaps its direct child and removes its own temporary directory. It names
the signal on standard error and reports `error` with the resolved IDs,
`count` and `exit_code` null, and checker exit 5. A forced kill such as
`SIGKILL` prevents cleanup.

## How the checker counts tests

Use one plain-text unittest or pytest summary. The last recognized summary
wins, except that direct pytest collection counts zero. Counts must contain
1 to 18 ASCII digits. A timing field must give seconds such as `0.02s`.
Pytest can append a clock duration such as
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

### Temporary observations

Even verbose output can omit individual results. The checker prepends
`observer` to the command's `PYTHONPATH` and sets `PYTHONDONTWRITEBYTECODE=1`.
The directory sits beside the clone and contains `sitecustomize.py`,
`_integrated_pytest.py` and, when needed, a `counts` file. The observer
can shadow an existing `sitecustomize` module. Use one runner per command.

For unittest, `sitecustomize.py` supplies a default result class for
`unittest.TextTestRunner`. A custom reporter keeps its callbacks and state
even if it subclasses `TextTestRunner.resultclass` and delegates to
`super().stopTest(test)`. Only the default result class records counts,
and only for runs with skips and a matched start and finish for every
invocation. The checker uses the count only when the run and skip totals
match the summary.

For `pytest`, `py.test` and `python -m pytest` (including `python -mpytest`
and `python -Bm pytest`), the startup hook registers a temporary reporting
plugin through the child process's `PYTEST_PLUGINS`. The plugin restores
the previous value when imported. It tracks entry into the call phase and
groups subtests by worker and node ID until the parent finishes. For subtests
or expected failures, it records the execution count and summary totals.
The checker uses the count only when the totals match. For collection alone
the plugin records `pytest collectonly` instead. Neither observer writes
names, labels or traceback text to `counts`.

### Unittest progress

With a custom reporter or a Python option such as `-I` or `-S` that bypasses
the observer, keep default or verbose progress output. The checker reads
the final dot row only when it accounts for all skips and there are no
verbose records. In compact mode, traceback headings identify failed
methods even with generated names such as `test_total(x)` or `test_total (x)`.
Several failed parts of the same method form one group. A separate method
error with that name can add another execution in either order, up to the
reported `Ran` total.

With `-v`, the checker groups indented subtests under their method, including
generated names with spaces. Docstrings can contain brackets, `skipped`,
`... ok` and Unicode line separators. A quoted skip, `Ran` summary, retry,
indented annotation or dot row inside a multiline subtest label stays part
of that label.
A selected instance method such as
`setUpModule (example.Case.setUpModule)` counts as a method. A fixture such
as `setUpModule (example)` names only its owner.

The `Ran` total distinguishes repeated selections from a repeated heading
for an enclosing error after a subtest. Two failures in one invocation
count once. A separate selection of the same method that raises an error
adds another execution. If the headings or skip records contradict the
summary, the checker falls back to the number run minus the number skipped,
with a minimum of zero.

Avoid logging lines that look like progress markers. Text alone can omit
a passing subtest beside a skip. Python 3.9 also omits fixture names and
some subtest outcomes even with `-v`. Multiple errors during cleanup can
look like repeated selections. Compact output can also hide whether an
outer error followed a failed part in the same invocation. Use the observer,
verbose progress or a wrapper with an explicit count in those situations.

### Pytest progress

For pytest, `20 passed, 7 subtests passed` counts 20 executed tests.
Pytest 9 can include failed and skipped subtests in its ordinary totals.
Two `SUBSKIPPED` rows followed by a `PASSED` or non-strict `XPASS` parent
count zero. Two `SUBFAILED` rows and their parent count once. A failure
expected during setup or teardown adds no execution. A call that completed
before teardown still counts. The observer counts an expected failure that
ran even if its reason starts with `[NOTRUN]`. A test blocked by
`xfail(run=False)` counts zero.

If the observer is unavailable, use `-vv -s -rx` to expose individual
results and expected-failure reasons. The text reader groups parts on each
worker until the parent reports its result. It handles `PASSED` inside a
node ID or subtest label, uncaptured output between an ID and its outcome,
and multiline messages or parameters containing `OK` or `91 passed`.
Short reports identify `XFAIL at setup` and `XFAIL at teardown` even when a
wrapper omits the section heading. The text reader treats
an explicit `[NOTRUN]` prefix as a test that never started, even if the
prefix appears only in the short summary. A caller-supplied reason with
that prefix looks identical in plain text.

With hidden or inconsistent progress, the text reader falls back to the
summary totals. A passing parent can then hide skipped parts, and a bare
`xfailed` total cannot distinguish a test that ran from one that never
started. Use a wrapper with an explicit count in those cases.

Collection alone executes zero tests. A final `1 test collected in 0.03s`
supersedes a count printed during import. When `-qq` hides that summary,
the observer reads pytest's effective collection setting, including
`PYTEST_ADDOPTS` and `addopts` in `pytest.ini`. Direct command-line flags
`--collect-only`, `--collectonly` and `--co` also work without the observer.
For a direct pytest command without an observation, a final per-file listing
such as `tests/test_items.py: 3` also identifies quiet collection.
Passing `-m pytest --co` as data after a Python script or `-c` does not
put that wrapper in collection mode.

A warning-only summary with exit 5 means no tests were collected. An
error-only summary with a failing exit remains a failure with a null count
because collection errors do not establish how many tests ran. For example,
a final `1 error in 0.03s` supersedes an earlier `91 passed` printed during
import.

For another runner, wrap it to print a final line such as `12 passed` with
the actual count and preserve its exit code. The checker trusts the
reported numbers.
