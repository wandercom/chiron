"""Every folder a shell line moves to is judged: cd, chdir, pushd, popd.

Authority: normative, task R1 to R8 as amended by A1 to A4. Expected answers
come from that contract. Real folders and links, a made-up home, the real hook.
"""
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from factory_core.project_boundary import boundary_from, decide

ROOT = Path(__file__).resolve().parents[1]
OUTSIDE = "outside your project"
MISSING = object()
PROGRAMS = ("claude", "codex", "muse", "grok", "cursor")


@pytest.fixture
def place(tmp_path):
    top = tmp_path.resolve() / "top"
    project, home, other = top / "project", top / "home", top / "other-run"
    for folder in (project / "a/b", project / "sub/deep", project / "-sub",
                   project / ".factory-scratch", home, other, top / "outside"):
        folder.mkdir(parents=True)
    for folder in (project, home, top / "outside"):
        (folder / "notes.txt").write_text("synthetic\n")
    (project / "sub-link").symlink_to("a/b")
    (project / "a/b/l").symlink_to(project)
    (project / "c").symlink_to("sub/deep")
    (project / "out-link").symlink_to("../outside")
    (project / "'out'").symlink_to("../outside")
    (project / "٣").symlink_to("../outside/notes.txt")
    (project / "bin").mkdir()
    for name in ("cd", "pushd"):
        program = project / "bin" / name
        program.write_text("#!/bin/sh\n")
        program.chmod(0o755)
    return SimpleNamespace(top=top, project=project, home=home, other=other)


def at(place, folder):
    """A folder's path as a tool would send it: links kept, not resolved."""
    return os.path.normpath(place.project / folder)


def judge(place, command, folder="."):
    boundary = boundary_from(str(place.project), readable=(str(place.other),))
    return decide(boundary, "Bash",
                  {"command": command.format(project=place.project, other=place.other)},
                  cwd=at(place, folder), home=str(place.home))


# R1. Falsifier: a cd that names no folder counts as no move, so home is never judged.
@pytest.mark.parametrize("command", [
    "cd",
    "chdir",
    "cd --",
    "cd -P",
    "cd 2>/dev/null",
    "cd; ls",
    "cd\nls",
    "cd && cat .ssh/config",
    "ls && cd",
    "# don't stop here\ncd\nls",
])
def test_bare_cd_is_a_move_to_home(place, command):
    decision = judge(place, command)
    assert not decision.allowed
    assert OUTSIDE in decision.refusal()


# R2. Falsifier: the folder is only remembered for later paths, or an option is
# taken for the folder, or quote marks in its name are lost, so a link that leads
# outside is followed unjudged.
@pytest.mark.parametrize("command", [
    "cd out-link",
    "chdir out-link",
    "pushd out-link",
    "cd -P out-link",
    "cd -L out-link",
    "cd -e out-link",
    "cd -@ out-link",
    "cd -- out-link",
    "cd -P -- out-link",
    """cd "'out'" """,
    "cd sub && cd ../out-link",
    "cd out-link && cd - && ls",
])
def test_folder_moved_to_is_judged(place, command):
    decision = judge(place, command)
    assert not decision.allowed
    assert OUTSIDE in decision.refusal()


# R3. Falsifier: only one reading of `..` is judged. Confirmed with bash and zsh:
# the sub-link rows land above the project; a/b/l then `..` stays inside by name
# and would leave by the link target. The longer line returns to the root by
# name, then does that same a/b/l move.
@pytest.mark.parametrize("folder, command", [
    (".", "cd sub-link && cd ../.."),
    ("sub-link", "cd ../.."),
    (".", "pushd sub-link && pushd ../.."),
    (".", "cd a/b/l && cd .."),
    (".", "cd sub-link && cd .. && cd a/b/l && cd .."),
])
def test_move_outside_under_either_reading_is_refused(place, folder, command):
    decision = judge(place, command, folder)
    assert not decision.allowed
    assert OUTSIDE in decision.refusal()


# R4. Falsifier: going back is ignored or goes to the wrong folder, so the later
# path is resolved from a deeper folder and looks inside. bash and zsh return to
# the folder the line really left.
@pytest.mark.parametrize("command", [
    "cd a && cd - && cat ../x",
    "cd a && cd b && cd - && cat ../../x",
    "pushd a && popd && cat ../x",
    "pushd a && pushd b && popd && cat ../../x",
    "pushd a && cd b && popd && cat ../x",
    "cd sub-link && cd .. && cat ../x",
])
def test_path_after_going_back_is_read_from_the_real_folder(place, command):
    decision = judge(place, command)
    assert not decision.allowed
    assert OUTSIDE in decision.refusal()


