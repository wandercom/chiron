# Commit allowed paths

Run the helper from the root of the coder's checkout after the coder stops.
Use a trusted copy of the script outside that checkout. The caller needs Git
write access. Keep Git metadata, configuration, filters and hooks under trusted
control and use a checkout with no other writers.

```sh
python3 -I /tools/harness/commit_allowed_paths.py -m "Update parser" -- src/parser.py tests/test_parser.py
```

Supply a message with `-m` or `--message`, then a mandatory `--` and at least
one exact repository-relative file name. Missing arguments, a missing separator
or a path before the separator produce a usage error on stderr and exit 2
before Git runs. Names after the separator are literal, even if they start
with a dash. A directory or wildcard
does not authorize its children or matches. Unchanged entries are fine.

The helper checks staged, unstaged and non-ignored untracked changes across
the checkout before staging anything. It reports offending paths and refuses
the entire commit for extra files, deletions, moves, type changes, conflicts
or changed symlinks. Git represents moves as a deletion and an addition when
rename detection is off. Ignored untracked files stay outside the commit.

Git status can hide a case-only move on a case-insensitive filesystem.
Before and after staging, the helper compares exact index paths with names
on disk. Renaming `README.md` to `Readme.md` produces
`refused paths 'README.md', 'Readme.md'` on stderr and exits 1 even when
both names are listed. A move present at the initial check prevents staging.
With `core.precomposeunicode=true`, the comparison uses Unicode NFC so an
unchanged accent stored in decomposed form on disk is accepted. A change
in capitalization still fails, even in a parent directory. The diagnostic
uses the original index and disk spellings.

If both spellings resolve to the same file, the helper reports both even
when an ignore rule such as `*.md` matches the new spelling. An unrelated
ignored hard link or a hard link tracked under its own name stays out of
this diagnostic.

On a case-sensitive disk, the old name may no longer resolve. With
`core.ignorecase=true`, Git can report a deletion while hiding the new
spelling. In that case the helper checks Git's non-ignored additions for
a case-only match. An ignored file with a similar name stays out of the
diagnostic.

If you stage a deletion and recreate the same file, Git can report both a
deletion and an untracked file at that path. The helper refuses any repeated
path in a single status report, even when listed. It names the path on stderr,
exits 1 and leaves the staged deletion and replacement intact.

Before and after staging, changed files must be regular files on disk and
in the Git index if already tracked. With `core.symlinks=false`, Git can
store a symlink as a regular file on disk. The helper still refuses the
changed path and names it on stderr if its index mode is `120000`.

Before and after staging, the helper walks directories without following
symlinks or entering Git metadata. It refuses non-ignored special files
such as named pipes, sockets and devices that Git status can omit.
The name `.git` alone does not exempt an entry. The helper skips a
directory or regular file only when `git rev-parse --resolve-git-dir`
recognizes it as Git metadata. A non-ignored `box/.git` that is a pipe,
link, ordinary file or invalid repository directory causes exit 1 with
`refused path 'box/.git'` on stderr. The initial scan stops before staging.
Ignored directories that fail this metadata check are still traversed.
With `core.ignorecase=true`, the same checks apply to every capitalization
of `.git`. Diagnostics preserve the spelling on disk, such as
`refused path 'box/.GIT'`.

Every record in Git's status and index listings must end in a NUL byte.
An empty listing is valid. A missing final NUL stops the run with exit 1
and `cannot verify truncated Git status` or `cannot verify truncated Git index`
on stderr. If detected during the second check, staged changes remain.

All directories, including ignored ones, must be readable. A scan error
names the inaccessible path, and any Git status diagnostic stops the run
even if Git exits zero. When `GIT_TRACE` sends traces to stderr (`1`, `2`,
`true` or `yes`), the helper omits that trace only for `git status`.
Other Git commands keep the caller's tracing, including the commit. The helper
passes `yes` as `1` for Git versions that reject `yes`. An absolute trace file
path still records all commands, including status.

Use a full checkout. For entries marked `assume-unchanged` or `skip-worktree`,
the helper requires a regular file with no symlink in its path and compares
its executable bit and Git content hash with the index. It refuses any
mismatch even for listed paths, without clearing the flags. This also rejects
files intentionally absent from a sparse checkout.

For allowed files the **whole working copy** wins over partial staging.
The helper stages those files, checks again and runs one local
`git commit --only` with normal hooks. It never amends or pushes.
On success Git prints the commit summary to stdout and the helper exits 0.
A clean tree reports `nothing to commit` on stderr and exits 1.
Validation, filesystem, Git and hook failures also report on stderr and exit 1.
If staging has already run, for example when a hook rejects the commit,
inspect `git status` and `git diff --cached` before retrying.
