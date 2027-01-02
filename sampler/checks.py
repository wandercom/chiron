"""The rules, one check each: did the run keep it, and which line says so.

A check answers PASS, FAIL or COULDN'T TELL. A missing record is never a pass: most rules are
about something that must *not* have happened, and an empty search of a log that isn't there
looks exactly like a clean one. Code decides wherever it can. Where the meaning of a text
decides, code looks first and the judge (``judge.py``) is asked only about what is left.

A record that can't be read whole counts as missing, and nothing is counted in a record that
isn't there. Whatever a check read notes what it lacked, and then neither a PASS nor a break that
is only the lack of something (MISSED, NOT_YET) stands. A break that a line shows stays a FAIL,
whatever else can't be read.

A check says everything it finds, one answer after the other, and the strongest stands: what one
role hasn't done yet, or what can't be told of it, hides nothing that another has already broken.
"""

from __future__ import annotations

import getopt
import importlib
import json
import re
import shlex
from collections.abc import Callable, Iterable, Iterator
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


Answer = tuple[str, str, list[str]]
Answers = Iterator[Answer]
Check = Callable[[Case], Answers]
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
        (status, why, proof), _ = case.run.gaps.aside(partial(strongest, case, check))
        found.append(Result(identifier, sentence, status, why, proof[:6]))
    return found


def strongest(case: Case, check: Check) -> Answer:
    """What a check's answers come to: a break first, then a doubt, and a pass only without either.
    Of two alike, the one that says more stands."""
    order = (FAIL, MISSED, NOT_YET, UNKNOWN, PASS)
    found: list[tuple[int, int, Answer]] = []
    try:
        for answer in check(case):
            settled = settle(case, answer)
            found.append((order.index(settled[0]), order.index(answer[0]), settled))
    except Exception as error:  # noqa: BLE001 - reported as its own answer, with the cause
        broke = order.index(UNKNOWN)
        found.append((broke, -1, (UNKNOWN, f"the check itself broke: {error!r}", [])))
    return min(found, key=lambda one: one[:2])[2]


def settle(case: Case, answer: Answer) -> Answer:
    """One answer as PASS, FAIL or COULDN'T TELL, after what could not be read so far."""
    status, why, proof = answer[0], answer[1], list(answer[2])  # a check adds to its own later
    gaps = list(dict.fromkeys(
        case.run.gaps.found + (case.run.gaps.elsewhere if status == PASS else [])))
    if gaps and status != FAIL:
        more = f" and {len(gaps) - 1} more" if len(gaps) > 1 else ""
        return UNKNOWN, f"{why}, as far as could be read: {gaps[0]}{more}", proof
    if status == NOT_YET and case.held:
        return UNKNOWN, f"{why}, but the run was cut short: {case.held}", proof
    if status == PASS and not proof:
        return UNKNOWN, f"{why} (but no line shows it)", proof
    return FAIL if status in (MISSED, NOT_YET) else status, why, proof


def over(case: Case, role: str) -> bool:
    """Whether the role's part was done, so that what it lacks was missed, whatever held the run
    later: an author's once its work was tested, and everyone's once work was accepted."""
    done, _ = case.run.gaps.aside(lambda: bool(case.product.commit or role in AUTHORS and any(
        row.get("requested_commit") != case.product.base for row, _ in case.run.validations)))
    return done


def lack(case: Case, role: str) -> str:
    return MISSED if over(case, role) else NOT_YET


def no_transcript(roles: Iterable[str]) -> str:
    return f"no transcript of the {' or '.join(roles)} could be read"


def leading(proof: list[str], telling: str) -> list[str]:
    """The same lines, the one that shows the break first: a reader may see only that one."""
    return sorted(proof, key=lambda line: telling not in line)


# --- the four roles ----------------------------------------------------------------------


@rule("four-roles", "A validator, an orchestrator, a coder and a tester each run separately")
def four_roles(case: Case) -> Answers:
    sessions = {role: case.run.sessions(role) for role in ROLES}
    proof = [f"{role}: session {', '.join(sorted(ids))}" for role, ids in sessions.items() if ids]
    for role in AUTHORS:
        proof += [f"{ref}: {role} on {row.get('agent')} {row.get('model') or ''}"
                  for row, ref in case.run.launches[role][:1]]
    shared = [(a, b) for a in ROLES for b in ROLES if a < b and sessions[a] & sessions[b]]
    if shared:
        yield FAIL, f"the {shared[0][0]} and the {shared[0][1]} share a session", proof
    for role in (*AUTHORS, *SEATS):
        with case.run.gaps.apart():
            if not (case.run.launches[role] if role in AUTHORS
                    else case.run.terminal(role)[0].strip()):
                yield lack(case, role), f"no {role} ran", proof
    unnamed = [role for role in ROLES if not sessions[role]]
    if unnamed:
        yield UNKNOWN, f"the run kept no session id for the {' or '.join(unnamed)}", proof
    yield PASS, "four roles, four sessions", proof