# R5 and A1. Falsifier: a stack form, a `..` after a move with -P, or a `cd -`
# or `popd` that returns to a folder the line does not name, is let through, or
# refused without saying what to write instead. bash and zsh keep the start
# folder for a bare `cd -` or `popd`; a second `popd` after one `pushd` fails.
@pytest.mark.parametrize("folder, command", [
    (".", "pushd"),
    (".", "pushd a && pushd"),
    (".", "pushd -n a"),
    (".", "pushd +1"),
    (".", "pushd -1"),
    (".", "popd -n"),
    (".", "popd +0"),
    (".", "popd -0"),
    (".", "cd -P a/b/l && cd .."),
    (".", "cd -P sub-link && cd ../.."),
    (".", "cd -P a/b/l && cd c && cd ../.."),
    (".", "cd -"),
    (".", "popd"),
    ("sub", "cd - && cat ../notes.txt"),
    ("sub", "popd; cat ../notes.txt"),
    (".", "pushd sub && popd && popd"),
])
def test_move_not_followed_is_refused_with_the_way_out(place, folder, command):
    decision = judge(place, command, folder)
    assert not decision.allowed
    text = decision.refusal().lower()
    assert "name" in text and "folder" in text


# R7. Falsifier: moves are refused wholesale, going back is lost track of, or a
# word that only mentions cd is taken for one.
@pytest.mark.parametrize("folder, command", [
    (".", "cd sub"),
    (".", "cd -P sub"),
    (".", "cd -P sub && cd deep"),
    (".", "cd -- sub"),
    (".", "cd -- -sub"),
    (".", "cd sub 2>/dev/null && ls"),
    (".", "cd ."),
    (".", "cd {project}"),
    (".", "cd sub-link && ls"),
    (".", "cd sub-link && cd .."),
    (".", "cd sub && cat ../notes.txt"),
    ("sub-link", "ls"),
    ("sub/deep", "cd ../.."),
    (".", "cd a && cd -"),
    (".", "cd a && cd - && cd - && cat ../notes.txt"),
    (".", "pushd sub; popd"),
    (".", "pushd sub && cat ../notes.txt"),
    (".", "./bin/cd"),
    (".", "bin/pushd"),
    (".", 'cd "$DIR"'),
    (".", "cd $(git rev-parse --show-toplevel)"),
    (".", "cd .factory-scratch"),
    (".", "cd {other}"),
    (".", "cd /usr/bin"),
    (".", "echo cd"),
    (".", 'git commit -m "cd"'),
    (".", "grep cd notes.txt"),
    (".", "command -v cd"),
    (".", "# don't stop here\nls"),
])
def test_ordinary_move_stays_allowed(place, folder, command):
    decision = judge(place, command, folder)
    assert decision.allowed, decision.refusal()


# A2. Falsifier: a `<<E` in a comment or quotes starts a here-document, so the
# next line is not judged; or a real here-document body is judged; or a lone
# trailing backslash, or a backslash-newline before `#`, hides an outside path.
# bash and zsh run the line after a comment, a quoted mark, or a here-string,
# print a real body, apostrophe, `#` and outside path included, and read the
# outside file in the three backslash lines.
@pytest.mark.parametrize("command, allowed", [
    ("# <<E\ncat ../outside/notes.txt\nE", False),
    ("# it's <<E\ncat ../outside/notes.txt\nE", False),
    ("echo '<<E'\ncat ../outside/notes.txt\nE", False),
    ("cat <<<E\ncat ../outside/notes.txt\nE", False),
    ("echo a; <../outside/notes.txt cat\\", False),
    ("<../outside/notes.txt cat\\", False),
    ("\\\n# <<E\ncat ../outside/notes.txt\nE", False),
    ("cat <<E\nhello\nE", True),
    ("cat <<E\nit's # ../outside/notes.txt\nE", True),
])
def test_here_document_mark_in_comment_or_quotes_starts_none(place, command, allowed):
    decision = judge(place, command)
    if allowed:
        assert decision.allowed, decision.refusal()
    else:
        assert not decision.allowed
        assert OUTSIDE in decision.refusal()


