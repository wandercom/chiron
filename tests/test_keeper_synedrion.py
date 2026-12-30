"""The keeper fed by a Synedrion service instead of a local tasks file.

Real: the keeper, the source under test and HTTP over loopback. Double: a small server that
answers with the ledger's documented shapes, and the scripted run driver. The two real
programs are run against each other outside this suite, because they live in two repositories.
"""

from __future__ import annotations

import json
import os
import pwd
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from harness import keeper_cli, keeper_synedrion
from harness import keeper_settings as defaults
from harness.keeper import Refused, SourceUnavailable
from harness.keeper_source import stamp
from tests.keeper_support import ORDER, SPECIFICATION, World, make_handover, sha256_file

TOKEN = "fixture-token"  # noqa: S105
ME = pwd.getpwuid(os.geteuid()).pw_name


class Service:
    """Offers and claims, as the ledger's service documents them."""

    def __init__(self) -> None:
        self.offers: list[dict] = []
        self.claims: dict[str, dict] = {}
        self.calls: list[tuple[str, dict | None, str | None]] = []
        self.override: tuple[int, dict] | None = None
        self.drop: str | None = None
        self.stopped: list[dict] = []

    def answer(self, path: str, body: dict | None) -> tuple[int, dict]:
        if self.override:
            return self.override
        if path == "views/offers":
            free = [o for o in self.offers if o["task"]["id"] not in self.claims]
            return 200, {"ok": True, "offers": free, "goals": []}
        if path == "views/stopped":
            return 200, {"ok": True, "waiting": self.stopped, "idle": []}
        if path == "task/break-glass":
            return 200, {"ok": True}
        task = body["task"]
        claim = self.claims.get(task)
        if path == "task/show":
            return 200, {"ok": True, "task": {"id": task, "claim": claim}}
        if path == "claim":
            if claim and claim["worker"] != body["worker"]:
                return 409, {"ok": False, "reason": "held-by", "holder": claim}
            if body["offer"] not in [o["offer"] for o in self.offers if o["task"]["id"] == task]:
                return 409, {"ok": False, "reason": "offer-changed"}
            self.claims[task] = {"worker": body["worker"], "keep": body.get("keep")}
        elif not claim or claim["worker"] != body["worker"]:
            return 409, {"ok": False, "reason": "not-holder"}
        elif path in ("release", "done") and body.get("stopped") != claim["keep"]:
            reason = "stop-not-verified" if claim["keep"] else "nothing-kept"
            return 409, {"ok": False, "reason": reason, "run": claim["keep"]}
        elif path in ("release", "done"):
            del self.claims[task]
            if path == "done":
                self.offers = [o for o in self.offers if o["task"]["id"] != task]
        if path == "beat" and body.get("keep"):
            if claim["keep"] not in (None, body["keep"]):
                return 409, {"ok": False, "reason": "stop-not-verified", "run": claim["keep"]}
            claim["keep"] = body["keep"]
        return 200, {"ok": True}

    def bodies(self, path: str) -> list[dict]:
        return [body for name, body, _ in self.calls if name == path]


@pytest.fixture
def service():
    state = Service()

    class Handler(BaseHTTPRequestHandler):
        def answer(self):
            size = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(size)) if size else None
            path = self.path.removeprefix("/v1/")
            state.calls.append((path, body, self.headers.get("Authorization")))
            status, reply = state.answer(path, body)
            if state.drop == path:
                # The request took effect, and the connection closes with no answer.
                state.drop = None
                return
            data = json.dumps(reply).encode()
            self.send_response(status)
            if status == 302:
                self.send_header("Location", "/v1/elsewhere")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = answer  # noqa: N815

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state.url = f"http://127.0.0.1:{server.server_port}"
    yield state
    server.shutdown()
    server.server_close()


@pytest.fixture
def world(tmp_path):
    return World(tmp_path, worker="mac-1")


def offer(world, service, name, repo="shop"):
    folder = make_handover(world.handover_source(name), name)
    service.offers.append(
        {
            "task": {"id": name, "repo": repo, "title": f"Build {name}", "paths": [f"src/{name}"]},
            "offer": f"digest-{name}",
            "goal": "g1",
            "item": {"number": 1, "text": "Guests see the fee"},
            "specification": {
                "path": str(folder / SPECIFICATION),
                "sha256": sha256_file(folder / SPECIFICATION),
            },
            "handover_folder": str(folder),
            "allowed": {"merge": True, "deploy": False},
            "off_limits": [{"repo": "shop", "path": "billing"}, "No tracking"],
            "approval": {
                "number": 1,
                "by": "ada",
                "words": "Yes",
                "where": "talk",
                "said_at": "2026-12-28T20:00:00Z",
            },
        }
    )


