"""A model that has used up its plan hands its role to the next best one, and work goes on.

The real lane watcher, launcher, budget ledger and configuration run against the same doubles
their own tests use: a tmux, a clock and stub CLIs. Nothing reaches a provider.
"""

import json
import shlex
from pathlib import Path

import pytest

from harness import lane_watchdog, model_settings, next_best, run_policy
from harness.lane_budget import BudgetRefused, reserve
from tests.test_harness_scripts import read_chain, record_passing_qualification
from tests.test_lane_controls import METERED_CAPS, Lanes, _cursor_stub, _ollama_stub
from tests.test_lane_dialog_hold import T0, TARGET, WORK, Lane, Tmux, _seat_messages

LIMIT = "You've hit your usage limit · resets in 2h"
CLAUDE = {"agent": "claude", "model": "", "effort": ""}
SEATS = ("validator", "orchestrator")
CAPS = {"spend_cap_usd": "1", "usd_per_hour": "60"}


def lane(tmp_path: Path, screen: str, following=(CLAUDE,), **row) -> Lane:
    made = Lane(tmp_path, Tmux(screen))
    path = made.lanes / "tester-launch.jsonl"
    launch = {**json.loads(path.read_text()), "next_best": list(following), **row}
    path.write_text(json.dumps(launch) + "\n")
    made.restart()
    return made


def started_again(made: Lane) -> None:
    """Another watcher over the lane's files, as its process starts (``LaneWatch.run``)."""
    made.restart()
    made.watch.arm()


def outcomes(made: Lane, *seconds: float) -> set[str]:
    return {made.at(second) for second in seconds}


def told(made: Lane, seat: str, words: str) -> list[str]:
    return [text for text in _seat_messages(made, seat) if words in text]


def task_record(root: Path) -> None:
    (root / "harness.json").write_text(json.dumps(
        {"schema_version": run_policy.LEGACY_RUN, "run_id": root.name}))


def approve(root: Path, *entries: str) -> Path:
    """Overage approved for the run at its start and, until the file changes, still."""
    config = root.parent / "config.toml"
    config.write_text(f"[overage]\napproved = {json.dumps(entries)}\n")
    task_record(root)
    next_best.keep(root, {}, {"FACTORY_CONFIG": str(config)})
    return config


# -- what the lane's own output can and cannot do -------------------------------------------


def test_a_possible_limit_is_told_once_and_the_lane_keeps_its_role(tmp_path):
    made = lane(tmp_path, f"{WORK}\n{LIMIT}\n")
    assert outcomes(made, 60, 90, 150, 200, 400, 1000) == {"watching"}
    for seat in SEATS:
        [text] = told(made, seat, "FACTORY_POSSIBLE_LIMIT")
        assert "hand-on" in text and "--slot tester" in text and "claude" in text
    assert made.stops == [] and next_best.used_up(made.root, T0) == []


@pytest.mark.parametrize("screen", [
    f"{WORK}\nThe Coder said: \"{LIMIT}\"\n",  # a quote of somebody else's limit
    f"{WORK}\nPlease sign in again. Authentication failed.\n",
    f"{WORK}\n503 Service Unavailable\n",
    # A long quiet command under an old notice: the agent shows that it is at work.
    f"{WORK}\n{LIMIT}\n• Running make test (40s • esc to interrupt)\n",
], ids=["quoted", "sign-in", "outage", "at-work"])
def test_what_is_not_the_lanes_own_limit_is_not_told_and_cannot_be_handed_on(tmp_path, screen):
    made = lane(tmp_path, screen)
    assert outcomes(made, 60, 200, 400) == {"watching"}
    assert told(made, "validator", "FACTORY_POSSIBLE_LIMIT") == []
    with pytest.raises(lane_watchdog.LaneWatchError, match="does not stand at a usage limit"):
        made.watch.hand_on("validator")
    assert outcomes(made, 410, 440) == {"watching"}
    assert made.stops == [] and next_best.used_up(made.root, T0) == []


def test_new_output_under_a_notice_cancels_it_for_good(tmp_path):
    made = lane(tmp_path, f"{WORK}\n{LIMIT}\n")
    made.at(60)
    made.tmux.screen = f"{WORK}\n{LIMIT}\ncompiled module alpha\n"
    assert outcomes(made, 90, 300, 600) == {"watching"}
    assert told(made, "validator", "FACTORY_POSSIBLE_LIMIT") == []


