"""A stand-in ``tmux`` program for tests that read panes from outside the product.

It only sets conditions: which windows a listing shows, what each pane shows, which process
runs in it, and which reads fail. It answers by tmux's own command line, for any format and in
any order, so that a test does not depend on how the product asks. What it was asked is kept:
a key typed into a pane, or a request it can not answer truthfully, fails the test.
"""
from __future__ import annotations

import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

SOCKET = "fixture"

PROGRAM = r'''
import getopt, json, pathlib, re, sys

HERE = pathlib.Path(__file__).parent
OPTIONS = {"list-panes": "asF:t:", "list-windows": "aF:t:", "capture-pane": "aeJNpqTt:S:E:",
           "display-message": "pt:F:"}
SHORT = {"lsp": "list-panes", "lsw": "list-windows", "capturep": "capture-pane",
         "display": "display-message"}
TYPING = {"send-keys", "send", "send-prefix", "paste-buffer", "pasteb"}
world = json.loads((HERE / "world.json").read_text())
panes = world["panes"]


def note(kind, args):
    with (HERE / "calls.jsonl").open("a") as log:
        log.write(json.dumps([kind, args]) + "\n")


def fail(words):
    sys.stderr.write(words + "\n")
    raise SystemExit(1)


def unexpected(args):
    note("unexpected", args)
    fail("the stand-in does not answer: " + " ".join(args))


def fill(form, pane):
    known = {"session_id": "$1", "session_name": "run", "window_id": pane["window_id"],
             "window_name": pane["window"], "pane_id": pane["pane_id"],
             "pane_pid": str(pane["pid"]), "pane_width": str(pane["width"]),
             "pane_height": "24", "pane_dead": "0"}
    if any(name not in known for name in re.findall(r"#\{([^}]*)\}", form)):
        unexpected([form])
    return re.sub(r"#\{(\w+)\}", lambda found: known[found[1]], form)


def find(target):
    for pane in panes:
        window = {pane["window_id"], pane["window"], "=" + pane["window"]}
        names = window | {f"{s}:{w}" for s in ("run", "=run", "$1") for w in window}
        if target == pane["pane_id"] or target in names | {name + ".0" for name in names}:
            return pane
    fail("can't find pane: " + target)


def run(args):
    name = SHORT.get(args[0], args[0])
    if name in TYPING:
        return note("typed", args)
    if name not in OPTIONS:
        unexpected(args)
    try:
        pairs, rest = getopt.getopt(args[1:], OPTIONS[name])
    except getopt.GetoptError:
        unexpected(args)
    given = dict(pairs)
    note(name, args)
    if name in {"list-panes", "list-windows"}:
        if world["listing_fails"]:
            fail("server exited unexpectedly")
        if "-F" not in given or not ({"-a", "-s"} & set(given) or name == "list-windows"):
            unexpected(args)
        for pane in panes:
            print(fill(given["-F"], pane))
        return
    if "-p" not in given or "-t" not in given:
        unexpected(args)
    pane = find(given["-t"])
    if name == "display-message":
        print(fill(given.get("-F") or " ".join(rest), pane))
    elif pane["unreadable"]:
        fail("can't find pane: " + given["-t"])
    else:
        sys.stdout.write(pane["text"])


args = sys.argv[1:]
if args[:1] == ["-u"]:
    args = args[1:]
if args[:2] != ["-L", world["socket"]]:
    unexpected(args)
command = []
for word in [*args[2:], ";"]:
    if word != ";":
        command.append(word)
    elif command:
        run(command)
        command = []
'''


@dataclass
class Pane:
    """One window's pane. tmux gives a new pane a new id; a restart in place keeps the id."""

    window: str
    window_id: str
    pane_id: str
    pid: int
    text: str = ""
    width: int = 80
    unreadable: bool = False


class FakeTmux:
    """Writes the program and the windows it shows. ``folder`` goes first on PATH."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        folder.mkdir(parents=True)
        (folder / "tmux.py").write_text(PROGRAM, encoding="utf-8")
        launcher = folder / "tmux"
        launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" -I -S "{folder}/tmux.py" "$@"\n',
                            encoding="utf-8")
        launcher.chmod(0o755)
        self.windows: dict[str, Pane] = {}
        self.listing_fails = False
        self._made = 0

    def _next(self) -> int:
        self._made += 1
        return self._made

    def show(self, window: str, text: str) -> None:
        """What the window's pane shows from now on; an absent window is opened."""
        if window not in self.windows:
            n = self._next()
            self.windows[window] = Pane(window, f"@{n}", f"%{n}", 5000 + n)
        self.windows[window].text = text

    def drop(self, window: str) -> Pane:
        return self.windows.pop(window)

    def replace_pane(self, window: str) -> None:
        """Another pane, with its own process, takes the window's place."""
        n = self._next()
        self.windows[window].pane_id, self.windows[window].pid = f"%{n}", 5000 + n

    def restart_process(self, window: str) -> None:
        """The pane's process is restarted in place, as ``respawn-pane`` does."""
        self.windows[window].pid = 5000 + self._next()

    def write(self) -> None:
        (self.folder / "world.json").write_text(json.dumps({
            "socket": SOCKET, "listing_fails": self.listing_fails,
            "panes": [asdict(pane) for pane in self.windows.values()]}), encoding="utf-8")

    def calls(self, *kinds: str) -> list[list[str]]:
        log = self.folder / "calls.jsonl"
        rows = [json.loads(row) for row in log.read_text().splitlines()] if log.exists() else []
        return [args for kind, args in rows if kind in kinds]
