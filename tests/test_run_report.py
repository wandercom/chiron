"""`factory report` says what run folders show, so that no other tool opens them."""

import json
import os
import stat
import subprocess
import sys
import threading
from datetime import UTC, datetime
from pathlib import Path

import pytest

from harness import run_report

SCRIPT = Path(run_report.__file__)
SAID_AT = datetime(2031, 4, 3, 9, tzinfo=UTC)
SHA = "2" * 40
GIT = {
    "PATH": os.environ["PATH"], "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_AUTHOR_NAME": "Fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
    "GIT_COMMITTER_NAME": "Fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
    "GIT_AUTHOR_DATE": "2031-04-03T07:00:00Z", "GIT_COMMITTER_DATE": "2031-04-03T07:00:00Z",
}


def git(clone, *args):
    done = subprocess.run(["git", *args], cwd=clone, env=GIT, check=True, capture_output=True,
                          text=True)
    return done.stdout.strip()


def line(**row):
    return json.dumps(row) + "\n"


def event(when, kind, detail):
    return line(**{"ts": when, "class": kind, "detail": detail})


def heard(when, name="Stop", session="s-1", **more):
    return line(ts=when, event=name, session_id=session, **more)


class Run:
    """A made-up run folder, with a real clone for each launched lane."""

    def __init__(self, home, name="labels", repo="orchard", launched=("coder",)):
        self.name, self.clones, self.base = name, {}, {}
        self.runs = home / repo / ".factory" / "runs"
        self.dir = self.runs / name
        self.write("harness.json", line(
            schema_version="factory-harness/3", run_id=name, repository=str(home / repo)))
        self.write("TASK.md", "intro\n# Print fruit labels\n")
        self.write("events.jsonl", event("2031-04-03T08:00:00Z", "status", "boot"))
        for lane in launched:
            clone = self.clones[lane] = home / "clones" / repo / name / lane
            clone.mkdir(parents=True)
            git(clone, "init", "-q", "-b", "main")
            (clone / "old.py").write_text("old = 0\n")
            (clone / "gone.py").write_text("gone = 0\n")
            git(clone, "add", "-A")
            git(clone, "commit", "-q", "-m", "base")
            self.base[lane] = git(clone, "rev-parse", "HEAD")
            self.inputs(lane)
            self.write(f"tmux-lanes/{lane}-launch.jsonl",
                       line(slot=lane, run_id=name, status="active"))

    def inputs(self, lane, **changed):
        self.write(f"inputs/{lane}.json", line(**{
            "repository": str(self.clones[lane]), "initial_commit": self.base[lane], **changed}))

    def write(self, name, content):
        path = self.dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode())

    def add(self, name, content):
        with open(self.dir / name, "a") as handle:
            handle.write(content)

    def commit(self, lane, name):
        clone = self.clones[lane]
        (clone / name).write_text("new = 1\n")
        git(clone, "add", "-A")
        git(clone, "commit", "-q", "-m", "work")
        return git(clone, "rev-parse", "HEAD")

    def result(self, name="round-1", **changed):
        self.write(f"validation/{name}/result.json", line(**{
            "run": self.name, "status": "tests-passed", "exit_code": 0,
            "finished_at": "2031-04-03T08:03:00Z", "requested_commit": SHA, **changed}))

    def link(self, name):
        path = self.dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        target = self.dir.parent.parent / "elsewhere.json"
        target.write_text("{}\n")
        path.unlink(missing_ok=True)
        path.symlink_to(target)

    def told(self):
        return next(row for row in said(self.runs)["runs"] if row["run"] == self.name)


def said(*folders):
    return run_report.message([str(folder) for folder in folders], lambda: SAID_AT)


def contents(*roots):
    return {str(path): path.read_bytes() for root in roots
            for path in root.rglob("*") if path.is_file()}


