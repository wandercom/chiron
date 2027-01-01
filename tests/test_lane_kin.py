"""The Coder's and the Tester's changes to the repository's .kin come together afterwards."""

from __future__ import annotations

import json
import subprocess
import sys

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


def _linked(name: str, *targets: str) -> str:
    links = [{"target": each, "target_title": f"{each} title", "type": "relates_to"}
             for each in targets]
    return json.dumps({"id": name, "title": f"{name} title", "connections": links},
                      sort_keys=True, separators=(",", ":")) + "\n"


@pytest.fixture
def prepared(tmp_path):
    """Both authors, each prepared from a repository's .kin with what is withheld from it."""
    def prepare(files, *, coder=(), tester=(), records=None):
        source = tmp_path / "source"
        for name, text in {"src/app.py": "code\n", **files}.items():
            (source / name).parent.mkdir(parents=True, exist_ok=True)
            (source / name).write_text(text)
        for command in (["init", "-q"], ["add", "."],
                        ["-c", "user.name=F", "-c", "user.email=f@example.invalid", "commit",
                         "-qm", "source"]):
            subprocess.run(["git", "-C", str(source), *command], check=True)
        runs = tmp_path / "runs"
        run_record.create(runs, "task", source, b"Implement public behavior")
        for role, without in (("coder", coder), ("tester", tester)):
            role_inputs.prepare(runs, "task", role, tmp_path / role, [], list(without),
                                (records or {}).get(role, []))
        for role in lane_kin.AUTHORS:
            role_inputs.verify(runs, "task", role, tmp_path / role)
        return runs, source, tmp_path / "coder", tmp_path / "tester"
    return prepare


@pytest.mark.parametrize("withheld", [".kin", EXPORT])
def test_knowledge_withheld_from_an_author_is_not_taken_as_removed_by_it(prepared, withheld):
    runs, source, coder, tester = prepared({EXPORT: _note("b-how-it-works") + _note("d-stale")},
                                           tester=[withheld])
    assert not (tester / EXPORT).exists()
    (coder / EXPORT).write_text(_note("b-how-it-works") + _note("c-coder"))
    (tester / EXPORT).parent.mkdir(exist_ok=True)
    (tester / EXPORT).write_text(_note("a-tester"))

    result = _combine(runs, source)

    assert (source / EXPORT).read_text() == (
        _note("a-tester") + _note("b-how-it-works") + _note("c-coder"))
    assert result["added"] == {"coder": 1, "tester": 1} and result["conflicts"] == []


def test_an_untouched_coder_does_not_remove_what_was_withheld_from_it(prepared):
    runs, source, *_ = prepared({EXPORT: _note("b-oracle"), ".kin/config": "name: x\n"},
                                coder=[".kin"])
    assert _combine(runs, source)["changed"] == []


@pytest.mark.parametrize("name", [EXPORT, ".kin/knowledge.json"])
def test_a_withheld_record_stays_out_of_sight_and_in_the_repository(prepared, name):
    text = _linked("a-rule", "b-how-it-works", "d-plain") + _note("b-how-it-works") + _note(
        "d-plain")
    rows = {role_inputs.record_digest(row): row for row in map(json.loads, text.splitlines())}
    if name.endswith(".json"):
        text = json.dumps({"schema": "kindex-evidence/1", "records": rows}, indent=2,
                          sort_keys=True) + "\n"
    runs, source, coder, tester = prepared({name: text}, records={"tester": ["b-how-it-works"]})
    assert "b-how-it-works" not in (tester / name).read_text()
    assert (coder / name).read_text() == text
    assert _combine(runs, source)["changed"] == []

    # The Tester corrects the record that linked to it, and removes another.
    shown = lane_kin._records(name, (tester / name).read_bytes()).values()
    edited = [{**row, "title": "corrected"} for row in shown if row["id"] == "a-rule"]
    (tester / name).write_bytes(role_inputs.knowledge_bytes(name, edited, text.encode()))
    _combine(runs, source)

    after = {row["id"]: row for row in lane_kin._records(
        name, (source / name).read_bytes()).values()}
    assert set(after) == {"a-rule", "b-how-it-works"}
    assert after["a-rule"]["title"] == "corrected"
    assert "b-how-it-works" in [link["target"] for link in after["a-rule"]["connections"]]


@pytest.mark.parametrize("name", [EXPORT, ".kin/knowledge.json"])
@pytest.mark.parametrize("narrowed", ["coder", "tester"])
def test_both_authors_changing_one_record_loses_no_link_withheld_from_one(
        prepared, name, narrowed):
    """Whichever of them is read first, the other's version keeps the link it never saw."""
    text = _linked("a-rule", "b-how-it-works", "d-plain") + _note("b-how-it-works") + _note(
        "d-plain")
    if name.endswith(".json"):
        rows = {role_inputs.record_digest(row): row for row in map(json.loads, text.splitlines())}
        text = json.dumps({"schema": "kindex-evidence/1", "records": rows}) + "\n"
    runs, source, coder, tester = prepared({name: text}, records={narrowed: ["b-how-it-works"]})
    for role, clone in (("coder", coder), ("tester", tester)):
        shown = lane_kin._records(name, (clone / name).read_bytes()).values()
        rows = [{**row, "title": f"by the {role}"} if row["id"] == "a-rule" else row
                for row in shown]
        (clone / name).write_bytes(role_inputs.knowledge_bytes(name, rows, text.encode()))

    result = _combine(runs, source)

    after = lane_kin._records(name, (source / name).read_bytes()).values()
    versions = {row["title"]: {link["target"] for link in row["connections"]}
                for row in after if row["id"] == "a-rule"}
    assert versions == dict.fromkeys(("by the coder", "by the tester"),
                                     {"b-how-it-works", "d-plain"})
    assert {row["id"] for row in after} == {"a-rule", "b-how-it-works", "d-plain"}
    assert result["conflicts"] == []


