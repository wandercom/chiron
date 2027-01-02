"""The option grammar of git_read.py, generated from the contract's table (revision 1e76a7faa959).

ALLOWED below is that table, copied by hand: it is the independent source of every expectation, and
must change only when the contract does. Nothing here is read from the program. Refusal tests
collect every spelling that got through, so one failure shows the whole hole.
"""

import itertools
import os
import shlex
import string
import subprocess
import sys
from pathlib import Path

import pytest

from harness import git_read

SHARED = """
-p -u --patch -s --no-patch --raw --stat --stat=TEXT --numstat --shortstat --compact-summary
--summary --name-only --name-status --check -z --full-index --binary --abbrev --abbrev=NUM
--no-abbrev -UNUM --unified=NUM -M -MTEXT --find-renames --find-renames=TEXT -C -CTEXT --find-copies
--find-copies=TEXT --no-renames -R -a --text -w --ignore-all-space -b --ignore-space-change
--ignore-space-at-eol --ignore-blank-lines -W --function-context --minimal --patience --histogram
--diff-algorithm=TEXT --diff-filter=TEXT -STEXT -GTEXT --pickaxe-regex --pickaxe-all --word-diff
--word-diff=TEXT --color --color=TEXT --no-color --no-prefix --exit-code --no-ext-diff --no-textconv
"""
HISTORY = SHARED + """
-NUM -nNUM "-n NUM" --max-count=NUM --skip=NUM --oneline --format=TEXT --pretty --pretty=TEXT
--abbrev-commit --no-abbrev-commit --graph --decorate --decorate=TEXT --no-decorate --all --branches
--branches=TEXT --tags --tags=TEXT --remotes --remotes=TEXT --not --since=TEXT --after=TEXT
--until=TEXT --before=TEXT --date=TEXT --author=TEXT --committer=TEXT --grep=TEXT -i -E -F --merges
--no-merges --first-parent --reverse --follow --topo-order --date-order --author-date-order
--left-right --cherry-pick --cherry-mark --ancestry-path --boundary --parents --children
--full-history --simplify-by-decoration --no-walk --root --no-notes -c --cc -m -g --walk-reflogs
-LTEXT
"""
ALLOWED = {name: shlex.split(table) for name, table in {
    "diff": SHARED + "--quiet --cached --staged --merge-base --no-index",
    "log": HISTORY,
    "show": HISTORY,
    "status": """
        -s --short -b --branch -sb --porcelain --porcelain=TEXT --long -z --ignored --ignored=TEXT
        -u -uno -unormal -uall --untracked-files --untracked-files=TEXT --show-stash --ahead-behind
        --no-ahead-behind --renames --no-renames""",
    "rev-parse": """
        --verify -q --quiet --short --short=NUM --abbrev-ref --abbrev-ref=TEXT --symbolic
        --symbolic-full-name --show-toplevel --show-prefix --show-cdup --git-dir --absolute-git-dir
        --git-common-dir --is-inside-work-tree --is-inside-git-dir --is-bare-repository
        --is-shallow-repository --show-object-format --path-format=TEXT --all --branches --tags
        --remotes""",
    "merge-base": "-a --all --is-ancestor --octopus --independent --fork-point",
    "branch": """
        --list -a --all -r --remotes -v -vv --verbose --contains=TEXT --no-contains=TEXT
        --merged=TEXT --no-merged=TEXT --points-at=TEXT --sort=TEXT --format=TEXT --color
        --color=TEXT --no-color --no-column --ignore-case --omit-empty --abbrev=NUM --no-abbrev""",
    "ls-files": """
        -z -t -v -c --cached -d --deleted -m --modified -o --others -i --ignored -s --stage -u
        --unmerged --exclude-standard --exclude=TEXT --directory --no-empty-directory --full-name
        --error-unmatch --abbrev --abbrev=NUM --deduplicate --eol --format=TEXT --with-tree=TEXT""",
}.items()}
SUBCOMMANDS = list(ALLOWED)

