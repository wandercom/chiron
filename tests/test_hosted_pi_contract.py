"""Pi lanes: hosted through ``pi --mode rpc`` by ``protocol_host``. The provider here is a
stand-in that speaks the RPC frames Pi 1.12.0 documents and was observed to send; no model is
called."""

import http.server
import importlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

H = Path(__file__).resolve().parents[1] / "harness"
sys.path.insert(0, str(H))
import agents  # noqa: E402
import lane_agent  # noqa: E402
import model_settings  # noqa: E402
import protocol_host  # noqa: E402

SID = "01a2d11c-df65-719d-af11-f74043eac306"
OTHER = "99999999-9999-4999-8999-999999999999"
MODEL = "local/some-model"
FAKE = r'''
import json, os, pathlib, sys, time
folder = pathlib.Path(__file__).parent
args = sys.argv[1:]
mode = (folder / "mode").read_text() if (folder / "mode").exists() else ""
def log(**row):
    with (folder / "rpc.jsonl").open("a") as out: out.write(json.dumps(row) + "\n")
def emit(**row): print(json.dumps(row), flush=True)
log(argv=args, lane=os.environ.get("FACTORY_LANE_KINDEX"))
assert args[:2] == ["--mode", "rpc"]
resumed = args[args.index("--session") + 1] if "--session" in args else ""
session = "OTHER" if mode == "other-session" else resumed or "SID"
provider, name = args[args.index("--model") + 1].split("/", 1)
model = {"provider": provider, "id": "near-match" if mode == "other-model" else name,
         "baseUrl": "https://models.example.com/v1" if mode == "remote" else "http://127.0.0.1:9/v1"}
level = args[args.index("--thinking") + 1] if "--thinking" in args else "medium"
if mode == "other-level": level = "off"
for line in sys.stdin:
    frame = json.loads(line)
    log(frame=frame)
    kind, identifier = frame["type"], frame.get("id")
    if kind == "get_state":
        if (folder / "switched").exists(): session = "OTHER"
        emit(id=identifier, type="response", command=kind, success=True,
             data={"sessionId": session, "model": model, "thinkingLevel": level})
    elif kind == "get_commands":
        loaded = [json.loads(line.split("registerCommand(")[1].split(",")[0])
                  for path in args if path.endswith("-pi-boundary.ts")
                  for line in pathlib.Path(path).read_text().splitlines()
                  if "registerCommand(" in line]
        source = "prompt" if mode == "named-by-a-prompt" else "extension"
        emit(id=identifier, type="response", command=kind, success=True, data={"commands": [
            {"name": name, "source": source} for name in loaded if mode != "not-loaded"]})
    elif kind == "extension_ui_response":
        emit(type="agent_settled", aborted=False)
    elif kind == "prompt":
        if mode == "rejected":
            emit(id=identifier, type="response", command=kind, success=False, error="no model")
            continue
        if mode == "handled":
            emit(id=identifier, type="response", command=kind, success=True,
                 data={"disposition": "handled"})
            continue
        emit(id=identifier, type="response", command=kind, success=True,
             data={"disposition": "started"})
        if mode == "no-echo":
            emit(type="message_end", message={"role": "user", "content": "something else"})
            emit(type="agent_settled", aborted=False)
            continue
        emit(type="message_end", message={"role": "user",
             "content": [{"type": "text", "text": frame["message"]}]})
        if mode == "asks":
            emit(type="extension_ui_request", id="ask-1", method="confirm", title="Go on?")
            continue
        while (folder / "hold").exists(): time.sleep(.02)
        if mode == "model-error":
            emit(type="message_end", message={"role": "assistant", "content": [],
                 "stopReason": "error", "errorMessage": "connection refused"})
        else:
            emit(type="message_update", assistantMessageEvent={"type": "text_delta",
                 "contentIndex": 0, "delta": "__LANE_DONE__"})
            emit(type="message_end", message={"role": "assistant", "stopReason": "stop",
                 "content": [{"type": "text", "text": "__LANE_DONE__ coder commits=1"}]})
        emit(type="agent_end", messages=[], willRetry=False)
        emit(type="agent_settled", aborted=mode == "aborted")
        if (folder / "exit-after-turn").exists(): raise SystemExit
'''.replace('"OTHER"', json.dumps(OTHER)).replace('"SID"', json.dumps(SID))