def test_a_withheld_file_an_author_wrote_anew_is_left_to_the_validator(prepared):
    runs, source, _, tester = prepared({".kin/config": "name: x\n"}, tester=[".kin"])
    (tester / ".kin").mkdir()
    (tester / ".kin/config").write_text("name: tester\n")
    assert _combine(runs, source)["conflicts"] == [
        ".kin/config: an author it was withheld from wrote one of its own"]
    assert (source / ".kin/config").read_text() == "name: x\n"


def test_records_in_a_second_form_are_left_to_the_validator(prepared):
    runs, source, _, tester = prepared(
        {".kin/knowledge.json": '{"records": {}, "schema": "kindex-evidence/1"}\n'},
        tester=[".kin"])
    (tester / ".kin").mkdir()
    (tester / EXPORT).write_text(_note("a-tester"))
    assert _combine(runs, source)["conflicts"] == [
        f"{EXPORT}: the repository keeps its records in .kin/knowledge.json"]


def test_a_testers_map_of_what_it_was_given_drops_nothing_else(prepared, tmp_path, monkeypatch):
    """The stand-in merges as Kindex does: what both the base and one side lack is dropped."""
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "kin").write_text(f"""#!{sys.executable}
import json, sys
read = lambda path: {{node["id"]: node for node in json.loads(
    open(path).read() or "{{}}").get("nodes", [])}}
base, ours, theirs = map(read, sys.argv[2:5])
kept = {{i: n for i, n in {{**theirs, **ours}}.items()
        if (i in ours and i in theirs) or base.get(i) != n}}
open(sys.argv[3], "w").write(json.dumps({{"nodes": [kept[i] for i in sorted(kept)]}}) + "\\n")
""")
    (tools / "kin").chmod(0o755)
    monkeypatch.setenv("FACTORY_KINDEX_LITE_BIN", str(tools / "kindex-lite"))

    def index(*names):
        return json.dumps({"nodes": [{"id": name} for name in names]}) + "\n"

    name = ".kin/index.json"
    runs, source, coder, tester = prepared({name: index("app", "old")})
    (coder / name).write_text(index("app", "new"))
    (tester / name).write_text(index("spec"))

    assert _combine(runs, source)["conflicts"] == []
    assert json.loads((source / name).read_text()) == json.loads(index("app", "new", "spec"))


#: As Chiron's own notes are written: no ids, and not in Kindex's order or spelling.
UNNAMED = ('{"audience": "team", "type": "concept", "title": "Zoning", "content": "a"}\n'
           '{"audience": "team", "type": "rule", "title": "Access", "content": "b"}\n')


def _commit(source, message):
    subprocess.run(["git", "-C", str(source), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(source), "-c", "user.name=F", "-c",
                    "user.email=f@example.invalid", "commit", "-qm", message], check=True)


@pytest.fixture
def unnamed(tmp_path):
    source = tmp_path / "source"
    (source / ".kin").mkdir(parents=True)
    (source / EXPORT).write_text(UNNAMED)
    subprocess.run(["git", "-C", str(source), "init", "-q"], check=True)
    _commit(source, "source")
    run_record.create(tmp_path / "runs", "task", source, b"Implement public behavior")
    return tmp_path / "runs", source, tmp_path / "coder", tmp_path / "tester"


def test_a_note_added_to_records_without_ids_changes_no_other_line(unnamed):
    runs, source, coder, tester = unnamed
    role_inputs.prepare(runs, "task", "coder", coder, [], [])
    role_inputs.prepare(runs, "task", "tester", tester, [], [])
    (coder / EXPORT).write_text(UNNAMED + _note("c-coder"))
    (tester / EXPORT).write_text(UNNAMED + _note("a-tester"))

    result = _combine(runs, source)

    assert result["conflicts"] == []
    assert (source / EXPORT).read_text() == UNNAMED + _note("c-coder") + _note("a-tester")


def test_a_record_without_an_id_is_withheld_by_its_title(unnamed):
    runs, source, coder, tester = unnamed
    role_inputs.prepare(runs, "task", "coder", coder, [], [])
    role_inputs.prepare(runs, "task", "tester", tester, [], [], exclude_records=["Access"])
    first, _ = UNNAMED.splitlines(keepends=True)
    assert (tester / EXPORT).read_text() == first
    (tester / EXPORT).write_text(first + _note("a-tester"))

    assert _combine(runs, source)["conflicts"] == []
    assert (source / EXPORT).read_text() == UNNAMED + _note("a-tester")


def test_what_the_validator_did_to_a_file_neither_author_changed_stays(authors):
    runs, source, coder, _ = authors
    (source / ".kin/config").write_text("name: validator\n")
    (coder / EXPORT).write_text(_note("b-shared") + _note("c-coder") + _note("d-stale"))

    result = _combine(runs, source)

    assert result["written"] == [EXPORT]
    assert (source / ".kin/config").read_text() == "name: validator\n"


def test_a_file_the_validator_removed_and_an_author_changed_is_not_brought_back(authors):
    runs, source, coder, _ = authors
    (source / EXPORT).unlink()
    (coder / EXPORT).write_text(_note("b-shared") + _note("c-coder") + _note("d-stale"))

    with pytest.raises(ValueError, match="already differs"):
        _combine(runs, source)

    assert not (source / EXPORT).exists()