# From Git's manual: options that write, run a program, move the separator, read further input or
# change what the command does. A name that the table allows for a subcommand is skipped there.
DANGEROUS = """
--output --ext-diff --textconv --submodule --ignore-submodules --line-prefix --src-prefix
--dst-prefix --output-indicator-new --relative --ws-error-highlight --color-moved
--inter-hunk-context --ignore-matching-lines --find-object --skip-to --rotate-to --anchored --stdin
--show-signature --remerge-diff --diff-merges --notes --show-notes --glob --exclude --reflog
--bisect --encoding --use-mailmap --verbose --column --pathspec-from-file --pathspec-file-nul
--parseopt --sq-quote --sq --default --prefix --resolve-git-dir --git-path --disambiguate --flags
--revs-only --keep-dashdash --stuck-long --stop-at-non-option --local-env-vars --end-of-options
--delete --move --copy --force --set-upstream-to --set-upstream --unset-upstream --edit-description
--track --create-reflog --recurse-submodules --no-list --show-current --exclude-from
--exclude-per-directory --killed --resolve-undo --sparse --debug --help --help-all
--git-completion-helper --exec-path --work-tree --git-dir --config-env --paginate --upload-pack
""".split()

NUMBERS = ["0", "3", "0012"]
TEXTS = ["x", "a b", "=", "--output=report", "é", "x\ny"]
# Each is something int(), str.isdigit() or a "$" in a pattern would let through, or plain junk.
NOT_NUMBERS = ["", "x", "-1", "+1", "1x", " 1", "1 ", "1.5", "1_0", "0x3", "3\n",
               "\u0663", "\u00b2"]
# After the separator: the three names of the contract, other dash names, and ordinary operands.
AFTER = ["--output", "--output=report", "--ext-diff", "--textconv", "--output-notes.txt", "--list",
         "--", "---", "-n", "-x", "-", "", "a", "./-b", ":(top)c"]
GLOBAL_SETTINGS = [
    "core.fsmonitor=false", "core.hooksPath=/dev/null", "diff.external=", "log.showSignature=false",
    "status.submoduleSummary=false", "gpg.program=/dev/null", "gpg.openpgp.program=/dev/null",
    "gpg.x509.program=/dev/null", "gpg.ssh.program=/dev/null", "log.diffMerges=separate"]
GLOBAL_FLAGS = ["--no-pager", "--no-lazy-fetch", "--no-optional-locks"]
DIFF_FIXED = ["--no-ext-diff", "--no-textconv", "--submodule=short"]
FIXED = {"diff": [*DIFF_FIXED, "--ignore-submodules=dirty"], "log": DIFF_FIXED, "show": DIFF_FIXED,
         "status": ["--ignore-submodules=dirty"]}

every_subcommand = pytest.mark.parametrize("sub", SUBCOMMANDS)


def is_allowed(sub, arg):
    """Whether one argument, on its own, is a spelling in the contract's table."""
    for spelling in ALLOWED[sub]:
        if spelling.endswith("TEXT"):
            stem = spelling.removesuffix("TEXT")
            if arg.startswith(stem) and len(arg) > len(stem):
                return True
        elif spelling.endswith("NUM") and " " not in spelling:
            stem = spelling.removesuffix("NUM")
            value = arg.removeprefix(stem)
            if arg.startswith(stem) and value and set(value) <= set(string.digits):
                return True
        elif arg == spelling:
            return True
    return False


def examples(sub):
    """Every allowed spelling as the arguments a caller would pass."""
    for spelling in ALLOWED[sub]:
        if spelling == "-n NUM":
            yield from (["-n", number] for number in NUMBERS)
        elif spelling.endswith("NUM"):
            yield from ([spelling.removesuffix("NUM") + number] for number in NUMBERS)
        elif spelling.endswith("TEXT"):
            yield from ([spelling.removesuffix("TEXT") + text] for text in TEXTS)
        else:
            yield [spelling]


def names(spellings):
    """The long option names among some spellings, without values."""
    return {s.split("=")[0] for s in spellings if s.startswith("--")}


def placed(sub, args):
    """The arguments before, between and after operands, alone and beside allowed options."""
    base = ["--list"] if sub == "branch" else []  # so that a refusal is never for want of --list
    other = [*base, "--no-index"] if sub == "diff" else [*base, *next(examples(sub))]
    yield [*base, *args, "a", "b"]
    yield [*base, "a", *args, "b"]
    yield [*base, "a", "b", *args]
    yield [*base, "a", *args, "--", "b"]
    yield [*other, "a", *args, "-", "--", "b"]


