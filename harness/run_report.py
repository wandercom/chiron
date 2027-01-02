"""Say what this machine's Factory runs show, so that no other tool opens their folders.

One line of JSON per pass, on standard output. Each line is a whole message: what it is, who
says it, when, and an ID for exactly that content. A reader needs nothing else, and gets it
again by asking again. Reading never writes to a run or a clone.

A message says what a run's own files say. It grants nothing: a passing `check` here is the
builder's word about its own work, never a validation.
"""

import argparse
import hashlib
import importlib
import json
import os
import pwd
import re
import stat
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# Direct CLI invocation must use the package beside this script, even outside the checkout.
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from factory_core import __version__  # noqa: E402

ASKING = importlib.import_module("harness.native_session").ASKING
KEEPER = importlib.import_module("harness.keeper_settings")
SCHEMA = "factory-runs/1"
EVERY = 60
LONGEST = 24 * 60 * 60
LARGEST = 16 * 1024 * 1024  # The most bytes one message may be. Readers may refuse more.
LONGEST_TITLE = 200
# A lane's first round is named for its role, and a later one adds to that: coder.r2.
SLOT = re.compile(r"(coder|tester)[A-Za-z0-9._-]*")
# What the launcher writes about a launch. Only an active one started an author.
STATUSES = ("planned", "active", "launch-failed")
# The journal's other rows, which have no status.
NO_STATUS = ("factory-tmux-lane-freeze/1", "factory-tmux-lane-reopen/1")
FULL_COMMIT = re.compile(r"[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?")
TIME = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-5][0-9])"
)
BAD = (ValueError, TypeError, KeyError, OverflowError, RecursionError)

Row = dict[str, Any]


class Unreported(Exception):
    """The run's files don't say enough. The message names the file and says no more."""


def need(condition: object) -> None:
    if not condition:
        raise ValueError


