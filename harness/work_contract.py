#!/usr/bin/env python3
"""Check a work contract, and render the brief each author builds or tests from.

The invariant: **the Coder and the Tester work from the same contract, and only the Coder
sees how to build it.** The two never see each other's work, so a contract that is
incomplete, contradicts itself, or reaches them in two versions is found late, as code and
tests that disagree. ``check`` names every gap a program can find. ``brief`` renders the
contract for one role, stamped with a revision that is the same for both roles, and leaves
the architecture guidance out of the Tester's.

It proves completeness and internal consistency only. Whether the contract is what the user
asked for is the Validator's and the Orchestrator's judgment
(``docs/standards/CONTRACTS.md``). No launch requires a contract file.

Exit codes: 0 = clean; 1 = the contract has gaps; 2 = the file is unreadable or malformed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

# Direct invocations use the Factory package beside this script.
if not __package__:
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

if TYPE_CHECKING:
    from boundary_register import is_placeholder
else:
    from harness.boundary_register import is_placeholder

SCHEMA = "work-contract/1"
SEVERITIES = ("must", "should", "may")
CRITICALITIES = ("Critical", "Standard", "Cosmetic")
EXTERNAL = "external:"
MAX_BYTES = 4 * 1024 * 1024

# Every object is closed: a misspelled key is refused, never silently ignored.
_TOP = {"schema": str, "outcome": str, "done_when": list, "out_of_scope": list,
        "assumptions": list, "questions": list, "constraints": list, "components": list,
        "guidance": list}
_DONE = {"id": str, "statement": str}
_CONSTRAINT = {"id": str, "severity": str, "applies_to": list, "rule": str, "violation": str,
               "reason": str}
_COMPONENT = {"name": str, "purpose": str, "criticality": str, "owns": list, "uses": list,
              "invariants": list, "operations": list}
_OPERATION = {"name": str, "takes": str, "returns": str, "fails": list}
_FAILURE = {"when": str, "result": str}
_GUIDANCE = {"advice": str, "reason": str}


class ContractError(ValueError):
    """The file cannot be read as a work contract; nothing in it can be judged."""


def _object(value: Any, shape: Mapping[str, type], where: str,
            optional: Sequence[str] = ()) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ContractError(f"{where}: expected an object")
    if unknown := sorted(set(value) - set(shape) - set(optional)):
        raise ContractError(f"{where}: unknown field {', '.join(unknown)}")
    if missing := [key for key in shape if key not in value]:
        raise ContractError(f"{where}: missing {', '.join(missing)}")
    for key, kind in shape.items():
        if not isinstance(value[key], kind):
            raise ContractError(f"{where}.{key}: expected {'text' if kind is str else 'a list'}")
    return value


def _texts(values: list[Any], where: str) -> None:
    if not all(isinstance(value, str) for value in values):
        raise ContractError(f"{where}: expected a list of text")


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    if repeated := [key for key, n in Counter(key for key, _ in pairs).items() if n > 1]:
        raise ContractError(f"repeated field {', '.join(repeated)}")
    return dict(pairs)


def load(path: pathlib.Path) -> dict[str, Any]:
    """Read a contract and hold it to its shape."""
    try:
        with path.open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ContractError(f"larger than {MAX_BYTES} bytes")
        value = json.loads(raw, object_pairs_hook=_unique_keys)
    except OSError as error:
        raise ContractError(f"cannot be read: {error.strerror}") from error
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as error:
        raise ContractError(f"not JSON: {error}") from error
    contract = _object(value, _TOP, "contract")
    if contract["schema"] != SCHEMA:
        raise ContractError(f"schema is {contract['schema']!r}, not {SCHEMA!r}")
    for key in ("out_of_scope", "assumptions", "questions"):
        _texts(contract[key], key)
    for index, row in enumerate(contract["done_when"]):
        _object(row, _DONE, f"done_when[{index}]")
    for index, row in enumerate(contract["constraints"]):
        _object(row, _CONSTRAINT, f"constraints[{index}]")
        _texts(row["applies_to"], f"constraints[{index}].applies_to")
        if row["severity"] not in SEVERITIES:
            raise ContractError(f"constraints[{index}].severity: use {', '.join(SEVERITIES)}")
    for index, row in enumerate(contract["components"]):
        where = f"components[{index}]"
        _object(row, _COMPONENT, where)
        if row["criticality"] not in CRITICALITIES:
            raise ContractError(f"{where}.criticality: use {', '.join(CRITICALITIES)}")
        for key in ("owns", "uses", "invariants"):
            _texts(row[key], f"{where}.{key}")
        for number, operation in enumerate(row["operations"]):
            at = f"{where}.operations[{number}]"
            _object(operation, _OPERATION, at, optional=("cannot_fail",))
            if not isinstance(operation.get("cannot_fail", ""), str):
                raise ContractError(f"{at}.cannot_fail: expected text")
            for place, failure in enumerate(operation["fails"]):
                _object(failure, _FAILURE, f"{at}.fails[{place}]")
    for index, row in enumerate(contract["guidance"]):
        _object(row, _GUIDANCE, f"guidance[{index}]")
    return contract


def _empty_text(value: Any, where: str) -> list[str]:
    """Name every blank or placeholder text at or under ``value``."""
    if isinstance(value, str):
        if not value.strip():
            return [f"{where}: is empty"]
        return [f"{where}: {value!r} is a placeholder"] if is_placeholder(value.strip()) else []
    if isinstance(value, dict):
        return [gap for key, item in value.items() for gap in _empty_text(item, f"{where}.{key}")]
    return [gap for index, item in enumerate(value)
            for gap in _empty_text(item, f"{where}[{index}]")]


def _same(text: str) -> str:
    """What two texts share when they differ only in case, spacing or final punctuation."""
    return " ".join(text.casefold().split()).rstrip(" .,;")


def _repeated(names: list[str]) -> list[str]:
    first = {_same(name): name for name in reversed(names)}
    return [first[key] for key, count in Counter(map(_same, names)).items() if count > 1]


def _circles(uses: dict[str, list[str]]) -> list[list[str]]:
    """One closed path through each cyclic group's first component in contract order."""
    group_of = _dependency_groups(uses)
    reported: set[str] = set()
    circles: list[list[str]] = []
    for start in uses:
        group = group_of[start]
        if group in reported:
            continue
        # Group membership alone doesn't give a path that follows actual dependencies.
        seen: set[str] = set()
        path: list[str] = []
        pending = [(start, False)]
        while pending:
            name, leaving = pending.pop()
            if leaving:
                path.pop()
            elif path and name == start:
                circles.append([*path, start])
                reported.add(group)
                break
            elif name not in seen:
                seen.add(name)
                path.append(name)
                pending.append((name, True))
                pending.extend((used, False) for used in uses[name] if group_of[used] == group)
    return circles