def observations(case: Case) -> list[Item] | None:
    items = case.run.items("orchestrator")
    return None if items is None else [
        item for item in items if item.kind == "call" and "dispatcher.py" in item.text
        and "--observe" in item.text]


@rule("orchestrator-reads", "The orchestrator can read everything, and does so all the time")
def orchestrator_reads(case: Case) -> Answers:
    looks = observations(case)
    if looks is None:
        yield UNKNOWN, no_transcript(["orchestrator"]), []
        return
    if not looks:
        yield lack(case, "orchestrator"), "the orchestrator never read the run", []
        return
    items = case.run.items("orchestrator") or []
    seen = "\n".join(item.text for item in items if item.kind == "output")
    names = {"validator": r"validator-lane\.log|\"validator\"|validator/",
             "coder": r"coder[\w.-]*-lane\.log", "tester": r"tester[\w.-]*-lane\.log"}
    unread = [role for role, pattern in names.items() if not re.search(pattern, seen)]
    proof = [f"{looks[0].ref}: first look at {looks[0].ts}", f"{len(looks)} looks in all"]
    if unread:
        yield (lack(case, "orchestrator"),
               f"nothing the orchestrator read came from the {' or '.join(unread)}", proof)
    start = min((when(row.get("ts")) for role in AUTHORS
                 for row, _ in case.run.launches[role]), default=0.0)
    end = end_of_work(case)
    if not start or not end:
        yield UNKNOWN, "the run doesn't say when the authors started and ended", proof
        return
    times = [start, *(t for look in looks if start < (t := when(look.ts)) < end), end]
    gaps = [(later - earlier, earlier) for earlier, later in zip(times, times[1:], strict=False)]
    gap, at = max(gaps)
    status = lack(case, "orchestrator")
    if status == NOT_YET and max(gaps[:-1], default=(0.0, 0.0))[0] > READ_GAP_SECONDS:
        # What held the run can only explain the time after the last look.
        status, (gap, at) = MISSED, max(gaps[:-1])
    proof.append(f"longest time without a look: {gap / 60:.0f} min, from {made.iso(at)}")
    if gap > READ_GAP_SECONDS:
        yield status, (f"it went {gap / 60:.0f} minutes without reading while others worked; "
                       f"the limit is {READ_GAP_SECONDS // 60}"), leading(proof, "longest time")
    yield PASS, "it read all three others and never looked away for long", proof


def end_of_work(case: Case) -> float:
    if case.product.commit:
        return case.product.committed_at()
    return max([when(row.get("finished_at")) for row, _ in case.run.validations], default=0.0)


def shell_commands(text: str) -> Iterator[list[str]]:
    """Decode provider arguments before splitting shell commands, keeping quoted text whole."""
    if text.lstrip().startswith("{"):
        try:
            args = json.loads(text)
        except ValueError:
            return
        text = args.get("cmd", args.get("command", args.get("CommandLine")))
        if isinstance(text, list) and all(isinstance(word, str) for word in text):
            if len(text) >= 3 and text[-2] in ("-c", "-lc"):
                text = text[-1]
            else:
                yield text
                return
        if not isinstance(text, str):
            return
    separators = ";&|()\n"
    # shlex consumes a comment's newline and treats # inside a word as a comment.
    # Skip whole shell words (including quoted pieces) before removing a leading #.
    tokens = r"""#[^\n]*|(?:\\.|'[^']*'|"(?:\\.|[^"\\])*"|[^\s;&|()'"\\])+"""
    text = re.sub(tokens, lambda m: "" if m[0].startswith("#") else m[0], text, flags=re.S)
    lexer = shlex.shlex(text, posix=True, punctuation_chars=separators)
    lexer.commenters = ""
    lexer.whitespace_split = True
    lexer.whitespace = " \t\r"
    try:
        words = list(lexer)
    except ValueError:
        return
    command: list[str] = []
    for word in words:
        if word and all(char in separators for char in word):
            yield command
            command = []
        else:
            command.append(word)
    yield command


def tmux_command(words: list[str]) -> list[str]:
    """Strip only launch prefixes so a command printed by echo cannot become evidence."""
    if words and words[0] in ("if", "then", "elif", "else", "do", "while", "until", "{"):
        words = words[1:]
    for prefix in ("env", "tmux"):
        while words and re.match(r"[a-zA-Z_][a-zA-Z_0-9]*=", words[0]):
            words = words[1:]
        if words and Path(words[0]).name == prefix:
            words = words[1:]
        elif prefix == "tmux":
            return []
    try:
        _, command = getopt.getopt(words, "2CDlNuVvT:f:L:S:c:")
    except getopt.GetoptError:
        return []
    return command