def until(predicate, child=None, log=None):
    end = time.monotonic() + 8
    while time.monotonic() < end:
        if value := predicate():
            return value
        if child is not None and child.poll() is not None:
            break
        time.sleep(0.03)
    pytest.fail("expected outcome missing: " + (log.read_text() if log and log.exists() else ""))


@pytest.fixture
def pi(tmp_path, monkeypatch):
    driver = importlib.import_module("persistent_lane")
    dialogue = importlib.import_module("lane_dialogue")
    root = tmp_path / "run"
    folder = root / "tmux-lanes"
    folder.mkdir(parents=True)
    project = tmp_path / "workspace"
    project.mkdir()
    executable = folder / "pi"
    executable.write_text(f"#!{sys.executable}\n" + FAKE)
    executable.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k in {"PATH", "SHELL", "TMPDIR", "TERM", "LANG"}}
    env.update(HOME=str(tmp_path), FACTORY_PYTHON=sys.executable)
    children = []

    class Lane:
        def start(self, extra=None, message=None, level="high"):
            prompt = root / ("followup" if message else "prompt")
            prompt.write_text(message[1] if message else "first job\nsecond line")
            command = [sys.executable, str(H / "lane_agent.py"), "run", "--slot", "coder",
                       "--log", str(folder / "coder-log"), "--exits",
                       str(folder / "coder-exits.jsonl"), "--prompt-arg", str(prompt),
                       "--session-agent", "pi", "--session-file",
                       str(folder / "coder-thread-id"), "--persistent", "--run-root", str(root)]
            turn = agents.harness("pi").persistent_turn(
                model=MODEL, effort=level, cwd=project,
                resume=(folder / "coder-thread-id").read_text().strip() if message else "")
            command += ["--launch-message-id", message[0]] if message else []
            self.log = root / f"wrapper-{len(children)}.log"
            with self.log.open("w") as out:
                child = subprocess.Popen(
                    [*command, "--", str(executable), *turn.argv[1:]], cwd=project,
                    env={**env, **(extra or {})}, stdout=out, stderr=subprocess.STDOUT)
            children.append(child)
            return child

        def rows(self):
            path = folder / "rpc.jsonl"
            return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []

        def prompts(self):
            return [r["frame"]["message"] for r in self.rows()
                    if r.get("frame", {}).get("type") == "prompt"]

        def state(self):
            path = folder / "coder-persistent.json"
            return json.loads(path.read_text()) if path.exists() else {}

        def delivery(self, name="initial"):
            return self.state().get("deliveries", {}).get(name, {})

        def plan(self, text):
            return dialogue.plan_message(
                root, sender="validator", lane="coder", message_kind="status-probe", text=text,
                basis="pi transport", authority="runtime-protocol")["message_id"]

        def send(self, identifier):
            return driver.request(root, "coder", identifier, self.state()["session_id"])

    lane = Lane()
    lane.folder, lane.project = folder, project
    yield lane
    for child in children:
        if child.poll() is None:
            child.terminate()
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
    assert not list(project.iterdir()), "a hosted Pi lane writes nothing into the clone"


def test_first_job_and_a_later_message_reach_one_session(pi):
    child = pi.start()
    until(lambda: pi.delivery().get("response_stop"), child, pi.log)
    assert pi.state()["session_id"] == SID
    assert pi.delivery()["state"] == "observed"
    assert pi.delivery()["response_stop"]["status"] == "completed"
    assert "__LANE_DONE__ coder commits=1" in (pi.folder / "coder-log").read_text()
    message = pi.plan("check in\nplease")
    pi.send(message)
    until(lambda: pi.delivery(message).get("response_stop"), child, pi.log)
    assert len(pi.prompts()) == 2 and "check in\nplease" in pi.prompts()[1]
    pi.send(message)
    time.sleep(0.3)
    assert len(pi.prompts()) == 2, "a message is given once"


def test_a_message_during_a_turn_waits_for_it_to_settle(pi):
    (pi.folder / "hold").touch()
    child = pi.start()
    until(lambda: pi.delivery().get("state") == "observed", child, pi.log)
    message = pi.plan("while busy")
    pi.send(message)
    time.sleep(0.4)
    assert len(pi.prompts()) == 1
    (pi.folder / "hold").unlink()
    until(lambda: pi.delivery(message).get("response_stop"), child, pi.log)
    assert len(pi.prompts()) == 2