def _dependency_groups(uses: dict[str, list[str]]) -> dict[str, str]:
    """Give two components the same group exactly when each can reach the other."""
    dependents: dict[str, list[str]] = {name: [] for name in uses}
    for name, dependencies in uses.items():
        for used in dependencies:
            dependents[used].append(name)

    # Kosaraju's reverse pass keeps groups joined by a one-way dependency separate.
    group_of: dict[str, str] = {}
    for start in reversed(_finish_order(uses)):
        pending = [start]
        while pending:
            name = pending.pop()
            if name not in group_of:
                group_of[name] = start
                pending.extend(dependents[name])
    return group_of


def _finish_order(uses: dict[str, list[str]]) -> list[str]:
    """Depth-first finish order, keeping long dependency chains off the call stack."""
    seen: set[str] = set()
    order: list[str] = []
    for start in uses:
        pending = [(start, False)]
        while pending:
            name, leaving = pending.pop()
            if leaving:
                order.append(name)
            elif name not in seen:
                seen.add(name)
                pending.append((name, True))
                pending.extend((used, False) for used in uses[name])
    return order


def gaps(contract: dict[str, Any]) -> list[str]:
    """Every way this contract is incomplete or disagrees with itself."""
    found = [gap for key, value in contract.items() for gap in _empty_text(value, key)]
    components = contract["components"]
    names = [row["name"] for row in components]
    if not contract["done_when"]:
        found.append("done_when: nothing says when the work is done")
    found += [f"questions[{index}]: still open: {question}. Answer it, or record what you assume"
              for index, question in enumerate(contract["questions"])]
    identifiers = [row["id"] for row in contract["done_when"] + contract["constraints"]]
    found += [f"{name}: this id is used more than once" for name in _repeated(identifiers)]
    found += [f"{name}: this component is defined more than once" for name in _repeated(names)]

    excluded = {_same(item) for item in contract["out_of_scope"]}
    found += [f"{row['id']}: is needed to be done and is also out of scope"
              for row in contract["done_when"] if _same(row["statement"]) in excluded]

    for row in contract["constraints"]:
        if not row["applies_to"]:
            found.append(f"{row['id']}: applies to no component")
        found += [f"{row['id']}: applies to {name}, which no component defines"
                  for name in row["applies_to"] if name not in names]

    # Later definitions can add facts. Keep each owner's first spelling for each fact.
    owners: dict[str, dict[str, str]] = {}
    for row in components:
        name = row["name"]
        owner = _same(name)
        for fact in row["owns"]:
            owners.setdefault(_same(fact), {}).setdefault(owner, name)
    found += [f"{fact!r} is owned by {' and '.join(who.values())}; one fact has one owner (A1)"
              for fact, who in owners.items() if len(who) > 1]

    offered = {row["name"]: row["operations"] for row in components}
    bound = {name for row in contract["constraints"] if row["severity"] == "must"
             for name in row["applies_to"]}
    # An external reference stays external even if a component has that exact name.
    local_uses: dict[str, list[str]] = {}
    for row in components:
        name = row["name"]
        local_uses[name] = []
        for used in row["uses"]:
            if used.startswith(EXTERNAL):
                if not used.removeprefix(EXTERNAL).strip():
                    found.append(f"{name}: uses {used!r}, which names no system")
                continue
            if used not in offered:
                found.append(f"{name}: uses {used}, which no component defines "
                             f"(write {EXTERNAL}{used} for a system outside this work)")
                continue
            local_uses[name].append(used)
            if not offered[used]:
                found.append(f"{name}: uses {used}, which offers no operation")
        if row["criticality"] == "Critical" and not row["invariants"] and name not in bound:
            found.append(f"{name}: is Critical, but no invariant or must constraint protects it")
        found += [f"{name}.{operation}: this operation is defined more than once"
                  for operation in _repeated([item["name"] for item in row["operations"]])]
        for operation in row["operations"]:
            if not operation["fails"] and "cannot_fail" not in operation:
                found.append(f"{name}.{operation['name']}: does not say how it fails "
                             "(list the failures, or say why in cannot_fail)")
            elif operation["fails"] and "cannot_fail" in operation:
                found.append(f"{name}.{operation['name']}: lists failures and says it cannot fail")
            found += [f"{name}.{operation['name']}: says more than once what happens when {when}; "
                      "one failure has one result"
                      for when in _repeated([item["when"] for item in operation["fails"]])]
    for circle in _circles(local_uses):
        found.append(f"components depend on each other in a circle: {' -> '.join(circle)}")
    return found


