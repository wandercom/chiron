"""Saved results must never appear as fresh work when the mirror starts at zero."""

import io
import json
import os
import random
import unittest
from collections.abc import Iterator
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile

from harness.validator_mirror import Transcript, main, mirror


def result(text: str) -> str:
    block = {"type": "tool_result", "content": text}
    return json.dumps({"type": "user", "message": {"content": [block]}}) + "\n"


class TestQuiltBacklog(unittest.TestCase):
    def test_zero_consumes_complete_history_and_keeps_the_inbox_live(self) -> None:
        """A clean startup must neither replay saved rows nor drop the next batch."""
        for saved in ("", result("North suite: Star pass 1")):
            with self.subTest(saved=saved), TemporaryDirectory() as directory:
                self.check_batch(Path(directory), saved)

    def check_batch(self, directory: Path, saved: str) -> None:
        path = directory / "session.jsonl"
        inbox = directory / "queue" / "inbox.jsonl"
        batch = result("South suite: Star pass 1") + result("North suite: Star pass 1")
        path.write_text(saved)
        out = io.StringIO()

        def polls() -> Iterator[int]:
            yield 0
            self.assertEqual(out.getvalue(), "")
            self.assertEqual(path.read_bytes(), saved.encode())
            with path.open("a") as writer:
                writer.write(batch)
            yield 1
            yield 2

        message = "Please retry the skipped sibling in the next pass."
        with TemporaryFile(mode="w+") as stdin:
            stdin.write(f"1\n{message}\n")
            stdin.seek(0)
            mirror(
                Transcript(path),
                inbox,
                stdin=stdin,
                stdout=out,
                poll_seconds=0,
                backlog_rows=0,
                passes=polls(),
            )
        self.assertEqual(
            out.getvalue(),
            f"[mirror] queued for the Validator: {message}\n"
            "result: South suite: Star pass 1\nresult: North suite: Star pass 1\n",
        )
        self.assertEqual(path.read_bytes(), (saved + batch).encode())
        queued = [json.loads(line)["text"] for line in inbox.read_text().splitlines()]
        self.assertEqual(queued, [message])
        self.assertEqual(inbox.stat().st_mode & 0o077, 0)

    def test_limit_counts_saved_rows_including_silent_rows(self) -> None:
        """Counting visible lines would include an older result or lose a sibling."""
        blocks = [{"type": "tool_result", "content": title} for title in ("A", "B", "C")]
        siblings = json.dumps({"type": "user", "message": {"content": blocks}})
        saved = result("older") + siblings + '\n{"type":"summary","summary":"hidden"}\n'
        with TemporaryDirectory() as directory:
            path = Path(directory) / "session.jsonl"
            path.write_text(saved)
            out = io.StringIO()
            mirror(
                Transcript(path),
                path.with_name("inbox"),
                stdin=io.StringIO(),
                stdout=out,
                poll_seconds=0,
                backlog_rows=2,
                passes=(),
            )
            self.assertEqual(out.getvalue(), "result: A\nresult: B\nresult: C\n")
            self.assertEqual(path.read_bytes(), saved.encode())

    def test_zero_still_refuses_a_symlinked_transcript(self) -> None:
        with TemporaryDirectory() as directory:
            real = Path(directory) / "session.jsonl"
            real.write_text(result("saved"))
            link = real.with_name("link")
            link.symlink_to(real)
            args = ["--transcript", str(link), "--inbox", str(real.with_name("inbox"))]
            self.assertEqual(main([*args, "--backlog-rows", "0"]), 64)
            self.assertEqual(real.read_bytes(), result("saved").encode())

    def test_zero_at_startup(self) -> None:
        for count in (1, 4):
            with self.subTest(count=count), TemporaryDirectory() as directory:
                path = Path(directory) / "session.jsonl"
                saved = "".join(result(f"Border Star pass {i} patch") for i in range(1, count + 1))
                path.write_text(saved)
                out = io.StringIO()
                mirror(
                    Transcript(path),
                    path.with_name("inbox"),
                    stdin=io.StringIO(),
                    stdout=out,
                    poll_seconds=0,
                    backlog_rows=0,
                    passes=(),
                )
                self.assertEqual(out.getvalue(), "")
                self.assertEqual(path.read_text(), saved)

    def test_saved_and_live_results(self) -> None:
        """Reject wrong suffixes, premature partial results, omissions and replays."""
        for seed in range(10):
            rng = random.Random(seed)
            for action in range(50):
                limit = rng.choice([0, 1, 2, 40, rng.randint(3, 60)])
                with self.subTest(seed=seed, action=action, limit=limit):
                    self.check_session(rng, limit)

    def check_session(self, rng: random.Random, limit: int) -> None:
        titles = [
            "North suite: Blue Star pass 1 patch",
            "South suite: Blue Star pass 1 patch",
            "North suite: Gold Star pass 1 skipped",
            "North suite: Blue Star pass 2 patch",
            "",
            "x" * 800,
        ]
        saved = [rng.choice(titles) for _ in range(rng.randrange(65))]
        live = rng.sample(titles, len(titles))
        history = "".join(map(result, saved))
        first = result(live[0])
        split = rng.randrange(1, len(first))
        out = io.StringIO()
        expected = saved[max(0, len(saved) - limit) :]

        def check_output() -> None:
            lines = [text if len(text) <= 500 else text[:497] + "..." for text in expected]
            self.assertEqual(out.getvalue(), "".join(f"result: {line}\n" for line in lines))

        def polls() -> Iterator[int]:
            check_output()
            yield 0
            check_output()
            for index, text in enumerate(live):
                with path.open("a") as writer:
                    writer.write(first[split:] if index == 0 else result(text))
                expected.append(text)
                yield index + 1
                check_output()
            yield len(live) + 1

        with TemporaryDirectory() as directory:
            path = Path(directory) / "session.jsonl"
            path.write_text(history + first[:split])
            with open(os.devnull) as stdin:
                mirror(
                    Transcript(path),
                    path.with_name("inbox"),
                    stdin=stdin,
                    stdout=out,
                    poll_seconds=0,
                    backlog_rows=limit,
                    passes=polls(),
                )
            check_output()
            self.assertEqual(path.read_text(), history + "".join(map(result, live)))
