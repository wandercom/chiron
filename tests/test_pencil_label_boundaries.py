"""Regression for U-chiron-3774-1 and docs/practices/boundary-identifiers.md.

Only a whole, exactly spelled label can support a citation. The examples and
the longer names built from them provide the expected answers independently.
"""

import hashlib
import json
import os
import random
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from harness.boundary_register import (
    REGISTER_NAME,
    SCHEMA,
    Roots,
    cite,
    contains_token,
    verify_register,
)

SCRIPT = Path(__file__).resolve().parents[1] / "harness" / "boundary_register.py"


@pytest.mark.parametrize("seed", range(1, 11))
def test_repeated_and_reordered_label_queries(seed: int) -> None:
    """A partial match or a result that depends on the previous query fails the replay."""
    rng = random.Random(seed)
    queries = [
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
    ]
    # Extending either end yields a new name. Only the full name is in the sample.
    for label, separator in (("gris", ""), ("givre.lilas", "."), ("givre/lilas", "/")):
        prefix = rng.choice(("fumé", "doré", "cuivré", "glace\u0301"))
        suffix = rng.choice(("étain", "Ébène", "âpre", "île"))
        for longer in (prefix + separator + label, label + separator + suffix):
            queries.append((longer, label, False))
            queries.append((longer, longer, True))

    rng.shuffle(queries)
    actions = queries + queries[::-1]
    assert len(actions) == 50
    failures = []
    for step, (text, label, expected) in enumerate(actions, 1):
        actual = contains_token(text, label)
        if actual is not expected:
            failures.append(f"{step}: {text!r}, {label!r} expected {expected}, got {actual!r}")
    assert not failures, f"seed {seed}\n" + "\n".join(failures)


@pytest.mark.parametrize(
    "edge",
    ["é", "Ω", "\u0301", "\u093e", "\u20dd"],
    ids=["accented", "greek", "nonspacing-mark", "spacing-mark", "enclosing-mark"],
)
@pytest.mark.parametrize("label, sep", [("gris", ""), ("brun.gris", "."), ("brun/gris", "/")])
def test_unicode_on_either_side_of_the_boundary(label: str, sep: str, edge: str) -> None:
    """Neither a Unicode letter nor a combining mark can split an identifier."""
    assert contains_token(f"«{label}{edge}»", label + edge) is True
    # Put the character outside the query, then inside its first or last position.
    assert contains_token(f"ocre{edge}{sep}{label}", label) is False
    assert contains_token(f"{label}{sep}{edge}bleu", label) is False
    assert contains_token(f"ocre{sep}{edge}{label}", edge + label) is False
    assert contains_token(f"{label}{edge}{sep}bleu", label + edge) is False


@pytest.mark.parametrize(
    "text, label, expected",
    [
        ("grisé", "Grisé", False),
        ("grisé", "grisÉ", False),
        ("grisé", "grise", False),
        ("grisé", "grise\u0301", False),
        ("grise\u0301", "grisé", False),
        ("grise\u0301", "grise\u0301", True),
        ("grisé_2", "grisé", False),
        ("2écru", "écru", False),
        ("grisé, gris.", "gris", True),
        ("palette.écru", "écru", True),
        ("givre.lilas", "givre.lilas", True),
        ("givre.lilas. Écru", "givre.lilas", True),
        ("givre.lilas/écru", "givre.lilas", True),
        ("sable/écru", "/écru", True),
        ("grisé:bleu", "grisé:", True),
        ("", "été", False),
        ("été", "", False),
        # A name using both separators can be extended by either one.
        ("café.été/lin.âpre", "café.été/lin", False),
        ("doré/café.été/lin", "café.été/lin", False),
        ("café.été/lin.âpre, café.été/lin.", "café.été/lin", True),
        # U+FE0F changes the presentation of the punctuation separating the labels.
        ("gris‼bleu", "bleu", True),
        ("gris‼\ufe0fbleu", "bleu", True),
    ],
)
def test_exact_spelling_and_punctuation(text: str, label: str, expected: bool) -> None:
    """Folding case, normalizing accents or treating punctuation as a letter breaks lookup."""
    assert contains_token(text, label) is expected


@pytest.mark.parametrize(
    "label, requested_line, expected_line",
    [
        ("caf", None, None),
        ("cafe", None, None),
        ("café", None, 2),
        ("gris", None, 3),
        ("gris", 1, None),
        ("grisé", 1, 1),
    ],
)
def test_cite_only_issues_evidence_for_a_whole_label(
    tmp_path: Path, label: str, requested_line: int | None, expected_line: int | None
) -> None:
    """A partial label must neither earn a record nor hide a later exact match."""
    source = tmp_path / "palette.txt"
    data = "grisé\ncafé\ngris\n".encode()
    source.write_bytes(data)
    selection = () if requested_line is None else ("--line", str(requested_line))
    result = _run_cli(
        tmp_path,
        "cite",
        "--kind",
        "file",
        "--base",
        str(tmp_path),
        "--path",
        source.name,
        "--value",
        label,
        *selection,
    )
    if expected_line is None:
        assert result.returncode == 1, result
        assert result.stdout == ""
        location = source.name if requested_line is None else f"{source.name}:{requested_line}"
        assert f"{location} does not contain {label!r}" in result.stderr
        assert "Traceback" not in result.stderr
    else:
        assert result.returncode == 0, result.stderr
        assert result.stderr == ""
        assert json.loads(result.stdout) == {
            "kind": "file",
            "path": source.name,
            "line": expected_line,
            "sha256": hashlib.sha256(data).hexdigest(),
        }


