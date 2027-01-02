"""Ask the operator's rules engine whether a run may start, and whether it may use Fast.

The rules, and the program that judges them, belong to the operator. This module describes a
start, asks, and holds the start to the answer; it reads no rule itself. ``[run_rules]`` in the
operator's configuration names both:

    [run_rules]
    file = "/path/to/runs.yaml"
    engine = "signet-eval"        # the default: found on PATH

``FACTORY_RUN_RULES`` and ``FACTORY_RUN_RULES_ENGINE`` name them instead, and outrank the file,
for whoever packages Factory for others. A run keeps the names it was created with, in
``run-rules.json``, whose digest its ``harness.json`` holds. So all its seats and lanes answer
to one file, none depends on the environment that starts it, and losing either part is seen.

The engine is run as ``ENGINE judge --rules FILE`` with two questions on stdin, in the
signet-judge/1 protocol: ``factory.run.start`` and ``factory.run.fast``. Both answers come
from the same bytes, whose version and digest go into the start's record.

The invariants:

* Without rules nothing here applies, and nothing extra runs.
* With it, a start needs an explicit "allow", and Fast is on only when a rule says so.
* No usable answer is a refusal: an engine or a file that went missing is not permission.
* Only a start is judged. A running session is never touched, and one that ended is restarted
  on what it is known to have begun with, so neither new rules nor a broken file strands work.
* A refusal names the rule, its version and its reason, and what to do about it.

The facts are what this machine says about itself. They scope settings; they do not prove who
somebody is, and whoever can edit the operator's files can edit the rules.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import importlib
import json
import os
import pwd
import re
import shutil
import socket
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

model_settings = (importlib.import_module("harness.model_settings") if __package__
                  else importlib.import_module("model_settings"))

SCHEMA = "factory-run-policy/1"
PROTOCOL = "signet-judge/1"
START, FAST = "factory.run.start", "factory.run.fast"
REFUSED = 77
TIMEOUT = 10
KEPT, KEPT_SCHEMA = "run-rules.json", "factory-run-rules/1"
LEGACY_RUN, RUN = "factory-harness/3", "factory-harness/4"
EXCEPTIONAL = "exceptional_job"  # harness.json: why the job is exceptional, or null
ENGINE, RULES_ENV = "signet-eval", "FACTORY_RUN_RULES"
# What a start is known by. Launchers pass a function that finds it, called only when rules
# are configured: a machine without them runs nothing extra.
Facts = Mapping[str, Any]


class PolicyRefusal(ValueError):
    """A start the rules do not allow, with the way on."""

    def __init__(self, message: str, remediation: str) -> None:
        super().__init__(message)
        self.remediation = remediation

    def __str__(self) -> str:
        return f"{self.args[0]}; {self.remediation}"


class NoAnswer(ValueError):
    """The engine gave nothing this module can act on."""


@dataclass(frozen=True)
class Decision:
    """What was settled for one start. ``fast`` is "" when no rules are configured."""

    fast: str = ""
    version: int | None = None
    digest: str = ""
    rules: tuple[str, ...] = ()
    warning: str = ""

    def record(self) -> dict[str, Any]:
        return {"schema_version": SCHEMA, "version": self.version, "digest": self.digest or None,
                "fast": self.fast or None, "rules": list(self.rules),
                "warning": self.warning or None}


def _git(arguments: list[str], environ: Mapping[str, str]) -> str:
    """One configuration value. Reading configuration runs nothing the repository names."""

    env = {key: environ[key] for key in ("HOME", "PATH", "XDG_CONFIG_HOME") if key in environ}
    try:
        result = subprocess.run(["git", *arguments], capture_output=True, text=True, timeout=10,
                                env=env, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def facts(*, run: str, repository: Path | None, role: str, agent: str, model: str,
          effort: str, environ: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Every fact a rule may use, always all of them: one that is not known is empty."""

    env = os.environ if environ is None else environ
    try:
        person = pwd.getpwuid(os.getuid()).pw_name
    except KeyError:
        person = ""
    project = ""
    if repository is not None:
        origin = _git(["-C", str(repository), "config", "--local", "--get", "remote.origin.url"],
                      env)
        named = re.search(r"([^/:\s]+)/([^/:\s]+?)(?:\.git)?/?$", origin)
        project = f"{named[1]}/{named[2]}" if named else repository.name
    return {
        "project": project, "person": person,
        "email": _git(["config", "--global", "--get", "user.email"], env),
        "run": run, "machine": socket.gethostname().split(".", 1)[0], "role": role,
        # One provider under two spellings is one agent to a rule.
        "agent": "codex" if agent == "codex-interactive" else agent,
        "model": model, "effort": effort,
        # 20300131, so that a rule can end on a day: param_lt(day, 20300201).
        "day": int(dt.date.today().strftime("%Y%m%d")),
    }