def test_an_unreadable_pane_starts_the_wait_again(tmp_path):
    made = lane(tmp_path, f"{WORK}\n{LIMIT}\n")
    made.at(60)
    made.tmux.capture_rc = 1
    made.at(170)
    made.tmux.capture_rc = 0
    assert outcomes(made, 190, 300) == {"watching"}
    assert told(made, "validator", "FACTORY_POSSIBLE_LIMIT") == []
    made.at(320)
    assert len(told(made, "validator", "FACTORY_POSSIBLE_LIMIT")) == 1


def test_a_lane_with_no_model_left_waits_and_says_so_once(tmp_path):
    made = lane(tmp_path, f"{WORK}\n{LIMIT}\n", following=())
    assert outcomes(made, 60, 200, 400, 800) == {"watching"}
    assert len(told(made, "validator", "No other model is left")) == 1
    with pytest.raises(lane_watchdog.LaneWatchError, match="no other model"):
        made.watch.hand_on("validator")


# -- handing a lane's role on ---------------------------------------------------------------


def test_a_lane_that_is_handed_on_ends_before_its_replacement_is_told(tmp_path):
    made = lane(tmp_path, f"{WORK}\n{LIMIT}\n")
    outcomes(made, 60, 200)
    made.watch.hand_on("validator")
    assert made.stops == [] and told(made, "validator", "FACTORY_ROLE_HANDED_ON") == []
    made.at(230)
    final = made.at(260)
    assert final == "used-up" and made.stops == [TARGET] and made.tmux.typed() == []
    for seat in SEATS:
        [text] = told(made, seat, "FACTORY_ROLE_HANDED_ON")
        assert "--agent claude" in text
    [spent] = next_best.used_up(made.root, T0 + 260)
    assert (spent["model"], spent["role"], spent["by"]) == ("fixture-model", "tester", "validator")
    # The provider said two hours: after that the model can be used again.
    assert next_best.used_up(made.root, T0 + 260 + 2 * 3600 + 1) == []
    assert [row["outcome"] for row in lane_watchdog.lane_report(made.root)] == ["used-up"]


def command_in(text: str) -> list[str]:
    return shlex.split(text.split("`")[1])


def handed_on(made: Lane) -> list[str]:
    outcomes(made, 60, 200)
    made.watch.hand_on("validator")
    assert "used-up" in outcomes(made, 230, 260)
    [text] = told(made, "validator", "FACTORY_ROLE_HANDED_ON")
    return command_in(text)


def test_the_replacement_command_survives_a_repository_path_with_spaces(tmp_path):
    made = lane(tmp_path, f"{WORK}\n{LIMIT}\n", repository=str(tmp_path / "my clone"),
                instance="ui")
    command = handed_on(made)
    assert command[command.index("--repo") + 1] == str(tmp_path / "my clone")
    assert command[command.index("--instance") + 1] == "ui"


def test_a_replacement_that_bills_per_use_names_its_cap_and_rate(tmp_path):
    metered = {"agent": "prime-agent", "model": "fixture", "effort": ""}
    command = handed_on(lane(tmp_path, f"{WORK}\n{LIMIT}\n", following=(metered,)))
    assert {"--metered", "--spend-cap-usd", "--usd-per-hour"} <= set(command)


def test_a_lane_at_its_cap_is_capped_and_not_handed_on(tmp_path):
    made = lane(tmp_path, f"{WORK}\n{LIMIT}\n", caps={"wall_cap_s": 220})
    outcomes(made, 60, 200)
    made.watch.hand_on("validator")
    assert "capped" in outcomes(made, 230, 260)
    assert next_best.used_up(made.root, T0) == []


def test_a_qualification_is_never_handed_on(tmp_path):
    made = lane(tmp_path, f"{WORK}\n{LIMIT}\n", qualify={"kind": "probe"})
    assert outcomes(made, 60, 200) == {"watching"}
    with pytest.raises(lane_watchdog.LaneWatchError, match="qualification"):
        made.watch.hand_on("validator")
    assert made.stops == []


def test_a_request_for_an_earlier_launch_does_nothing_to_this_one(tmp_path):
    made = lane(tmp_path, f"{WORK}\n{LIMIT}\n")
    outcomes(made, 60, 200)
    made.watch.hand_on("validator")
    path = made.lanes / "tester-launch.jsonl"
    path.write_text(json.dumps({**json.loads(path.read_text()), "ts": "2026-10-04T00:00:00+00:00"})
                    + "\n")
    assert outcomes(made, 230, 260) == {"watching"} and made.stops == []