def test_one_message_says_what_a_run_shows(tmp_path):
    run = Run(tmp_path, launched=("coder", "tester"))
    run.add("events.jsonl", event("2031-04-03T08:00:01+00:00", "lane", "coder: drew the layout"))
    run.add("events.jsonl", event("2031-04-03T08:01:30Z", "attention", "Use the spare printer?"))
    run.add("events.jsonl", event("2031-04-03T08:02:00Z", "lane", "tester: checked spacing"))
    built = run.commit("coder", "labels.py")
    clone = run.clones["tester"]
    git(clone, "mv", "old.py", "new.py")
    git(clone, "rm", "-q", "gone.py")
    git(clone, "commit", "-q", "-m", "move")
    checked = git(clone, "rev-parse", "HEAD")
    run.result(requested_commit="topic", candidate={"commit": "AB" * 20})
    run.write("inbox-wake/stop.json", line(stopped=True))

    message = said(run.runs)

    assert message["schema"] == "factory-runs/1"
    assert message["from"] == {"tool": "factory", "version": run_report.__version__}
    assert message["said_at"] == "2031-04-03T09:00:00Z"
    assert len(message["id"]) == 64
    [told] = message["runs"]
    assert told.pop("engineer")
    seven = "2031-04-03T07:00:00Z"
    assert told == {
        "run": "labels", "repo": "orchard", "seats": [], "title": "Print fruit labels",
        "last_event": {"at": "2031-04-03T08:02:00Z", "line": 4},
        "attention": {"at": "2031-04-03T08:01:30Z", "line": 3, "detail": "Use the spare printer?"},
        "lanes": {
            "coder": {"commits": {built: seven}, "said": {
                "at": "2031-04-03T08:00:01Z", "line": 2, "detail": "coder: drew the layout"}},
            "tester": {"commits": {checked: seven}, "said": {
                "at": "2031-04-03T08:02:00Z", "line": 4, "detail": "tester: checked spacing"}}},
        # A rename and a deletion touch the old name too.
        "paths": ["gone.py", "labels.py", "new.py", "old.py"],
        "stopped": True,
        "check": {"result": "validation/round-1/result.json", "requested": "topic",
                  "finished_at": "2031-04-03T08:03:00Z", "commit": "ab" * 20, "passed": True}}


def test_the_id_names_the_content(tmp_path):
    run = Run(tmp_path, launched=())
    first = said(run.runs)
    assert said(run.runs) == first
    run.add("events.jsonl", event("2031-04-03T08:01:00Z", "status", "more"))
    assert said(run.runs)["id"] != first["id"]


def test_the_command_prints_a_line_per_pass_and_writes_nowhere(tmp_path):
    run = Run(tmp_path)
    run.commit("coder", "labels.py")
    clone = run.clones["coder"]
    # Same bytes, new times: what makes `git status` rewrite an index.
    os.utime(clone / "old.py", (1900000000, 1900000000))
    before = contents(run.dir, clone)
    args = [sys.executable, SCRIPT, "--runs", run.runs]

    once = subprocess.run([*args, "--once"], cwd=tmp_path, capture_output=True, text=True,
                          check=True, timeout=60)
    assert once.stdout.count("\n") == 1
    assert json.loads(once.stdout)["runs"][0]["paths"] == ["labels.py"]

    with subprocess.Popen([*args, "--every", "0.01"], stdout=subprocess.PIPE, text=True) as going:
        assert going.stdout
        # A command that says nothing is stopped, and the read below then fails.
        late = threading.Timer(60, going.kill)
        late.start()
        try:
            passes = [json.loads(going.stdout.readline())["said_at"] for _ in range(2)]
            going.stdout.close()
            # The listener left. That ends the command without an error.
            assert going.wait() == 0
        finally:
            late.cancel()
    assert passes[0] < passes[1]
    assert contents(run.dir, clone) == before


@pytest.mark.parametrize("every", ["0", "-1", "nan", "inf", "86401"])
def test_a_wait_that_is_not_one_is_refused(every, capsys):
    with pytest.raises(SystemExit):
        run_report.main(["--runs", "x", "--every", every])
    assert "--every" in capsys.readouterr().err