# Quote reading. Falsifier: a `$'...'` or `$$` quote is closed at the wrong
# mark, or a here-document delimiter is taken from the wrong quote, so an
# outside path is hidden or an inside print is refused. bash reads the outside
# file in the three refused lines, prints the printf line, and writes the two
# here-document bodies inside.
@pytest.mark.parametrize("command, allowed", [
    ("echo $'x\\'y'; echo \\#\ncat ../outside/notes.txt && echo it\\'s\n# don't", False),
    ("cat $'../outside/notes.txt'", False),
    ("echo $$'a\\'; cat ../outside/notes.txt # '", False),
    ("printf '%s\\n' $'Don\\'t run this; cd ..; git status'", True),
    ('cat > f <<"END\\"MARK"\nit\'s ../outside/notes.txt\nEND"MARK', True),
    ("echo \"$((1 << 8))\" && cat > f <<'EOF'\ncd ..\nEOF", True),
])
def test_quotes_are_read_as_bash_reads_them(place, command, allowed):
    decision = judge(place, command)
    if allowed:
        assert decision.allowed, decision.refusal()
    else:
        assert not decision.allowed
        assert OUTSIDE in decision.refusal()


# A4. Falsifier: the Arabic digit is taken for a stream number, so the file word
# is lost and a link of that name that leads outside is not judged. bash and zsh
# read that link as the file `cat` names and write it to `x`.
def test_arabic_digit_file_name_is_not_lost(place):
    decision = judge(place, "cat ٣>x")
    assert not decision.allowed
    assert OUTSIDE in decision.refusal()


# R8. Falsifier: a file:// address or a JSON-text attachment that names a file
# inside the project is newly refused.
@pytest.mark.parametrize("tool, tool_input", [
    ("Read", {"file_path": "file://{notes}"}),
    ("Read", {"file_attachments": '["{notes}"]'}),
])
def test_inside_file_address_and_json_attachment_stay_allowed(place, tool, tool_input):
    notes = str(place.project / "notes.txt")
    filled = {key: value.format(notes=notes) for key, value in tool_input.items()}
    boundary = boundary_from(str(place.project), readable=(str(place.other),))
    decision = decide(boundary, tool, filled, cwd=str(place.project), home=str(place.home))
    assert decision.allowed, decision.refusal()


def payload_for(dialect, command, payload_folder, place, run_in):
    """One program's own pre-tool payload, as the hook documents it."""
    if dialect == "cursor":
        payload = {"hook_event_name": "beforeShellExecution", "command": command}
    elif dialect == "grok":
        payload = {"hook_event_name": "PreToolUse", "tool_name": "run_terminal_command",
                   "tool_input": {"command": command}}
    else:
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash",
                   "tool_input": {"command": command}}
    if run_in:
        payload.setdefault("tool_input", {}).update(
            {key: at(place, folder) for key, folder in run_in.items()})
    if payload_folder is not MISSING:
        payload["cwd"] = at(place, payload_folder) if payload_folder else payload_folder
    return payload


def refusal_of(dialect, stdout):
    if not stdout.strip():
        return None
    answer = json.loads(stdout)
    if dialect == "cursor":
        assert answer["permission"] == "deny"
        return answer["agent_message"]
    body = answer["hookSpecificOutput"]
    assert body["permissionDecision"] == "deny"
    return body["permissionDecisionReason"]


def hook(place, dialect, command, payload_folder=".", **run_in):
    """Run the real hook once; return its refusal, or None when it allowed.

    payload_folder is a folder, or the odd cwd to send: MISSING, None or "".
    """
    command = command.format(project=place.project, other=place.other)
    done = subprocess.run(
        [sys.executable, "-I", "-S", str(ROOT / "harness/project_boundary.py"), "hook",
         "--dialect", dialect, "--role", "tester", "--project", str(place.project),
         "--readable", str(place.other), "--spool", str(place.top / "spool")],
        input=json.dumps(payload_for(dialect, command, payload_folder, place, run_in)),
        capture_output=True, text=True, timeout=30,
        cwd=place.project, env={"PATH": "/usr/bin:/bin", "HOME": str(place.home)})
    assert done.returncode == 0, done.stderr
    if not done.stdout.strip():
        assert not done.stderr.strip(), done.stderr
        if dialect == "cursor":
            raise AssertionError("cursor allow is {}")
        return None
    if dialect == "cursor" and done.stdout.strip() == "{}":
        return None
    return refusal_of(dialect, done.stdout)


# R1, R2 through the hook. Falsifier: the decision is right but a program's hook
# does not pass on the home folder or the command, so the shell still leaves.
@pytest.mark.parametrize("dialect", PROGRAMS)
@pytest.mark.parametrize("command", ["cd", "cd out-link"])
def test_hook_refuses_a_move_outside(place, dialect, command):
    assert OUTSIDE in (hook(place, dialect, command) or "allowed")