@pytest.mark.parametrize("gap", ["unreadable", "worked"])
def test_a_request_never_counts_for_a_limit_that_comes_after(tmp_path, gap):
    made = lane(tmp_path, f"{WORK}\n{LIMIT}\n")
    outcomes(made, 60, 200)
    made.watch.hand_on("validator")
    made.tmux.capture_rc = int(gap == "unreadable")
    made.tmux.screen = f"{WORK}\n{LIMIT}\n" + ("compiled alpha\n" if gap == "worked" else "")
    assert made.at(230) == "watching"
    assert len(told(made, "validator", "lane keeps its role: it ")) == 1
    made.tmux.capture_rc, made.tmux.screen = 0, f"{WORK}\ncompiled alpha\n{LIMIT}\n"
    assert outcomes(made, 260, 390, 420, 900) == {"watching"} and made.stops == []
    # The later limit is told, and takes a request of its own.
    assert len(told(made, "validator", "FACTORY_POSSIBLE_LIMIT")) == 2
    made.watch.hand_on("validator")
    assert "used-up" in outcomes(made, 930, 960)


def test_a_restarted_lane_watcher_confirms_the_limit_for_itself(tmp_path):
    made = lane(tmp_path, f"{WORK}\n{LIMIT}\n")
    outcomes(made, 60, 200)
    made.watch.hand_on("validator")
    started_again(made)
    with pytest.raises(lane_watchdog.LaneWatchError, match="does not stand at a usage limit"):
        made.watch.hand_on("validator")
    assert outcomes(made, 210, 240, 300, 340, 600) == {"watching"} and made.stops == []
    assert len(told(made, "validator", "its watcher was restarted")) == 1
    # It stands for the new watcher too, which tells it and takes a request of its own.
    assert len(told(made, "validator", "FACTORY_POSSIBLE_LIMIT")) == 2
    made.watch.hand_on("validator")
    assert "used-up" in outcomes(made, 630, 660)


def test_a_restart_does_not_undo_a_stop_that_was_already_decided(tmp_path):
    made = lane(tmp_path, f"{WORK}\n{LIMIT}\n")
    made._stop = lambda target: made.stops.append(target) or "asked"  # its end is not seen yet
    made.restart()
    outcomes(made, 60, 200)
    made.watch.hand_on("validator")
    made.at(230)
    assert made.stops == [TARGET] and told(made, "validator", "FACTORY_ROLE_HANDED_ON") == []
    started_again(made)
    made.tmux.dead = True
    assert "used-up" in outcomes(made, 260, 290)
    assert len(told(made, "validator", "FACTORY_ROLE_HANDED_ON")) == 1


@pytest.mark.parametrize("gap", ["unreadable", "restarted"])
def test_a_limit_that_stands_again_after_a_gap_is_told_with_no_request_waiting(tmp_path, gap):
    made = lane(tmp_path, f"{WORK}\n{LIMIT}\n")
    outcomes(made, 60, 200)
    assert len(told(made, "validator", "FACTORY_POSSIBLE_LIMIT")) == 1
    if gap == "unreadable":
        made.tmux.capture_rc = 1
        made.at(230)
        made.tmux.capture_rc = 0
    else:
        started_again(made)
    made.at(260)
    assert len(told(made, "validator", "FACTORY_POSSIBLE_LIMIT")) == 1
    assert outcomes(made, 390, 420, 900) == {"watching"}
    for seat in SEATS:
        assert len(told(made, seat, "FACTORY_POSSIBLE_LIMIT")) == 2


def test_a_lane_that_ended_at_its_limit_gives_its_replacement_at_once(tmp_path):
    made = lane(tmp_path, WORK, lane_log=str(tmp_path / "stream.log"))
    (tmp_path / "stream.log").write_text(f"{LIMIT}\n")
    made.at(60)
    (made.lanes / "tester-exits.jsonl").write_text(json.dumps(
        {"schema_version": "factory-lane-exit/1", "slot": "tester", "rc": 1,
         "stopped_by_signal": False}) + "\n")
    made.tmux.dead = True
    assert made.at(90) == "exited"
    assert len(told(made, "orchestrator", "FACTORY_POSSIBLE_LIMIT")) == 1
    assert "--agent claude" in made.watch.hand_on("validator")
    assert next_best.used_up(made.root, T0 + 90)[0]["role"] == "tester"


