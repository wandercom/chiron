# Commit allowed paths

Run the helper from the root of the coder's checkout after the coder stops.
Use a trusted copy of the script outside that checkout. The caller needs Git
write access. Keep Git metadata, configuration, filters and hooks under trusted
control and use a checkout with no other writers.

```sh
python3 -I /tools/harness/commit_allowed_paths.py -m "Update parser" -- src/parser.py tests/test_parser.py
```

Supply a message with `-m` or `--message`, then a mandatory `--` and at least
one exact repository-relative file name. Use `-h` or `--help` to print usage
and exit 0. Missing arguments, a missing separator or a path before the
separator produce a usage error on stderr and exit 2 before Git runs. Names
after the separator are literal, even if they start with a dash. A directory
or wildcard does not authorize its children or matches. Unchanged entries
are fine.

The helper checks staged, unstaged and non-ignored untracked changes across
the checkout before staging anything. It reports offending paths and refuses
the entire commit for extra files, deletions, moves, type changes, conflicts
or changed symlinks. Ignored untracked files stay outside the commit.

Path refusals exit 1. The diagnostic lists each name once on stderr. Deleting
only `File.md` prints `refused path 'File.md'`. Renaming `README.md` to `Readme.md`
prints `refused paths 'README.md', 'Readme.md'` even when both names are
listed. A move present at the initial check prevents staging.

The helper asks Git to detect renames even when `status.renames` is off.
It combines both names from each Git rename record with any case changes
on disk and other refused paths. For example, if you stage a rename from
`README.md` to `Readme.md` and then move it to `readme.MD` on disk, the
diagnostic includes all three spellings. If Git reports a deletion and a
separate, unrelated addition, the deletion alone blocks the commit even
when both are listed.

On a case-insensitive filesystem, Git status can miss an unstaged case-only
move. Before and after staging, the helper compares exact index paths with
names on disk. Only when `core.precomposeunicode=true` does it use Unicode
NFC to accept an unchanged accent stored in decomposed form. It also applies
NFC after case folding in that mode, so a move from `Ϊ́.md` to `ΐ.md` reports
both names when they resolve to the same file. A change in capitalization
still fails, even in a parent directory. If Git also reports the destination
as an untracked name in composed form, the diagnostic uses the spelling on
disk once. The allowlist still requires exact names.

If the old name still resolves, the helper looks for a disk name with the
same Unicode case fold and file identity. It reports that spelling even
when an ignore rule such as `*.md` matches it. For example, moving `File.md`
to `file.md` reports both names. A hard link named `fıle.md` (with a dotless
`ı`) is a separate path. If Git reports it as untracked and it is unlisted,
the diagnostic includes it as an extra file. An ignored or unchanged tracked
link stays out of the diagnostic.

If the old name no longer resolves, Git can report a deletion while hiding
the new spelling under `core.ignorecase=true`. The helper checks possible
replacements with `git check-ignore --no-index` using the checkout's own
ignore rules. Only non-ignored matches appear alongside the deleted name.

The helper refuses any repeated path in a single status report, even when
listed. If you stage a deletion and recreate the file, it reports that name
once and leaves the deletion and replacement intact. If you recreate the
source of a staged rename, it still reports both ends of the rename. The
same applies when Git detects a move from a staged addition to a destination
marked with `git add --intent-to-add`.

Before and after staging, changed files must be regular files on disk and
in the Git index if already tracked. With `core.symlinks=false`, Git can
store a symlink as a regular file on disk. The helper still refuses the
changed path and names it on stderr if its index mode is `120000`.

Before and after staging, the helper walks directories without following
symlinks or entering Git metadata. This scan stops the check before Git
status if it finds non-ignored special files such as named pipes, sockets
and devices that Git status can omit.
The name `.git` alone does not exempt an entry. The helper skips a
directory or regular file only when `git rev-parse --resolve-git-dir`
recognizes it as Git metadata. A non-ignored `box/.git` that is a pipe,
link, ordinary file or invalid repository directory causes exit 1 with
`refused path 'box/.git'` on stderr. The initial scan stops before staging.
Ignored directories that fail this metadata check are still traversed.
With `core.ignorecase=true`, the same checks apply to every capitalization
of `.git`. Diagnostics preserve the spelling on disk, such as
`refused path 'box/.GIT'`.

Every record in Git's status, index and ignored-path listings must end in a
NUL byte. An empty listing is valid. A missing final NUL stops the run with
exit 1 and `cannot verify truncated Git status`, `cannot verify truncated Git index`
or `cannot verify truncated Git ignored paths` on stderr. A rename record
without its source fails with `cannot verify malformed Git rename`. If the
second check fails, staged changes remain.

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
