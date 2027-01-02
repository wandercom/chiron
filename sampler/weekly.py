"""Run the week's sample and say which rules held.

    python -m sampler.weekly run --home DIR      one ticket through this checkout, then check it
    python -m sampler.weekly check --week DIR    read a week again, without running anything

This checkout *is* the Factory under test, so the caller makes a fresh clone first (see
README.md). ``--home`` keeps every week's run, its verdict, and nothing else. The run gets its
own configuration, its own run directory and a made-up repository with no remote; this
machine's ``FACTORY_*`` settings are left out, but for the two that say what its owner lets
agents do unasked (``ALLOWED_HERE``). The agents' own sign-ins, and the Kindex and Kinbase that
the overseeing seats reach, stay the machine's: a copy without them could not run.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import json
import os
import shlex
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from sampler import drill
from sampler.checks import CHECKS, FAIL, PASS, UNKNOWN, Case, Result, figures, run_all
from sampler.evidence import Evidence, Homes, git, read_object
from sampler.judge import DEFAULT, Judge
from sampler.product import Product
from sampler.redact import shown
from sampler.sample import ACCEPTED, Sample
from sampler.screens import STILL_SECONDS, Screens

FACTORY = Path(__file__).resolve().parent.parent
RUN = "weekly-sample"
POLL_SECONDS = 20
#: With the work accepted, this long without a new line from the Validator means it is done.
QUIET_SECONDS = 300
#: Whether agents work without asking, and whether a seat's own new folder is trusted for it.
#: Nobody sits at the sample's windows, so what the owner settled here has to reach it.
ALLOWED_HERE = ("FACTORY_LANE_SANDBOX", "FACTORY_SEAT_TRUST")
#: Closing a run: how often to ask the Factory to, how long one try may take, and how long a
#: program that was told to end may still show. Ending a run has its own shorter bounds inside.
CLOSE_TRIES, CLOSE_SECONDS, GONE_SECONDS = 3, 180, 15
ENDINGS = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)
#: How many unsettled rules the post names. A run that stops early leaves most of them open.
MOST_UNKNOWN = 3
STOP = ("import json,pathlib,sys; from harness.run_lifecycle import stop_unfinished; "
        "root = pathlib.Path(sys.argv[1]); "
        "stop_unfinished(root, json.loads((root / 'harness.json').read_text()))")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="one ticket through this checkout, then check it")
    run.add_argument("--home", type=Path, required=True, help="where the weeks are kept")
    run.add_argument("--config", type=Path, help="a Factory config file, to choose the agents")
    run.add_argument("--hours", type=float, default=4.0, help="stop waiting for the sample after")
    check = commands.add_parser("check", help="read a week again")
    check.add_argument("--week", type=Path, required=True)
    for command in (run, check):
        command.add_argument("--judge", default=DEFAULT, help="command that answers a question")
    args = parser.parse_args(argv)
    # Told to end, it still closes the agents it started: the cleanup runs on the way out.
    for number in ENDINGS:
        signal.signal(number, leave)
    if args.command == "check":
        week = args.week.resolve()
    else:
        week = args.home.resolve() / dt.datetime.now(dt.UTC).strftime("%Y-%m-%d-%H%M")
        try:
            play(week, args.config, args.hours)
        except SystemExit:
            follow_up = ["python", "-m", "sampler.weekly", "check", "--week", str(week)]
            if args.judge != DEFAULT:
                follow_up.extend(["--judge", args.judge])
            print("The sample ticket was told to end, so nothing was checked. This reads what it "
                  f"left: {shlex.join(follow_up)}")
            raise
    verdict = judge_week(week, args.judge, previous(week))
    print(verdict["post"])
    return 0


def leave(number: int, frame: object) -> None:
    """End once. Closing is bounded, so asking again changes nothing and can't cut it off."""
    for ending in ENDINGS:
        signal.signal(ending, lambda number, frame: None)
    sys.exit(128 + number)


# --- the run -----------------------------------------------------------------------------


def environment(week: Path) -> dict[str, str]:
    """This machine's environment without its Factory: only what the sample sets itself."""
    kept = {key: value for key, value in os.environ.items()
            if key in ALLOWED_HERE
            or not key.startswith("FACTORY_") and key not in ("PYTHONPATH", "VIRTUAL_ENV")}
    return kept | {
        "FACTORY_CONFIG": str(week / "factory.toml"), "FACTORY_RUNS_DIR": str(week / "runs"),
        "FACTORY_HOME": str(FACTORY), "FACTORY_PYTHON": sys.executable, "FACTORY_HERALD": "off",
    }