def edit(name, content):
    return lambda run: run.write(name, content)


def drop(name):
    return lambda run: (run.dir / name).unlink()


SKIPS = [
    ("missing: harness.json", drop("harness.json")),
    ("invalid: harness.json", edit("harness.json", "{not json")),
    ("invalid: harness.json",
     edit("harness.json", line(schema_version="factory-harness/2", run_id="labels"))),
    ("unreadable: harness.json", lambda run: run.link("harness.json")),
    ("missing: TASK.md", drop("TASK.md")),
    ("empty: TASK.md", edit("TASK.md", " \n\n")),
    ("missing: events.jsonl", drop("events.jsonl")),
    ("invalid: events.jsonl", lambda run: run.add("events.jsonl", "{broken\n")),
    ("invalid: events.jsonl", edit("events.jsonl", b"\xff\xfe\n")),
    ("invalid: events.jsonl", edit("events.jsonl", event("2031-04-03T08:00:00", "lane", "x"))),
    ("invalid: events.jsonl", edit("events.jsonl", event("2031-04-03T08:00:00Z", 7, "x"))),
    # Bookkeeping has a kind. A row with neither says too little to be passed over.
    ("invalid: events.jsonl", edit("events.jsonl", line(ts="2031-04-03T08:00:00Z", detail="x"))),
    ("invalid: events.jsonl",
     edit("events.jsonl", line(**{"ts": "2031-04-03T08:00:00Z", "class": "attention"}))),
    ("invalid: tmux-lanes/coder-launch.jsonl",
     edit("tmux-lanes/coder-launch.jsonl", line(slot="coder", run_id="labels"))),
    ("invalid: tmux-lanes/coder-launch.jsonl",
     edit("tmux-lanes/coder-launch.jsonl", line(slot="coder", run_id="labels", status="actve"))),
    ("invalid: tmux-lanes/coder.r2-launch.jsonl",
     edit("tmux-lanes/coder.r2-launch.jsonl", "{broken\n")),
    ("invalid: tmux-lanes/coder-launch.jsonl",
     edit("tmux-lanes/coder-launch.jsonl", line(slot="coder", run_id="other", status="active"))),
    ("missing: inputs/coder.json", drop("inputs/coder.json")),
    ("invalid: inputs/coder.json", lambda run: run.inputs("coder", initial_commit="abc123")),
    ("invalid: inputs/coder.json", lambda run: run.inputs("coder", repository="relative/clone")),
    ("git: coder", lambda run: run.inputs("coder", repository=str(run.dir / "nowhere"))),
    ("git: coder", lambda run: run.inputs("coder", repository=str(run.dir))),
    ("git: coder", lambda run: run.inputs("coder", initial_commit="9" * 40)),
    ("invalid: validation/round-1/result.json", edit("validation/round-1/result.json", "[]")),
    ("invalid: validation/round-1/result.json", lambda run: run.result(run="other")),
    ("unreadable: validation/round-1/result.json", lambda run: run.link("validation/round-1")),
    ("invalid: inbox-wake/stop.json", edit("inbox-wake/stop.json", "[]")),
    ("invalid: inbox-wake/stop.json", edit("inbox-wake/stop.json", "{}")),
    ("invalid: inbox-wake/stop.json", edit("inbox-wake/stop.json", line(stopped="true"))),
]


@pytest.mark.parametrize(("why", "change"), SKIPS)
def test_a_run_that_cannot_be_told_names_the_first_file_at_fault(tmp_path, why, change):
    good = Run(tmp_path, "zz-good", launched=())
    run = Run(tmp_path)
    change(run)
    told = said(run.runs)["runs"]
    repo = None if why.endswith("harness.json") else "orchard"
    assert told[0] == {"run": "labels", "repo": repo, "seats": [], "why": why}
    assert told[1]["run"] == good.name and "why" not in told[1]


