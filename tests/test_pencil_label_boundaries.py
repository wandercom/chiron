"""Regression for U-chiron-3774-1 and docs/practices/boundary-identifiers.md.

A citation needs a complete, exactly spelled label. An exclusion fails on that
same evidence, including a label after punctuation with a variation selector.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from random import Random

import pytest

from harness.boundary_register import contains_token

_CLI = Path(__file__).resolve().parents[1] / "harness" / "boundary_register.py"

_PALETTE = (
    ("Aplat (2,4 mm) — «grisé».", "gris", False),
    ("Aplat (2,4 mm) — «grisé».", "grisé", True),
    ("Aplat (2,4 mm) — «grise».", "gris", False),
    ("grisé", "gris", False),
    ("grisé", "grisé", True),
    ("gris-fumé-clair", "gris-fumé", False),
    ("gris-fumé-clair", "gris-fumé-clair", True),
    ("gris-fumé", "gris-fumé", True),
    ("givre.lilas.écru", "givre.lilas", False),
    ("givre.lilas.écru", "givre.lilas.écru", True),
    ("givre.lilas.", "givre.lilas", True),
    ("sable-pâle:schiste-bleu", "sable-pâle", True),
    ("sable-pâle:schiste-bleu", "schiste-bleu", True),
    ("gris‼bleu", "bleu", True),
    ("gris‼\ufe0fbleu", "bleu", True),
)


@pytest.mark.parametrize(
    ("text", "label", "expected"),
    (*_PALETTE, ("", "gris", False), ("gris", "", False)),
)
def test_only_complete_pencil_labels_match(text: str, label: str, expected: bool) -> None:
    """A partial citation or a lost label at punctuation reverses a register decision."""
    assert contains_token(text, label) is expected


@pytest.mark.parametrize(
    ("name", "fragment"),
    [
        # An accent can be just outside the requested literal or on its own edge.
        ("ébleu", "bleu"),
        ("bleuÇ", "bleu"),
        ("xécru", "écru"),
        ("grisés", "grisé"),
        ("brun-écru", "écru"),
        ("grisé_2", "grisé"),
        ("2écru", "écru"),
        # A segment across a dot or slash still belongs to the same name.
        ("fumé.givre.lilas", "givre.lilas"),
        ("givre.fumé.clair", "givre.fumé"),
        ("ciel.écru.pâle", "écru.pâle"),
        ("givre/lilas/écru", "givre/lilas"),
        ("fumé/givre/lilas", "givre/lilas"),
        ("givre/fumé/clair", "givre/fumé"),
        ("ciel/écru/pâle", "écru/pâle"),
        # A mixed name can continue across either separator already in the label.
        ("doré/azur.mat/lin", "azur.mat/lin"),
        ("azur.mat/lin.île", "azur.mat/lin"),
        # Combining accents belong to the letter even at the cut or across a dot.
        ("grise\u0301", "grise"),
        ("e\u0301bleu", "bleu"),
        ("grise\u0301-clair", "grise\u0301"),
        ("fume\u0301.givre.lilas", "givre.lilas"),
        # The selector styles an identifier digit here, unlike the punctuation in ‼️.
        ("gris1\ufe0fbleu", "bleu"),
        ("grisé, égris", "gris"),
    ],
)
def test_neither_edge_can_split_a_longer_name(name: str, fragment: str) -> None:
    assert contains_token(name, fragment) is False


@pytest.mark.parametrize(
    ("text", "label"),
    [
        ("«écru»", "écru"),
        ("givre.fumé. Puis bleu.", "givre.fumé"),
        ("«givre/lilas/écru»", "givre/lilas/écru"),
        ("grise\u0301.", "grise\u0301"),
        ("gris‼\ufe0ebleu", "bleu"),
        ("gris‼\ufe0fbleu", "gris"),
        ("grisé⁉\ufe0fécru", "écru"),
        ("grisé, égris, puis gris.", "gris"),
        ("gris et grisé", "gris"),
        ("palette.émail", "émail"),
        ("émail.mat/été", "émail.mat"),
        ("émail.mat/été", "/été"),
        # A keycap changes the appearance of # without extending the label.
        ("Carte #gris", "gris"),
        ("Carte #\ufe0f\u20e3gris", "gris"),
    ],
)
def test_punctuation_and_other_occurrences_cannot_hide_a_label(text: str, label: str) -> None:
    assert contains_token(text, label) is True


@pytest.mark.parametrize(
    ("text", "different"),
    [
        ("grisé", "Grisé"),
        ("grisé", "grisÉ"),
        ("grisé", "grise"),
        ("grisé", "grise\u0301"),
        ("grise\u0301", "grisé"),
    ],
)
def test_matching_cannot_fold_case_strip_accents_or_normalize(text: str, different: str) -> None:
    assert contains_token(text, different) is False


@pytest.mark.parametrize("seed", range(1, 11))
def test_repeated_and_reordered_lookups_keep_their_answers(seed: int) -> None:
    rng = Random(seed)
    actions = list(_PALETTE)
    for _ in range(50 - len(actions)):
        # Construct one longer name. Its strict prefix or suffix cannot stand alone.
        join = rng.choice(("", "-", "_", ".", "/"))
        short = rng.choice(("écru", "ocre", "vert")) + join + rng.choice(("rosé", "lin", "azur"))
        accent = rng.choice(("É", "à", "ï", "ç", "ñ", "û", "e\u0301"))
        whole = rng.choice((short + join + accent, accent + join + short))
        actions.append(rng.choice(((whole, short, False), (whole, whole, True))))
    rng.shuffle(actions)

    # Check every replay against the contract, even if the first pass was wrong.
    errors = []
    for order, batch in (("first", actions), ("repeat", actions), ("reverse", reversed(actions))):
        for index, (text, label, expected) in enumerate(batch, 1):
            actual = contains_token(text, label)
            if actual is not expected:
                errors.append((order, index, text, label, expected, actual))
    assert not errors, (seed, errors[0])


def _files(root: Path) -> dict[Path, tuple[bytes, int]]:
    return {
        path: (path.read_bytes(), path.stat().st_mtime_ns)
        for path in root.rglob("*")
        if path.is_file()
    }


def _run_cli(folder: Path, *args: str | Path) -> subprocess.CompletedProcess[str]:
    before = _files(folder)
    result = subprocess.run(
        [sys.executable, "-B", _CLI, *args],
        cwd=folder,
        env={"PATH": os.defpath, "PYTHONUTF8": "1"},
        capture_output=True,
        encoding="utf-8",
        timeout=5,
    )
    assert _files(folder) == before, "cite and verify must leave the supplied files untouched"
    return result


def _write_and_digest(path: Path, text: str) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = text.encode("utf-8")
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


@pytest.mark.parametrize(
    ("text", "label", "line"),
    [
        ("grise", "gris", None),
        ("grisé", "gris", None),
        ("grisé", "grisé", 1),
        ("grisé\ngris\n", "gris", 2),
    ],
)
def test_cite_refuses_a_fragment_and_reports_the_exact_line(
    tmp_path: Path, text: str, label: str, line: int | None
) -> None:
    base = tmp_path / "target"
    digest = _write_and_digest(base / "palette.txt", text)
    result = _run_cli(
        tmp_path,
        "cite",
        "--kind",
        "file",
        "--base",
        base,
        "--path",
        "palette.txt",
        "--value",
        label,
    )
    if line is None:
        assert result.returncode == 1, result
        assert f"palette.txt does not contain '{label}'" in result.stderr
        assert not result.stdout
    else:
        assert result.returncode == 0, result
        assert not result.stderr
        assert json.loads(result.stdout) == {
            "kind": "file",
            "path": "palette.txt",
            "line": line,
            "sha256": digest,
        }


def _file_record(target: Path, path: str, text: str) -> dict[str, str | int]:
    digest = _write_and_digest(target / path, text)
    return {"kind": "file", "path": path, "line": 1, "sha256": digest}


def _write_register(run: Path, target: Path, relation: str, label: str, evidence: str) -> str:
    """Supply valid digests independently of cite so a refused citation reaches verify."""
    source = _file_record(target, "pencils.txt", label)
    if relation == "equal":
        source_role, record_role = "defines", "consumes"
        record = _file_record(target, "palette.txt", evidence)
    else:
        source_role, record_role = "presents", "denies"
        path = "artifacts/boundary-observations/palette.txt"
        record = {
            "kind": "observation",
            "root": "run",
            "path": path,
            "sha256": _write_and_digest(run / path, evidence),
            "command": "cat palette.txt",
            "observed_at": "2026-01-01T00:00:00+00:00",
        }
    entry = {
        "id": "pencil-label",
        "kind": "label",
        "relation": relation,
        "description": "Check a pencil label against the palette",
        "sides": [
            {"party": "tray", "role": source_role, "value": label, "records": [source]},
            {"party": "swatch", "role": record_role, "value": label, "records": [record]},
        ],
    }
    register = {"schema": "boundary-register/1", "entries": [entry]}
    return _write_and_digest(run / "artifacts/boundary-register.json", json.dumps(register))


@pytest.mark.parametrize(
    ("relation", "label", "evidence", "failure"),
    [
        ("equal", "grisé", "grisé", None),
        ("equal", "gris", "grise", "palette.txt:1 does not contain 'gris'"),
        ("equal", "gris", "grisé", "palette.txt:1 does not contain 'gris'"),
        ("equal", "gris", "grisé\ngris\n", "palette.txt:1 does not contain 'gris'"),
        ("absent", "gris", "grise", None),
        ("absent", "gris", "grisé", None),
        ("absent", "bleu", "gris‼bleu", "LEAK: 'bleu'"),
        ("absent", "bleu", "gris‼\ufe0fbleu", "LEAK: 'bleu'"),
        ("absent", "bleu", "gris‼\ufe0fbleué", None),
        ("absent", "gris", "Carte #\ufe0f\u20e3gris", "LEAK: 'gris'"),
        ("absent", "gris", "Carte #\ufe0f\u20e3grisé", None),
    ],
)
def test_verify_rejects_partial_citations_and_prohibited_observed_labels(
    tmp_path: Path, relation: str, label: str, evidence: str, failure: str | None
) -> None:
    run = tmp_path / "run"
    target = tmp_path / "target"
    digest = _write_register(run, target, relation, label, evidence)
    result = _run_cli(tmp_path, "verify", "--root", run, "--workdir", target)

    if failure is None:
        assert result.returncode == 0, result
        assert not result.stderr
        assert "1 entry verified" in result.stdout
        assert digest in result.stdout
        assert "FAIL" not in result.stdout
    else:
        assert result.returncode == 1, result
        findings = [line for line in result.stdout.splitlines() if line.startswith("FAIL")]
        assert len(findings) == 1, result.stdout
        assert "pencil-label" in findings[0] and "[swatch]" in findings[0]
        assert failure in findings[0]


def test_an_edited_palette_must_still_contain_the_original_label(tmp_path: Path) -> None:
    """A moved whole label keeps a citation valid. A longer name alone must invalidate it."""
    run = tmp_path / "run"
    target = tmp_path / "target"
    candidate = tmp_path / "candidate"
    _write_register(run, target, "equal", "gris", "gris")
    _write_and_digest(candidate / "pencils.txt", "gris")
    args = ("verify", "--root", run, "--workdir", target, "--candidate", candidate)

    _write_and_digest(candidate / "palette.txt", "Papier — «grisé».")
    missing = _run_cli(tmp_path, *args)
    assert missing.returncode == 1, missing
    assert "swatch" in missing.stdout and "palette.txt" in missing.stdout
    assert "'gris'" in missing.stdout

    _write_and_digest(candidate / "palette.txt", "Papier — «grisé».\nBordure — «gris».")
    restored = _run_cli(tmp_path, *args)
    assert restored.returncode == 0, restored
    assert "1 entry verified" in restored.stdout
