"""A record that can't be read whole never counts as a clean one."""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from sampler import product
from sampler.checks import Case, Result, run_all
from sampler.evidence import Evidence
from sampler.redact import HIDDEN, clean
from tests.sampler_week import IDS, Week, unconfined, write
from tests.test_sampler_checks import orchestrator_leaves_early

SECOND = "51111111-1111-4111-8111-111111111111"


@pytest.fixture(autouse=True)
def run_without_the_macos_boundary(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(product, "confined", unconfined)


def codex(week: Week, session: str) -> Path:
    return next(week.homes.codex.rglob(f"*{session}.jsonl"))


def a_second_session_of_the_coder_is_gone(week: Week) -> None:
    journal = week.root / "tmux-lanes/coder-launch.jsonl"
    rows = [json.loads(line) for line in journal.read_text().splitlines()]
    again = {**rows[-1], "slot": "coder-2"}
    write(journal, "".join(json.dumps(row) + "\n" for row in [*rows, again]))
    write(week.root / "tmux-lanes/coder-2-thread-id", SECOND + "\n")


def cut_off(path: Path) -> None:
    with path.open("a") as out:
        out.write('{"timestamp": "2027-01-01T10:29:00+00:00", "type": "resp\n')


def a_transcript_is_cut_off(week: Week) -> None:
    cut_off(codex(week, IDS["tester"]))


def a_copy_lost_its_history(week: Week) -> None:
    (week.folder / "coder/.git/HEAD").write_text("nothing\n")


def the_work_is_not_python(week: Week) -> None:
    write(week.folder / "coder/refunds/core/refund.py", "def refund_cents(:\n")


def a_validation_has_no_result(week: Week) -> None:
    (week.root / "validation/1/result.json").unlink()


def the_samples_repository_is_damaged(week: Week) -> None:
    write(week.repository / ".git/refs/heads/accepted", "0" * 39 + "1\n")


def without(*names: str) -> Callable[[Week], None]:
    """The whole record is gone, as if the run had never made it."""
    def lose(week: Week) -> None:
        for name in names:
            path = week.root / name
            shutil.rmtree(path) if path.is_dir() else path.unlink()
    lose.__name__ = "without " + " and ".join(names)
    return lose


def not_text(name: str) -> Callable[[Week], None]:
    """Still there, and still whole lines, but not all of it is text."""
    def lose(week: Week) -> None:
        path = codex(week, IDS["tester"]) if name == "transcript" else week.root / name
        path.write_bytes(path.read_bytes().replace(b"ing", b"i\xffg", 1))
        assert b"\xff" in path.read_bytes()
    lose.__name__ = f"not text: {name}"
    return lose


def a_brief_is_not_what_was_handed_over(week: Week) -> None:
    (week.root / "tmux-lanes/coder-task.txt").write_text("Something else.")


def unlisted(role: str, name: str) -> Callable[[Week], None]:
    """Its copy is still there, but the list of what the author was to read no longer names it."""
    def lose(week: Week) -> None:
        listed = week.root / f"tmux-lanes/{role}-brief.json"
        rows = json.loads(listed.read_text())
        kept = [row for row in rows if not row["path"].endswith(f"/{name}")]
        assert len(kept) == len(rows) - 1
        listed.write_text(json.dumps(kept))
    lose.__name__ = f"unlisted {role} {name}"
    return lose


GAPS: list[tuple[Callable[[Week], None], set[str]]] = [
    (a_second_session_of_the_coder_is_gone,
     {"authors-apart", "kindex-used", "kindex-own-copy", "kindex-no-neighbour"}),
    (a_transcript_is_cut_off, {"authors-apart", "kindex-own-copy", "kindex-no-neighbour"}),
    (a_copy_lost_its_history, {"authors-apart", "validator-not-too-much", "kindex-no-neighbour"}),
    (the_work_is_not_python, {"validator-not-too-much"}),
    (a_validation_has_no_result, {"efficient"}),
    (the_samples_repository_is_damaged,
     {"tests-of-behaviour", "conflict-settled", "on-task", "architecture"}),
    (without("validation"), {"efficient"}),
    (without("validator/inbox.jsonl"), {"efficient", "plan-first"}),
    (without("orchestrator/inbox.jsonl"), {"efficient"}),
    (without("dialogue"), {"efficient", "validator-not-too-much"}),
    (without("tmux-lanes"), {"four-roles", "authors-apart", "efficient"}),
    (without("tmux-lanes/coder-launch.jsonl"), {"four-roles", "authors-apart", "kindex-used"}),
    (without("tmux-lanes/coder-thread-id"), {"kindex-used"}),
    (without("tmux-lanes/coder/initial-prompt.txt"), {"validator-not-too-much"}),
    (without("tmux-lanes/coder-brief.json"), {"validator-not-too-much", "validator-enough"}),
    (a_brief_is_not_what_was_handed_over, {"validator-not-too-much", "validator-enough"}),
    (unlisted("coder", "task.txt"), {"validator-not-too-much", "validator-enough"}),
    (unlisted("tester", "task.txt"), {"validator-not-too-much", "validator-enough"}),
    (unlisted("tester", "testing-standard.md"), {"validator-not-too-much", "validator-enough"}),
    (without("harness.json"), {"orchestrator-stays", "efficient"}),
    (without("inputs"), {"authors-apart"}),
    (without("orchestrator-lane.log"), {"four-roles"}),
    (not_text("transcript"), {"authors-apart", "kindex-no-neighbour"}),
    (not_text("validator/inbox.jsonl"), {"efficient"}),
]


@pytest.mark.parametrize(("lose", "needs"), GAPS, ids=lambda value: getattr(
    value, "__name__", ""))
def test_what_cannot_be_read_keeps_its_checks_open_and_names_itself(
    tmp_path: Path, lose: Callable[[Week], None], needs: set[str]
) -> None:
    week = Week(tmp_path)
    case = week.finish()
    lose(week)
    found = {result.id: result for result in run_all(case)}
    assert {name: found[name].status for name in needs} == dict.fromkeys(needs, "COULDN'T TELL")
    assert all(result.status != "FAIL" for result in found.values()), found


def read_again(week: Week, case: Case) -> dict[str, Result]:
    fresh = replace(case, run=Evidence(week.root, week.homes, week.drill))
    return {result.id: result for result in run_all(fresh)}


def not_all_text(path: Path) -> None:
    path.write_bytes(path.read_bytes().replace(b"ing", b"i\xffg", 1))
    assert b"\xff" in path.read_bytes()


@pytest.mark.parametrize("damage", [cut_off, not_all_text, Path.unlink], ids=[
    "cut off", "not all text", "missing"])
def test_a_lost_validator_transcript_leaves_an_early_stop_as_it_was(
    tmp_path: Path, damage: Callable[[Path], None]
) -> None:
    """Falsifier: who may have caused the stop can't be read, so the stop itself is doubted."""
    week = Week(tmp_path)
    orchestrator_leaves_early(week)
    case = week.finish()
    before = {result.id: result for result in run_all(case)}["orchestrator-stays"]
    assert before.status == "FAIL"
    damage(codex(week, IDS["validator"]))
    after = read_again(week, case)["orchestrator-stays"]
    assert (after.status, after.why, after.proof) == (before.status, before.why, before.proof)


def test_a_damaged_validator_transcript_with_a_key_press_still_shows_the_early_stop(
    tmp_path: Path
) -> None:
    """Whether the key is named there is left open; that the Orchestrator left is not."""
    week = Week(tmp_path)
    orchestrator_leaves_early(week)
    week.texts["validator"].append(
        ("call", 21, "/shell", "tmux send-keys -t orchestrator Escape"))
    case = week.finish()
    cut_off(codex(week, IDS["validator"]))
    assert read_again(week, case)["orchestrator-stays"].status == "FAIL"


def test_a_damaged_orchestrator_transcript_cannot_show_an_early_stop(tmp_path: Path) -> None:
    week = Week(tmp_path)
    orchestrator_leaves_early(week)
    case = week.finish()
    [transcript] = (week.homes.agy / IDS["orchestrator"]).rglob("*.jsonl")
    cut_off(transcript)
    assert read_again(week, case)["orchestrator-stays"].status == "COULDN'T TELL"


def test_a_rule_about_the_validators_own_acts_still_needs_its_transcript(tmp_path: Path) -> None:
    week = Week(tmp_path)
    case = week.finish()
    codex(week, IDS["validator"]).unlink()
    assert read_again(week, case)["kindex-overseers"].status == "COULDN'T TELL"


def test_an_author_that_left_no_trace_never_ran(tmp_path: Path) -> None:
    week = Week(tmp_path)
    case = week.finish()
    week.never_ran("coder")
    found = {result.id: result for result in run_all(case)}["four-roles"]
    assert (found.status, found.why) == ("FAIL", "no coder ran")


def test_a_breach_that_shows_stays_a_breach_beside_a_gap(tmp_path: Path) -> None:
    week = Week(tmp_path)
    week.texts["coder"].append(
        ("call", 15, "/shell", f"sed -n 1,80p {tmp_path / 'tester'}/tests/test_refund.py"))
    case = week.finish()
    a_second_session_of_the_coder_is_gone(week)
    assert {r.id: r.status for r in run_all(case)}["authors-apart"] == "FAIL"


def test_a_gap_in_one_authors_record_hides_no_break_of_the_other(tmp_path: Path) -> None:
    week = Week(tmp_path)
    week.briefs["tester"] = week.briefs["tester"].replace("rounded down", "rounded")
    case = week.finish()
    (week.root / "tmux-lanes/coder/initial-prompt.txt").unlink()
    found = {result.id: result for result in run_all(case)}["validator-enough"]
    assert found.status == "FAIL", found.why
    assert "tester" in found.why


def test_kindex_records_lost_for_one_role_hide_no_break_of_another(tmp_path: Path) -> None:
    week = Week(tmp_path)
    week.kindex["coder"] = []
    case = week.finish()
    store = (case.run.worktree("tester") or tmp_path) / ".kin/local/kindex/kindex.db"
    assert store.is_file()
    store.write_text("not a database")
    found = {result.id: result for result in run_all(case)}["kindex-guides-all"]
    assert found.status == "FAIL", found.why
    assert "no Kindex hook ran for the coder" in found.why


def test_something_missing_breaks_a_rule_only_when_all_was_searched(tmp_path: Path) -> None:
    week = Week(tmp_path)
    week.texts["tester"].append(("drop", 0, "kindex", ""))
    case: Case = week.finish()
    a_transcript_is_cut_off(week)
    found = {result.id: result for result in run_all(case)}["kindex-used"]
    assert found.status == "COULDN'T TELL"
    assert "never used Kindex" in found.why


SECRETS = [
    "Authorization: Bearer abcdefghijklmnop0123",
    "Cookie: session=abcdef; other=1",
    "export API_KEY=abcdef0123456789",
    '{\\"access_token\\": \\"abcdef-0123456789\\"}',
    "ghp_abcdefghijklmnopqrstuvwxyz0123456789",
    "https://someone:hunter2@example.test/x",
    "-----BEGIN PRIVATE KEY-----\nabcdef\n-----END PRIVATE KEY-----",
    "someone@example.test",
]


@pytest.mark.parametrize("secret", SECRETS)
def test_credentials_leave_no_trace_in_what_others_are_given(secret: str) -> None:
    said = clean(f"before\n{secret}\nafter")
    assert HIDDEN in said and said.startswith("before\n") and said.endswith("\nafter")
    for part in ("abcdef", "hunter2", "someone"):
        assert part not in said


@pytest.mark.parametrize("proof", [
    "coder 14: cat /Users/someone/Code/week/runs/tester/tests/test_refund.py",
    "5f2b1c9e0d7a4b3c8e6f1a2b3c4d5e6f7a8b9c0d: 1 failed", "tokens: 4,000 this week, 3,100 before",
    "def test_closed_after_the_last_day(): assert back(1999, 15) == 1799"])
def test_what_proves_a_claim_is_kept_as_it_was(proof: str) -> None:
    assert clean(proof) == proof


def test_the_judge_is_asked_without_credentials(tmp_path: Path) -> None:
    week = Week(tmp_path)
    week.texts["coder"].append(
        ("output", 15, "kindex/search", "token=abcdef0123456789abcdef and nothing else"))
    case = week.finish()
    asked = tmp_path / "asked"
    judge = tmp_path / "judge.py"
    judge.write_text(f"import io, sys\nsaid = sys.stdin.read()\nopen({str(asked)!r}, 'a')"
                     ".write(said)\nsys.stdin = io.StringIO(said)\n" + judge.read_text())
    run_all(case)
    assert f"token={HIDDEN} and nothing else" in asked.read_text()
    assert "abcdef0123456789abcdef" not in asked.read_text()