@pytest.mark.parametrize("mode", ["other-model", "remote", "other-level"])
def test_a_session_that_is_not_what_was_asked_for_gets_no_prompt(pi, mode):
    (pi.folder / "mode").write_text(mode)
    assert pi.start().wait(timeout=10) == 70, pi.log.read_text()
    assert not pi.prompts()


@pytest.mark.parametrize("mode", ["not-loaded", "named-by-a-prompt"])
def test_an_author_whose_boundary_pi_did_not_load_gets_no_prompt(pi, mode):
    (pi.folder / "mode").write_text(mode)
    assert pi.start().wait(timeout=10) == 70, pi.log.read_text()
    assert not pi.prompts()
    assert "did not load what holds a Coder or Tester" in pi.log.read_text()


@pytest.mark.parametrize("mode", ["rejected", "handled", "no-echo"])
def test_a_prompt_that_began_no_turn_is_never_reported_received(pi, mode):
    (pi.folder / "mode").write_text(mode)
    child = pi.start()
    until(pi.prompts, child, pi.log)
    if mode == "no-echo":
        time.sleep(0.5)
    else:
        assert child.wait(timeout=10) == 70
    assert pi.delivery().get("state") != "observed"


@pytest.mark.parametrize(("mode", "status"), [("model-error", "error"), ("aborted", "aborted")])
def test_a_turn_that_failed_is_not_called_completed(pi, mode, status):
    (pi.folder / "mode").write_text(mode)
    child = pi.start()
    stop = until(lambda: pi.delivery().get("response_stop"), child, pi.log)
    assert stop["status"] == status
    if mode == "model-error":
        assert "connection refused" in (pi.folder / "coder-log").read_text()


@pytest.mark.parametrize("mode", ["", "other-session"])
def test_an_ended_session_is_restarted_by_its_own_id_or_not_at_all(pi, mode):
    (pi.folder / "exit-after-turn").touch()
    first = pi.start()
    until(lambda: pi.delivery().get("response_stop"), first, pi.log)
    first.wait(timeout=10)
    (pi.folder / "mode").write_text(mode)
    message = pi.plan("carry on")
    code = pi.start(message=(message, "carry on")).wait(timeout=10)
    assert ["--session", SID] == [x for r in pi.rows() if "--session" in r.get("argv", [])
                                 for x in r["argv"][r["argv"].index("--session"):][:2]]
    if mode:
        assert code == 70 and len(pi.prompts()) == 1
    else:
        assert code == 0 and len(pi.prompts()) == 2 and "first job" not in pi.prompts()[1]


def test_a_session_switched_under_the_lane_is_given_nothing(pi):
    child = pi.start()
    until(lambda: pi.delivery().get("response_stop"), child, pi.log)
    (pi.folder / "switched").touch()
    message = pi.plan("for the lane's own session")
    pi.send(message)
    until(lambda: pi.delivery(message).get("state") == "unknown", child, pi.log)
    assert len(pi.prompts()) == 1


def test_an_extension_question_waits_for_a_person(pi):
    (pi.folder / "mode").write_text("asks")
    child = pi.start()
    until(lambda: pi.state().get("phase") == "asking-operator", child, pi.log)
    time.sleep(0.3)
    assert not any(r.get("frame", {}).get("type") == "extension_ui_response" for r in pi.rows())


@pytest.mark.parametrize("variable", ["FACTORY_REQUIRE_SIGNET", "FACTORY_REQUIRE_AUTHOR_CUSTODY",
                                      "FACTORY_REQUIRE_BOUNDARY"])
def test_a_required_guard_or_boundary_refuses_before_pi_runs(pi, variable):
    assert pi.start({variable: "1"}).wait(timeout=10) == 77, pi.log.read_text()
    assert not pi.rows()


@pytest.mark.parametrize("arguments", [
    ["--model", MODEL, "--print", "x"], ["--model", MODEL, "--continue", "x"],
    ["--model", MODEL, "--provider", "x"], ["--model", MODEL, "--session", "latest"],
    ["--model", MODEL, "--tools", "bash"], ["--model", "some-model"], ["--thinking", "high"],
    ["--model", MODEL, "--thinking", "ultra"]])
