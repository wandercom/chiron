"""U-chiron-1306-1: examples cannot supply a run title (docs/HARNESS.md, Run report)."""

import json
import os
import random
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from harness import run_report

ROOT = Path(__file__).resolve().parents[1]
FENCED = "```\n# Plot\n```\n# Ridge"
INLINE = "`# Plot`\n# Ridge"
TILDE = "~~~\n# Plot\n~~~\n# Ridge"
PLACEHOLDER = "<TODO #123>\n"


def make_runs(home):
    (home / "garden").mkdir(parents=True)
    for name in ("thorn", "bud", "fern"):
        folder = home / "runs" / name
        folder.mkdir(parents=True)
        manifest = {
            "schema_version": "factory-harness/3",
            "repository": str(home / "garden"),
            "run_id": name,
        }
        (folder / "harness.json").write_bytes(json.dumps(manifest).encode())
        (folder / "events.jsonl").write_bytes(b"")
        (folder / "TASK.md").write_bytes(f"# {name}".encode())


def stored(home):
    return {
        path.relative_to(home): path.read_bytes() if path.is_file() else None
        for path in home.rglob("*")
    }


def report(home, capture=None):
    before = stored(home)
    args = ["--runs", str(home / "runs"), "--once"]
    if capture is None:
        result = subprocess.run(
            [sys.executable, "-B", "-m", "factory_runtime.cli", "report", *args],
            cwd=home,
            env={"PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT)},
            capture_output=True,
            timeout=5,
        )
        status, output, errors = result.returncode, result.stdout, result.stderr
    else:
        status = run_report.main(args)
        output, errors = capture.readouterr()
    assert status == 0, errors
    assert errors == b""
    assert stored(home) == before
    assert output.endswith(b"\n") and output.count(b"\n") == 1
    rows = json.loads(output)["runs"]
    assert [row["run"] for row in rows] == ["bud", "fern", "thorn"]
    titles = {}
    for row in rows:
        if "why" in row:
            assert row["why"] == "empty: TASK.md" and "title" not in row
            titles[row["run"]] = None
        else:
            assert isinstance(row["title"], str)
            titles[row["run"]] = row["title"]
    return titles


@pytest.mark.parametrize(
    "task",
    [
        pytest.param(FENCED, id="backticks"),
        pytest.param(INLINE, id="inline"),
        pytest.param(TILDE, id="tilde"),
        # W5: only an ASCII letter after <! can start a declaration.
        pytest.param("<!\n" + FENCED, id="literal-bang-before-fence"),
        pytest.param("<!7\n" + FENCED, id="digit-after-bang"),
        pytest.param("<!É\n" + FENCED, id="non-ascii-letter-after-bang"),
        pytest.param("<!DOCTYPE\n# Plot\n>\n# Ridge", id="declaration"),
        pytest.param("<!\n# Ridge", id="literal-bang-before-heading"),
        # W5 regression: a plain-text placeholder must leave the opening fence active.
        pytest.param(PLACEHOLDER + FENCED, id="todo-before-fence"),
        pytest.param("<RUN_ID>\n# Ridge", id="placeholder-before-heading"),
        pytest.param("<RUN_ID>\n" + FENCED, id="placeholder-before-fence"),
        pytest.param("<RUN_ID>\n```\n\n# Plot\n```\n# Ridge", id="placeholder-fence-blank"),
        pytest.param("Meadow\n<span>\n# Ridge\n</span>", id="span-after-prose"),
        pytest.param("Meadow\n<span>\n" + FENCED, id="span-before-fence"),
        pytest.param("Meadow\n<span>\n</span>\n# Ridge", id="closed-span"),
        pytest.param("<div>\n# Plot\n</div>\n\n# Ridge", id="block-html"),
        pytest.param("<div>\n```\n</div>\n\n# Ridge", id="literal-fence-in-html"),
        # W5: text after a block opener leaves the marker literal. Treating it
        # as a fence would hide Ridge even after the HTML block's blank line.
        pytest.param("<div>Meadow\n```\n</div>\n\n# Ridge", id="block-text-literal-marker"),
        pytest.param(
            '<section class="trail">Meadow\n# Plot\n~~~\n</section>\n\n# Ridge',
            id="block-text-hidden-heading-and-marker",
        ),
        # Inline markup leaves the fence active across a blank line.
        pytest.param("<span>Meadow</span>\n```\n\n# Plot\n```\n# Ridge", id="inline-text-fence"),
        pytest.param("- ```\n  # Plot\n  ```\n# Ridge", id="list-fence"),
    ],
)
def test_cli_reopens_first_real_heading(tmp_path, task):
    """A fresh process reading identical bytes must still select Ridge over Plot."""
    live, fresh = tmp_path / "live", tmp_path / "fresh"
    make_runs(live)
    (live / "runs/fern/TASK.md").write_bytes(task.encode())
    first = report(live)
    shutil.copytree(live, fresh)
    reopened = report(fresh)
    expected = {"bud": "bud", "fern": "Ridge", "thorn": "thorn"}
    assert [first, reopened] == [expected, expected]


@pytest.mark.parametrize(
    ("task", "title"),
    [
        (" \n\t", None),
        ("Meadow\nBrook", "Meadow"),
        ("Meadow\n```\n# Plot\n```", "Meadow"),
        (PLACEHOLDER + "```\n# Plot\n```", "<TODO #123>"),
        ("<TODO #456>\n```\n# Grove\n```\n## Summit\n# Brook", "Summit"),
        ("# " + "草" * 201, "草" * 200),
        ("草" * 200 + "x\nBrook", "草" * 200),
        ("Intro\n## Summit\n# Brook", "Summit"),
        ("````md\n```\n# Plot\n````\n## Summit\n# Brook", "Summit"),
    ],
    ids=[
        "blank", "plain", "only-fenced-heading", "todo-fallback", "todo-first-heading",
        "limit", "fallback-limit",
        "first-heading", "shorter-fence-inside-example",
    ],
)
def test_cli_task_controls(tmp_path, task, title):
    """A blank task must be diagnosed locally and readable titles must retain their limits."""
    make_runs(tmp_path)
    (tmp_path / "runs/fern/TASK.md").write_bytes(task.encode())
    assert report(tmp_path) == {"bud": "bud", "fern": title, "thorn": "thorn"}


def update_both(live, quiet, name, task):
    for home in (live, quiet):
        (home / "runs" / name / "TASK.md").write_bytes(task.encode())


@pytest.mark.parametrize("seed", range(10))
def test_extra_read_between_task_updates(tmp_path, capfdbinary, seed):
    """Detect stale or reordered titles, lost blank errors and changes caused by reads."""
    rng = random.Random(seed)
    live, quiet = tmp_path / "live", tmp_path / "quiet"
    make_runs(live)
    shutil.copytree(live, quiet)
    expected = {name: name for name in ("bud", "fern", "thorn")}
    failures = []
    for turn in range(10):
        label = f"Meadow {turn}"
        long_title = label + "草" * 201
        actions = [
            (FENCED, "Ridge"),
            (INLINE, "Ridge"),
            (" \n\t", None),
            (label + "\nValley", label),
            ("## " + long_title + "\n# Brook", long_title[:200]),
        ]
        rng.shuffle(actions)
        for step, (task, title) in enumerate(actions):
            name = rng.choice(list(expected))
            update_both(live, quiet, name, task)
            expected[name] = title
            observed = report(live, capfdbinary)
            # Replay the same update in both copies after only live has been read.
            update_both(live, quiet, name, task)
            repeated = report(live, capfdbinary)
            control = report(quiet, capfdbinary)
            assert observed == repeated == control
            for run, wanted in expected.items():
                if observed[run] != wanted:
                    failures.append((turn, step, run, wanted, observed[run]))
    assert failures[:1] == []
