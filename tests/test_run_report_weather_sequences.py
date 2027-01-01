"""U-chiron-1243-1 regression and sequences for docs/HARNESS.md's run report.

Use real run folders without launched lanes. The sorted JSON digest and warning
channel follow the wire conventions in test_run_report_size_cases.
"""

import hashlib
import json
import os
import random
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from harness import run_report

LIMIT = 16 * 1024 * 1024
ROOT = Path(__file__).resolve().parents[1]


def standalone(home, task, name="mist"):
    folder = home / "runs" / name
    folder.mkdir(parents=True)
    manifest = {
        "schema_version": "factory-harness/3",
        "run_id": name,
        "repository": str(home / "clouds"),
    }
    (home / "clouds").mkdir(exist_ok=True)
    (folder / "harness.json").write_bytes(json.dumps(manifest).encode())
    (folder / "TASK.md").write_bytes(task)
    (folder / "events.jsonl").write_bytes(b"")
    return folder


def snapshot(home):
    return {p.relative_to(home): p.read_bytes() if p.is_file() else None
            for p in home.rglob("*")}


def rows(out):
    assert len(out) <= LIMIT
    assert out.endswith(b"\n") and out.count(b"\n") == 1 and b"\r" not in out
    body = json.loads(out.decode("utf-8"))
    assert body["schema"] == "factory-runs/1"
    assert body["from"]["tool"] == "factory"
    assert body["said_at"]
    identifier = body.pop("id")
    assert identifier == hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    return body["runs"]


@pytest.mark.parametrize("ending", [b"\r", b"\n", b"\r\n"], ids=["cr", "lf", "crlf"])
def test_first_line_survives_repeated_reads_and_reopening(tmp_path, ending):
    """Returning Dew as part of the title violates the first-line fallback."""
    original = tmp_path / "original"
    copy = tmp_path / "copy"
    task = b"Fog" + ending + b"Dew"
    standalone(original, task)
    expected = task.decode().splitlines()[0]
    before = snapshot(original)
    observed = []
    for home in (original, original, copy):
        if home == copy:
            shutil.copytree(original, copy)
        done = subprocess.run(
            [sys.executable, "-B", "-m", "factory_runtime.cli", "report",
             "--runs", str(home / "runs"), "--once"],
            cwd=home, env={"PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT)},
            capture_output=True, timeout=5,
        )
        assert done.returncode == 0, done.stderr
        assert done.stderr == b""
        assert snapshot(home) == before
        [row] = rows(done.stdout)
        assert row["run"] == "mist" and "why" not in row
        observed.append(row["title"])
    assert observed == [expected] * 3


def read_once(home, capture, extra=(), omitted=0):
    before = snapshot(home)
    args = ["--runs", str(home / "runs"), "--once"]
    for path in extra:
        args.extend(["--runs", path])
    status = run_report.main(args)
    out, err = capture.readouterr()
    assert status == 0, err
    assert snapshot(home) == before
    if omitted:
        assert f"omitted {omitted} rows" in err.decode()
    else:
        assert err == b""
    return rows(out)


def journal_line(at):
    return json.dumps({"ts": at, "event": "Stop", "session_id": "wind"}).encode() + b"\n"


@pytest.mark.parametrize("seed", range(10))
def test_weather_sequence(tmp_path, capfdbinary, seed):
    """Catch stale titles, skipped headings and premature acceptance of partial records."""
    rng = random.Random(seed)
    home = tmp_path / "live"
    folder = standalone(home, b"Fog")
    journal = folder / "orchestrator-native-events.jsonl"
    first = "2031-04-03T08:00:00Z"
    last = "2031-04-03T08:09:00Z"
    journal.write_bytes(journal_line(first))
    mismatches = []
    # Five rounds of six task changes, interruption, completion, repeat and reopen.
    for round_no in range(5):
        weather = rng.choice(["Frost", "Rain", "Snow", "Hail"])
        heading = weather + "雪" * rng.randint(512, 2048)
        tasks = [(weather + end + "Dew", weather) for end in ("\n", "\r\n", "\r")]
        # test_run_report.py pins the title to the first 200 characters.
        first_heading = heading if round_no % 2 else weather
        tasks.extend([
            ("", None),
            ("Cloud\r## " + first_heading + "\r# Wind", first_heading[:200]),
            ("# " + heading + "\nRain", heading[:200]),
        ])
        rng.shuffle(tasks)
        for step, (task, expected) in enumerate(tasks):
            (folder / "TASK.md").write_bytes(task.encode())
            [row] = read_once(home, capfdbinary)
            assert row["run"] == "mist"
            if expected is None:
                assert row["why"] == "empty: TASK.md" and "title" not in row
            else:
                if row["title"] != expected:
                    mismatches.append((round_no, step, expected[:15], row["title"][:15]))
                assert "why" not in row
        partial = journal_line(last)
        cut = rng.randrange(2, len(partial) - 2)
        journal.write_bytes(journal_line(first) + partial[:cut])
        [row] = read_once(home, capfdbinary)
        check_seat(row, first, "unfinished")
        with journal.open("ab") as stream:
            stream.write(partial[cut:])
        [complete] = read_once(home, capfdbinary)
        check_seat(complete, last, None)
        assert read_once(home, capfdbinary) == [complete]
        copy = shutil.copytree(home, tmp_path / f"copy-{round_no}")
        assert read_once(copy, capfdbinary) == [complete]
    assert not mismatches, (seed, mismatches[:3])


def check_seat(row, heard, why):
    [seat] = row["seats"]
    assert seat["why"] == why
    [session] = seat["sessions"]
    assert session["heard_at"] == heard


def test_wide_report_accounts_for_every_omission(tmp_path, capfdbinary):
    """An oversized attention record can be named, but two unfit paths must count as two."""
    standalone(tmp_path, b"Fog\nDew")
    # Sorted JSON's ASCII escapes take six bytes each, beyond the full line budget.
    huge = "雪" * (LIMIT // 6 + 1)
    snow = standalone(tmp_path, b"# Snow", "snow")
    event = {"ts": "2031-04-03T08:00:00Z", "class": "attention", "detail": huge}
    (snow / "events.jsonl").write_bytes(json.dumps(event, ensure_ascii=False).encode() + b"\n")
    absent = [str(tmp_path / prefix) + "/" + huge for prefix in ("rain", "hail")]
    reported = read_once(tmp_path, capfdbinary)
    assert len(reported) == 2
    by_name = {row["run"]: row for row in reported}
    assert by_name["mist"]["title"] == "Fog"
    assert by_name["snow"]["why"] == "too large"
    assert "title" not in by_name["snow"]
    warnings = read_once(tmp_path, capfdbinary, absent, omitted=2)
    assert sorted(row["run"] for row in warnings) == ["mist", "snow"]
