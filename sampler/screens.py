"""What every window of the run shows while it runs, kept, and why nothing moves when it doesn't.

An agent waiting at its own program's question (may I trust this folder, may I run this) or at
its plan's limit writes nothing to any log, so a run can sit for hours and leave no reason.
This keeps each window's screen whenever it changes, and says when the run stands still and at
what. It only reads: no key is pressed and no question is answered.
"""

from __future__ import annotations

import datetime as dt
import importlib
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from sampler.evidence import SEATS, read_object
from sampler.redact import clean

seat_attention = importlib.import_module("harness.seat_attention")

#: Nobody answers a question here, and no step of the sample is silent for this long.
STILL_SECONDS = 1800
ROWS = 200
WORDS = {
    "permission_prompt": "a question whether it may do something",
    "folder_trust": "a question whether to trust its folder",
    "hook_trust": "a question whether to trust its hooks",
    "bypass_permissions": "a warning about working without permission questions",
    "host_panel": "a panel of its own program",
    "open_question": "a question of its own",
    "usage_limit": "its plan's usage limit",
}


@dataclass
class Window:
    text: str
    since: float  # when its screen last changed
    asks: list[str] = field(default_factory=list)  # the rows of the question it stands at
    kinds: list[str] = field(default_factory=list)
    asked: float = 0.0  # when it came to that question
    own: list[str] = field(default_factory=list)
    own_since: float = 0.0


@dataclass
class Screens:
    root: Path
    folder: Path
    windows: dict[str, Window] = field(default_factory=dict)
    validator_view: tuple[str, str, str] | None = None
    view_since: float = 0.0

    def look(self, now: float) -> None:
        view = None
        for name, (pane, pid, text) in _capture(self.root).items():
            self.seen(name, text, now)
            if name == "validator" and self.windows[name].text:
                view = (pane, pid, self.windows[name].text)
        # Retained windows inform still(), but a gap breaks the evidence for acceptance.
        if view != self.validator_view:
            self.validator_view = view
            self.view_since = now

    def seen(self, name: str, text: str, now: float) -> None:
        text = "\n".join(line.rstrip() for line in text.splitlines()).strip("\n")
        shown: dict[str, list[str]] = seat_attention.dialog_rows(text)
        # A prompt appearing over a standing question must reset neither timer.
        kinds = list(shown)
        own = shown.pop("open_question", [])
        rows = [row for found in shown.values() for row in found]
        before = self.windows.get(name)
        if before is None or before.text != text:
            self.folder.mkdir(exist_ok=True)
            stamp = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
            with (self.folder / f"{name.replace('/', '_')}.txt").open("a") as out:
                out.write(f"===== {stamp}\n{clean(text)}\n")
        same = before is not None and before.text == text
        standing = before is not None and bool(rows) and before.asks == rows
        self.windows[name] = Window(
            text, before.since if before and same else now, rows, kinds,
            before.asked if before and standing else now, own,
            before.own_since if before and own and before.own == own else now)

    def validator_quiet(self, now: float, seconds: float) -> bool:
        """A retained screen alone cannot show that the Validator has finished."""
        return (self.validator_view is not None and not self.windows["validator"].kinds
                and now - self.view_since >= seconds)

    def waiting(self) -> str:
        """Which coordinator stands at a question or a limit, in words, or nothing."""
        return " and ".join(
            f"the {name} waited at {' and '.join(WORDS.get(kind, kind) for kind in window.kinds)}"
            for name, window in self.windows.items() if name in SEATS and window.kinds)

    def still(self, now: float) -> bool:
        """Whether nothing that carries the work has moved, or a coordinator stands at a question.

        The Orchestrator only watches: its own loop keeps its screen moving while nobody works.
        The Validator can go on without it once it has launched an author."""
        under_way = any(self.root.glob("tmux-lanes/*-launch.jsonl"))
        for name in SEATS[:1] if under_way else SEATS:
            window = self.windows.get(name)
            if window and ((window.asks and now - window.asked >= STILL_SECONDS)
                           or (window.own and now - window.own_since >= STILL_SECONDS)):
                return True
        working = [window for name, window in self.windows.items() if name != "orchestrator"]
        return bool(working) and all(now - window.since >= STILL_SECONDS for window in working)


def capture(root: Path) -> dict[str, str]:
    """Each window of this run's own tmux server by name, and the text it shows."""
    return {name: text for name, (_, _, text) in _capture(root).items()}


def _capture(root: Path) -> dict[str, tuple[str, str, str]]:
    """Keep pane and process identity together so a restart breaks the quiet interval."""
    doc = read_object(root / "harness.json")
    socket = str(doc.get("tmux_socket") or "")
    if not socket:
        return {}
    environment = {**os.environ, **({"TMUX_TMPDIR": str(doc["tmux_tmpdir"])}
                                    if doc.get("tmux_tmpdir") else {})}

    def tmux(*args: str) -> str:
        try:
            done = subprocess.run(["tmux", "-L", socket, *args], env=environment, text=True,
                                  capture_output=True, stdin=subprocess.DEVNULL, check=False)
        except (OSError, UnicodeDecodeError):
            return ""
        return done.stdout if done.returncode == 0 else ""

    found = {}
    columns = "#{pane_id} #{pane_pid} #{window_name}"
    for line in tmux("list-panes", "-a", "-F", columns).splitlines():
        pane, _, rest = line.partition(" ")
        pid, _, name = rest.partition(" ")
        if pane and pid and name:
            text = tmux("capture-pane", "-pJ", "-t", pane, "-S", f"-{ROWS}")
            found[name] = (pane, pid, text)
    return found
