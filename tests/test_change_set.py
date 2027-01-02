"""C7 contract tests from CHANGE-SETS.md and the review lifecycle promises.

A missed invalidation can let a group ship on an obsolete assessment.
Exercise the public snapshots, including retries against older snapshots.
"""

import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from itertools import permutations, product
from pathlib import Path
from textwrap import dedent
from uuid import UUID

# Isolated unittest discovery adds only tests/ to the import path.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    from harness.change_set import ChangeSet, Member
finally:
    sys.path.pop(0)


A, B, C, D = (digit * 40 for digit in "abcd")
SCHEMA = "api/schema.json"


def approved():
    return ChangeSet((
        Member("client", B, depends_on=("api",), ready=True),
        Member("api", A, interfaces=(SCHEMA,), ready=True),
        Member("extra", C, repository="other", interfaces=("remote",), ready=True),
    ))


def member(group, name):
    return next(item for item in group.members if item.name == name)


def approve(group, name, pin):
    return group.record_review(name, pin, generation=group.generation, ready=True)


class MembershipTests(unittest.TestCase):
    def test_every_dependency_precedes_its_consumers_in_any_input_order(self):
        graph = (
            Member("root", A),
            Member("left", B, depends_on=("root",)),
            Member("right", C, depends_on=("root",)),
            Member("end", D, depends_on=("left", "right")),
        )
        for order in permutations(graph):
            with self.subTest(order=[m.name for m in order]):
                members = ChangeSet(order).members
                self.assertIsInstance(members, tuple)
                self.assertEqual(members[0].name, "root")
                self.assertEqual(members[-1].name, "end")
                self.assertCountEqual([m.name for m in members[1:-1]], ["left", "right"])
                self.assertEqual(members[-1].depends_on, ("left", "right"))

    def test_empty_duplicate_unknown_and_cyclic_graphs_are_rejected(self):
        root = Member("root", A)
        for graph in (
            (),
            (root, Member("root", B)),
            (root, Member("leaf", B, depends_on=("root", "missing"))),
            (Member("loop", A, depends_on=("loop",)),),
            (root, Member("x", B, depends_on=("y",)), Member("y", C, depends_on=("x",))),
        ):
            with self.subTest(graph=graph), self.assertRaises(ValueError):
                ChangeSet(graph)

    def test_default_and_every_combination_of_ready_and_stale(self):
        self.assertIs(Member("x", A).ready, False)
        self.assertIs(ChangeSet((Member("x", A),)).ready, False)
        for flags in product((True, False), repeat=4):
            a, b, stale_a, stale_b = flags
            with self.subTest(flags=flags):
                group = ChangeSet((
                    Member("x", A, ready=a, stale=stale_a),
                    Member("y", B, ready=b, stale=stale_b),
                ))
                self.assertIs(group.ready, a and b and not stale_a and not stale_b)

    def test_identifiers_and_each_dependency_must_be_nonblank_strings(self):
        for bad in ("", " \t", 3, None):
            with self.subTest(name=bad), self.assertRaises(ValueError):
                Member(bad, A)
            with self.subTest(repository=bad), self.assertRaises(ValueError):
                Member("x", A, repository=bad)
            for deps in ((bad, "y"), ("y", bad)):
                with self.subTest(deps=deps), self.assertRaises(ValueError):
                    Member("x", A, depends_on=deps)

    def test_flags_require_booleans_and_collections_require_tuples(self):
        for field, value in product(("ready", "stale"), (0, 1, "false", None)):
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                Member("x", A, **{field: value})
        for field, value in product(("depends_on", "interfaces"), (["y"], "y")):
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                Member("x", A, **{field: value})

    def test_repository_alias_cannot_override_a_different_explicit_repository(self):
        self.assertEqual(Member("x", A).repository, "default")
        self.assertEqual(Member("x", A, repo="local").repository, "local")
        self.assertEqual(Member("x", A, repository="r", repo="r").repository, "r")
        with self.assertRaises(ValueError):
            Member("x", A, repository="r", repo="s")
        with self.assertRaises(ValueError):
            Member("x", A, repo=" ")

    def test_both_pin_widths_allow_leading_zeros_but_not_missing_objects(self):
        for width in (40, 64):
            pin = "0" * (width - 1) + "f"
            self.assertEqual(Member("x", pin).commit, pin)
            self.assertEqual(member(approved().advance("api", pin, []), "api").commit, pin)
            for bad in (pin[1:], pin + "1", "0" * width, pin.upper(), pin[:-1] + "g",
                        pin[:-1] + " ", pin + "\n", None, 123):
                with self.subTest(pin=bad), self.assertRaises(ValueError):
                    Member("x", bad)
                with self.subTest(advance=bad):
                    self.assert_rejected_unread("api", bad)

    def assert_rejected_unread(self, name, pin, interfaces=None):
        group = approved()
        diff = iter([SCHEMA, "tail"])
        with self.assertRaises(ValueError):
            group.advance(name, pin, diff, interfaces=interfaces)
        self.assertEqual(list(diff), [SCHEMA, "tail"])
        self.assertTrue(group.ready)
        self.assertEqual(member(group, "api").commit, A)
        self.assertEqual(member(group, "api").interfaces, (SCHEMA,))

    def test_current_pin_and_invalid_owners_leave_diff_unread(self):
        self.assert_rejected_unread("api", A)
        for declarations in (
            {"missing": ("new",)},
            {"client": ("valid",), "extra": ("new",)},
            {"api": ["new"]},
            ["other:new"],
        ):
            with self.subTest(declarations=declarations):
                self.assert_rejected_unread("api", D, declarations)

    def test_invalid_paths_fail_on_both_sides_and_exhaust_only_the_bad_diff(self):
        for bad in ("", "\t ", "/x", "C:/x", "d:x", "a\\b", "a\x00b", "a/", "a//b",
                    ".", "..", "./a", "a/./b", "a/../b", "a/..", None, 7):
            for paths in ((bad, SCHEMA, "tail"), (SCHEMA, SCHEMA, bad)):
                with self.subTest(paths=paths):
                    with self.assertRaises(ValueError):
                        Member("api", A, interfaces=paths)
                    self.assert_rejected_unread("api", D, {"client": paths})
                    diff = iter(paths)
                    group = approved()
                    with self.assertRaises(ValueError):
                        group.advance("api", D, diff)
                    self.assertEqual(list(diff), [])
                    self.assertTrue(group.ready)
                    self.assertTrue(member(group.advance("api", D, [SCHEMA]), "client").stale)

    def test_known_empty_diff_is_distinct_from_missing_or_exhausted_input(self):
        class Unsized:
            def __iter__(self):
                return iter(())

        group = approved()
        for diff in (iter([]), Unsized(), SCHEMA, None):
            with self.subTest(diff=diff), self.assertRaises(ValueError):
                group.advance("api", D, diff)
        changed = group.advance("api", D, [])
        self.assertFalse(changed.ready)
        self.assertTrue(approve(changed, "api", D).ready)


