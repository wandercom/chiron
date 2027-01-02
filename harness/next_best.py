#!/usr/bin/env python3
"""Which model takes a role over when its own has used up its plan, so the work goes on.

A seat at its provider's usage limit looks alive and does nothing until the limit resets. None
of the agents we run reports that as an event, so what Factory has is the seat's own screen or
log. That is a *possible* limit: it is told to both coordinators and never ends or moves a role
by itself. A coordinator that has looked hands the role on with one command (``hand-on``,
seat_takeover.py), without waiting for the reset and without asking a person.

Per run this module keeps which selections are used up (``used-up.jsonl``) and names the next
choice. The operator's ``[[next_best]]`` list says what may take over, for any role, and may
repeat a model that already holds another role. Without a list the selections this run was
started with are used, so nothing the operator did not choose is ever introduced.
``next_best = []`` turns it off.

Paid use past the plan is a separate approval, ``[overage] approved``. Where it is given, a
limit or a budget is not the end of the model: the role stays and the work carries on. Both the
list and the approvals are the ones the run was started with (``run-models.json``), and an
approval counts only while the operator's configuration still gives it. That record names its
run: one that is missing, malformed or another run's approves nothing.

Only a provider's own usage limit counts. A sign-in failure, an outage or a slow answer is
never one. Factory never turns paid use on at a provider and never changes an account.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import importlib
import json
import os
import re
import sys
import time
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any

# The lane scripts call this by path; the coordinators import it from the package.
model_settings = (importlib.import_module("harness.model_settings") if __package__
                  else importlib.import_module("model_settings"))
seat_attention = (importlib.import_module("harness.seat_attention") if __package__
                  else importlib.import_module("seat_attention"))
run_policy = (importlib.import_module("harness.run_policy") if __package__
              else importlib.import_module("run_policy"))
agents = (importlib.import_module("harness.agents") if __package__
          else importlib.import_module("agents"))

Choice = dict[str, str]
LEDGER = "used-up.jsonl"
SCHEMA = "factory-used-up/1"
SEATS = "seat-choices.json"
RUN = "run-models.json"
RUN_SCHEMA = "factory-run-models/1"
COORDINATORS = ("validator", "orchestrator")
#: The order the run's own roles are offered in when the operator named no list.
SHARED_ORDER = ("validator", "coder", "tester", "orchestrator")
#: When a provider does not say when its limit resets: the length of the short window the
#: plan-billed CLIs use. Being wrong costs one more short try.
RESET_S = 5 * 3600.0
#: How long a limit must stand, unchanged, before it is told. With paid use approved the
#: provider is given longer to carry on before the coordinators are asked to hand the role on.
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


def keep(root: Path, choices: Mapping[str, Choice], env: Mapping[str, str] | None = None,
         *, whole: bool = True) -> None:
    """Bind the run to what it was started with: where its configuration is, what may take a
    role over, which models may be used past their plan, and each role's own selection.

    A whole start writes it, which is how an operator renews an approval. Starting one seat
    again never approves paid use: it keeps the record as it is, readable or not, and gives a
    run that has none one without an approval. Seats are not given ``FACTORY_CONFIG``, and a
    lane one of them starts must go by the same record."""
    if not whole and os.path.lexists(root / RUN):
        return
    given = os.environ if env is None else env
    try:
        config = model_settings.configuration(given)
    except (OSError, ValueError):
        config = {}  # unreadable: no approval, and only the run's own selections
    named = given.get("FACTORY_CONFIG")
    before = (bound(root) or {}).get("roles", {})
    record = {
        "schema": RUN_SCHEMA,
        "run": _identity(root),
        "config": str(Path(named).absolute()) if named else "",
        "overage": config.get("overage", {}).get("approved", []) if whole else [],
        "next_best": ([_choice(entry) for entry in config["next_best"]]
                      if "next_best" in config else None),
        # A coordinator that was moved keeps the selection the operator gave it.
        "roles": {**{role: _choice(choice) for role, choice in choices.items()},
                  **{role: before[role] for role in seats(root) if role in before}},
    }
    _replace(root / RUN, json.dumps(record, sort_keys=True))


def _choice(entry: Mapping[str, str]) -> Choice:
    choice = {field: entry.get(field, "") for field in model_settings.FIELDS}
    choice["model"] = model_settings.settled_model(choice["agent"], choice["model"])
    return choice


def _is_choice(value: object) -> bool:
    return (isinstance(value, dict) and value.keys() == set(model_settings.FIELDS)
            and all(isinstance(field, str) for field in value.values()))


def _identity(root: Path) -> dict[str, str] | None:
    """Which run this is: its name and the digest of its task record, which never changes and
    holds its start and a random value. None where that record is not readable."""
    try:
        with open(root / "harness.json", "rb",
                  opener=lambda p, f: os.open(p, f | getattr(os, "O_NOFOLLOW", 0))) as stream:
            content = stream.read()
        if json.loads(content)["run_id"] != root.name:
            return None
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return {"run_id": root.name, "task_record": "sha256:" + hashlib.sha256(content).hexdigest()}


def bound(root: Path) -> dict[str, Any] | None:
    """What the run was started with, or None where that is not on record, not readable or not
    this run's. A run without it has no approval and nothing that could take a role over."""
    try:
        with open(root / RUN, encoding="utf-8",
                  opener=lambda p, f: os.open(p, f | getattr(os, "O_NOFOLLOW", 0))) as stream:
            record = json.load(stream)
        overage, following = record["overage"], record["next_best"]
        if (record["schema"] == RUN_SCHEMA and record["run"] is not None
                and record["run"] == _identity(root) and isinstance(record["config"], str)
                and isinstance(overage, list)
                and all(isinstance(entry, str) for entry in overage)
                and (following is None or isinstance(following, list)
                     and all(map(_is_choice, following)))
                and not record["roles"].keys() - set(model_settings.ROLES)
                and all(map(_is_choice, record["roles"].values()))):
            return record
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return None


