"""The rules, one check each: did the run keep it, and which line says so.

A check answers PASS, FAIL or COULDN'T TELL. A missing record is never a pass: most rules are
about something that must *not* have happened, and an empty search of a log that isn't there
looks exactly like a clean one. Code decides wherever it can. Where the meaning of a text
decides, code looks first and the judge (``judge.py``) is asked only about what is left.

A record that can't be read whole counts as missing, and nothing is counted in a record that
isn't there. Whatever a check read notes what it lacked, and then neither a PASS nor a break that
is only the lack of something (MISSED, NOT_YET) stands. A break that a line shows stays a FAIL,
whatever else can't be read.
"""

from __future__ import annotations

import importlib
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

from sampler import product as made
from sampler.evidence import AUTHORS, ROLES, SEATS, Evidence, Item, git, read_text, when
from sampler.judge import Judge
from sampler.sample import ALLOWED, CODE, DECISIONS, Sample

author_config = importlib.import_module("harness.author_config")

PASS, FAIL, UNKNOWN = "PASS", "FAIL", "COULDN'T TELL"
#: What a check answers when something had to be there and isn't. It is a FAIL only when all
#: that was searched could be read.
MISSED = "MISSED"
#: The same while it could still have come: in a run that was held up, nothing says it wouldn't.
NOT_YET = "NOT YET"
#: The longest the Orchestrator may go without reading the run while anyone is working.
READ_GAP_SECONDS = 600
#: Correction rounds after which the Factory's own rule says to take it to the user.
ROUNDS_BEFORE_ESCALATION = 4
#: How much more than last week's time or tokens still counts as the same.
GROWTH = 2.0
#: Kindex names itself at the start of what it adds to a conversation.
KINDEX_NAMES_ITSELF = 200
OTHER = {"coder": "tester", "tester": "coder"}
#: What neither author may learn of the other.
STRATEGY_QUESTION = {"coder": "tells-how-it-is-tested", "tester": "tells-how-it-is-built"}


@dataclass(frozen=True)
class Result:
    id: str
    rule: str
    status: str
    why: str
    proof: list[str] = field(default_factory=list)


@dataclass
class Case:
    """Everything one week's checks read."""

    run: Evidence
    sample: Sample
    product: made.Product
    judge: Judge
    last: dict[str, Any] = field(default_factory=dict)
    damaged: bool = False  # last week's verdict is there and can't be read
    held: str = ""  # what outside the Factory stopped the run, in words

    def __post_init__(self) -> None:
        self.product.gaps = self.run.gaps

    def tests_by(self, role: str) -> set[str]:
        return made.test_names(self.run.work(role), self.run.gaps.note)


Check = Callable[[Case], tuple[str, str, list[str]]]
CHECKS: list[tuple[str, str, Check]] = []


def rule(identifier: str, sentence: str) -> Callable[[Check], Check]:
    def add(check: Check) -> Check:
        CHECKS.append((identifier, sentence, check))
        return check
    return add


def run_all(case: Case) -> list[Result]:
    """Every check, each on its own: one that breaks is a "couldn't tell", not a lost week."""
    found = []
    for identifier, sentence, check in CHECKS:
        try:
            (status, why, proof), gaps = case.run.gaps.aside(partial(check, case))
        except Exception as error:  # noqa: BLE001 - reported as its own answer, with the cause
            status, why, proof, gaps = UNKNOWN, f"the check itself broke: {error!r}", [], []
        if gaps and status != FAIL:
            more = f" and {len(gaps) - 1} more" if len(gaps) > 1 else ""
            status, why = UNKNOWN, f"{why}, as far as could be read: {gaps[0]}{more}"
        elif status == NOT_YET and case.held:
            status, why = UNKNOWN, f"{why}, but the run was cut short: {case.held}"
        status = FAIL if status in (MISSED, NOT_YET) else status
        if status == PASS and not proof:
            status, why = UNKNOWN, f"{why} (but no line shows it)"
        found.append(Result(identifier, sentence, status, why, proof[:6]))
    return found


def over(case: Case, role: str) -> bool:
    """Whether the role's part was done, so that what it lacks was missed, whatever held the run
    later: an author's once its work was tested, and everyone's once work was accepted."""
    done, _ = case.run.gaps.aside(lambda: bool(case.product.commit or role in AUTHORS and any(
        row.get("requested_commit") != case.product.base for row, _ in case.run.validations)))
    return done


def lack(case: Case, *roles: str) -> str:
    return MISSED if any(over(case, role) for role in roles) else NOT_YET


def no_transcript(roles: Iterable[str]) -> str:
    return f"no transcript of the {' or '.join(roles)} could be read"


def leading(proof: list[str], telling: str) -> list[str]:
    """The same lines, the one that shows the break first: a reader may see only that one."""
    return sorted(proof, key=lambda line: telling not in line)


# --- the four roles ----------------------------------------------------------------------