def build(sub, args):
    return git_read.command(["-C", "/repo", sub, *args])


def accepted(sub, args):
    try:
        build(sub, args)
    except ValueError:
        return False
    return True


def let_through(sub, candidates):
    """The candidates, none of them in the table, that the program accepts somewhere."""
    wrong = {c for c in candidates if c not in ("-", "--") and not is_allowed(sub, c)}
    assert wrong, "the generator produced nothing to refuse"
    return sorted(c for c in wrong if any(accepted(sub, args) for args in placed(sub, [c])))


def caller_part(sub, built):
    """What follows the subcommand and the fixed options."""
    return built[built.index("-C") + 3 + len(FIXED.get(sub, [])):]


# --- C1, D2, D3: what may stand before the separator ---------------------------------------------


@every_subcommand
def test_every_allowed_spelling_is_accepted_unchanged_in_any_place(sub):
    """Catches a program that refuses too much, or drops, reorders or rewrites an option."""
    for option in examples(sub):
        for args in placed(sub, option):
            assert caller_part(sub, build(sub, args)) == args


@every_subcommand
def test_shortened_names_are_refused(sub):
    """Catches a prefix match, or a list of bad names that forgets Git completes abbreviations."""
    full = names(ALLOWED[sub]) | set(DANGEROUS)
    short = {name[:end] for name in full for end in range(3, len(name))}
    assert let_through(sub, short | {s + "=x" for s in short} | {s + "=3" for s in short}) == []


@every_subcommand
def test_dangerous_options_are_refused(sub):
    """Catches an option that writes, runs a program or changes the command's meaning."""
    assert let_through(sub, [*DANGEROUS, *(name + "=x" for name in DANGEROUS)]) == []


@every_subcommand
def test_options_of_other_subcommands_are_refused(sub):
    """Catches one allowed list shared by all subcommands."""
    others = {option[0] for other in SUBCOMMANDS for option in examples(other)}
    assert let_through(sub, others) == []


@every_subcommand
def test_misspelled_and_negated_names_are_refused(sub):
    """Catches a match on the start of an argument, on any case, or on a name less its "no-"."""
    full = names(ALLOWED[sub]) | set(DANGEROUS)
    wrong = {name + "x" for name in full} | {name.upper() for name in full}
    wrong |= {name + tail for name in full for tail in ("\n", " ", "-")}
    wrong |= {"--no-" + name[2:] for name in full}
    wrong |= {"--" + name.removeprefix("--no-") for name in full if name.startswith("--no-")}
    assert let_through(sub, wrong) == []


@every_subcommand
def test_unknown_single_letters_and_bundles_are_refused(sub):
    """Catches a check of the first letter only: Git would read -pO as -p and -O."""
    letters = [c for c in string.printable if c != "-"]
    flags = {s[1] for s in ALLOWED[sub] if len(s) == 2} | set("DdMmCcfOox")
    bundles = {f"-{a}{b}" for a, b in itertools.product(sorted(flags), repeat=2)}
    assert let_through(sub, {"-" + c for c in letters} | bundles) == []


@every_subcommand
def test_unknown_long_names_are_refused(sub):
    """Catches a default of letting an unrecognized argument through."""
    odd = ["--zzz", "--unknown=1", "---", "--=", "--=x", "-=", "- ", "--\n", "-- ", "-\u00e9",
           "\u002d\u002doutput\u0000"]
    assert let_through(sub, odd) == []


@every_subcommand
def test_a_missing_bad_or_unwanted_value_is_refused(sub):
    """Catches a loose number check, an empty value, or a value on an option that takes none."""
    wrong = {name + "=" for name in names(ALLOWED[sub])}
    wrong |= {name + "=x" for name in names(ALLOWED[sub])}
    for spelling in ALLOWED[sub]:
        if spelling.endswith("NUM"):
            wrong |= {spelling.removesuffix("NUM") + value for value in NOT_NUMBERS}
        elif spelling.endswith("TEXT"):
            wrong.add(spelling.removesuffix("TEXT"))
    assert let_through(sub, wrong | {"-n 5", "-U 5"}) == []