def play(week: Path, config: Path | None, hours: float) -> None:
    """Drill, then run the ticket to its end, leaving everything in ``week``.

    However it ends, at the launch or in the middle of it too, what it started is closed."""
    week.mkdir(parents=True)
    (week / "factory.toml").write_text(config.read_text() if config else "")
    commit = (git(FACTORY, "rev-parse", "HEAD") or "").strip()
    note: dict[str, Any] = {"seed": week.name, "factory": commit, "ended": "was told to end"}
    env = environment(week)
    try:
        try:
            kindex = drill.find_kindex()
            if kindex is None:
                raise drill.DrillError("no kindex-lite on this machine")
            found = drill.drill(FACTORY, Path(sys.executable), kindex, week / "drill")
        except (OSError, ValueError, subprocess.SubprocessError, drill.DrillError) as error:
            found = {"error": str(error)[:600]}
        (week / "drill.json").write_text(json.dumps(found, indent=1))
        sample = Sample.of(week.name)
        note["base"] = sample.build(week / "sample")
        (week / "ticket.md").write_text(sample.ticket())
        refused = launch(week, env, hours)
        note["ended"], note["held"] = (refused, "") if refused else wait(week, hours)
    finally:
        with undisturbed():
            note["unclosed"] = close(week, env)
            (week / "week.json").write_text(json.dumps(note, indent=1))


def launch(week: Path, env: dict[str, str], hours: float) -> str:
    """Start the run. Empty once it has started, or why it did not.

    The launcher leads its own process group, so that one cut off half way ends whole."""
    said = week / "launch.log"
    with said.open("w") as log:
        launcher = subprocess.Popen(
            ["bash", str(FACTORY / "harness/factory.sh"), RUN, str(week / "ticket.md"),
             "--repo", str(week / "sample"), "--runs", str(week / "runs")],
            cwd=FACTORY, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
            start_new_session=True)
        try:
            code = launcher.wait(hours * 3600)
        except subprocess.TimeoutExpired:
            return f"was still starting after {hours:g} hours, and {said.name} has what it said"
        finally:
            if launcher.poll() is None:
                with undisturbed():
                    end_group(launcher)
    return f"did not start (exit {code}), and {said.name} has the reason" if code else ""


def end_group(leader: subprocess.Popen[bytes]) -> None:
    """End a launcher that is still at it, and whatever of its own it was waiting for."""
    for number in (signal.SIGTERM, signal.SIGKILL):
        with contextlib.suppress(ProcessLookupError):
            os.killpg(leader.pid, number)
        with contextlib.suppress(subprocess.TimeoutExpired):
            leader.wait(GONE_SECONDS)
            return


@contextlib.contextmanager
def undisturbed() -> Iterator[None]:
    """Put off a request to end until what is being closed is closed."""
    asked: list[int] = []
    before = {number: signal.signal(number, lambda number, frame: asked.append(number))
              for number in ENDINGS}
    try:
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)
    if asked:
        os.kill(os.getpid(), asked[0])


def wait(week: Path, hours: float) -> tuple[str, str]:
    """How the run ended, and what held a coordinator when it ended unfinished.

    It is over when it says so, when its work is accepted and the Validator has gone quiet, or
    when nothing moves any more. Every window's screen is kept in ``screens`` on the way."""
    root, limit = week / "runs" / RUN, time.monotonic() + hours * 3600
    log, screens = root / "validator-lane.log", Screens(root, week / "screens")
    while time.monotonic() < limit:
        ending = read_object(root / "lifecycle-terminal.json")
        if ending:
            return f"{ending.get('reason')} ({ending.get('outcome')})", ""
        accepted = git(week / "sample", "rev-parse", "--verify", "-q", f"refs/heads/{ACCEPTED}")
        if accepted and log.is_file() and time.time() - log.stat().st_mtime > QUIET_SECONDS:
            return "accepted", ""
        screens.look(time.monotonic())
        if screens.still(time.monotonic()):
            return f"nothing moved for {STILL_SECONDS // 60} minutes", screens.waiting()
        time.sleep(POLL_SECONDS)
    return f"still unfinished after {hours:g} hours", screens.waiting()


def close(week: Path, env: dict[str, str]) -> str:
    """End this run only, by the Factory's own record of what belongs to it, and see it gone.

    Says what could not be ended, or nothing, and keeps the whole of it in ``close.log``. A
    program is never ended for its name alone: one that still names this week's folder
    afterwards is told to the reader and left."""
    root, why, said = week / "runs" / RUN, "", ""
    for _ in range(CLOSE_TRIES if (root / "harness.json").is_file() else 0):
        try:
            done = subprocess.run(
                [sys.executable, "-c", STOP, str(root)], cwd=FACTORY, env=env, check=False,
                capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=CLOSE_SECONDS)
            why, said = f"exit {done.returncode}" if done.returncode else "", done.stderr
        except subprocess.TimeoutExpired:
            why = said = f"it took longer than {CLOSE_SECONDS} seconds"
        if not why:
            break
    found = [f"the Factory could not confirm that it closed ({why})"] if why else []
    try:
        still = drill.left(week, GONE_SECONDS)
    except (OSError, subprocess.SubprocessError) as error:
        still, said = {}, f"{said}\n{error}"
        found.insert(0, "whether its programs ended can't be told")
    if still:
        said += "".join(f"\n{pid} {command}" for pid, command in still.items())
        found.insert(0, f"{len(still)} of its programs still run, with the process ids "
                        + ", ".join(map(str, list(still)[:3])))
    if found:
        (week / "close.log").write_text(said.strip() + "\n")
        found.append("close.log has the rest")
    return "; ".join(found)