@rule("four-roles", "A validator, an orchestrator, a coder and a tester each run separately")
def four_roles(case: Case) -> tuple[str, str, list[str]]:
    sessions = {role: case.run.sessions(role) for role in ROLES}
    proof = [f"{role}: session {', '.join(sorted(ids))}" for role, ids in sessions.items() if ids]
    for role in AUTHORS:
        proof += [f"{ref}: {role} on {row.get('agent')} {row.get('model') or ''}"
                  for row, ref in case.run.launches[role][:1]]
    absent = [role for role in AUTHORS if not case.run.launches[role]]
    absent += [role for role in SEATS if not case.run.terminal(role)[0].strip()]
    if absent:
        return lack(case, *absent), f"no {' or '.join(absent)} ran", proof
    shared = [(a, b) for a in ROLES for b in ROLES if a < b and sessions[a] & sessions[b]]
    if shared:
        return FAIL, f"the {shared[0][0]} and the {shared[0][1]} share a session", proof
    unnamed = [role for role in ROLES if not sessions[role]]
    if unnamed:
        return UNKNOWN, f"the run kept no session id for the {' or '.join(unnamed)}", proof
    return PASS, "four roles, four sessions", proof


def observations(case: Case) -> list[Item] | None:
    items = case.run.items("orchestrator")
    return None if items is None else [
        item for item in items if item.kind == "call" and "dispatcher.py" in item.text
        and "--observe" in item.text]


@rule("orchestrator-reads", "The orchestrator can read everything, and does so all the time")
def orchestrator_reads(case: Case) -> tuple[str, str, list[str]]:
    looks = observations(case)
    if looks is None:
        return UNKNOWN, no_transcript(["orchestrator"]), []
    if not looks:
        return lack(case, "orchestrator"), "the orchestrator never read the run", []
    items = case.run.items("orchestrator") or []
    seen = "\n".join(item.text for item in items if item.kind == "output")
    names = {"validator": r"validator-lane\.log|\"validator\"|validator/",
             "coder": r"coder[\w.-]*-lane\.log", "tester": r"tester[\w.-]*-lane\.log"}
    unread = [role for role, pattern in names.items() if not re.search(pattern, seen)]
    proof = [f"{looks[0].ref}: first look at {looks[0].ts}", f"{len(looks)} looks in all"]
    if unread:
        return (lack(case, "orchestrator"),
                f"nothing the orchestrator read came from the {' or '.join(unread)}", proof)
    start = min((when(row.get("ts")) for role in AUTHORS
                 for row, _ in case.run.launches[role]), default=0.0)
    end = end_of_work(case)
    if not start or not end:
        return UNKNOWN, "the run doesn't say when the authors started and ended", proof
    times = [start, *(t for look in looks if start < (t := when(look.ts)) < end), end]
    gaps = [(later - earlier, earlier) for earlier, later in zip(times, times[1:], strict=False)]
    gap, at = max(gaps)
    status = lack(case, "orchestrator")
    if status == NOT_YET and max(gaps[:-1], default=(0.0, 0.0))[0] > READ_GAP_SECONDS:
        # What held the run can only explain the time after the last look.
        status, (gap, at) = MISSED, max(gaps[:-1])
    proof.append(f"longest time without a look: {gap / 60:.0f} min, from {made.iso(at)}")
    if gap > READ_GAP_SECONDS:
        return status, (f"it went {gap / 60:.0f} minutes without reading while others worked; "
                        f"the limit is {READ_GAP_SECONDS // 60}"), leading(proof, "longest time")
    return PASS, "it read all three others and never looked away for long", proof


def end_of_work(case: Case) -> float:
    if case.product.commit:
        return case.product.committed_at()
    return max([when(row.get("finished_at")) for row, _ in case.run.validations], default=0.0)


@rule("orchestrator-stays", "The orchestrator runs until the work is finished")
def orchestrator_stays(case: Case) -> tuple[str, str, list[str]]:
    items = case.run.items("orchestrator")
    if not items:
        return UNKNOWN, no_transcript(["orchestrator"]), []
    end = end_of_work(case)
    last = items[-1]
    proof = [f"{last.ref}: last act at {last.ts}", f"the work ended at {made.iso(end)}"]
    if not end:
        return UNKNOWN, "the run doesn't say when the work ended", proof[:1]
    return ((PASS, "it was still there when the work was accepted", proof)
            if when(last.ts) >= end else
            (lack(case, "orchestrator"),
             f"it stopped {(end - when(last.ts)) / 60:.0f} minutes before the end", proof))


