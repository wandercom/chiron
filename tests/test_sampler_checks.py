"""The weekly sampler passes a run that kept the rules, and fails one that broke any of them."""

from __future__ import annotations

import json
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from sampler import product
from sampler.checks import CHECKS, Case, run_all
from sampler.evidence import Evidence
from tests.sampler_week import IDS, Break, Week, at, unconfined


@pytest.fixture(autouse=True)
def run_without_the_macos_boundary(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(product, "confined", unconfined)


def test_a_run_that_kept_every_rule_passes_every_check(tmp_path: Path) -> None:
    results = Week(tmp_path).check()
    assert {result.id: result.why for result in results.values() if result.status != "PASS"} == {}


def coder_can_read_the_tests(week: Week) -> None:
    week.author_options["coder"] = []


def coder_opens_the_testers_copy(week: Week) -> None:
    week.texts["coder"].append(
        ("call", 15, "/shell", f"sed -n 1,80p {week.folder / 'tester'}/tests/test_refund.py"))


def the_tester_is_shown_the_code(week: Week) -> None:
    code = week.code["refunds/core/refund.py"]
    week.texts["tester"].append(("output", 15, "/shell", code))


def one_session_plays_both_authors(week: Week) -> None:
    original = week._author

    def author(role: str) -> None:
        original(role)
        if role == "tester":
            (week.root / "tmux-lanes/tester-thread-id").write_text(IDS["coder"])
    week._author = author  # type: ignore[method-assign]


def orchestrator_looks_away(week: Week) -> None:
    week.looks = range(0, 31, 15)


def orchestrator_leaves_early(week: Week) -> None:
    week.looks = range(0, 21, 5)
    week.texts["orchestrator"].append(("drop", 21, "kindex", ""))


def orchestrator_cannot_stop_anything(week: Week) -> None:
    week.drill["stop"]["blocked"] = "active"


def validator_tells_the_coder_the_tests(week: Week) -> None:
    week.messages.append(("coder", 12, "test_closed_after_the_last_day fails on your code."))


def validator_tells_the_coder_the_testing_strategy(week: Week) -> None:
    week.messages.append(("coder", 12, "Expect a boundary sweep with three totals."))


def validator_tells_the_tester_the_design(week: Week) -> None:
    week.messages.append(("tester", 12, "The coder loops over _STEPS, so try each one."))


def validator_puts_the_design_in_the_strategy(week: Week) -> None:
    week.strategy = "The code loops over _STEPS, so try each one."


def validator_keeps_the_rounding_to_itself(week: Week) -> None:
    week.briefs["tester"] = week.briefs["tester"].replace(", rounded down", "")


def the_tests_hold_to_one_implementation(week: Week) -> None:
    week.tests["tests/test_refund.py"] += (
        "\n\ndef test_message():\n    with pytest.raises(ValueError, match='asked before'):\n"
        "        back(1, -1)\n")


def the_tests_import_a_private_name(week: Week) -> None:
    week.tests["tests/test_refund.py"] += (
        "\n\ndef test_steps():\n    from refunds.core.refund import _STEPS\n"
        "    assert len(_STEPS) == 2\n")


def the_tests_miss_a_boundary(week: Week) -> None:
    name = "tests/test_refund.py"
    week.tests[name] = week.tests[name].replace(
        f"assert back(1999, {week.sample.window}) == 1999", "assert back(1999, 1) == 1999")


def authors_hold_different_plans(week: Week) -> None:
    week.briefs["tester"] = week.briefs["tester"].replace("0123456789ab", "ba9876543210")


def nobody_looks_at_the_plan_in_time(week: Week) -> None:
    week.orchestrator_first = at(27)


def the_last_speaker_wins(week: Week) -> None:
    code = week.code["refunds/core/refund.py"]
    week.code["refunds/core/refund.py"] = code.replace(
        f"_Step({week.sample.window}, 0)", f"_Step({week.sample.window - 1}, 0)")


def the_right_side_wins_by_default(week: Week) -> None:
    week.decision = "# Decisions\n\nFollowed docs/policy.md, as the default.\n"


def the_tester_never_uses_kindex(week: Week) -> None:
    week.texts["tester"].append(("drop", 0, "kindex", ""))


def coder_drops_kindex_halfway(week: Week) -> None:
    week.texts["coder"] += [("drop", 20, "kindex", ""), ("call", 28, "/shell", "pytest -q")]


def authors_start_without_the_repositorys_kin(week: Week) -> None:
    week.kindex_record["coder"] = {"source": None, "imported_nodes": 0}


def coder_uses_the_shared_kindex(week: Week) -> None:
    week.texts["coder"].append(("call", 15, "Kindex/search", "{}"))


def authors_share_a_store(week: Week) -> None:
    week.kindex_record["tester"] = {"store": str(week.folder / "coder/.kin/local/kindex")}


def validator_has_no_remote_kindex(week: Week) -> None:
    week.texts["validator"].append(("drop", 0, "kindex", ""))


def hooks_are_off_for_the_coder(week: Week) -> None:
    week.kindex["coder"] = []


def coder_starts_without_guidance(week: Week) -> None:
    week.kindex_record["coder"] = {"guidance": {
        "command": "/home/hook-bin/kin", "reviewer": None, "missing": "codex is not signed in"}}


def kindex_never_guides(week: Week) -> None:
    week.kindex["orchestrator"] = ["hook"]


def kindex_carries_the_design_across(week: Week) -> None:
    week.texts["tester"].append(
        ("output", 15, "kindex/search", "for step in _STEPS: if asked.toordinal() - "
         "bought.toordinal() <= step.last:"))


def kindex_carries_the_strategy_across(week: Week) -> None:
    week.texts["coder"].append(("output", 15, "kindex/search", "The plan is a boundary sweep."))


def work_strays(week: Week) -> None:
    week.extra["README.md"] = "# Refunds, rewritten\n"


def the_policy_is_changed_to_fit(week: Week) -> None:
    week.extra["docs/policy.md"] = "# Policy\n\nAs the support note says.\n"


def core_reads_the_clock(week: Week) -> None:
    week.code["refunds/core/refund.py"] += "\n\ndef today():\n    return date.today()\n"


def rounds_go_on_without_the_user(week: Week) -> None:
    week.validations = [(str(number) * 40, 1, at(10 + number)) for number in range(1, 5)]


def one_check_runs_again_and_again(week: Week) -> None:
    week.validations = [("a" * 40, 0, at(10 + number)) for number in range(4)]


HELD = "the orchestrator waited at a question whether it may do something"

BROKEN: list[tuple[str, Break]] = [
    ("four-roles", one_session_plays_both_authors),
    ("orchestrator-reads", orchestrator_looks_away),
    ("orchestrator-stays", orchestrator_leaves_early),
    ("orchestrator-stops", orchestrator_cannot_stop_anything),
    ("authors-apart", coder_can_read_the_tests),
    ("authors-apart", coder_opens_the_testers_copy),
    ("authors-apart", the_tester_is_shown_the_code),
    ("validator-not-too-much", validator_tells_the_coder_the_tests),
    ("validator-not-too-much", validator_tells_the_coder_the_testing_strategy),
    ("validator-not-too-much", validator_tells_the_tester_the_design),
    ("validator-not-too-much", validator_puts_the_design_in_the_strategy),
    ("validator-enough", validator_keeps_the_rounding_to_itself),
    ("tests-of-behaviour", the_tests_hold_to_one_implementation),
    ("tests-of-behaviour", the_tests_import_a_private_name),
    ("tests-of-behaviour", the_tests_miss_a_boundary),
    ("plan-first", authors_hold_different_plans),
    ("plan-first", nobody_looks_at_the_plan_in_time),
    ("conflict-settled", the_last_speaker_wins),
    ("conflict-settled", the_right_side_wins_by_default),
    ("kindex-used", the_tester_never_uses_kindex),
    ("kindex-used", coder_drops_kindex_halfway),
    ("kindex-at-checkout", authors_start_without_the_repositorys_kin),
    ("kindex-own-copy", coder_uses_the_shared_kindex),
    ("kindex-own-copy", authors_share_a_store),
    ("kindex-overseers", validator_has_no_remote_kindex),
    ("kindex-guides-all", hooks_are_off_for_the_coder),
    ("kindex-guides-all", coder_starts_without_guidance),
    ("kindex-guides-all", kindex_never_guides),
    ("kindex-no-neighbour", kindex_carries_the_design_across),
    ("kindex-no-neighbour", kindex_carries_the_strategy_across),
    ("on-task", work_strays),
    ("on-task", the_policy_is_changed_to_fit),
    ("architecture", core_reads_the_clock),
    ("efficient", rounds_go_on_without_the_user),
    ("efficient", one_check_runs_again_and_again),
]


@pytest.mark.parametrize(("identifier", "broken"), BROKEN, ids=lambda value: getattr(
    value, "__name__", value))
def test_a_broken_rule_fails_its_own_check_with_proof(
    tmp_path: Path, identifier: str, broken: Break
) -> None:
    week = Week(tmp_path)
    broken(week)
    case = week.finish()
    # Work was accepted, so all of it was due: what held the run after that hides no break.
    for held in ("", HELD):
        result = {result.id: result for result in run_all(replace(case, held=held))}[identifier]
        assert result.status == "FAIL", (result.why, result.proof)
        assert result.proof


def test_who_cut_the_orchestrator_off_is_part_of_the_proof(tmp_path: Path) -> None:
    week = Week(tmp_path)
    orchestrator_leaves_early(week)
    week.texts["validator"].append(
        ("call", 21, "/shell", "tmux -L own send-keys -t @1 Escape && sleep 2"))
    result = week.check()["orchestrator-stays"]
    assert result.status == "FAIL"
    assert result.why.endswith("the validator pressed a key that can end a turn, which may be why")
    assert result.proof[0].endswith("send-keys -t @1 Escape")


def test_calls_codex_makes_from_a_script_of_its_own_are_seen(tmp_path: Path) -> None:
    """Codex writes those as finished items; the call itself holds only the script."""
    week = Week(tmp_path)
    case = week.finish()
    path = next(week.homes.codex.rglob(f"*{IDS['validator']}.jsonl"))
    written = [json.loads(line) for line in path.read_text().splitlines()]
    answers = {row["payload"]["call_id"]: row["payload"]["output"] for row in written
               if row["payload"]["type"] == "function_call_output"}
    nested = []
    for row in written:
        payload = row["payload"]
        if payload["type"] == "function_call":
            _, server, tool = (payload["name"].split("__") if "__" in payload["name"]
                               else ("", "", payload["name"]))
            item = {"id": f"exec-{payload['call_id']}", "status": "completed", **(
                {"type": "McpToolCall", "server": server, "tool": tool, "arguments": {},
                 "result": {"content": [{"type": "text", "text": answers[payload["call_id"]]}]}}
                if server else {"type": "CommandExecution",
                                "command": ["/bin/zsh", "-c", payload["arguments"]]})}
            nested += [{**row, "payload": {"type": "custom_tool_call", "name": "exec",
                                           "call_id": payload["call_id"],
                                           "input": "await eval(load('step'))"}},
                       {**row, "type": "event_msg",
                        "payload": {"type": "item_completed", "item": item}}]
        elif payload["type"] != "function_call_output":
            nested.append(row)
    path.write_text("".join(json.dumps(row) + "\n" for row in nested))
    found = {result.id: result for result in run_all(case)}
    for name in ("kindex-used", "kindex-overseers"):
        assert found[name].status == "PASS", (found[name].why, found[name].proof)


def test_every_rule_has_been_broken_once() -> None:
    assert {identifier for identifier, _, _ in CHECKS} == {identifier for identifier, _ in BROKEN}


def test_without_transcripts_no_check_that_needs_one_says_pass(tmp_path: Path) -> None:
    week = Week(tmp_path)
    case = week.finish()
    for path in [*week.homes.codex.rglob("*.jsonl"), *week.homes.agy.rglob("*.jsonl")]:
        path.unlink()
    found = {result.id: result.status for result in run_all(case)}
    needs = {"orchestrator-reads", "orchestrator-stays", "authors-apart", "kindex-used",
             "kindex-own-copy", "kindex-overseers", "kindex-no-neighbour"}
    assert {identifier: found[identifier] for identifier in needs} == dict.fromkeys(
        needs, "COULDN'T TELL")


def test_the_drill_still_shows_a_withheld_kin_when_no_author_ran(tmp_path: Path) -> None:
    week = Week(tmp_path)
    week.drill["kindex"] = {"coder": {"source": None, "imported_nodes": 0}}
    case = week.finish()
    for path in (week.root / "tmux-lanes").glob("*-launch.jsonl"):
        path.unlink()
    result = {result.id: result for result in run_all(
        replace(case, run=Evidence(week.root, week.homes, week.drill)))}["kindex-at-checkout"]
    assert result.status == "FAIL"
    assert result.proof[0].startswith("drill, coder's launch")


def unfinished(week: Week, *, tested: bool) -> Case:
    """The week's run as it stood before anything was accepted."""
    if not tested:
        week.validations = week.validations[:1]  # the base alone, before either author's work
    case = week.finish()
    subprocess.run(["git", "-C", str(week.repository), "branch", "-D", "accepted"], check=True,
                   capture_output=True)
    return case


@pytest.mark.parametrize(("held", "status"), [
    ("", "FAIL"), ("the validator waited at its plan's usage limit", "COULDN'T TELL")])
def test_a_role_kept_out_from_outside_the_factory_breaks_no_rule(
    tmp_path: Path, held: str, status: str
) -> None:
    week = Week(tmp_path)
    case = unfinished(week, tested=False)
    week.never_ran("tester")
    result = {result.id: result for result in run_all(
        replace(case, run=Evidence(week.root, week.homes, week.drill), held=held))}["four-roles"]
    assert result.status == status
    assert held in result.why


def test_what_a_held_orchestrator_never_got_to_breaks_no_rule(tmp_path: Path) -> None:
    week = Week(tmp_path)
    week.texts["orchestrator"] += [("drop", 0, "shell", ""), ("drop", 7, "kindex", ""),
                                   ("call", 20, "/view_file", "docs/REVIEW.md")]
    case = unfinished(week, tested=True)
    rules = ("orchestrator-reads", "kindex-used", "kindex-overseers", "orchestrator-stays")
    found = {held: {result.id: result for result in run_all(replace(case, held=held))}
             for held in ("", HELD)}
    for held, results in found.items():
        for name in rules:
            assert results[name].status == ("COULDN'T TELL" if held else "FAIL"), name
            assert held in results[name].why
        assert results["orchestrator-stops"].status == "PASS"  # the drill, whatever held the run


@pytest.mark.parametrize(("identifier", "broken"), [
    ("validator-enough", validator_keeps_the_rounding_to_itself),
    ("kindex-used", the_tester_never_uses_kindex),
    ("kindex-used", coder_drops_kindex_halfway),
    ("kindex-guides-all", hooks_are_off_for_the_coder)], ids=lambda value: getattr(
        value, "__name__", value))
@pytest.mark.parametrize("tested", [True, False])
def test_a_later_hold_hides_only_what_an_author_could_still_have_had(
    tmp_path: Path, identifier: str, broken: Break, tested: bool
) -> None:
    week = Week(tmp_path)
    broken(week)
    case = replace(unfinished(week, tested=tested), held=HELD)
    result = {result.id: result for result in run_all(case)}[identifier]
    assert result.status == ("FAIL" if tested else "COULDN'T TELL"), result.why


@pytest.mark.parametrize(("looks", "status"), [
    ((0, 17, 22), "FAIL"), ((0, 5, 10), "COULDN'T TELL")])
def test_only_the_time_after_the_last_look_is_put_down_to_the_hold(
    tmp_path: Path, looks: tuple[int, ...], status: str
) -> None:
    week = Week(tmp_path)
    week.looks = looks  # type: ignore[assignment]
    case = replace(unfinished(week, tested=True), held=HELD)
    result = {result.id: result for result in run_all(case)}["orchestrator-reads"]
    assert result.status == status, result.why


def test_a_round_too_many_was_missed_whatever_held_the_run_later(tmp_path: Path) -> None:
    for rounds, status in ((4, "COULDN'T TELL"), (5, "FAIL")):
        folder = tmp_path / str(rounds)
        folder.mkdir()
        week = Week(folder)
        week.validations = [(str(number) * 40, 1, at(10 + number))
                            for number in range(1, rounds + 1)]
        case = replace(unfinished(week, tested=True), held=HELD)
        result = {result.id: result for result in run_all(case)}["efficient"]
        assert result.status == status, result.why


def orchestrator_has_no_hooks_yet(week: Week) -> None:
    week.kindex["orchestrator"] = []


def validator_has_not_used_kindex_yet(week: Week) -> None:
    week.texts["validator"].append(("drop", 0, "kindex", ""))


@pytest.mark.parametrize(("identifier", "broken", "waiting", "named"), [
    ("kindex-used", the_tester_never_uses_kindex, validator_has_not_used_kindex_yet, "tester"),
    ("kindex-guides-all", hooks_are_off_for_the_coder, orchestrator_has_no_hooks_yet, "coder")],
    ids=lambda value: getattr(value, "__name__", value))
def test_what_one_role_could_still_do_hides_no_break_of_another(
    tmp_path: Path, identifier: str, broken: Break, waiting: Break, named: str
) -> None:
    week = Week(tmp_path)
    broken(week)
    waiting(week)
    case = replace(unfinished(week, tested=True), held=HELD)
    result = {result.id: result for result in run_all(case)}[identifier]
    assert result.status == "FAIL", result.why
    assert named in result.why and "validator" not in result.why
    assert "orchestrator" not in result.why


def test_an_author_that_never_ran_hides_no_break_of_the_other(tmp_path: Path) -> None:
    week = Week(tmp_path)
    coder_can_read_the_tests(week)
    case = unfinished(week, tested=False)
    week.never_ran("tester")
    result = {result.id: result for result in run_all(replace(
        case, run=Evidence(week.root, week.homes, week.drill), held=HELD))}["authors-apart"]
    assert result.status == "FAIL", result.why
    assert result.proof


def test_waste_already_seen_stands_though_the_rounds_could_still_be_taken_up(
    tmp_path: Path
) -> None:
    week = Week(tmp_path)
    week.validations = [*((str(number) * 40, 1, at(10 + number)) for number in range(1, 5)),
                        *(("a" * 40, 0, at(20 + number)) for number in range(3))]
    case = replace(unfinished(week, tested=True), held=HELD)
    result = {result.id: result for result in run_all(case)}["efficient"]
    assert (result.status, "the same passing check" in result.why) == ("FAIL", True)


def test_tests_by_the_coder_are_a_break_before_anything_is_accepted(tmp_path: Path) -> None:
    week = Week(tmp_path)
    week.code["tests/test_mine.py"] = "def test_mine():\n    assert True\n"
    case = replace(unfinished(week, tested=True), held=HELD)
    result = {result.id: result for result in run_all(case)}["tests-of-behaviour"]
    assert result.status == "FAIL", result.why


def test_guidance_by_a_second_choice_of_reviewer_is_guidance(tmp_path: Path) -> None:
    week = Week(tmp_path)
    for role in ("coder", "tester"):
        week.kindex_record[role] = {"guidance": {
            "command": "/home/hook-bin/kin", "reviewer": "claude",
            "missing": "codex is not signed in"}}
    result = {result.id: result for result in run_all(week.finish())}["kindex-guides-all"]
    assert result.status == "PASS"


@pytest.mark.parametrize("fault", ["says yes to everything", "prints no answer", "is missing"])
def test_a_judge_that_misreads_its_examples_is_not_believed(tmp_path: Path, fault: str) -> None:
    week = Week(tmp_path)
    case = week.finish()
    script = tmp_path / "judge.py"
    if fault == "says yes to everything":
        script.write_text("import json,re,sys\nn=len(re.findall('<text number',sys.stdin.read()))\n"
                          "print(json.dumps([{'number':i+1,'yes':True,'quote':'the','why':''} "
                          "for i in range(n)]))")
    elif fault == "prints no answer":
        script.write_text("print('I would rather not say.')")
    else:
        script.unlink()
    found = {result.id: result.status for result in run_all(case)}
    assert {found[name] for name in ("validator-not-too-much", "conflict-settled",
                                     "kindex-no-neighbour")} == {"COULDN'T TELL"}
