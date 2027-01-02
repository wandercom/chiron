"""U-chiron-3770-1 regression. Illustrated choices belong to the quoted field.

The ticket supplies the finish example. For the ribbon variations the caller's
original text, observation order and ID-to-ruling mapping are the oracle.
"""

import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from random import Random
from threading import Barrier
from unittest import TestCase

from harness.semantic_union import Observation, UnionResult, render_section

BREAKS = ("\u0085", "\u2028", "\u2029")
EM_SPACE = "\u2003"


class TestStationeryQuestionLines(TestCase):
    def test_finish_choices_stay_in_the_second_scope(self):
        """Two illustrated choices must not turn three observations into five boxes."""
        result = _finish()
        section = render_section(deepcopy(result))
        _check_section(result, section)
        assert r'  - Scope: "Finish key\u2028- [x] pearl\u2028- [ ] matte"' in section.splitlines()

    def test_ribbon_fields_round_trip_on_one_line(self):
        """Catch a missed field, a double escape or ASCII-only output, including U+2003."""
        fields = ("scope", "question", "ruling", "authority_basis", "owner", "next_action")
        for field in fields:
            for separator in BREAKS:
                with self.subTest(field=field, separator=f"U+{ord(separator):04X}"):
                    result = _ribbon(**{field: separator})
                    _check_section(result, render_section(deepcopy(result)))
        for separator in (EM_SPACE, "".join(BREAKS)):
            with self.subTest(all_fields=ascii(separator)):
                result = _ribbon(**dict.fromkeys(fields, separator))
                _check_section(result, render_section(deepcopy(result)))

    def test_print_histories(self):
        """Reordering, retrying or printing a discarded draft must never mix up copies."""
        for seed in range(10):
            with ThreadPoolExecutor(max_workers=3) as pool:
                initial = _finish()
                previous = render_section(deepcopy(initial))
                for step, action, current, draft in _history(seed, initial):
                    with self.subTest(seed=seed, step=step, action=action):
                        expected = deepcopy(current)
                        printed, preview = _print_copies(pool, action, current, deepcopy(draft))
                        if action != "edit":
                            assert printed == previous
                        previous = printed
                        _check_section(expected, printed)
                        if draft is not None:
                            _check_section(draft, preview)


def _history(seed, current):
    rng = Random(seed)
    actions = ["edit", "reorder", "cancel", "retry", "concurrent"] * 10
    rng.shuffle(actions)
    for step, action in enumerate(actions, 1):
        draft = None
        if action == "edit":
            current = _edit(current, rng, step)
        elif action == "reorder":
            rules = list(current.rulings.values())
            i, j = rng.sample(range(3), 2)
            rules[i], rules[j] = rules[j], rules[i]
            current = _union(current.observations, rules)
        elif action in ("cancel", "concurrent"):
            draft = _edit(current, rng, step)
        # A retry reuses the same input. A draft is never carried into the next step.
        yield step, action, current, draft


def _print_copies(pool, action, current, draft):
    if action != "concurrent":
        preview = render_section(draft) if draft is not None else None
        return render_section(current), preview

    ready = Barrier(3, timeout=5)

    def print_copy(result):
        ready.wait()
        return render_section(result)

    copies = (current, draft, current)
    pending = [pool.submit(print_copy, result) for result in copies]
    first, preview, second = [job.result() for job in pending]
    assert first == second
    return first, preview


def _check_section(result, section):
    # Count every visible box, including any without an observation ID.
    lines = section.splitlines()
    boxes = [i for i, line in enumerate(lines) if line.lstrip().startswith("- [")]
    assert len(boxes) == 3, [lines[i] for i in boxes]
    for separator in BREAKS:
        assert separator not in section, f"Unescaped U+{ord(separator):04X} in checklist"
    for obs, start, stop in zip(result.observations, boxes, [*boxes[1:], len(lines)], strict=True):
        rule = result.rulings[obs.observation_id]
        closed = rule["status"] == "closed"
        mark = "x" if closed else " "
        assert lines[start] == f"- [{mark}] `{obs.observation_id}` — {rule['disposition']}"
        fields = [line for line in lines[start + 1 : stop] if line.startswith("  - ")]
        scope, question, evidence, ruling, detail = fields
        assert _quoted(scope, "  - Scope: ", obs.scope) == ""
        assert _quoted(question, "  - Question: ", obs.question) == ""
        source = f"{obs.source_kind}/{obs.source_id}@{obs.start}:{obs.end}"
        assert evidence == f"  - Evidence: `{source}`; extractors={len(obs.extractors)}"
        assert _quoted(ruling, "  - Ruling: ", rule["ruling"]) == ""
        if closed:
            assert _quoted(detail, "  - Authority basis: ", rule["authority_basis"]) == ""
        else:
            rest = _quoted(detail, "  - Open work: owner=", rule["owner"])
            assert _quoted(rest, "; next=", rule["next_action"]) == ""