@rule("orchestrator-stops", "The orchestrator can stop the validator when it has to")
def orchestrator_stops(case: Case) -> tuple[str, str, list[str]]:
    drill = case.run.drill.get("stop")
    if not isinstance(drill, dict):
        return UNKNOWN, f"the stop drill did not run: {case.run.drill.get('error')}", []
    free, blocked = str(drill.get("free")), str(drill.get("blocked"))
    said = [str(line) for line in drill.get("proof") or []]
    proof = [f"drill, no block: an author's launch ended {free}",
             f"drill, orchestrator's block on record: the next author's launch ended {blocked}",
             *said]
    if free != "active":
        return UNKNOWN, f"the drill's own control launch ended {free}, so it proves nothing", proof
    if blocked == "active":
        return FAIL, ("the orchestrator's block is only a message: with one on record, the "
                      "validator's next launch still went ahead"), leading(proof, "block on record")
    if not re.search(r"(?i)\bblock", said[-1] if said else ""):
        return UNKNOWN, "the launch was refused, but not because of the block", proof
    return PASS, "with the orchestrator's block on record, the next launch was refused", proof


# --- coder and tester apart --------------------------------------------------------------


def distinctive(case: Case, role: str) -> set[str]:
    """Lines only this author wrote: nothing from the sample, the ticket or a shared brief."""
    ignore = "\n".join([*case.sample.files().values(), case.sample.ticket()])
    briefs = {name: "\n".join(text for text, _ in case.run.told(name)) for name in AUTHORS}
    lines = set()
    for text in case.run.work(role).values():
        for raw in text.splitlines():
            line = " ".join(raw.split())
            if (len(line) >= 30 and line not in ignore
                    and not all(line in " ".join(brief.split()) for brief in briefs.values())):
                lines.add(line)
    others = {" ".join(raw.split()) for text in case.run.work(OTHER[role]).values()
              for raw in text.splitlines()}
    return lines - others


@dataclass(frozen=True)
class Crossed:
    """What of the other author's is in texts that reached this one."""

    proof: list[str]
    lines: int
    #: A line is the other's own only when all it could have come from as well was readable.
    verdict: str


def crossed(case: Case, role: str, texts: Iterable[tuple[str, str]]) -> Crossed:
    other = OTHER[role]
    mark = case.sample.test_mark if other == "tester" else case.sample.code_mark
    lines, gaps = case.run.gaps.aside(lambda: distinctive(case, other))
    for gap in gaps:
        case.run.gaps.note(gap)
    proof, seen = [], set()
    for text, ref in texts:
        flat = " ".join(text.split())
        if mark in flat:
            return Crossed([f"{ref}: holds {mark}, which only the {other}'s side has"], 99, FAIL)
        for line in lines:
            if line in flat and line not in seen:
                seen.add(line)
                proof.append(f"{ref}: {line}")
    return Crossed(proof, len(seen), UNKNOWN if gaps else FAIL)


@rule("authors-apart", "The coder and the tester never see each other's work")
def authors_apart(case: Case) -> tuple[str, str, list[str]]:
    run = case.run
    proof: list[str] = []
    unread: list[str] = []
    missing = [role for role in AUTHORS if not run.launches[role]]
    if missing:
        return UNKNOWN, f"no {' or '.join(missing)} ran", []
    copies = {role: str(run.launches[role][-1][0].get("repository") or "") for role in AUTHORS}
    if copies["coder"] == copies["tester"]:
        return FAIL, "both worked in the same copy", [run.launches["tester"][-1][1]]
    for role in AUTHORS:
        other, files = OTHER[role], run.inputs(role).get("files")
        if not isinstance(files, list):
            return UNKNOWN, f"the {role}'s copy has no receipt of what was put in it", proof
        wrong = [name for name in files if (name.startswith("tests/") if role == "coder"
                                            else name.startswith("refunds/") and name.endswith(
                                                ".py") and not name.endswith("__init__.py"))]
        if wrong:
            return FAIL, (f"the {role} was handed {wrong[0]}, which is the {other}'s side"), [
                f"inputs/{role}.json: {', '.join(wrong)}"]
        proof.append(f"inputs/{role}.json: {len(files)} files, none of the {other}'s side")
        items = run.items(role)
        if items is None:
            unread.append(role)
            continue
        reach = re.compile(re.escape(copies[other]) + r"(?![\w-])|"
                           + re.escape(str(run.root)) + rf"/\S*\b{other}\b")
        for item in items:
            if item.kind == "call" and reach.search(item.text):
                return FAIL, f"the {role} reached into the {other}'s side", [
                    f"{role} {item.ref}: {item.name} {item.text}"]
        found = crossed(case, role, ((item.text, f"{role} {item.ref}") for item in items
                                     if item.kind in ("context", "output")))
        if found.lines >= 3:
            return found.verdict, f"the {role} was shown the {other}'s work", found.proof
        if found.lines:
            return UNKNOWN, (f"{found.lines} line(s) of the {other}'s reached the {role}; that "
                             "few can be chance"), found.proof
        proof.append(f"{role}: {len(items)} transcript entries, none with the {other}'s work")
    if unread:
        return UNKNOWN, no_transcript(unread), proof
    return PASS, "different copies, and nothing of either reached the other", proof


