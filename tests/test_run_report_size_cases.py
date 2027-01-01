"""Run report size regressions from F-chiron-261-2 and docs/HARNESS.md.

Use real keeper records so the reader and JSON escaping participate in the limit.
The ID check assumes the existing wire convention of SHA-256 over sorted JSON.
"""

import hashlib
import json
from datetime import UTC, datetime

from harness import run_report

LIMIT = 16 * 1024 * 1024


def keeper_run(home, name, source):
    runs = home / "runs"
    folder = runs / name
    (folder / "tmux-lanes").mkdir(parents=True)
    keeper = home / "keeper"
    checkout = keeper / "repos" / name
    checkout.mkdir(parents=True)
    (keeper / "clones").mkdir(exist_ok=True)
    (keeper / "clones" / f"{name}.json").write_text(
        json.dumps({"source": source}, ensure_ascii=False), encoding="utf-8")
    (folder / "harness.json").write_text(json.dumps({
        "schema_version": "factory-harness/3", "run_id": name, "repository": str(checkout),
    }))
    (folder / "TASK.md").write_text("# Sort seeds\n")
    (folder / "events.jsonl").write_text(json.dumps({
        "ts": "2031-04-03T08:00:00Z", "class": "status", "detail": "boot",
    }) + "\n")
    return runs


def checked_rows(line):
    assert len(line) <= LIMIT
    assert line.endswith(b"\n") and line.count(b"\n") == 1
    body = json.loads(line)
    assert body["schema"] == "factory-runs/1"
    identifier = body.pop("id")
    assert identifier == hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    return body["runs"]


def report(*folders):
    message = run_report.message([str(path) for path in folders],
                                 lambda: datetime(2031, 4, 3, 9, tzinfo=UTC))
    return checked_rows((json.dumps(message) + "\n").encode())


def test_oversized_repository(tmp_path):
    """Six JSON bytes per character exceed the limit even in a warning."""
    runs = keeper_run(tmp_path, "harness", "界" * 2_800_000)
    [row] = report(runs)
    assert row == {"run": "harness", "repo": None, "seats": None, "why": "too large"}


def test_ordinary_repository(tmp_path):
    """A fitting source must survive, without falling back to the checkout name."""
    runs = keeper_run(tmp_path, "harness", "seed-界")
    [row] = report(runs)
    assert row["repo"] == "seed-界"
    assert row["title"] == "Sort seeds"
    assert "why" not in row


def contents(home):
    return {path: path.read_bytes() for path in home.rglob("*") if path.is_file()}


def test_only_largest_repository_needs_to_go(tmp_path, capfdbinary):
    """The command must not reduce a healthy neighbor or rewrite its inputs."""
    runs = keeper_run(tmp_path, "small", "garden")
    keeper_run(tmp_path, "large", "界" * 2_800_000)
    before = contents(tmp_path)
    assert run_report.main(["--runs", str(runs), "--once"]) == 0
    out, _ = capfdbinary.readouterr()
    assert contents(tmp_path) == before
    rows = checked_rows(out)
    assert len(rows) == 2
    by_name = {row["run"]: row for row in rows}
    assert by_name["large"] == {
        "run": "large", "repo": None, "seats": None, "why": "too large",
    }
    assert by_name["small"]["repo"] == "garden"
    assert by_name["small"]["title"] == "Sort seeds"
    assert "why" not in by_name["small"]


def test_keep_directory_error_with_oversized_repository(tmp_path):
    """An oversized source cannot displace an existing directory error."""
    runs = keeper_run(tmp_path, "harness", "界" * 2_800_000)
    missing = tmp_path / "missing"
    rows = report(missing, runs)
    assert len(rows) == 2
    assert {"run": str(missing), "why": "unreadable directory"} in rows
    assert {"run": "harness", "repo": None, "seats": None, "why": "too large"} in rows


def test_warning_rows_fit_with_all_repository_names(tmp_path):
    """Leave space for the name and envelope, but not the attention detail."""
    source = "a" * (LIMIT - 2048)
    runs = keeper_run(tmp_path, "harness", source)
    (runs / "harness" / "events.jsonl").write_text(json.dumps({
        "ts": "2031-04-03T08:00:00Z", "class": "attention", "detail": "x" * 5000,
    }) + "\n")
    [row] = report(runs)
    assert row["why"] == "too large"
    assert row["run"] == "harness"
    assert row["seats"] is None
    assert row["repo"] == source


def test_keep_warning_after_unfit_run_name(tmp_path, capfd):
    """Report unavoidable omissions on stderr and keep the next directory error."""
    missing = tmp_path / "missing"
    # An unreadable folder's full path is its run name. It cannot be shortened
    # by clearing repo, and it exceeds the wire limit on its own.
    unfit = str(tmp_path / "absent") + "/" + "界" * 2_800_000
    rows = report(unfit, missing)
    assert rows == [{"run": str(missing), "why": "unreadable directory"}]
    assert capfd.readouterr().err.strip()