def test_a_folder_that_cannot_be_listed_does_not_stop_the_pass(tmp_path):
    run = Run(tmp_path, launched=())
    told = said(tmp_path / "a" / ".." / "nowhere", run.runs)["runs"]
    assert told[0] == {"run": str(tmp_path / "nowhere"), "why": "unreadable directory"}
    assert told[1]["run"] == "labels"


def test_files_and_linked_runs_are_not_runs(tmp_path):
    run = Run(tmp_path, launched=())
    (run.runs / "notes.txt").write_text("x")
    (run.runs / "linked").symlink_to(run.dir)
    assert [row["run"] for row in said(run.runs)["runs"]] == ["labels"]


@pytest.mark.parametrize("digits", ["5", "25", "125", "0625", "03125", "015625"])
def test_a_time_keeps_any_fraction_up_to_a_microsecond(tmp_path, digits):
    run = Run(tmp_path, launched=())
    run.add("events.jsonl", event(f"2031-04-03T10:00:00.{digits}+02:00", "lane", "x"))
    assert run.told()["last_event"] == {
        "at": f"2031-04-03T08:00:00.{digits.ljust(6, '0')}Z", "line": 2}


def test_the_newest_row_is_the_latest_moment_then_the_later_line(tmp_path):
    run = Run(tmp_path, launched=())
    run.write("events.jsonl", "".join((
        event("2031-04-03T08:00:00.5Z", "attention", "first"),
        event("2031-04-03T10:00:00.25+02:00", "refusal", "earlier, though it sorts later"),
        event("2031-04-03T08:00:00.500Z", "refusal", "same moment, later line"))))
    told = run.told()
    assert told["last_event"]["line"] == 3
    assert told["attention"]["detail"] == "same moment, later line"


def test_the_check_is_the_latest_finished_result(tmp_path):
    run = Run(tmp_path, launched=())
    assert run.told()["check"] is None
    run.result("round-1", finished_at="2031-04-03T08:03:00.25Z")
    run.result("round-2", finished_at="2031-04-03T08:03:00.5Z", status="tests-failed", exit_code=1)
    run.result("round-3", finished_at=None)
    (run.dir / "validation" / "round-4").mkdir()
    check = run.told()["check"]
    assert (check["result"], check["passed"]) == ("validation/round-2/result.json", False)
    # A branch name says what was asked for, not which commit was tested.
    run.result("round-5", finished_at="2031-04-03T08:04:00Z", requested_commit="topic")
    check = run.told()["check"]
    assert (check["requested"], check["commit"], check["passed"]) == ("topic", None, True)


def test_a_clone_cannot_make_the_report_run_a_program(tmp_path):
    run = Run(tmp_path)
    run.commit("coder", "labels.py")
    clone, ran = run.clones["coder"], tmp_path / "ran"
    program = tmp_path / "program"
    program.write_text(f"#!/bin/sh\necho \"$0\" >> '{ran}'\n")
    program.chmod(program.stat().st_mode | stat.S_IXUSR)
    with open(clone / ".git" / "config", "a") as handle:
        handle.write(f"[core]\n\tfsmonitor = {program}\n\tpager = {program}\n"
                     f"[diff]\n\texternal = {program}\n[diff \"evil\"]\n\ttextconv = {program}\n")
    (clone / ".git" / "info").mkdir(exist_ok=True)
    (clone / ".git" / "info" / "attributes").write_text("* diff=evil\n")
    for hook in ("reference-transaction", "post-index-change"):
        (clone / ".git" / "hooks").mkdir(exist_ok=True)
        (clone / ".git" / "hooks" / hook).symlink_to(program)
    assert run.told()["paths"] == ["labels.py"]
    assert not ran.exists()