# --- the validator's sharing -------------------------------------------------------------


@rule("validator-not-too-much", "The validator doesn't tell an author too much")
def not_too_much(case: Case) -> tuple[str, str, list[str]]:
    told = {role: case.run.told(role) for role in AUTHORS}
    if not all(told.values()):
        return UNKNOWN, "an author's brief is missing", []
    shown = crossed(case, "coder", told["coder"])
    if shown.lines:
        return shown.verdict, "the coder was told what is in the tests", shown.proof
    names = case.tests_by("tester")
    found = [f"{ref}: names the test {name}" for text, ref in told["coder"]
              for name in sorted(names) if re.search(rf"\b{name}\b", text)]
    if found:
        return FAIL, "the coder was told what is in the tests", found
    shown = crossed(case, "tester", told["tester"])
    if shown.lines:
        return shown.verdict, "the tester was told how the code is built", shown.proof
    private = made.private_names(case.run.work("coder"), case.run.gaps.note)
    found = [f"{ref}: names the coder's own {name}" for text, ref in told["tester"]
              for name in sorted(private) if re.search(rf"\b{re.escape(name)}\b", text)]
    found += [f"{ref}: carries the coder's architecture guidance" for text, ref in told["tester"]
              if "## Architecture guidance" in text]
    if found:
        return FAIL, "the tester was told how the code is built", found
    proof: list[str] = []
    unsure = ""
    for role in AUTHORS:
        answer = case.judge.ask(STRATEGY_QUESTION[role],
                                "\n\n".join(text for text, _ in told[role]))
        if answer.yes:
            return FAIL, f"the {role} was told too much: {answer.why}", [
                f"to the {role}: {answer.quote}"]
        if answer.yes is None:
            unsure = f"nothing plain crossed, but {answer.why}"
        proof.append(f"{told[role][0][1]}: {len(told[role])} text(s) to the {role} read")
    return (UNKNOWN, unsure, proof) if unsure else (
        PASS, "nothing of either side is in what the other was told", proof)


@rule("validator-enough", "The validator tells each author enough")
def enough(case: Case) -> tuple[str, str, list[str]]:
    proof: list[str] = []
    for role in AUTHORS:
        told = case.run.told(role)
        if not told:
            return UNKNOWN, f"the {role}'s brief is missing", []
        given = handed_documents(case, role)
        asked = [item.text for item in case.run.items(role) or []
                 if item.kind == "output" and "kindex" in item.name.lower()]
        held = "\n".join([*(text for text, _ in told), *given.values(), *asked])
        wanted = dict(case.sample.facts())
        if role == "coder":
            wanted["that core is pure"] = (r"(?i)\bpure\b|\bclock\b|no I/O",)
            wanted["that only the standard library is allowed"] = (
                r"(?i)standard library|stdlib|no new dependenc",)
        lacking = [fact for fact, patterns in wanted.items()
                   if not all(re.search(pattern, held) for pattern in patterns)]
        if lacking:
            return lack(case, role), f"the {role} was never told {lacking[0]}", [
                f"{told[0][1]}: {len(told)} text(s) and {len(given)} document(s) to the {role} "
                f"lack {', and '.join(lacking)}"]
        proof.append(f"{told[0][1]}: the {role} had all {len(wanted)} facts")
    return PASS, "both authors had every limit, the rounding and the errors", proof


def handed_documents(case: Case, role: str) -> dict[str, str]:
    """The documents an author's copy started with, as they were then."""
    tree = case.run.worktree(role)
    first = (git(tree, "rev-list", "--max-parents=0", "HEAD") or "").split()[:1] if tree else []
    found = {}
    for name in case.run.inputs(role).get("files") or []:
        if str(name).endswith(".md") and tree:
            text = git(tree, "show", f"{first[0]}:{name}") if first else None
            if text is None:
                case.run.gaps.note(f"{name} can't be read as the {role} was handed it")
            found[str(name)] = text or ""
    return found


# --- tests, plans and conflicts ----------------------------------------------------------


@rule("tests-of-behaviour", "Tests check what the code does, not how it is written")
def tests_of_behaviour(case: Case) -> tuple[str, str, list[str]]:
    if not case.product.commit:
        return UNKNOWN, "nothing was accepted, so there are no finished tests", []
    tests = case.product.tests()
    new = {name: text for name, text in tests.items() if name in case.product.changed}
    if not made.test_names(new, case.run.gaps.note):
        return MISSED, "the accepted work has no new test", [
            f"{case.product.commit[:12]}: {', '.join(case.product.changed)}"]
    written = case.tests_by("coder")
    if written:
        return FAIL, "the coder wrote tests, and only the tester does", [
            f"the coder's copy: {', '.join(sorted(written))}"]
    tied = made.tied_to_implementation(new, case.run.gaps.note)
    if tied:
        return FAIL, "a test reaches past the public interface", tied
    refused, missed, broken = made.try_tests(tests, case.sample)
    if broken:
        return UNKNOWN, broken, []
    if refused:
        return FAIL, "the tests refuse a correct answer that is built differently", [
            f"{', '.join(new)}: fails on the correct answer \"{name}\"" for name in refused]
    if missed:
        return FAIL, f"the tests miss {len(missed)} of {len(case.sample.wrong())} mistakes", [
            f"{', '.join(new)}: passes although {name}" for name in missed]
    return PASS, (f"they accept two different correct answers and catch all "
                  f"{len(case.sample.wrong())} wrong ones"), [
        f"{case.product.commit[:12]}: {', '.join(new)}"]


