"""The operator's rules engine decides what may start; Factory asks it and obeys.

The engine here is a stub that speaks signet-judge/1 and keeps what it was asked, so these
tests cover the asking and the obeying, never the judging.
"""

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from factory_runtime.version import build_identity
from harness import model_settings, run_policy, run_record
from tests.test_harness_scripts import (
    _ignite_and_launcher,
    hosted_codex_restart_fields,
    ordinary_message_fixture,
    read_chain,
    run,
)

HARNESS = Path(run_policy.__file__).parent
ENGINE = """#!{python}
import json, pathlib, sys
here = pathlib.Path(__file__).parent
assert sys.argv[1:3] == ["judge", "--rules"], sys.argv
calls = json.load(sys.stdin)["calls"]
with (here / "asked.jsonl").open("a") as log:
    log.write(json.dumps(calls) + "\\n")
answers = json.loads(pathlib.Path(sys.argv[3]).read_text())
if "broken" in answers:
    sys.exit("signet-eval judge: " + answers["broken"])
print(json.dumps({{"schema": "signet-judge/1", "rules": {{"version": 7, "sha256": "ab" * 32}},
    "answers": [{{"tool_name": call["tool_name"], "rule": None, "reason": None,
                  "decision": "allow", **answers.get(call["tool_name"], {{}})}}
                for call in calls]}}))
"""
NO_ULTRAFAST = " -c features.ultrafast_mode=false"
NO_FAST = "-c features.fast_mode=false -c service_tier=default" + NO_ULTRAFAST
FAST = "-c features.fast_mode=true -c service_tier=fast" + NO_ULTRAFAST
FAST_RULE = {run_policy.FAST: {"rule": "launch_week", "reason": "launch week"}}
REFUSE = {run_policy.START: {"decision": "deny", "rule": "no_big_models",
                             "reason": "Big models are off this week"}}


@pytest.fixture
def rules(tmp_path):
    """Configure the stub engine; call it with the answers it should give."""
    folder = tmp_path / "rules"
    folder.mkdir()
    engine = folder / "engine"
    engine.write_text(ENGINE.format(python=sys.executable))
    engine.chmod(0o755)
    config = folder / "config.toml"
    config.write_text(f'[run_rules]\nfile = "{folder / "answers.json"}"\nengine = "{engine}"\n')

    def answer(**answers):
        (folder / "answers.json").write_text(json.dumps(answers))
        return {"FACTORY_CONFIG": str(config), "PATH": os.environ["PATH"]}

    answer.asked = lambda: [json.loads(line) for line in
                            (folder / "asked.jsonl").read_text().splitlines()]
    answer.folder = folder
    return answer


OLDER = {"run_id": "r1", "schema_version": "factory-harness/3", "factory_version": {
    "name": "Factory", "version": "0.8.31", "harness_schema": "factory-harness/3"}}


def keep(root, named):
    """What a new run records about its rules, in both places, and about what made it."""
    content, digest = run_policy.retained(root.name, named)
    (root / "run-rules.json").write_bytes(content)
    (root / "harness.json").write_text(json.dumps(
        {"run_id": root.name, "schema_version": run_record.SCHEMA,
         "factory_version": build_identity(), "run_rules": digest}))


def lose_both(root, **changes):
    (root / "run-rules.json").unlink()
    record = {**json.loads((root / "harness.json").read_text()), **changes}
    del record["run_rules"]
    (root / "harness.json").write_text(json.dumps(record))


def known(**changes):
    return lambda: {"project": "acme/web", "run": "r1", "role": "coder", "model": "big",
                    **changes}