@pytest.mark.parametrize("args", [
    ["diff", "--outpu=x"], ["log", "--ext-dif"], ["show", "--textcon"], ["log", "--show-signature"],
    ["log", "--remerge-diff"], ["rev-parse", "--parseopt"], ["status", "-v"],
    ["branch", "--list", "--no-list", "-D", "topic"],
], ids=" ".join)
def test_the_violations_the_contract_names_are_refused(args):
    """The contract's own C1 examples, kept apart from the generator in case that is wrong."""
    with pytest.raises(ValueError):
        build(args[0], args[1:])


@every_subcommand
def test_a_lone_dash_is_an_operand(sub):
    """Catches a refusal of "-" as if it were an option."""
    args = ["--list", "-", "a"] if sub == "branch" else ["-", "a"]
    assert caller_part(sub, build(sub, args)) == args


@pytest.mark.parametrize("argv", [
    [], ["-C"], ["-C", "/repo"], ["log"], ["/repo", "log"], ["log", "-C", "/repo"],
    ["-C", "/repo", "-C", "/other", "log"], ["-c", "core.pager=x", "log"],
    ["--git-dir", "/repo", "log"], ["-C", "/repo", ""], ["-C", "/repo", "lo"],
    ["-C", "/repo", "LOG"], ["-C", "/repo", "--", "log"],
], ids=repr)
def test_a_wrong_shape_or_subcommand_is_refused(argv):
    """Catches a Git global option, or a subcommand not in the list, reaching Git."""
    with pytest.raises(ValueError, match=r"\S"):
        git_read.command(argv)


# --- C2, C3: where the separator is, and --list ---------------------------------------------------


@every_subcommand
def test_an_option_without_its_value_cannot_take_the_separator(sub):
    """Catches a value read from the next argument: Git would swallow "--" and obey --output."""
    bare = {s.removesuffix("TEXT").removesuffix("NUM").rstrip("= ") for s in ALLOWED[sub]
            if s.endswith(("TEXT", "NUM"))} | {"--line-prefix", "-n", "-O", "-x"}
    base = ["--list"] if sub == "branch" else []
    got = [args for option in sorted(bare - {"-"}) if not is_allowed(sub, option)
           for args in ([option], [option, "--"], [option, "--", "x"], [option, "x"],
                        [option, "--", "--output=report", "--", "a", "b"])
           if accepted(sub, [*base, *args])]
    assert got == []


@pytest.mark.parametrize("sub", ["log", "show"])
@pytest.mark.parametrize("value", [*NOT_NUMBERS, "--", "-", "--output=report", "-n"], ids=repr)
def test_n_takes_only_decimal_digits_from_the_next_argument(sub, value):
    """Catches -n swallowing an option or the separator without looking at it."""
    for rest in ([], ["--", "x"], ["3"]):
        assert not accepted(sub, ["-n", value, *rest])


def test_n_is_still_checked_after_a_good_pair():
    """Catches a check that skips the rest of the arguments once -n has had its number."""
    assert accepted("log", ["-n", "5", "a", "--", "x"])
    assert not accepted("log", ["-n", "5", "--output=report"])
    assert not accepted("log", ["-n", "5", "-n"])


def test_no_index_cannot_hide_a_moved_separator():
    """The contract's own C2 example."""
    args = ["--no-index", "--line-prefix", "--", "--output=report", "--", "a", "b"]
    assert not accepted("diff", args)


def test_branch_needs_list_before_the_separator():
    """Catches Git creating or deleting a branch: without --list, a bare name makes one."""
    wrong = [[], ["topic"], ["--"], ["topic", "--", "--list"], ["--", "--list"],
             ["-D", "topic", "--", "--list"], ["--list=x"], ["--lis"]]
    wrong += [[*option, *rest] for option in examples("branch") if option != ["--list"]
              for rest in ([], ["topic"], ["topic", "--", "--list"])]
    assert [args for args in wrong if accepted("branch", args)] == []


# --- C4, C5: what stands after the separator ------------------------------------------------------


@pytest.mark.parametrize("before", [[], ["--cached"], ["--no-index"], ["--numstat", "HEAD"],
                                    ["a", "b"]], ids=" ".join)