# R6. Falsifier: Codex's payload cwd is ignored, so `ls` in an outside folder runs.
@pytest.mark.parametrize("dialect", ["codex", "grok"])
def test_hook_judges_payload_cwd_even_when_the_command_names_no_path(place, dialect):
    refusal = hook(place, dialect, "ls", "../outside")
    assert OUTSIDE in (refusal or "allowed")


# R6. Falsifier: the payload's folder replaces the one in the tool input, or only
# one spelling of the key is looked at, so a command runs outside unjudged.
@pytest.mark.parametrize("dialect", ["grok", "codex"])
@pytest.mark.parametrize("key", ["cwd", "workdir", "working_directory",
                                 "CWD", "WorkDir", "Working_Directory"])
def test_hook_judges_the_folder_in_the_tool_input(place, dialect, key):
    refusal = hook(place, dialect, "ls", **{key: "../outside"})
    assert OUTSIDE in (refusal or "allowed")


# R6 and R8. Falsifier: the input's folder replaces the payload's, for judging or
# for reading relative paths, or is skipped when the payload has no usable folder.
@pytest.mark.parametrize("dialect", ["grok", "codex"])
@pytest.mark.parametrize("payload_folder, command, run_in", [
    ("../outside", "ls", {"cwd": "."}),
    ("../outside", "ls", {"workdir": "."}),
    (".", "cat ../notes.txt", {"cwd": "sub"}),
    (".", "cat ../notes.txt", {"workdir": "sub"}),
    ("sub", "cat ../../home/notes.txt", {}),
    ("sub-link", "cd ../..", {}),
    (MISSING, "ls", {"cwd": "../outside"}),
    (MISSING, "ls", {"workdir": "../outside"}),
    ("", "ls", {"cwd": "../outside"}),
    (None, "ls", {"cwd": "../outside"}),
])
def test_hook_still_judges_from_the_payload_folder(place, dialect, payload_folder,
                                                  command, run_in):
    refusal = hook(place, dialect, command, payload_folder, **run_in)
    assert OUTSIDE in (refusal or "allowed")


# R6, R7 and R8. Falsifier: any run-in folder is refused, a relative path is read
# from the input's folder or the project root, or a payload without a usable
# folder is refused outright. Cases that name one folder in the input and another
# in the payload are left out: R8 reads relative paths from both.
@pytest.mark.parametrize("dialect", ["grok", "codex"])
@pytest.mark.parametrize("payload_folder, command, run_in", [
    ("sub", "cat ../notes.txt", {}),
    (".", "cd sub", {"cwd": "sub"}),
    (".", "cd sub", {"workdir": "sub"}),
    ("sub-link", "ls", {}),
    (MISSING, "ls", {}),
    ("", "ls", {}),
    (None, "ls", {}),
    (".", "ls", {}),
])
def test_hook_allows_work_inside(place, dialect, payload_folder, command, run_in):
    assert hook(place, dialect, command, payload_folder, **run_in) is None


# How commands are read. Authority: normative, task boundary-reading R1 to R4.
# These four requirements are another task's than the R1 to R8 above.

# Reading R1. Falsifier: the text is taken to end at the line $EOF, so the
# command after its real end, the line EOF, is never judged.
@pytest.mark.parametrize("command", [
    "cat <<$'EOF'\nhello\nEOF\ncat ../outside/notes.txt\n$EOF",
    'cat <<$"EOF"\nhello\nEOF\ncat ../outside/notes.txt\n$EOF',
    "cat <<-$'EOF'\n\thello\n\tEOF\ncat ../outside/notes.txt\n$EOF",
    'cat <<-$"EOF"\n\thello\n\tEOF\ncat ../outside/notes.txt\n$EOF',
])
def test_command_after_a_dollar_quoted_here_document_is_judged(place, command):
    decision = judge(place, command)
    assert not decision.allowed
    assert OUTSIDE in decision.refusal()


# Reading R1. Falsifier: the dollar sign is dropped from an unquoted mark too, so
# the text is taken to end at the line EOF and the rest of it is judged.
def test_unquoted_dollar_mark_still_ends_at_its_own_line(place):
    command = "cat <<$EOF\nhello\nEOF\ncat ../outside/notes.txt\n$EOF"
    assert judge(place, command).allowed


# Reading R2. Falsifier: the program's name is compared with its quote marks or
# backslash still in it, so the shell is not known and its script goes unjudged.
@pytest.mark.parametrize("shell", [
    "bash", "'bash'", '"bash"', r"\bash", "ba'sh'", '/bin/"sh"',
])
def test_script_given_to_a_shell_is_judged_however_it_is_named(place, shell):
    decision = judge(place, f"{shell} <<'EOF'\ncat ../outside/notes.txt\nEOF")
    assert not decision.allowed
    assert OUTSIDE in decision.refusal()