def configured(environ: Mapping[str, str] | None = None) -> dict[str, str] | None:
    """The rules file and the engine a new run is held to, or None without rules."""

    env = os.environ if environ is None else environ
    if RULES_ENV in env:
        named = {"file": env[RULES_ENV], "engine": env.get(f"{RULES_ENV}_ENGINE", ENGINE)}
        if not all(value.strip() and "\0" not in value for value in named.values()):
            raise ValueError(f"{RULES_ENV} and {RULES_ENV}_ENGINE must not be empty")
    else:
        section = model_settings.configuration(env).get("run_rules")
        if section is None:
            return None
        named = {"engine": ENGINE, **section}
    engine = os.path.expanduser(named["engine"])
    return {"file": os.path.abspath(os.path.expanduser(named["file"])),
            "engine": shutil.which(engine, path=env.get("PATH")) or engine}


def _digest(content: bytes) -> str:
    return "sha256:" + hashlib.sha256(content).hexdigest()


def retained(run: str, named: Mapping[str, str] | None) -> tuple[bytes, str]:
    """What a new run keeps of the rules it is held to, None included, and its digest."""

    content = (json.dumps({"schema_version": KEPT_SCHEMA, "run_id": run, "rules": named},
                          indent=2) + "\n").encode()
    return content, _digest(content)


def generation(root: Path) -> dict[str, Any]:
    """The run's own record, once it says which generation of run it describes.

    ``schema_version`` says so, and the Factory build that made the run has to say the same.
    Generation 4 is created with its rules and start records, so one without them lost them.
    Generation 3 is from before either, and its first runs from before builds were named.
    Anything else is unknown: an error."""

    record = root / "harness.json"
    document = json.loads(record.read_text(encoding="utf-8"))
    if not isinstance(document, dict) or document.get("run_id") != root.name:
        raise ValueError(f"{record} does not name this run")
    build, schema = document.get("factory_version"), document.get("schema_version")
    named = isinstance(build, dict) and build.get("harness_schema") == schema
    if not (schema in (LEGACY_RUN, RUN) and named
            or schema == LEGACY_RUN and "factory_version" not in document):
        raise ValueError(f"{record} does not say which generation of Factory made this run")
    return document


def held_to(root: Path, environ: Mapping[str, str] | None = None) -> dict[str, str] | None:
    """The rules the run at ``root`` was created with, or None where it was created with none.

    A run that keeps its rules has the file and its digest, and both must be there and agree.
    One from before has neither, and is held to what is configured now. Any other state means
    its rules are not known: an error."""

    document = generation(root)
    try:
        content = (root / KEPT).read_bytes()
    except FileNotFoundError:
        content = None
    if document["schema_version"] == LEGACY_RUN and "run_rules" not in document and content is None:
        return configured(environ)
    if (document["schema_version"] != RUN or content is None
            or document.get("run_rules") != _digest(content)):
        raise ValueError(f"the run's own record of its rules, {root / KEPT}, is incomplete")
    kept = json.loads(content)
    named = kept["rules"] if isinstance(kept, dict) and kept.keys() == {
        "schema_version", "run_id", "rules"} else {}
    if (named is not None and not (
            isinstance(named, dict) and named.keys() == {"file", "engine"}
            and all(isinstance(value, str) and value.strip() for value in named.values()))
            or (kept["schema_version"], kept["run_id"]) != (KEPT_SCHEMA, root.name)):
        raise ValueError(f"the run's own record of its rules, {root / KEPT}, is not one "
                         "this Factory knows")
    return named