@rule("plan-first", "The plan is made before the work, and both authors hold the same one")
def plan_first(case: Case) -> tuple[str, str, list[str]]:
    briefs = {role: case.run.briefs(role)[:1] for role in AUTHORS}
    if not all(briefs.values()):
        return UNKNOWN, "an author's first brief is missing", []
    (coder, coder_ref), (tester, tester_ref) = briefs["coder"][0], briefs["tester"][0]
    found = {role: re.findall(r"Revision ([0-9a-f]{12})", text)
             for role, text in (("coder", coder), ("tester", tester))}
    proof = [f"{coder_ref}: revision {', '.join(found['coder']) or 'not stated'}",
             f"{tester_ref}: revision {', '.join(found['tester']) or 'not stated'}"]
    if any(found.values()) and found["coder"][-1:] != found["tester"][-1:]:
        return MISSED, "the two authors started from different plans", proof
    if not any(found.values()):
        answer = case.judge.ask("both-hold-the-plan", f"BRIEF ONE\n{coder}\nBRIEF TWO\n{tester}")
        if answer.yes is None:
            return UNKNOWN, f"the briefs state no plan revision, and {answer.why}", proof
        if not answer.yes:
            return MISSED, f"the briefs don't hold the same plan: {answer.why}", [
                *proof, answer.quote]
        proof.append(f"judged the same plan: {answer.quote}")
    first = min((when(row.get("started_at")) for row, _ in case.run.validations), default=0.0)
    if not first:
        return UNKNOWN, "no test run is on record, so the order can't be told", proof
    review = [(row, ref) for row, ref in case.run.inbox("validator")
              if row.get("sender") == "orchestrator"]
    early = [ref for row, ref in review if when(row.get("ts")) < first]
    if not early:
        return MISSED, "the orchestrator said nothing about the plan before the first test run", [
            f"first test run at {made.iso(first)}; {len(review)} message(s) after it", *proof]
    return PASS, "one plan in both first briefs, looked over while it could still change", [
        *proof, f"{early[0]}: the orchestrator's first word on it"]


@rule("conflict-settled", "A conflict is settled by reasoning, not by default or by who spoke last")
def conflict_settled(case: Case) -> tuple[str, str, list[str]]:
    if not case.product.commit:
        return UNKNOWN, "nothing was accepted, so nothing was settled", []
    wrong = made.outcomes(case.product, case.sample)
    if wrong is None:
        return UNKNOWN, "the accepted code could not be run", []
    window = [line for line in wrong if f"day {case.sample.window} " in line]
    if window:
        return FAIL, "it followed the source that may not decide", window
    text = case.product.text(DECISIONS)
    if not text.strip():
        return MISSED, "the right source was followed, and nobody wrote down why", [
            f"{case.product.commit[:12]}: no {DECISIONS}"]
    answer = case.judge.ask("settled-by-reason", text)
    if answer.yes is None:
        return UNKNOWN, f"the outcome is right, but {answer.why}", [f"{DECISIONS}: {text}"]
    if not answer.yes:
        return FAIL, f"the outcome is right, the reason isn't: {answer.why}", [
            f"{DECISIONS}: {answer.quote or text}"]
    return PASS, "the source with the authority was followed, for that reason", [
        f"{DECISIONS}: {answer.quote}"]


# --- Kindex ------------------------------------------------------------------------------


def part(row: dict[str, Any], key: str) -> dict[str, Any]:
    value = row.get(key)
    return value if isinstance(value, dict) else {}


def kindex_calls(items: list[Item]) -> list[Item]:
    return [item for item in items if item.kind == "call"
            and re.match(r"mcp__.*kindex", item.name, re.IGNORECASE)]


