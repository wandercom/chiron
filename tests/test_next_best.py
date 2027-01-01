"""A model that has used up its plan hands its role to the next best one, and work goes on.

The real lane watcher, launcher, budget ledger and configuration run against the same doubles
their own tests use: a tmux, a clock and stub CLIs. Nothing reaches a provider.
"""

import json
from pathlib import Path

import pytest

from harness import lane_watchdog, model_settings, next_best
from harness.lane_budget import BudgetRefused, reserve
from tests.test_harness_scripts import read_chain, record_passing_qualification
from tests.test_lane_controls import METERED_CAPS, Lanes, _cursor_stub, _ollama_stub
from tests.test_lane_dialog_hold import T0, TARGET, WORK, Lane, Tmux, _seat_messages

LIMIT = "You've hit your usage limit · resets in 2h"
CLAUDE = {"agent": "claude", "model": "", "effort": ""}


def lane(tmp_path: Path, screen: str, following=(CLAUDE,), **row) -> Lane:
    made = Lane(tmp_path, Tmux(screen))
    path = made.lanes / "tester-launch.jsonl"
    launch = {**json.loads(path.read_text()), "next_best": list(following), **row}
    path.write_text(json.dumps(launch) + "\n")
    made.restart()
    return made


def outcomes(made: Lane, *seconds: float) -> list[str]:
    return [made.at(second) for second in seconds]


def test_a_used_up_author_ends_and_both_coordinators_get_the_replacement_launch(tmp_path):
    made = lane(tmp_path, f"{WORK}\n{LIMIT}\n")
    assert outcomes(made, 60, 90, 150) == ["watching"] * 3
    assert made.at(200) == "used-up"
    assert made.stops == [TARGET] and made.tmux.typed() == []
    for seat in ("validator", "orchestrator"):
        [told] = [text for text in _seat_messages(made, seat) if "used up its plan" in text]
        assert "tmux_lane.sh run tester launch" in told and "--agent claude" in told
    [spent] = next_best.used_up(made.root, T0 + 200)
    assert spent["model"] == "fixture-model" and spent["role"] == "tester"
    # The provider said two hours: after that the model can be used again.
    assert next_best.used_up(made.root, T0 + 200 + 2 * 3600 + 1) == []
    report = lane_watchdog.lane_report(made.root)
    assert [row["outcome"] for row in report] == ["used-up"]


@pytest.mark.parametrize("screen", [
    f"{WORK}\nThe Coder said: \"{LIMIT}\"\n",  # a quote of somebody else's limit
    f"{WORK}\nPlease sign in again. Authentication failed.\n",
    f"{WORK}\n503 Service Unavailable\n",
], ids=["quoted", "sign-in", "outage"])
def test_only_the_lanes_own_usage_limit_moves_it(tmp_path, screen):
    made = lane(tmp_path, screen)
    assert set(outcomes(made, 60, 200, 400, 800)) == {"watching"}
    assert made.stops == [] and next_best.used_up(made.root, T0) == []


def test_a_lane_that_works_past_a_limit_notice_is_left_alone(tmp_path):
    made = lane(tmp_path, f"{WORK}\n{LIMIT}\n")
    for name, seconds in zip(("alpha", "beta", "gamma"), (60, 200, 340), strict=True):
        made.tmux.screen = f"{WORK}\n{LIMIT}\ncompiled module {name}\n"
        assert made.at(seconds) == "watching"
    # A long quiet command under an old notice: the agent shows that it is at work.
    made.tmux.screen = f"{WORK}\n{LIMIT}\n• Running make test (40s • esc to interrupt)\n"
    assert set(outcomes(made, 400, 600, 800)) == {"watching"}
    assert made.stops == []


def test_a_lane_with_no_model_left_waits_and_says_so_once(tmp_path):
    made = lane(tmp_path, f"{WORK}\n{LIMIT}\n", following=())
    assert set(outcomes(made, 60, 200, 400, 800)) == {"watching"}
    assert made.stops == []
    told = [text for text in _seat_messages(made, "validator") if "no other model" in text]
    assert len(told) == 1


