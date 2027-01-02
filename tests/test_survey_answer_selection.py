"""U-chiron-3958-1 regression tests for the pure answer parser.

Only a complete array numbered in order can replace the previous answers.
"""

import json
from random import Random
from unittest import TestCase

from sampler.judge import _answers

SEEDS = (0, 1, 2, 3, 36, 48, 81, 105, 214, 233)
ACTIONS = ("complete", "multiline", "boolean", "short", "long", "missing", "cut", "caption")


class TestSurveyAnswerSelection(TestCase):
    def test_boolean_row_number_cannot_replace_the_last_answer(self) -> None:
        reply = (
            '[{"number":1,"yes":false,"quote":"Acide ?","why":"Non."}]\n'
            '[{"number":true,"yes":true,"quote":"Mûr [2] !","why":"Oui."}]'
        )
        self.assert_answers(reply, [(False, "Acide ?", "Non.")])

    def test_invalid_numbering_disqualifies_the_entire_array(self) -> None:
        for labels in (
            (True,),
            (False,),
            ("1",),
            (None,),
            (0,),
            (-1,),
            (1.5,),
            (True, 2),
            (1, False),
            (1, 1),
            (2, 1),
            (1, 3),
        ):
            with self.subTest(labels=labels):
                rows = [
                    {"number": label, "yes": True, "quote": "Mûr [2] !", "why": "Oui."}
                    for label in labels
                ]
                invalid = json.dumps(rows)
                self.assert_no_answer(invalid, len(labels))

                previous = [(False, f"Acide [{i}] ?", "Non.") for i in range(1, len(labels) + 1)]
                self.assert_answers(_printout("complete", previous) + "\n" + invalid, previous)

    def test_last_complete_array_between_interrupted_printouts(self) -> None:
        reply = (
            '[{"number":1,"yes":false,"quote":"Acide ?","why":"Non."}]\n'
            '[{"number":1,"yes":fal\n'
            '[essai 2]\n'
            '[{"number":1,"yes":true,"quote":"Mûr [2] !","why":"Oui, déjà…"}]\n'
            '[fin]\n'
            '[{"number":1,"yes":false,"quote":"Sec ?","why":"Non."}'
        )
        self.assert_answers(reply, [(True, "Mûr [2] !", "Oui, déjà…")])

    def test_only_complete_printouts_change_the_selected_answers(self) -> None:
        for seed in SEEDS:
            rng = Random(seed)
            count = rng.randint(1, 4)
            printouts = []
            latest = None
            for step in range(50):
                action = rng.choice(ACTIONS)
                answers = [
                    (
                        rng.choice((True, False)),
                        f"Pêche [{step}.{n}] ?",
                        f'Été {step}/{n}… "mûr" !',
                    )
                    for n in range(1, count + 1)
                ]
                printouts.append(_printout(action, answers))
                # The expected batch comes from the writer, independent of transcript parsing.
                if action in ("complete", "multiline"):
                    latest = answers

                with self.subTest(seed=seed, step=step, action=action):
                    reply = "\n".join(printouts)
                    if latest is None:
                        self.assert_no_answer(reply, count)
                    else:
                        self.assert_answers(reply, latest)

    def assert_answers(self, reply: str, expected: list[tuple[bool, str, str]]) -> None:
        actual = _answers(reply, len(expected))
        self.assertEqual(actual, expected)
        # Equality alone would also accept 1 and 0 as answers.
        for yes, _, _ in actual:
            self.assertIsInstance(yes, bool)

    def assert_no_answer(self, reply: str, count: int) -> None:
        with self.assertRaises(ValueError) as error:
            _answers(reply, count)
        self.assertEqual(str(error.exception), "no answer for every text")


def _printout(action: str, answers: list[tuple[bool, str, str]]) -> str:
    if action == "caption":
        return "[réponses] série [2]"

    rows = [
        {"number": n, "yes": yes, "quote": quote, "why": why}
        for n, (yes, quote, why) in enumerate(answers, 1)
    ]
    if action == "boolean":
        rows[0]["number"] = True
    elif action == "missing":
        del rows[-1]["number"]
    elif action == "short":
        rows.pop()
    elif action == "long":
        rows.append({**rows[-1], "number": len(rows) + 1})

    text = json.dumps(rows, ensure_ascii=False, indent=2 if action == "multiline" else None)
    return text[:-1] if action == "cut" else text
