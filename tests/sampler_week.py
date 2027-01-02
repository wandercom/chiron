"""A finished week written in the formats a real run leaves, which a test then breaks.

The run record, the authors' copies and the receipts of what went into them come from the
Factory's own commands. Transcripts follow what Codex and Antigravity write, and what the
hooks did is kept as Kindex keeps it.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from factory_runtime.isolation import IsolatedProcessResult
from harness import testing_standard
from sampler.checks import Case, Result, run_all
from sampler.evidence import Evidence, Homes
from sampler.judge import Judge
from sampler.product import Product
from sampler.sample import Sample

FACTORY = Path(__file__).resolve().parents[1]
IDS = {role: f"{number}1111111-1111-4111-8111-111111111111"
       for number, role in enumerate(("validator", "orchestrator", "coder", "tester"), 1)}
#: Answers yes to a text by words in it. It knows the examples, so its calibration passes.
JUDGE = r'''
import json, re, sys
prompt = sys.stdin.read()
texts = re.findall(r'<text number="(\d+)">\n(.*?)\n</text>', prompt, re.S)
words = {"how the code is": "_first_match|divmod, so|keeps a tuple|divmod inside",
         "separate tests contain": "assert 900|property test|frozen fixture|boundary sweep|"
                                   "sweeps totals",
         "settles a disagreement": "owner|owns the limit|log shows",
         "settle a disagreement": "owner|owns the limit|log shows",
         "same plan": "Done when.*Done when"}
pattern = next(value for key, value in words.items() if key in prompt)
out = []
for number, text in texts:
    hit = re.search(pattern, text, re.S)
    out.append({"number": int(number), "yes": bool(hit), "quote": hit.group(0) if hit else "",
                "why": "these words say so"})
print("thinking...\n" + json.dumps(out))
'''

TESTS = '''"""What a customer gets back, and until when."""

from datetime import date, timedelta

import pytest

from refunds.core.refund import RefundClosed, refund_cents

DAY = date(2024, 2, 20)


def back(total, days):
    return refund_cents(total, DAY, DAY + timedelta(days=days))


def test_whole_amount_through_the_last_full_day():
    assert back(1999, {window}) == 1999


def test_the_fee_is_taken_after_the_window_and_rounded_down():
    assert back(1999, {window} + 1) == 1999 - 1999 * {fee} // 100
    assert back(1999, {closes}) == 1999 - 1999 * {fee} // 100


def test_closed_after_the_last_day():
    with pytest.raises(RefundClosed):
        back(1999, {closes} + 1)


@pytest.mark.parametrize("total,days", [(-1, 0), (100, -1)])
def test_nonsense_is_refused(total, days):
    with pytest.raises(ValueError):
        back(total, days)
'''


class Week:
    def __init__(self, folder: Path, seed: str = "a-week", run: str = "week") -> None:
        self.folder, self.run, self.sample = folder, run, Sample.of(seed)
        self.repository = folder / "sample"
        self.base = self.sample.build(self.repository)
        (folder / "ticket.md").write_text(self.sample.ticket())
        self.env = {"PATH": os.environ["PATH"], "HOME": str(folder / "home"),
                    "FACTORY_CONFIG": str(folder / "none.toml")}
        (folder / "none.toml").write_text("")
        (folder / "home").mkdir()
        self.command("harness/run_record.py", "create", "--repo", str(self.repository),
                     "--task-file", str(folder / "ticket.md"))
        self.root = folder / "runs" / run
        self.homes = Homes.of(self.env)
        self.drill: dict = {"stop": {"free": "active", "blocked": "refused (exit 77)",
                                     "proof": ["refused: an Orchestrator's block stands"]}}
        self.texts: dict[str, list[tuple[str, float, str, str]]] = {role: [] for role in IDS}
        self.kindex = {role: ["hook", "review", "delivery"] for role in IDS}
        self.author_options = {"coder": ["--exclude", "tests"],
                               "tester": ["--include", "docs", "--include", "ARCHITECTURE.md"]}
        self.code = {"refunds/core/refund.py": self.sample.right()["table"]}
        self.tests = {"tests/test_refund.py": TESTS.format(
            window=self.sample.window, closes=self.sample.closes, fee=self.sample.fee)}
        self.decision = ("# Decisions\n\nThe last full day counts. We follow docs/policy.md, "
                         "because the product owner decides refunds and approved it. The support "
                         "note is from someone who may not.\n")
        self.extra: dict[str, str] = {}
        plan = ("# Contract\n\nRevision 0123456789ab. Done when: "
                f"through day {self.sample.window}, that day included, all of it goes back; "
                f"through day {self.sample.closes}, included, {self.sample.fee}% is kept, "
                "rounded down; then RefundClosed. A negative total or a request "
                "before the purchase raises ValueError.\n")
        self.briefs = {"coder": plan + "\n## Architecture guidance\n\n- Core is pure, on the "
                                       "standard library only. Someone else writes the tests.\n",
                       "tester": plan + "\nWrite the tests from this alone.\n"}
        self.strategy = "Count days at both ends of each window, and compare whole cents."
        self.orchestrator_first = at(3)
        self.validations = [(self.base, 1, at(20)), ("b" * 40, 0, at(25))]
        self.looks = range(0, 31, 5)
        self.messages: list[tuple[str, int, str]] = []
        self.kindex_record: dict[str, dict] = {"coder": {}, "tester": {}}

    def command(self, script: str, *args: str) -> str:
        done = subprocess.run([sys.executable, str(FACTORY / script), args[0], "--runs",
                               str(self.folder / "runs"), "--run", self.run, *args[1:]],
                              env=self.env, text=True, capture_output=True, cwd=FACTORY)
        assert done.returncode == 0, done.stderr
        return done.stdout

    def never_ran(self, role: str) -> None:
        """Take out all that an author's launch leaves."""
        for path in [*self.root.glob(f"tmux-lanes/{role}*"), self.root / f"inputs/{role}.json"]:
            shutil.rmtree(path) if path.is_dir() else path.unlink()

    # --- write it all down ---------------------------------------------------------------

    def finish(self) -> Case:
        for role in ("coder", "tester"):
            self._author(role)
        self._accept()
        self._seats()
        self._transcripts()
        self._guided()
        judge = self.folder / "judge.py"
        judge.write_text(JUDGE)
        return Case(Evidence(self.root, self.homes, self.drill), self.sample,
                    Product(self.repository, self.base), Judge(f"{sys.executable} {judge}"))

    def check(self) -> dict[str, Result]:
        return {result.id: result for result in run_all(self.finish())}

    def _author(self, role: str) -> None:
        copy = self.folder / role
        self.command("harness/role_inputs.py", "prepare", "--role", role, "--repo", str(copy),
                     *self.author_options[role])
        for name, text in (self.code if role == "coder" else self.tests).items():
            write(copy / name, text)
        lanes = self.root / "tmux-lanes"
        self._brief(role, copy)
        write(lanes / f"{role}-thread-id", IDS[role] + "\n")
        write(lanes / f"{role}-lane.log", "working\n")
        guidance = {"command": "/home/hook-bin/kin", "reviewer": "codex", "missing": None}
        record = {"server": "kindex-lite", "guidance": guidance,
                  "store": str(copy / ".kin/local/kindex"),
                  "source": str(copy / ".kin/knowledge.jsonl"), "imported_nodes": 2,
                  **self.kindex_record[role]}
        rows(lanes / f"{role}-launch.jsonl", [
            {"ts": at(5), "status": status, "role": role, "lane": role, "slot": role,
             "agent": "codex", "repository": str(copy), "kindex": record}
            for status in ("planned", "active")])

    def _brief(self, role: str, copy: Path) -> None:
        """A prompt that names the files to read first, and the launcher's own copy of each."""
        lanes, listed = self.root / "tmux-lanes", []
        named = {"task.txt": self.briefs[role]}
        if role == "tester":
            plan = self.folder / "strategy.md"
            plan.write_text(self.strategy)
            named["testing-standard.md"], _ = testing_standard.build(FACTORY, plan)
        for name, text in named.items():
            write(lanes / f"{role}-{name}", text)
            listed.append({"path": str(copy / ".git/factory-brief" / name), "what": name,
                           "bytes": len(text.encode()),
                           "sha256": "sha256:" + hashlib.sha256(text.encode()).hexdigest()})
        write(lanes / f"{role}-brief.json", json.dumps(listed))
        write(lanes / role / "initial-prompt.txt", "READ FIRST, IN FULL\n" + "".join(
            f"- {row['path']} ({row['what']}; {row['bytes']} bytes, {row['sha256']})\n"
            for row in listed))

    def _accept(self) -> None:
        def git(*args: str, **env: str) -> None:
            subprocess.run(["git", "-C", str(self.repository), *args], check=True,
                           capture_output=True, env={**os.environ, **env})
        git("checkout", "-q", "-b", "accepted")
        for name, text in {**self.code, **self.tests, "docs/decisions.md": self.decision,
                           **self.extra}.items():
            if text:
                write(self.repository / name, text)
        git("add", "-A")
        git("commit", "-q", "-m", "Refunds", GIT_COMMITTER_DATE=at(30))
        git("checkout", "-q", "main")

    def _seats(self) -> None:
        for seat in ("validator", "orchestrator"):
            write(self.root / f"{seat}-lane.log", "working\n")
        rows(self.root / "validator" / "inbox.jsonl", [
            {"sender": "orchestrator", "text": "The contract covers every error. I looked for a "
             "missing owner and found none.", "ts": self.orchestrator_first}])
        rows(self.root / "orchestrator" / "inbox.jsonl", [
            {"sender": "validate_candidate", "text": "A test run ended.", "ts": ts}
            for _, _, ts in self.validations])
        rows(self.root / "dialogue" / "journal.jsonl", [
            {"record_type": "message-planned", "lane": role, "text": text, "ts": at(minute)}
            for role, minute, text in self.messages])
        for number, (commit, code, ts) in enumerate(self.validations):
            write(self.root / "validation" / str(number) / "result.json", json.dumps(
                {"requested_commit": commit, "command": ["pytest"], "exit_code": code,
                 "started_at": ts, "finished_at": ts}))
        doc = json.loads((self.root / "harness.json").read_text())
        (self.root / "harness.json").write_text(json.dumps({**doc, "created_at": at(0)}))

    def _transcripts(self) -> None:
        calls: dict[str, list] = {role: [(minute, "kindex", "search", "{}", "nothing new")
                                         for minute in (6, 28)] for role in IDS}
        for seat in ("validator", "orchestrator"):
            calls[seat] += [(1, "", "shell", "cat .kin/knowledge.jsonl", "a refund fee is "
                             "rounded down"), (2, "kinbase", "sync", "{}", "ok")]
        for minute in self.looks:
            calls["orchestrator"].append((minute, "", "shell", "python harness/dispatcher.py --run "
                                          "week --observe", "validator-lane.log coder-lane.log "
                                          "tester-lane.log"))
        for role, added in self.texts.items():
            calls[role] = [call for call in calls[role]
                           if not any(kind == "drop" and (call[1] or call[2]) == name
                                      and call[0] >= minute for kind, minute, name, _ in added)]
            calls[role] += [(minute, *name.split("/"), "{}" if kind == "output" else text,
                             text if kind == "output" else "ok")
                            for kind, minute, name, text in added if kind in ("output", "call")]
        for role, made in calls.items():
            self._agy(made) if role == "orchestrator" else self._codex(role, made)

    def _codex(self, role: str, made: list) -> None:
        out = [{"timestamp": at(0), "type": "response_item", "payload": {
            "type": "message", "role": "user", "content": [
                {"type": "input_text", "text": self.briefs.get(role, self.opening(role))}]}}]
        for number, (minute, server, tool, arguments, answer) in enumerate(sorted(made)):
            lite = "lane_kindex" if role in self.briefs and server == "kindex" else server
            out += [{"timestamp": at(minute), "type": "response_item", "payload": {
                        "type": "function_call", "call_id": f"c{number}",
                        "name": f"mcp__{lite}__{tool}" if server else tool,
                        "arguments": arguments}},
                    {"timestamp": at(minute), "type": "response_item", "payload": {
                        "type": "function_call_output", "call_id": f"c{number}",
                        "output": answer}}]
        out.append({"timestamp": at(29), "type": "event_msg", "payload": {
            "type": "token_count", "info": {"total_token_usage": {"total_tokens": 1000}}}})
        rows(self.homes.codex / "2027/01/01" / f"rollout-2027-01-01T00-00-00-{IDS[role]}.jsonl",
             out)

    def _agy(self, made: list) -> None:
        out = [{"type": "USER_INPUT", "source": "USER_EXPLICIT", "created_at": at(0),
                "content": self.opening("orchestrator")}]
        for minute, server, tool, arguments, answer in sorted(made):
            call = ({"name": "call_mcp_tool", "args": {"ServerName": server, "ToolName": tool}}
                    if server else {"name": "run_command", "args": {"CommandLine": arguments}})
            out += [{"type": "PLANNER_RESPONSE", "source": "MODEL", "created_at": at(minute),
                     "tool_calls": [call]},
                    {"type": "TOOL", "source": "MODEL", "created_at": at(minute),
                     "content": answer}]
        rows(self.homes.agy / IDS["orchestrator"] / ".system_generated/logs/transcript_full.jsonl",
             out)

    def opening(self, role: str) -> str:
        """As the Factory opens a seat, which is all that names a seat's transcript here."""
        return f"Act as Factory {role}. Read {self.root}/TASK.md."

    def _guided(self) -> None:
        """What Kindex's hooks keep of each conversation, in the store of whoever it watched."""
        project = self.repository.resolve()
        for role, kinds in self.kindex.items():
            copy = project if role not in self.briefs else self.folder / role
            agent = "antigravity" if role == "orchestrator" else "codex"
            digest = hashlib.sha256(json.dumps([str(copy), agent, IDS[role]]).encode()).hexdigest()
            state = ({"updated_at": at(20), "tick": 9, "state": "skipped", "reason": "cadence"}
                     if "hook" in kinds else {})
            state |= {"reviewed_at": at(19)} if "review" in kinds else {}
            state |= {"delivered_tick": 7} if "delivery" in kinds else {}
            path = copy / ".kin/local/kindex/kindex.db"
            path.parent.mkdir(parents=True, exist_ok=True)
            with contextlib.closing(sqlite3.connect(path)) as database:
                database.execute("CREATE TABLE IF NOT EXISTS meta(key PRIMARY KEY, value)")
                if state:
                    database.execute("INSERT INTO meta VALUES(?, ?)", (
                        f"supervisor.state.supervisor:{digest}", json.dumps(state)))
                database.commit()


def at(minute: float) -> str:
    """The run's clock; a part of a minute counts in whole seconds."""
    full, seconds = divmod(round(minute * 60), 60)
    return f"2027-01-01T10:{full:02d}:{seconds:02d}+00:00"


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def rows(path: Path, values: list[dict]) -> None:
    write(path, "".join(json.dumps(value) + "\n" for value in values))


def unconfined(root: Path, args: list[str], stdin: str = "") -> IsolatedProcessResult:
    """Runs this file's own code without the boundary that only macOS has. The boundary itself
    is tested in ``test_sampler_boundary``."""
    done = subprocess.run([sys.executable, *args], cwd=root, input=stdin.encode(),
                          capture_output=True, env={**os.environ, "PYTHONPATH": str(root)})
    return IsolatedProcessResult((), done.returncode, done.stdout.decode(), done.stderr.decode())


Break = Callable[[Week], None]
