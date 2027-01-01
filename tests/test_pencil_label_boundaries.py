"""Regression tests for U-chiron-3774-1 and docs/practices/boundary-identifiers.md.

A longer name cannot supply evidence for a shorter one. Conversely, an exclusion
must still catch a whole label next to punctuation, even when the punctuation
carries combining marks.
"""

import hashlib
import json
import os
import random
import subprocess
import sys
from pathlib import Path

import pytest

from harness.boundary_register import contains_token

SCRIPT = Path(__file__).resolve().parents[1] / "harness" / "boundary_register.py"
APLAT = "Aplat (2,4 mm) — «grisé»."
PAIR = "sable-pâle:schiste-bleu"
KEYCAP = "Carte #\ufe0f\u20e3gris"


def _label_queries(seed):
    rng = random.Random(seed)
    queries = [
        (APLAT, "gris", False),
        (APLAT, "grisé", True),
        ("Aplat (2,4 mm) — «grise».", "gris", False),
        ("gris-fumé-clair", "gris-fumé", False),
        ("gris-fumé-clair", "gris-fumé-clair", True),
        ("givre.lilas.écru", "givre.lilas", False),
        ("givre.lilas.écru", "givre.lilas.écru", True),
        ("givre.lilas.", "givre.lilas", True),
        (PAIR, "sable-pâle", True),
        (PAIR, "schiste-bleu", True),
    ]

    # Ten fixed examples plus ten groups of four give 50 actions per seed.
    # Extending either edge directly or with the label's own separator makes
    # one longer name. A separate occurrence after a colon restores the match.
    for _ in range(10):
        first, last = rng.sample(("écru", "fumé", "azur", "été", "brun", "pâle"), 2)
        separator = rng.choice((".", "/", "-", "_"))
        label = first + separator + last
        extension = rng.choice(("", separator))
        letter = rng.choice(("é", "Ç", "ñ", "λ", "墨"))
        left = letter + extension + label
        right = label + extension + letter
        queries.extend(
            [
                (left, label, False),
                (right, label, False),
                (right, right, True),
                (f"{left}:{label}", label, True),
            ]
        )
    rng.shuffle(queries)
    return queries


@pytest.mark.parametrize("seed", range(1, 11))
def test_whole_labels_survive_repeated_and_reversed_queries(seed):
    """A cached answer for a label or a citation alone would depend on query order."""
    queries = _label_queries(seed)
    history = queries + queries + queries[::-1]
    # Exercise the full history even when an early query exposes a regression.
    answers = [contains_token(text, value) for text, value, _ in history]
    for index, (text, value, expected) in enumerate(history):
        assert answers[index] is expected, (seed, index, text, value)


@pytest.mark.parametrize(
    ("text", "value", "expected"),
    [
        ("grisé", "gris", False),
        ("égris", "gris", False),
        ("gris2", "gris", False),
        ("gris_bleu", "gris", False),
        ("gris-bleu", "gris", False),
        ("grisé, égris", "gris", False),
        ("grisé, gris", "gris", True),
        ("gris, grisé", "gris", True),
        ("bleu-écru", "écru", False),
        ("2écru", "écru", False),
        ("fumé_2", "fumé", False),
        ("fumée", "fumé", False),
        ("été.givre.lilas", "givre.lilas", False),
        ("givre.écru.lilas", "écru.lilas", False),
        ("givre.fumé.clair", "givre.fumé", False),
        ("été/givre/lilas", "givre/lilas", False),
        ("givre/lilas/écru", "givre/lilas", False),
        ("givre/écru/lilas", "écru/lilas", False),
        ("/fumé/clair", "/fumé", False),
        # Only a separator already in the name continues it across punctuation.
        ("teinte.gris", "gris", True),
        ("teinte.écru", "écru", True),
        ("givre.lilas/écru", "givre.lilas", True),
        ("givre/lilas.écru", "givre/lilas", True),
        ("givre.fumé. Écru.", "givre.fumé", True),
        ("givre/lilas.", "givre/lilas", True),
        ("nuancier/écru", "/écru", True),
        ("é:gris", ":gris", True),
        ("gris:é", "gris:", True),
        ("«gris-fumé»", "gris-fumé", True),
        ("Grisé", "grisé", False),
        ("grisÉ", "grisé", False),
        ("grise", "grisé", False),
        ("grise\u0301", "grisé", False),
        ("grisé", "grise\u0301", False),
        ("grise\u0301", "grise\u0301", True),
    ],
)
def test_only_exact_whole_names_match(text, value, expected):
    """Folding case, normalizing accents or treating every dot as a joiner loses literals."""
    assert contains_token(text, value) is expected