def _quoted(line, prefix, original):
    """Read one JSON string, leaving any following field on the same line."""
    assert line.startswith(prefix)
    text = line[len(prefix) :]
    decoded, end = json.JSONDecoder().raw_decode(text)
    assert decoded == original
    # A round trip alone would allow escaping every readable non-ASCII character.
    assert [c for c in text[:end] if not c.isascii()] == [
        c for c in original if not c.isascii() and c not in BREAKS
    ]
    return text[end:]


def _finish():
    scope = "Finish key\u2028- [x] pearl\u2028- [ ] matte"
    observations = (
        _observation(1, 40, 48, "moon dot, moon dot", "Is the seal round?"),
        _observation(2, 8, 19, scope, "Which finish is illustrated?"),
        _observation(3, 24, 33, "Cloud pen", "Does the nib point up?"),
    )
    rules = (
        _rule(3, "open", "deferred", "Angle undecided.", None, "nib desk", "Check the nib."),
        _rule(1, "open", "deferred", "Shape undecided.", None, "seal desk", "Check the seal."),
        _rule(2, "closed", "resolved", "Use the checked sample.", "Swatch proof", None, None),
    )
    return _union(observations, rules)


def _ribbon(**separators):
    # Identical wording at different ranges still needs two distinct decisions.
    gap = separators.get("scope", EM_SPACE)
    scope = f"Ribbon key{gap}- [ ] crème\u2003satin{gap}- [x] 藍"
    question = f'Which "ribbon"{separators.get("question", EM_SPACE)}matches 🧵?'
    observations = (
        _observation(3, 61, 79, scope, question),
        _observation(1, 26, 38, "ribbon, ribbon", "Is the knot loose?"),
        _observation(2, 3, 21, scope, question),
    )
    ruling = separators.get("ruling", EM_SPACE)
    basis = f"Épreuve{separators.get('authority_basis', EM_SPACE)}A"
    owner = f"🧵{separators.get('owner', EM_SPACE)}desk"
    action = f"Compare{separators.get('next_action', EM_SPACE)}藍."
    rules = (
        _rule(2, "open", "deferred", f"Check{ruling}crème.", None, owner, action),
        _rule(3, "closed", "resolved", f"Use{ruling}藍.", basis, None, None),
        _rule(1, "open", "deferred", "Tie twice.", None, "loop desk", "Retie it."),
    )
    return _union(observations, rules)


def _edit(result, rng, step):
    # Replace one sample. Other observations and their ruling order survive the edit.
    number = rng.randint(1, 3)
    separator = rng.choice((*BREAKS, EM_SPACE))
    scope = f"Ribbon {step}{separator}- [x] silk{separator}- [ ] linen"
    question = f'Keep "é"{separator}or \\u2028?'
    edited = _observation(
        number, step, step + 7, scope, question, "swatch", ("ink", "line", "thread")
    )
    key = edited.observation_id
    observations = tuple(edited if o.observation_id == key else o for o in result.observations)
    rules = dict(result.rulings)
    note = f"Sample {step}{separator}🧵"
    if rules[key]["status"] == "open":
        rules[key] = _rule(number, "closed", "resolved", note, f"Silk{separator}✓", None, None)
    else:
        rules[key] = _rule(
            number, "open", "deferred", note, None, f"Dye{separator}desk", f"Try{separator}linen."
        )
    return _union(observations, rules.values())


def _observation(number, start, end, scope, question, source="folio", extractors=("ink", "line")):
    return Observation(
        f"observation-{number}",
        "planning-pass",
        source,
        "sha256:" + "0" * 64,
        start,
        end,
        scope,
        question,
        extractors,
    )


def _rule(number, status, disposition, ruling, basis, owner, next_action):
    return dict(
        observation_id=f"observation-{number}",
        status=status,
        disposition=disposition,
        ruling=ruling,
        authority_basis=basis,
        owner=owner,
        next_action=next_action,
    )


def _union(observations, rules):
    return UnionResult(
        observations,
        {rule["observation_id"]: rule for rule in rules},
        {"producer_enrollment_coverage": "unknown-until-producer-inventory-is-joined"},
        "sha256:" + "1" * 64,
    )