def environment(root: Path, env: Mapping[str, str] | None = None) -> dict[str, str]:
    """``env`` with the configuration the run was started with. That one wins over a name in
    ``env``, which may be relative to another directory or belong to another run."""
    given = dict(os.environ if env is None else env)
    record = bound(root)
    if record is not None:
        given.pop("FACTORY_CONFIG", None)
        if record["config"]:
            given["FACTORY_CONFIG"] = record["config"]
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


def _approves(entries: list[str], choice: Mapping[str, str]) -> bool:
    agent = model_settings._native_adapter(choice["agent"])
    for entry in entries:
        name, _, model = entry.strip().partition("/")
        if name == "*" and not model or model_settings._native_adapter(name) == agent and (
                not model or model == choice.get("model")):
            return True
    return False


def overage_approved(root: Path, choice: Mapping[str, str],
                     env: Mapping[str, str] | None = None) -> bool:
    """Whether the operator approved paid use past this selection's plan, or past a cap, for
    this run: when it was started and still. Anything unreadable is no approval."""
    record = bound(root)
    if record is None or not _approves(record["overage"], choice):
        return False
    try:
        config = model_settings.configuration(environment(root, env))
    except (OSError, ValueError):
        return False
    return _approves(config.get("overage", {}).get("approved", []), choice)


Notice = tuple[str, int]