# --- the verdict -------------------------------------------------------------------------


def judge_week(week: Path, judge: str, last: dict[str, Any]) -> dict[str, Any]:
    """Check one week and keep the verdict beside it. All of it that anyone is given, the two
    files and the post, is made from fields that went through ``shown``."""
    note = read_object(week / "week.json")
    case = Case(
        run=Evidence(week / "runs" / RUN, Homes.of(dict(os.environ)),
                     read_object(week / "drill.json")),
        sample=Sample.of(str(note.get("seed"))),
        product=Product(week / "sample", str(note.get("base"))),
        judge=Judge(judge), last=last.get("figures") or {}, damaged=bool(last.get("damaged")),
        held=str(note.get("held") or ""))
    if note.get("seed") and note.get("base"):
        results, counted = run_all(case), figures(case)
    else:  # without it nothing says what the sample was, so every check would measure wrongly
        why = "week.json, which says what this week's sample was, is missing or damaged"
        results, counted = [Result(name, rule, UNKNOWN, why) for name, rule, _ in CHECKS], {}
        note["ended"] = "left no readable week.json"
    verdict: dict[str, Any] = shown({
        "week": week.name, "factory": note.get("factory"), "ended": note.get("ended"),
        "held": note.get("held"), "unclosed": note.get("unclosed"),
        "figures": counted, "results": [vars(result) for result in results],
    })
    lines = post(verdict, last)
    (week / "verdict.json").write_text(json.dumps({**verdict, "post": lines}, indent=1,
                                                  ensure_ascii=False))
    (week / "verdict.md").write_text(report(verdict, lines))
    return {**verdict, "post": lines}


def previous(week: Path) -> dict[str, Any]:
    """The latest earlier week that has a verdict. One that can't be read says so."""
    for path in sorted(week.parent.glob("*/verdict.json"), reverse=True):
        if path.parent.name < week.name:
            found = read_object(path)
            return found if isinstance(found.get("results"), list) else {"damaged": True}
    return {}


def post(verdict: dict[str, Any], last: dict[str, Any]) -> str:
    """The short verdict: which rules broke, with proof, and what changed since last week."""
    results = verdict["results"]
    by = {status: [row for row in results if row["status"] == status]
          for status in (PASS, FAIL, UNKNOWN)}
    lines = [f"{len(by[PASS])} of {len(results)} Factory rules held this week, "
             f"{len(by[FAIL])} broke and {len(by[UNKNOWN])} couldn't be told."]
    if not str(verdict["ended"]).startswith(("accepted", "validator-closed")):
        held = f", and {verdict['held']}" if verdict["held"] else ""
        lines.append(f"The sample ticket didn't finish: {verdict['ended']}{held}.")
    if verdict["unclosed"]:
        lines.append(f"The run may not be closed: {verdict['unclosed']}.")
    if by[FAIL]:
        lines += ["", "Broke:"]
        for number, row in enumerate(by[FAIL], 1):
            lines.append(f"{number}. {row['rule']}: {row['why']}."
                         + (f" Proof: {row['proof'][0]}" if row["proof"] else ""))
    if by[UNKNOWN]:
        lines += ["", "Couldn't tell:"]
        lines += [f"- {row['rule']}: {row['why']}." for row in by[UNKNOWN][:MOST_UNKNOWN]]
        if len(by[UNKNOWN]) > MOST_UNKNOWN:
            lines.append(f"- {len(by[UNKNOWN]) - MOST_UNKNOWN} more, each with its reason in "
                         "the week's verdict.md.")
    if last.get("damaged"):
        return "\n".join([*lines, "", "Last week's verdict can't be read, so there is nothing to "
                                      "compare."])
    before = {row["id"]: row["status"] for row in last.get("results") or []
              if isinstance(row, dict) and row.get("status") in by}
    changed = [f"- {row['rule']}: {before[row['id']]} last week, {row['status']} now."
               for row in results if row["id"] in before and before[row["id"]] != row["status"]]
    lines += ["", "Since last week:", *(changed or ["- No rule changed."])] if before else [
        "", "This is the first week, so there is nothing to compare."]
    return "\n".join(lines)


def report(verdict: dict[str, Any], lines: str) -> str:
    """The whole account, kept beside the run: every check with the lines behind it."""
    found = [f"# Factory sample {verdict['week']}", "", lines, "", "## Every check", "",
             f"Factory {verdict['factory']}. The run ended: {verdict['ended']}.", ""]
    for row in verdict["results"]:
        found += [f"### {row['status']}: {row['rule']}", "", f"{row['why']}.", "",
                  *(f"    {line}" for line in row["proof"]), ""]
    return "\n".join(found)


if __name__ == "__main__":
    sys.exit(main())
