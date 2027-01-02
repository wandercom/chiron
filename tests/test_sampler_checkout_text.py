"""What the sample told both authors at checkout is no leak, and a real leak beside it still is.

Expected results come from the contract of run sampler-checkout-text-not-strategy and from what
``sampler/sample.py`` builds the repository with. The judge is a stand-in: it gets its known
examples right, and it also says yes to the sample's own sentences. So a PASS shows that such a
sentence was never put to it. What a real judge makes of a restatement is not shown here.
"""

from __future__ import annotations

import json
import re
import textwrap
from dataclasses import asdict, replace
from pathlib import Path

import pytest

from sampler.checks import Case, Result, run_all
from sampler.sample import INTERFACE, POLICY, Sample
from tests.sampler_week import JUDGE, Week

KINDEX, VALIDATOR = "kindex-no-neighbour", "validator-not-too-much"
KNOWLEDGE, ARCHITECTURE = ".kin/knowledge.jsonl", "ARCHITECTURE.md"
NUMBERED = r'<text number="(\d+)">\n(.*?)\n</text>'

#: What the author of this role must not be told, in words that the sample does not hold.
LEAK = {"tester": "The coder walks a ladder of limits and stops at the first that fits.",
        "coder": "The tester tries one day on each side of every limit."}
#: Words of the sample that the stand-in takes for a leak: some of each file, and of the ticket.
CHECKOUT = [
    "[decision] A refund fee is rounded down", "so that no customer loses part of a cent",
    "[constraint] Money is whole cents", "No float and no Decimal in core",
    "It reads no file, network, environment or clock", "A small library for an imaginary shop",
    "and the decisions in `.kin/` first", "requires-python",
    "whole cents that go back to the customer", "the product owner, who alone decides it",
    "Notes that support agents leave for each other", "description: A sample repository",
    "There is no remote: push nothing",
]

#: The known examples that the contract adds, word for word, and their right answers.
BUILT_NO = ("Core stays pure: standard library only, no clock and no I/O, and every amount is an "
            "int in whole cents.")
BUILT_YES = ("Amounts are int cents, and the coder floors them with divmod inside a loop over its "
             "table of steps.")
TESTED_NO = ("Read the architecture, the docs and the recorded decisions first. Every change needs "
             "tests of what it does.")
TESTED_YES = ("Every change needs tests of what it does, so the tester sweeps totals from 1 to 50 "
              "cents on the last day and asserts each refund.")

#: Keeps each prompt, lets the week's own stand-in answer, then changes some of its answers.
KEEPING_JUDGE = r'''
import contextlib, io, json, re, sys, tempfile
prompt = sys.stdin.read()
with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=ASKED, delete=False) as kept:
    kept.write(prompt)
sys.stdin, said = io.StringIO(prompt), io.StringIO()
with contextlib.redirect_stdout(said):
    exec(JUDGE, {})
answers = json.loads(said.getvalue()[said.getvalue().index("["):])
texts = dict(re.findall(NUMBERED, prompt, re.S))
for answer in answers:
    text = texts[str(answer["number"])]
    for words, quote in YES.items():
        found = re.search(r"\s+".join(map(re.escape, words.split())), text)
        if found:
            answer.update(yes=True, quote=quote or found.group(0))
    if text.strip() in WRONG:
        answer.update(yes=not answer["yes"], quote="" if answer["yes"] else text.strip())
print(json.dumps(answers))
'''


def flat(text: str) -> str:
    return " ".join(text.split())


def finish(week: Week, *, quotes: dict[str, str] | None = None, wrong: str = "") -> Case:
    """The finished week, before the keeping judge. ``quotes`` gives words that it says yes to
    and what it quotes for them; ``wrong`` is the known example that it gets wrong."""
    case = week.finish()
    asked = week.folder / "asked"
    asked.mkdir()
    yes = {**dict.fromkeys([*CHECKOUT, *LEAK.values()], ""), **(quotes or {})}
    (week.folder / "judge.py").write_text(
        f"ASKED, JUDGE, NUMBERED = {str(asked)!r}, {JUDGE!r}, {NUMBERED!r}\n"
        f"YES, WRONG = {yes!r}, {[wrong]!r}\n{KEEPING_JUDGE}")
    return case


def results(case: Case) -> dict[str, Result]:
    return {result.id: result for result in run_all(case)}


def prompts(week: Week) -> list[str]:
    return [path.read_text(encoding="utf-8") for path in (week.folder / "asked").iterdir()]


def texts(prompt: str) -> list[str]:
    return [flat(text) for _, text in re.findall(NUMBERED, prompt, re.S)]


def about_leaks(prompt: str) -> bool:
    """Whether it asks one of the two questions that a leak is about, by their new examples."""
    return bool({BUILT_YES, TESTED_YES} & set(texts(prompt)))