def test_arguments_a_hosted_pi_cannot_honour_are_refused(arguments):
    with pytest.raises(ValueError):
        protocol_host.translate("pi", arguments)


# -- the project boundary ------------------------------------------------------------------------


@pytest.fixture
def boundary(tmp_path):
    """The extension of one start, its project, its spool, and Node to run it with."""

    project, spool = tmp_path / "project", tmp_path / "spool.jsonl"
    project.mkdir()
    (tmp_path / "outside").mkdir()
    (project / "link").symlink_to(tmp_path / "outside")
    bound = {"role": "coder", "project": str(project), "readable": [str(tmp_path / "runs")],
             "closed": [str(tmp_path / "runs" / "this")], "spool": str(spool),
             "servers": ["lane-kindex", "lane_kindex"]}

    def judge(tool, parameters, python=sys.executable):
        path, name = protocol_host.pi_boundary(tmp_path, "coder", bound, python)
        node = shutil.which("node")
        if node is None:
            pytest.skip("Node is not installed")
        (tmp_path / "boundary.mjs").write_text(path.read_text())
        module = tmp_path / "ask.mjs"
        module.write_text("""import load from "./boundary.mjs";
const found = {}, commands = [];
load({ on: (event, run) => { found[event] = run; }, registerCommand: (n) => commands.push(n) });
const [toolName, input, cwd] = JSON.parse(process.argv[2]);
console.log(JSON.stringify({ commands,
  said: (await found.tool_call({ toolName, input }, { cwd })) ?? null }));
""")
        done = subprocess.run([node, str(module), json.dumps([tool, parameters, str(project)])],
                              capture_output=True, text=True, timeout=30, check=False,
                              env={"PATH": os.environ["PATH"], "HOME": str(tmp_path)})
        assert done.returncode == 0, done.stderr
        answer = json.loads(done.stdout)
        assert answer["commands"] == [name]
        return answer["said"]

    judge.project, judge.spool, judge.around = project, spool, tmp_path
    return judge


@pytest.mark.parametrize(("tool", "parameters"), [
    ("write", {"path": "a.py", "content": "see /etc/hosts"}), ("read", {"path": "a.py"}),
    ("edit", {"path": "./b/../a.py", "edits": []}), ("grep", {"pattern": "x"}),
    ("read", {"path": "file://{project}/a%20b.py"}), ("read", {"path": "{around}/runs/other/x"}),
    ("bash", {"command": "git commit -am done 2>/dev/null"}),
    ("mcp__lane_kindex__search", {"query": "x"}), ("codemode", {"code": "return 1"})])
def test_a_call_inside_the_project_goes_through(boundary, tool, parameters):
    filled = {k: v.format(project=boundary.project, around=boundary.around)
              if k == "path" else v for k, v in parameters.items()}
    assert boundary(tool, filled) is None
    assert not boundary.spool.exists()


@pytest.mark.parametrize(("tool", "parameters"), [
    ("write", {"path": "../outside/x", "content": ""}), ("read", {"path": "~/notes"}),
    ("read", {"path": "file://{around}/outside/x"}),
    ("read", {"path": "file://localhost{around}/out%73ide/x"}), ("edit", {"path": "link/x"}),
    ("write", {"path": "{around}/runs/other/x"}), ("read", {"path": "{around}/runs/this/x"}),
    ("ls", {"path": "{around}"}), ("bash", {"command": "cat ../outside/x"}),
    ("mcp__kindex__search", {"query": "x"}), ("read_mcp_resource", {"server": "kindex"}),
    ("list_mcp_resources", {})])
def test_a_call_outside_the_project_is_refused_and_recorded_as_a_need(boundary, tool, parameters):
    filled = {k: v.format(around=boundary.around) if k == "path" else v
              for k, v in parameters.items()}
    said = boundary(tool, filled)
    assert said["block"] is True and "outside your project" in said["reason"]
    assert json.loads(boundary.spool.read_text())["lane"] == "coder"


@pytest.mark.parametrize("script", ["exit 1", "exit 0", "echo '{{}}'", "echo no", "echo null",
                                    "echo '{{\"allow\": true}}'; exit 3"])
