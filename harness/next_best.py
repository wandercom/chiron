#!/usr/bin/env python3
"""Which model takes a role over when its own has used up its plan, so the work goes on.

A seat at its provider's usage limit looks alive and does nothing until the limit resets. This
module keeps, per run, which selections are used up (``used-up.jsonl``) and names the next
choice. The operator's ``[[next_best]]`` list says what may take over, for any role, and may
repeat a model that already holds another role. Without a list the run's own other selections
are used, so nothing the operator did not choose is ever introduced. ``next_best = []`` turns
it off.

Paid use past the plan is a separate approval, ``[overage] approved``. Where it is given a
limit or a budget is not the end of the model: the role stays, the work is billed and the
spend is told. The next choice takes over only when the provider still does not answer.

Only a provider's own usage limit counts. A sign-in failure, an outage or a slow answer is
never one. Factory never turns paid use on at a provider and never changes an account.
"""

from __future__ import annotations

import argparse
import datetime as dt
import importlib
import json
import os
import re
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

# The lane scripts call this by path; the coordinators import it from the package.
model_settings = (importlib.import_module("harness.model_settings") if __package__
                  else importlib.import_module("model_settings"))
seat_attention = (importlib.import_module("harness.seat_attention") if __package__
                  else importlib.import_module("seat_attention"))

Choice = dict[str, str]
LEDGER = "used-up.jsonl"
SCHEMA = "factory-used-up/1"
SEATS = "seat-choices.json"
CONFIG = "operator-config"
COORDINATORS = ("validator", "orchestrator")
#: The order the run's own roles are offered in when the operator named no list.
SHARED_ORDER = ("validator", "coder", "tester", "orchestrator")
#: When a provider does not say when its limit resets: the length of the short window the
#: plan-billed CLIs use. Being wrong costs one more short try.
RESET_S = 5 * 3600.0
#: How long a limit must stand, unchanged, before it counts. With paid use approved the
#: provider is given longer, because the work may simply carry on.
CONFIRM_S = 120.0
OVERAGE_GRACE_S = 10 * 60.0
_RESETS = re.compile(r"[Rr]esets in (\d+)\s*([hm])")
#: A row that is the limit itself: the phrase may follow symbols or an error label, never
#: words or an opening quote, so a seat that quotes another's limit does not count as at one.
_OWN_ROW = re.compile(r"^[^\w\"'`“”‘’]*(?:(?:API )?[Ee]rror:\s*)?(?=You|Usage limit|Individual)")
#: A stream row that shows the session going on after a limit: a new turn, a tool or an answer.
_WORK_ROW = re.compile(r'"type":\s*"(?:system|user|assistant)"')
#: What an agent shows under its newest output while it works: it went on past the notice.
_WORKING = re.compile(r"\b(?:esc|ctrl[+-]c) to (?:interrupt|stop)\b", re.IGNORECASE)
_LOG_ROW = re.compile(r"\"(?:message|error|result)\":\s*\"(?=You|Usage limit|Individual)")


def keep_config(root: Path, env: Mapping[str, str] | None = None) -> None:
    """Keep where the run's own configuration is. Seats are not given ``FACTORY_CONFIG``, and a
    lane one of them starts must go by the same list and the same approvals."""
    named = (os.environ if env is None else env).get("FACTORY_CONFIG")
    if named:
        _replace(root / CONFIG, str(Path(named).absolute()))


def environment(root: Path, env: Mapping[str, str] | None = None) -> dict[str, str]:
    """``env`` with the run's own configuration named, where the run was started with one."""
    given = dict(os.environ if env is None else env)
    if "FACTORY_CONFIG" not in given and (root / CONFIG).is_file():
        given["FACTORY_CONFIG"] = (root / CONFIG).read_text(encoding="utf-8").strip()
    return given