@pytest.mark.parametrize(
    "label, printed, status",
    [
        ("gris", "grise", 1),
        ("gris", "grisé", 1),
        ("grisé", "grisé", 0),
        ("givre.lilas", "givre.lilas.écru", 1),
        ("givre.lilas.écru", "givre.lilas.écru", 0),
    ],
)
def test_verify_checks_the_cited_line(
    tmp_path: Path, label: str, printed: str, status: int
) -> None:
    """Agreement between parties cannot excuse a partial match in the second record."""
    run, target = tmp_path / "run", tmp_path / "target"
    (run / "artifacts").mkdir(parents=True)
    target.mkdir()
    data = f"{label}\n{printed}\n".encode()
    (target / "labels.txt").write_bytes(data)
    record = {"kind": "file", "path": "labels.txt", "sha256": hashlib.sha256(data).hexdigest()}
    entry = {
        "id": "pencil-shade",
        "kind": "label",
        "relation": "equal",
        "description": "The pencil uses the shade defined in the palette.",
        "sides": [
            {"party": party, "role": role, "value": label, "records": [{**record, "line": line}]}
            for line, party, role in [(1, "palette", "defines"), (2, "pencil", "consumes")]
        ],
    }
    register = json.dumps({"schema": SCHEMA, "entries": [entry]}).encode()
    (run / "artifacts" / REGISTER_NAME).write_bytes(register)

    result = _run_cli(tmp_path, "verify", "--root", str(run), "--workdir", str(target))
    assert result.returncode == status, result
    assert result.stderr == ""
    if status == 1:
        assert result.stdout.count("FAIL") == 1
        assert "pencil-shade [pencil]" in result.stdout
        assert f"labels.txt:2 does not contain '{label}'" in result.stdout
    else:
        assert "1 entry verified" in result.stdout
        assert hashlib.sha256(register).hexdigest() in result.stdout


def _run_cli(workspace: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Both commands report to the caller without adding or changing files."""

    def files() -> dict[Path, bytes]:
        return {p: p.read_bytes() for p in workspace.rglob("*") if p.is_file()}

    before = files()
    result = subprocess.run(
        [sys.executable, "-B", str(SCRIPT), *args],
        cwd=workspace,
        env={"PATH": os.defpath},
        capture_output=True,
        encoding="utf-8",
        timeout=5,
    )
    assert files() == before
    return result


@pytest.mark.parametrize(
    "subject, observation, present",
    [
        ("gris", "Aplat (2,4 mm) — «grisé».", False),
        ("grisé", "Aplat (2,4 mm) — «grisé».", True),
        ("gris", "Aplat (2,4 mm) — «grisé».\nDétail — «gris».", True),
        ("ocre.été", "Nuancier — «brûlé.ocre.été».", False),
        ("écru", "Nuance‼écru", True),
        ("écru", "Nuance‼\ufe0fécru", True),
    ],
)
def test_absent_label_in_observation(
    tmp_path: Path, subject: str, observation: str, present: bool
) -> None:
    """An absent entry must flag a whole subject anywhere, never a longer shade alone.

    The absent relation in boundary-identifiers.md reverses the outcome of a
    match. A false positive would wrongly reject a palette that excludes the shade.
    """
    pencil = tmp_path / "pencil.txt"
    pencil.write_text(subject, encoding="utf-8")
    source = cite(kind="file", base=tmp_path, path=pencil.name, value=subject)
    palette = tmp_path / "palette.txt"
    palette.write_text(f"display\n{observation}\n", encoding="utf-8")
    record = cite(
        kind="observation",
        base=tmp_path,
        path=palette.name,
        value="display",
        command="palette list",
        now=datetime(2026, 11, 1, 8, tzinfo=UTC),
    )
    entry = {
        "id": "excluded-shade",
        "kind": "label",
        "relation": "absent",
        "description": "The display palette must exclude the reserved pencil shade.",
        "sides": [
            {"party": "pencil", "role": "presents", "value": subject, "records": [source]},
            {"party": "palette", "role": "denies", "value": "display", "records": [record]},
        ],
    }
    register = {"schema": SCHEMA, "entries": [entry]}
    findings, _ = verify_register(register, Roots(run=tmp_path, target=tmp_path))
    assert [finding.party for finding in findings] == (["palette"] if present else [])
    if present:
        assert subject in findings[0].reason
