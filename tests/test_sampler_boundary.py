"""What agents wrote for the sample runs only where the system holds it to its own directory."""

from __future__ import annotations

import json
import platform
import socket
from pathlib import Path

import pytest

from factory_runtime.isolation import IsolationError
from sampler import product
from sampler.product import Product
from tests.sampler_week import Week

on_macos = pytest.mark.skipif(platform.system() != "Darwin", reason="macOS Seatbelt integration")

REACHES_OUT = """
import json, pathlib, socket, sys
mine, outside, port = pathlib.Path("mine"), pathlib.Path(sys.argv[1]), int(sys.argv[2])
def may(what):
    try:
        what()
    except OSError:
        return False
    return True
print(json.dumps({
    "own": may(lambda: mine.write_text("x")),
    "read": may(lambda: (outside / "secret").read_text()),
    "write": may(lambda: (outside / "new").write_text("x")),
    "network": may(lambda: socket.create_connection(("127.0.0.1", port), 2)),
}))
"""


@on_macos
@pytest.mark.isolation_integration
def test_an_agents_code_reaches_nothing_but_its_own_directory(tmp_path: Path) -> None:
    root, outside = tmp_path / "root", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (outside / "secret").write_text("not for it")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        done = product.confined(root.resolve(), [
            "-c", REACHES_OUT, str(outside.resolve()), str(listener.getsockname()[1])])
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {
        "own": True, "read": False, "write": False, "network": False}
    assert not (outside / "new").exists()


@on_macos
@pytest.mark.isolation_integration
def test_the_samples_code_and_tests_still_run_inside(tmp_path: Path) -> None:
    week = Week(tmp_path)
    week._accept()
    accepted = Product(week.repository, week.base)
    sample = week.sample
    assert product.outcomes(accepted, sample) == [], accepted.gaps.found
    refused, missed, trouble = product.try_tests(accepted.tests(), sample)
    assert (refused, missed, trouble) == ([], [], "")


def test_without_a_boundary_nothing_an_agent_wrote_is_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def none(**_: object) -> None:
        raise IsolationError("no boundary here")
    monkeypatch.setattr(product, "MacOSSandbox", none)
    ran = tmp_path / "ran"
    week = Week(tmp_path)
    touch = f"import pathlib\npathlib.Path({str(ran)!r}).touch()\n"
    week.code["refunds/core/refund.py"] = touch + week.code["refunds/core/refund.py"]
    week.tests["tests/test_refund.py"] = touch + week.tests["tests/test_refund.py"]
    found = week.check()
    assert {found[name].status for name in ("conflict-settled", "tests-of-behaviour")} == {
        "COULDN'T TELL"}
    assert "no boundary here" in found["conflict-settled"].why
    assert not ran.exists()