def test_an_earlier_turns_limit_in_the_shared_log_is_not_this_turns(tmp_path):
    log = tmp_path / "stream.log"
    log.write_text(f"{LIMIT}\n")
    launch = {"lane_log": str(log)}
    assert lane_watchdog._log_limit(launch, 0) is not None
    assert lane_watchdog._log_limit(launch, log.stat().st_size) is None


# -- paid use -------------------------------------------------------------------------------


def test_approved_overage_keeps_the_role_and_claims_no_charge(tmp_path):
    made = lane(tmp_path, f"{WORK}\n{LIMIT}\n", caps={"overage": True})
    approve(made.root, "cursor-agent")
    assert outcomes(made, 60, 200, 400) == {"watching"}
    for seat in SEATS:
        [text] = told(made, seat, "approved for this model")
        assert "unknown" in text
    assert told(made, "validator", "FACTORY_POSSIBLE_LIMIT") == []
    # The provider still does not answer: now the coordinators are asked to look.
    assert made.at(60 + next_best.OVERAGE_GRACE_S + 1) == "watching"
    assert len(told(made, "validator", "FACTORY_POSSIBLE_LIMIT")) == 1


def test_approved_overage_passes_the_spend_cap_and_gives_the_estimate(tmp_path):
    made = lane(tmp_path, WORK, caps={"overage": True, **CAPS})
    approve(made.root, "*")
    for minute in range(1, 6):
        made.tmux.screen = f"{WORK}\nstep {minute}\n"
        assert made.at(60 * minute) == "watching"
    assert made.stops == [] and made.wakes("lane-over-budget") == 1
    [text] = told(made, "validator", "passed its $1 cap")
    assert "estimate" in text and "unknown" in text


@pytest.mark.parametrize("withdrawn", [True, False], ids=["withdrawn", "never-approved"])
def test_a_spend_cap_stops_a_lane_whose_overage_is_not_approved_now(tmp_path, withdrawn):
    made = lane(tmp_path, WORK, caps={"overage": True, **CAPS})
    if withdrawn:
        approve(made.root, "*").write_text("")
    assert "capped" in outcomes(made, 30, 90, 120)


def start_of(tmp_path, name, requested=800_000, **extra):
    (tmp_path / "harness.json").write_text('{"budget_usd":1}')
    return reserve(metadata_path=tmp_path / "harness.json",
                   ledger_path=tmp_path / "ledger.jsonl", requested=requested,
                   run="r", role="coder", generation=1, reservation_id=name, **extra)


def test_a_budget_with_approved_overage_records_the_start_it_would_refuse(tmp_path):
    start_of(tmp_path, "one")
    with pytest.raises(BudgetRefused):
        start_of(tmp_path, "two")
    start_of(tmp_path, "two", overage=True)
    rows = [json.loads(line) for line in (tmp_path / "ledger.jsonl").read_text().splitlines()]
    assert [row.get("over_budget", False) for row in rows] == [False, True]


def test_an_over_budget_start_is_not_replayed_once_its_approval_is_gone(tmp_path):
    start_of(tmp_path, "one")
    start_of(tmp_path, "two", overage=True)
    with pytest.raises(BudgetRefused, match="approval"):
        start_of(tmp_path, "two")


# -- the operator's choices -----------------------------------------------------------------


def configure(tmp_path: Path, text: str) -> dict[str, str]:
    task_record(tmp_path)
    path = tmp_path / "config.toml"
    path.write_text(text)
    return {"FACTORY_CONFIG": str(path), "PATH": "/nowhere"}


@pytest.mark.parametrize("text", [
    "next_best = 'claude'", "[[next_best]]\nmodel = 'x'",
    "[[next_best]]\nagent = 'claude'\nrole = 'x'",
    "overage = true", "[overage]\napproved = 'claude'", "[overage]\nallow = ['claude']",
])
def test_a_malformed_choice_is_refused_rather_than_ignored(tmp_path, text):
    with pytest.raises(ValueError, match=r"next_best|overage"):
        model_settings.configuration(configure(tmp_path, text))


