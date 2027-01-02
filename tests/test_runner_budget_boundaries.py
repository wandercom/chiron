"""Dispatch shares one budget across two canaries and the task.

Reuse the offline protocol fixture for valid session replies and state documents.
Only the backend supplies synthetic usage and advances the monotonic clock.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from factory_runtime.runner import (
    HardenedModelRunner,
    NamedSecretStore,
    RunnerError,
    RunnerLimits,
    RunnerProcessResult,
)
from factory_runtime.runner_isolation import MacOSNetworkedRunner
from tests import test_runtime_runner as support


class BudgetBackend(support.FakeBackend):
    def __init__(self) -> None:
        super().__init__()
        self.now = 500.0
        self.durations: list[float] = [20, 39, 0]
        # Neither total can be reproduced by repeating any one call three times.
        self.input_tokens = [11, 14, 20]
        self.output_tokens = [3, 7, 9]
        self.peaks = [2, 4, 3]

    def run(self, *args: Any, **kwargs: Any) -> RunnerProcessResult:
        if not hasattr(self, "qualification_call"):
            raise RunnerError("backend has not been qualified")
        index = len(self.calls)
        result = super().run(*args, **kwargs)
        self.now += self.durations[index]
        return replace(result, process_peak=self.peaks[index])


@pytest.mark.parametrize("backend_type", [BudgetBackend, MacOSNetworkedRunner])
def test_backend_refuses_execution_before_qualification(
    tmp_path: Path, backend_type: type[BudgetBackend] | type[MacOSNetworkedRunner]
) -> None:
    # This contract precedes sandbox startup and is portable to offline hosts.
    backend = backend_type()
    with pytest.raises(RunnerError, match="qualif"):
        backend.run(
            (str(tmp_path / "unqualified"),),
            cwd=tmp_path,
            readable_paths=(),
            writable_paths=(),
            environment={"PATH": "/usr/bin:/bin"},
            stdin=b"",
            limits=RunnerLimits(60, 10, 4, 3, 1024, 100, 8),
        )


def dispatch(tmp_path: Path, backend: BudgetBackend, **limits: int) -> Any:
    _, _, manifest, projection, schema, workspace, forbidden = support._fixture(
        tmp_path, backend=backend, pricing=(100_000, 150_000)
    )
    manifest["limits"].update(
        wall_seconds=60, idle_seconds=10, max_processes=4, max_output_bytes=1024
    )
    manifest["limits"].update(limits)
    runner = HardenedModelRunner(
        backend=backend,
        secret_store=NamedSecretStore(tmp_path / "secrets"),
        clock=lambda: 100,
        monotonic=lambda: backend.now,
    )
    return support._dispatch(
        (runner, backend, manifest, projection, schema, workspace, forbidden)
    )


def test_wall_time_decreases_and_idle_is_capped_at_one_second(tmp_path: Path) -> None:
    backend = BudgetBackend()
    handoff, _ = dispatch(tmp_path, backend)

    assert handoff["kind"] == "handoff"
    budgets = [call["limits"] for call in backend.calls]
    assert [(b.wall_seconds, b.idle_seconds) for b in budgets] == [
        (60, 10),
        (40, 10),
        (1, 1),
    ]


# Truncating each canary separately would leave a spurious second at 60.25.
@pytest.mark.parametrize(
    ("durations", "started"),
    [([60, 0, 0], 1), ([20, 40, 0], 2), ([20.5, 39.75, 0], 2)],
)
def test_zero_wall_time_prevents_next_call(
    tmp_path: Path, durations: list[float], started: int
) -> None:
    backend = BudgetBackend()
    backend.durations = durations

    with pytest.raises(RunnerError):
        dispatch(tmp_path, backend)

    assert len(backend.calls) == started


@pytest.mark.parametrize("process_limit", [4, 6])
@pytest.mark.parametrize("peaks", [[4, 2, 3], [2, 4, 3], [2, 3, 4]])
def test_receipts_count_all_calls_at_exact_cost_and_report_actual_peak(
    tmp_path: Path, process_limit: int, peaks: list[int]
) -> None:
    # At 0.10 per input and 0.15 per output the calls cost 1.55, 2.45 and
    # 3.35 microdollars. Rounding 7.35 once gives 8. Rounding each gives 9.
    backend = BudgetBackend()
    backend.peaks = peaks
    handoff, receipt = dispatch(
        tmp_path, backend, max_cost_microusd=8, max_processes=process_limit
    )
    path = tmp_path / "runner-workspace" / "output" / "runner-receipt.json"

    assert handoff["kind"] == "handoff"
    persisted = json.loads(path.read_text(encoding="utf-8"))
    assert persisted == receipt.document
    for document in (receipt.document, persisted):
        assert document["canary_attempts"] == 2
        assert document["input_tokens"] == 45
        assert document["output_tokens"] == 19
        assert document["cost_known"] is True
        assert document["cost_microusd"] == 8
        assert document["process_peak"] == 4


@pytest.mark.parametrize(("ceiling", "started"), [(1, 1), (3, 2), (7, 3)])
def test_cumulative_cost_one_microdollar_over_is_refused(
    tmp_path: Path, ceiling: int, started: int
) -> None:
    backend = BudgetBackend()
    with pytest.raises(RunnerError):
        dispatch(tmp_path, backend, max_cost_microusd=ceiling)

    assert len(backend.calls) == started


@pytest.mark.parametrize("index", [0, 1, 2])
def test_one_extra_process_is_refused_on_each_call(tmp_path: Path, index: int) -> None:
    backend = BudgetBackend()
    backend.peaks[index] = 5

    with pytest.raises(RunnerError):
        dispatch(tmp_path, backend)

    assert len(backend.calls) == index + 1


@pytest.mark.parametrize(("stdout", "stderr"), [("é" * 510, "🌙"), ("", "é" * 512)])
def test_exactly_1024_combined_utf8_bytes_are_allowed(
    tmp_path: Path, stdout: str, stderr: str
) -> None:
    backend = BudgetBackend()
    backend.stdout = [stdout] * 3
    backend.stderr = [stderr] * 3

    handoff, _ = dispatch(tmp_path, backend)

    assert handoff["kind"] == "handoff"


@pytest.mark.parametrize(("stdout", "stderr"), [("é" * 510, "🌙!"), ("", "é" * 512 + "!")])
@pytest.mark.parametrize("index", [0, 1, 2])
def test_1025_combined_utf8_bytes_are_refused(
    tmp_path: Path, index: int, stdout: str, stderr: str
) -> None:
    backend = BudgetBackend()
    backend.stdout[index] = stdout
    backend.stderr[index] = stderr

    with pytest.raises(RunnerError):
        dispatch(tmp_path, backend)

    assert len(backend.calls) == index + 1