def test_a_boundary_check_that_gives_no_clear_yes_refuses(boundary, script):
    broken = boundary.around / "python"
    broken.write_text("#!/bin/sh\n" + script.format() + "\n")
    broken.chmod(0o755)
    said = boundary("read", {"path": "a.py"}, python=str(broken))
    assert said["block"] is True and "gave no answer" in said["reason"]


# -- registry, model names and preflight ---------------------------------------------------------


def configured(home: Path, url: str) -> Path:
    path = home / ".pi" / "agent" / "models.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"providers": {"local": {
        "baseUrl": url, "apiKey": "not-a-real-key", "models": [{"id": "some-model"}]}}}))
    return path


def test_lane_setup_adds_its_own_kindex_and_withholds_the_operators(tmp_path):
    config = configured(tmp_path, "http://127.0.0.1:9/v1")
    before = config.read_bytes()
    record = {"mcp_server": {"command": "/bin/kindex-lite", "args": ["--repo", "/lane"],
                             "env": {"HOME": "/lane-home"}}}
    home, env_file = tmp_path / "lane", tmp_path / "lane.env"
    setup = agents.prepare_lane("pi", billing="plan", home=home, model=MODEL,
                                kindex_record=record, env_file=env_file,
                                environ={"HOME": str(tmp_path), "OPENAI_API_KEY": "synthetic"})
    extension = home / "pi-lane.ts"
    assert setup.argv == ("--extension", str(extension), "--exclude-tools", "mcp__kindex__*")
    text = extension.read_text()
    assert 'pi.registerMcpServer("lane-kindex", server)' in text and "/bin/kindex-lite" in text
    assert env_file.read_text().split() == ["PI_OFFLINE=1", "FACTORY_LANE_KINDEX=lane-kindex"]
    assert config.read_bytes() == before
    turn = agents.harness("pi").persistent_turn(model=MODEL, effort="high", cwd=tmp_path,
                                                resume=SID, extra=setup.argv)
    found = protocol_host.translate("pi", turn.argv[1:])
    assert found["resume"] == SID and found["server"][:2] == ["--mode", "rpc"]
    assert found["server"][2:] == list(turn.argv[1:])


@pytest.mark.parametrize("url", ["https://api.example.com/v1", "http://127.0.0.1.example.com/v1",
                                 "http://10.0.0.2:8000/v1", "file:///tmp/x"])
def test_a_provider_off_this_machine_is_refused(tmp_path, url):
    configured(tmp_path, url)
    with pytest.raises(ValueError, match="not served by this machine"):
        agents.pi_endpoint(tmp_path, MODEL)


@pytest.mark.parametrize("model", ["", "some-model", "/some-model", "local/", "local/a b"])
def test_the_model_is_named_with_its_provider(model):
    with pytest.raises(model_settings.RouteSelectionError):
        model_settings.author_local_model("pi", model)
    with pytest.raises(ValueError):
        agents.harness("pi").turn(model=model, effort="", cwd=Path("/"))


def test_an_open_model_with_a_vendor_name_may_run_locally():
    model_settings.require_native_model("pi", "local/gpt-oss-20b")
    assert model_settings.author_local_model("pi", "local/gpt-oss-20b") == "local/gpt-oss-20b"


def test_preflight_needs_the_local_server_up_with_this_model(tmp_path):
    served = ["some-model"]

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"data": [{"id": x} for x in served]}).encode())

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    configured(tmp_path, f"http://127.0.0.1:{server.server_port}/v1")

    def check(**changes):
        return lane_agent.preflight(
            "pi", environ={"HOME": str(tmp_path)}, model=MODEL, timeout=3,
            runner=lambda argv, **_: subprocess.CompletedProcess(argv, 0, "1.12.0\n", ""),
            **changes)

    try:
        assert check() == "pi-local-server-answers"
        with pytest.raises(lane_agent.PreflightRefused, match="never billed"):
            check(billing="metered")
        served[:] = ["another"]
        with pytest.raises(lane_agent.PreflightRefused, match="serves another, not"):
            check()
    finally:
        server.shutdown()
        server.server_close()
    with pytest.raises(lane_agent.PreflightRefused, match="does not answer"):
        check()