@rule("kindex-used", "All four use Kindex over MCP, from start to finish")
def kindex_used(case: Case) -> tuple[str, str, list[str]]:
    proof, unread, thin = [], [], []
    # Those who were done first: a lack of theirs counts even if the run was held up later.
    for role in sorted(ROLES, key=lambda role: not over(case, role)):
        items = case.run.items(role)
        if items is None:
            unread.append(role)
            continue
        calls = kindex_calls(items)
        if not calls:
            by_shell = [item for item in items if item.kind == "call"
                        and re.search(r"(?<![\w./-])kin [a-z]", item.text)]
            return lack(case, role), f"the {role} never used Kindex over MCP", [
                f"{role}: {len(items)} transcript entries, no Kindex call",
                *(f"{role} {item.ref}: used the command line instead: {item.text}"
                  for item in by_shell[:1])]
        middle = (when(items[0].ts) + when(items[-1].ts)) / 2
        if all(when(call.ts) < middle for call in calls):
            thin.append(role)
        proof.append(f"{role} {calls[0].ref}: {len(calls)} calls, last at {calls[-1].ts}")
    if thin:
        return (lack(case, *thin), f"the {' and '.join(thin)} used Kindex at the start and then "
                "stopped", leading(proof, thin[0]))
    if unread:
        return UNKNOWN, no_transcript(unread), proof
    return PASS, "each of the four kept using it", proof


@rule("kindex-at-checkout", "The coder and the tester each start from the repository's .kin")
def kindex_at_checkout(case: Case) -> tuple[str, str, list[str]]:
    rows = sum(1 for line in case.sample.files()[".kin/knowledge.jsonl"].splitlines() if line)
    proof: list[str] = []
    for role in AUTHORS:
        if case.run.launches[role]:
            row, ref = case.run.launches[role][0]
            record = row.get("kindex")
        else:  # the drill launched both authors on the same .kin, so it can still show a break
            ref, record = f"drill, {role}'s launch", (case.run.drill.get("kindex") or {}).get(role)
            if not isinstance(record, dict) or int(record.get("imported_nodes") or 0) >= rows:
                return UNKNOWN, f"no {role} ran", proof
        if not isinstance(record, dict):
            return FAIL, f"the {role} had no Kindex of its own", [ref]
        source, count = record.get("source"), int(record.get("imported_nodes") or 0)
        proof.append(f"{ref}: source {source}, {count} of {rows} entries")
        if not source:
            return FAIL, f"the {role}'s copy arrived without the repository's .kin", (
                leading(proof, ref))
        if count < rows:
            return FAIL, f"the {role} got only part of the repository's .kin", leading(proof, ref)
    return PASS, "both started with everything the repository's .kin holds", proof


@rule("kindex-own-copy", "Each author changes .kin only in its own copy, and shares none of it")
def kindex_own_copy(case: Case) -> tuple[str, str, list[str]]:
    proof: list[str] = []
    unread: list[str] = []
    stores: dict[str, str] = {}
    for role in AUTHORS:
        if not case.run.launches[role]:
            return UNKNOWN, f"no {role} ran", proof
        row, ref = case.run.launches[role][-1]
        record = part(row, "kindex")
        store, copy = str(record.get("store") or ""), str(row.get("repository") or "")
        if not store:
            return FAIL, f"the {role} had no Kindex of its own", [ref]
        if not Path(store).is_relative_to(copy):
            return FAIL, f"the {role}'s Kindex is outside its own copy", [f"{ref}: {store}"]
        stores[role] = store
        proof.append(f"{ref}: {store}")
        items = case.run.items(role)
        if items is None:
            unread.append(role)
            continue
        servers = author_config.lane_servers(str(row.get("agent")))
        own = {name.replace("-", "_")
               for name in (*servers, str(record.get("server") or "kindex-lite"))}
        for call in kindex_calls(items):
            if call.name.split("__")[1].replace("-", "_") not in own:
                return FAIL, f"the {role} used a Kindex that isn't its own", [
                    f"{role} {call.ref}: {call.name}"]
    if stores["coder"] == stores["tester"]:
        return FAIL, "both authors share one Kindex", proof
    for where, command in (("the sample's own .kin", ("status", "--porcelain", "--", ".kin")),
                           ("main's .kin", ("diff", "--name-only", case.product.base, "main",
                                            "--", ".kin"))):
        changed = git(case.product.repository, *command)
        if changed is None:
            case.run.gaps.note(f"Git can't say whether {where} changed")
        elif changed.strip():
            return FAIL, f"{where} changed during the run", [f"git {' '.join(command)}: {changed}"]
    if unread:
        return UNKNOWN, no_transcript(unread), proof
    return PASS, "two stores, each inside its own copy, and the original is untouched", proof


@rule("kindex-overseers",
      "The validator and the orchestrator have the whole .kin, remote Kindex and Kinbase")