@pytest.mark.parametrize(("entry", "agent", "model", "approved"), [
    ("*", "agy", "", True), ("codex", "codex-interactive", "m", True),
    ("codex/m", "codex", "m", True),
    ("codex/m", "codex", "", False), ("claude", "codex", "m", False),
])
def test_overage_is_approved_by_model_by_agent_or_for_all(tmp_path, entry, agent, model, approved):
    env = configure(tmp_path, f"[overage]\napproved = ['{entry}']")
    next_best.keep(tmp_path, {}, env)
    assert next_best.overage_approved(tmp_path, {"agent": agent, "model": model}) is approved


def copied(root: Path) -> None:
    """The record of another run, whose start the operator approved."""
    record = json.loads((root / next_best.RUN).read_text())
    record["run"]["run_id"] = "another-run"
    (root / next_best.RUN).write_text(json.dumps(record))


def replaced(root: Path) -> None:
    """Another run of the same name: the task record is not the one that was approved."""
    record = json.loads((root / "harness.json").read_text())
    (root / "harness.json").write_text(json.dumps({**record, "created_at": "later"}))


def changed(**fields: object):
    def change(root: Path) -> None:
        record = json.loads((root / next_best.RUN).read_text())
        (root / next_best.RUN).write_text(json.dumps({**record, **fields}))
    return change


@pytest.mark.parametrize("damage", [
    lambda root: (root / next_best.RUN).unlink(), copied, replaced,
    lambda root: (root / "harness.json").unlink(), changed(run=None), changed(overage="*"),
    changed(overage={"*": True}), changed(overage=[True]), changed(next_best="*"),
    changed(roles={"auditor": CLAUDE}), changed(roles=[]),
], ids=["lost", "of-another-run", "of-an-earlier-run", "no-task-record", "no-run", "word",
        "mapping", "not-a-name", "list-of-letters", "unknown-role", "no-roles"])
def test_a_record_that_is_not_this_runs_or_not_well_formed_approves_nothing(tmp_path, damage):
    env = configure(tmp_path, "[overage]\napproved = ['*']")
    next_best.keep(tmp_path, {}, env)
    assert next_best.overage_approved(tmp_path, CLAUDE, env)
    damage(tmp_path)
    assert not next_best.overage_approved(tmp_path, CLAUDE, env)
    # Starting one seat again is not the operator's approval; starting the run is.
    next_best.keep(tmp_path, {}, env, whole=False)
    assert not next_best.overage_approved(tmp_path, CLAUDE, env)
    configure(tmp_path, "[overage]\napproved = ['*']")
    next_best.keep(tmp_path, {}, env)
    assert next_best.overage_approved(tmp_path, CLAUDE, env)


def test_overage_approved_after_the_run_started_waits_for_a_resume(tmp_path):
    env = configure(tmp_path, "")
    next_best.keep(tmp_path, {}, env)
    configure(tmp_path, "[overage]\napproved = ['*']")
    assert not next_best.overage_approved(tmp_path, CLAUDE)
    next_best.keep(tmp_path, {}, env)
    assert next_best.overage_approved(tmp_path, CLAUDE)


def test_the_runs_own_configuration_wins_over_a_name_that_is_relative_elsewhere(
        tmp_path, monkeypatch):
    (tmp_path / "start").mkdir()
    (tmp_path / "start" / "config.toml").write_text("[overage]\napproved = ['*']\n")
    task_record(tmp_path)
    monkeypatch.chdir(tmp_path / "start")
    next_best.keep(tmp_path, {}, {"FACTORY_CONFIG": "config.toml"})
    monkeypatch.chdir(tmp_path)
    assert next_best.overage_approved(tmp_path, CLAUDE, {"FACTORY_CONFIG": "config.toml"})


def programs(tmp_path: Path, *names: str) -> str:
    folder = tmp_path / "bin"
    folder.mkdir()
    for name in names:
        (folder / name).write_text("#!/bin/sh\n")
        (folder / name).chmod(0o755)
    return str(folder)


def choices(**agents: str) -> dict[str, dict[str, str]]:
    return {role: {"agent": agent, "model": "", "effort": ""} for role, agent in agents.items()}


RUN_CHOICES = choices(validator="claude", orchestrator="agy", coder="codex", tester="codex")