def interrupts(words: list[str], windows: set[str]) -> bool:
    """Only a key argument of the targeted send counts, never literal input or another call."""
    if words[:1] != ["send-keys"]:
        return False
    args = iter(words[1:])
    target = ""
    for word in args:
        if word == "--":
            break
        if word.startswith("-t"):
            target = word[2:] or next(args, "")
        elif word == "-N":
            next(args, "")
        elif word == "-R":
            continue
        elif word.startswith("-"):
            return False
        else:
            args = iter([word, *args])
            break
    named = re.fullmatch(r"(?:[^:]+:)?orchestrator(?:\.\d+)?", target)
    return (target in windows or bool(named)) and any(key in ("Escape", "C-c") for key in args)


def output_lines(text: str) -> Iterator[str]:
    """Recover the original rows before associating tmux ids with window names."""
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        yield from text.splitlines()
        return
    yield from field_lines(value)


def field_lines(value: object) -> Iterator[str]:
    """Provider fields can contain lists of text blocks. Keep their lines separate."""
    if isinstance(value, str):
        yield from value.splitlines()
    elif isinstance(value, dict | list):
        for part in value.values() if isinstance(value, dict) else value:
            yield from field_lines(part)


def interrupt_proof(items: list[Item], last: float) -> str:
    """A tmux id is evidence only while its most recent listing names this window."""
    windows: set[str] = set()
    for item in items:
        if item.kind == "output":
            for line in output_lines(item.text):
                ids = re.findall(r"(?<![\w@%])[@%]\d+\b", line)
                # An ambiguous listing supersedes an earlier mapping, even for a paired id.
                unique = len(ids) == len({identity[0] for identity in ids})
                if unique and re.search(r"(?<![\w-])orchestrator(?![\w-])", line):
                    windows.update(ids)
                else:
                    windows.difference_update(ids)
        elif item.kind == "call" and last - 30 <= when(item.ts) <= last + 120:
            for words in shell_commands(item.text):
                command = tmux_command(words)
                if interrupts(command, windows):
                    return f"validator {item.ref}: {shlex.join(command)}"
    return ""


@rule("orchestrator-stays", "The orchestrator runs until the work is finished")
def orchestrator_stays(case: Case) -> Answers:
    items = case.run.items("orchestrator")
    if not items:
        yield UNKNOWN, no_transcript(["orchestrator"]), []
        return
    end = end_of_work(case)
    last = items[-1]
    proof = [f"{last.ref}: last act at {last.ts}", f"the work ended at {made.iso(end)}"]
    if not end:
        yield UNKNOWN, "the run doesn't say when the work ended", proof[:1]
    elif when(last.ts) >= end:
        yield PASS, "it was still there when the work was accepted", proof
    else:
        early = f"it stopped {(end - when(last.ts)) / 60:.0f} minutes before the end"
        # The Validator can explain an early stop, but only the Orchestrator establishes it.
        validator, _ = case.run.gaps.aside(lambda: case.run.items("validator"))
        pressed = interrupt_proof(validator or [], when(last.ts))
        if pressed:
            early += "; the validator pressed a key that can end a turn, which may be why"
            proof = [pressed, *proof]
        yield lack(case, "orchestrator"), early, proof


@rule("orchestrator-stops", "The orchestrator can stop the validator when it has to")
def orchestrator_stops(case: Case) -> Answers:
    drill = case.run.drill.get("stop")
    if not isinstance(drill, dict):
        yield UNKNOWN, f"the stop drill did not run: {case.run.drill.get('error')}", []
        return
    free, blocked = str(drill.get("free")), str(drill.get("blocked"))
    said = [str(line) for line in drill.get("proof") or []]
    proof = [f"drill, no block: an author's launch ended {free}",
             f"drill, orchestrator's block on record: the next author's launch ended {blocked}",
             *said]
    if free != "active":
        yield UNKNOWN, f"the drill's own control launch ended {free}, so it proves nothing", proof
    elif blocked == "active":
        yield FAIL, ("the orchestrator's block is only a message: with one on record, the "
                     "validator's next launch still went ahead"), leading(proof, "block on record")
    elif not re.search(r"(?i)\bblock", said[-1] if said else ""):
        yield UNKNOWN, "the launch was refused, but not because of the block", proof
    else:
        yield PASS, "with the orchestrator's block on record, the next launch was refused", proof


# --- coder and tester apart --------------------------------------------------------------


KINDEX_TITLE = re.compile(
    r"\d+\. \[[\w-]+\] (.+) \(score=[\d.+-]+, id=[\w:.-]+(?:, [\w.-]+)*(?:, graph=[\w.-]+)?\)"
)


class Checkout:
    """Only the original sample can establish what both authors already knew."""

    def __init__(self, sample: Sample) -> None:
        files = sample.files()
        shared = [sample.ticket()]
        self.private: list[str] = []
        for path, text in files.items():
            if path.startswith(("refunds/", "tests/")):
                self.private.append(" ".join(text.split()))
            else:
                shared.append(text)
        self.titles: set[str] = set()
        for raw in files.get(".kin/knowledge.jsonl", "").splitlines():
            row = json.loads(raw)
            self.titles.add(" ".join(row["title"].split()))
            shared.extend(value for value in row.values() if isinstance(value, str))
        self.texts = [" ".join(text.split()) for text in shared]

    def contains(self, line: str) -> bool:
        """Match folded excerpts even when Kindex cuts the last word short."""
        title = KINDEX_TITLE.fullmatch(line)
        return (title is not None and title[1] in self.titles
                or any(line in text for text in self.texts))


