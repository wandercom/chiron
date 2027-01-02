"""The account that builds, for ``test_commit_validator_accounts``. It holds no test of its own.

Run as that account, with a folder, the files its repository starts from and the ledger's
settings. It keeps one real keeper home there and does what a line on its standard input says,
answering each with one line of JSON. The keeper, its driver, the run record and git are real.
``gh``, the seats and the clock are the doubles of ``keeper_github``."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from harness import keeper_settings, keeper_synedrion  # noqa: E402
from tests.fixture_environment import (  # noqa: E402
    establish_fixture_environment,
    fixture_environment,
)
from tests.keeper_github import RealRuns  # noqa: E402
from tests.keeper_support import git  # noqa: E402


class Builder:
    def __init__(self, root: Path, begin: dict[str, str], patch: pytest.MonkeyPatch) -> None:
        establish_fixture_environment(patch, fixture_environment(root, include_runner=False))
        (root / "no-sockets").touch()
        patch.setattr(keeper_settings, "LINUX_SOCKETS", root / "no-sockets")
        self.world = RealRuns(root, patch)
        self.world.worker = "builder-1"
        self.write(self.world.repo, begin)
        git(self.world.repo, "commit", "--quiet", "-m", "tests")
        git(self.world.repo, "push", "--quiet", "origin", "HEAD:main")  # A run starts from there.
        self.keeper = None
        self.root = root

    @staticmethod
    def write(repo: Path, files: dict[str, str | None]) -> None:
        for name, text in files.items():
            path = repo / name
            if text is None:
                path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
        git(repo, "add", "--all")

    def commit(self, task: str, files: dict[str, str | None]) -> str:
        self.write(self.world.home / "repos" / task, files)
        return self.world.build(task)

    def build(self, task: str, files: dict[str, str | None]) -> dict:
        """From the claim to a ready pull request whose checks are green, and a closed run."""
        source, _ = keeper_synedrion.load(self.root / "synedrion.json")
        self.keeper = self.world.keeper(source=source)
        self.world.start_working(self.keeper, task)
        commit = self.commit(task, files)
        published = self.world.publish(task, commit)
        assert published.returncode == 0, published.stderr
        self.world.github.change(1, draft=False, checks="SUCCESS")
        self.world.close(task)
        return {"commit": commit, **self.look(task)}

    def push(self, task: str, files: dict[str, str | None]) -> dict:
        """Another commit on the same pull request, after the run is over."""
        return {"commit": self.commit(task, files)}

    def draft(self, task: str, commit: str) -> dict:
        self.keeper.source.draft(task, "builder-1", commit=commit, link=None)
        return {}

    def look(self, task: str) -> dict:
        self.world.pass_time(self.keeper, 200)
        listed = self.world.run(self.keeper, task)
        return {"state": listed["state"], "reason": listed["reason"]}


def main() -> None:
    root, begin = Path(sys.argv[1]), json.loads(sys.argv[2])
    with pytest.MonkeyPatch.context() as patch:
        builder = Builder(root, begin, patch)
        print(json.dumps({"ready": True}), flush=True)
        try:
            for line in sys.stdin:
                step, *words = json.loads(line)
                print(json.dumps(getattr(builder, step)(*words)), flush=True)
        finally:
            builder.world.crash()


if __name__ == "__main__":
    main()