class InterfaceTests(unittest.TestCase):
    def test_internal_change_resets_only_the_new_pin_and_preserves_old_snapshot(self):
        group = approved()
        changed = group.advance("api", D, ["schema.json", SCHEMA + ".bak", "api/Schema.json"])
        self.assertFalse(changed.ready)
        self.assertEqual(member(changed, "api").commit, D)
        self.assertFalse(member(changed, "api").ready)
        for name in ("client", "extra"):
            self.assertTrue(member(changed, name).ready)
            self.assertFalse(member(changed, name).stale)
        self.assertTrue(approve(changed, "api", D).ready)
        self.assertFalse(changed.ready)
        self.assertTrue(group.ready)
        self.assertEqual(member(group, "api").commit, A)

    def test_matching_any_local_owner_invalidates_every_peer_including_unrelated(self):
        for paths in product((SCHEMA, "remote", "internal"), repeat=3):
            with self.subTest(paths=paths):
                changed = approved().advance("client", D, iter(paths))
                for name in ("api", "extra"):
                    self.assertIs(member(changed, name).stale, SCHEMA in paths)
                self.assertIs(approve(changed, "client", D).ready, SCHEMA not in paths)

    def test_identical_foreign_path_only_matches_in_its_own_repository(self):
        group = approved()
        local = group.advance("extra", D, ["remote"])
        self.assertTrue(member(local, "api").stale)
        foreign = group.advance("extra", D, [SCHEMA])
        self.assertTrue(approve(foreign, "extra", D).ready)

    def test_owner_replacement_is_detached_and_controls_subsequent_matches(self):
        owners = {"client": ("new", "literal:name")}
        group = approved()
        changed = group.advance("api", D, [], interfaces=owners)
        owners["client"] = ("mutated",)
        self.assertTrue(member(changed, "client").stale)
        self.assertTrue(member(changed, "extra").stale)
        self.assertEqual(member(changed, "api").interfaces, (SCHEMA,))
        self.assertCountEqual(member(changed, "client").interfaces, ("new", "literal:name"))
        self.assertEqual(member(group, "client").interfaces, ())
        current = approve(approve(approve(changed, "api", D), "client", B), "extra", C)
        self.assertTrue(current.ready)
        for path in ("new", "literal:name", SCHEMA, "mutated"):
            with self.subTest(path=path):
                updated = current.advance("api", "e" * 40, [path])
                self.assertIs(member(updated, "extra").stale, path != "mutated")
        cleared = current.advance("api", "e" * 40, [], interfaces={"client": ()})
        self.assertEqual(member(cleared, "client").interfaces, ())
        self.assertTrue(member(cleared, "extra").stale)

    def test_list_replacement_moves_then_removes_the_interface(self):
        group = ChangeSet((
            Member("x", A, repo="local", interfaces=(SCHEMA,), ready=True),
            Member("y", B, repository="local", ready=True),
        ))
        paths = ["local:new"]
        moved = group.advance("x", C, [], interfaces=paths)
        paths.clear()
        self.assertEqual(member(moved, "x").interfaces, ("new",))
        self.assertTrue(member(moved, "y").stale)
        current = approve(approve(moved, "x", C), "y", B)
        self.assertFalse(member(current.advance("x", D, [SCHEMA]), "y").stale)
        self.assertTrue(member(current.advance("x", D, ["new"]), "y").stale)
        cleared = current.advance("x", D, [], interfaces=[])
        self.assertTrue(member(cleared, "y").stale)
        self.assertEqual(member(cleared, "x").interfaces, ())

    def test_reordering_unchanged_declarations_preserves_approval(self):
        group = ChangeSet((
            Member("x", A, interfaces=("one", "two"), ready=True),
            Member("y", B, ready=True),
        ))
        changed = group.advance("x", C, [], interfaces=["two", "one"])
        self.assertTrue(approve(changed, "x", C).ready)