def test_approved_overage_keeps_the_model_past_its_limit_and_tells_the_spend(tmp_path):
    made = lane(tmp_path, f"{WORK}\n{LIMIT}\n", caps={"overage": True})
    assert set(outcomes(made, 60, 200, 400)) == {"watching"}
    for seat in ("validator", "orchestrator"):
        assert len([text for text in _seat_messages(made, seat) if "is billed" in text]) == 1
    # The provider does not answer at all: only then does the next model take over.
    assert made.at(60 + next_best.OVERAGE_GRACE_S + 1) == "used-up"


def test_approved_overage_passes_the_spend_cap_and_reports_it(tmp_path):
    made = lane(tmp_path, WORK, caps={"overage": True, "spend_cap_usd": "1", "usd_per_hour": "60"})
    for minute in range(1, 6):
        made.tmux.screen = f"{WORK}\nstep {minute}\n"
        assert made.at(60 * minute) == "watching"
    assert made.stops == [] and made.wakes("lane-over-budget") == 1
    told = [text for text in _seat_messages(made, "validator") if "passed its $1 cap" in text]
    assert len(told) == 1


def test_a_budget_with_approved_overage_records_the_start_it_would_refuse(tmp_path):
    (tmp_path / "harness.json").write_text('{"budget_usd":1}')
    def start(name, **extra):
        return reserve(metadata_path=tmp_path / "harness.json",
                       ledger_path=tmp_path / "ledger.jsonl", requested=800_000,
                       run="r", role="coder", generation=1, reservation_id=name, **extra)

    start("one")
    with pytest.raises(BudgetRefused):
        start("two")
    start("two", overage=True)
    rows = [json.loads(line) for line in (tmp_path / "ledger.jsonl").read_text().splitlines()]
    assert [row.get("over_budget", False) for row in rows] == [False, True]


def configure(tmp_path: Path, text: str) -> dict[str, str]:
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
    assert next_best.overage_approved({"agent": agent, "model": model}, env) is approved


def test_without_a_list_only_the_runs_own_other_models_take_over(tmp_path):
    env = configure(tmp_path, "".join(
        f"[roles.{role}]\nagent = '{agent}'\n" for role, agent in
        (("validator", "claude"), ("orchestrator", "agy"), ("coder", "codex"),
         ("tester", "codex"))))
    assert [row["agent"] for row in next_best.listed("coder", {**env, "PATH": ""})] == [
        "claude", "codex", "agy"]
    with (tmp_path / "config.toml").open("r+") as stream:
        text = stream.read()
        stream.seek(0)
        stream.write("next_best = []\n" + text)
    assert next_best.listed("coder", env) == []


def test_a_relaunch_that_names_no_model_starts_on_the_next_best_one(tmp_path):
    lanes = Lanes(tmp_path)
    _cursor_stub(lanes.stub, signed_in=True)
    config = tmp_path / "config.toml"
    config.write_text("[roles.tester]\nagent = 'codex'\n"
                      "[[next_best]]\nagent = 'cursor-agent'\nmodel = 'composer-fixture'\n")
    next_best.record(lanes.root, "coder", {"agent": "codex", "model": ""})
    launched = lanes.lane("tester", env={"FACTORY_CONFIG": str(config)})
    assert launched.returncode == 0, launched.stdout + launched.stderr
    row = read_chain(lanes.root / "tmux-lanes" / "tester-launch.jsonl")[-1]
    assert (row["agent"], row["model"]) == ("cursor-agent", "composer-fixture")
    assert "codex has used up its plan" in launched.stderr


def test_a_metered_launch_with_approved_overage_has_no_stop_at_its_cap(tmp_path):
    lanes = Lanes(tmp_path, budget="1")
    _ollama_stub(lanes.stub, available=True)
    record_passing_qualification(lanes.root.parent, "coder", "codex-ollama", "glm-test:cloud")
    config = tmp_path / "config.toml"
    config.write_text("[overage]\napproved = ['codex-ollama']\n")
    launched = lanes.lane("coder", "--agent", "codex-ollama", "--model", "glm-test:cloud",
                          *METERED_CAPS, env={"FACTORY_CONFIG": str(config)})
    assert launched.returncode == 0, launched.stdout + launched.stderr
    caps = read_chain(lanes.root / "tmux-lanes" / "coder-launch.jsonl")[-1]["caps"]
    assert caps["overage"] is True and caps["wall_cap_s"] is None and caps["spend_cap_usd"] == "5"
    [reservation] = read_chain(lanes.root / "budget-reservations.jsonl")
    assert reservation["over_budget"] is True