@pytest.fixture
def source(world, service, tmp_path):
    (tmp_path / "token").write_text(TOKEN + "\n")
    settings = tmp_path / "synedrion.json"
    settings.write_text(
        json.dumps(
            {
                "url": service.url,
                "token_file": str(tmp_path / "token"),
                "ledger_account": ME,
                "worker": "mac-1",
                "engineer": "ada",
                "model": "model-a",
                "repos": {"shop": str(world.repo)},
                "handover_order": list(ORDER),
            }
        )
    )
    made, worker = keeper_synedrion.load(settings)
    assert worker == "mac-1"
    return made


def test_approved_offers_become_runs_and_slots_refill(world, service, source):
    """Three offers and two slots: two start, and the third starts when one finishes."""
    for name in ("one", "two", "three"):
        offer(world, service, name)
    keeper = world.keeper(source=source, slots=2)
    world.start_working(keeper, "one", "two")
    assert world.driver.started_names() == ["one", "two"]
    text = world.driver.started[0].task_text
    assert "Guests see the fee" in text
    assert "src/one" in text
    assert "shop: billing; No tracking" in text
    claim = service.bodies("claim")[0]
    assert claim["offer"] == "digest-one"
    assert (claim["engineer"], claim["model"]) == ("ada", "model-a")
    assert {token for _, _, token in service.calls} == {f"Bearer {TOKEN}"}

    world.driver.finish("one")
    world.driver.runs["one"].completed_commit = "a" * 40
    keeper.tick()
    assert world.driver.started_names() == ["one", "two", "three"]
    assert [body["task"] for body in service.bodies("done")] == ["one"]


@pytest.mark.parametrize(("condition", "on"), [("question", "ada"), ("usage_limit", "usage limit")])
def test_a_waiting_run_names_what_it_waits_for(world, service, source, condition, on):
    offer(world, service, "one")
    keeper = world.keeper(source=source)
    world.start_working(keeper, "one")
    setattr(world.driver.runs["one"], condition, "Cents or decimals?")
    keeper.tick()
    beat = service.bodies("beat")[-1]
    assert beat["waits-on"] == on
    assert beat["why"]
    setattr(world.driver.runs["one"], condition, None)
    world.driver.progress("one")
    keeper.tick()
    assert "waits-on" not in service.bodies("beat")[-1]


def test_a_claim_is_kept_before_its_run_starts(world, service, source):
    """Catches a run whose task the ledger could give away at the end of a lease."""
    offer(world, service, "one")
    kept_at_start = []
    start = world.driver.start
    world.driver.start = lambda *a, **k: [
        kept_at_start.append(service.claims["one"].get("keep")), start(*a, **k)][1]
    world.keeper(source=source).tick()
    [run] = kept_at_start
    assert run.startswith("one-") and len(run) > 30, "a name nobody can guess or reuse"


def test_the_ledger_hears_which_run_was_seen_to_stop(world, service, source):
    """Catches a hand-back the ledger must refuse, and one that vouches for a run whose
    processes the driver could not end."""
    offer(world, service, "one")
    keeper = world.keeper(source=source)
    keeper.tick()
    run = service.claims["one"]["keep"]
    world.driver.faults.add(("stop", "one"))
    with pytest.raises(RuntimeError):
        keeper.stop("one")
    assert service.bodies("release") == [] and service.claims["one"]["keep"] == run
    world.driver.faults.clear()
    keeper.stop("one")
    [sent] = service.bodies("release")
    assert sent["stopped"] == run and service.claims == {}


def test_a_task_that_waits_for_another_machine_says_so(world, service, source):
    row = {"task": "one", "repo": "shop", "worker": "mac-2", "since": "2026-12-28T20:00:00Z",
           "why": "not-confirmed-stopped", "on": "worker", "run": "one-1"}
    service.stopped = [row, {**row, "task": "far", "repo": "elsewhere"},
                       {**row, "task": "two", "why": "needs-answer"}]
    keeper = world.keeper(source=source)
    keeper.tick()
    keeper.tick()
    [said] = world.events("not-confirmed-stopped")
    assert (said["task"], said["detail"]["holder"]) == ("one", "mac-2")
    keeper.break_glass("one", run="one-1", by="ada", why="that Mac is gone")
    [sent] = service.bodies("task/break-glass")
    assert sent == {"task": "one", "run": "one-1", "by": "ada", "why": "that Mac is gone",
                    "may-overlap": "yes"}