def _replace(path: Path, text: str) -> None:
    temporary = path.with_name(f".{path.name}.{os.getpid()}")
    temporary.write_text(text + "\n", encoding="utf-8")
    temporary.replace(path)


def same(one: Mapping[str, str], other: Mapping[str, str]) -> bool:
    """Whether two selections draw on the same allowance: one CLI, and one model unless both
    name different ones. An unnamed model is the CLI's own default, which may be either."""
    if (model_settings._native_adapter(one["agent"])
            != model_settings._native_adapter(other["agent"])):
        return False
    return not one.get("model") or not other.get("model") or one["model"] == other["model"]


def overage_approved(choice: Mapping[str, str], env: Mapping[str, str] | None = None) -> bool:
    """Whether the operator approved paid use past this selection's plan, or past a cap."""
    config = model_settings.configuration(os.environ if env is None else env)
    approved = config.get("overage", {}).get("approved", [])
    agent = model_settings._native_adapter(choice["agent"])
    for entry in approved:
        name, _, model = entry.strip().partition("/")
        if name == "*" and not model or model_settings._native_adapter(name) == agent and (
                not model or model == choice.get("model")):
            return True
    return False


def at_limit(screen: str, *, log: bool = False) -> str | None:
    """The provider's own usage-limit row a screen ends at, or None. With ``log``, the screen is
    the end of a stream log, whose last few rows may hold the limit as a JSON error's text."""
    last = 5 if log else seat_attention.TAIL_LINES
    rows = [row for row in screen.splitlines() if row.strip()][-last:]
    for row in reversed(rows):
        own = _OWN_ROW.match(row) or log and _LOG_ROW.search(row)
        if own and seat_attention.PATTERNS["usage_limit"].search(row):
            return row.strip()
        if (_WORK_ROW if log else _WORKING).search(row):
            return None
    return None


def used_up(root: Path, now: float | None = None) -> list[dict[str, Any]]:
    """The run's selections whose limit has not reset yet."""
    now = time.time() if now is None else now
    try:
        lines = (root / LEDGER).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    rows = []
    for line in lines:
        try:
            row = json.loads(line)
            if (row["schema"] == SCHEMA and isinstance(row["agent"], str)
                    and isinstance(row["model"], str) and float(row["until"]) > now):
                rows.append(row)
        except (KeyError, TypeError, ValueError):
            continue  # a torn row is not evidence that a model is used up
    return rows