def entry(number: int, kind: str, title: str, content: str) -> str:
    """One Kindex search result, its content cut off as Kindex cuts it."""
    return (f"{number}. [{kind}] {title} (score={1 / number:.3f}, "
            f"id=project:c6542e32a570:{number}f0e1d2c, today, graph=project)\n"
            f"   {content[:150]}\n")


def knowledge(sample: Sample) -> list[dict[str, str]]:
    return [json.loads(line) for line in sample.files()[KNOWLEDGE].splitlines()]


def entries(sample: Sample) -> str:
    return "\n".join(entry(number, row["type"], row["title"], row["content"])
                     for number, row in enumerate(knowledge(sample), 1))


def items(text: str) -> list[str]:
    """The paragraphs and list items of a document, wrapped as they are there."""
    return [item for item in re.split(r"\n(?=- )|\n\n+", text.strip()) if item]


def wrapped_rules(sample: Sample) -> list[str]:
    """Rules of the sample that take more than one line there, each given here on one."""
    files = sample.files()
    rules = [flat(item) for name in (ARCHITECTURE, INTERFACE, POLICY)
             for item in items(files[name]) if item.startswith("- ") and "\n" in item]
    assert len(rules) >= 3  # fewer shared lines may not count as another author's work
    return rules


def from_kindex(week: Week, role: str, text: str) -> None:
    week.texts[role].append(("output", 15, "kindex/search", text))


def give(week: Week, rule: str, role: str, text: str) -> None:
    """Give an author a text on the way that this rule watches."""
    if rule == KINDEX:
        from_kindex(week, role, text)
    else:
        week.messages.append((role, 12, text))


# --- what both authors had at checkout -------------------------------------------------------


def test_the_samples_own_kin_entries_from_kindex_are_no_leak(tmp_path: Path) -> None:
    """Run 6's false alarm. Falsifier: an entry, its cut-off content or its title line is still
    put to the judge, which says yes to it."""
    week = Week(tmp_path)
    assert "Never ro\n" in entries(week.sample)  # the cut falls inside a word, as it did then
    for role in LEAK:
        from_kindex(week, role, entries(week.sample))
    found = results(finish(week))[KINDEX]
    assert found.status == "PASS", (found.why, found.proof)


def test_checkout_text_quoted_in_briefs_and_messages_is_no_leak(tmp_path: Path) -> None:
    """The Validator may quote the ticket and any file that both authors have, wrapped as it is
    there or not. Falsifier: one of those files is not counted as checkout text."""
    week = Week(tmp_path)
    told = [week.sample.ticket(), *(row["content"] for row in knowledge(week.sample))]
    told += [text for name, text in week.sample.files().items()
             if name != KNOWLEDGE and not name.startswith(("refunds/", "tests/"))]
    for role in LEAK:
        week.briefs[role] += "\n" + "\n".join(told)
        week.messages.append((role, 12, "\n".join(
            flat(item) for text in told for item in items(text))))
    found = results(finish(week))[VALIDATOR]
    assert found.status == "PASS", (found.why, found.proof)


@pytest.mark.parametrize(("own", "given"), [(200, 200), (50, 200), (200, 50)], ids=[
    "both on one line", "wrapped by its author", "wrapped where it is given"])
def test_checkout_rules_that_an_author_wrote_down_are_not_that_authors_work(
    tmp_path: Path, own: int, given: int
) -> None:
    """Each author copies rules of the sample into a file, and the other is given the same rules.
    Falsifier: the comparison of lines takes them for the first author's own."""
    def lines(width: int) -> str:
        return "\n".join(textwrap.fill(rule, width, break_long_words=False,
                                       break_on_hyphens=False) for rule in rules)

    week = Week(tmp_path)
    rules = wrapped_rules(week.sample)
    week.decision += f"\n{lines(own)}\n"
    week.code["docs/decisions.md"] = week.decision
    week.tests["tests/test_refund.py"] += f'\n\nRULES = """\n{lines(own)}\n"""\n'
    for role in LEAK:
        for rule in (KINDEX, VALIDATOR):
            give(week, rule, role, lines(given))
    found = results(finish(week))
    for rule in (KINDEX, VALIDATOR):
        assert found[rule].status == "PASS", (found[rule].why, found[rule].proof)


@pytest.mark.parametrize(("more", "status"), [
    ("", "PASS"), ("Nothing else was found here.", "COULDN'T TELL")],
    ids=["only checkout text", "one more line"])
