"""The Coder's and the Tester's changes to the repository's .kin come together afterwards."""

from __future__ import annotations

import json
import subprocess

import pytest

from harness import lane_kin, role_inputs, run_record

EXPORT = ".kin/knowledge.jsonl"


def _note(name: str) -> str:
    return json.dumps({"id": name, "title": f"{name} title"}, sort_keys=True,
                      separators=(",", ":")) + "\n"


@pytest.fixture
def authors(tmp_path):
    source = tmp_path / "source"
    (source / ".kin").mkdir(parents=True)
    (source / EXPORT).write_text(_note("b-shared") + _note("d-stale"))
    (source / ".kin/config").write_text("name: fixture\n")
    for command in (["init", "-q"], ["add", "."],
                    ["-c", "user.name=F", "-c", "user.email=f@example.invalid", "commit", "-qm",
                     "source"]):
        subprocess.run(["git", "-C", str(source), *command], check=True)
    runs = tmp_path / "runs"
    run_record.create(runs, "task", source, b"Implement public behavior")
    coder, tester = tmp_path / "coder", tmp_path / "tester"
    role_inputs.prepare(runs, "task", "coder", coder, [], [])
    role_inputs.prepare(runs, "task", "tester", tester, [], [])
    return runs, source, coder, tester


def _combine(runs, into=None):
    return lane_kin.run(runs, "task", into)


def test_what_either_author_recorded_is_kept(authors):
    runs, source, coder, tester = authors
    (coder / EXPORT).write_text(_note("b-shared") + _note("c-coder") + _note("d-stale"))
    (tester / EXPORT).write_text(_note("a-tester") + _note("b-shared") + _note("d-stale"))

    result = _combine(runs, source)

    assert (source / EXPORT).read_text() == (
        _note("a-tester") + _note("b-shared") + _note("c-coder") + _note("d-stale"))
    assert result["added"] == {"coder": 1, "tester": 1}


def test_what_one_author_removed_stays_removed(authors):
    runs, source, coder, _ = authors
    (coder / EXPORT).write_text(_note("b-shared"))

    _combine(runs, source)

    assert (source / EXPORT).read_text() == _note("b-shared")


def test_a_file_both_changed_is_left_to_the_validator(authors):
    runs, source, coder, tester = authors
    (coder / ".kin/config").write_text("name: coder\n")
    (coder / EXPORT).write_text(_note("b-shared") + _note("c-coder") + _note("d-stale"))
    (tester / ".kin/config").write_text("name: tester\n")

    result = _combine(runs, source)

    assert result["conflicts"] == [".kin/config: both authors changed it"]
    assert (source / EXPORT).read_text() == _note("b-shared") + _note("d-stale")


def test_an_unreadable_export_is_named(authors):
    runs, source, coder, _ = authors
    (coder / EXPORT).write_text("not a record\n")

    result = _combine(runs, source)

    assert [item.partition(":")[0] for item in result["conflicts"]] == [EXPORT]


def test_a_lanes_private_store_links_and_events_are_never_taken(authors, tmp_path):
    runs, source, coder, _ = authors
    secret = tmp_path / "secret"
    secret.write_text("outside the project")
    for name in (".kin/local/private.txt", ".kin/events/claim.json"):
        (coder / name).parent.mkdir(parents=True, exist_ok=True)
        (coder / name).write_text("the coder's own")
    (coder / ".kin/linked").symlink_to(secret)

    assert _combine(runs, source)["changed"] == []


def test_a_candidate_with_knowledge_of_its_own_is_not_overwritten(authors):
    runs, source, coder, _ = authors
    (coder / EXPORT).write_text(_note("b-shared") + _note("c-coder") + _note("d-stale"))
    (source / EXPORT).write_text(_note("e-validator"))

    with pytest.raises(ValueError, match="already differs"):
        _combine(runs, source)
