"""A GitHub and a set of scripted seats for tests that need the real run driver.

Invariant: nothing here decides an outcome. It stands in for what the tests may not touch:

* ``gh`` is a real executable on PATH, answering from one JSON file as GitHub would;
* ``tmux`` answers that no server is running, because no seat is ever a terminal;
* the Validator is a real ``sleep`` process under a real run record, and does nothing by
  itself. A test acts for it through the harness's own commands.

Real: the keeper, its work file, ``FactoryDriver``, the run record and its ``pr`` command,
process identity and teardown, and git. The repository "on GitHub" is a bare one in the test's
own folder, which holds only what was pushed to it.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

from harness import (
    keeper_driver,
    lane_dialogue,
    lane_watchdog,
    persistent_lane,
    run_record,
)
from harness.keeper import FactoryDriver, Keeper, StartBlocked
from tests.keeper_support import REPO_ROOT, World, git

GITHUB_REPO = "fixture-owner/product"

GH = """#!%(python)s
import json, os, pathlib, signal, sys

path = pathlib.Path(%(state)r)
state = json.loads(path.read_text())
argv = sys.argv[1:]
options = dict(a[2:].split("=", 1) for a in argv if a.startswith("--") and "=" in a)
for flag, value in zip(argv, argv[1:]):
    if flag.startswith("--") and "=" not in flag:
        options.setdefault(flag[2:], value)
state["calls"].append(argv)
path.write_text(json.dumps(state))
if state["down"]:
    sys.exit("error connecting to api.github.com")
action = argv[1]


def shown(pr):
    owner, _, branch = pr["head"].rpartition(":")
    row = dict(url=pr["url"], body=pr["body"], isDraft=pr["draft"], state=pr["state"],
               headRefName=branch, headRefOid=state["branches"][pr["head"]],
               headRepositoryOwner=dict(login=owner or "fixture-owner"),
               isCrossRepository=bool(owner),
               mergeStateStatus="CLEAN" if pr["checks"] == "SUCCESS" else "BLOCKED")
    return {name: row[name] for name in options["json"].split(",")}


if action == "create":
    if any(pr["head"] == options["head"] and pr["state"] == "OPEN" for pr in state["prs"]):
        sys.exit("a pull request for that branch already exists")
    number = len(state["prs"]) + 1
    pr = dict(url=f"https://github.com/%(repo)s/pull/{number}", head=options["head"],
              body=pathlib.Path(options["body-file"]).read_text(),
              draft="--draft" in argv, state="OPEN", checks="PENDING")
    state["prs"].append(pr)
    path.write_text(json.dumps(state))
    if state["crash_after_create"]:
        os.kill(os.getppid(), signal.SIGKILL)
    print(pr["url"])
elif action == "list":
    print(json.dumps([shown(pr) for pr in state["prs"]
                      if pr["head"].rpartition(":")[2] == options["head"]]))
else:
    pr = next(pr for pr in state["prs"] if pr["url"] == argv[2])
    if argv[2] in state["unanswered"]:
        sys.exit("error connecting to api.github.com")
    if action == "view":
        print(json.dumps(shown(pr)))
    elif action == "checks":
        print(json.dumps([dict(name="ci", workflow="gate", state=pr["checks"])]))