def record(root: Path, role: str, choice: Mapping[str, str], shown: str = "",
           now: float | None = None) -> None:
    now = time.time() if now is None else now
    found = _RESETS.search(shown)
    wait = (int(found[1]) * (3600 if found[2] == "h" else 60)) if found else RESET_S
    row = {"schema": SCHEMA, "ts": dt.datetime.fromtimestamp(now, dt.UTC).isoformat(
               timespec="seconds"),
           "role": role, "agent": choice["agent"], "model": choice.get("model", ""),
           "until": now + wait}
    fd = os.open(root / LEDGER,
                 os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        os.write(fd, (json.dumps(row, sort_keys=True) + "\n").encode())
    finally:
        os.close(fd)


def listed(role: str, env: Mapping[str, str] | None = None) -> list[Choice]:
    """Every choice ``role`` can be moved to on this machine, best first, used up or not."""
    env = os.environ if env is None else env
    config = model_settings.configuration(env)
    if "next_best" in config:
        named = [{field: entry.get(field, "") for field in model_settings.FIELDS}
                 for entry in config["next_best"]]
    else:
        named = []
        for other in SHARED_ORDER:
            try:
                named.append(model_settings.resolve(other, environ=env))
            except ValueError:
                continue
    found: list[Choice] = []
    for choice in named:
        if choice["agent"] == "kickoff" or choice in found:
            continue
        try:
            model_settings.validate_selection(choice, role)
            program = (model_settings.resident_program(choice["agent"], choice["model"])
                       if role in COORDINATORS else "")
        except ValueError:
            continue  # a CLI that cannot hold this seat, or an effort only an author takes
        if not program or model_settings.executable_on_path(program, env.get("PATH", os.defpath)):
            found.append(choice)
    return found


def remaining(root: Path, candidates: list[Choice], now: float | None = None) -> list[Choice]:
    """The candidates this run has not used up."""
    spent = used_up(root, now)
    return [choice for choice in candidates if not any(same(choice, row) for row in spent)]


def current(root: Path, role: str, chosen: Choice, env: Mapping[str, str] | None = None,
            now: float | None = None) -> Choice:
    """``chosen``, or what stands in for it while it is used up. The choice itself is kept
    when nothing else is left, so its own limit is what the seat waits for."""
    if not any(same(chosen, row) for row in used_up(root, now)):
        return chosen
    return next(iter(remaining(root, listed(role, env), now)), chosen)


def seats(root: Path) -> dict[str, Choice]:
    """The coordinators this run moved to another choice, and to which."""
    try:
        with open(root / SEATS, encoding="utf-8",
                  opener=lambda p, f: os.open(p, f | getattr(os, "O_NOFOLLOW", 0))) as stream:
            moved = json.load(stream)
    except FileNotFoundError:
        return {}
    if not isinstance(moved, dict) or moved.keys() - set(COORDINATORS) or any(
            not isinstance(choice, dict) or choice.keys() != set(model_settings.FIELDS)
            or not all(isinstance(value, str) for value in choice.values())
            for choice in moved.values()):
        raise ValueError(f"{SEATS} is malformed; nothing was started")
    return moved


def move(root: Path, role: str, choice: Choice) -> None:
    _replace(root / SEATS, json.dumps({**seats(root), role: choice}, sort_keys=True))


def spoken(choice: Mapping[str, str]) -> str:
    return choice["agent"] + (f" {choice['model']}" if choice.get("model") else "")


class Limit:
    """One seat's usage limit across checks: unseen, standing, or standing long enough."""

    def __init__(self, state: dict[str, Any] | None = None) -> None:
        self.state: dict[str, Any] = {} if state is None else state

    def see(self, shown: str | None, screen: str, paid: bool, now: float) -> str:
        """What this check means: ``""``, ``"standing"``, ``"paid"`` (said once, when a limit
        is confirmed where paid use is approved) or ``"used-up"``."""
        if shown is None:
            self.state.clear()
            return ""
        if self.state.get("screen") != screen:
            # Anything new on the screen is work, or a person: the wait starts again.
            self.state.update(screen=screen, since=now)
            return "standing"
        stood = now - float(self.state["since"])
        if not paid:
            return "used-up" if stood >= CONFIRM_S else "standing"
        if stood >= OVERAGE_GRACE_S:
            return "used-up"
        if stood >= CONFIRM_S and not self.state.get("told"):
            self.state["told"] = True
            return "paid"
        return "standing"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("current", "listed", "overage"))
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--role", choices=model_settings.ROLES, required=True)
    for field in model_settings.FIELDS:
        parser.add_argument(f"--{field}", default="")
    args = parser.parse_args()
    chosen = {field: vars(args)[field] for field in model_settings.FIELDS}
    try:
        env = environment(args.root)
        if args.action == "overage":
            print("approved" if overage_approved(chosen, env) else "off")
        elif args.action == "listed":
            print(json.dumps(listed(args.role, env), sort_keys=True))
        else:
            taken = current(args.root, args.role, chosen, env)
            if taken != chosen:
                print(f"{spoken(chosen)} has used up its plan; the {args.role} runs on "
                      f"{spoken(taken)}", file=sys.stderr)
            for field in model_settings.FIELDS:
                sys.stdout.buffer.write(taken[field].encode() + b"\0")
    except (OSError, ValueError) as error:
        print(f"next-best: {error}", file=sys.stderr)
        return 64
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