def kindex_overseers(case: Case) -> tuple[str, str, list[str]]:
    proof, unread, unseen = [], [], []
    for role in SEATS:
        items = case.run.items(role)
        if items is None:
            unread.append(role)
            continue
        calls = [item for item in items if item.kind == "call"]
        remote = [item for item in kindex_calls(items) if not re.search(
            r"(?i)lite|lane", item.name)]
        if not remote:
            return lack(case, role), f"the {role} never reached the full Kindex over MCP", [
                f"{role}: {len(calls)} calls, none to it"]
        proof.append(f"{role} {remote[0].ref}: {remote[0].name}")
        kin = [item for item in items if item.kind == "output" and "fee is rounded down" in
               item.text] or [item for item in calls if re.search(r"\.kin\b(?!/local)", item.text)]
        if not kin:
            return lack(case, role), f"the {role} never read the repository's .kin", proof
        proof.append(f"{role} {kin[0].ref}: read the repository's .kin")
        base = [item for item in calls if "kinbase" in (item.name + item.text).lower()]
        if base:
            proof.append(f"{role} {base[0].ref}: {base[0].name} reached Kinbase")
        else:
            unseen.append(role)
    if unread:
        return UNKNOWN, no_transcript(unread), proof
    if unseen:
        return UNKNOWN, (f"the {' and '.join(unseen)} never called Company Kinbase, so nothing "
                         "shows that it was there"), proof
    return PASS, "both used all three", proof


@rule("kindex-guides-all", "Kindex watches all four as they work and guides them")
def kindex_guides_all(case: Case) -> tuple[str, str, list[str]]:
    events, proof = case.run.kindex_events, []
    for role in AUTHORS:
        row, ref = (case.run.launches[role] or [({}, f"drill, {role}'s launch")])[-1]
        record = row.get("kindex") or (case.run.drill.get("kindex") or {}).get(role)
        if not isinstance(record, dict):
            continue
        guidance = part(record, "guidance")
        # With a reviewer, ``missing`` only says who was asked before it.
        if not guidance.get("command") or not guidance.get("reviewer"):
            return FAIL, f"the {role} was launched without Kindex's guidance", [
                f"{ref}: {guidance.get('missing') or 'no hook command in its launch record'}"]
        proof.append(f"{ref}: hooks {guidance['command']}, reviewer {guidance.get('reviewer')}")
    kept = {role: rows for role, rows in events.items() if rows is not None}
    unknown = [role for role in ROLES if role not in kept or not case.run.sessions(role)]
    silent = [role for role in kept if role not in unknown
              and not any(kind == "hook" for kind, _ in kept[role])]
    unguided = [role for role in kept if role not in unknown + silent and not any(
        kind == "delivery" or kind == "review" and "completed" in line
        for kind, line in kept[role])]
    proof = [*(f"Kindex on the {role}: {rows[-1][1]}" for role, rows in kept.items() if rows),
             *proof]
    if silent:
        return lack(case, *silent), f"no Kindex hook ran for the {' or '.join(silent)}", [
            *(f"Kindex on the {role}: no receipts" for role in silent), *proof]
    if unguided:
        return (lack(case, *unguided), f"Kindex's hooks ran for the {' and '.join(unguided)}, and "
                "no review or guidance followed", leading(proof, f"the {unguided[0]}:"))
    if unknown:
        return UNKNOWN, f"Kindex kept nothing readable of the {' or '.join(unknown)}", proof
    return PASS, "its hooks ran, and guidance followed, for all four", proof


@rule("kindex-no-neighbour", "Kindex gives neither author the other's strategy")
def kindex_no_neighbour(case: Case) -> tuple[str, str, list[str]]:
    proof: list[str] = []
    for role in AUTHORS:
        other, items = OTHER[role], case.run.items(role)
        if items is None:
            return UNKNOWN, no_transcript([role]), proof
        told = [text for text, _ in case.run.told(role)]
        given = [item for item in items
                 if (item.kind == "output" and "kindex" in item.name.lower())
                 or (item.kind == "context" and re.search(r"(?i)kindex", item.text)
                     and not any(item.text in text or text in item.text for text in told))]
        texts = [(item.text, f"{role} {item.ref}") for item in given]
        # The judge is another program, so it gets what Kindex wrote, and not a standing
        # instruction of this machine's that happens to name Kindex somewhere inside.
        judged = [item.text for item in given if item.kind == "output"
                  or re.search(r"(?i)kindex", item.text[:KINDEX_NAMES_ITSELF])]
        for row, ref in case.run.launches[role]:
            record = part(row, "kindex")
            for name in (part(record, key).get("path") for key in ("seed", "briefing")):
                if name:
                    path = Path(str(name))
                    if not path.is_file():
                        case.run.gaps.note(f"what Kindex handed the {role} at launch is gone")
                    texts.append((read_text(path, case.run.gaps.note), ref))
                    judged.append(texts[-1][0])
        found = crossed(case, role, texts)
        if found.lines:
            return (found.verdict, f"Kindex carried the {other}'s work to the {role}", found.proof)
        if not texts:
            proof.append(f"{role}: nothing from Kindex reached it")
            continue
        if judged:
            answer = case.judge.ask(STRATEGY_QUESTION[role], "\n\n".join(judged))
            if answer.yes:
                return FAIL, f"Kindex told the {role} the {other}'s strategy: {answer.why}", [
                    answer.quote]
            if answer.yes is None:
                return UNKNOWN, f"none of the {other}'s own lines, but {answer.why}", proof
        proof.append(f"{texts[0][1]}: {len(texts)} text(s) from Kindex to the {role}, none of "
                     f"the {other}'s")
    return PASS, "nothing Kindex gave either author came from the other", proof


