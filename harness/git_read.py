#!/usr/bin/env python3
"""Git reads for a coordinator seat via git_read.py -C PATH SUBCOMMAND [ARGS...].

A literal command prefix lets the seat read checkouts whose paths vary by run.
Only listed options pass before the first --. After it, diff prefixes dash-leading
paths with ./ except for stdin (-). Other commands receive operands unchanged.

Git 2.45+ is required for --no-lazy-fetch. We disable hooks, fsmonitor, external
diff, textconv and optional locks. Older Git may still refresh index timestamps
when diff ignores --no-optional-locks. Status and diff report submodule commit
changes but omit changes inside submodule worktrees.

The caller's environment remains in effect. Configured clean or process filters
can run on changed files during status, worktree diff or ls-files -m. The wrapper
does not restrict which files diff --no-index can read.
"""
from __future__ import annotations

import re
import subprocess
import sys


def _options(spellings: str) -> re.Pattern[str]:
    """Compile the table's NUM and TEXT suffixes. All other characters are literal."""
    patterns = [
        re.escape(word).replace("NUM", "[0-9]+").replace("TEXT", "(?s:.+)")
        for word in spellings.split()
    ]
    return re.compile("|".join(patterns))


_DIFF = """
-p -u --patch -s --no-patch --raw --stat --stat=TEXT --numstat --shortstat --compact-summary
--summary --name-only --name-status --check -z --full-index --binary --abbrev --abbrev=NUM
--no-abbrev -UNUM --unified=NUM -M -MTEXT --find-renames --find-renames=TEXT -C -CTEXT
--find-copies --find-copies=TEXT --no-renames -R -a --text -w --ignore-all-space -b
--ignore-space-change --ignore-space-at-eol --ignore-blank-lines -W --function-context --minimal
--patience --histogram --diff-algorithm=TEXT --diff-filter=TEXT -STEXT -GTEXT --pickaxe-regex
--pickaxe-all --word-diff --word-diff=TEXT --color --color=TEXT --no-color --no-prefix
--exit-code --no-ext-diff --no-textconv
"""
_HISTORY = _options(_DIFF + """
-NUM -nNUM -n --max-count=NUM --skip=NUM --oneline --format=TEXT --pretty --pretty=TEXT
--abbrev-commit --no-abbrev-commit --graph --decorate --decorate=TEXT --no-decorate --all
--branches --branches=TEXT --tags --tags=TEXT --remotes --remotes=TEXT --not --since=TEXT
--after=TEXT --until=TEXT --before=TEXT --date=TEXT --author=TEXT --committer=TEXT --grep=TEXT
-i -E -F --merges --no-merges --first-parent --reverse --follow --topo-order --date-order
--author-date-order --left-right --cherry-pick --cherry-mark --ancestry-path --boundary
--parents --children --full-history --simplify-by-decoration --no-walk --root --no-notes -c --cc
-m -g --walk-reflogs -LTEXT
""")
READS = {
    "diff": _options(_DIFF + " --quiet --cached --staged --merge-base --no-index"),
    "log": _HISTORY,
    "show": _HISTORY,
    "status": _options("""
-s --short -b --branch -sb --porcelain --porcelain=TEXT --long -z --ignored --ignored=TEXT -u
-uno -unormal -uall --untracked-files --untracked-files=TEXT --show-stash --ahead-behind
--no-ahead-behind --renames --no-renames
"""),
    "rev-parse": _options("""
--verify -q --quiet --short --short=NUM --abbrev-ref --abbrev-ref=TEXT --symbolic
--symbolic-full-name --show-toplevel --show-prefix --show-cdup --git-dir --absolute-git-dir
--git-common-dir --is-inside-work-tree --is-inside-git-dir --is-bare-repository
--is-shallow-repository --show-object-format --path-format=TEXT --all --branches --tags
--remotes
"""),
    "merge-base": _options("""
-a --all --is-ancestor --octopus --independent --fork-point
"""),
    "branch": _options("""
--list -a --all -r --remotes -v -vv --verbose --contains=TEXT --no-contains=TEXT --merged=TEXT
--no-merged=TEXT --points-at=TEXT --sort=TEXT --format=TEXT --color --color=TEXT --no-color
--no-column --ignore-case --omit-empty --abbrev=NUM --no-abbrev
"""),
    "ls-files": _options("""
-z -t -v -c --cached -d --deleted -m --modified -o --others -i --ignored -s --stage -u
--unmerged --exclude-standard --exclude=TEXT --directory --no-empty-directory --full-name
--error-unmatch --abbrev --abbrev=NUM --deduplicate --eol --format=TEXT --with-tree=TEXT
"""),
}

# Run standalone from any folder. host_git also drops global config used by Git LFS.
_SETTINGS = (
    "core.fsmonitor=false",
    "core.hooksPath=/dev/null",
    "diff.external=",
    "log.showSignature=false",
    "status.submoduleSummary=false",
    "gpg.program=/dev/null",
    "gpg.openpgp.program=/dev/null",
    "gpg.x509.program=/dev/null",
    "gpg.ssh.program=/dev/null",
    "log.diffMerges=separate",
)
SAFE = [arg for setting in _SETTINGS for arg in ("-c", setting)]
SAFE.extend(["--no-pager", "--no-lazy-fetch", "--no-optional-locks"])


def command(argv: list[str]) -> list[str]:
    """Return the complete Git invocation or raise ValueError before launching anything."""
    if len(argv) < 3 or argv[0] != "-C":
        raise ValueError("usage: git_read.py -C PATH SUBCOMMAND [ARGS...]")
    path, subcommand = argv[1:3]
    if subcommand not in READS:
        raise ValueError(f"{subcommand!r} is not one of: {', '.join(sorted(READS))}")

    built = ["git", *SAFE, "-C", path, subcommand]
    if subcommand in {"diff", "log", "show"}:
        built.extend(["--no-ext-diff", "--no-textconv", "--submodule=short"])
    if subcommand in {"diff", "status"}:
        built.append("--ignore-submodules=dirty")

    operands = False
    listing = False
    args = iter(argv[3:])
    for arg in args:
        if operands:
            # Git can switch to no-index mode even without an explicit --no-index.
            if subcommand == "diff" and arg.startswith("-") and arg != "-":
                arg = "./" + arg
        elif arg == "--":
            operands = True
        elif arg.startswith("-") and arg != "-":
            if not READS[subcommand].fullmatch(arg):
                raise ValueError(f"option {arg!r} is not allowed for {subcommand}")
            if arg == "--list":
                listing = True
            elif arg == "-n":
                count = next(args, None)
                if count is None:
                    raise ValueError("-n requires a decimal count")
                if not re.fullmatch("[0-9]+", count):
                    raise ValueError(f"-n requires a decimal count, got {count!r}")
                built.append(arg)
                arg = count
        built.append(arg)
    if subcommand == "branch" and not listing:
        raise ValueError("branch requires --list before --")
    return built


def main(argv: list[str]) -> int:
    try:
        built = command(argv)
    except ValueError as error:
        print(f"git_read.py: {error}", file=sys.stderr)
        return 64
    return subprocess.run(built).returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
