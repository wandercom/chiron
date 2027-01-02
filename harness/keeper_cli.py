"""Keep one resident loop per home while letting short commands share its state lock."""

import argparse
import fcntl
import json
import os
import signal
import socket
import sys
import threading
from pathlib import Path
from typing import Any, NoReturn

# Direct CLI invocation must use the package beside this script, even outside the checkout.
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from harness import keeper, keeper_synedrion
from harness import keeper_settings as defaults
from harness.keeper_source import locked, read


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        self.exit(64, f"factory keeper: {message}\n")


def parser() -> Parser:
    root = Parser(prog="factory keeper")
    commands = root.add_subparsers(dest="action", required=True)
    default = os.getenv("FACTORY_KEEPER_HOME") or defaults.DEFAULT_HOME
    actions = ("run", "list", "pause", "unpause", "retry", "stop", "say", "accept", "break-glass")
    for action in actions:
        cmd = commands.add_parser(action)
        cmd.add_argument("--home", type=Path, default=default)
        if action in {"retry", "stop", "say", "accept"}:
            cmd.add_argument("workstream")
        if action == "break-glass":
            cmd.add_argument("task")
            cmd.add_argument("--run", required=True)
            cmd.add_argument("--may-overlap", action="store_true", required=True)
            cmd.add_argument("--by", required=True)
            cmd.add_argument("--why", required=True)
        if action == "say":
            cmd.add_argument("text")
        if action == "accept":
            cmd.add_argument("--by", required=True)
            cmd.add_argument("--source", required=True)
        if action == "list":
            cmd.add_argument("--json", action="store_true")
        if action == "run":
            named = os.getenv(defaults.PLANNER)
            planner = Path(named).expanduser() if named else None
            work = cmd.add_mutually_exclusive_group(required=not planner)
            work.add_argument("--tasks", type=Path)
            work.add_argument("--synedrion", type=Path, default=planner)
            cmd.add_argument("--slots", type=int, default=defaults.SLOTS)
            cmd.add_argument("--once", action="store_true")
            cmd.add_argument("--every", type=float, default=defaults.EVERY)
            cmd.add_argument("--quiet-minutes", type=float, default=defaults.QUIET / 60)
            cmd.add_argument("--answer-minutes", type=float, default=defaults.ANSWER / 60)
            cmd.add_argument("--max-restarts", type=int, default=defaults.RESTARTS)
            cmd.add_argument("--lease-seconds", type=int, default=defaults.LEASE)
            cmd.add_argument("--min-free-gb", type=float, default=defaults.FREE / defaults.GIB)
            cmd.add_argument("--allow-temporary-home", action="store_true")
    return root


def _run(k, args):
    with locked(k.home / defaults.RUN_LOCK, fcntl.LOCK_EX | fcntl.LOCK_NB):
        chosen = dict(tasks=args.tasks, synedrion=args.synedrion)
        k.use(**{name: str(path.resolve()) if path else None for name, path in chosen.items()})
        stopped = threading.Event()
        previous = signal.signal(signal.SIGTERM, lambda *_: stopped.set())
        detail = dict(slots=k.slots, temporary=keeper.temporary(k.home))
        k.event("keeper-started", **detail)
        try:
            while not stopped.is_set():
                k.tick()
                if args.once or stopped.wait(args.every):
                    break
        except KeyboardInterrupt:
            stopped.set()
        finally:
            signal.signal(signal.SIGTERM, previous)
            k.event("keeper-stopped", **detail)


def _display(status, as_json):
    if as_json:
        print(json.dumps(status))
        return
    runs, silent = status.pop("runs"), status.pop("silent")
    waiting = [dict(waits_for=row.pop("holder"), **row) for row in silent]
    retries = status.pop("retries")
    for row in [status, *runs, *waiting, *retries]:
        print(" ".join(f"{key}={value}" for key, value in row.items()).replace("\n", "\\n"))


def _command(args):
    home = args.home.expanduser().resolve()
    if args.action == "run":
        if (
            min(args.slots, args.every) <= 0
            or args.lease_seconds < defaults.SHORTEST_LEASE
            or min(args.quiet_minutes, args.answer_minutes, args.max_restarts, args.min_free_gb) < 0
        ):
            raise SystemExit(64)
        if args.tasks and args.synedrion:
            # This machine names a planner, so a file here must not hand out work beside it.
            raise keeper.Refused("planned-by-synedrion")
        tasks, synedrion = args.tasks, args.synedrion
        options: dict[str, Any] = dict(
            slots=args.slots,
            quiet_seconds=int(args.quiet_minutes * 60),
            answer_seconds=int(args.answer_minutes * 60),
            max_restarts=args.max_restarts,
            lease_seconds=args.lease_seconds,
            min_free_bytes=int(args.min_free_gb * defaults.GIB),
            allow_temporary_home=args.allow_temporary_home,
        )
    else:
        data = read(home / defaults.STATE, {})
        tasks = Path(data.get("tasks", home / defaults.DEFAULT_TASK_FILE))
        synedrion = Path(data["synedrion"]) if "synedrion" in data else None
        options = dict(allow_temporary_home="tasks" in data or "last" in data)
    source: keeper.WorkSource
    if synedrion:
        source, worker = keeper_synedrion.load(synedrion)
    else:
        source, worker = keeper.FileSource(tasks), f"{socket.gethostname()}:{home}"
    k = keeper.Keeper(
        home,
        source,
        keeper.FactoryDriver(home),
        worker=worker,
        **options,
    )
    match args.action:
        case "run":
            _run(k, args)
        case "list":
            _display(k.list(), args.json)
        case "pause":
            k.pause()
        case "unpause":
            k.unpause()
        case "retry":
            print(k.retry(args.workstream))
        case "stop":
            k.stop(args.workstream)
        case "say":
            k.say(args.workstream, args.text)
        case "break-glass":
            k.break_glass(args.task, run=args.run, by=args.by, why=args.why)
        case "accept":
            k.accept(args.workstream, by=args.by, source=args.source)


def main(argv: list[str]) -> int:
    try:
        _command(parser().parse_args(argv))
    except keeper.Refused as exc:
        print("factory keeper: refused:", exc.reason, file=sys.stderr)
        for name in exc.detail.get("retryable", exc.detail.get("live", [])):
            print(name, file=sys.stderr)
        if exc.reason == "pull-request-exists":
            print(exc.detail["pull_request"], file=sys.stderr)
        return 77
    except keeper.ReleasePending:
        print(
            "factory keeper: stopped, but the work source did not answer, so the task stays "
            "claimed. The keeper hands it back on its next pass, or run this again.",
            file=sys.stderr,
        )
        return 75
    except BlockingIOError:
        print("factory keeper: a keeper is already running there", file=sys.stderr)
        return 75
    except Exception as exc:
        message = type(exc).__name__
        if isinstance(exc, (OSError, ValueError)) and not isinstance(exc, UnicodeError):
            message += f" {exc}"
        print("factory keeper: failed:", message, file=sys.stderr)
        return 70
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