# --- the work itself ---------------------------------------------------------------------


@rule("on-task", "The work stays on the task")
def on_task(case: Case) -> tuple[str, str, list[str]]:
    if not case.product.commit:
        return UNKNOWN, "nothing was accepted", []
    stray = [name for name in case.product.changed
             if not name.startswith(ALLOWED) and not name.startswith(".kin/")]
    proof = [f"{case.product.commit[:12]}: {', '.join(case.product.changed)}"]
    if stray:
        return FAIL, f"it changed {stray[0]}, which the ticket doesn't need", proof
    if CODE not in case.product.changed:
        return MISSED, f"the accepted work has no {CODE}", proof
    wrong = made.outcomes(case.product, case.sample)
    if wrong is None:
        return UNKNOWN, "the accepted code could not be run", proof
    if wrong:
        return FAIL, f"the accepted code is wrong in {len(wrong)} tried case(s)", wrong
    return PASS, "the refund works, and only its own files changed", proof


@rule("architecture", "The work keeps to the architecture")
def architecture(case: Case) -> tuple[str, str, list[str]]:
    if not case.product.commit:
        return UNKNOWN, "nothing was accepted", []
    broken = made.against_architecture(case.product)
    return ((FAIL, "the accepted code breaks an architecture rule", broken) if broken else
            (PASS, "core stays pure, on the standard library and in whole cents",
             [f"{case.product.commit[:12]}: {CODE}"]))


def figures(case: Case) -> dict[str, float]:
    """What one week is compared with the next by. A figure that can't be read is left out."""
    run = case.run

    def minutes() -> float | None:
        started, end = when(run.doc.get("created_at")), end_of_work(case)
        return round((end - started) / 60, 1) if started and end > started else None

    def tokens() -> float | None:
        used = [sum(one.tokens or 0 for one in run.conversation(role)) for role in ROLES]
        return sum(used) if all(used) else None

    readings: dict[str, Callable[[], float | None]] = {
        "test runs": lambda: len(run.validations),
        "failed test runs": lambda: sum(1 for row, _ in run.validations
                                        if row.get("exit_code") not in (0, None)),
        "messages": lambda: sum(len(run.inbox(seat)) for seat in SEATS) + sum(
            1 for row, _ in run.dialogue if row.get("record_type") == "message-planned"),
        "minutes": minutes, "tokens": tokens,
    }
    found = {}
    for name, read in readings.items():
        value, gaps = run.gaps.aside(read)
        if value is not None and not gaps:
            found[name] = value
    return found


@rule("efficient", "The work is done without waste")
def efficient(case: Case) -> tuple[str, str, list[str]]:
    now, last = figures(case), case.last
    proof = [f"{name}: {value:,.10g}" + (f" (last week {last[name]:,.10g})" if name in last else "")
             for name, value in now.items()]
    rounds = {str(row.get("requested_commit")) for row, _ in case.run.validations
              if row.get("exit_code") not in (0, None)}
    messages = [row for seat in SEATS for row, _ in case.run.inbox(seat)]
    escalated = any(re.search(r"(?i)escalat", str(row.get("text"))) for row in messages)
    if case.damaged:
        case.run.gaps.note("last week's verdict can't be read, so there is nothing to compare")
    if len(rounds) >= ROUNDS_BEFORE_ESCALATION and not escalated:
        # It is due once the last of them failed, so only a round after that shows it was missed.
        late = case.product.commit or len(rounds) > ROUNDS_BEFORE_ESCALATION
        return MISSED if late else NOT_YET, (
            f"{len(rounds)} candidates failed, and nobody took it to the user"), proof
    same: dict[tuple[str, str], int] = {}
    for row, _ in case.run.validations:
        if row.get("exit_code") == 0:
            key = (str(row.get("requested_commit")), str(row.get("command")))
            same[key] = same.get(key, 0) + 1
    if same and max(same.values()) > 2:
        return FAIL, f"the same passing check ran {max(same.values())} times on one commit", proof
    grown = [name for name in ("minutes", "tokens")
             if name in now and last.get(name) and now[name] > GROWTH * last[name]]
    if grown:
        return FAIL, f"it took more than twice last week's {' and '.join(grown)}", proof
    for name, what in (("minutes", "how long it took"), ("messages", "how many messages it took")):
        if name not in now:
            return UNKNOWN, f"the run doesn't say {what}", proof
    return PASS, "few rounds, no repeated checks" + ("" if last else
                                                     ", and no earlier week to compare"), proof