class ReviewTests(unittest.TestCase):
    def test_stale_peers_survive_internal_changes_until_individually_reviewed(self):
        group = approved()
        changed = group.advance("api", D, [SCHEMA])
        self.assertNotEqual(group.generation, changed.generation)
        with self.assertRaises(ValueError):
            changed.record_review("client", B, generation=group.generation, ready=True)
        updated = changed.advance("api", "e" * 40, ["internal"])
        self.assertTrue(member(updated, "client").stale)
        self.assertTrue(member(updated, "extra").stale)
        generation = updated.generation
        for name, pin in (("extra", C), ("api", "e" * 40), ("client", B)):
            self.assertFalse(updated.ready)
            updated = updated.record_review(name, pin, generation=generation, ready=True)
            self.assertFalse(member(updated, name).stale)
            self.assertTrue(member(updated, name).ready)
        self.assertTrue(updated.ready)

    def test_wrong_pin_and_wrong_generation_each_block_current_review(self):
        group = approved()
        changed = group.advance("api", D, [])
        with self.assertRaises(ValueError):
            approve(changed, "api", A)
        with self.assertRaises(ValueError):
            changed.record_review("api", D, generation=group.generation, ready=True)
        self.assertFalse(changed.ready)
        self.assertTrue(approve(changed, "api", D).ready)

    def test_conflict_in_either_direction_requires_a_new_assessment(self):
        for decision in (True, False):
            with self.subTest(decision=decision):
                group = ChangeSet((Member("x", A),))
                token = group.generation
                self.assertIsInstance(token, UUID)
                reviewed = group.record_review("x", A, generation=token, ready=decision)
                self.assertIs(reviewed.ready, decision)
                with self.assertRaises(ValueError):
                    reviewed.record_review("x", A, generation=token, ready=not decision)
                reopened = reviewed.reopen_review("x")
                self.assertFalse(reopened.ready)
                self.assertFalse(member(reopened, "x").ready)
                self.assertEqual(member(reopened, "x").commit, A)
                self.assertIsInstance(reopened.generation, UUID)
                self.assertNotEqual(reopened.generation, token)
                with self.assertRaises(ValueError):
                    reopened.record_review("x", A, generation=token, ready=decision)
                revised = reopened.record_review(
                    "x", A, generation=reopened.generation, ready=not decision
                )
                self.assertIs(revised.ready, not decision)
                self.assertIs(reviewed.ready, decision)

    def test_repeat_delivery_preserves_decision_and_rejects_later_conflict(self):
        group = ChangeSet((Member("x", A), Member("y", B)))
        token = group.generation
        reviewed = approve(group, "x", A)
        repeated = reviewed.record_review("x", A, generation=token, ready=True)
        self.assertTrue(member(repeated, "x").ready)
        self.assertFalse(repeated.ready)
        with self.assertRaises(ValueError):
            repeated.record_review("x", A, generation=token, ready=False)
        self.assertTrue(approve(repeated, "y", B).ready)

    def test_invalid_review_flags_cannot_approve_or_consume_the_assessment(self):
        group = ChangeSet((Member("x", A),))
        for bad in (1, 0, "false", None):
            with self.subTest(flag=bad), self.assertRaises(ValueError):
                group.record_review("x", A, generation=group.generation, ready=bad)
        self.assertTrue(approve(group, "x", A).ready)

    def test_unknown_member_cannot_receive_an_update(self):
        group = approved()
        with self.assertRaises(ValueError):
            group.advance("missing", D, [])
        with self.assertRaises(ValueError):
            group.reopen_review("missing")
        with self.assertRaises(ValueError):
            approve(group, "missing", A)
        self.assertTrue(group.ready)

    def test_mixed_histories_require_exactly_the_outstanding_assessments(self):
        # C7: each new pin owes its own review, a schema change owes both.
        for history in product(("internal", "schema", "review api", "review client"), repeat=3):
            with self.subTest(history=history):
                group = ChangeSet((
                    Member("api", A, interfaces=(SCHEMA,), ready=True),
                    Member("client", B, ready=True),
                ))
                pending = set()
                pins = iter((C, D, "e" * 40))
                pin = A
                for action in history:
                    if action in ("internal", "schema"):
                        pin = next(pins)
                        path = SCHEMA if action == "schema" else "internal"
                        group = group.advance("api", pin, [path])
                        pending.add("api")
                        if action == "schema":
                            pending.add("client")
                    else:
                        name = action.split()[1]
                        group = approve(group, name, pin if name == "api" else B)
                        pending.discard(name)
                    self.assertIs(group.ready, not pending)
                    self.assertEqual(member(group, "api").commit, pin)
                    self.assertIs(member(group, "api").ready, "api" not in pending)
                    self.assertIs(member(group, "client").stale, "client" in pending)

    def test_in_memory_workflow_emits_no_console_output(self):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            group = approved().advance("api", D, ["internal"])
            reviewed = approve(group, "api", D)
            reopened = reviewed.reopen_review("client")
            self.assertTrue(approve(reopened, "client", B).ready)
        self.assertEqual((out.getvalue(), err.getvalue()), ("", ""))

    def test_import_and_updates_do_not_write_files_or_contact_providers(self):
        # Audit hooks cannot be removed, so contain this observation in a child.
        probe = dedent("""
            import os
            import sys

            sys.path.insert(0, sys.argv[1])
            effects = []
            def observe(event, args):
                if event == "open":
                    if not args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC):
                        return
                elif event not in {
                    "os.remove", "os.rename", "os.mkdir", "os.rmdir", "os.system",
                    "socket.connect", "socket.getaddrinfo", "subprocess.Popen",
                }:
                    return
                effects.append(event)
                raise RuntimeError(event)

            sys.addaudithook(observe)
            from harness.change_set import ChangeSet, Member

            group = ChangeSet((Member("unit", "a" * 40),))
            group = group.advance("unit", "b" * 40, ["internal"])
            group = group.record_review("unit", "b" * 40, generation=group.generation, ready=True)
            if not group.ready or group.reopen_review("unit").ready or effects:
                raise RuntimeError(effects)
            print("complete")
        """)
        result = subprocess.run(
            [sys.executable, "-IBS", "-c", probe, str(Path(__file__).resolve().parents[1])],
            env={"PATH": "/usr/bin:/bin"},
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((result.stdout, result.stderr), ("complete\n", ""))
