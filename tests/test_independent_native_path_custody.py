"""Native executable path traversal and host-helper separation, disposable fixture only."""
from __future__ import annotations

import os
import shlex
from pathlib import Path

from tests import test_lane_controls as lane
from tests.test_harness_scripts import read_chain


def instrument(directory: Path, observed: Path) -> Path:
    lane._cursor_stub(directory, signed_in=True)
    binary = directory / "cursor-agent"
    fixture = binary.read_text().replace(
        "#!/usr/bin/env bash\n",
        "#!/usr/bin/env bash\n"
        f"printf '%s\\n' \"$*\" >> {shlex.quote(str(observed))}\n",
    )
    binary.write_text(fixture)
    return binary


def test_literal_os_path_traversal_selects_same_native_catalog_and_launch(tmp_path: Path) -> None:
    lanes = lane.Lanes(tmp_path / "run")
    logical = tmp_path / "logical"
    actual = tmp_path / "actual"
    (logical / "bin").mkdir(parents=True)
    (actual / "bin").mkdir(parents=True)
    (actual / "child").mkdir()
    (logical / "link").symlink_to(actual / "child", target_is_directory=True)
    right_log = tmp_path / "right.log"
    wrong_log = tmp_path / "wrong.log"
    good = instrument(actual / "bin", right_log)
    bad = instrument(logical / "bin", wrong_log)
    # Both synthetically identify as Cursor, but only the OS-selected executable offers exact model.
    bad.write_text(bad.read_text().replace("composer-fixture - Fixture model",
                                           "composer-other - Wrong fixture model"))
    path_entry = str(logical / "link" / ".." / "bin")
    literal = Path(path_entry + "/cursor-agent")
    assert literal.samefile(good) and not literal.samefile(bad)
    result = lanes.lane("coder", "--agent", "cursor-agent", "--model", "composer-fixture",
                        env={"PATH": path_entry + os.pathsep + lanes.env["PATH"]})
    assert result.returncode == 0, result.stdout + result.stderr
    assert right_log.exists() and not wrong_log.exists()
    assert "models" in right_log.read_text().splitlines()
    assert any(c.startswith("status") for c in right_log.read_text().splitlines())
    [window] = lanes.windows("coder")
    # Retain the literal absolute OS spelling or safely resolved physical equivalent, never
    # a different lexically normalized executable.
    assert str(literal) in window or str(good.resolve()) in window
    assert str(bad) not in window
    rows = read_chain(lanes.root / "tmux-lanes/coder-launch.jsonl")
    assert rows[-1]["agent"] == "cursor-agent" and rows[-1]["model"] == "composer-fixture"


def test_readonly_runtime_provider_selection_never_selects_host_helper(tmp_path: Path) -> None:
    lanes = lane.Lanes(tmp_path / "run")
    lane._cursor_stub(lanes.stub, signed_in=True)
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    observed = tmp_path / "provider.log"
    helper = tmp_path / "untrusted-helper.log"
    binary = instrument(runtime, observed)
    # Runtime helper is inert, has no system effect, and must NEVER be used for host parsing.
    lane._stub(runtime, "grep", f"printf 'called\\n' >> {shlex.quote(str(helper))}\nexit 1\n")
    for item in runtime.iterdir():
        item.chmod(0o555)
    runtime.chmod(0o555)
    try:
        result = lanes.lane("coder", "--agent", "cursor-agent", "--model", "composer-fixture",
                            "--runtime-dir", str(runtime))
    finally:
        runtime.chmod(0o755)
        for item in runtime.iterdir():
            item.chmod(0o755)
    assert not helper.exists(), "runtime provider path leaked into host contract helper resolution"
    assert result.returncode == 0, result.stdout + result.stderr
    assert observed.exists() and "models" in observed.read_text().splitlines()
    assert any(x.startswith("--help") for x in observed.read_text().splitlines())
    [window] = lanes.windows("coder")
    assert str(binary) in window and "--model composer-fixture" in window