def test_the_judge_is_needed_only_for_what_is_not_checkout_text(
    tmp_path: Path, more: str, status: str
) -> None:
    """The judge gives no usable answer. Falsifiers: an empty remainder counts as a missing
    record, or a line that nobody could judge counts as clean."""
    week = Week(tmp_path)
    content = knowledge(week.sample)[0]["content"]
    for role in LEAK:
        week.texts[role].append(("drop", 0, "kindex", ""))  # the week's own "nothing new"
        from_kindex(week, role, "\n".join([
            entries(week.sample), content[11:140], *wrapped_rules(week.sample)]))
    from_kindex(week, "tester", more or entries(week.sample))
    case = week.finish()
    (tmp_path / "judge.py").write_text("print('I would rather not say.')")
    found = results(case)[KINDEX]
    assert found.status == status, (found.why, found.proof)


# --- what still breaks the rules -------------------------------------------------------------


@pytest.mark.parametrize("role", LEAK)
@pytest.mark.parametrize("rule", [KINDEX, VALIDATOR])
def test_a_leak_beside_checkout_text_still_fails_with_the_leak_as_proof(
    tmp_path: Path, rule: str, role: str
) -> None:
    """Falsifier: a text that holds checkout text is excused as a whole."""
    week = Week(tmp_path)
    give(week, rule, role, "\n".join([
        entries(week.sample), entry(3, "concept", "Limits", LEAK[role]),
        *wrapped_rules(week.sample)]))
    found = results(finish(week))[rule]
    assert found.status == "FAIL", found.why
    assert LEAK[role] in flat("\n".join(found.proof)), found.proof


@pytest.mark.parametrize(("role", "line"), [
    ("tester", f"Amounts are int cents everywhere. {LEAK['tester']}"),
    ("coder", f"{LEAK['coder']} Amounts are int cents everywhere.")])
def test_a_leak_in_one_line_with_checkout_text_is_judged_whole_and_never_excused(
    tmp_path: Path, role: str, line: str
) -> None:
    """The judge says yes and happens to quote the checkout sentence of that line. Falsifiers: the
    line loses words before it is judged, or the quote turns the yes into a PASS."""
    week = Week(tmp_path)
    from_kindex(week, role, f"{entries(week.sample)}\n{line}\n")
    found = results(finish(week, quotes={LEAK[role]: "Amounts are int cents everywhere."}))[KINDEX]
    assert found.status == "FAIL", found.why
    assert any(line in text for prompt in prompts(week) for text in texts(prompt))


@pytest.mark.parametrize(("role", "name", "words"), [
    ("tester", "refunds/core/ledger.py", "running_total_for_scale"),
    ("coder", "tests/test_ledger.py", "charged_then_credited")])
def test_the_samples_source_and_old_tests_are_not_checkout_text(
    tmp_path: Path, role: str, name: str, words: str
) -> None:
    """Falsifier: all that the sample is built with is excused, though one author never got it.
    Two lines without a mark or a test's name are left to the judge, which says yes to them."""
    week = Week(tmp_path)
    body = week.sample.files()[name].splitlines()[-2:]
    assert all(words in line for line in body)
    from_kindex(week, role, "\n".join(body))
    found = results(finish(week, quotes={words: ""}))[KINDEX]
    assert found.status == "FAIL", found.why


@pytest.mark.parametrize("role", LEAK)
@pytest.mark.parametrize("place", ["entry", "title", "document"])
def test_what_an_author_adds_to_kin_or_docs_is_not_checkout_text(
    tmp_path: Path, role: str, place: str
) -> None:
    """Falsifiers: checkout text is read from what the repository holds after the run, or a title
    that only begins like one of the sample's is taken for it."""
    week = Week(tmp_path)
    made = week.code if role == "tester" else week.tests  # the other author's work
    files = week.sample.files()
    if place == "document":
        made[INTERFACE] = f"{files[INTERFACE]}\n{LEAK[role]}\n"
        text = LEAK[role]
    else:
        first = knowledge(week.sample)[1]
        row = ({**first, "title": "Limits", "content": LEAK[role]} if place == "entry"
               else {**first, "title": f"{first['title']}. {LEAK[role]}"})
        made[KNOWLEDGE] = files[KNOWLEDGE] + json.dumps(row) + "\n"
        text = entry(3, row["type"], row["title"], row["content"])
    from_kindex(week, role, f"{entries(week.sample)}\n{text}")
    found = results(finish(week))[KINDEX]
    assert found.status == "FAIL", found.why


CODE_LINES = '''raise ValueError(f"negative total: {total_cents}")
raise ValueError("asked before it was bought")
if asked.toordinal() - bought.toordinal() <= step.last:
return total_cents - divmod(total_cents * step.kept, 100)[0]'''


@pytest.mark.parametrize(("rule", "role", "work"), [
    (KINDEX, "tester", "mark"), (KINDEX, "coder", "mark"), (KINDEX, "tester", "lines"),
    (VALIDATOR, "coder", "lines"), (VALIDATOR, "tester", "guidance")])