"""


class GitHub:
    """The one JSON file behind the ``gh`` double, read and changed by a test."""

    def __init__(self, folder: Path) -> None:
        self.path = folder / "github.json"
        folder.mkdir()
        self._save(dict(prs=[], branches={}, calls=[], down=False, crash_after_create=False,
                        unanswered=[]))
        for name, text in (
            ("gh", GH % dict(python=sys.executable, state=str(self.path), repo=GITHUB_REPO)),
            ("tmux", "#!/bin/sh\necho 'no server running' >&2\nexit 1\n"),
        ):
            (folder / name).write_text(text)
            (folder / name).chmod(0o755)

    def _save(self, state: dict[str, Any]) -> None:
        self.path.write_text(json.dumps(state))

    def read(self) -> dict[str, Any]:
        return json.loads(self.path.read_text())

    def set(self, **values: Any) -> None:
        self._save({**self.read(), **values})

    def change(self, number: int, **values: Any) -> None:
        """Somebody acts on a pull request at GitHub."""
        state = self.read()
        state["prs"][number - 1].update(values)
        self._save(state)

    def push(self, branch: str, commit: str) -> None:
        self.set(branches={**self.read()["branches"], branch: commit})

    def open(self, branch: str, commit: str, body: str, **values: Any) -> str:
        """A pull request that reached GitHub some other way than through this keeper."""
        self.push(branch, commit)
        state = self.read()
        url = f"https://github.com/{GITHUB_REPO}/pull/{len(state['prs']) + 1}"
        state["prs"].append({**dict(url=url, head=branch, body=body, draft=True, state="OPEN",
                                    checks="PENDING"), **values})
        self._save(state)
        return url

    @property
    def prs(self) -> list[dict[str, Any]]:
        return self.read()["prs"]


class RealRuns(World):
    """A keeper home whose runs are real run records, with scripted seats and GitHub."""

    def __init__(self, root: Path, monkeypatch: Any) -> None:
        super().__init__(root)
        address = f"https://github.com/{GITHUB_REPO}.git"
        git(self.repo, "remote", "set-url", "origin", address)
        # The operator's own Git configuration is what leads to the repository on GitHub.
        config = root / "operator-gitconfig"
        config.write_text(f'[include]\n\tpath = {os.environ.get("GIT_CONFIG_GLOBAL", "")}\n'
                          f'[url "{self.remote}"]\n\tinsteadOf = {address}\n')
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
        self.github = GitHub(root / "github")
        monkeypatch.setenv("PATH", str(root / "github") + os.pathsep + os.environ["PATH"])
        monkeypatch.setattr(keeper_driver, "_require_validator", lambda: None)
        monkeypatch.setattr(keeper_driver, "_start", self._seats)
        self.launches: list[str] = []
        self.signed_out = False
        self.validators: list[subprocess.Popen[bytes]] = []
        self.sessions: list[subprocess.Popen[bytes]] = []

    def keeper(self, **settings: Any) -> Keeper:
        settings.setdefault("allow_temporary_home", True)
        return Keeper(self.home, settings.pop("source", None) or self.source(),
                      FactoryDriver(self.home), worker=self.worker, clock=self.clock,
                      disk_free=lambda _path: self.free_bytes, **settings)

    def _seats(self, runs: Path, name: str) -> None:
        """What a start leaves behind: a live Validator bound to the run, which has explained."""
        from harness import run_lifecycle

        if self.signed_out:
            raise StartBlocked("sign-in")
        self.launches.append(name)
        root = runs / name
        run_lifecycle.reopen_incomplete(root)
        process = subprocess.Popen(["sleep", "600"])
        self.validators.append(process)
        table = lane_watchdog.process_snapshot()
        assert table
        (root / "validator-process.json").write_text(json.dumps({
            "schema": "factory-worker-process/1", "slot": "validator",
            "worker": {"pid": process.pid, "started": table[process.pid]["started"]},
        }))
        with (root / keeper_driver.defaults.VALIDATOR_EVENTS).open("a") as events:
            events.write('{"event": "Stop"}\n')

    def reports(self, name: str, phase: str, *, background: int = 0) -> None:
        """What the Validator's session last said of itself, such as that its turn is over.

        Its wrapper and its program are real processes, because a report counts only from those."""
        root = self.root_of(name)
        if not (root / "validator-persistent.json").exists():
            self.crash()
            wrapper = subprocess.Popen(["sh", "-c", "sleep 600 & echo $!; wait"],
                                       stdout=subprocess.PIPE, start_new_session=True)
            assert wrapper.stdout
            worker = int(wrapper.stdout.readline())
            self.sessions.append(wrapper)
            table = lane_watchdog.process_snapshot()
            assert table
            seat = {key: {"pid": pid, "started": table[pid]["started"]}
                    for key, pid in (("worker", worker), ("wrapper", wrapper.pid))}
            (root / "validator-process.json").write_text(json.dumps({
                "schema": "factory-worker-process/1", "slot": "validator", "status": "running",
                **seat}))
        else:
            seat = json.loads((root / "validator-persistent.json").read_text())
        (root / "validator-persistent.json").write_text(json.dumps({
            **seat, "schema": persistent_lane.SCHEMA, "root": str(root.resolve()),
            "slot": "validator", "phase": phase, "background": background}))

    def ends_turn(self, name: str) -> None:
        """The Validator's turn ends with nothing of its own left running."""
        with (self.root_of(name) / keeper_driver.defaults.VALIDATOR_EVENTS).open("a") as events:
            events.write('{"event": "Stop"}\n')
        self.reports(name, "stop-reported")

    def crash(self) -> None:
        """Every process of the run is gone at once, as after a power cut."""
        for process in self.validators:
            process.kill()
            process.wait()
        while self.sessions:
            session = self.sessions.pop()
            if session.poll() is None:
                os.killpg(session.pid, signal.SIGKILL)
            session.communicate()

    def root_of(self, name: str) -> Path:
        return self.home / "runs" / name

    def close(self, name: str) -> None:
        """The Validator closes its run on purpose, and its process ends."""
        (self.root_of(name) / "inbox-wake").mkdir(exist_ok=True)
        (self.root_of(name) / "inbox-wake" / "stop.json").write_text('{"stopped": true}')
        self.crash()

    def build(self, name: str, *, trailers: bool = True) -> str:
        """The authors commit their work with the run's own trailers, and push it."""
        _, doc = run_record.load(self.home / "runs", name)
        clone = self.home / "repos" / name
        (clone / "app.py").write_text("print('built')\n")
        message = "Build it"
        if trailers:
            message += "\n\n" + run_record.builder_attribution(doc)["commit_trailers"]
        git(clone, "commit", "--quiet", "-am", message)
        commit = git(clone, "rev-parse", "HEAD")
        self.github.push(f"keeper/{name}", commit)
        return commit

    def ask(self, name: str, text: str) -> None:
        """A question that stays open in the run's own dialogue until it is answered."""
        self.question, _ = lane_dialogue.record_question(self.root_of(name), "coder", text)

    def answer(self, name: str) -> None:
        root = self.root_of(name)
        answer = lane_dialogue.plan_message(
            root, sender="validator", lane="coder", message_kind="spec-answer", text="Yes.",
            basis="the owner", authority="human-answer",
            question_id=self.question["question_id"])
        lane_dialogue.record_delivery(
            root, message_id=answer["message_id"], transport="resume",
            thread_id="12345678-1234-4234-8234-123456789abc")

    def inbox(self, name: str) -> list[str]:
        """What the keeper told the Validator, oldest first."""
        rows = (self.root_of(name) / "validator" / "inbox.jsonl").read_text().splitlines()
        return [json.loads(row)["text"] for row in rows]

    def body(self, name: str) -> str:
        _, doc = run_record.load(self.home / "runs", name)
        return f"{run_record.builder_attribution(doc)['pr_line']}\nFactoryRun: {name}\n"

    def publish(self, name: str, commit: str, *extra: str) -> subprocess.CompletedProcess[str]:
        """The Validator opens its draft with the harness's own command, in its own process."""
        body = self.root / "body.md"
        body.write_text("What changed\n\n" + self.body(name))
        return subprocess.run(
            [sys.executable, str(REPO_ROOT / "harness" / "run_record.py"), "pr",
             "--runs", str(self.home / "runs"), "--run", name,
             "--repo", str(self.home / "repos" / name), "--commit", commit,
             "--operation", "create", "--draft", "--title", "Build it", "--base", "main",
             "--head", f"keeper/{name}", "--github-repo", GITHUB_REPO,
             "--body-file", str(body), *extra],
            capture_output=True, text=True, timeout=60,
        )