def _ask(named: Mapping[str, str], known: Facts, environ: Mapping[str, str]) -> dict[str, Any]:
    engine = shutil.which(named["engine"], path=environ.get("PATH"))
    if engine is None:
        raise NoAnswer(f"the rules engine {named['engine']!r} is not installed here")
    question = json.dumps({"calls": [{"tool_name": name, "tool_input": dict(known)}
                                     for name in (START, FAST)]})
    try:
        result = subprocess.run(
            [engine, "judge", "--rules", named["file"]], input=question,
            capture_output=True, text=True, timeout=TIMEOUT, check=False)
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError) as error:
        raise NoAnswer(f"the rules engine did not answer ({type(error).__name__})") from error
    if result.returncode:
        why = " ".join(result.stderr.split())[:400]
        raise NoAnswer(why or f"the rules engine stopped with exit code {result.returncode}")
    try:
        return _read_reply(json.loads(result.stdout))
    except (ValueError, KeyError, TypeError, RecursionError) as error:
        raise NoAnswer("the rules engine answered in a form this Factory does not know"
                       ) from error


def _read_reply(reply: Any) -> dict[str, Any]:
    """The reply as it stands: a field of another type is not converted, it is not a reply."""

    version, digest = reply["rules"]["version"], reply["rules"]["sha256"]
    start, fast = reply["answers"]
    if (reply["schema"] != PROTOCOL or type(version) is not int or version < 0
            or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)):
        raise ValueError("not a reply")
    answers = {}
    for name, answer in ((START, start), (FAST, fast)):
        rule, reason = answer["rule"], answer["reason"]
        if (answer["tool_name"] != name or answer["decision"] not in ("allow", "deny", "ask")
                or any(text is not None and (not isinstance(text, str) or not text.strip())
                       for text in (rule, reason))):
            raise ValueError("not an answer")
        answers[name] = (answer["decision"], rule or "", reason or "no reason given")
    return {"version": version, "digest": f"sha256:{digest}", "answers": answers}


def decide(find: Callable[[], Facts], *, resume: bool = False,
           rules: Callable[[], Mapping[str, str] | None] | None = None,
           environ: Mapping[str, str] | None = None) -> Decision:
    """Judge one start by ``rules``, or by what is configured, or raise PolicyRefusal.

    ``resume`` restarts what is known to have started before, on the selection it had. Whatever
    cannot be read then, the names of the rules, the facts or the answer, costs it Fast and no
    more. The same failure stops a new start."""

    env = os.environ if environ is None else environ
    try:
        settings = rules() if rules else configured(env)
    except (OSError, ValueError) as error:
        why = f"which run rules apply cannot be read: {error}"
        if resume:
            return Decision(fast="off", warning=why)
        raise PolicyRefusal(f"{why}, so nothing starts", "put it right and start again"
                            ) from error
    if settings is None:
        return Decision()
    try:
        known = find()
        reply = _ask(settings, known, env)
    except (OSError, ValueError, KeyError, TypeError) as error:
        if resume:
            return Decision(fast="off", warning=str(error))
        raise PolicyRefusal(
            f"the run rules gave no answer, so nothing starts: {error}",
            f"put {settings['file']} and its engine, {settings['engine']}, right and start again",
        ) from error
    decision, rule, reason = reply["answers"][START]
    if decision != "allow" and not resume:
        by = f"rule {rule!r}" if rule else "their default"
        raise PolicyRefusal(
            f"run rules v{reply['version']} refuse {known['role'] or 'this'} on "
            f"{known['model'] or 'its default model'} for {known['project'] or known['run']} "
            f"({by}: {reason})",
            f"change what you start, or have whoever keeps {settings['file']} allow it",
        )
    fast, fast_rule, _ = reply["answers"][FAST]
    return Decision(
        # Fast costs more, so a default is not enough: a rule has to allow it.
        "on" if fast == "allow" and fast_rule else "off",
        reply["version"], reply["digest"], tuple(name for name in (rule, fast_rule) if name),
    )