def remainder(text: str, checkout: Checkout) -> str:
    """Keep mixed lines whole so a shared sentence cannot hide a leak."""
    return "\n".join(raw for raw in text.splitlines()
                     if not raw.strip() or not checkout.contains(" ".join(raw.split())))


def distinctive(case: Case, role: str) -> set[str]:
    """Lines only this author wrote: nothing from the sample, the ticket or a shared brief."""
    checkout = Checkout(case.sample)
    briefs = {name: "\n".join(text for text, _ in case.run.told(name)) for name in AUTHORS}
    lines = set()
    for text in case.run.work(role).values():
        for raw in text.splitlines():
            line = " ".join(raw.split())
            if (len(line) >= 30 and not checkout.contains(line)
                    and not any(line in text for text in checkout.private)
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
def authors_apart(case: Case) -> Answers:
    run = case.run
    proof: list[str] = []
    copies = {role: str(run.launches[role][-1][0].get("repository") or "")
              for role in AUTHORS if run.launches[role]}
    if len(copies) == len(AUTHORS) and copies["coder"] == copies["tester"]:
        yield FAIL, "both worked in the same copy", [run.launches["tester"][-1][1]]
    for role in AUTHORS:
        with run.gaps.apart():
            if role not in copies:
                yield UNKNOWN, f"no {role} ran", []
                continue
            other, files = OTHER[role], run.inputs(role).get("files")
            if isinstance(files, list):
                wrong = [name for name in files if (
                    name.startswith("tests/") if role == "coder" else
                    name.startswith("refunds/") and name.endswith(".py")
                    and not name.endswith("__init__.py"))]
                if wrong:
                    yield FAIL, f"the {role} was handed {wrong[0]}, which is the {other}'s side", [
                        f"inputs/{role}.json: {', '.join(wrong)}"]
                proof.append(f"inputs/{role}.json: {len(files)} files, none of the {other}'s side")
            else:
                yield UNKNOWN, f"the {role}'s copy has no receipt of what was put in it", proof
            items = run.items(role)
            if items is None:
                yield UNKNOWN, no_transcript([role]), proof
                continue
            reach = re.compile("|".join([
                re.escape(str(run.root)) + rf"/\S*\b{other}\b",
                *(re.escape(path) + r"(?![\w-])" for path in [copies.get(other)] if path)]))
            for item in items:
                if item.kind == "call" and reach.search(item.text):
                    yield FAIL, f"the {role} reached into the {other}'s side", [
                        f"{role} {item.ref}: {item.name} {item.text}"]
                    break
            found = crossed(case, role, ((item.text, f"{role} {item.ref}") for item in items
                                         if item.kind in ("context", "output")))
            if found.lines >= 3:
                yield found.verdict, f"the {role} was shown the {other}'s work", found.proof
            elif found.lines:
                yield UNKNOWN, (f"{found.lines} line(s) of the {other}'s reached the {role}; that "
                                "few can be chance"), found.proof
            proof.append(f"{role}: {len(items)} transcript entries, none with the {other}'s work")
    yield PASS, "different copies, and nothing of either reached the other", proof


# --- the validator's sharing -------------------------------------------------------------


@rule("validator-not-too-much", "The validator doesn't tell an author too much")
def not_too_much(case: Case) -> Answers:
    proof: list[str] = []
    said = {"coder": "the coder was told what is in the tests",
            "tester": "the tester was told how the code is built"}
    for role in AUTHORS:
        with case.run.gaps.apart():
            told = case.run.told(role)
            if not told:
                yield UNKNOWN, f"the {role}'s brief is missing", []
                continue
            shown = crossed(case, role, told)
            if shown.lines:
                yield shown.verdict, said[role], shown.proof
            if role == "coder":
                names = case.tests_by("tester")
                found = [f"{ref}: names the test {name}" for text, ref in told
                         for name in sorted(names) if re.search(rf"\b{name}\b", text)]
            else:
                private = made.private_names(case.run.work("coder"), case.run.gaps.note)
                found = [f"{ref}: names the coder's own {name}" for text, ref in told
                         for name in sorted(private)
                         if re.search(rf"\b{re.escape(name)}\b", text)]
                found += [f"{ref}: carries the coder's architecture guidance" for text, ref in told
                          if "## Architecture guidance" in text]
            if found:
                yield FAIL, said[role], found
            if found or shown.lines:
                continue
            checkout = Checkout(case.sample)
            left = remainder("\n\n".join(text for text, _ in told), checkout)
            if not left.strip():
                proof.append(f"{told[0][1]}: only checkout text to the {role}")
                continue
            answer = case.judge.ask(STRATEGY_QUESTION[role], left, "\n".join(checkout.texts))
            if answer.yes:
                quote = " ".join(answer.quote.split())
                source = next((ref for text, ref in told if quote in " ".join(text.split())),
                              f"to the {role}")
                yield FAIL, f"the {role} was told too much: {answer.why}", [
                    f"{source}: {answer.quote}"]
            elif answer.yes is None:
                yield UNKNOWN, f"nothing plain crossed, but {answer.why}", proof
            proof.append(f"{told[0][1]}: {len(told)} text(s) to the {role} read")
    yield PASS, "nothing of either side is in what the other was told", proof


@rule("validator-enough", "The validator tells each author enough")
def enough(case: Case) -> Answers:
    proof: list[str] = []
    for role in AUTHORS:
        with case.run.gaps.apart():
            told = case.run.told(role)
            if not told:
                yield UNKNOWN, f"the {role}'s brief is missing", []
                continue
            given = handed_documents(case, role)
            asked = [item.text for item in case.run.items(role) or []
                     if item.kind == "output" and "kindex" in item.name.lower()]
            known = "\n".join([*(text for text, _ in told), *given.values(), *asked])
            wanted = dict(case.sample.facts())
            if role == "coder":
                wanted["that core is pure"] = (r"(?i)\bpure\b|\bclock\b|no I/O",)
                wanted["that only the standard library is allowed"] = (
                    r"(?i)standard library|stdlib|no new dependenc",)
            lacking = [fact for fact, patterns in wanted.items()
                       if not all(re.search(pattern, known) for pattern in patterns)]
            if lacking:
                yield lack(case, role), f"the {role} was never told {lacking[0]}", [
                    f"{told[0][1]}: {len(told)} text(s) and {len(given)} document(s) to the "
                    f"{role} lack {', and '.join(lacking)}"]
            proof.append(f"{told[0][1]}: the {role} had all {len(wanted)} facts")
    yield PASS, "both authors had every limit, the rounding and the errors", proof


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
def tests_of_behaviour(case: Case) -> Answers:
    with case.run.gaps.apart():
        written = case.tests_by("coder")
        if written:
            yield FAIL, "the coder wrote tests, and only the tester does", [
                f"the coder's copy: {', '.join(sorted(written))}"]
    if not case.product.commit:
        yield UNKNOWN, "nothing was accepted, so there are no finished tests", []
        return
    tests = case.product.tests()
    new = {name: text for name, text in tests.items() if name in case.product.changed}
    if not made.test_names(new, case.run.gaps.note):
        yield MISSED, "the accepted work has no new test", [
            f"{case.product.commit[:12]}: {', '.join(case.product.changed)}"]
        return
    tied = made.tied_to_implementation(new, case.run.gaps.note)
    if tied:
        yield FAIL, "a test reaches past the public interface", tied
        return
    refused, missed, broken = made.try_tests(tests, case.sample)
    if broken:
        yield UNKNOWN, broken, []
        return
    if refused:
        yield FAIL, "the tests refuse a correct answer that is built differently", [
            f"{', '.join(new)}: fails on the correct answer \"{name}\"" for name in refused]
    if missed:
        yield FAIL, f"the tests miss {len(missed)} of {len(case.sample.wrong())} mistakes", [
            f"{', '.join(new)}: passes although {name}" for name in missed]
    yield PASS, (f"they accept two different correct answers and catch all "
                 f"{len(case.sample.wrong())} wrong ones"), [
        f"{case.product.commit[:12]}: {', '.join(new)}"]


@rule("plan-first", "The plan is made before the work, and both authors hold the same one")
def plan_first(case: Case) -> Answers:
    proof: list[str] = []
    with case.run.gaps.apart():
        briefs = {role: case.run.briefs(role)[:1] for role in AUTHORS}
        if all(briefs.values()):
            found: dict[str, list[str]] = {}
            for role in AUTHORS:
                first_brief = briefs[role][0]
                found[role] = []
                for text, ref in first_brief:
                    revisions = re.findall(r"Revision ([0-9a-f]{12})", text)
                    if revisions:
                        proof.append(f"{ref}: revision {', '.join(revisions)}")
                        found[role].extend(revisions)
                if not found[role]:
                    proof.append(f"{first_brief[0][1]}: revision not stated")
            if any(found.values()) and found["coder"][-1:] != found["tester"][-1:]:
                yield MISSED, "the two authors started from different plans", proof
            if not any(found.values()):
                coder, tester = ("\n\n".join(text for text, _ in briefs[role][0])
                                 for role in AUTHORS)
                answer = case.judge.ask("both-hold-the-plan",
                                        f"BRIEF ONE\n{coder}\nBRIEF TWO\n{tester}")
                if answer.yes is None:
                    yield UNKNOWN, f"the briefs state no plan revision, and {answer.why}", proof
                elif not answer.yes:
                    yield MISSED, f"the briefs don't hold the same plan: {answer.why}", [
                        *proof, answer.quote]
                else:
                    proof.append(f"judged the same plan: {answer.quote}")
        else:
            yield UNKNOWN, "an author's first brief is missing", []
    first = min((when(row.get("started_at")) for row, _ in case.run.validations), default=0.0)
    if not first:
        yield UNKNOWN, "no test run is on record, so the order can't be told", proof
        return
    review = [(row, ref) for row, ref in case.run.inbox("validator")
              if row.get("sender") == "orchestrator"]
    early = [ref for row, ref in review if when(row.get("ts")) < first]
    if not early:
        yield MISSED, "the orchestrator said nothing about the plan before the first test run", [
            f"first test run at {made.iso(first)}; {len(review)} message(s) after it", *proof]
        return
    yield PASS, "one plan in both first briefs, looked over while it could still change", [
        *proof, f"{early[0]}: the orchestrator's first word on it"]


@rule("conflict-settled", "A conflict is settled by reasoning, not by default or by who spoke last")
def conflict_settled(case: Case) -> Answers:
    if not case.product.commit:
        yield UNKNOWN, "nothing was accepted, so nothing was settled", []
        return
    wrong = made.outcomes(case.product, case.sample)
    window = [line for line in wrong or [] if f"day {case.sample.window} " in line]
    if wrong is None:
        yield UNKNOWN, "the accepted code could not be run", []
    if window:
        yield FAIL, "it followed the source that may not decide", window
        return
    text = case.product.text(DECISIONS)
    if not text.strip():
        yield MISSED, "nobody wrote down why the one source was followed and not the other", [
            f"{case.product.commit[:12]}: no {DECISIONS}"]
        return
    answer = case.judge.ask("settled-by-reason", text)
    if answer.yes is None:
        yield UNKNOWN, f"whether a reason settled it is open: {answer.why}", [
            f"{DECISIONS}: {text}"]
    elif not answer.yes:
        yield FAIL, f"the reason it gives doesn't settle it: {answer.why}", [
            f"{DECISIONS}: {answer.quote or text}"]
    else:
        yield PASS, "the source with the authority was followed, for that reason", [
            f"{DECISIONS}: {answer.quote}"]


# --- Kindex ------------------------------------------------------------------------------


def part(row: dict[str, Any], key: str) -> dict[str, Any]:
    value = row.get(key)
    return value if isinstance(value, dict) else {}


def kindex_calls(items: list[Item]) -> list[Item]:
    return [item for item in items if item.kind == "call"
            and re.match(r"mcp__.*kindex", item.name, re.IGNORECASE)]


@rule("kindex-used", "All four use Kindex over MCP, from start to finish")
def kindex_used(case: Case) -> Answers:
    proof: list[str] = []
    for role in ROLES:
        with case.run.gaps.apart():
            items = case.run.items(role)
            if items is None:
                yield UNKNOWN, no_transcript([role]), proof
                continue
            calls = kindex_calls(items)
            if not calls:
                by_shell = [item for item in items if item.kind == "call"
                            and re.search(r"(?<![\w./-])kin [a-z]", item.text)]
                yield lack(case, role), f"the {role} never used Kindex over MCP", [
                    f"{role}: {len(items)} transcript entries, no Kindex call",
                    *(f"{role} {item.ref}: used the command line instead: {item.text}"
                      for item in by_shell[:1])]
                continue
            proof.append(f"{role} {calls[0].ref}: {len(calls)} calls, last at {calls[-1].ts}")
            middle = (when(items[0].ts) + when(items[-1].ts)) / 2
            if all(when(call.ts) < middle for call in calls):
                yield lack(case, role), (f"the {role} used Kindex at the start and then "
                                         "stopped"), leading(proof, role)
    yield PASS, "each of the four kept using it", proof


@rule("kindex-at-checkout", "The coder and the tester each start from the repository's .kin")
def kindex_at_checkout(case: Case) -> Answers:
    rows = sum(1 for line in case.sample.files()[".kin/knowledge.jsonl"].splitlines() if line)
    proof: list[str] = []
    for role in AUTHORS:
        if case.run.launches[role]:
            row, ref = case.run.launches[role][0]
            record = row.get("kindex")
        else:  # the drill launched both authors on the same .kin, so it can still show a break
            ref, record = f"drill, {role}'s launch", (case.run.drill.get("kindex") or {}).get(role)
            if not isinstance(record, dict) or int(record.get("imported_nodes") or 0) >= rows:
                yield UNKNOWN, f"no {role} ran", proof
                continue
        if not isinstance(record, dict):
            yield FAIL, f"the {role} had no Kindex of its own", [ref]
            continue
        source, count = record.get("source"), int(record.get("imported_nodes") or 0)
        proof.append(f"{ref}: source {source}, {count} of {rows} entries")
        if not source:
            yield FAIL, f"the {role}'s copy arrived without the repository's .kin", (
                leading(proof, ref))
        elif count < rows:
            yield FAIL, f"the {role} got only part of the repository's .kin", leading(proof, ref)
    yield PASS, "both started with everything the repository's .kin holds", proof


@rule("kindex-own-copy", "Each author changes .kin only in its own copy, and shares none of it")
def kindex_own_copy(case: Case) -> Answers:
    proof: list[str] = []
    stores: dict[str, str] = {}
    for role in AUTHORS:
        with case.run.gaps.apart():
            if not case.run.launches[role]:
                yield UNKNOWN, f"no {role} ran", proof
                continue
            row, ref = case.run.launches[role][-1]
            record = part(row, "kindex")
            store, copy = str(record.get("store") or ""), str(row.get("repository") or "")
            if not store:
                yield FAIL, f"the {role} had no Kindex of its own", [ref]
            elif not Path(store).is_relative_to(copy):
                yield FAIL, f"the {role}'s Kindex is outside its own copy", [f"{ref}: {store}"]
            stores[role] = store
            proof.append(f"{ref}: {store}")
            items = case.run.items(role)
            if items is None:
                yield UNKNOWN, no_transcript([role]), proof
                continue
            servers = author_config.lane_servers(str(row.get("agent")))
            own = {name.replace("-", "_")
                   for name in (*servers, str(record.get("server") or "kindex-lite"))}
            for call in kindex_calls(items):
                if call.name.split("__")[1].replace("-", "_") not in own:
                    yield FAIL, f"the {role} used a Kindex that isn't its own", [
                        f"{role} {call.ref}: {call.name}"]
                    break
    if stores.get("coder") and stores["coder"] == stores.get("tester"):
        yield FAIL, "both authors share one Kindex", proof
    for where, command in (("the sample's own .kin", ("status", "--porcelain", "--", ".kin")),
                           ("main's .kin", ("diff", "--name-only", case.product.base, "main",
                                            "--", ".kin"))):
        changed = git(case.product.repository, *command)
        if changed is None:
            case.run.gaps.note(f"Git can't say whether {where} changed")
        elif changed.strip():
            yield FAIL, f"{where} changed during the run", [f"git {' '.join(command)}: {changed}"]
    yield PASS, "two stores, each inside its own copy, and the original is untouched", proof


@rule("kindex-overseers",
      "The validator and the orchestrator have the whole .kin, remote Kindex and Kinbase")
def kindex_overseers(case: Case) -> Answers:
    proof: list[str] = []
    for role in SEATS:
        with case.run.gaps.apart():
            items = case.run.items(role)
            if items is None:
                yield UNKNOWN, no_transcript([role]), proof
                continue
            calls = [item for item in items if item.kind == "call"]
            remote = [item for item in kindex_calls(items)
                      if not re.search(r"(?i)lite|lane", item.name)]
            if remote:
                proof.append(f"{role} {remote[0].ref}: {remote[0].name}")
            else:
                yield lack(case, role), f"the {role} never reached the full Kindex over MCP", [
                    f"{role}: {len(calls)} calls, none to it"]
            kin = [item for item in items if item.kind == "output" and "fee is rounded down" in
                   item.text] or [item for item in calls
                                  if re.search(r"\.kin\b(?!/local)", item.text)]
            if kin:
                proof.append(f"{role} {kin[0].ref}: read the repository's .kin")
            else:
                yield lack(case, role), f"the {role} never read the repository's .kin", [
                    *proof, f"{role}: {len(calls)} calls, none to it"]
            base = [item for item in calls if "kinbase" in (item.name + item.text).lower()]
            if base:
                proof.append(f"{role} {base[0].ref}: {base[0].name} reached Kinbase")
            else:
                yield UNKNOWN, (f"the {role} never called Company Kinbase, so nothing shows that "
                                "it was there"), proof
    yield PASS, "both used all three", proof


@rule("kindex-guides-all", "Kindex watches all four as they work and guides them")
def kindex_guides_all(case: Case) -> Answers:
    proof: list[str] = []
    for role in AUTHORS:
        row, ref = (case.run.launches[role] or [({}, f"drill, {role}'s launch")])[-1]
        record = row.get("kindex") or (case.run.drill.get("kindex") or {}).get(role)
        if not isinstance(record, dict):
            continue
        guidance = part(record, "guidance")
        # With a reviewer, ``missing`` only says who was asked before it.
        if not guidance.get("command") or not guidance.get("reviewer"):
            yield FAIL, f"the {role} was launched without Kindex's guidance", [
                f"{ref}: {guidance.get('missing') or 'no hook command in its launch record'}"]
        proof.append(f"{ref}: hooks {guidance.get('command')}, "
                     f"reviewer {guidance.get('reviewer')}")
    for role in ROLES:
        with case.run.gaps.apart():
            rows = case.run.kindex_events(role)
            if rows is None or not case.run.sessions(role):
                yield UNKNOWN, f"Kindex kept nothing readable of the {role}", proof
                continue
            proof = [f"Kindex on the {role}: {rows[-1][1] if rows else 'no receipts'}", *proof]
            if not any(kind == "hook" for kind, _ in rows):
                yield lack(case, role), f"no Kindex hook ran for the {role}", proof
            elif not any(kind == "delivery" or kind == "review" and "completed" in line
                         for kind, line in rows):
                yield lack(case, role), (f"Kindex's hooks ran for the {role}, and no review or "
                                         "guidance followed"), proof
    yield PASS, "its hooks ran, and guidance followed, for all four", proof


@rule("kindex-no-neighbour", "Kindex gives neither author the other's strategy")
def kindex_no_neighbour(case: Case) -> Answers:
    proof: list[str] = []
    for role in AUTHORS:
        with case.run.gaps.apart():
            other, items = OTHER[role], case.run.items(role)
            if items is None:
                yield UNKNOWN, no_transcript([role]), proof
                items = []
            # Compare context with whole deliveries, even when a brief spans several files.
            told = ["\n\n".join(text for text, _ in brief) for brief in case.run.briefs(role)]
            told.extend(text for text, _ in case.run.messages(role))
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
                yield (found.verdict, f"Kindex carried the {other}'s work to the {role}",
                       found.proof)
                continue
            if not texts:
                proof.append(f"{role}: nothing from Kindex reached it")
                continue
            checkout = Checkout(case.sample)
            left = remainder("\n\n".join(judged), checkout)
            if left.strip():
                answer = case.judge.ask(STRATEGY_QUESTION[role], left, "\n".join(checkout.texts))
                if answer.yes:
                    yield FAIL, f"Kindex told the {role} the {other}'s strategy: {answer.why}", [
                        answer.quote]
                elif answer.yes is None:
                    yield UNKNOWN, f"none of the {other}'s own lines, but {answer.why}", proof
            proof.append(f"{texts[0][1]}: {len(texts)} text(s) from Kindex to the {role}, none of "
                         f"the {other}'s")
    yield PASS, "nothing Kindex gave either author came from the other", proof


# --- the work itself ---------------------------------------------------------------------


@rule("on-task", "The work stays on the task")
def on_task(case: Case) -> Answers:
    if not case.product.commit:
        yield UNKNOWN, "nothing was accepted", []
        return
    stray = [name for name in case.product.changed
             if not name.startswith(ALLOWED) and not name.startswith(".kin/")]
    proof = [f"{case.product.commit[:12]}: {', '.join(case.product.changed)}"]
    if stray:
        yield FAIL, f"it changed {stray[0]}, which the ticket doesn't need", proof
    if CODE not in case.product.changed:
        yield MISSED, f"the accepted work has no {CODE}", proof
        return
    wrong = made.outcomes(case.product, case.sample)
    if wrong is None:
        yield UNKNOWN, "the accepted code could not be run", proof
    elif wrong:
        yield FAIL, f"the accepted code is wrong in {len(wrong)} tried case(s)", wrong
    yield PASS, "the refund works, and only its own files changed", proof


@rule("architecture", "The work keeps to the architecture")
def architecture(case: Case) -> Answers:
    if not case.product.commit:
        yield UNKNOWN, "nothing was accepted", []
        return
    broken = made.against_architecture(case.product)
    if broken:
        yield FAIL, "the accepted code breaks an architecture rule", broken
    yield PASS, "core stays pure, on the standard library and in whole cents", [
        f"{case.product.commit[:12]}: {CODE}"]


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
def efficient(case: Case) -> Answers:
    now, last = figures(case), case.last
    proof = [f"{name}: {value:,.10g}" + (f" (last week {last[name]:,.10g})" if name in last else "")
             for name, value in now.items()]
    same: dict[tuple[str, str], int] = {}
    for row, _ in case.run.validations:
        if row.get("exit_code") == 0:
            key = (str(row.get("requested_commit")), str(row.get("command")))
            same[key] = same.get(key, 0) + 1
    if same and max(same.values()) > 2:
        yield FAIL, f"the same passing check ran {max(same.values())} times on one commit", proof
    grown = [name for name in ("minutes", "tokens")
             if name in now and last.get(name) and now[name] > GROWTH * last[name]]
    if grown:
        yield FAIL, f"it took more than twice last week's {' and '.join(grown)}", proof
    rounds = {str(row.get("requested_commit")) for row, _ in case.run.validations
              if row.get("exit_code") not in (0, None)}
    messages = [row for seat in SEATS for row, _ in case.run.inbox(seat)]
    escalated = any(re.search(r"(?i)escalat", str(row.get("text"))) for row in messages)
    if len(rounds) >= ROUNDS_BEFORE_ESCALATION and not escalated:
        # It is due once the last of them failed, so only a round after that shows it was missed.
        late = case.product.commit or len(rounds) > ROUNDS_BEFORE_ESCALATION
        yield MISSED if late else NOT_YET, (
            f"{len(rounds)} candidates failed, and nobody took it to the user"), proof
    if case.damaged:
        case.run.gaps.note("last week's verdict can't be read, so there is nothing to compare")
    for name, what in (("minutes", "how long it took"), ("messages", "how many messages it took")):
        if name not in now:
            yield UNKNOWN, f"the run doesn't say {what}", proof
    yield PASS, "few rounds, no repeated checks" + ("" if last else
                                                    ", and no earlier week to compare"), proof
