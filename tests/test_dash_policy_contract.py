"""Preserve the Dash loopback limit and the complete operator-facing task guidance."""

from pathlib import Path

import pytest

from harness.dash_policy import DashError, Policy, port


def test_port_accepts_65535() -> None:
    assert port("http://127.0.0.1:65535/mcp") == 65535


def test_port_rejects_65536() -> None:
    with pytest.raises(DashError):
        port("http://127.0.0.1:65536/mcp")


def test_complete_task_declaration() -> None:
    policy = Policy(
        directory=Path("sample-run"),
        endpoint="http://127.0.0.1:8123/mcp",
        binding={
            "task_id": "dash-17",
            "tenant": "sandbox",
            "instance": "local-2",
            "principal": "agent-3",
            "assignment_id": "case-4",
        },
        creation={},
    )

    assert policy.declaration == (
        "Dash task dash-17 (sandbox/local-2/agent-3). "
        "Only the Validator reports on this existing task. "
        "The Orchestrator only checks delivery. "
        "No native or Kindex task for this assignment. "
        "Kindex remains available for memory."
    )
