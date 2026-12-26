"""Shared fixtures for Dash status tests.

These helpers create synthetic run directories and a Dash task-tool stand-in.
They never contact a real Dash, read operator configuration, or inspect
implementation internals. The stand-in exists only so Factory's creation and
update objects can be judged against the pinned Dash task-tool rules.
"""

from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path
from typing import Any

TASK_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
SEATS = ("validator", "orchestrator", "coder", "tester")
REPORTING_SEATS = ("validator",)
NON_REPORTING_SEATS = ("orchestrator", "coder", "tester")
RECORD_KEYS = (
    "schema",
    "task_id",
    "seat",
    "state",
    "summary",
    "source",
    "delivered",
    "reason",
    "ts",
)
CREATION_KEYS = ("contract_version", "kind", "task_id", "sentence")


def write_run_root(root: Path, run_id: str = "dash-run") -> Path:
    """A minimal run directory whose harness.json names ``run_id``."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "harness.json").write_text(
        json.dumps({"run_id": run_id}) + "\n", encoding="utf-8"
    )
    return root


def seat_log(root: Path, seat: str) -> Path:
    return root / "dash-status" / f"{seat}.jsonl"


def read_rows(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def file_bytes(path: Path) -> bytes | None:
    return path.read_bytes() if path.exists() else None


def mode_bits(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def synthetic_home(tmp_path: Path, monkeypatch: Any) -> Path:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    return home


class DashTaskStandin:
    """In-test stand-in for the pinned Dash ``add_task`` / ``update_task`` rules.

    Exact retry returns the current task. A retry that changes a creation field
    is refused. An unknown ``task_id`` is refused. Field limits match the
    external Dash contract. This object is a fixture, not the system under test.
    """

    def __init__(self) -> None:
        self.tasks: dict[str, dict[str, Any]] = {}

    def add_task(self, payload: dict[str, Any]) -> dict[str, Any]:
        self._require_keys(payload, ("contract_version", "kind", "task_id", "sentence"))
        if payload["contract_version"] != 1:
            raise ValueError("contract_version must be 1")
        if payload["kind"] != "agent":
            raise ValueError("kind must be agent")
        task_id = payload["task_id"]
        if not isinstance(task_id, str) or not TASK_ID_RE.fullmatch(task_id):
            raise ValueError("task_id is not a Dash agent id")
        sentence = payload["sentence"]
        if not isinstance(sentence, str) or not sentence.strip() or not (1 <= len(sentence) <= 500):
            raise ValueError("sentence is outside Dash limits")
        detail = payload.get("detail")
        if detail is not None and (not isinstance(detail, str) or len(detail) > 2000):
            raise ValueError("detail is outside Dash limits")
        extra = set(payload) - {"contract_version", "kind", "task_id", "sentence", "detail"}
        if extra:
            raise ValueError(f"unexpected creation fields: {sorted(extra)}")
        current = self.tasks.get(task_id)
        if current is None:
            stored = {
                "contract_version": 1,
                "kind": "agent",
                "task_id": task_id,
                "sentence": sentence,
            }
            if detail is not None:
                stored["detail"] = detail
            self.tasks[task_id] = stored
            return dict(stored)
        created = {
            key: current[key]
            for key in ("contract_version", "kind", "task_id", "sentence")
        }
        incoming = {
            key: payload[key]
            for key in ("contract_version", "kind", "task_id", "sentence")
        }
        if "detail" in current or detail is not None:
            created["detail"] = current.get("detail")
            incoming["detail"] = detail
        if created != incoming:
            raise ValueError("changed creation field refused")
        return dict(current)

    def update_task(self, payload: dict[str, Any]) -> dict[str, Any]:
        if payload.get("contract_version") != 1:
            raise ValueError("contract_version must be 1")
        task_id = payload.get("task_id")
        if task_id not in self.tasks:
            raise ValueError("unknown task_id refused")
        mutable = ("status", "progress", "blocker", "sentence", "detail")
        if not any(key in payload for key in mutable):
            raise ValueError("update requires a mutable field")
        if "status" in payload and payload["status"] not in {
            "queued",
            "in_progress",
            "blocked",
            "completed",
            "cancelled",
        }:
            raise ValueError("status is not a Dash status")
        for key, limit in (
            ("progress", 2000),
            ("blocker", 2000),
            ("sentence", 500),
            ("detail", 2000),
        ):
            if key in payload:
                value = payload[key]
                if not isinstance(value, str) or not (1 <= len(value) <= limit):
                    raise ValueError(f"{key} is outside Dash limits")
        self.tasks[task_id].update({key: payload[key] for key in mutable if key in payload})
        return dict(self.tasks[task_id])

    @staticmethod
    def _require_keys(payload: dict[str, Any], keys: tuple[str, ...]) -> None:
        missing = [key for key in keys if key not in payload]
        if missing:
            raise ValueError(f"missing {missing}")


def isolated_env(home: Path) -> dict[str, str]:
    """Subprocess environment with a synthetic HOME and no inherited secrets."""
    return {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "LANG": "C",
        "LC_ALL": "C",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