def revision(contract: dict[str, Any]) -> str:
    """Identify what both authors hold: everything but the Coder's guidance."""
    shared = {key: value for key, value in contract.items() if key != "guidance"}
    return hashlib.sha256(json.dumps(shared, sort_keys=True).encode()).hexdigest()[:12]


def brief(contract: dict[str, Any], role: str) -> str:
    """Render the contract for one author."""
    lines = ["# Contract", "", f"Revision {revision(contract)}. The other author holds the same "
             "revision. If something here is missing, contradictory or impossible, ask the "
             "Validator; do not settle it yourself.", "", "## Outcome", "", contract["outcome"]]

    def section(title: str, rows: list[str]) -> None:
        if rows:
            lines.extend(["", f"## {title}", "", *(f"- {row}" for row in rows)])

    section("Done when", [f"{row['id']}: {row['statement']}" for row in contract["done_when"]])
    section("Out of scope", contract["out_of_scope"])
    section("Assumptions", contract["assumptions"])
    section("Constraints", [
        f"{row['id']} ({row['severity']}, {', '.join(row['applies_to'])}): {row['rule']} "
        f"Violated when: {row['violation']} Why: {row['reason']}"
        for row in contract["constraints"]])
    for row in contract["components"]:
        lines += ["", f"## Component: {row['name']} ({row['criticality']})", "", row["purpose"]]
        for label, key in (("Owns", "owns"), ("Uses", "uses"), ("Always true", "invariants")):
            if row[key]:
                lines += ["", f"{label}:", *(f"- {item}" for item in row[key])]
        for item in row["operations"]:
            lines += ["", f"### {item['name']}", "", f"- Takes: {item['takes']}",
                      f"- Returns: {item['returns']}"]
            lines += [f"- Fails when {failure['when']}: {failure['result']}"
                      for failure in item["fails"]]
            if "cannot_fail" in item:
                lines.append(f"- Cannot fail: {item['cannot_fail']}")
    if role == "coder":
        section("Architecture guidance (yours only; it adds no requirement)",
                [f"{row['advice']} Why: {row['reason']}" for row in contract["guidance"]])
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check a work contract or render an author brief.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="list every gap").add_argument("file", type=pathlib.Path)
    render = commands.add_parser("brief", help="render the contract for one author")
    render.add_argument("file", type=pathlib.Path)
    render.add_argument("--role", choices=("coder", "tester"), required=True)
    args = parser.parse_args(argv)
    try:
        contract = load(args.file)
    except ContractError as error:
        print(f"work contract: {args.file}: {error}", file=sys.stderr)
        return 2
    if found := gaps(contract):
        print(f"work contract: {len(found)} to resolve in {args.file}", file=sys.stderr)
        print("\n".join(f"- {gap}" for gap in found), file=sys.stderr)
        return 1
    if args.command == "check":
        print(f"work contract: complete and consistent, revision {revision(contract)}")
    else:
        if args.role == "tester" and contract["guidance"]:
            print("work contract: architecture guidance left out of the Tester's brief",
                  file=sys.stderr)
        print(brief(contract, args.role), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