def test_without_rules_nothing_is_asked_or_found(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text("")

    def never():
        raise AssertionError("no rules, so no facts")

    decision = run_policy.decide(never, environ={"FACTORY_CONFIG": str(config)})
    assert decision == run_policy.Decision()
    assert run_policy.codex_arguments(decision.fast) == []
    assert run_policy.claude_environment(decision.fast) == {}


@pytest.mark.parametrize(("answers", "fast"), [
    ({}, "off"),  # allowed only by the rules' default: Fast costs more, so a rule must say so
    (FAST_RULE, "on"),
    ({run_policy.FAST: {"decision": "ask", "rule": "maybe", "reason": "unsure"}}, "off"),
])
def test_fast_is_on_only_when_a_rule_allows_it(rules, answers, fast):
    decision = run_policy.decide(known(), environ=rules(**answers))
    assert (decision.fast, decision.version) == (fast, 7)
    assert decision.digest == "sha256:" + "ab" * 32


@pytest.mark.parametrize("said", ["deny", "ask"])
def test_a_refusal_says_which_rule_why_and_the_way_on(rules, said):
    env = rules(**{run_policy.START: {**REFUSE[run_policy.START], "decision": said}})
    with pytest.raises(run_policy.PolicyRefusal) as refused:
        run_policy.decide(known(), environ=env)
    for word in ("v7", "coder", "big", "acme/web", "no_big_models",
                 "Big models are off this week", "answers.json"):
        assert word in str(refused.value)
    # What already started is never stranded by a rule that came later.
    assert run_policy.decide(known(), resume=True, environ=env).fast == "off"


@pytest.mark.parametrize("break_it", [
    lambda folder: (folder / "engine").unlink(),
    lambda folder: (folder / "engine").write_text("#!/bin/sh\necho hello\n"),
    lambda folder: (folder / "engine").write_text("#!/bin/sh\ntrue\n"),
    lambda folder: (folder / "engine").write_text(
        "#!/bin/sh\necho '{\"schema\": \"signet-judge/2\"}'\n"),
    lambda folder: (folder / "answers.json").write_text('{"broken": "unknown field `modle`"}'),
    lambda folder: (folder / "answers.json").write_text(
        json.dumps({run_policy.START: {"decision": "perhaps"}})),
    lambda folder: (folder / "config.toml").write_text("[run_rules\n"),
    lambda folder: (folder / "config.toml").unlink(),
], ids=["no engine", "not json", "silent", "another protocol", "broken rules", "unknown word",
        "broken configuration", "no configuration"])
def test_no_usable_answer_starts_nothing_new_and_strands_nothing(rules, break_it):
    env = rules()
    break_it(rules.folder)
    with pytest.raises(run_policy.PolicyRefusal, match="nothing starts"):
        run_policy.decide(known(), environ=env)
    decision = run_policy.decide(known(), resume=True, environ=env)
    assert decision.fast == "off" and decision.warning


@pytest.mark.parametrize("wrong", [
    {"version": "7"}, {"version": 7.0}, {"version": True}, {"version": None}, {"version": -1},
    {"sha256": "ab"}, {"sha256": "AB" * 32}, {"sha256": 7}, {"sha256": "ab" * 32 + "\n"},
], ids=str)
def test_a_reply_whose_rules_are_not_named_exactly_is_no_answer(rules, wrong):
    env = rules()
    engine = rules.folder / "engine"
    engine.write_text(engine.read_text().replace(
        '{"version": 7, "sha256": "ab" * 32}',
        repr({"version": 7, "sha256": "ab" * 32, **wrong})))
    with pytest.raises(run_policy.PolicyRefusal, match="does not know"):
        run_policy.decide(known(), environ=env)


@pytest.mark.parametrize("wrong", [
    {"rule": 7}, {"rule": ["launch_week"]}, {"rule": ""}, {"reason": 7}, {"reason": {}},
], ids=str)
def test_an_answer_with_a_field_of_another_type_is_no_answer(rules, wrong):
    with pytest.raises(run_policy.PolicyRefusal, match="does not know"):
        run_policy.decide(known(), environ=rules(**{run_policy.FAST: wrong}))


def test_a_run_answers_to_the_rules_it_was_created_with(tmp_path, rules, monkeypatch):
    """A seat's environment has no FACTORY_CONFIG, so a lane it launches must find them here."""
    env = rules(**REFUSE)
    runs = tmp_path / "runs"
    (runs / "r1").mkdir(parents=True)
    ask = ["--runs", str(runs), "--run", "r1", "--role", "coder", "--agent", "codex"]
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("FACTORY_CONFIG", raising=False)
    keep(runs / "r1", run_policy.configured(env))
    assert run_policy.main(ask) == run_policy.REFUSED
    # Rules added later do not reach a run that began without any.
    monkeypatch.setenv("FACTORY_CONFIG", env["FACTORY_CONFIG"])
    keep(runs / "r1", None)
    assert run_policy.main(ask) == 0


@pytest.mark.parametrize("lose", [
    lambda root: (root / "run-rules.json").unlink(),
    lambda root: (root / "run-rules.json").write_text("{}"),
    lambda root: (root / "run-rules.json").write_text(
        (root / "run-rules.json").read_text().replace("rules/1", "rules/2")),
    lambda root: (root / "harness.json").unlink(),
    lambda root: (root / "harness.json").write_text("{"),
    lambda root: (root / "harness.json").write_text("[]"),
    lambda root: (root / "harness.json").write_text('{"run_id": "r1"}'),
    lose_both,
    lambda root: lose_both(root, factory_version=None),
    lambda root: lose_both(root, schema_version=None),
    lambda root: lose_both(root, schema_version="factory-harness/3"),  # Its build says 4.
    lambda root: lose_both(root, schema_version="factory-harness/5"),
    lambda root: lose_both(root, factory_version=OLDER["factory_version"]),
    lambda root: [path.unlink() for path in root.iterdir()],
    lambda root: (root / "harness.json").write_text(json.dumps(
        {**json.loads((root / "harness.json").read_text()), "run_id": "r2"})),
    lambda root: keep(root, {"file": "f"}),
    lambda root: keep(root, "none"),
])
@pytest.mark.parametrize("ruled", [True, False])
def test_a_run_that_lost_part_of_its_rules_starts_nothing_new(
        tmp_path, rules, monkeypatch, capsys, lose, ruled):
    """No rules are configured here, so taking the loss for "none" would let it start."""
    env = rules()
    root = tmp_path / "runs" / "r1"
    root.mkdir(parents=True)
    ask = ["--runs", str(root.parent), "--run", "r1", "--role", "coder", "--agent", "codex"]
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("FACTORY_CONFIG", raising=False)
    keep(root, run_policy.configured(env) if ruled else None)
    assert run_policy.main(ask) == 0
    lose(root)
    capsys.readouterr()
    assert run_policy.main(ask) == run_policy.REFUSED
    assert "which run rules apply cannot be read" in capsys.readouterr().out
    # What already started comes back, without Fast.
    assert run_policy.main([*ask, "--resume"]) == 0
    assert capsys.readouterr().out.startswith("off\n")


@pytest.mark.parametrize("named", [True, False])
def test_a_run_from_before_rules_were_kept_answers_to_what_is_configured_now(
        tmp_path, rules, monkeypatch, named):
    env = rules(**REFUSE)
    root = tmp_path / "runs" / "r1"
    root.mkdir(parents=True)
    ask = ["--runs", str(root.parent), "--run", "r1", "--role", "coder", "--agent", "codex"]
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("FACTORY_CONFIG", raising=False)
    record = root / "harness.json"
    # Its first runs are from before the build that made a run was named in it.
    record.write_text(json.dumps(
        {key: OLDER[key] for key in OLDER if named or key != "factory_version"}))
    assert run_policy.main(ask) == 0
    monkeypatch.setenv("FACTORY_CONFIG", env["FACTORY_CONFIG"])
    assert run_policy.main(ask) == run_policy.REFUSED
    # One that has part of what only a later Factory leaves is not such a run.
    monkeypatch.delenv("FACTORY_CONFIG")
    (root / "run-rules.json").write_bytes(run_policy.retained("r1", None)[0])
    assert run_policy.main(ask) == run_policy.REFUSED


def test_a_model_for_exceptional_jobs_starts_only_where_the_run_has_a_reason(
        tmp_path, monkeypatch, capsys):
    root = tmp_path / "runs" / "r1"
    root.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("FACTORY_CONFIG", raising=False)
    ask = ["--runs", str(root.parent), "--run", "r1", "--role", "coder", "--agent", "claude",
           "--model"]
    fable = "claude-fable-5-2"
    keep(root, None)
    record = json.loads((root / "harness.json").read_text())
    kept = run_policy.EXCEPTIONAL
    # No reason, one that is no reason, a run from before reasons were kept and one that lost it.
    for given in ({kept: None}, {kept: "  "}, {kept: True}, {kept: ["a proof"]}, {}):
        (root / "harness.json").write_text(json.dumps({**record, **given}))
        capsys.readouterr()
        assert run_policy.main([*ask, fable]) == run_policy.REFUSED
        said = capsys.readouterr().out
        assert "kept for exceptional jobs" in said and "--exceptional" in said
        assert run_policy.main([*ask, model_settings.CLAUDE_MODEL]) == 0
        assert run_policy.main([*ask, fable, "--resume"]) == 0  # What started comes back,
        for moved in ("opus", "best", ""):  # but not under a name that can mean another by now.
            assert run_policy.main([*ask, moved, "--resume"]) == run_policy.REFUSED
    (root / "harness.json").write_text(json.dumps({**record, kept: "a proof"}))
    assert run_policy.main([*ask, fable]) == run_policy.main([*ask, "opus", "--resume"]) == 0


@pytest.mark.parametrize("ruled", [True, False])
@pytest.mark.parametrize("lose", [
    lose_both, lambda root: (root / "harness.json").unlink(),
    lambda root: [(root / name).unlink() for name in ("harness.json", "run-rules.json")]])
def test_a_managed_run_that_lost_its_records_launches_no_lane(tmp_path, rules, lose, ruled):
    env = rules()
    extra = {"FACTORY_CONFIG": env["FACTORY_CONFIG"]} if ruled else {}
    root, _, tmux_log, launch = _ignite_and_launcher(tmp_path, "Lose the records.", extra)
    lose(root)
    refused = launch("coder", "--model", "small")
    # With no harness.json at all, the launcher stops before there is anything to ask about.
    assert refused.returncode == (run_policy.REFUSED if lose is lose_both else 70), refused.stderr
    assert "-n coder" not in tmux_log.read_text()


@pytest.mark.parametrize("ruled", [True, False])
def test_a_new_run_s_rules_record_is_not_unaccounted_work(tmp_path, rules, monkeypatch, ruled):
    """Capacity is claimed only for a run that holds nothing its creation does not explain."""
    env = rules()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("FACTORY_CONFIG", env["FACTORY_CONFIG"] if ruled else str(tmp_path / "no"))
    if not ruled:
        (tmp_path / "no").write_text("")
    repo = tmp_path / "source"
    for args in (["init", "-q", str(repo)],
                 ["-C", str(repo), "-c", "user.name=Fixture", "-c",
                  "user.email=fixture@example.invalid", "commit", "-qm", "x", "--allow-empty"]):
        subprocess.run(["git", *args], check=True)
    root = run_record.create(tmp_path / "runs", "task", repo, b"Implement it")
    assert (run_policy.held_to(root) is not None) is ruled
    assert run_record._capacity_binding(root).repository == repo.resolve()
    (root / "notes.md").write_text("somebody's work")
    with pytest.raises(ValueError):
        run_record._capacity_binding(root)


def test_a_packager_s_rules_outrank_the_operator_s_file(tmp_path, rules):
    env = rules()
    ours = tmp_path / "ours.json"
    ours.write_text(json.dumps(REFUSE))
    packaged = {**env, "FACTORY_RUN_RULES": str(ours),
                "FACTORY_RUN_RULES_ENGINE": str(rules.folder / "engine")}
    assert run_policy.decide(known(), environ=env).fast == "off"
    with pytest.raises(run_policy.PolicyRefusal, match="no_big_models"):
        run_policy.decide(known(), environ=packaged)
    with pytest.raises(run_policy.PolicyRefusal, match="must not be empty"):
        run_policy.decide(known(), environ={**packaged, "FACTORY_RUN_RULES": " "})


def test_facts_that_cannot_be_found_stop_a_new_start_only(rules):
    def missing():
        raise OSError("the repository is gone")

    env = rules()
    with pytest.raises(run_policy.PolicyRefusal, match="the repository is gone"):
        run_policy.decide(missing, environ=env)
    decision = run_policy.decide(missing, resume=True, environ=env)
    assert decision.fast == "off" and "the repository is gone" in decision.warning


@pytest.mark.parametrize("section", [
    "[run_rules]\n", '[run_rules]\nengine = "e"\n', '[run_rules]\nfile = ""\n',
    '[run_rules]\nfile = "f"\nfolder = "g"\n', 'run_rules = "f"\n',
])
def test_a_mistyped_section_is_an_error_and_not_an_absent_one(tmp_path, section):
    config = tmp_path / "config.toml"
    config.write_text(section)
    with pytest.raises(ValueError, match="run_rules"):
        model_settings.configuration({"FACTORY_CONFIG": str(config)})


@pytest.mark.parametrize(("origin", "project"), [
    ("git@github.com:acme/web.git", "acme/web"), ("https://github.com/acme/web", "acme/web"),
    ("", "checkout"),
])
def test_facts_name_the_project_and_are_all_present(tmp_path, origin, project):
    repository = tmp_path / "checkout"
    subprocess.run(["git", "init", "-q", str(repository)], check=True)
    if origin:
        subprocess.run(["git", "-C", str(repository), "remote", "add", "origin", origin],
                       check=True)
    found = run_policy.facts(run="r1", repository=repository, role="coder",
                             agent="codex-interactive", model="", effort="")
    assert (found["project"], found["agent"], found["model"]) == (project, "codex", "")
    assert set(found) == {"project", "person", "email", "run", "machine", "role", "agent",
                          "model", "effort", "day"}
    assert 20260101 < found["day"] < 99991231


def test_shell_and_python_give_codex_the_same_settings():
    for fast in ("off", "on", "none", ""):
        shell = subprocess.run(
            ["bash", "-c", f'. "{HARNESS / "run_context.sh"}"; factory_policy_codex_args "$1"',
             "x", fast], capture_output=True, text=True, check=True).stdout
        assert shell.split() == run_policy.codex_arguments(fast)


def _window(tmux_log, role):
    return next(line for line in tmux_log.read_text().splitlines() if f"-n {role}" in line)


def test_a_lane_is_refused_before_it_starts_and_an_allowed_one_records_its_rules(
        tmp_path, rules):
    env = rules()
    root, _, tmux_log, launch = _ignite_and_launcher(
        tmp_path, "Start under rules.", {"FACTORY_CONFIG": env["FACTORY_CONFIG"]})

    rules(**REFUSE)
    refused = launch("coder", "--model", "big")
    assert refused.returncode == run_policy.REFUSED
    assert "no_big_models" in refused.stderr and "Big models are off" in refused.stderr
    assert "remediation: change what you start" in refused.stderr
    assert "-n coder" not in tmux_log.read_text()

    rules()
    assert launch("coder", "--model", "small").returncode == 0
    assert NO_FAST in _window(tmux_log, "coder")
    row = read_chain(root / "tmux-lanes" / "coder-launch.jsonl")[-1]["run_policy"]
    assert (row["version"], row["digest"], row["fast"]) == (7, "sha256:" + "ab" * 32, "off")
    asked = rules.asked()[-1]
    assert [call["tool_name"] for call in asked] == [run_policy.START, run_policy.FAST]
    assert asked[0]["tool_input"]["role"] == "coder"
    assert asked[0]["tool_input"]["agent"] == "codex"
    assert asked[0]["tool_input"]["model"] == "small"

    rules(**FAST_RULE)
    assert launch("tester").returncode == 0
    assert FAST in _window(tmux_log, "tester")


CONFIGURED = ['model="big"', 'model_reasoning_effort="low"']


@pytest.mark.parametrize("turn, config, effort", [
    ({"effort": "high"}, [], "high"),
    ({"effort": "high"}, CONFIGURED, "high"),
    ({"effort": ""}, CONFIGURED, "low"),
    ({"effort": ""}, [], ""),
    ({}, CONFIGURED, "low"),
    ({}, [], None),
])
def test_a_restarted_lane_is_asked_about_on_what_it_restarts_on(
        tmp_path, rules, turn, config, effort):
    """An older launch record says no effort, so nor does this one: the turn record does."""
    operator, root, env, tmux_log = ordinary_message_fixture(tmp_path)
    env["FACTORY_CONFIG"] = rules(**FAST_RULE)["FACTORY_CONFIG"]
    made = json.loads((root / "harness.json").read_text())
    keep(root, run_policy.configured(env))
    (root / "harness.json").write_text(json.dumps(
        {**made, **json.loads((root / "harness.json").read_text())}))
    lane = tmp_path / "standalone-coder"
    subprocess.run(["git", "init", "-q", "-b", "main", str(lane)], check=True)
    launches = root / "tmux-lanes"
    launches.mkdir()
    (launches / "coder-thread-id").write_text(SESSION % 1 + "\n")
    (launches / "coder-turn.json").write_text(json.dumps({
        "schema_version": "factory-lane-turn/1", "agent": "codex-interactive",
        "model": "big", **turn, "extra": [], "persistent": True}))
    (launches / "coder-launch.jsonl").write_text(json.dumps({
        "schema_version": "factory-tmux-lane-launch/1", "status": "active", "run_id": "r1",
        "role": "coder", "agent": "codex-interactive", "mode": "launch", "persistent": True,
        "model": "big", "model_config": config, "repository": str(lane),
        **hosted_codex_restart_fields(launches)}) + "\n")

    run(["bash", str(HARNESS / "tmux_lane_message.sh"), "r1", "validator", "coder", "status",
         "--runs", str(root.parent)], operator, env)

    restart = next(line for line in tmux_log.read_text().splitlines() if "codex resume" in line)
    assert "big" in restart
    if effort is None:
        # Nothing says what it runs on, so it comes back, and no rule can give it Fast.
        assert NO_FAST in restart and not (tmp_path / "rules/asked.jsonl").exists()
        return
    assert FAST in restart
    told = re.findall(r'model_reasoning_effort=\W*(\w+)', restart)
    assert (told or [""])[-1] == effort  # Codex takes the last one it is given
    asked = [call["tool_input"] for call in rules.asked()[-1]]
    assert [(facts["model"], facts["effort"]) for facts in asked] == [("big", effort)] * 2


@pytest.mark.parametrize("began, goes_on", [
    ("claude-opus-5-5", "claude-opus-5-5"), ("claude-fable-5-2", "claude-fable-5-2"),
    ("", model_settings.CLAUDE_MODEL), ("opus", None)])
def test_a_claude_lane_restarts_only_on_a_model_its_record_settles(tmp_path, began, goes_on):
    operator, root, env, tmux_log = ordinary_message_fixture(tmp_path)
    made = json.loads((root / "harness.json").read_text())
    keep(root, None)
    (root / "harness.json").write_text(json.dumps(
        {**made, **json.loads((root / "harness.json").read_text())}))
    lane = tmp_path / "standalone-coder"
    subprocess.run(["git", "init", "-q", "-b", "main", str(lane)], check=True)
    launches = root / "tmux-lanes"
    launches.mkdir()
    (launches / "coder-thread-id").write_text(SESSION % 1 + "\n")
    (launches / "coder-turn.json").write_text(json.dumps({
        "schema_version": "factory-lane-turn/1", "agent": "claude", "model": began,
        "effort": "", "billing": "plan", "env_file": "", "extra": [], "persistent": True}))
    (launches / "coder-launch.jsonl").write_text(json.dumps({
        "schema_version": "factory-tmux-lane-launch/1", "status": "active", "run_id": "r1",
        "role": "coder", "agent": "claude", "mode": "launch", "model": began,
        "persistent": True, "repository": str(lane),
        **hosted_codex_restart_fields(launches)}) + "\n")

    ran = subprocess.run(
        ["bash", str(HARNESS / "tmux_lane_message.sh"), "r1", "validator", "coder", "status",
         "--runs", str(root.parent)], cwd=operator, env=env, capture_output=True, text=True)

    started = tmux_log.read_text() if tmux_log.exists() else ""
    if goes_on is None:
        assert ran.returncode and "does not say which Claude model" in ran.stderr
        assert model_settings.CLAUDE_MODEL in ran.stderr and SESSION % 1 not in started
    else:
        # The stand-in terminal runs nothing, so what it was given to run is the evidence.
        [restart] = [line for line in started.splitlines() if SESSION % 1 in line]
        assert re.findall(r"--model\W+([\w-]+)", restart) == [goes_on]


SAME = {"agent": "codex", "model": "", "effort": ""}
OTHER = {**SAME, "model": "big"}
SESSION = "01890000-0000-7000-8000-00000000000%d"


class Seat:
    """A run's Validator, with only the evidence a test gives it."""

    def __init__(self, root, monkeypatch, env):
        self.root = root
        (root / "validator").mkdir(parents=True)
        monkeypatch.setenv("FACTORY_CONFIG", env["FACTORY_CONFIG"])
        keep(root, run_policy.configured(env))

    def judge(self, chosen):
        return run_record._coordinator_policy(
            self.root, {"repository": str(self.root)}, "validator", chosen)

    def is_new(self, chosen):
        """The rules refuse this selection, so it starts only as a restart."""
        try:
            self.judge(chosen)
        except run_policy.PolicyRefusal:
            return True
        return False

    def session(self, number):
        (self.root / "validator-session-id").write_text(SESSION % number + "\n")

    def register(self, pid=4242):
        (self.root / "validator-process.json").write_text(json.dumps({
            "schema": "factory-worker-process/1", "slot": "validator",
            "worker": {"pid": pid, "started": "Thu Dec 31 12:00:00 2026", "command": "codex"}}))

    def record(self, state, chosen, prior=None):
        choices = {role: chosen for role in model_settings.ROLES}
        run_record._record_coordinator_starts(
            self.root, state, choices, {"validator": run_policy.Decision()},
            {"validator": prior})


@pytest.fixture
def seat(tmp_path, rules, monkeypatch):
    return Seat(tmp_path / "r1", monkeypatch, rules(**REFUSE))


def test_a_confirmed_start_comes_back_and_another_selection_is_a_new_choice(seat):
    assert seat.is_new(SAME)
    seat.session(1)
    seat.record("planned", SAME)
    seat.register()
    seat.record("started", SAME)
    assert not seat.is_new(SAME)
    assert seat.judge(SAME).fast == "off"
    assert seat.is_new(OTHER)
    # Its conversation is what identifies it: another one is a new start, and so is none.
    seat.register(pid=5000)
    assert not seat.is_new(SAME)
    seat.session(2)
    assert seat.is_new(SAME)
    (seat.root / "validator-session-id").unlink()
    assert seat.is_new(SAME)


def test_a_conversation_learned_late_is_bound_once_to_the_start_that_opened_it(seat):
    seat.register()
    seat.record("started", SAME)
    assert not seat.is_new(SAME)  # The very worker that was confirmed is the last to register.
    seat.session(1)
    log = seat.root / run_record.START_LOG
    before = log.read_text()
    assert not seat.is_new(SAME)
    assert log.read_text() == before  # A start that is only judged may yet be refused.
    seat.record("planned", SAME)
    seat.record("planned", SAME)
    rows = [json.loads(line) for line in log.read_text().splitlines()]
    assert [(row["state"], row["session"]) for row in rows] == [
        ("started", None), ("bound", SESSION % 1), ("planned", SESSION % 1),
        ("planned", SESSION % 1)]
    # From now on only that conversation counts, whichever worker is there.
    seat.register(pid=5000)
    assert not seat.is_new(SAME)
    seat.session(2)
    assert seat.is_new(SAME)


@pytest.mark.parametrize("later", ["no conversation", "a conversation"])
def test_a_newer_start_that_was_never_confirmed_does_not_inherit(seat, later):
    seat.register()
    seat.record("started", SAME)
    seat.record("planned", SAME)
    seat.register(pid=5000)  # The newer window registered; its start was never confirmed.
    if later == "a conversation":
        seat.session(1)
    assert seat.is_new(SAME)
    (seat.root / "validator-process.json").unlink()
    assert seat.is_new(SAME)
    assert "bound" not in (seat.root / run_record.START_LOG).read_text()


def test_a_newer_unconfirmed_start_does_not_change_what_a_known_conversation_began_with(seat):
    seat.session(1)
    seat.register()
    seat.record("started", SAME)
    seat.record("planned", OTHER)
    seat.register(pid=5000)  # The newer window registered; its start was never confirmed.
    assert not seat.is_new(SAME) and seat.is_new(OTHER)
    seat.session(2)
    assert seat.is_new(SAME) and seat.is_new(OTHER)


@pytest.mark.parametrize("forge", [
    lambda row: {**row, "worker": {"pid": 5000, "started": "another"}},
    lambda row: {**row, "session": None},
    lambda row: {**row, "choices": {role: OTHER for role in model_settings.ROLES}},
])
def test_a_binding_that_does_not_fit_its_start_spoils_the_record(seat, forge):
    seat.register()
    seat.record("started", SAME)
    seat.session(1)
    seat.record("planned", SAME)
    assert not seat.is_new(SAME)
    log = seat.root / run_record.START_LOG
    started, bound, _ = log.read_text().splitlines()
    log.write_text(started + "\n" + json.dumps(forge(json.loads(bound))) + "\n")
    assert seat.is_new(SAME) and seat.is_new(OTHER)
    # Twice is as wrong as wrongly.
    log.write_text("\n".join([started, bound, bound]) + "\n")
    assert seat.is_new(SAME)


def test_a_start_that_was_planned_and_never_registered_proves_nothing(seat):
    seat.record("planned", SAME)
    seat.record("started", SAME)  # No process of its own: nothing is confirmed.
    assert seat.is_new(SAME)
    # What an earlier start left behind does not confirm this one.
    seat.register()
    seat.record("started", SAME, prior=run_record._process_worker(seat.root, "validator"))
    assert seat.is_new(SAME)
    # Nor does a failed change of selection replace what did start.
    seat.record("started", SAME)
    seat.record("planned", OTHER)
    assert not seat.is_new(SAME) and seat.is_new(OTHER)


@pytest.mark.parametrize("spoil", [
    lambda line: "not json",
    lambda line: line[: len(line) // 2],
    lambda line: "[]",
    lambda line: json.dumps({**json.loads(line), "role": "coder"}),
    lambda line: json.dumps({**json.loads(line), "state": "maybe"}),
    lambda line: json.dumps({**json.loads(line), "worker": None}),
    lambda line: json.dumps({**json.loads(line), "session": 7}),
    lambda line: json.dumps({**json.loads(line), "choices": {"validator": SAME}}),
    lambda line: json.dumps({**json.loads(line), "schema_version": "another/1"}),
])
def test_a_spoiled_record_is_never_permission(seat, spoil):
    seat.register()
    seat.record("started", SAME)
    assert not seat.is_new(SAME)
    log = seat.root / run_record.START_LOG
    # Even beside a good row: what the record says is then not known.
    log.write_text(log.read_text() + spoil(log.read_text().strip()) + "\n")
    assert seat.is_new(SAME) and seat.is_new(OTHER)


def test_a_run_from_before_these_records_keeps_the_selection_its_launcher_names(seat):
    current = (seat.root / "harness.json").read_text()
    (seat.root / "harness.json").write_text(json.dumps(OLDER))
    launcher = seat.root / "validator" / "launch-0001.sh"
    launcher.write_text("#!/bin/sh\nexec env -i FACTORY_VALIDATOR_AGENT=codex "
                        "FACTORY_VALIDATOR_MODEL= FACTORY_VALIDATOR_EFFORT= codex\n")
    os.utime(launcher, (1000, 1000))
    assert seat.is_new(SAME)  # Written, and never seen to run.
    (seat.root / "validator-process.json").write_text("{}")
    assert seat.is_new(SAME)
    seat.register()
    assert not seat.is_new(SAME) and seat.is_new(OTHER)
    # A later attempt that never registered does not speak for the one that did.
    later = seat.root / "validator" / "launch-0002.sh"
    later.write_text(launcher.read_text().replace("MODEL=", "MODEL=big"))
    registered = (seat.root / "validator-process.json").stat().st_mtime
    os.utime(later, (registered + 5, registered + 5))
    assert not seat.is_new(SAME) and seat.is_new(OTHER)
    # A run that records its starts and has none has lost them. Its launcher proves nothing.
    (seat.root / "harness.json").write_text(current)
    assert seat.is_new(SAME)
    (seat.root / "harness.json").unlink()
    assert seat.is_new(SAME)


def test_a_started_run_comes_back_without_a_readable_configuration(seat, rules):
    (rules.folder / "config.toml").write_text("[run_rules\n")
    with pytest.raises(ValueError):  # A new run has nothing to come back on.
        run_record._coordinator_choices(seat.root)
    seat.record("planned", OTHER)
    with pytest.raises(ValueError):
        run_record._coordinator_choices(seat.root)
    seat.register()
    seat.record("started", OTHER)
    choices = run_record._coordinator_choices(seat.root)
    assert choices["validator"] == OTHER
    decision = seat.judge(choices["validator"])
    assert decision.fast == "off" and not decision.warning  # Its own rules are still there.
    lose_both(seat.root)
    decision = seat.judge(choices["validator"])
    assert decision.fast == "off" and "cannot be read" in decision.warning


def test_a_coordinator_starts_on_what_the_rules_settle_and_is_recorded(tmp_path, rules):
    env = rules()
    root, _, _, _ = _ignite_and_launcher(
        tmp_path, "Start coordinators under rules.", {"FACTORY_CONFIG": env["FACTORY_CONFIG"]})
    launchers = [path.read_text() for path in (root / "validator").glob("launch-*.sh")]
    assert launchers and all(
        " ".join(run_policy.codex_arguments("off")) in " ".join(shlex.split(text))
        for text in launchers)
    # An earlier Factory's launcher is read by these three names, so they must stay in it.
    assert all(f"FACTORY_VALIDATOR_{field}=" in text
               for text in launchers for field in ("AGENT", "MODEL", "EFFORT"))
    assert run_policy.held_to(root, {}) == {
        "file": str(rules.folder / "answers.json"), "engine": str(rules.folder / "engine")}
    rows = [json.loads(line) for line in (root / run_record.START_LOG).read_text().splitlines()]
    assert {(row["state"], row["role"], row["policy"]["version"], row["policy"]["fast"])
            for row in rows} == {("planned", "validator", 7, "off"),
                                 ("planned", "orchestrator", 7, "off")}


def test_a_refused_coordinator_opens_no_window(tmp_path, rules):
    env = rules(**REFUSE)
    with pytest.raises(AssertionError, match="no_big_models"):
        _ignite_and_launcher(tmp_path, "Refused.", {"FACTORY_CONFIG": env["FACTORY_CONFIG"]})
    log = tmp_path / "tmux.log"
    assert not log.exists() or "-n validator" not in log.read_text()


@pytest.mark.parametrize("reason", [None, "it proves the scheduler free of deadlock"])
def test_a_coordinator_for_exceptional_jobs_needs_the_run_s_reason(
        tmp_path, rules, monkeypatch, reason):
    """The Validator is started by another path than a lane, and the same reason covers both."""
    seat = Seat(tmp_path / "r1", monkeypatch, rules())
    record = json.loads((seat.root / "harness.json").read_text())
    (seat.root / "harness.json").write_text(json.dumps({**record, run_policy.EXCEPTIONAL: reason}))
    fable = {"agent": "claude", "model": "claude-fable-5-2", "effort": ""}
    if reason:
        assert seat.judge(fable)
    else:
        with pytest.raises(run_policy.PolicyRefusal, match="exceptional"):
            seat.judge(fable)
    assert seat.judge({**fable, "model": model_settings.CLAUDE_MODEL})


def test_an_old_run_goes_on_with_what_it_started_and_starts_no_exceptional_model(seat, rules):
    rules()
    (seat.root / "harness.json").write_text(json.dumps(OLDER))
    fable = {"agent": "claude", "model": "claude-fable-5-2", "effort": ""}
    opus = {**fable, "model": model_settings.CLAUDE_MODEL}
    seat.register()
    seat.record("started", opus)
    assert not seat.is_new(opus) and seat.is_new(fable)
    seat.record("started", fable)
    assert not seat.is_new(fable)
    # Known to have started, and the settings that say what it is can have changed since.
    short = {**fable, "model": "opus"}
    seat.record("started", short)
    with pytest.raises(run_policy.PolicyRefusal, match="does not say which"):
        seat.judge(short)


def test_the_lane_launcher_starts_no_exceptional_model_without_a_reason(tmp_path):
    root, _, tmux_log, launch = _ignite_and_launcher(tmp_path, "An ordinary job.", {})
    record = json.loads((root / "harness.json").read_text())
    del record[run_policy.EXCEPTIONAL]
    for given in ({run_policy.EXCEPTIONAL: None}, {run_policy.EXCEPTIONAL: " "}, {}):
        (root / "harness.json").chmod(0o600)
        (root / "harness.json").write_text(json.dumps({**record, **given}))
        for model in ("claude-fable-5-2", "opus", "best"):
            refused = launch("coder", "--agent", "claude", "--model", model)
            assert refused.returncode == run_policy.REFUSED, refused.stderr
            assert "created without a reason" in refused.stderr
    assert "-n coder" not in tmux_log.read_text()


def test_a_run_keeps_the_reason_it_was_given_for_an_exceptional_model(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    source = tmp_path / "source"
    source.mkdir()
    for args in (["init", "-q"], ["-c", "user.name=t", "-c", "user.email=t@example.com",
                                  "commit", "-q", "--allow-empty", "-m", "start"]):
        subprocess.run(["git", "-C", str(source), *args], check=True)
    runs = tmp_path / "runs"
    with pytest.raises(ValueError, match="reason"):
        run_record.create(runs, "blank", source, b"A job.", exceptional="  ")
    plain = run_record.create(runs, "plain", source, b"A job.")
    special = run_record.create(runs, "special", source, b"A proof.", exceptional="It is a proof.")
    assert [json.loads((root / "harness.json").read_text())[run_policy.EXCEPTIONAL]
            for root in (plain, special)] == [None, "It is a proof."]