def test_diff_shields_dash_operands_in_every_mode(before):
    """Catches --no-index reading a later operand as an option, and a lost or moved operand."""
    for count in range(4):
        for after in itertools.product(AFTER, repeat=count):
            shielded = ["./" + a if a.startswith("-") and a != "-" else a for a in after]
            built = build("diff", [*before, "--", *after])
            assert caller_part("diff", built) == [*before, "--", *shielded]


def test_diff_shields_a_second_separator():
    """C4 with the expected command written out, so the rule above is not its only witness."""
    built = build("diff", ["--no-index", "--", "--", "--output=report", "-", "b"])
    assert built[-6:] == ["--no-index", "--", "./--", "./--output=report", "-", "b"]


@pytest.mark.parametrize("sub", [s for s in SUBCOMMANDS if s != "diff"])
def test_other_subcommands_keep_operands_and_separator(sub):
    """Catches the diff rewrite applied everywhere: rev-parse would print the changed text."""
    before = ["--list"] if sub == "branch" else ["a"]
    for count in range(3):
        for after in itertools.product(AFTER, repeat=count):
            args = [*before, "--", *after]
            assert caller_part(sub, build(sub, args)) == args


# --- C6, C7: what every command carries -----------------------------------------------------------


@every_subcommand
def test_repository_configuration_is_overridden_ahead_of_the_subcommand(sub):
    """Catches one override missing for one subcommand, or put where Git does not read it."""
    built = build(sub, ["--list"] if sub == "branch" else [])
    end = built.index("-C")
    assert built[0] == "git" and built[end:end + 3] == ["-C", "/repo", sub]
    ahead = built[1:end]
    settings = [value for flag, value in itertools.pairwise(ahead) if flag == "-c"]
    assert sorted(settings) == sorted(GLOBAL_SETTINGS)
    assert [flag for flag in GLOBAL_FLAGS if flag not in ahead] == []


@every_subcommand
def test_fixed_options_stand_before_the_callers(sub):
    """Catches a submodule's own configuration being obeyed because an option is missing."""
    args = ["--list", "a"] if sub == "branch" else ["a"]
    built = build(sub, args)
    after = built[built.index("-C") + 3:]
    assert sorted(after[:-len(args)]) == sorted(FIXED.get(sub, []))
    assert after[-len(args):] == args


@every_subcommand
def test_the_caller_cannot_undo_the_fixed_options(sub):
    """Catches a later option winning over a fixed one."""
    undo = ["--ext-diff", "--textconv", "--submodule", "--submodule=diff", "--submodule=log",
            "--ignore-submodules", "--ignore-submodules=none", "--no-ignore-submodules"]
    assert let_through(sub, undo) == []


# --- C8, C9: main() -------------------------------------------------------------------------------


class Recorder:
    """Stands in for subprocess.run, so that what main() launches is seen and never started."""

    def __init__(self, returncode):
        self.returncode, self.calls, self.environments = returncode, [], []

    def __call__(self, args, **options):
        self.calls.append((args, options))
        self.environments.append(dict(os.environ))
        return subprocess.CompletedProcess(args, self.returncode)


@pytest.mark.parametrize("argv", [
    [], ["--help"], ["-C", "/repo", "push"], ["-C", "/repo", "pu\nsh"],
    ["-C", "/repo", "log", "--outpu=x"], ["-C", "/repo", "log", "-n", "--", "x"],
    ["-C", "/repo", "log", "-n", "3\nx"], ["-C", "/repo", "diff", "--bad\nname"],
    ["-C", "/repo", "diff", "--bad\r\x1b[2K\u2028name"],
    ["-C", "/repo", "branch", "-D", "topic", "--", "--list"],
], ids=repr)
def test_a_refusal_launches_nothing_and_says_why_on_one_line(argv, monkeypatch, capsys):
    """Catches a traceback, a launch before the check, or an argument that forges a second line."""
    recorder = Recorder(0)
    monkeypatch.setattr(subprocess, "run", recorder)
    assert git_read.main(argv) == 64
    out, err = capsys.readouterr()
    assert recorder.calls == [] and out == ""
    message = err.removesuffix("\n")
    assert message != err and message.startswith("git_read.py: ")
    assert message.removeprefix("git_read.py: ").strip()
    assert message.isprintable()  # no newline, carriage return or other control character