def at_limit(screen: str, *, log: bool = False) -> Notice | None:
    """The provider's own usage-limit row a screen ends at and how many rows stand under it, or
    None. With ``log``, the screen is the end of a stream log, whose last few rows may hold the
    limit as a JSON error's text."""
    last = 5 if log else seat_attention.TAIL_LINES
    rows = [row for row in screen.splitlines() if row.strip()][-last:]
    for below, row in enumerate(reversed(rows)):
        own = _OWN_ROW.match(row) or log and _LOG_ROW.search(row)
        if own and seat_attention.PATTERNS["usage_limit"].search(row):
            return row.strip(), below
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
           now: float | None = None, by: str = "") -> None:
    now = time.time() if now is None else now
    if any(choice["agent"] == row["agent"] and choice.get("model", "") == row["model"]
           for row in used_up(root, now)):
        return  # a repeated request or a resumed handoff records it once
    found = _RESETS.search(shown)
    wait = (int(found[1]) * (3600 if found[2] == "h" else 60)) if found else RESET_S
    row = {"schema": SCHEMA, "ts": dt.datetime.fromtimestamp(now, dt.UTC).isoformat(
               timespec="seconds"),
           "role": role, "agent": choice["agent"], "model": choice.get("model", ""), "by": by,
           "until": now + wait}
    fd = os.open(root / LEDGER,
                 os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        os.write(fd, (json.dumps(row, sort_keys=True) + "\n").encode())
    finally:
        os.close(fd)


def _ready(root: Path, role: str, choice: Choice, env: Mapping[str, str]) -> bool:
    """Whether this machine can start ``choice`` in ``role`` under the run's own rules. Nothing
    is asked of a provider; a start makes its own full checks again."""
    try:
        model_settings.validate_selection(choice, role)
        if role in COORDINATORS:
            program = model_settings.resident_program(choice["agent"], choice["model"])
        else:
            program = agents.describe_lane(choice["agent"])[0].executable
        if not model_settings.executable_on_path(program, env.get("PATH", os.defpath)):
            return False
        run_policy.decide(
            lambda: run_policy.facts(run=root.name, repository=run_policy._repository(root),
                                     role=role, environ=env, **choice),
            rules=lambda: run_policy.held_to(root, env))
        run_policy.require_reason(root, choice["agent"], choice["model"], env)
    except (SystemExit, OSError, ValueError):
        return False  # a CLI that cannot hold this role, or one the run's rules refuse
    return True


def listed(root: Path, role: str, env: Mapping[str, str] | None = None) -> list[Choice]:
    """Every choice ``role`` can be moved to on this machine, best first, used up or not."""
    record = bound(root)
    if record is None:
        return []
    named = record["next_best"]
    if named is None:
        named = [record["roles"][other] for other in SHARED_ORDER if other in record["roles"]]
    env = environment(root, env)
    found: list[Choice] = []
    for choice in map(_choice, named):
        if choice["agent"] != "kickoff" and choice not in found and _ready(
                root, role, choice, env):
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
    return next(iter(remaining(root, listed(root, role, env), now)), chosen)


def seats(root: Path) -> dict[str, Choice]:
    """The coordinators this run moved to another choice, and to which."""
    try:
        with open(root / SEATS, encoding="utf-8",
                  opener=lambda p, f: os.open(p, f | getattr(os, "O_NOFOLLOW", 0))) as stream:
            moved = json.load(stream)
    except FileNotFoundError:
        return {}
    if not isinstance(moved, dict) or moved.keys() - set(COORDINATORS) or any(
            not _is_choice(choice) for choice in moved.values()):
        raise ValueError(f"{SEATS} is malformed; nothing was started")
    return moved


def move(root: Path, role: str, choice: Choice) -> None:
    _replace(root / SEATS, json.dumps({**seats(root), role: choice}, sort_keys=True))


def spoken(choice: Mapping[str, str]) -> str:
    return choice["agent"] + (f" {choice['model']}" if choice.get("model") else "")


class Limit:
    """One seat's usage limit across checks. What it says is what its screen looks like, never
    proof that the provider has stopped the seat.

    ``seen`` names one stand of a limit: from the check that first saw this very screen until
    work, a change or a check that could read nothing. A request to hand the role on is bound to
    it, so it can never count for a limit that came after."""

    def __init__(self, state: dict[str, Any] | None = None) -> None:
        self.state: dict[str, Any] = {} if state is None else state

    def unknown(self) -> None:
        """Nothing was read, or another watcher reads now: the wait starts again, and a limit
        that then stands is told again, whether or not a request was waiting."""
        for field in ("since", "screen", "seen", "told"):
            self.state.pop(field, None)

    def see(self, notice: Notice | None, screen: str, paid: bool, now: float) -> str:
        """What this check means: ``""``, ``"paid"`` (paid use is approved, and the limit has
        stood for ``CONFIRM_S``) or ``"possible"``. Each is returned until ``said``."""
        if notice is None:
            self.state.clear()
            return ""
        row, below = re.sub(r"\d+", "#", notice[0]), notice[1]
        if self.state.get("row") == row:
            more = below - int(self.state["below"])
            if more < 0:
                self.state.pop("passed", None)  # said again, lower: a new notice
            elif more > 0:
                self.state["passed"] = True  # newer output under it: the seat went on past it
        else:
            self.state.pop("passed", None)
        self.state.update(row=row, below=below)
        if self.state.get("passed"):
            self.unknown()  # a notice said again after this is another limit
            return ""
        if self.state.get("screen") != screen or "since" not in self.state:
            # Anything new on the screen is work, or a person: the wait starts again.
            self.state.update(screen=screen, since=now, seen=uuid.uuid4().hex)
            return ""
        stood = now - float(self.state["since"])
        told = self.state.get("told", [])
        if paid and stood >= CONFIRM_S and "paid" not in told:
            return "paid"
        if stood >= (OVERAGE_GRACE_S if paid else CONFIRM_S) and "possible" not in told:
            return "possible"
        return ""

    def said(self, meaning: str) -> None:
        self.state["told"] = [*self.state.get("told", []), meaning]

    def standing(self, now: float) -> str:
        """Which stand of a limit the last check saw, once it has stood unchanged for
        ``CONFIRM_S``; an empty string when there is none to hand a role on for."""
        if "since" not in self.state or now - float(self.state["since"]) < CONFIRM_S:
            return ""
        return str(self.state.get("seen") or "")

    def asked_too_early(self) -> None:
        """A request named an earlier stand and is over: the one there is now is told again."""
        self.state.pop("told", None)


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
            print("approved" if overage_approved(args.root, chosen, env) else "off")
        elif args.action == "listed":
            print(json.dumps(listed(args.root, args.role, env), sort_keys=True))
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