# Reading R2. Falsifier: any program, or any program named in quotes, is taken
# for a shell, so plain text that mentions a place outside is refused.
@pytest.mark.parametrize("program", ["cat", "'cat'"])
def test_text_given_to_another_program_is_not_judged(place, program):
    assert judge(place, f"{program} <<'EOF'\ncat ../outside/notes.txt\nEOF").allowed


# Reading R3. Falsifier: the empty suffix is taken for the pattern, so the real
# pattern after it is judged as a file.
@pytest.mark.parametrize("command", [
    "sed -i '' '/foo/d' notes.txt",
    """sed -i '' -E "/^    '(a|b)': /d" notes.txt""",
    "sed -i '' 's/a/b/' notes.txt",
    "sed -i '' 's|a|b|g' notes.txt",
    "sed -i '' '1,3d' notes.txt",
    "sed -i '' '$d' notes.txt",
    "sed -n -i '' '/foo/p' notes.txt",
    "sed -i '' -n '/foo/p' notes.txt",
    "sed -i '' 's|=/etc/x|=/opt/y|' notes.txt",
])
def test_macos_sed_in_place_on_a_project_file_is_allowed(place, command):
    assert judge(place, command).allowed


# Reading R3. Falsifier: one word too many is passed over as suffix or pattern,
# so the file that sed would change is never judged.
@pytest.mark.parametrize("command", [
    "sed -i '' '/foo/d' /etc/hosts",
    "sed -i '/foo/d' /etc/hosts",
    "sed -i '' 's/a/b/' /etc/hosts",
    "sed -i '' /etc/hosts",
])
def test_sed_in_place_on_a_file_outside_is_refused(place, command):
    decision = judge(place, command)
    assert not decision.allowed
    assert OUTSIDE in decision.refusal()


# Reading R3, as narrowed in review. Falsifier: the first word after the empty one
# is passed over as the pattern whatever it says, or though -e or -f gave the
# script, so a file outside that GNU sed would empty, edit or read is never judged.
@pytest.mark.parametrize("command", [
    "sed -n -i '' ../outside/notes.txt notes.txt",
    "sed -i '' ../outside/notes.txt notes.txt",
    "sed -i '' -n ../outside/notes.txt notes.txt",
    "sed -i '' /etc/hosts notes.txt",
    "sed -E -i '' ../outside/notes.txt notes.txt",
    "sed -r -i '' ../outside/notes.txt notes.txt",
    "sed -ni '' ../outside/notes.txt notes.txt",
    "sed -i '' -e 's/a/b/' ../outside/notes.txt",
    "sed -i '' -e 's/a/b/' /etc/d",
    "sed -i '' -f edit.sed ../outside/notes.txt",
    "sed -i '' -f ../outside/edit.sed notes.txt",
    "sed -i '' 's/a/b/' notes.txt ../outside/notes.txt",
    "sed -i '' /etc/d",
    "sed -i '' /etc/passwd notes.txt",
    "sed -i '' -f /etc/d notes.txt",
    "sed -i '' 's|=/etc/x|=/opt/y|w out.txt' notes.txt",
])
def test_sed_file_outside_is_judged_when_gnu_sed_would_open_it(place, command):
    decision = judge(place, command)
    assert not decision.allowed
    assert OUTSIDE in decision.refusal()


# Reading R4. Falsifier: the text of a commit message is judged as an address or
# a path that git would open.
@pytest.mark.parametrize("text", ["https://example.com/issues/1", "/opt/x moved"])
@pytest.mark.parametrize("option", ["-m '{}'", "-am '{}'", "--message '{}'", "--message='{}'"])
def test_commit_message_text_is_not_judged(place, option, text):
    assert judge(place, f"git commit -m 'Fix' {option.format(text)}").allowed


# Reading R4. Falsifier: -m is passed over for every git command, or a commit is
# passed over whole, so an address or file that git does open is never judged.
@pytest.mark.parametrize("command", [
    "git clone https://example.com/x",
    "git fetch https://example.com/x",
    "git push https://example.com/x",
    "git push -m https://example.com/x",
    "git -C /etc commit -m x",
    "git commit -F /etc/hosts",
    "git commit -m x /etc/hosts",
])
def test_what_git_does_open_is_still_judged(place, command):
    decision = judge(place, command)
    assert not decision.allowed
    assert OUTSIDE in decision.refusal()