def test_an_offer_that_moved_before_the_claim_starts_nothing(world, service, source):
    """The run's instructions come from the offer, so a claim on other terms is no use."""
    offer(world, service, "one")
    ready = source.ready
    source.ready = lambda: [ready(), service.offers[0].update(offer="recut")][0]
    keeper = world.keeper(source=source)
    keeper.tick()
    assert world.driver.started == []
    assert service.claims == {}


def test_a_claim_whose_answer_is_lost_still_becomes_one_run(world, service, source):
    """The ledger holds the task for this machine and stops offering it, so only asking
    for the same claim again can find it."""
    offer(world, service, "one")
    service.drop = "claim"
    keeper = world.keeper(source=source)
    keeper.tick()
    assert (set(service.claims), world.driver.started) == ({"one"}, [])
    keeper.tick()
    keeper.tick()
    assert world.driver.started_names() == ["one"]
    first, second, confirmed = service.bodies("claim")
    assert first == second == {k: v for k, v in confirmed.items() if k != "keep"}


def test_each_piece_of_progress_reads_as_new_to_the_ledger(world, service, source):
    """The ledger counts a repeated note as no change, so a busy run would look idle."""
    offer(world, service, "one")
    keeper = world.keeper(source=source)
    world.start_working(keeper, "one")
    for mark in ("first commit", "second commit"):
        world.driver.runs["one"].progress = mark
        keeper.tick()
    notes = [body["note"] for body in service.bodies("beat")[-2:]]
    assert len(set(notes)) == 2


def test_a_handover_folder_is_found_where_this_machine_mounts_it(world, service, source):
    offer(world, service, "one")
    local = service.offers[0]["handover_folder"]
    service.offers[0]["handover_folder"] = "/ledger/handovers/one"
    source.folders = {"/ledger/handovers/one": local}
    assert str(source.ready()[0].handover_dir) == local
    source.folders = {"/ledger/hand": "/elsewhere"}
    assert str(source.ready()[0].handover_dir) == "/ledger/handovers/one"


def test_work_for_a_repository_not_on_this_machine_is_left(world, service, source):
    offer(world, service, "elsewhere", repo="other")
    world.keeper(source=source).tick()
    assert world.driver.started == []
    assert service.claims == {}


def test_a_task_another_worker_holds_is_refused_by_name(world, service, source):
    offer(world, service, "one")
    source.ready()
    service.claims["one"] = {"worker": "mac-2"}
    with pytest.raises(Refused) as refusal:
        source.claim("one", "mac-1", branch="keeper/one", lease_seconds=60, revision="digest-one")
    assert (refusal.value.reason, refusal.value.detail) == ("held-by", {"holder": "mac-2"})
    assert source.holder("one") == "mac-2"


@pytest.mark.parametrize(
    "reply",
    [
        (500, {}),
        (401, {"error": "unauthenticated"}),
        (302, {}),
        (200, {"ok": True}),
        (200, {"ok": True, "offers": [{}]}),
    ],
)
def test_an_unusable_answer_is_an_outage_and_stops_no_run(world, service, source, reply):
    """A redirect counts too: following it would carry the token to another address."""
    offer(world, service, "one")
    keeper = world.keeper(source=source)
    world.start_working(keeper, "one")
    service.override = reply
    with pytest.raises(SourceUnavailable):
        source.ready()
    keeper.tick()
    assert world.driver.stopped == []
    assert not any(path == "elsewhere" for path, _, _ in service.calls)
    assert world.events("source-unreachable")[-1]["detail"] == {"cause": "service-unreachable"}
    assert TOKEN not in world.event_log_text()


def settings_with(tmp_path, **changed):
    """The settings of ``source``, with one of them changed. None leaves it out."""
    path = tmp_path / "synedrion.json"
    row = json.loads(path.read_text()) | changed
    path.write_text(json.dumps({key: value for key, value in row.items() if value is not None}))
    return path


@pytest.mark.usefixtures("source")
def test_a_token_never_goes_over_plain_http_to_another_machine(tmp_path):
    with pytest.raises(ValueError, match="https"):
        keeper_synedrion.load(settings_with(tmp_path, url="http://ledger.example"))


@pytest.mark.usefixtures("source")
def test_plain_http_needs_the_account_that_runs_the_ledger(service, tmp_path):
    """Without it nothing says who should answer, and any account can take the port."""
    with pytest.raises(ValueError, match="ledger_account"):
        keeper_synedrion.load(settings_with(tmp_path, ledger_account=None))
    assert service.calls == []