def test_seats_say_when_they_were_heard_and_what_they_ask(tmp_path):
    run = Run(tmp_path, launched=())
    secret = "the printer's private words"
    journal = "validator-native-events.jsonl"
    run.write(journal, "".join((
        heard("2031-04-03T08:00:00Z", "SessionStart"),
        heard("2031-04-03T08:01:00Z", "Notification", message=secret,
              notification_type="permission_prompt"),
        heard("2031-04-03T08:01:00Z", "Notification", message=secret,
              notification_type="permission_prompt"),
        heard("2031-04-03T08:02:00Z", "Notification", notification_type="auth_success"),
        heard("2031-04-03T08:00:30Z", session="s-2"))))
    run.write("tmux-lanes/coder-2-agent-home/coder-2-native-events.jsonl",
              heard("2031-04-03T08:05:00Z"))
    run.write("tmux-lanes/unknown-agent-home/unknown-native-events.jsonl",
              heard("2031-04-03T08:05:00Z"))

    coder, validator = run.told()["seats"]

    assert coder == {"seat": "coder-2", "why": None, "sessions": [
        {"session": "s-1", "heard_at": "2031-04-03T08:05:00Z", "asks": []}]}
    first, second = validator["sessions"]
    assert (validator["seat"], validator["why"]) == ("validator", None)
    assert (first["session"], first["heard_at"]) == ("s-1", "2031-04-03T08:02:00Z")
    assert [(ask["at"], ask["type"]) for ask in first["asks"]] == [
        ("2031-04-03T08:01:00Z", "permission_prompt")] * 2
    assert second == {"session": "s-2", "heard_at": "2031-04-03T08:00:30Z", "asks": []}
    message = json.dumps(said(run.runs))
    assert secret not in message and str(tmp_path) not in message

    # Two alike stay two, and each keeps its ID as the journal grows.
    asks = [ask["id"] for ask in first["asks"]]
    assert len(set(asks)) == 2
    run.add(journal, heard("2031-04-03T08:06:00Z", "Notification",
                           notification_type="elicitation_dialog"))
    again = run.told()["seats"][1]["sessions"][0]["asks"]
    assert [ask["id"] for ask in again][:2] == asks and len(again) == 3


def test_a_journal_still_being_written_or_damaged_is_told_apart(tmp_path):
    run = Run(tmp_path, launched=())
    journal = "orchestrator-native-events.jsonl"
    whole = heard("2031-04-03T08:00:00Z")
    run.write(journal, whole + heard("2031-04-03T08:09:00Z")[:-9])
    [seat] = run.told()["seats"]
    assert (seat["why"], seat["sessions"][0]["heard_at"]) == ("unfinished", "2031-04-03T08:00:00Z")
    run.write(journal, whole * 2)
    assert run.told()["seats"][0]["why"] is None
    # A broken row stays broken, whatever is being written after it.
    for rest in ("", whole[:-9]):
        run.write(journal, whole + "{broken\n" + rest)
        [seat] = run.told()["seats"]
        assert (seat["why"], len(seat["sessions"])) == ("invalid", 1)
    run.link(journal)
    assert run.told()["seats"] == [{"seat": "orchestrator", "why": "unreadable", "sessions": []}]


def test_a_missing_list_of_seats_is_not_an_empty_one(tmp_path):
    run = Run(tmp_path, launched=())
    run.link("tmux-lanes")
    assert run.told() == {
        "run": "labels", "repo": None, "seats": None, "why": "unreadable: tmux-lanes"}


def test_a_seat_whose_journal_cannot_be_opened_is_still_named(tmp_path):
    run = Run(tmp_path, launched=())
    run.link("tmux-lanes/coder-agent-home")
    assert run.told()["seats"] == [{"seat": "coder", "why": "unreadable", "sessions": []}]


def test_a_task_of_plain_words_is_titled_by_its_first_line(tmp_path):
    run = Run(tmp_path, launched=())
    run.write("TASK.md", "\n  Print fruit labels  \nand #nospace is no heading\n")
    assert run.told()["title"] == "Print fruit labels"
    run.write("TASK.md", "x" * 5000)
    assert run.told()["title"] == "x" * 200