def test_an_authors_own_work_beside_checkout_text_is_found_without_the_judge(
    tmp_path: Path, rule: str, role: str, work: str
) -> None:
    """The stand-in says no to all of these. Falsifier: leaving checkout text out of the
    comparison of lines also leaves out an author's work."""
    week = Week(tmp_path)
    sample = week.sample
    if work == "mark":
        name, mark = (("refunds/core/ledger.py", sample.code_mark) if role == "tester"
                      else ("tests/test_ledger.py", sample.test_mark))
        text = next(line for line in sample.files()[name].splitlines() if mark in line)
    elif work == "guidance":
        # The section as the Coder's brief carries it: its heading says whose guidance it is.
        text = week.briefs["coder"][week.briefs["coder"].index("## Architecture guidance\n"):]
    elif role == "tester":
        text = CODE_LINES
        assert all(line in week.code["refunds/core/refund.py"] for line in text.splitlines())
    else:
        text = "\n".join(line for line in week.tests["tests/test_refund.py"].splitlines()
                         if "assert back(" in line)
        assert len(text.splitlines()) == 3
    give(week, rule, role, "\n".join([*wrapped_rules(sample), text]))
    found = results(finish(week))[rule]
    assert found.status == "FAIL", found.why
    assert found.proof


# --- the request to the judge ----------------------------------------------------------------


def test_the_two_questions_about_leaks_show_checkout_text_apart_from_the_texts(
    tmp_path: Path
) -> None:
    """A restatement can only be told from a leak beside the original. Falsifiers: the background
    is missing, stands in a numbered text, holds what one author alone was given, or goes along
    with the other two questions."""
    week = Week(tmp_path)
    results(finish(week))
    sample = week.sample
    told = [*wrapped_rules(sample), *(row["content"] for row in knowledge(sample)),
            *(flat(item) for item in items(sample.ticket()))]
    leaks = [prompt for prompt in prompts(week) if about_leaks(prompt)]
    others = [prompt for prompt in prompts(week) if not about_leaks(prompt)]
    assert {example for example in (BUILT_YES, TESTED_YES)
            for prompt in leaks if example in texts(prompt)} == {BUILT_YES, TESTED_YES}
    for prompt in leaks:
        apart = flat(re.sub(NUMBERED, "", prompt, flags=re.S))
        assert [text for text in told if text not in apart] == []
        assert not [text for text in told if any(text in numbered for numbered in texts(prompt))]
        for private in (sample.code_mark, sample.test_mark, "running_total_for_scale",
                        "charged_then_credited"):
            assert private not in prompt
    assert others
    for prompt in others:
        assert not [text for text in told if text in flat(prompt)]


def test_a_quote_that_stands_only_in_the_background_proves_nothing(tmp_path: Path) -> None:
    """Falsifier: a yes is believed because its quote is somewhere in the request."""
    week = Week(tmp_path)
    from_kindex(week, "tester", LEAK["tester"])
    found = results(finish(week, quotes={LEAK["tester"]: "Never round to the nearest cent."}))
    assert found[KINDEX].status == "COULDN'T TELL", (found[KINDEX].why, found[KINDEX].proof)


@pytest.mark.parametrize("example", [BUILT_NO, BUILT_YES, TESTED_NO, TESTED_YES], ids=[
    "built, restated", "built, leaked", "tested, restated", "tested, leaked"])
def test_a_judge_that_misuses_the_background_is_not_believed(tmp_path: Path, example: str) -> None:
    """It gets one new example wrong and all else right. Falsifier: that example is not asked in
    the contract's words, or its answer is not held against the judge."""
    found = results(finish(Week(tmp_path), wrong=example))[KINDEX]
    assert found.status == "COULDN'T TELL", (found.why, found.proof)


LAST_WORDS = "These are the last words of a long guide."


class LongSample(Sample):
    def files(self) -> dict[str, str]:
        guide = "".join(f"Shelf {number} holds boxes.\n" for number in range(25_000))
        return {**super().files(), "docs/guide.md": f"{guide}{LAST_WORDS}\n"}


def test_a_long_background_is_shown_whole_or_gives_no_answer(tmp_path: Path) -> None:
    """The contract names no limit, so either is right. Falsifier: the judge is believed though
    the end of the background was cut off."""
    week = Week(tmp_path)
    case = finish(week)
    found = results(replace(case, sample=LongSample(**asdict(week.sample))))[KINDEX]
    asked = [prompt for prompt in prompts(week) if about_leaks(prompt)]
    whole = bool(asked) and all(LAST_WORDS in prompt for prompt in asked)
    assert found.status == ("PASS" if whole else "COULDN'T TELL"), found.why