def require_reason(root: Path, agent: str, model: str, *, restart: bool = False) -> None:
    """Refuse a model kept for exceptional jobs, unless the run has its reason.

    The reason is part of the run's task record, so it is given once, before the work, and stays
    with the run. A record that has none, for whatever cause, gives no permission, and that
    includes a run from before reasons were kept. ``restart`` says that exactly this selection is
    known to have started: it comes back, but only under a name that still means the same model."""

    if restart and model_settings.settled(agent, model):
        return
    why = model_settings.needs_reason(agent, model)
    reason = generation(root).get(EXCEPTIONAL) if why else None
    if why and not (isinstance(reason, str) and reason.strip()):
        raise PolicyRefusal(
            f"{why}, and this run was created without a reason",
            f"name {model_settings.CLAUDE_MODEL} instead, or create the run for that job with "
            '--exceptional "why it needs this model"')


def codex_arguments(fast: str) -> list[str]:
    """Codex's own settings for ``fast``, given last so no configuration file outranks them.

    The feature switch gates the paid tier; the tier itself is pinned too, because an
    operator's file may name one that the switch does not cover. Ultrafast, a faster tier, is
    off either way: a rule that allows Fast says nothing of it. A Codex without it ignores that."""

    given = {"off": ("features.fast_mode=false", "service_tier=default"),
             "on": ("features.fast_mode=true", "service_tier=fast")}.get(fast)
    if given is None:
        return []
    return [word for setting in (*given, "features.ultrafast_mode=false")
            for word in ("-c", setting)]


def claude_environment(fast: str) -> dict[str, str]:
    return {"CLAUDE_CODE_DISABLE_FAST_MODE": "1"} if fast == "off" else {}


def _repository(root: Path) -> Path | None:
    named = generation(root).get("repository")
    return Path(named) if isinstance(named, str) and named else None


def main(argv: list[str] | None = None) -> int:
    """Two lines for a launcher: Fast and the record, or the refusal and the way on."""

    parser = argparse.ArgumentParser(prog="run_policy.py", description=__doc__.splitlines()[0])
    parser.add_argument("--runs", required=True)
    parser.add_argument("--run", required=True)
    for field in ("role", "agent", "model"):
        parser.add_argument(f"--{field}", default="")
    parser.add_argument("--effort", help="empty for the agent's own default; a restart leaves "
                        "it out when no record says, and then has no Fast")
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args(argv)
    root = Path(args.runs) / args.run

    def find() -> Facts:
        if args.resume and args.effort is None:
            raise ValueError("no record says which effort this lane runs on")
        return facts(run=args.run, repository=_repository(root), role=args.role,
                     agent=args.agent, model=args.model, effort=args.effort or "")

    try:
        decision = decide(find, resume=args.resume, rules=lambda: held_to(root))
        require_reason(root, args.agent, args.model, restart=args.resume)
    except PolicyRefusal as refusal:
        print("\n".join(" ".join(part.split()) for part in (refusal.args[0], refusal.remediation)))
        return REFUSED
    if decision.warning:
        print(f"run-policy: warning: {decision.warning}", file=sys.stderr)
    print(f"{decision.fast or 'none'}\n"
          f"{json.dumps(decision.record(), sort_keys=True, separators=(',', ':'))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