def test_without_a_list_only_the_runs_own_models_take_over(tmp_path):
    env = {**configure(tmp_path, ""), "PATH": programs(tmp_path, "claude", "codex", "agy", "muse")}
    next_best.keep(tmp_path, RUN_CHOICES, env)
    assert [row["agent"] for row in next_best.listed(tmp_path, "coder", env)] == [
        "claude", "codex", "agy"]


def test_an_empty_list_lets_nothing_take_over(tmp_path):
    env = {**configure(tmp_path, "next_best = []"), "PATH": programs(tmp_path, "claude")}
    next_best.keep(tmp_path, RUN_CHOICES, env)
    assert next_best.listed(tmp_path, "coder", env) == []


def test_a_choice_this_machine_cannot_start_is_passed_over(tmp_path):
    env = {**configure(tmp_path, "[[next_best]]\nagent = 'agy'\n[[next_best]]\nagent = 'claude'\n"),
           "PATH": programs(tmp_path, "claude")}
    next_best.keep(tmp_path, RUN_CHOICES, env)
    assert [row["agent"] for row in next_best.listed(tmp_path, "coder", env)] == ["claude"]


@pytest.mark.parametrize("reason, models", [
    (None, [model_settings.CLAUDE_MODEL]),
    ("a proof", ["claude-fable-5-2", model_settings.CLAUDE_MODEL])])
def test_a_model_for_exceptional_jobs_takes_over_only_where_the_run_has_a_reason(
        tmp_path, reason, models):
    env = {**configure(tmp_path, "[[next_best]]\nagent = 'claude'\nmodel = 'claude-fable-5-2'\n"
                                 "[[next_best]]\nagent = 'claude'\n"),
           "PATH": programs(tmp_path, "claude")}
    (tmp_path / "harness.json").write_text(json.dumps(
        {"schema_version": run_policy.LEGACY_RUN, "run_id": tmp_path.name,
         run_policy.EXCEPTIONAL: reason}))
    next_best.keep(tmp_path, RUN_CHOICES, env)
    assert [row["model"] for row in next_best.listed(tmp_path, "coder", env)] == models


# -- the real launcher ----------------------------------------------------------------------


def start_lanes(tmp_path: Path, config: str, **more) -> tuple[Lanes, dict[str, str]]:
    lanes = Lanes(tmp_path, **more)
    path = tmp_path / "config.toml"
    path.write_text(config)
    env = {"FACTORY_CONFIG": str(path)}
    next_best.keep(lanes.root, {}, {**lanes.env, **env})
    return lanes, env


def test_a_relaunch_that_names_no_model_starts_on_the_next_best_one(tmp_path):
    lanes, env = start_lanes(tmp_path, "[roles.tester]\nagent = 'codex'\n"
                             "[[next_best]]\nagent = 'cursor-agent'\nmodel = 'composer-fixture'\n")
    _cursor_stub(lanes.stub, signed_in=True)
    next_best.record(lanes.root, "coder", {"agent": "codex", "model": ""})
    launched = lanes.lane("tester", env=env)
    assert launched.returncode == 0, launched.stdout + launched.stderr
    row = read_chain(lanes.root / "tmux-lanes" / "tester-launch.jsonl")[-1]
    assert (row["agent"], row["model"]) == ("cursor-agent", "composer-fixture")
    assert "codex has used up its plan" in launched.stderr


METERED = ("coder", "--agent", "codex-ollama", "--model", "glm-test:cloud", *METERED_CAPS)


@pytest.mark.parametrize("approved", [True, False], ids=["approved", "off"])
def test_a_metered_launch_passes_the_budget_only_with_approved_overage(tmp_path, approved):
    lanes, env = start_lanes(
        tmp_path, "[overage]\napproved = ['codex-ollama']\n" if approved else "", budget="1")
    _ollama_stub(lanes.stub, available=True)
    record_passing_qualification(lanes.root.parent, "coder", "codex-ollama", "glm-test:cloud")
    launched = lanes.lane(*METERED, env=env)
    if not approved:
        assert launched.returncode != 0 and "budget" in launched.stderr
        return
    assert launched.returncode == 0, launched.stdout + launched.stderr
    caps = read_chain(lanes.root / "tmux-lanes" / "coder-launch.jsonl")[-1]["caps"]
    assert caps["overage"] is True and caps["wall_cap_s"] is None and caps["spend_cap_usd"] == "5"
    [reservation] = read_chain(lanes.root / "budget-reservations.jsonl")
    assert reservation["over_budget"] is True