@pytest.mark.parametrize(
    ("text", "value", "expected"),
    [
        ("grise\u0301", "grise", False),
        ("e\u0301gris", "gris", False),
        ("e\u0327\u0301gris", "gris", False),
        ("grise\u0301-clair", "grise\u0301", False),
        ("e\u0301.givre.lilas", "givre.lilas", False),
        ("givre/fume\u0301/clair", "givre/fume\u0301", False),
        ("1\ufe0f\u20e3gris", "gris", False),
        (KEYCAP, "gris", True),
        (KEYCAP + "é", "gris", False),
        ("Carte *\ufe0f\u20e3gris", "gris", True),
        ("Carte !\u0301gris", "gris", True),
        ("#\ufe0f\u20e3.givre.lilas", "givre.lilas", True),
        ("gris#\ufe0f\u20e3bleu", "gris#\ufe0f\u20e3", True),
    ],
)
def test_combining_marks_inherit_their_base(text, value, expected):
    """Always joining hides labels after keycaps. Always splitting accepts partial names."""
    assert contains_token(text, value) is expected


def _files(directory):
    return {
        path: (path.read_bytes(), path.stat().st_mtime_ns)
        for path in directory.rglob("*")
        if path.is_file()
    }


def _run_read_only(directory, *args):
    before = _files(directory)
    result = subprocess.run(
        [sys.executable, "-B", SCRIPT, *args],
        cwd=directory,
        env={"PATH": os.defpath, "PYTHONUTF8": "1"},
        capture_output=True,
        encoding="utf-8",
        timeout=5,
        check=False,
    )
    assert _files(directory) == before
    return result


def _cite(directory, text, value):
    # Keep the base distinct from the working directory so ignoring --base fails.
    base = directory / "target"
    base.mkdir(exist_ok=True)
    (base / "palette.txt").write_bytes(text.encode("utf-8"))
    options = ("--kind", "file", "--base", base, "--path", "palette.txt")
    return _run_read_only(directory, "cite", *options, "--value", value)


@pytest.mark.parametrize("text", ["grisé", APLAT, "grise"])
def test_cite_refuses_evidence_containing_only_the_longer_name(tmp_path, text):
    result = _cite(tmp_path, text, "gris")
    assert result.returncode == 1, result
    assert "palette.txt does not contain 'gris'" in result.stderr
    assert result.stdout == ""


def test_cite_tracks_the_exact_line_and_whole_file_digest_after_edits(tmp_path):
    for text, value, line in [
        ("gris\n", "gris", 1),
        (f"Nuancier\n{KEYCAP}\n", "gris", 2),
        (f"{APLAT}\n", "grisé", 1),
        (f"{APLAT}\nBleu\n«gris».\n", "gris", 3),
    ]:
        result = _cite(tmp_path, text, value)
        assert result.returncode == 0, result
        record = json.loads(result.stdout)
        assert record["kind"] == "file"
        assert record["path"] == "palette.txt"
        assert record["line"] == line
        assert record["sha256"] == hashlib.sha256(text.encode("utf-8")).hexdigest()


def _file_record(target, filename, text):
    data = (text + "\n").encode("utf-8")
    (target / filename).write_bytes(data)
    return {
        "kind": "file",
        "path": filename,
        "line": 1,
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def _verify_policy(directory, subject, policy):
    run = directory / "run"
    target = directory / "target"
    # Bind both sides to the actual bytes independently of cite. A stale digest
    # or a missing literal for the denying party would test a different refusal.
    exclusion = _file_record(target, "palette.txt", policy)
    entry = {
        "id": "palette-exclusion",
        "kind": "label",
        "relation": "absent",
        "description": "The sample label must stay out of the palette.",
        "sides": [
            {"party": "sample", "role": "presents", "value": "gris", "records": [subject]},
            {"party": "palette", "role": "denies", "value": "Carte", "records": [exclusion]},
        ],
    }
    data = json.dumps({"schema": "boundary-register/1", "entries": [entry]}).encode("utf-8")
    (run / "artifacts" / "boundary-register.json").write_bytes(data)
    result = _run_read_only(directory, "verify", "--root", run, "--workdir", target)
    return result, hashlib.sha256(data).hexdigest()


@pytest.mark.parametrize(
    ("prohibited", "permitted"),
    [(KEYCAP, "Carte grise"), ("Carte gris", "Carte grisé")],
)
def test_verify_rechecks_edited_exclusion_records(tmp_path, prohibited, permitted):
    """Ignoring styled punctuation misses a leak. Matching a prefix invents one."""
    (tmp_path / "run" / "artifacts").mkdir(parents=True)
    target = tmp_path / "target"
    target.mkdir()
    subject = _file_record(target, "label.txt", "gris")

    refused, _ = _verify_policy(tmp_path, subject, prohibited)
    assert refused.returncode == 1, refused
    assert any(
        line.startswith("FAIL") and "LEAK: 'gris'" in line for line in refused.stdout.splitlines()
    ), refused.stdout

    accepted, digest = _verify_policy(tmp_path, subject, permitted)
    assert accepted.returncode == 0, accepted.stdout + accepted.stderr
    assert digest in accepted.stdout
    assert "FAIL" not in accepted.stdout + accepted.stderr
    assert "LEAK:" not in accepted.stdout + accepted.stderr