def test_a_refused_argument_is_shown_escaped(capsys):
    """Catches a message that drops the offending argument, or prints its newline raw."""
    assert git_read.main(["-C", "/repo", "diff", "--bad\nname"]) == 64
    assert r"--bad\nname" in capsys.readouterr().err


@pytest.mark.parametrize("code", [0, 1, 128])
@every_subcommand
def test_main_launches_exactly_the_inspectable_command(sub, code, monkeypatch):
    """Catches a protection that exists only inside main(), and a lost exit code."""
    argv = ["-C", "/repo", sub, *(["--list"] if sub == "branch" else []), "--", "-x"]
    expected, environment = git_read.command(argv), dict(os.environ)
    recorder = Recorder(code)
    monkeypatch.setattr(subprocess, "run", recorder)
    assert git_read.main(argv) == code
    [(launched, options)] = recorder.calls
    assert launched == expected
    assert options.get("env") in (None, environment) and not options.get("shell")
    assert recorder.environments == [environment]


# --- D1, D3: ordinary reads with real Git ---------------------------------------------------------


@pytest.fixture
def run(tmp_path):
    """Run a program in a fixed environment, with no global or system Git configuration."""
    environment = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "LC_ALL": "C",
                   "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    for role in ("AUTHOR", "COMMITTER"):
        environment |= {f"GIT_{role}_NAME": "T", f"GIT_{role}_EMAIL": "t@example.com",
                        f"GIT_{role}_DATE": "2001-02-03T04:05:06Z"}
    return lambda *args, text="": subprocess.run(
        args, env=environment, input=text, capture_output=True, text=True, timeout=60)


@pytest.fixture
def read(tmp_path, run):
    """The program, as a shell would start it, on a repository of two files that both changed."""
    repo = tmp_path / "repo"
    repo.mkdir()
    for name in ("--output-notes.txt", "other.txt"):
        (repo / name).write_text("one\n")
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-qm", "first"]):
        assert run("git", "-C", str(repo), *args).returncode == 0
    (repo / "--output-notes.txt").write_text("one\ntwo\nthree\n")
    (repo / "other.txt").write_text("changed\n")
    program = Path(__file__).parents[1] / "harness" / "git_read.py"
    return lambda *args, text="": run(sys.executable, str(program), "-C", str(repo), *args,
                                      text=text)


@pytest.mark.parametrize("args, expected", [
    (["diff", "--numstat"], "2\t0\t--output-notes.txt\n"),
    (["ls-files"], "--output-notes.txt\n"),
    (["status", "--porcelain"], " M --output-notes.txt\n"),
], ids=["diff", "ls-files", "status"])
@pytest.mark.parametrize("name", ["--output-notes.txt", "./--output-notes.txt"])
def test_a_file_named_like_an_option_is_selected(read, args, expected, name):
    """Catches the refusal this work removes, and a selection that misses or widens."""
    result = read(*args, "--", name)
    assert (result.returncode, result.stdout, result.stderr) == (0, expected, "")


def test_a_lone_dash_reads_standard_input(read):
    """Catches "-" rewritten to ./-, which would name a file that is not there."""
    result = read("diff", "--no-index", "--numstat", "--", "-", "other.txt", text="a\nb\n")
    assert (result.returncode, result.stderr) == (1, "")  # 1: Git's code for "they differ"
    assert result.stdout.startswith("1\t2\t")


@pytest.mark.parametrize("args, expected", [
    (["log", "-n", "1", "--format=%s"], "first\n"),
    (["show", "--format=%an", "--name-only", "HEAD"], "T\n\n--output-notes.txt\nother.txt\n"),
    (["rev-parse", "--abbrev-ref", "HEAD"], "main\n"),
    (["rev-parse", "--", "--output-notes.txt"], "--\n--output-notes.txt\n"),
    (["merge-base", "--is-ancestor", "HEAD", "HEAD"], ""),
    (["branch", "--list", "--format=%(refname)"], "refs/heads/main\n"),
], ids=["log", "show", "rev-parse", "rev-parse operand", "merge-base", "branch"])
def test_ordinary_reads_print_what_git_reports(read, args, expected):
    """Catches a command that looks right but that Git rejects or answers differently."""
    result = read(*args)
    assert (result.returncode, result.stdout, result.stderr) == (0, expected, "")
