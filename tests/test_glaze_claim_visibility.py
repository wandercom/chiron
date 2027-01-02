"""U-chiron-1709-1, docs/HARNESS.md 1626–1637. Offers govern readiness, not retained ownership."""

import json
import random
from datetime import timedelta

import pytest

from harness import keeper_cli
from harness.keeper import FileSource, Keeper, Refused
from tests.keeper_support import (
    APPROVAL,
    ORDER,
    SPECIFICATION,
    TASKS_SCHEMA,
    Clock,
    ScriptedDriver,
    iso,
)


def glaze(root, name):
    journal = root / name / "journal"
    journal.mkdir(parents=True)
    return {
        "id": name, "workstream": name, "title": f"Mix {name}",
        "repo": str(root), "goal": "Mix a glaze", "after": [], "approval": APPROVAL,
        "specification": {"file": SPECIFICATION, "sha256": "a" * 64},
        "handover": {"dir": str(journal), "order": list(ORDER)},
    }


@pytest.fixture
def shop(tmp_path):
    return Shop(tmp_path)


class Shop:
    def __init__(self, root):
        self.path = root / "work.json"
        self.rows = [glaze(root, name) for name in ("rust", "chalk", "moss")]
        self.offer(True)
        self.clock = Clock()
        self.source = FileSource(self.path, clock=self.clock)
        self.claim()

    def offer(self, present):
        self.present = present
        rows = self.rows if present else self.rows[1:]
        self.path.write_text(json.dumps({"schema": TASKS_SCHEMA, "tasks": rows}))

    def claim(self):
        self.source.claim("rust", "kiln", branch="rust", lease_seconds=3600, keep="rust-1")
        self.deadline = self.clock() + timedelta(hours=1)

    def renew(self):
        self.source.beat("rust", "kiln", note="mixing", keep="rust-1")
        self.deadline = self.clock() + timedelta(hours=1)

    def wrong_stop(self):
        with pytest.raises(Refused) as denied:
            self.source.release("rust", "kiln", note="stale", branch="rust", stopped="rust-0")
        assert denied.value.reason == "stop-not-verified"

    def release(self):
        self.source.release("rust", "kiln", note="stopped", branch="rust", stopped="rust-1")
        self.deadline = None

    def expected(self):
        if self.deadline is None or self.clock() < self.deadline:
            return []
        return [{"task": "rust", "holder": "kiln", "run": "rust-1", "since": iso(self.deadline)}]


def files(root):
    return {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}


def display(home, capsys, *options):
    assert keeper_cli.main(["list", "--home", str(home), *options]) == 0
    output = capsys.readouterr()
    assert output.err == ""
    return output.out


@pytest.mark.parametrize("remove_at", [3599, 3600, 3601])
def test_listing_survives_offer_removal(shop, capsys, remove_at):
    """Catch a missing, early, duplicate or stale warning in either listing."""
    home = shop.path.parent / "home"
    keeper = Keeper(home, shop.source, ScriptedDriver(home), worker="shelf",
                    clock=shop.clock, allow_temporary_home=True)
    keeper.use(tasks=str(shop.path), synedrion=None)
    keeper.pause()
    differences = []

    def check(stage):
        keeper.tick()
        rows = shop.expected()
        expected = [f"waits_for=kiln task=rust run=rust-1 since={row['since']}" for row in rows]
        before = files(home.parent)
        listed = json.loads(display(home, capsys, "--json"))["silent"]
        lines = display(home, capsys).splitlines()
        waits = [line for line in lines if "waits_for=" in line]
        actual = (shop.source.silent(), listed, waits)
        assert files(home.parent) == before
        if actual != (rows, rows, expected):
            differences.append((stage, actual, (rows, rows, expected)))

    shop.clock.advance(3599)
    for second in (3599, 3600, 3601):
        if second == remove_at:
            shop.offer(False)
        check(second)
        shop.clock.advance(1)
    shop.offer(True)
    check("restored")
    shop.renew()
    check("renewed")
    shop.offer(False)
    shop.clock.advance(3600)
    shop.wrong_stop()
    check("wrong stop")
    shop.release()
    check("verified stop")
    assert not differences, ([item[0] for item in differences], differences[:1])


def next_action(shop, rng):
    actions = [rng.choice((1, 3599, 3600, 3601)), "toggle"]
    if shop.deadline is not None:
        actions.extend(["wrong", "release"])
        if shop.present:
            actions.append("renew")
    elif shop.present:
        actions.extend(["claim", "claim"])
    return rng.choice(actions)


@pytest.mark.parametrize("seed", range(10))
def test_retained_claim_history(shop, seed):
    """Catch lost ownership, incorrect readiness or a warning tied to the offer."""
    rng = random.Random(seed)
    actions = {
        "toggle": lambda: shop.offer(not shop.present),
        "claim": shop.claim,
        "renew": shop.renew,
        "wrong": shop.wrong_stop,
        "release": shop.release,
    }
    # Keep the failing histories replayable even if the generated tail changes.
    prefix = [3599, "toggle", 1] if seed % 2 else [3600, "toggle", 1]
    prefix += ["wrong", "toggle", "renew", 3601, "toggle", "release", "toggle"]
    differences = []
    for step in range(50):
        action = prefix[step] if step < len(prefix) else next_action(shop, rng)
        if isinstance(action, int):
            shop.clock.advance(action)
        else:
            actions[action]()

        reader = FileSource(shop.path, clock=shop.clock)
        ready = ["chalk", "moss"]
        if shop.present and shop.deadline is None:
            ready.append("rust")
        assert sorted(task.id for task in reader.ready()) == ready, (step, action)
        if shop.present:
            assert reader.holder("rust") == ("kiln" if shop.deadline else None), (step, action)
        else:
            with pytest.raises(Refused) as missing:
                reader.holder("rust")
            assert missing.value.reason == "unknown-task"
        actual = reader.silent()
        if actual != shop.expected():
            differences.append((step, action, actual, shop.expected()))
    assert not differences, ([item[0] for item in differences], differences[:1])
