"""Regression for U-chiron-3805-1, from the ticket's handwritten responsibility chart.

The day columns choose the winner independently of input order. A winner supplies
its own evidence and interval. Expiry leaves no owner, even on a skipped start date.
"""

from __future__ import annotations

import json
import os
import random
import subprocess
import sys
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from factory_runtime.product_routing import resolve
from tests.test_independent_product_routing import assignment, case, digest, seal

DAY = 86_400_000
PROJECT = ("project", "kiln")
ISSUE = ("issue", "kiln-bin")
OTHER_ISSUE = ("issue", "glaze-bin")
QUESTION = digest("Refill bins")
SEEDS = (0, 1, 2, 3, 4, 5, 6, 7, 15, 55)

# Revision by day, starting on day 1. Only the control has a current revision 2 on day 3.
WEEK = (1, 1, 1, 3, None, None, None)
CONTROL = (1, 1, 2, 3, None, None, None)


def history(periods, scope=PROJECT):
    rows = []
    link = None
    for revision, (start, end) in enumerate(periods, 1):
        row = assignment(
            tenant="craft",
            scope_kind=scope[0],
            scope_id=scope[1],
            decision_type="supply",
            assignment_id="tray",
            revision=revision,
            owner_id=f"rack-{revision}",
            channel_id="board",
            source_kind="confirmed-current",
            source_ref="sheet",
            source_sha256=digest("sheet"),
            verified_fixture=True,
            recorded_at=revision * DAY,
            observed_at=revision * DAY,
            effective_from=start,
            effective_until=end,
            supersedes=link,
        )
        rows.append(row)
        link = {key: row[key] for key in ("assignment_id", "revision", "digest")}
    return rows


def workshop(second_day=6, scope=PROJECT):
    return history([(DAY, None), (second_day * DAY, None), (4 * DAY, 5 * DAY)], scope)


def fixture(rows, as_of, scope=PROJECT):
    document = case(
        *deepcopy(rows),
        tenant="craft",
        request_id="week",
        project_id=scope[1] if scope[0] == "project" else None,
        issue_id=scope[1] if scope[0] == "issue" else ISSUE[1],
        decision_type="supply",
        question_sha256=QUESTION,
        as_of=as_of,
    )
    document["policy"]["max_observation_age_ms"] = 7 * DAY
    return document


def other_issue():
    # The two queries share the same title digest. Even the assignment IDs overlap.
    row = history([(DAY, None)], OTHER_ISSUE)[0]
    return seal({**row, "owner_id": "shelf"})


def question_key(scope, winner):
    # The independent question identity contract binds the key to this revision and owner.
    identity = ("factory-product-question-v1", "craft", "week", *scope, "supply", QUESTION)
    target = (winner["assignment_id"], winner["revision"], winner["owner_id"], winner["channel_id"])
    return digest([*identity, *target])


def run_cli(path):
    python = [sys.executable, "-B", "-P", "-m", "factory_runtime.cli"]
    return subprocess.run(
        [*python, "product-routing", "--fixture", str(path)],
        cwd=path.parent,
        env={
            "PATH": os.defpath,
            "HOME": str(path.parent),
            "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
        },
        capture_output=True,
        timeout=8,
        check=False,
    )