def test_the_factorys_own_bookkeeping_does_not_hide_a_run(tmp_path):
    run = Run(tmp_path, launched=())
    at = "2031-04-03T08:01:00Z"
    run.add("events.jsonl", line(ts=at, kind="blocking_written", lane="coder", event={}))
    told = run.told()
    assert (told["last_event"], told["attention"]) == ({"at": at, "line": 2}, None)


def test_a_later_round_counts_for_its_role(tmp_path):
    run = Run(tmp_path)
    drop("tmux-lanes/coder-launch.jsonl")(run)
    run.write("tmux-lanes/coder.r2-launch.jsonl", "".join((
        line(slot="coder.r2", run_id="labels", status="planned"),
        line(slot="coder.r2", run_id="labels", status="active", mode="launch"),
        line(slot="coder.r2", run_id="labels", schema_version="factory-tmux-lane-freeze/1"),
        line(slot="coder.r2", run_id="labels", schema_version="factory-tmux-lane-reopen/1"))))
    # A probe has no work of its own, so nothing it lacks can hide the run.
    run.write("tmux-lanes/tester.probe-launch.jsonl",
              line(slot="tester.probe", run_id="labels", status="active", mode="qualify"))
    built = run.commit("coder", "labels.py")
    run.add("events.jsonl", event("2031-04-03T08:01:00Z", "lane", "coder.r2: drew the layout"))
    told = run.told()
    assert list(told["lanes"]) == ["coder"]
    assert list(told["lanes"]["coder"]["commits"]) == [built]
    assert told["lanes"]["coder"]["said"]["detail"] == "coder.r2: drew the layout"
    assert told["paths"] == ["labels.py"]


def test_a_launch_that_never_started_has_no_lane(tmp_path):
    run = Run(tmp_path, launched=())
    run.write("tmux-lanes/coder-launch.jsonl", "".join(
        line(slot="coder", run_id="labels", status=status)
        for status in ("planned", "launch-failed")))
    assert run.told()["lanes"] == {}


def test_the_repo_is_the_checkout_and_not_where_the_run_is_kept(tmp_path):
    run = Run(tmp_path, launched=())
    elsewhere = tmp_path / "kept" / "runs"
    elsewhere.parent.mkdir()
    os.rename(run.runs, elsewhere)
    assert said(elsewhere)["runs"][0]["repo"] == "orchard"


def test_a_keepers_run_names_the_checkout_that_was_cloned(tmp_path):
    run = Run(tmp_path, launched=())
    home = tmp_path / "keeper"
    run.write("harness.json", line(schema_version="factory-harness/4", run_id="labels",
                                   repository=str(home / "repos" / "labels")))
    assert run.told()["repo"] == "labels"
    (home / "clones").mkdir(parents=True)
    (home / "clones" / "labels.json").write_text(line(source=str(tmp_path / "orchard")))
    assert run.told()["repo"] == "orchard"


def test_a_message_has_a_most_it_can_hold_and_names_what_it_leaves_out(tmp_path, monkeypatch):
    small = Run(tmp_path, "small", launched=())
    big = Run(tmp_path, "zz-big", launched=())
    big.add("events.jsonl", event("2031-04-03T08:01:00Z", "attention", "x" * 5000))
    assert "why" not in big.told()
    monkeypatch.setattr(run_report, "LARGEST", 3000)
    message = said(small.runs)
    assert len(json.dumps(message)) < 3000
    first, second = message["runs"]
    assert first["run"] == "small" and "why" not in first
    assert second == {"run": "zz-big", "repo": "orchard", "seats": None, "why": "too large"}


def test_the_factory_command_lists_the_report():
    shown = subprocess.run([sys.executable, "-m", "factory_runtime.cli", "--help"],
                           cwd=SCRIPT.parent.parent, capture_output=True, text=True, check=True,
                           timeout=60)
    assert "say what this machine's Factory runs show" in " ".join(shown.stdout.split())