def test_who_else_takes_the_port_of_the_ledger_gets_no_token(world, service, source, tmp_path):
    """The run goes on as in any outage, and the event says that somebody else is there."""
    offer(world, service, "one")
    keeper = world.keeper(source=source)
    world.start_working(keeper, "one")
    service.calls.clear()
    other = next(row.pw_name for row in pwd.getpwall() if row.pw_uid != os.geteuid())
    taken, _ = keeper_synedrion.load(settings_with(tmp_path, ledger_account=other))
    keeper = world.keeper(source=taken)
    keeper.tick()
    keeper.tick()
    assert service.calls == []
    assert world.driver.stopped == []
    [said] = world.events("source-unreachable")
    assert said["detail"] == {"cause": "another-serves-ledger"}


def test_a_taken_port_is_told_also_when_the_ledger_was_down_before(world, service, source,
                                                                   tmp_path):
    """Catches a report that an ordinary outage has already used up."""
    down, _ = keeper_synedrion.load(settings_with(tmp_path, url="http://127.0.0.1:1"))
    world.keeper(source=down).tick()
    other = next(row.pw_name for row in pwd.getpwall() if row.pw_uid != os.geteuid())
    taken, _ = keeper_synedrion.load(
        settings_with(tmp_path, url=service.url, ledger_account=other))
    world.keeper(source=taken).tick()
    assert [row["detail"]["cause"] for row in world.events("source-unreachable")] == [
        "service-unreachable", "another-serves-ledger"]


# -- only the ledger plans ------------------------------------------------------------------
def test_the_listing_is_a_copy_that_says_whose_and_how_old(world, service, source):
    """A copy that hides its age reads as the ledger's own word long after the ledger is gone."""
    offer(world, service, "t1", "alpha")
    keeper = world.keeper(source=source)
    keeper.tick()
    first = keeper.list()
    assert (first["copy_of"], first["copied_at"]) == (source.identity, stamp(world.clock()))
    service.override = 503, {"ok": False}
    world.clock.advance(300)
    keeper.tick()
    assert keeper.list()["copied_at"] == first["copied_at"]


def test_a_home_planned_by_the_ledger_never_turns_to_a_tasks_file(world, source):
    """The claims beside a tasks file are a second ledger that the first one can't see."""
    keeper = world.keeper(source=source)
    keeper.use(tasks=None, synedrion="settings.json")
    keeper.tick()
    before = (world.home / defaults.STATE).read_text()
    local = world.keeper()
    with pytest.raises(Refused, match="planned-by-synedrion"):
        local.use(tasks=str(world.tasks_path), synedrion=None)
    assert json.loads((world.home / defaults.STATE).read_text()) == json.loads(before)
    keeper.use(tasks=None, synedrion="settings.json")


def test_a_ledger_that_never_answered_does_not_hold_a_home(world, service, source):
    """A move that fails at the first call must leave the machine a way back."""
    world.add_task("t1", "alpha")
    local = world.keeper()
    local.use(tasks=str(world.tasks_path), synedrion=None)
    local.tick()
    local.stop("alpha")
    said = local.list()["copied_at"]
    service.override = 503, {"ok": False}
    keeper = world.keeper(source=source)
    keeper.use(tasks=None, synedrion="settings.json")
    keeper.tick()
    shown = keeper.list()
    assert (said is not None, shown["copied_at"]) == (True, None)
    assert {run["planned_by"] for run in shown["runs"]} == {local.source.identity}
    local.use(tasks=str(world.tasks_path), synedrion=None)


def test_a_machine_that_names_its_planner_uses_it_and_refuses_a_tasks_file(
        world, service, source, tmp_path, monkeypatch):
    offer(world, service, "t1", "alpha")
    monkeypatch.setenv(defaults.PLANNER, str(tmp_path / "synedrion.json"))
    run = ["run", "--once", "--allow-temporary-home", "--slots", "1", "--home", str(world.home)]
    assert keeper_cli.main([*run, "--tasks", str(world.tasks_path)]) == 77
    assert not world.home.exists()
    # A full disk keeps this pass from starting a real build.
    assert keeper_cli.main([*run, "--min-free-gb", "1e9"]) == 0
    state = json.loads((world.home / defaults.STATE).read_text())
    assert (state["planner"], bool(state["copied_at"])) == (source.identity, True)


def test_the_planner_can_be_named_from_the_home_folder(monkeypatch):
    monkeypatch.setenv(defaults.PLANNER, "~/synedrion.json")
    named = keeper_cli.parser().parse_args(["run"]).synedrion
    assert named == Path("~/synedrion.json").expanduser()