def text(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError
    value.encode("utf-8")
    return value


def commit(value: object) -> str:
    need(FULL_COMMIT.fullmatch(text(value)))
    return str(value).lower()


def stamp(when: datetime) -> str:
    return when.astimezone(UTC).isoformat().replace("+00:00", "Z")


def moment(value: object) -> datetime:
    need(TIME.fullmatch(text(value)))
    return datetime.fromisoformat(str(value)).astimezone(UTC)


def _constant(value: str) -> None:
    raise ValueError(value)


def _object(line: str) -> Row:
    value = json.loads(line, parse_constant=_constant)
    if not isinstance(value, dict):
        raise ValueError
    return value


@contextmanager
def _opened(root: Path, name: str, folder: bool = False) -> Iterator[int]:
    """One file or folder of the run, held open. No link on the way is followed.

    Each step opens from the folder already held, so a name that is swapped for a link
    between two looks can't lead anywhere else.
    """

    look = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    parts = Path(name).parts
    held = os.open(root, look | os.O_DIRECTORY)
    try:
        for number, part in enumerate(parts, 1):
            inside = os.O_DIRECTORY if folder or number < len(parts) else 0
            found = os.open(part, look | inside, dir_fd=held)
            os.close(held)
            held = found
        yield held
    finally:
        os.close(held)


def _read_bytes(root: Path, name: str) -> bytes | None:
    """One regular file of the run, or None if there is none."""

    try:
        with _opened(root, name) as found:
            if not stat.S_ISREG(os.fstat(found).st_mode):
                raise OSError
            with open(found, "rb", closefd=False) as stream:
                return stream.read()
    except FileNotFoundError:
        return None
    except OSError:
        raise Unreported("unreadable: " + name) from None
    except ValueError:
        raise Unreported("invalid: " + name) from None


def _contents(root: Path, name: str) -> str | None:
    content = _read_bytes(root, name)
    try:
        return content.decode("utf-8") if content is not None else None
    except UnicodeDecodeError:
        raise Unreported("invalid: " + name) from None


def _required(root: Path, name: str) -> str:
    found = _contents(root, name)
    if found is None:
        raise Unreported("missing: " + name)
    return found


def _parse[T](name: str, content: str, parse: Callable[[Row], T]) -> T:
    try:
        return parse(_object(content))
    except BAD:
        raise Unreported("invalid: " + name) from None


def _rows[T](name: str, content: str, parse: Callable[[Row, int], T]) -> list[T]:
    """Every nonblank line. One bad line makes the file say nothing."""

    try:
        return [parse(_object(line), number)
                for number, line in enumerate(content.split("\n"), 1) if line.strip()]
    except BAD:
        raise Unreported("invalid: " + name) from None


def _names(root: Path, name: str, folders: bool = False) -> list[str]:
    """What a folder of the run holds. A link counts as a folder, so that opening it fails."""

    try:
        with _opened(root, name, folder=True) as found, os.scandir(found) as entries:
            return sorted(entry.name for entry in entries if not folders
                          or entry.is_symlink() or entry.is_dir(follow_symlinks=False))
    except FileNotFoundError:
        return []
    except OSError:
        raise Unreported("unreadable: " + name) from None


def _history(slot: str, repository: str, base: str) -> tuple[dict[str, str], set[str]]:
    """The lane's own commits with their times, and every path one of them changed."""

    # Plumbing only. Isolate from inherited Git overrides and disable helpers.
    # Resolve relative PATH entries before changing to the clone directory.
    path = os.pathsep.join(map(os.path.abspath, os.get_exec_path()))

    def git(*args: str) -> bytes:
        return subprocess.run(
            ["git", "--no-pager", "--no-optional-locks", "--no-replace-objects",
             "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
             "-c", "protocol.allow=never", "-c", "diff.external=", *args],
            cwd=repository, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, check=True, timeout=30,
            env={"PATH": path, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                 "GIT_TERMINAL_PROMPT": "0", "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": ""},
        ).stdout

    try:
        need(git("rev-parse", "--show-prefix", "--is-inside-work-tree") == b"\ntrue\n")
        head = commit(git("rev-parse", "--verify", "HEAD^{commit}").decode().strip())
        git("merge-base", "--is-ancestor", base, head)
        commits: dict[str, str] = {}
        paths: set[str] = set()
        listed = git("rev-list", "--timestamp", "--parents", f"{base}..{head}")
        for line in listed.decode().splitlines():
            date, sha, *parents = line.split()
            commits[sha] = stamp(datetime.fromtimestamp(int(date), UTC))
            changed = git("diff-tree", "--root", "--no-commit-id", "-r", "--name-only", "-z",
                          "--no-renames", "--no-ext-diff", "--no-textconv", *parents[:1], sha)
            paths.update(filter(None, changed.decode().split("\0")))
        return commits, paths
    except (ValueError, OverflowError, OSError, subprocess.SubprocessError):
        raise Unreported("git: " + slot) from None


def _lanes(root: Path, run: str) -> tuple[dict[str, tuple[set[str], dict[str, str]]], set[str]]:
    """Each launched role's slots and commits, and every path the run changed."""

    launched: dict[str, set[str]] = {}
    for journal in _names(root, "tmux-lanes"):
        slot = journal.removesuffix("-launch.jsonl")
        named = SLOT.fullmatch(slot)
        if slot == journal or not named:
            continue

        def active(row: Row, _number: int, slot: str = slot) -> bool:
            need(row["run_id"] == run and row["slot"] == slot)
            if "status" not in row:
                need(row["schema_version"] in NO_STATUS)
                return False
            need(row["status"] in STATUSES)
            # A probe tries a model out. It does none of the run's work.
            return row["status"] == "active" and row.get("mode") != "qualify"

        name = f"tmux-lanes/{journal}"
        if any(_rows(name, _required(root, name), active)):
            launched.setdefault(named[1], set()).add(slot)

    def inputs(row: Row) -> tuple[str, str]:
        repository = text(row["repository"])
        need(os.path.isabs(repository))
        return repository, commit(row["initial_commit"])

    lanes: dict[str, tuple[set[str], dict[str, str]]] = {}
    paths: set[str] = set()
    for role, slots in sorted(launched.items()):
        # Every round of a role works in the one clone prepared for it.
        name = f"inputs/{role}.json"
        repository, base = _parse(name, _required(root, name), inputs)
        commits, changed = _history(role, repository, base)
        lanes[role] = slots, commits
        paths |= changed
    return lanes, paths


def _check(root: Path, run: str) -> Row | None:
    """The run's latest finished test result, in the builder's own words."""

    latest: tuple[datetime, str, Row] | None = None
    for folder in _names(root, "validation", folders=True):
        name = f"validation/{folder}/result.json"

        def result(row: Row, name: str = name) -> tuple[datetime, str, Row] | None:
            need(row["run"] == run)
            status = text(row["status"])
            if row.get("finished_at") is None:
                return None
            need(type(row["exit_code"]) is int)
            requested, built = text(row["requested_commit"]), row.get("candidate")
            tested = built.get("commit", requested) if isinstance(built, dict) else requested
            exact = isinstance(tested, str) and FULL_COMMIT.fullmatch(tested)
            finished = moment(row["finished_at"])
            return finished, name, {
                "result": name, "finished_at": stamp(finished), "requested": requested,
                "commit": tested.lower() if exact else None,
                "passed": status == "tests-passed" and row["exit_code"] == 0}

        content = _contents(root, name)
        found = None if content is None else _parse(name, content, result)
        if found and (latest is None or found[:2] > latest[:2]):
            latest = found
    return latest[2] if latest else None


def _said(rows: list[tuple[datetime, int, str, str]], detailed: bool = True) -> Row | None:
    """The newest of these rows. A later line wins a tie."""

    if not rows:
        return None
    at, line, _kind, detail = max(rows)
    return {"at": stamp(at), "line": line, **({"detail": detail} if detailed else {})}


def _title(task: str) -> str:
    """The task's first heading. A task given as plain words has none, so then its first line."""

    task = task.replace("\r\n", "\n").replace("\r", "\n")
    for line in _task_lines(task):
        if heading := re.match(r"#{1,6}[ \t]+(\S.*)", line):
            return heading[1].strip()[:LONGEST_TITLE]

    first = re.search(r"(\S.*)", task)
    if not first:
        raise Unreported("empty: TASK.md")
    return first[1].strip()[:LONGEST_TITLE]


def _task_lines(task: str) -> Iterator[str]:
    """Keep example delimiters local to the list item or block that opened them."""

    indents = [0]  # The task itself contains every list item.
    list_item = re.compile(r" {0,3}(?:[-+*]|[0-9]{1,9}[.)]) {1,4}")
    end = None
    in_paragraph = False
    for line in task.split("\n"):
        content = line.expandtabs(4)
        if content.strip():
            indent = len(content) - len(content.lstrip(" "))
            while indent < indents[-1]:
                indents.pop()
                end = None
                in_paragraph = False
        offset = indents[-1]
        if end:
            if end.search(content[offset:]):
                end = None
            continue

        while item := list_item.match(content, offset):
            offset = item.end()
            indents.append(offset)
            in_paragraph = False
        content = content[offset:]
        if html := _html_end(content, in_paragraph):
            # HTML can close on its opening line. A fence needs a separate line.
            in_paragraph = False
            end = None if html.search(content) else html
        else:
            end = _fence_end(content)
            in_paragraph = end is None and bool(content.strip())
            if end is None:
                yield line


def _fence_end(line: str) -> re.Pattern[str] | None:
    """A closing fence uses the opening character at least as many times."""

    marker = re.match(r" {0,3}(`{3,}|~{3,})(.*)", line)
    if not marker:
        return None
    fence = marker[1]
    # Backticks in the info string distinguish inline spans from fence openers.
    if fence[0] == "`" and "`" in marker[2]:
        return None
    return re.compile(rf"^ {{0,3}}{fence[0]}{{{len(fence)},}} *$")


def _html_end(line: str, in_paragraph: bool) -> re.Pattern[str] | None:
    """Inside raw HTML a fence marker is literal until the block ends."""

    if not re.match(r" {0,3}<", line):
        return None
    tag = line.strip()
    if tag.startswith("<!--"):
        return re.compile("-->")
    if tag.startswith("<?"):
        return re.compile(r"\?>")
    if tag.startswith("<![CDATA["):
        return re.compile(r"\]\]>")
    if re.match(r"<![A-Za-z]", tag):
        return re.compile(">")
    if raw := re.match(r"<(pre|script|style|textarea)(?=[ >]|$)", tag, re.I):
        return re.compile(rf"</{raw[1]}>", re.I)
    # Markdown requires complete attributes. Placeholders like <TODO #123> are prose.
    value = r"""(?:[^\s"'=<>`]+|"[^"]*"|'[^']*')"""
    attribute = rf" +[a-zA-Z_:][a-zA-Z0-9_.:-]*(?: *= *{value})?"
    block = re.match(rf"<([a-zA-Z][a-zA-Z0-9-]*)(?:{attribute})* *>", tag)
    if not block:
        return None
    name = block[1].lower()
    # Only block tags can interrupt prose or start a block with text on the same line.
    if (in_paragraph or block.end() < len(tag)) and name not in (
        "address article aside blockquote body caption center colgroup dd details dialog "
        "dir div dl dt fieldset figcaption figure footer form frameset h1 h2 h3 h4 h5 h6 "
        "head header hgroup html iframe legend li main menu menuitem nav noframes ol "
        "optgroup option p search section summary table tbody td tfoot th thead title tr ul"
    ).split():
        return None
    if name in "area base br col embed hr img input link meta param source track wbr".split():
        return None
    return re.compile(rf"^ *$|</{block[1]}>", re.I)


def repository(root: Path) -> str:
    """The name of the checkout this run was started for, wherever its folder is kept."""

    def checkout(row: Row) -> Path:
        need(row["schema_version"] in ("factory-harness/3", "factory-harness/4")
             and row["run_id"] == root.name)
        return Path(text(row["repository"]))

    def source(row: Row) -> str:
        return text(Path(text(row["source"])).name)

    path = _parse("harness.json", _required(root, "harness.json"), checkout)
    if path.parent.name == KEEPER.REPOS:
        # The keeper clones each checkout under the workstream's name, and notes which it was.
        name = f"{KEEPER.CLONES}/{path.name}.json"
        noted = _contents(path.parent.parent, name)
        if noted is not None:
            return _parse(name, noted, source)
    if not path.is_absolute() or not path.name:
        raise Unreported("invalid: harness.json")
    return path.name


def inspect(root: Path) -> Row:
    """What one run's files say, or Unreported naming the first that doesn't."""

    run = root.name
    try:
        uid = root.stat().st_uid
    except OSError:
        raise Unreported("unreadable directory") from None
    try:
        engineer = pwd.getpwuid(uid).pw_name
    except (KeyError, OverflowError):
        engineer = str(uid)

    def event(row: Row, number: int) -> tuple[datetime, int, str, str]:
        # Some rows are only the Factory's own bookkeeping. They have a kind and no class.
        if "class" not in row:
            text(row["kind"])
            return moment(row["ts"]), number, "", ""
        return moment(row["ts"]), number, text(row["class"]), text(row["detail"])

    def stop(row: Row) -> bool:
        need(type(row["stopped"]) is bool)
        return bool(row["stopped"])

    title = _title(_required(root, "TASK.md"))
    events = _rows("events.jsonl", _required(root, "events.jsonl"), event)
    lanes, paths = _lanes(root, run)
    # The stop signal follows the result it stops on, so it is read first.
    stopped: bool | Unreported
    try:
        content = _contents(root, "inbox-wake/stop.json")
        stopped = content is not None and _parse("inbox-wake/stop.json", content, stop)
    except Unreported as error:
        stopped = error
    check = _check(root, run)
    if isinstance(stopped, Unreported):
        raise stopped
    return {
        "engineer": engineer, "title": title,
        "last_event": _said(events, detailed=False),
        # A refused start waits for a person just as a question does.
        "attention": _said([row for row in events if row[2] in ("attention", "refusal")]),
        "lanes": {role: {"commits": commits,
                         "said": _said([row for row in events if row[2] == "lane"
                                        and row[3].partition(":")[0] in slots])}
                  for role, (slots, commits) in lanes.items()},
        "paths": sorted(paths), "stopped": stopped, "check": check}


def _sessions(run: str, seat: str, content: bytes) -> tuple[dict[str, Row], str | None]:
    """Each session's newest report and its questions, and why that may not be everything."""

    sessions: dict[str, Row] = {}
    # The writer may be partway through a UTF-8 character in the last line.
    *lines, rest = content.split(b"\n")
    why = "unfinished" if rest else None
    for number, line in enumerate(lines, 1):
        try:
            row = _object(line.decode("utf-8"))
            session, at = text(row["session_id"]), stamp(moment(row["ts"]))
            event, kind = text(row["event"]), row.get("notification_type")
        except BAD:
            why = "invalid"
            continue
        found = sessions.setdefault(session, {"session": session, "heard_at": at, "asks": []})
        found["heard_at"] = max(found["heard_at"], at, key=datetime.fromisoformat)
        if event == "Notification" and kind in ASKING:
            # The journal is only ever added to, so the line number tells two alike apart for good.
            what = json.dumps([run, seat, session, number, at, kind])
            found["asks"].append({"id": hashlib.sha256(what.encode()).hexdigest(),
                                  "at": at, "type": kind})
    return sessions, why


def seats(root: Path) -> list[Row]:
    """What each seat's sessions reported, from the journals the Factory's own hooks write.

    No message, prompt or path leaves here, and an unreadable journal is named by its seat only.
    """

    journals = {seat: f"{seat}-native-events.jsonl" for seat in ("validator", "orchestrator")}
    for home in _names(root, "tmux-lanes"):
        seat = home.removesuffix("-agent-home")
        if seat != home and SLOT.fullmatch(seat):
            journals[seat] = f"tmux-lanes/{home}/{seat}-native-events.jsonl"
    found = []
    for seat, name in sorted(journals.items()):
        sessions: dict[str, Row] = {}
        try:
            content = _read_bytes(root, name)
            if content is None:
                continue
            sessions, why = _sessions(root.name, seat, content)
        except Unreported as error:
            why = str(error).partition(":")[0]
        found.append({"seat": seat, "why": why, "sessions": list(sessions.values())})
    return found


def scan(folders: list[str]) -> Iterator[Row]:
    """Every run below these folders, each with what it says or why that can't be told."""

    for folder in folders:
        path = Path(os.path.abspath(folder))
        try:
            children = sorted(path.iterdir())
        except OSError:
            yield {"run": str(path), "why": "unreadable directory"}
            continue
        for root in children:
            # Null is what couldn't be told. It never means there is none.
            about: Row = {"run": root.name, "repo": None, "seats": None}
            try:
                if not stat.S_ISDIR(root.lstat().st_mode):
                    continue
                about["seats"] = seats(root)
                about["repo"] = repository(root)
                yield about | inspect(root)
            except Unreported as error:
                yield about | {"why": str(error)}
            except OSError:
                yield about | {"why": "unreadable directory"}


def _fitted(runs: list[Row], room: int) -> list[Row]:
    """Fit runs in the byte budget, keeping named warnings wherever possible."""

    sizes = [len(json.dumps(row)) + 2 for row in runs]
    total = sum(sizes)
    if total <= room:
        return runs

    # Directory errors already contain just the path and reason. Adding a
    # seats field would consume space and hide the original failure.
    candidates = (i for i, row in enumerate(runs) if "seats" in row or "why" not in row)
    for number in sorted(candidates, key=sizes.__getitem__, reverse=True):
        if total <= room:
            break
        named: Row = {key: runs[number][key] for key in ("run", "repo") if key in runs[number]}
        warning = {**named, "seats": None, "why": "too large"}
        size = len(json.dumps(warning)) + 2
        # A name that cannot fit even on its own must go before we
        # sacrifice detail from any other run.
        if size > room and named.get("repo") is not None:
            warning["repo"] = None
            size = len(json.dumps(warning)) + 2
        if size >= sizes[number] and "why" in runs[number]:
            continue
        runs[number] = warning
        total += size - sizes[number]
        sizes[number] = size
    if total <= room:
        return runs

    for saved, i, warning in _repository_savings(runs, sizes):
        runs[i] = warning
        total -= saved
        sizes[i] -= saved
        if total <= room:
            return runs

    # If the remaining rows still exceed the budget, keep those that fit.
    fitted = []
    for row, size in zip(runs, sizes, strict=True):
        if size <= room:
            fitted.append(row)
            room -= size
    return fitted


def _repository_savings(runs: list[Row], sizes: list[int]) -> list[tuple[int, int, Row]]:
    """Rank repository removals by bytes saved, including any change to the original error."""

    savings = []
    for i, row in enumerate(runs):
        if row.get("repo") is None:
            continue
        warning = {"run": row["run"], "repo": None, "seats": None, "why": "too large"}
        saved = sizes[i] - (len(json.dumps(warning)) + 2)
        if saved > 0:
            savings.append((saved, i, warning))
    return sorted(savings, reverse=True)


def message(folders: list[str], now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> Row:
    """One pass. It is dated when reading began, so nothing it says is older than its date."""

    body: Row = {"schema": SCHEMA, "from": {"tool": "factory", "version": __version__},
            "said_at": stamp(now()), "runs": []}
    # _fitted counts the list brackets in its row sizes. Reserve everything
    # outside [] including the fixed-width hex ID and the trailing newline.
    envelope = json.dumps({"id": "0" * 64, **body})
    overhead = len(envelope) - len("[]") + len("\n")
    runs = list(scan(folders))
    body["runs"] = _fitted(runs, LARGEST - overhead)
    omitted = len(runs) - len(body["runs"])
    if omitted:
        print(f"factory report: omitted {omitted} rows to fit the byte limit", file=sys.stderr)
    return {"id": hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest(), **body}


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="factory report", description=__doc__.split("\n")[0])
    parser.add_argument("--runs", required=True, action="append",
                        help="a repository's .factory/runs folder; repeat for more")
    parser.add_argument("--every", type=float, default=EVERY)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args(argv)
    if not 0 < args.every <= LONGEST:  # Not a number fails this too.
        parser.error(f"--every must be more than 0 and at most {LONGEST} seconds")
    pause = threading.Event()
    try:
        while True:
            print(json.dumps(message(args.runs)), flush=True)
            if args.once or pause.wait(args.every):
                return 0
    except KeyboardInterrupt:
        return 0
    except BrokenPipeError:
        # Whoever listened is gone. Leave nothing for the interpreter to flush at exit.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