class ReplacementTimeline(unittest.TestCase):
    def assert_unresolved(self, report):
        self.assertTrue(report["reason"])
        self.assertEqual(report["question_state"], "unresolved")
        for key in (
            "assignment_revision",
            "effective_from",
            "effective_until",
            "assignment_id",
            "assignment_digest",
            "owner_id",
            "channel_id",
            "question_key",
        ):
            self.assertIsNone(report[key], key)

    def assert_route(self, report, winner, scope=PROJECT, *, conflict=False):
        self.assertEqual(report["schema"], "factory-product-routing-report/1")
        self.assertEqual((report["scope_kind"], report["scope_id"]), scope)
        self.assertIs(report["fixture_only"], True)
        self.assertIs(report["dispatch"], False)
        self.assertIs(report["send"], False)
        self.assertEqual(report["authority"], "none")
        self.assertEqual(report["acceptance"], "not-evaluated")
        outcome = report["status"], report["reason"]
        if winner is None:
            if conflict:
                self.assertEqual(outcome, ("conflict", "multiple-current-assignments"))
            else:
                self.assertEqual(outcome, ("unknown", "no-current-assignment"))
            self.assert_unresolved(report)
            return

        self.assertEqual(outcome, ("resolved", None))
        self.assertEqual(report["assignment_revision"], winner["revision"])
        self.assertEqual(report["assignment_digest"], winner["digest"])
        for key in ("assignment_id", "owner_id", "channel_id", "effective_from", "effective_until"):
            self.assertEqual(report[key], winner[key], key)
        self.assertEqual(report["question_state"], "new")
        self.assertEqual(report["question_key"], question_key(scope, winner))

    def check_week(self, rows, chart):
        for day, revision in enumerate(chart, 1):
            winner = rows[revision - 1] if revision else None
            for order in (rows, rows[::-1]):
                with self.subTest(day=day, first=order[0]["revision"]):
                    self.assert_route(resolve(fixture(order, day * DAY)), winner)

    def test_full_week_in_both_orders(self):
        """A false day-4 conflict, a day-5 revival or premature retirement breaks the chart."""
        self.check_week(workshop(), WEEK)

    def test_resealed_control_in_both_orders(self):
        """Starting revision 2 on day 3 changes only that day's winner."""
        self.check_week(workshop(second_day=3), CONTROL)

    def test_two_scheduled_predecessors_and_exclusive_expiry(self):
        """Stopping after two links or bringing either scheduled revision back is wrong."""
        start, end, next_start = 5 * DAY + 17, 5 * DAY + 23, 7 * DAY + 11
        # Revision 5 is already recorded, but cannot take over during the gap.
        rows = history(
            [(DAY, None), (7 * DAY, None), (6 * DAY, None), (start, end), (next_start, None)],
            ISSUE,
        )
        for instant, winner in (
            (start - 1, rows[0]),
            (start, rows[3]),
            (end - 1, rows[3]),
            (end, None),
            (6 * DAY, None),
            (7 * DAY, None),
            (next_start - 1, None),
            (next_start, rows[4]),
        ):
            for order in (rows, rows[::-1]):
                with self.subTest(instant=instant, first=order[0]["revision"]):
                    self.assert_route(resolve(fixture(order, instant, ISSUE)), winner, ISSUE)

    def test_same_title_issue_addition_and_removal(self):
        """Adding the other owner's record must neither shadow nor inherit this history."""
        rows = workshop(scope=ISSUE)
        other = other_issue()
        for day, winner in ((4, rows[2]), (5, None)):
            for present in (False, True, False):
                records = [*rows, other] if present else rows
                for scope, expected in ((ISSUE, winner), (OTHER_ISSUE, other if present else None)):
                    with self.subTest(day=day, present=present, scope=scope):
                        report = resolve(fixture(records, day * DAY, scope))
                        self.assert_route(report, expected, scope)

    def test_unverified_replacement_cannot_retire_the_current_owner(self):
        """A pointer or unverified revision must not retire either valid predecessor."""
        first, second, third = workshop()
        for changes in ({"verified_fixture": False}, {"source_kind": "routing-pointer"}):
            rows = [first, second, seal({**third, **changes})]
            for day, winner in ((4, first), (5, first), (6, second)):
                with self.subTest(day=day, changes=changes):
                    self.assert_route(resolve(fixture(rows, day * DAY)), winner)

    def test_only_linked_assignments_are_retired(self):
        """A separate current assignment conflicts, then survives the replacement's expiry."""
        rows = workshop()
        other = seal({**rows[0], "assignment_id": "bucket", "owner_id": "shelf"})
        for order in ([*rows, other], [other, *reversed(rows)]):
            with self.subTest(first=order[0]["assignment_id"]):
                self.assert_route(resolve(fixture(order, 4 * DAY)), None, conflict=True)
                self.assert_route(resolve(fixture(order, 5 * DAY)), other)

    def test_newer_revision_without_a_link_does_not_replace_the_first(self):
        """Revision numbers alone must not break a tie or retire the original assignment."""
        first, second, third = workshop()
        rows = [first, second, seal({**third, "supersedes": None})]
        self.assert_route(resolve(fixture(rows, 4 * DAY)), None, conflict=True)
        self.assert_route(resolve(fixture(rows, 5 * DAY)), first)

    def test_wrong_predecessor_digest_cannot_authorize_a_replacement(self):
        """The control's third row names a different revision-2 digest despite matching IDs."""
        # As in test_resealed_wrong_predecessor_is_unknown_without_owner, fail closed.
        first, second, _ = workshop()
        wrong_link = workshop(second_day=3)[2]
        report = resolve(fixture([first, second, wrong_link], 4 * DAY))
        self.assertEqual(report["status"], "unknown")
        self.assert_unresolved(report)

    def test_fifty_actions_per_seed(self):
        """Reordering, changing dates or toggling an unrelated issue cannot change the chart."""
        started = perf_counter()
        for seed in SEEDS:
            rng = random.Random(seed)
            actions = [1, 2, 3, 4, 5, 6, 7, "reverse", "other issue", "control"] * 5
            rng.shuffle(actions)
            day, instant = 4, 4 * DAY
            reverse = present = control = False
            for step, action in enumerate(actions, 1):
                if action == "reverse":
                    reverse = not reverse
                elif action == "other issue":
                    present = not present
                elif action == "control":
                    control = not control
                else:
                    day = action
                    # The chart is constant throughout each day, including between boundaries.
                    instant = day * DAY + rng.randrange(DAY)
                rows = workshop(3 if control else 6)
                revision = (CONTROL if control else WEEK)[day - 1]
                winner = rows[revision - 1] if revision else None
                if present:
                    rows.append(other_issue())
                if reverse:
                    rows.reverse()
                with self.subTest(seed=seed, step=step, action=action, day=day, control=control):
                    self.assert_route(resolve(fixture(rows, instant)), winner)
        self.assertLess(perf_counter() - started, 30)

    def test_fixture_cli_reports_and_refusal_are_read_only(self):
        """Valid non-resolutions still exit zero. Invalid documents get only the public error."""
        rows = workshop()
        other = seal({**rows[0], "assignment_id": "bucket", "owner_id": "shelf"})
        for name, document, winner in (
            ("resolved", fixture(rows, 4 * DAY), rows[2]),
            ("unknown", fixture(rows[::-1], 5 * DAY), None),
            ("conflict", fixture([*rows, other], 4 * DAY), None),
            ("invalid", {**fixture(rows, 4 * DAY), "query": "invalid"}, None),
        ):
            with self.subTest(name=name), TemporaryDirectory() as home:
                path = Path(home) / "week.json"
                raw = json.dumps(document).encode()
                path.write_bytes(raw)
                modified = path.stat().st_mtime_ns
                result = run_cli(path)
                self.assertEqual(list(Path(home).iterdir()), [path])
                self.assertEqual(path.read_bytes(), raw)
                self.assertEqual(path.stat().st_mtime_ns, modified)
                if name == "invalid":
                    self.assertEqual(result.returncode, 2)
                    self.assertEqual(result.stdout, b"")
                    self.assertEqual(
                        json.loads(result.stderr), {"error": "invalid-product-routing-fixture"}
                    )
                else:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stderr, b"")
                    self.assert_route(
                        json.loads(result.stdout), winner, conflict=name == "conflict"
                    )
