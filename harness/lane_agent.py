#!/usr/bin/env python3
"""lane_agent — the agents a tmux author lane can run, their sign-in preflight, and the wrapper
every lane process runs under.

The invariant: **a lane is never started on an agent that would sit on a login screen, and every
lane process leaves an exit record the lane watchdog reads without trusting the agent's output.**
The msg-r2 run lost hours to an author agent that fell back to an interactive sign-in, and lanes
that finished sat idle because nothing recorded that they had ended
(docs/practices/lessons-msg-r2-2026-10.md §3-§4).

  describe   one agent's launch shape as NUL-terminated fields, for tmux_lane.sh: executable,
             prompt delivery (stdin or argv), whether it needs a terminal, and whether it is
             metered by construction.
  preflight  check one agent's sign-in non-interactively: stdin closed, bounded time, run under
             the exact scrubbed environment the lane gets. Exit 0 when signed in; exit 77 with
             the exact remediation command when it is not, or when the check itself waits for
             input (that is the login screen the lane would have sat on); exit 69 when the
             program itself exits 69: it is not available here, whatever its sign-in.
  codex-model  the model selection of the operator's own ``$CODEX_HOME/config.toml`` when no
             model was named: the model, then one ``key=value`` override per field. A lane
             loads that whole configuration itself; this is read so the launch record names
             the model the lane ran and a resume runs the same.
  host-path  the command search path inherited by native lanes and their hooks.
  environment  the lane's dependency-cache variables and runtime directories, validated, as
             NUL-terminated fields for tmux_lane.sh and tmux_lane_message.sh: the Codex shell
             policy that sets them, the lane PATH, the launch record, the prompt notice and
             the shell-quoted NAME=VALUE assignments.
  run        run one lane process. It tees the output to the lane log (a terminal agent keeps
             the terminal instead), and when the process ends, including when the watchdog
             stops it with SIGTERM, appends one exit record to the lane's exits journal.

Agents are named here once, with whether each is metered by construction; tests hold this list
and ``tmux_lane.sh``'s case list equal. No model is named here: a lane runs the model the
operator names (``--model``), or else the one the agent's own CLI configuration selects.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime
import functools
import hashlib
import json
import os
import pathlib
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

_HARNESS_ROOT = str(pathlib.Path(__file__).resolve().parent)
if _HARNESS_ROOT not in sys.path:
    sys.path.insert(0, _HARNESS_ROOT)
import trusted_start  # noqa: E402

#: How this program starts, and what is the provider's alone (harness/trusted_start.py).
PROVIDER_ENV = trusted_start.PROVIDER_ENV
TRUSTED_STARTUP = trusted_start.TRUSTED_STARTUP
provider_environment = trusted_start.provider_environment


if __name__ == "__main__":
    # As a program the wrapper is trusted and runs outside any lane's boundary, in the lane's
    # clone. Only absolute import-path entries are kept: a relative one (the empty entry, or
    # the placeholder an editable install leaves) is read against the working directory,
    # where the lane can write, and a module found there would run out here.
    sys.path[:] = [entry for entry in sys.path if os.path.isabs(entry)]

import agents  # noqa: E402  (harness/agents.py, the harness registry)
import agy_billing  # noqa: E402
import dash_status  # noqa: E402
import machine_invocation  # noqa: E402
import model_settings  # noqa: E402
import validator_boundary  # noqa: E402

EXIT_SCHEMA = "factory-lane-exit/1"
REFUSED = 77
# A plan lane whose harness announced API billing is stopped at once with this code.
BILLING_REFUSED = 78
#: How much of a native program's output before its session starts is kept in the lane log.
STARTUP_LOG_LIMIT = 256 * 1024
# A prompt passed as one argv element must fit the smallest per-argument limit we run on
# (Linux MAX_ARG_STRLEN is 128 KiB); a larger prompt is refused, never truncated.
MAX_ARGV_PROMPT = 128 * 1024 - 1
# macOS sun_path is 104 bytes including the terminator. An interactive Codex whose IPC socket
# path is longer cannot bind it and falls back to its login onboarding (the msg-r2 failure).
MAX_SOCKET_PATH = 103
CODEX_SOCKET = "ipc/ipc.sock"
# Optional sidecar I/O is never an ordinary lifecycle gate.
_MACHINE_OBSERVATION_WAIT = 0.5


class PreflightRefused(RuntimeError):
    """The agent is not signed in, or its sign-in check would wait for a person."""

    def __init__(self, message: str, remediation: str) -> None:
        super().__init__(message)
        self.remediation = remediation


class AgentUnavailable(PreflightRefused):
    """The program on PATH says it is not available here. Nothing is known of its sign-in."""


@dataclass(frozen=True)
class Agent:
    name: str
    executable: str
    # "stdin" (the Codex session wrapper feeds it), "argv" (last argument) or "terminal" (typed
    # into the native session once the program reports it started).
    prompt_via: str
    terminal: bool  # a TUI that needs the pane's terminal; its output is not teed
    auth: str  # which sign-in check applies
    # Bills per use whatever the operator says: a lane on it refuses to launch without a
    # per-round spend cap (tmux_lane.sh). The operator marks any other launch with --metered.
    metered: bool = False


AGENTS: Mapping[str, Agent] = {
    # `codex exec`, non-interactive. No author lane is launched on this entry any more: the
    # launcher runs the lane agent `codex` as `codex-interactive` (tmux_lane.sh). It still
    # answers for the name where an older record or a caller uses it.
    "codex": Agent("codex", "codex", "stdin", False, "codex-login"),
    # Codex's own interactive session, hosted like Claude Code on a terminal the wrapper
    # owns. Its first message is its launch argument; later ones go through `codex queue`.
    "codex-interactive": Agent("codex-interactive", "codex", "terminal", False, "codex-login"),
    # `codex exec --oss` on a model the local Ollama server already has.
    "codex-ollama": Agent("codex-ollama", "codex", "stdin", False, "ollama-model", metered=True),
    # Cursor's agent CLI, interactive, hosted like Claude Code on a terminal the wrapper owns:
    # `agent --workspace <lane> [--model <m>]`, with no approval flag of any kind. Never `-p`.
    "cursor-agent": Agent("cursor-agent", "cursor-agent", "terminal", False, "cursor-status"),
    # Claude Code: the operator's own interactive session on a terminal the lane wrapper owns
    # (harness/native_session.py), signed in to their subscription. Never print mode, never an
    # API key. ``terminal`` stays False: the wrapper, not the pane, holds the program's terminal.
    "claude": Agent("claude", "claude", "terminal", False, "claude-plan"),
    # Claude Code on a model the local Ollama server serves (GLM): the Ollama plan.
    "claude-ollama": Agent("claude-ollama", "claude", "terminal", False, "ollama-server"),
    # Harnesses whose headless turn comes from the registry (harness/agents.py): any of them may
    # hold any seat. Each runs on the operator's signed-in plan unless launched --metered, and its
    # check proves that sign-in the way the harness itself reports it, never a credential value.
    # Antigravity, interactive, hosted like Claude Code on a terminal the wrapper owns. Its
    # first message is given at launch; nothing is typed after. Never `--print`.
    "agy": Agent("agy", "agy", "terminal", False, "agy-plan"),
    # Muse Code, interactive, hosted like Claude Code on a terminal the wrapper owns. Its
    # first message is its launch argument; later ones are typed. Never `muse exec`.
    "muse": Agent("muse", "muse", "terminal", False, "muse-usage"),
    # Pi, hosted through its RPC mode on a model server of this machine. Never `--print`.
    "pi": Agent("pi", "pi", "terminal", False, "pi-local"),
    # prime-agent bills OpenRouter per use by construction; it has no plan to sign in to.
    "prime-agent": Agent("prime-agent", "prime-agent", "argv", False, "registry", metered=True),
}


#: Lanes that stay resident and take later messages into the same native process.
PERSISTENT_AGENTS = frozenset({"claude", "claude-ollama", "cursor-agent", "muse", "agy", "pi",
                               "codex-interactive"})
#: Of those, the ones hosted as a native terminal session rather than a stream: each
#: reports its own lifecycle through hooks the wrapper adds beside the operator's.
NATIVE_TERMINAL_AGENTS = PERSISTENT_AGENTS


def agent(name: str) -> Agent:
    try:
        return AGENTS[name]
    except KeyError:
        raise PreflightRefused(
            f"unknown lane agent {name!r}", f"choose one of: {', '.join(AGENTS)}"
        ) from None


# -- model families and seats --------------------------------------------------------------------

# The Coder and the Tester run different model families wherever the operator has configured more
# than one (SOFTWARE-FACTORY.md "Across the lanes"; DOCTRINE-KERNEL E1, I19). A named model says
# its family by its name, and a name no prefix recognizes says nothing (a custom provider can serve
# anything under any name). With no model named, an agent that runs only its own vendor's models
# says it, unless the operator's Codex config routes it to another provider.
MODEL_FAMILIES = (
    ("claude", "anthropic"), ("opus", "anthropic"), ("sonnet", "anthropic"),
    ("haiku", "anthropic"), ("fable", "anthropic"),
    ("gpt", "openai"), ("codex", "openai"), ("sol", "openai"),
    ("gemini", "google"), ("argon", "google"),
    ("grok", "xai"), ("composer", "cursor"), ("glm", "zhipu"),
    ("qwen", "alibaba"), ("swift-qwen", "alibaba"), ("deepseek", "deepseek"),
    ("kimi", "moonshot"), ("llama", "meta"), ("muse", "meta"),
)
AGENT_FAMILIES = {
    "codex": "openai", "codex-interactive": "openai", "claude": "anthropic",
    "muse": "meta",
}
SEATS = "lane-seats.json"
SEATED_ROLES = {"coder": "tester", "tester": "coder"}


def model_family(agent_name: str, model: str, *, custom_provider: bool = False) -> str:
    """The family a lane's model belongs to, or "" when nothing says reliably."""
    if model:
        name = model.lower().rsplit("/", 1)[-1]
        return next((family for prefix, family in MODEL_FAMILIES if name.startswith(prefix)), "")
    return "" if custom_provider else AGENT_FAMILIES.get(agent_name, "")


def lane_family(agent_name: str, model: str, codex_home: pathlib.Path | None) -> str:
    """The family of what the lane will actually run. A Codex lane with no named model runs the
    operator's Codex config, model and provider both, so that config decides."""
    if model or agent_name not in ("codex", "codex-interactive") or codex_home is None:
        return model_family(agent_name, model)
    configured, overrides = codex_model_selection(codex_home)
    custom = any(o.startswith("model_provider=") and o != 'model_provider="openai"'
                 for o in overrides)
    return model_family(agent_name, configured, custom_provider=custom)


def validate_agy_model(model: object) -> str:
    """Validate one literal native model selection, from either settings or argv."""
    if not isinstance(model, str) or (model and (
        model != model.strip() or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/() -]*", model)
    )):
        raise ValueError("Agy model is not a valid model name")
    return model


def agy_model_selection(operator_home: pathlib.Path) -> str:
    """Snapshot Agy's selected model, never infer a vendor from its client name.

    The launcher passes this exact selection to both the seat claim and native argv,
    so a later settings edit cannot silently change the admitted model on resume.
    Missing selection remains unknown; malformed configuration is not a default.
    """
    path = operator_home / ".gemini" / "antigravity-cli" / "settings.json"
    if not path.exists():
        return ""
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("Agy settings must be an object")
    return validate_agy_model(value.get("model", ""))


def _started(pid: object) -> str:
    """The start time of a running process, or "" when there is none. A PID alone can be reused
    by an unrelated process; a PID with its start time names one process."""
    if not isinstance(pid, (int, str)):
        return ""
    try:
        number = int(pid)
    except ValueError:
        return ""
    if number <= 0:
        return ""
    # ps renders the start time in the caller's timezone and locale; pin both, so every launcher
    # reads the same text for the same process.
    try:
        probe = subprocess.run(["ps", "-o", "lstart=", "-p", str(number)], capture_output=True,
                               text=True, check=False,
                               env={**os.environ, "TZ": "UTC", "LC_ALL": "C", "LANG": "C"})
    except OSError:
        # A macOS sandbox refuses to exec ps, which is setuid root, and a minimal image may
        # not have it. The kernel still answers.
        return _kernel_started(number)
    text = probe.stdout.strip()
    return text if probe.returncode == 0 and text != "-" else ""


_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _kernel_started(pid: int) -> str:
    """The start time ``ps -o lstart=`` prints under TZ=UTC and LC_ALL=C, read from the kernel,
    or "" when there is no such process or the kernel will not say."""
    seconds = None
    if sys.platform == "darwin":
        import ctypes
        import ctypes.util

        libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
        mib = (ctypes.c_int * 4)(1, 14, 1, pid)  # CTL_KERN, KERN_PROC, KERN_PROC_PID
        info = ctypes.create_string_buffer(1024)  # struct kinfo_proc is 648 bytes
        size = ctypes.c_size_t(len(info))
        if libc.sysctl(mib, 4, info, ctypes.byref(size), None, ctypes.c_size_t(0)) == 0 \
                and size.value:
            # kp_proc.p_starttime.tv_sec, the field ps prints, opens the structure.
            seconds = int.from_bytes(info.raw[:8], sys.byteorder, signed=True)
    elif sys.platform.startswith("linux"):
        try:
            fields = pathlib.Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()
            boot = next(int(line.split()[1])
                        for line in pathlib.Path("/proc/stat").read_text().splitlines()
                        if line.startswith("btime "))
            # Field 22, starttime, in clock ticks after boot; procps computes lstart the same way.
            seconds = boot + int(fields[19]) // os.sysconf("SC_CLK_TCK")
        except (OSError, ValueError, IndexError, StopIteration):
            return ""
    if seconds is None or seconds <= 0:
        return ""  # an exiting process can read as the epoch: that is no start time
    at = datetime.datetime.fromtimestamp(seconds, datetime.UTC)
    return (f"{_DAYS[at.weekday()]} {_MONTHS[at.month - 1]} {at.day:2d} "
            f"{at:%H:%M:%S} {at.year}")


def _launching(entry: dict[str, object] | None) -> bool:
    return bool(entry and entry.get("status") == "pending" and entry.get("pid_start")
                and _started(entry.get("pid")) == entry.get("pid_start"))


def _settled(entry: dict[str, object] | None) -> dict[str, object] | None:
    """A pending seat whose launch is gone falls back to the seat it would have replaced."""
    if entry and entry.get("status") == "pending" and not _launching(entry):
        return entry.get("previous")  # type: ignore[return-value]
    return entry


def _seed_from_launches(root: pathlib.Path) -> dict[str, object]:
    """A run launched before the seat file existed: each role's seat is its latest active launch
    (not a qualify probe), by recorded time and then journal order. Two latest launches at the same
    time with different families, or a launch whose record cannot say its family, seed an unknown
    family, so the next claim needs a gap rather than a guess."""
    latest: dict[str, list[dict[str, object]]] = {}
    for journal in sorted(root.glob("*-launch.jsonl")):
        for line in journal.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            role = row.get("role")
            if row.get("status") != "active" or row.get("mode") != "launch" \
                    or role not in SEATED_ROLES:
                continue
            ts = str(row.get("ts", ""))
            best = latest.get(role)
            if not best or ts > str(best[0].get("ts", "")):
                latest[role] = [row]
            elif ts == str(best[0].get("ts", "")):
                best.append(row)
    seats: dict[str, object] = {}
    for role, rows in latest.items():
        families = set()
        for row in rows:
            agent_name, model = str(row.get("agent") or ""), str(row.get("model") or "")
            # A codex-interactive record made before the launcher carried the operator's
            # configured model into it names no model.
            config = row.get("model_config")
            overrides = [str(o) for o in config] if isinstance(config, list) else []
            custom = (agent_name == "codex-interactive" and not model) or any(
                o.startswith("model_provider=") and o != 'model_provider="openai"'
                for o in overrides)
            families.add(model_family(agent_name, model, custom_provider=custom))
        row = rows[-1]
        family = families.pop() if len(families) == 1 else ""
        seats[role] = {"slot": row.get("slot"), "agent": row.get("agent"),
                       "model": row.get("model"), "family": family or None,
                       "status": "active", "seeded": True, "ts": row.get("ts"),
                       "previous": None}
    return seats


def _locked_seats(root: pathlib.Path):
    import contextlib
    import fcntl

    @contextlib.contextmanager
    def held():
        root.mkdir(parents=True, exist_ok=True)
        with open(root / (SEATS + ".lock"), "a", encoding="utf-8") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            path = root / SEATS
            seats = (json.loads(path.read_text(encoding="utf-8")) if path.is_file()
                     else _seed_from_launches(root))
            yield seats
            tmp = root / (SEATS + ".tmp")
            tmp.write_text(json.dumps(seats, sort_keys=True, indent=1) + "\n", encoding="utf-8")
            os.replace(tmp, path)

    return held()


def claim_seat(root: pathlib.Path, *, role: str, slot: str, agent_name: str, model: str,
               codex_home: pathlib.Path | None, gap: str, pid: int) -> dict[str, object]:
    """Record the operator's selection and take this role's seat, atomically.
    One seated launch runs at a time: while either seat is pending in a live launch, every other
    claim is refused, so no lane is admitted against a launch that may still fail. Model-family
    metadata describes the selection; it never approves it or overrides the operator. Separate
    repositories, prompts and sessions provide the Coder/Tester boundary.
    """
    model_settings.require_native_model(agent_name, model)
    family = lane_family(agent_name, model, codex_home)
    other = SEATED_ROLES[role]
    with _locked_seats(root) as seats:
        for name in SEATED_ROLES:
            if _launching(seats.get(name)):
                busy = seats[name]
                raise SystemExit(
                    f"tmux-lane: the {name} launch {busy.get('slot')} is still starting; launch "
                    "again once it has started or failed"
                )
            seats[name] = _settled(seats.get(name))
        peer = seats.get(other)
        theirs = (peer or {}).get("family") or ""
        # Older records guessed Google for unnamed Agy even when its selected model
        # was OpenAI/Anthropic. Current operator settings cannot prove that old choice.
        if peer and peer.get("agent") == "agy" and not peer.get("model"):
            theirs = ""
        record: dict[str, object] = {"family": family or None}
        if peer is None:
            tier = "no-peer" if family else "unknown-family"
        else:
            record.update(other_role=other, other_slot=peer.get("slot"),
                          other_family=theirs or None)
            tier = ("unknown-family" if not (family and theirs)
                    else "cross-family" if family != theirs else "same-family")
        record["tier"] = tier
        if gap:
            record["independence_gap"] = gap
        seats[role] = {"slot": slot, "agent": agent_name, "model": model,
                       "family": family or None, "status": "pending", "pid": pid,
                       "pid_start": _started(pid), "ts": _now(), "previous": seats.get(role)}
    return record


def confirm_seat(root: pathlib.Path, *, role: str, slot: str) -> None:
    """The lane is running: its pending seat becomes the role's seat."""
    with _locked_seats(root) as seats:
        entry = seats.get(role)
        if not entry or entry.get("slot") != slot or entry.get("status") != "pending":
            raise SystemExit(f"tmux-lane: the {role} seat is not {slot}'s to confirm")
        entry.update(status="active", previous=None)


# -- preflight -----------------------------------------------------------------------------------


Runner = Callable[..., subprocess.CompletedProcess[str]]


def _status(argv: Sequence[str], *, timeout: float, runner: Runner, remediation: str,
            label: str, env: Mapping[str, str] | None = None,
            cwd: pathlib.Path | None = None, prepared_env: bool = False,
            ) -> subprocess.CompletedProcess[str]:
    # ``env``: the environment the check is about. Without it the runner uses this process's
    # own, which is the lane's when a launcher runs this under the lane's environment.
    # ``cwd``: where the check runs, when it must be somewhere in particular.
    extra: dict[str, Any] = {} if env is None else {
        "env": dict(env) if prepared_env else provider_environment(env),
    }
    if env is None and (any(os.environ.get(name) == value
                            for name, value in TRUSTED_STARTUP.items())
                        or any(name in os.environ for name in trusted_start.OTEL_ENV)):
        # The provider's own command is not given this helper's start-up isolation.
        extra["env"] = provider_environment(os.environ)
    if cwd is not None:
        extra["cwd"] = str(cwd)
    try:
        result = runner(
            list(argv),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="surrogateescape",  # so that what it printed can't hide its exit code
            timeout=timeout,
            check=False,
            **extra,
        )
    except subprocess.TimeoutExpired:
        raise PreflightRefused(
            f"the {label} sign-in check did not answer within {timeout:g}s with stdin closed: "
            "it is waiting for an interactive step, so the lane would sit on a login screen",
            remediation,
        ) from None
    except OSError as error:
        raise PreflightRefused(
            f"the {label} CLI could not be run ({error})",
            f"install {argv[0]} and put it on PATH",
        ) from None
    if result.returncode == os.EX_UNAVAILABLE:
        # A packaged run stands a program that only says this in for each agent it was not set
        # up with. Read as an answer about the sign-in, it sent a signed-in operator to log in.
        # Its words are for the terminal (tmux_lane.sh records only the refusal), and scrubbed.
        said = dash_status.scrub(result.stderr.strip() or result.stdout.strip())
        raise AgentUnavailable(
            f"the {label} CLI ended with {result.returncode}" + (f": {said}" if said else ""),
            "make that agent available to the run, or choose another for this lane; "
            "this is not about its account",
        )
    for printed in (result.stdout, result.stderr):
        # Any other answer is read, a model list among them: one that isn't UTF-8 is refused.
        (printed or "").encode("utf-8", "surrogateescape").decode("utf-8")
    return result



GROK_CATALOG_ROW = re.compile(r"\s+[-*] (\S+)(?: \(default\))?")


def native_catalog_ids(name: str, result: subprocess.CompletedProcess[str]) -> set[str]:
    if name == "agy":
        return {line.split("\t", 1)[0].strip() for line in result.stdout.splitlines()
                if "\t" in line}
    if name == "cursor-agent":
        # Cursor lists `<id> - <name>`; Grok Build under that name lists `  - <id>`.
        listed = (GROK_CATALOG_ROW.fullmatch(line) or line.split(" - ", 1)
                  for line in result.stdout.splitlines())
        return {row[1] if isinstance(row, re.Match) else row[0].strip() for row in listed
                if isinstance(row, re.Match) or len(row) == 2}
    raise ValueError(f"no native catalog parser for {name}")


def native_catalog_choices(name: str, ids: set[str]) -> list[str]:
    """Bound the safe, native IDs disclosed to the operator; never disclose raw catalog text."""
    choices = []
    for item in sorted(ids):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}", item):
            continue
        try:
            model_settings.require_native_model(name, item)
        except ValueError:
            continue
        choices.append(item)
        if len(choices) == 16:
            break
    return choices


def require_catalog_model(name: str, model: str, result: subprocess.CompletedProcess[str]) -> None:
    """Check an exact native model ID from the CLI's own successful listing."""
    ids = native_catalog_ids(name, result)
    if result.returncode or model not in ids:
        choices = native_catalog_choices(name, ids) if result.returncode == 0 else []
        available = ", ".join(choices) if choices else "none verified"
        raise PreflightRefused(
            f"{name} does not list exact model {model!r}; no model was substituted "
            f"(listed native choices: {available})",
            f"run {name} models and explicitly select an available native model",
        )


def _agy_plan_child_env(environ: Mapping[str, str], cwd: pathlib.Path | None) -> dict[str, str]:
    # Carried provider settings can override ambient names. Expand exactly once,
    # then filter and inspect the same final environment given to the native child.
    env = agy_billing.plan_environment(provider_environment(environ))
    route = agy_billing.inspect_plan_routes(env, cwd=cwd)
    if route.state == "incompatible":
        raise PreflightRefused(agy_billing.mismatch(route), agy_billing.REMEDIATION)
    return env


def probe_native_catalog(name: str, executable: str, *,
                         environ: Mapping[str, str], cwd: pathlib.Path | None,
                         timeout: float = 20, runner: Runner = subprocess.run,
                         ) -> subprocess.CompletedProcess[str]:
    """The same bounded provider listing for startup and explicit diagnostics."""
    try:
        return _status(
            [executable, "models"], timeout=timeout, runner=runner,
            remediation=f"check {name} models", label=f"{name} models",
            env=_agy_plan_child_env(environ, cwd) if name == "agy" else environ, cwd=cwd,
            prepared_env=name == "agy",
        )
    except UnicodeError:
        raise PreflightRefused(
            f"{name} models output was not valid UTF-8", f"check {name} models",
        ) from None


def verify_native_catalog(name: str, model: str, executable: str, *,
                          environ: Mapping[str, str], cwd: pathlib.Path | None,
                          timeout: float = 20, runner: Runner = subprocess.run) -> None:
    """Perform the catalog probe with no prompt or model turn, using the exact seat executable."""
    if not model or name not in {"agy", "cursor-agent"}:
        return
    result = probe_native_catalog(name, executable, environ=environ, cwd=cwd,
                                  timeout=timeout, runner=runner)
    require_catalog_model(name, model, result)


def preflight(
    name: str,
    *,
    environ: Mapping[str, str],
    timeout: float = 20.0,
    runner: Runner = subprocess.run,
    billing: str = "plan",
    model: str = "",
    executable: str = "",
    boundary_record: object = None,
    boundary_role: str = "",
    cwd: pathlib.Path | None = None,
    control: Sequence[pathlib.Path] = (),
) -> str:
    """Return how sign-in was established, or raise PreflightRefused with the exact fix. A plan
    lane (the default) must be signed in to the operator's plan, not to a per-use API key.

    With ``boundary_record`` (a hosted lane under the kernel boundary) the provider's own
    account command runs inside that boundary, in ``cwd``: its start-up is the provider's
    code, and no run of it for a bounded lane is left outside. The boundary is first held
    to what a hosted lane needs of it (``protocol_host.confinement``, with the lane's
    ``control`` directories when given), here as everywhere."""

    try:
        model_settings.require_native_model(name, model)
    except ValueError as error:
        raise PreflightRefused(str(error), "select the model's own native harness") from None
    chosen = agent(name)
    if executable:
        if name not in {"agy", "cursor-agent"} or not pathlib.Path(executable).is_absolute():
            raise PreflightRefused("invalid selected native executable",
                                   "resolve the dedicated executable on the lane PATH")
        chosen = dataclasses.replace(chosen, executable=executable)
    if name in agents.HOSTED_DIALECTS:
        # A hosted session has no guard and no custody (protocol_host). Where one is required
        # the lane is refused as such, before the provider's own account command is run.
        import protocol_host

        try:
            protocol_host.refuse_guarded(environ, dialect=name,
                                         boundary=boundary_record is not None)
        except protocol_host.GuardRequired as error:
            raise PreflightRefused(
                str(error), "choose an agent with a qualified guard for this lane "
                "(harness/agents.py describe)") from None
    if chosen.auth == "codex-login":
        home = environ.get("CODEX_HOME") or str(pathlib.Path(environ.get("HOME", "~")) / ".codex")
        quoted = shlex.quote(home)
        remediation = (
            f"CODEX_HOME={quoted} codex login --device-auth   "
            f"(or, with an API key: printenv OPENAI_API_KEY | CODEX_HOME={quoted} "
            "codex login --with-api-key)"
        )
        if chosen.terminal:
            socket = pathlib.Path(home) / CODEX_SOCKET
            if len(str(socket).encode("utf-8")) > MAX_SOCKET_PATH:
                raise PreflightRefused(
                    f"interactive Codex cannot bind {socket} ({len(str(socket))} bytes; the "
                    f"limit is {MAX_SOCKET_PATH}) and would fall back to its login screen",
                    "use --agent codex (codex exec), or set CODEX_HOME to a shorter path",
                )
        result = _status(
            [chosen.executable, "login", "status"],
            timeout=timeout, runner=runner, remediation=remediation, label="Codex",
        )
        if result.returncode != 0:
            import author_config

            # Preserve the sign-in classification, but never record the diagnostic itself.
            said = [dash_status.scrub(line[:1000]) for line in
                    (result.stdout + result.stderr).strip().splitlines()[:20]]
            command = f"`{chosen.executable} login status`"
            failure = f"{command} ended with {result.returncode}"
            where = author_config.codex_location(result.stderr or result.stdout)
            inspect = f"run {command} yourself to see the full error"
            if "not logged in" not in " ".join(said).lower():
                raise PreflightRefused(
                    f"{failure} without saying whether Codex is signed in "
                    f"for CODEX_HOME={home}{where}",
                    inspect,
                )
            raise PreflightRefused(
                f"Codex is not signed in for CODEX_HOME={home}. {failure}{where}",
                f"{remediation}. To see why, {inspect}",
            )
        if billing == "plan" and agents.codex_bills_key(result.stdout + result.stderr):
            raise PreflightRefused(
                f"Codex is signed in with an API key for CODEX_HOME={home}, not the ChatGPT plan",
                f"CODEX_HOME={quoted} codex login --device-auth   (or launch the lane --metered)",
            )
        return "codex-login-status"
    if chosen.auth == "cursor-status":
        remediation = ("cursor-agent login (once, as this user; or use its own configured key)")
        result = _status(
            [chosen.executable, "status", "--format", "json"],
            timeout=timeout, runner=runner, remediation=remediation, label="cursor-agent",
        )
        try:
            document: object = json.loads(result.stdout)
        except json.JSONDecodeError:
            document = None
        if not isinstance(document, dict) or result.returncode != 0:
            import grok_build

            if grok_build.identify(chosen.executable, environ) == "grok":
                # Grok Build has no such report: its model list says whether it is signed in.
                listed = probe_native_catalog(name, chosen.executable, environ=environ, cwd=cwd,
                                              timeout=timeout, runner=runner)
                if listed.returncode or "not authenticated" in listed.stdout + listed.stderr:
                    raise PreflightRefused("cursor-agent is Grok Build and is not signed in",
                                           "cursor-agent login (once, as this user)")
                if model:
                    require_catalog_model(name, model, listed)
                return "grok-build-models"
            raise PreflightRefused(
                "cursor-agent status did not report a readable sign-in state", remediation
            )
        if document.get("isAuthenticated") is not True:
            raise PreflightRefused(
                f"cursor-agent is not signed in (status: {str(document.get('status'))[:40]})",
                remediation,
            )
        verify_native_catalog(name, model, chosen.executable, environ=environ, cwd=cwd,
                              timeout=timeout, runner=runner)
        return "cursor-agent-status"
    if chosen.auth == "claude-plan":
        import native_session

        if billing == "metered":
            raise PreflightRefused(
                "Claude Code runs only on the operator's signed-in subscription; it has no "
                "metered launch", "launch the lane without --metered")

        launcher: native_session.Launcher | None
        try:
            launcher = native_session.resolve_launcher(environ, executable=chosen.executable)
        except ValueError as error:
            if environ.get(native_session.LAUNCHER_ENV, "").strip():
                # A launcher the operator named and that cannot be run is theirs to fix.
                raise PreflightRefused(
                    str(error), f"set {native_session.LAUNCHER_ENV} to the command you start "
                    "Claude Code with, or put claude on PATH") from None
            # No launcher and no `claude` found in this environment. The check below still
            # asks by name, in this same environment, so a program that really is missing
            # is refused there with its fix, and never answered for from another PATH.
            launcher = None
        program = launcher.path if launcher is not None else chosen.executable
        remediation = "claude auth login   (once, as this user, with the Claude subscription)"
        # In the environment the lane will run in, not whatever this process inherited:
        # another PATH or profile could answer for a different program or account.
        result = _status([program, "auth", "status", "--json"], timeout=timeout,
                         runner=runner, remediation=remediation, label="Claude Code",
                         env=environ)
        try:
            document = json.loads(result.stdout)
        except json.JSONDecodeError:
            document = None
        if not isinstance(document, dict) or document.get("loggedIn") is not True:
            raise PreflightRefused("Claude Code is not signed in", remediation)
        if billing == "plan" and agents.claude_bills_key(document):
            raise PreflightRefused(
                f"Claude Code would bill an API key ({document.get('apiKeySource')}), "
                "not the plan",
                "unset the key for the lane, or launch it --metered with a spend cap",
            )
        return f"claude-plan:{document.get('authMethod')}"
    if chosen.auth == "ollama-server":
        remediation = ("start the Ollama server (`ollama serve`) and `ollama signin` for "
                       ":cloud models")
        result = _status([chosen.executable, "--version"], timeout=timeout, runner=runner,
                         remediation="install Claude Code", label="Claude Code")
        if result.returncode != 0:
            raise PreflightRefused("Claude Code is not runnable", "install Claude Code")
        try:
            with urllib.request.urlopen(f"{agents.OLLAMA_BASE_URL}/api/version",
                                        timeout=timeout) as response:
                json.load(response)
        except (OSError, ValueError) as error:
            raise PreflightRefused(f"the Ollama server does not answer ({error})",
                                   remediation) from None
        return "ollama-server-answers"
    if chosen.auth == "agy-plan":
        remediation = "agy login   (once, as this user, with the intended native Google account)"
        if billing == "metered":
            raise PreflightRefused("Agy hosted sessions are native plan-only",
                                   "launch the lane without --metered")
        env = _agy_plan_child_env(environ, cwd)

        def native_check(arguments: list[str], label: str) -> subprocess.CompletedProcess[str]:
            check = [chosen.executable, *arguments]
            if boundary_record is not None:
                import protocol_host

                try:
                    check = protocol_host.confined_argv(
                        check, boundary_record, boundary_role, cwd or pathlib.Path.cwd(),
                        control)
                except protocol_host.BoundaryUnusable as error:
                    raise PreflightRefused(
                        str(error), "supply a boundary contract and digest that validate for "
                        "this lane") from None
            return _status(check, timeout=timeout, runner=runner, remediation=remediation,
                           label=label, env=env, cwd=cwd, prepared_env=True)

        status = native_check(["login", "--status"], "agy login status")
        if status.returncode != 0:
            raise PreflightRefused("agy is not signed in", remediation)
        active_route = agy_billing.status_route(status.stdout + "\n" + status.stderr)
        if active_route.state == "incompatible":
            raise PreflightRefused(agy_billing.mismatch(active_route), agy_billing.REMEDIATION)
        if model:
            require_catalog_model(name, model, native_check(["models"], "agy models"))
        # Login and the model catalog do not identify a commercial seat or its remaining quota.
        return agy_billing.SIGNED_IN
    if chosen.auth == "muse-usage":
        # Muse's own account command says whether it is signed in ("no model turn", by its
        # help). Its sign-in file is never opened here.
        remediation = "muse login   (once, as this user; META_API_KEY would bill the API instead)"
        if environ.get("META_API_KEY"):
            raise PreflightRefused("META_API_KEY would override Muse's account sign-in",
                                   "unset it for the lane, or launch it --metered")
        result = _status([chosen.executable, "usage"], timeout=timeout, runner=runner,
                         remediation="install Muse Code", label="muse", env=environ)
        if result.returncode != 0:
            raise PreflightRefused("muse usage did not report a signed-in account", remediation)
        return "muse-usage"
    if chosen.auth == "pi-local":
        # No account and no bill: what must hold is that the model is served by this machine
        # and that its server is up with that model, which Pi would only find out mid-turn.
        if billing == "metered":
            raise PreflightRefused("a pi lane runs on a local model server and is never billed",
                                   "launch the lane without --metered")
        result = _status([chosen.executable, "--version"], timeout=timeout, runner=runner,
                         remediation="install Pi and put `pi` on PATH", label="Pi", env=environ)
        if result.returncode != 0:
            raise PreflightRefused("Pi is not runnable", "install Pi and put `pi` on PATH")
        return pi_server(environ, model, timeout=timeout)
    if chosen.auth == "registry":
        _status([chosen.executable, "--version"], timeout=timeout, runner=runner,
                remediation=f"install {chosen.executable} and sign it in as this user",
                label=chosen.name)
        return "registry-cli-runs"
    # codex-ollama: the local Ollama server answers for the model (harness/model_availability.sh
    # has already run `ollama show`); Codex's --oss mode uses no ChatGPT sign-in. ollama.com
    # sign-in for a :cloud model has no non-interactive status command to check.
    return "ollama-model-available"


def pi_server(environ: Mapping[str, str], model: str, *, timeout: float = 20) -> str:
    """Ask the local server that Pi would use whether it serves this model, as Pi would ask."""

    remediation = (f"start the local server that Pi's {agents.pi_directory(environ)}/models.json "
                   "names for this model, then try again")
    try:
        found = agents.pi_endpoint(environ, model)
    except ValueError as error:
        raise PreflightRefused(str(error), "name a model of a local server in Pi's "
                               "models.json") from None
    asked = urllib.request.Request(f"{found.url}/models", headers=dict(found.headers))
    try:
        # No proxy: the address is this machine's own.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(asked, timeout=timeout) as response:
            served = [item["id"] for item in json.load(response)["data"]]
    except urllib.error.HTTPError as error:
        if error.code in (401, 403) and found.by_command:
            return "pi-local-server-wants-a-key-only-pi-has"  # it is up; Pi runs the command
        raise PreflightRefused(f"the model server at {found.url} answers {error.code} when asked "
                               "for its models", remediation) from None
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise PreflightRefused(f"the model server at {found.url} does not answer ({error})",
                               remediation) from None
    if agents.pi_model(model)[1] not in served:
        raise PreflightRefused(f"the model server at {found.url} serves "
                               f"{', '.join(map(str, served)) or 'nothing'}, not {model}",
                               remediation)
    return "pi-local-server-answers"


# -- codex model ---------------------------------------------------------------------------------

# The keys of a Codex config.toml that choose the model. They are read so a launch record names
# the model a lane ran and a resume runs the same; the lane itself loads the operator's whole
# configuration, with nothing ignored.
CODEX_MODEL_KEYS = (
    "model",
    "model_provider",
    "model_reasoning_effort",
    "model_reasoning_summary",
    "model_verbosity",
)


def _toml_value(value: object) -> str:
    """A TOML literal for one value, as ``codex -c key=value`` parses it."""

    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value)  # a JSON string is a valid TOML basic string
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(
            f"{json.dumps(str(key))} = {_toml_value(item)}" for key, item in value.items()
        ) + "}"
    raise ValueError(f"cannot carry a {type(value).__name__} Codex setting into a lane")


def codex_model_selection(codex_home: pathlib.Path) -> tuple[str, list[str]]:
    """The model the operator's Codex config selects, and the ``-c`` overrides that select it.

    ``("", [])`` when the config names none: the lane then runs whatever Codex itself defaults
    to, which is also what the operator's own ``codex`` would run. A legacy ``profile`` key
    layers that profile's model keys over the top-level ones, as Codex does."""

    path = codex_home / "config.toml"
    if not path.is_file():
        return "", []
    try:
        document = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise ValueError(f"{path} is not readable TOML: {error}") from None
    chosen = {key: document[key] for key in CODEX_MODEL_KEYS if key in document}
    profile = document.get("profile")
    profiles = document.get("profiles")
    if isinstance(profile, str) and isinstance(profiles, dict) and isinstance(
        profiles.get(profile), dict
    ):
        chosen.update({key: profiles[profile][key] for key in CODEX_MODEL_KEYS
                       if key in profiles[profile]})
    overrides = [f"{key}={_toml_value(value)}" for key, value in chosen.items()]
    provider = chosen.get("model_provider")
    providers = document.get("model_providers")
    if isinstance(provider, str) and isinstance(providers, dict) and isinstance(
        providers.get(provider), dict
    ):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", provider):
            raise ValueError(f"Codex model_provider {provider!r} is not a bare TOML key")
        overrides.append(f"model_providers.{provider}={_toml_value(providers[provider])}")
    model = chosen.get("model", "")
    return (model if isinstance(model, str) else ""), overrides


# -- run -----------------------------------------------------------------------------------------


def _now() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds")


def _read_prompt(path: pathlib.Path, ceiling: int) -> str:
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | os.O_NONBLOCK)
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode) or not 0 < metadata.st_size <= ceiling:
            raise ValueError(
                f"prompt {path} is not a non-empty regular file of at most {ceiling} bytes"
            )
        raw = b""
        while chunk := os.read(descriptor, min(1024 * 1024, ceiling + 1 - len(raw))):
            raw += chunk
            if len(raw) > ceiling:
                raise ValueError("prompt grew beyond its permitted size")
    finally:
        os.close(descriptor)
    text = raw.decode("utf-8")
    if "\0" in text:
        raise ValueError("prompt contains a NUL byte")
    return text


def _append(path: pathlib.Path, data: bytes) -> None:
    descriptor = os.open(
        path,
        os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0),
        0o600,
    )
    try:
        written = 0
        while written < len(data):
            count = os.write(descriptor, data[written:])
            if count < 1:
                raise OSError("lane log append made no progress")
            written += count
    finally:
        os.close(descriptor)


def record_exit(exits: pathlib.Path, *, slot: str, rc: int, stopped: bool) -> dict[str, object]:
    row: dict[str, object] = {
        "schema_version": EXIT_SCHEMA,
        "ts": _now(),
        "slot": slot,
        "rc": rc,
        "stopped_by_signal": stopped,
    }
    _append(exits, (json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n").encode())
    return row


class _Wake:
    """Signal a tmux wait-for channel on the run's private server, once. tmux keeps a signal no
    one waits for yet, so the launcher may start waiting after the lane signals."""

    def __init__(self, channel: str) -> None:
        self.channel = channel
        self.sent = False

    def __call__(self) -> None:
        if self.sent:
            return
        self.sent = True
        socket = os.environ.get("FACTORY_TMUX_SOCKET")
        try:
            # Not the pane's terminal: a tmux client on one checks TERM, and refuses a terminal
            # type it has no entry for (xterm-ghostty) before it sends anything.
            subprocess.run(
                [
                    os.environ.get("FACTORY_TMUX") or "tmux",
                    *(["-L", socket] if socket else []),
                    "wait-for",
                    "-S",
                    self.channel,
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                check=False,
                timeout=15,
            )
        except (OSError, subprocess.SubprocessError):
            pass  # The launcher's wait times out and reports the seat unregistered.


def _record_session(path: pathlib.Path, session: str) -> None:
    """Write a resumable session id owner-only, atomically, never through a symlink."""

    if not re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z._:-]{7,127}", session):
        return
    temporary = path.with_name(path.name + ".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC
                         | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(session + "\n")
    os.replace(temporary, path)


#: Where an argv harness's oversized turn is placed: the lane's own untracked .git directory,
#: which its sandbox can read and its commits never carry.
BRIEF_DIRECTORY = "factory-brief"


def _verified_prompt(prompt: pathlib.Path, expected_sha256: str) -> str:
    """Verify the bytes read from a retained prompt, and return those very bytes as text."""
    text = _read_prompt(prompt, 64 * 1024 * 1024)
    if expected_sha256 and hashlib.sha256(text.encode("utf-8")).hexdigest() != expected_sha256:
        raise ValueError("retained coordinator prompt changed before native delivery")
    return text


def argv_prompt(prompt: pathlib.Path, workdir: pathlib.Path, *, expected_sha256: str = "") -> str:
    """The argument an argv harness receives: the turn itself, or a pointer to its bytes.

    A turn larger than one argv element can hold is never refused and never sent to another
    agent (founder, 2026-10-18: prompt size is verified on delegation and avoided by reference).
    Its bytes go, unchanged and content-addressed, into ``<lane>/.git/factory-brief/``, and the
    harness is told to read that file in full and check its sha256 first.
    """
    text = _verified_prompt(prompt, expected_sha256)
    raw = text.encode("utf-8")
    if len(raw) <= MAX_ARGV_PROMPT:
        return text
    git_dir = workdir / ".git"
    if not git_dir.is_dir() or git_dir.is_symlink():
        raise ValueError(
            f"prompt is {len(raw)} bytes and {workdir} has no .git directory to hold it"
        )
    digest = hashlib.sha256(raw).hexdigest()
    directory = git_dir / BRIEF_DIRECTORY
    directory.mkdir(mode=0o700, exist_ok=True)
    brief = directory / f"turn-{digest[:16]}.txt"
    descriptor = os.open(
        brief, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600
    )
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    return (
        f"This turn is the file {brief} ({len(raw)} bytes, sha256:{digest}). Read the whole "
        "file now, every line, and check its sha256 before doing anything else. It governs "
        "this lane exactly as if it had been given here. Do not edit or delete it."
    )


def run_lane(
    command: Sequence[str],
    *,
    slot: str,
    log: pathlib.Path,
    exits: pathlib.Path,
    prompt: pathlib.Path | None = None,
    terminal: bool = False,
    env_file: pathlib.Path | None = None,
    session_agent: str = "",
    session_file: pathlib.Path | None = None,
    plan_only: bool = False,
    boundary_record: object = None,
    boundary_role: str = "",
    persistent: bool = False,
    run_root: pathlib.Path | None = None,
    ready: Callable[[], None] | None = None,
    native_dir: pathlib.Path | None = None,
    launch_message_id: str = "",
    coordinator_proof: pathlib.Path | None = None,
    coordinator_proof_sha: str = "",
) -> int:
    """Run one lane process to its end and record that end.

    A persistent Claude lane is a native terminal session (``native_session.py``): the
    operator's own interactive Claude Code on a terminal this wrapper owns, never print mode.
    ``native_dir`` holds its additive hook settings and lifecycle journal; it must be writable
    by the session's own hook commands (default: beside the log).

    ``env_file`` (owner-only ``NAME=value`` lines) adds a harness's named credentials to the
    child's environment, so they never appear on a command line or in the tmux launch string.

    With ``session_agent``, the first session id the harness streams is written to
    ``session_file`` the moment it appears, so a turn the watchdog ends mid-flight can be resumed.
    With ``plan_only``, reject the selected harness's API-routing variables before starting it.
    A later stream announcement of per-use API billing also stops the lane with
    ``BILLING_REFUSED``. Neither check proves containment of credentials in host files or shells.

    ``ready`` is called once: when the lane has published its process receipt, or, when it
    never does, after its exit is recorded. A launcher waits on it to tell a seat that
    registered from one that stopped.
    """

    argv = list(command)
    if argv[:1] == ["--"]:
        argv = argv[1:]
    if not argv:
        raise ValueError("lane command is empty")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", slot):
        raise ValueError("invalid process receipt slot")
    chosen = agents.harness(session_agent) if session_agent else None
    if plan_only:
        if chosen is None:
            raise ValueError("plan-only lane requires a registered session agent")
        chosen.admitted_env("plan")  # Reject harnesses without a subscription route.
    if persistent and (session_agent not in PERSISTENT_AGENTS or terminal
                       or run_root is None or session_file is None or prompt is None):
        raise ValueError("persistent mode requires Claude/Agy, run root, session file and prompt")
    native = persistent and session_agent in NATIVE_TERMINAL_AGENTS
    if (coordinator_proof is not None or coordinator_proof_sha) and not (
            coordinator_proof is not None and coordinator_proof_sha and native
            and session_agent == "claude" and plan_only
            and slot in {"validator", "orchestrator"}):
        raise ValueError("native coordinator proof requires its own plan-only coordinator seat")
    if launch_message_id and not (native and chosen is not None
                                  and chosen.dialect in ("codex", "cursor",
                                                         *agents.HOSTED_DIALECTS)):
        # Never dropped quietly: only these take the message that restarts a session at
        # their start (Codex and Cursor as a launch argument, a hosted Muse, Antigravity or
        # Pi session through its host).
        raise ValueError("--launch-message-id is for a resumed interactive Codex or Cursor "
                         "session, or a hosted Muse, Antigravity or Pi session, only")
    if prompt is not None and not persistent:
        argv.append(argv_prompt(prompt, pathlib.Path.cwd()))
    # What the provider's program is given: never this wrapper's own start-up isolation, and
    # the lane's ``--cache-env`` settings under their own names. Those are the provider's;
    # this wrapper has them only in the one variable they are carried in.
    provider_settings = trusted_start.carried(os.environ)
    child_env = provider_environment(os.environ)
    if session_agent == "agy":
        child_env = agy_billing.plan_environment(child_env)
    if session_agent == "claude":
        # The operator's launcher on their subscription ("unset ANTHROPIC_API_KEY && cl"): no
        # API-billing variable the launching shell happened to export reaches Claude Code,
        # and the lane runs rather than refusing over a variable it can simply not pass on.
        # Only the ambient environment is cleared here, before the lane's own file is read.
        import native_session

        child_env = native_session.child_environment(child_env)
    if env_file is not None:
        if env_file.stat().st_mode & 0o077:
            raise ValueError(f"credential file {env_file} is readable by others")
        named = []
        for line in env_file.read_text(encoding="utf-8").splitlines():
            name, sep, value = line.partition("=")
            if sep and name.isidentifier():
                child_env[name] = value
                named.append(name)
        if session_agent == "claude":
            # A variable in the lane's own file was put there on purpose. One that would
            # bill Claude Code to an API key or point it at another endpoint is not dropped
            # quietly, which would hide the mistake and run a different lane than the one
            # asked for: it stops the lane. Names only; a value is never logged.
            explicit = sorted(name for name in native_session.CLAUDE_API_ENV
                              if name in named and child_env.get(name))
            if explicit:
                raise ValueError(
                    f"credential file {env_file.name} sets API-routing variables for Claude "
                    "Code: " + ", ".join(explicit) + ". Claude Code runs only on the "
                    "operator's subscription and is never given an API key or another "
                    "endpoint")
    if (plan_only or session_agent == "agy") and chosen is not None:
        forbidden = sorted(name for name in chosen.api_env if child_env.get(name))
        if forbidden:
            # Inspect the final environment, including env_file overrides. Never log values.
            raise ValueError("plan-only lane contains API-routing variables: "
                             + ", ".join(forbidden))
    if session_agent == "agy":
        route = agy_billing.inspect_plan_routes(child_env)
        if route.state == "incompatible":
            raise ValueError(agy_billing.mismatch(route))
    child_env = trusted_start.without_otel(child_env)
    # Credentials are judged first, so a contaminated file is named for what it is whatever
    # else is wrong with the request. Then: a Claude lane is a resident native session or
    # nothing.
    if session_agent in NATIVE_TERMINAL_AGENTS and not native:
        raise ValueError(f"{session_agent} runs only as a resident native terminal session; "
                         "print mode is never used")
    native_plan = None
    expected_delivery = None
    expected_prompt_sha = ""
    if native:
        import native_session

        assert run_root is not None
        try:
            found = shutil.which(argv[0], path=child_env.get("PATH"))
            handoff = None
            if coordinator_proof is not None:
                import persistent_lane

                handoff = persistent_lane.read_coordinator_handoff(
                    run_root, slot, coordinator_proof, coordinator_proof_sha,
                )
                if prompt != run_root / slot / "initial-prompt.txt":
                    raise ValueError("invalid retained coordinator prompt path")
                expected_prompt_sha = handoff["prompt_sha256"]
                # Refuse an already changed input before native planning or process creation.
                assert prompt is not None
                _verified_prompt(prompt, expected_prompt_sha)
                launcher = native_session.retained_launcher(handoff.get("launcher"))
            elif session_agent == "claude":
                launcher = native_session.resolve_launcher(child_env, executable=argv[0])
            elif not found:
                raise ValueError(f"{argv[0]} is not on PATH")
            else:
                # claude-ollama talks only to the loopback server its own variables name.
                launcher = native_session.Launcher(argv[0], found)
            # A Coder or Tester is held to its own project in every provider: the same
            # decision, given to each as its own pre-tool hook or permission answer
            # (harness/project_boundary.py). Its scratch folder is already in the project
            # (tmux_lane.sh), kept out of commits.
            import author_config
            import lane_guidance
            import project_boundary

            dialect = chosen.dialect if chosen is not None else "claude"
            guidance = os.environ.get(lane_guidance.ENV, "")
            lane_role = slot.split(".", 1)[0]
            author_bound = None
            pre_tool = None
            grok: dict[str, list[dict[str, Any]]] | None = None
            if dialect == "cursor":
                # Grok Build answers as `cursor-agent` once it is installed over Cursor's CLI.
                # What either needs here wins over the operator's own environment.
                import grok_build

                for variable in grok_build.OVERRIDES:
                    child_env.pop(variable, None)
                child_env.update(grok_build.ENVIRONMENT)
                program = grok_build.identify(launcher.path, child_env)
                if not program and project_boundary.is_author(lane_role):
                    raise grok_build.NotProven(
                        "`cursor-agent --version` names neither Cursor's CLI nor Grok Build, "
                        "and what would hold it to its project is unknown")
                if program == "grok":
                    grok = {}
                    child_env["SHELL"] = grok_build.stand_in_shell(
                        native_dir or log.parent, child_env)
            if project_boundary.is_author(lane_role):
                bound = project_boundary.lane_boundary(
                    pathlib.Path.cwd(), run_root, child_env,
                    lane_servers=author_config.lane_servers(dialect))
                spool = (native_dir or log.parent) / f"{slot}-needs-spool.jsonl"
                author_bound = {"role": lane_role, "project": bound.project,
                                "readable": list(bound.readable), "closed": list(bound.closed),
                                "servers": list(bound.lane_servers),
                                "spool": str(spool)}
                if dialect in ("claude", "codex", "cursor"):
                    asks = "grok" if grok is not None else dialect
                    held = project_boundary.entries(asks, project_boundary.hook_command(
                        sys.executable, dialect=asks, role=lane_role, boundary=bound,
                        spool=spool))
                    if grok is not None:
                        grok, held = held, {}
                        child_env.update(author_config.grok_environment(child_env))
                        untried = grok_build.prove(launcher.path, child_env)
                        if untried:
                            _append(log, ("lane-agent: this cursor-agent offers tools the trial "
                                          "does not know, so they were not tried: "
                                          f"{', '.join(untried)}\n").encode())
                    # Its own Kindex's guidance comes after the boundary at every event.
                    pre_tool = lane_guidance.merged(
                        held, lane_guidance.entries(dialect, guidance) if guidance else {})
            if chosen is not None and chosen.dialect in agents.HOSTED_DIALECTS:
                # Muse, Antigravity and Pi are hosted through their own session servers
                # (protocol_host): no terminal UI is driven and nothing is written into the
                # lane's clone. The first message, or the one that restarts an ended
                # session (``--launch-message-id``), is the host's launch argument.
                import protocol_host

                if chosen.dialect == "pi":
                    # A restart gives its message once, and a server that went away since the
                    # launch would spend it: asked before the hand-over is recorded.
                    taken = agents.pi_server_taken(child_env, pathlib.Path.cwd())
                    if taken:
                        raise protocol_host.GuardRequired(
                            f"{taken} has, or may have, an MCP server named like the lane's own "
                            f"({agents.LANE_SERVER}), which Pi would load in its place; rename it")
                    try:
                        pi_server(child_env, argv[argv.index("--model") + 1])
                    except PreflightRefused as error:
                        raise protocol_host.GuardRequired(
                            f"{error}. {error.remediation}") from None
                assert prompt is not None
                native_plan = protocol_host.plan(
                    argv[1:], dialect=chosen.dialect, executable=launcher.path,
                    directory=native_dir or log.parent, slot=slot,
                    workspace=pathlib.Path.cwd(),
                    prompt=argv_prompt(prompt, pathlib.Path.cwd()), python=sys.executable,
                    message_id=launch_message_id, api_env=chosen.api_env,
                    environ=child_env, boundary_record=boundary_record,
                    boundary_role=boundary_role,
                    # With a boundary, the provider's server runs inside it and the host
                    # outside. Everything this wrapper records must then be out of the
                    # provider's reach too, and the plan refuses a boundary that leaves
                    # any of it within reach.
                    control=sorted({log.parent.resolve(), exits.parent.resolve(),
                                    session_file.parent.resolve(),
                                    (run_root / "tmux-lanes").resolve()})
                    if boundary_record is not None and session_file is not None else (),
                    author_boundary=author_bound,
                    guidance=guidance if author_bound else "")
            elif chosen is not None and chosen.dialect == "codex":
                # Codex runs lane hooks from its workspace, takes its first message as its
                # launch argument and later ones through its own queue command.
                assert prompt is not None
                # A restart of an ended session is `resume ... <id>` and carries the message
                # that restarts it, under that message's own id (``--launch-message-id``).
                native_plan = native_session.codex_plan(
                    argv[1:], executable=launcher.path, directory=native_dir or log.parent,
                    slot=slot, workspace=pathlib.Path.cwd(),
                    prompt=argv_prompt(prompt, pathlib.Path.cwd()), python=sys.executable,
                    message_id=launch_message_id, pre_tool=pre_tool)
            elif chosen is not None and chosen.dialect == "cursor":
                # Cursor reads lane hooks and the lane's Kindex only from its workspace.
                # A restart of an ended session carries the message that restarts it, as its
                # launch argument and under that message's own id (``--launch-message-id``).
                assert prompt is not None
                native_plan = native_session.cursor_plan(
                    argv[1:], executable=launcher.path, directory=native_dir or log.parent,
                    slot=slot, workspace=pathlib.Path.cwd(), python=sys.executable,
                    pre_tool=pre_tool, grok=grok,
                    **(dict(prompt=argv_prompt(prompt, pathlib.Path.cwd()),
                            message_id=launch_message_id) if launch_message_id else {}))
                if author_bound and grok is not None:
                    grok_build.require_hooks(launcher.path, pathlib.Path.cwd(), child_env, grok)
            else:
                native_plan = native_session.plan(
                    argv[1:], launcher=launcher, directory=native_dir or log.parent,
                    slot=slot, name=f"{run_root.name}-{slot}", python=sys.executable,
                    pre_tool=pre_tool,
                    confine=author_config.claude_settings(pathlib.Path.cwd(), child_env)
                    if author_bound and dialect == "claude" else None)
            if author_bound and dialect == "codex":
                # An author gets its lane's server alone; the operator's stay configured for
                # their own sessions. A Codex that cannot be shown to leave them out is not started.
                def within(asked: list[str]) -> list[str]:
                    # As the lane itself will run: behind its boundary where it has one.
                    bounded = validator_boundary.model_command(
                        asked, boundary_record, boundary_role, pathlib.Path.cwd())
                    return trusted_start.isolated(bounded) if bounded is not asked else asked

                options = author_config.codex_arguments(
                    launcher.path, pathlib.Path.cwd(), child_env, within=within)
                at = 2 if native_plan.resumed else 1
                native_plan = dataclasses.replace(native_plan, argv=(
                    *native_plan.argv[:at], *options, *native_plan.argv[at:]))
            # The seat's own folder, and for Codex the lane's own report hooks, are trusted in
            # the agent's own configuration, so the seat does not wait at a trust question.
            import seat_trust

            if chosen is not None and chosen.dialect == "codex":
                # Always, and for this launch only: without its report hooks the lane reports
                # no turn end, and the watchdog cannot tell it waiting from hung.
                try:
                    trust = seat_trust.codex_launch_args(launcher.path, pathlib.Path.cwd(),
                                                         child_env, timeout=5)
                    # After `resume`, where the plan's own options go.
                    at = 2 if native_plan.resumed else 1
                    native_plan = dataclasses.replace(native_plan, argv=(
                        *native_plan.argv[:at], *trust, *native_plan.argv[at:]))
                except (OSError, ValueError, KeyError, TypeError) as error:
                    _append(log, f"lane-agent: lane hooks not trusted for this launch ({error})"
                                 "\n".encode())
                    try:
                        # The operator's opt-in writes the same trust, as it always has.
                        if not seat_trust.enabled(os.environ):
                            raise ValueError("FACTORY_SEAT_TRUST is not set")
                        seat_trust.codex(launcher.path, pathlib.Path.cwd(), child_env)
                    except (OSError, ValueError, KeyError, TypeError) as error:
                        _append(log, f"lane-agent: folder not pre-trusted ({error}); the agent "
                                     "asks its own trust question\n".encode())
            elif seat_trust.enabled(os.environ) and chosen is not None:
                try:
                    if chosen.dialect == "claude" and session_agent == "claude":
                        seat_trust.claude(pathlib.Path.cwd(), child_env)
                except (OSError, ValueError, KeyError, TypeError) as error:
                    _append(log, f"lane-agent: folder not pre-trusted ({error}); the agent "
                                 "asks its own trust question\n".encode())
            # Before the program exists: a retained delivery record that cannot be trusted
            # stops the start, so nothing typed once can be typed again.
            import persistent_lane

            prior = persistent_lane.retained(run_root, slot, native_plan.session_id)
            if handoff is not None:
                retained_session = handoff["session_id"]
                if retained_session is not None and retained_session != native_plan.session_id:
                    raise ValueError("retained coordinator session changed in native handoff")
                persistent_lane.require_delivery_progress(handoff["delivery"], prior)
                # The wrapper may spend additional time creating and registering
                # the terminal. Preserve this last observed witness through that
                # gap instead of reinterpreting an absent record as new input.
                expected_delivery = persistent_lane.delivery_witness(prior)
            restarting = (native_plan.launched or {}).get("message_id")
            earlier = (prior.get("deliveries") or {}).get(restarting) if restarting else None
            if earlier is not None and earlier.get("state") != "queued":
                # Already given to this conversation by an earlier wrapper, whatever became
                # of it. A message is given once; it does not restart a session a second time.
                raise ValueError(
                    f"message {restarting} was already given to this conversation (recorded "
                    f"{earlier.get('state')}) and is never given twice; restart the session "
                    "with a new message")
            if native_plan.launched is not None:
                # The first message reaches the program the moment it is spawned. That it
                # is about to be handed over is on disk first, and never twice for a slot.
                persistent_lane.record_launch_intent(run_root, slot, dict(native_plan.launched))
        except (OSError, ValueError) as error:
            if native_plan is not None and native_plan.manifest is not None:
                # A start refused after its project files were written leaves none behind.
                try:
                    native_session.remove_project_files(native_plan.manifest)
                except (OSError, ValueError):
                    pass
            # A guard or custody required of a hosted session is a refusal of the start as
            # such (77), not a start that could not be made (127).
            import author_config
            import protocol_host

            # A boundary that was handed over and cannot be relied on, or an author that
            # could have the operator's own memory, is a start that must not be made (70).
            refused = (77 if isinstance(error, protocol_host.GuardRequired)
                       else 70 if isinstance(error, (protocol_host.BoundaryUnusable,
                                                     author_config.NotConfined)) else 127)
            _append(log, f"lane-agent: could not start {argv[0]}: {error}\n".encode())
            marker = f"__LANE_EXIT__ {slot} rc={refused}\n"
            _append(log, marker.encode())
            record_exit(exits, slot=slot, rc=refused, stopped=False)
            if ready is not None:
                ready()
            native_session.write_bounded(1, marker.encode())
            return refused
        argv = list(native_plan.argv)
    if terminal and pathlib.Path(argv[0]).name == "codex":
        # A Codex coordinator seat runs on the pane's terminal, not the native path above,
        # so its folder (the run's repository) is trusted here, under the same switch.
        # Bounded well inside the seat's registration window: a hung app-server only means
        # the agent asks its own trust question.
        import seat_trust

        if seat_trust.enabled(os.environ):
            try:
                seat_trust.codex(argv[0], pathlib.Path.cwd(), child_env, timeout=5)
            except (OSError, ValueError, KeyError, TypeError) as error:
                _append(log, f"lane-agent: folder not pre-trusted ({error}); the agent "
                             "asks its own trust question\n".encode())
    if native and chosen is not None and chosen.dialect in agents.HOSTED_DIALECTS:
        # A hosted session's host is trusted and stays outside the boundary, as this wrapper
        # does; it puts only the provider's server inside (protocol_host). Wrapping the host
        # here would put its records and its socket within the provider's reach.
        pass
    else:
        bounded = validator_boundary.model_command(
            argv, boundary_record, boundary_role, pathlib.Path.cwd())
        if bounded is not argv:
            # The boundary program is trusted code that runs here, outside the boundary and
            # in the lane's clone, until it becomes the confined command. It is started
            # isolated: no site start-up, nothing imported by way of the clone.
            bounded = trusted_start.isolated(bounded)
        argv = bounded
    if len(argv) > 1 and os.path.realpath(argv[1]) == os.path.join(
            _HARNESS_ROOT, "codex_lane_session.py"):
        # Codex's session driver is the Factory's own program, run here in the lane's clone
        # and outside the model's boundary, with the environment the provider is given. It
        # is started isolated too, and names its own import path.
        argv = [argv[0], *trusted_start.ISOLATED, *argv[1:]]
    stopped = False
    stop_signal: int | None = None
    refused_billing = ""
    session_seen = False
    process: subprocess.Popen[bytes] | None = None
    announced = False
    invocation: machine_invocation.Invocation | None = None
    invocation_unavailable = False
    invocation_attempted = False
    invocation_failed_to_launch = False
    invocation_return: tuple[int, int, str] | None = None
    invocation_cancelled = False
    running_writer: threading.Thread | None = None
    running_failed = threading.Event()

    class CancelledBeforeLaunch(Exception):
        pass

    def observation_failed() -> None:
        nonlocal invocation, invocation_unavailable
        invocation = None  # a partial receipt remains visibly open
        # Even an optional diagnostic can block on filesystem I/O. Retain
        # only an in-memory flag until ordinary exit custody is durable.
        invocation_unavailable = True

    def publish_optional(write: Callable[[], None]) -> bool:
        """One publisher, one bounded wait; no retry or competing writer."""
        complete = threading.Event()

        def publish() -> None:
            try:
                write()
            except (OSError, ValueError, TypeError, KeyError, OverflowError, RuntimeError):
                return
            complete.set()

        deadline = time.monotonic() + _MACHINE_OBSERVATION_WAIT
        try:
            writer = threading.Thread(target=publish, daemon=True)
            writer.start()
            writer.join(timeout=max(0., deadline - time.monotonic()))
        except RuntimeError:
            return False
        return not writer.is_alive() and complete.is_set()

    def observe_launch() -> None:
        nonlocal invocation, invocation_attempted
        if run_root is not None:
            root = run_root
            if native_plan is not None:
                # Native Terminal's controlling-tty preexec requires a
                # single-threaded wrapper. We have no qualified immutable
                # prelaunch run identity without optional filesystem I/O.
                # Do not fabricate a prelaunch sidecar from a later identity,
                # or put optional process creation on the critical path.
                observation_failed()
            else:
                begun: list[machine_invocation.Invocation] = []

                def begin() -> None:
                    begun.append(machine_invocation.Invocation(root, slot))

                if publish_optional(begin):
                    invocation = begun[0]
                else:
                    # A late begin may leave its own open record, but has no
                    # subsequent phase writer. Never attribute a child to it.
                    observation_failed()
        # A signal can arrive while the optional begin receipt is writing. The
        # existing handler records it even with no child yet; never spawn then.
        if stopped:
            raise CancelledBeforeLaunch()
        if invocation is not None:
            invocation.launching()
            invocation_attempted = True

    def observe_return() -> None:
        nonlocal invocation_return
        if (invocation is not None and invocation_return is None
                and process is not None and process.returncode is not None):
            # Snapshot the same observed return code and time, before receipt publication
            # or unrelated terminal/project cleanup. Never read a later code into this time.
            invocation_return = (process.returncode, time.monotonic_ns(),
                                 machine_invocation.wall_now())

    def announce() -> None:
        nonlocal announced
        if ready is not None and not announced:
            announced = True
            ready()

    def register() -> None:
        # "Registered" means a receipt for a worker still running. One that already exited,
        # receipt or not, is announced only after its exit is recorded, so the launcher reads
        # the exit instead of a start.
        assert process is not None
        nonlocal running_writer
        receipt = record_worker("running")
        registered = receipt is not None and process.poll() is None
        if registered and invocation is not None:
            invocation.running_observed_at = machine_invocation.wall_now()
        observe_return()
        if registered:
            announce()
        if registered and receipt is not None and invocation is not None:
            target = invocation

            def publish_running() -> None:
                try:
                    target.running(receipt)
                except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
                    running_failed.set()
                finally:
                    if target.running_sha is None:
                        running_failed.set()

            # Spawn only after the child and mandatory registration. Optional fsync
            # must neither delay readiness nor postpone observing the actual child.
            try:
                running_writer = threading.Thread(target=publish_running, daemon=True)
                running_writer.start()
            except RuntimeError:
                running_writer = None
                observation_failed()

    def record_worker(status: str) -> dict | None:
        # The tmux pane owns this wrapper; pause the child doing the work, never the pane root
        # (tmux automatically SIGCONTs that root). No command line or credential is retained.
        assert process is not None
        path = log.parent / f"{slot}-process.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        wrapper_start = " ".join(_started(os.getpid()).split())
        worker_start = " ".join(_started(process.pid).split())
        receipt = {"schema": "factory-worker-process/1", "slot": slot, "status": status,
                   "wrapper": {"pid": os.getpid(), "started": wrapper_start},
                   "worker": {"pid": process.pid, "started": worker_start}}
        if not wrapper_start or not worker_start:
            if process.poll() is not None:
                return None  # a completed short-lived command needs its exit receipt
            raise OSError("cannot publish worker process identity: no start time for pid "
                          f"{os.getpid() if not wrapper_start else process.pid}")
        fd, temporary = tempfile.mkstemp(prefix=".worker-", dir=path.parent)
        try:
            with os.fdopen(fd, "w") as out:
                json.dump(receipt, out, sort_keys=True)
                out.flush()
                os.fsync(out.fileno())
            os.replace(temporary, path)
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        return receipt

    def _watch(raw: bytes) -> None:
        nonlocal session_seen, refused_billing
        if chosen is None:
            return
        line = raw.decode("utf-8", errors="replace")
        if session_file is not None and not session_seen:
            session = chosen.session_in(line)
            if session:
                _record_session(session_file, session)
                session_seen = True
        if plan_only and not refused_billing and chosen.billing_in(line) == "api":
            refused_billing = chosen.name
            if process is not None and process.poll() is None:
                process.terminate()

    def rejection_output() -> None:
        # A rejected CLI may leave a descendant holding stdout open. Drain bounded
        # diagnostics only; never wait for descendants or treat output as protocol.
        import select
        import time

        assert process is not None and process.stdout is not None
        descriptor = process.stdout.fileno()
        deadline = time.monotonic() + 1.0
        remaining = 4 * 1024 * 1024
        os.set_blocking(descriptor, False)
        try:
            while remaining and time.monotonic() < deadline:
                if not select.select([descriptor], [], [],
                                     max(0, deadline - time.monotonic()))[0]:
                    break
                try:
                    raw = os.read(descriptor, min(65536, remaining))
                except BlockingIOError:
                    continue
                if not raw:
                    return
                sys.stdout.buffer.write(raw)
                sys.stdout.buffer.flush()
                _append(log, raw)
                remaining -= len(raw)
            _append(log, b"lane-agent: startup diagnostic drain reached time or size bound\n")
        finally:
            os.set_blocking(descriptor, True)

    startup_logged = 0

    def startup_output(raw: bytes) -> None:
        # What a native terminal program said first, when it ended without starting a
        # session, into the lane's owner-only log, bounded. Raw program output: it is not
        # assumed free of anything the program chose to show.
        nonlocal startup_logged
        room = STARTUP_LOG_LIMIT - startup_logged
        if room > 0:
            _append(log, raw[:room])
            startup_logged += len(raw)

    def native_rejection() -> None:
        # The program ended before a session existed: keep what it said (the terminal relays
        # it to this wrapper's output as well) and its own exit code.
        assert hosted is not None
        hosted.drain(startup_output)

    def _stop(signum: int, _frame: object) -> None:
        nonlocal stopped, stop_signal
        stopped = True
        stop_signal = signum
        if process is not None and process.poll() is None:
            if native_plan is not None:
                # The session leads its own terminal session: reach the launcher's shell and
                # the program it started alike.
                try:
                    os.killpg(process.pid, signum)
                except ProcessLookupError:
                    pass
            else:
                process.send_signal(signum)

    previous = {
        signum: signal.signal(signum, _stop) for signum in (signal.SIGTERM, signal.SIGHUP)
    }
    hosted = None
    try:
        if native_plan is not None:
            import native_session
            import persistent_lane
            import protocol_host

            assert run_root is not None and session_file is not None and prompt is not None

            def note(raw: bytes) -> None:
                _append(log, raw)  # never the pane: that terminal is the program's
                _watch(raw)

            # A hosted session's host is trusted and starts the provider's server itself:
            # it is handed the provider's settings carried, as this wrapper was, not set.
            host_env = (trusted_start.trusted_environment(child_env, provider_settings)
                        if chosen is not None and chosen.dialect in agents.HOSTED_DIALECTS
                        else child_env)
            # Native planning and host setup may have taken time; check the pinned
            # prompt again at the process boundary, and again when actually consumed.
            if expected_prompt_sha:
                _verified_prompt(prompt, expected_prompt_sha)
            observe_launch()
            hosted = native_session.Terminal(argv, env=host_env)
            process = hosted.process
            if stop_signal is not None:
                _stop(stop_signal, None)
            register()
            native_rejected = process.poll() not in {None, 0}
            observe_return()
            if native_rejected:
                # The program rejected its start before a process receipt existed. Keep
                # what it said and its own exit code; there is no session to drive.
                native_rejection()
                rc = process.wait()
                observe_return()
            else:
                rc = persistent_lane.run_terminal(
                    hosted, root=run_root, slot=slot, agent=session_agent,
                    prompt=argv_prompt(prompt, pathlib.Path.cwd(),
                                       expected_sha256=expected_prompt_sha),
                    session_file=session_file, session_id=native_plan.session_id,
                    journal=native_plan.journal,
                    journal_offset=native_plan.journal_offset,
                    launcher=native_plan.launcher.record(), note=note,
                    diagnostic=startup_output, launched=native_plan.launched,
                    withhold_followups=chosen is not None and chosen.withhold_followups,
                    on_child_exit=observe_return,
                    # Cursor reports a typed message as soon as it takes it, even into its
                    # follow-up queue, so a long silence after the Enter means it never did.
                    reports_on_take=chosen is not None and chosen.dialect == "cursor",
                    **(dict(expected_delivery=expected_delivery)
                       if expected_delivery is not None else {}),
                    **(dict(bind_by_mark=True, queue_env=child_env,
                            queue_command=functools.partial(
                                native_session.codex_queue, native_plan.launcher.path))
                       if chosen is not None and chosen.dialect == "codex" else
                       # A later message goes to the host that owns the session, over its
                       # own socket; the host gives it to the provider's server.
                       dict(queue_env=host_env, queue_command=functools.partial(
                           protocol_host.queue, sys.executable, protocol_host.record_path(
                               native_dir or log.parent, slot)))
                       if chosen is not None and chosen.dialect in agents.HOSTED_DIALECTS else {}))
                observe_return()
        elif terminal:
            observe_launch()
            process = subprocess.Popen(argv, env=child_env)
            if stop_signal is not None:
                _stop(stop_signal, None)
            register()
            rc = process.wait()
            observe_return()
        else:
            observe_launch()
            process = subprocess.Popen(
                argv, stdin=subprocess.PIPE if persistent else subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                env=child_env,
            )
            if stop_signal is not None:
                _stop(stop_signal, None)
            register()
            assert process.stdout is not None
            def emit(raw: bytes) -> None:
                sys.stdout.buffer.write(raw)
                sys.stdout.buffer.flush()
                _append(log, raw)
                _watch(raw)
            early_native_exit = persistent and process.poll() not in {None, 0}
            observe_return()
            if early_native_exit:
                # A native CLI can reject argv before a process receipt exists. Retain its
                # actual diagnostic and exit, rather than attempting a stream handshake.
                rejection_output()
                rc = process.wait()
                observe_return()
            elif persistent:
                import persistent_lane

                assert run_root is not None and session_file is not None and prompt is not None
                rc = persistent_lane.run(process, root=run_root, slot=slot, agent=session_agent,
                                         prompt=argv_prompt(prompt, pathlib.Path.cwd()),
                                         session_file=session_file, emit=emit,
                                         on_child_exit=observe_return)
                observe_return()
            else:
                for raw in process.stdout:
                    emit(raw)
                rc = process.wait()
                observe_return()
    except CancelledBeforeLaunch:
        invocation_cancelled = True
        rc = 128 + (stop_signal or signal.SIGTERM)
    except (OSError, ValueError, RuntimeError) as error:
        if (invocation_attempted and process is None and native_plan is None
                and isinstance(error, (OSError, ValueError))):
            # The direct Popen rejected creation. A hosted Terminal can fail after its
            # Popen succeeded, but before returning the child handle: do not claim that.
            invocation_failed_to_launch = True
        native_exit = process.poll() if process is not None else None
        observe_return()
        early_rejection = (persistent and not session_seen and native_exit is not None
                           and native_exit != 0)
        if early_rejection:
            # Also covers exit between the poll above and initial stdin/identity checks.
            # Once a native session exists, binding/protocol failures remain lane failures.
            assert process is not None
            if hosted is not None:
                native_rejection()
            else:
                assert process.stdout is not None
                rejection_output()
            assert native_exit is not None
            rc = native_exit
        elif process is not None and process.poll() is None:
            # Receipt failure must not leave an untracked model running. This is terminal
            # cleanup of our own Popen child, not the supervisor's resumable pause operation.
            if native_plan is not None:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            else:
                process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            observe_return()
        # "could not start" only when it never did: a started agent the lane stopped is another
        # failure, and naming it as a launch failure sends the reader to the wrong cause.
        if not early_rejection:
            _append(log, (f"lane-agent: could not start {argv[0]}: {error}\n" if process is None
                          else f"lane-agent: {argv[0]} started as pid {process.pid}, but the lane "
                          f"failed: {error}\n").encode())
            rc = 127
    finally:
        observe_return()
        if invocation_return is None:
            invocation_child_rc = None
            invocation_end_ns = time.monotonic_ns()
            invocation_end_at = machine_invocation.wall_now()
        else:
            invocation_child_rc, invocation_end_ns, invocation_end_at = invocation_return
        if hosted is not None:
            hosted.close()  # hand the pane's terminal back before anything is printed to it
        if native_plan is not None and native_plan.manifest is not None:
            # The session is over: its project files leave the lane's repository with it,
            # so no later export, digest or commit of that tree carries them.
            import native_session

            try:
                left = native_session.remove_project_files(native_plan.manifest)
            except (OSError, ValueError) as error:
                left = [f"(not removed: {error})"]
            for name in left:
                _append(log, f"lane-agent: left {name}: it changed after this lane wrote it\n"
                        .encode())
        for signum, handler in previous.items():
            signal.signal(signum, handler)
    if refused_billing:
        _append(log, (f"lane-agent: {refused_billing} started on per-use API billing in a plan "
                      "lane; stopped. Unset the key or launch the lane --metered.\n").encode())
        rc = BILLING_REFUSED
    marker = f"__LANE_EXIT__ {slot} rc={rc}\n"
    _append(log, marker.encode())
    record_exit(exits, slot=slot, rc=rc, stopped=stopped)
    # Announce short-lived exits as soon as ordinary custody is durable, not after
    # a slow optional receipt. Never wait indefinitely on a receipt-writing thread.
    announce()
    if running_writer is not None:
        running_writer.join(timeout=_MACHINE_OBSERVATION_WAIT)
        if running_writer.is_alive() or running_failed.is_set():
            observation_failed()
    if invocation is not None:
        terminal_target = invocation
        created = (True if process is not None else
                   False if invocation_failed_to_launch or invocation_cancelled else None)

        def finish() -> None:
            terminal_target.finish(child_created=created, child_returncode=invocation_child_rc,
                          wrapper_returncode=rc, stopped=stopped, end_ns=invocation_end_ns,
                          end_at=invocation_end_at, launch_cancelled=invocation_cancelled)

        # The ordinary exit is already durable. A stuck optional publisher must
        # not hold this wrapper (and therefore the slot) after its child exited.
        if not publish_optional(finish):
            observation_failed()
    if invocation_unavailable:
        # Best effort only. The durable ordinary exit never waits for an
        # unbounded diagnostic write, and a missing sidecar is still unknown.
        publish_optional(lambda: _append(log, b"machine-invocation-unavailable\n"))
    if native_plan is not None:
        # The exit is already durable: in the lane log and in the exits journal, above. The
        # copy on this wrapper's own output is for whoever is watching, and that output may
        # be a pipe nobody reads, full of the program's relayed screen. A plain write there
        # would wait for ever on a process that has nothing left to do, so it is bounded.
        import native_session

        native_session.write_bounded(1, marker.encode())
    else:
        sys.stdout.write(marker)
        sys.stdout.flush()
    return rc


# -- lane environment ----------------------------------------------------------------------------

# Codex runs lane shell commands under shell_environment_policy inherit="core", which keeps only
# HOME, PATH, USER and the like: a DENO_DIR in Codex's own environment never reaches `deno`
# (dogfood #31/#61). The cache variables are therefore set in the policy itself, on launch and on
# every resume, and the runtime directories go first on PATH. Every value is an existing
# directory the lane cannot write: a read-only store, never a credential.
CORE_SHELL_POLICY = 'shell_environment_policy={inherit="core",ignore_default_excludes=false}'
RESERVED_ENV = frozenset({"HOME", "USER", "PATH", "TMPDIR", "TERM", "SHELL", "LANG", "CODEX_HOME",
                          "FACTORY_RUNS_DIR", "HARNESS_RUN_ROOT", "KINDEX_REVIEW_WORKER",
                          "KIN_PROJECT_PATH", "FACTORY_LANE_KINDEX_HOOKS", PROVIDER_ENV})


@dataclass(frozen=True)
class LaneEnvironment:
    cache_env: dict[str, str]
    runtime_dirs: tuple[str, ...]

    def shell_policy(self) -> str:
        if not self.cache_env:
            return CORE_SHELL_POLICY
        pairs = ",".join(f"{name}={json.dumps(value, ensure_ascii=False)}"
                         for name, value in sorted(self.cache_env.items()))
        return CORE_SHELL_POLICY[:-1] + f",set={{{pairs}}}}}"

    def path(self, base: str) -> str:
        return os.pathsep.join([*self.runtime_dirs, base]) if self.runtime_dirs else base

    def record(self) -> dict[str, object]:
        return {"cache_env": dict(sorted(self.cache_env.items())),
                "runtime_dirs": list(self.runtime_dirs)}

    def assignments(self) -> str:
        """The one assignment the launchers add to the environment they rebuild.

        The settings are the provider's (a ``PYTHONPATH`` among them would otherwise decide
        what the lane wrapper and its watcher import), so none is set under its own name
        there: the wrapper sets them on the provider's program only."""

        if not self.cache_env:
            return ""
        return shlex.quote(f"{PROVIDER_ENV}={trusted_start.carry(self.cache_env)}")

    def notice(self) -> str:
        lines = [f"- {name}={value} is set for your commands; it is a read-only, pre-fetched "
                 "store: resolve dependencies from it offline (for Deno, --cached-only)."
                 for name, value in sorted(self.cache_env.items())]
        lines += [f"- {directory} is first on PATH: use the runtime there, not a shim."
                  for directory in self.runtime_dirs]
        return "\n".join(lines)


def _read_only_directory(value: str, label: str) -> str:
    if not os.path.isabs(value) or os.pathsep in value or any(ord(c) < 32 for c in value):
        raise ValueError(f"{label} must be an absolute path without {os.pathsep!r}: {value!r}")
    if not os.path.isdir(value):
        raise ValueError(f"{label} is not an existing directory: {value}")
    # A link anywhere on the path, or inside the store, lets the bytes change after admission.
    prefix = os.sep
    for part in pathlib.PurePath(value).parts[1:]:
        prefix = os.path.join(prefix, part)
        if os.path.islink(prefix):
            raise ValueError(f"{label} path has a symlink at {prefix}; give its real path: {value}")
    # ponytail: a same-user lane can still chmod the store back; this proves the state at launch
    # and resume only. A content manifest bound across launch and resume would close that.
    for directory, names, files in os.walk(value, followlinks=False):
        for entry in [directory, *(os.path.join(directory, name) for name in names + files)]:
            mode = os.lstat(entry).st_mode
            if stat.S_ISLNK(mode):
                raise ValueError(f"{label} holds a symlink, {entry}; vendor real files: {value}")
            if mode & 0o222:
                raise ValueError(
                    f"{label} is writable at {entry}; make the store read-only (chmod -R a-w)"
                )
    return value


def lane_environment(cache_env: Sequence[str], runtime_dirs: Sequence[str]) -> LaneEnvironment:
    variables: dict[str, str] = {}
    for item in cache_env:
        name, separator, value = item.partition("=")
        if not separator or not name.isidentifier() or not name.isascii():
            raise ValueError(f"--cache-env must be NAME=DIR: {item!r}")
        if name in RESERVED_ENV or name in variables:
            raise ValueError(f"--cache-env may not set {name} (reserved or repeated)")
        variables[name] = _read_only_directory(value, f"--cache-env {name}")
    directories = tuple(_read_only_directory(value, "--runtime-dir") for value in runtime_dirs)
    return LaneEnvironment(variables, directories)


# -- CLI -----------------------------------------------------------------------------------------


def _nul(*fields: str) -> None:
    sys.stdout.write("".join(field + "\0" for field in fields))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="tmux lane agents")
    commands = parser.add_subparsers(dest="command", required=True)
    describe = commands.add_parser("describe")
    describe.add_argument("--agent", required=True)
    family = commands.add_parser("family")
    family.add_argument("--agent", required=True)
    family.add_argument("--model", default="")
    family.add_argument("--codex-home", type=pathlib.Path)
    seat = commands.add_parser("seat")
    seat.add_argument("seat_action", choices=("claim", "confirm"))
    seat.add_argument("--root", type=pathlib.Path, required=True)
    seat.add_argument("--role", choices=tuple(SEATED_ROLES), required=True)
    seat.add_argument("--slot", required=True)
    seat.add_argument("--agent", default="")
    seat.add_argument("--model", default="")
    seat.add_argument("--codex-home", type=pathlib.Path)
    seat.add_argument("--gap", default="")
    seat.add_argument("--pid", type=int, default=0)
    selection = commands.add_parser("codex-model")
    selection.add_argument("--codex-home", type=pathlib.Path, required=True)
    agy_selection = commands.add_parser("agy-model")
    agy_source = agy_selection.add_mutually_exclusive_group(required=True)
    agy_source.add_argument("--operator-home", type=pathlib.Path)
    agy_source.add_argument("--model")
    check = commands.add_parser("preflight")
    check.add_argument("--agent", required=True)
    check.add_argument("--model", default="")
    check.add_argument("--executable", default="")
    check.add_argument("--timeout", type=float, default=20.0)
    check.add_argument("--billing", choices=("plan", "metered"), default="plan")
    check.add_argument("--boundary-record", type=json.loads, default=None)
    check.add_argument("--boundary-role", choices=("coder", "tester"), default="")
    check.add_argument("--cwd", type=pathlib.Path, default=None)
    check.add_argument("--control", action="append", default=[], type=pathlib.Path)
    host_path = commands.add_parser("host-path")
    host_path.add_argument("--path", required=True)
    environment = commands.add_parser("environment")
    environment.add_argument("--path", required=True)
    environment.add_argument("--cache-env", action="append", default=[])
    environment.add_argument("--runtime-dir", action="append", default=[])
    environment.add_argument("--record", help="a launch's lane_env record, for a resume")
    runner = commands.add_parser("run")
    runner.add_argument("--slot", required=True)
    runner.add_argument("--log", type=pathlib.Path, required=True)
    runner.add_argument("--exits", type=pathlib.Path, required=True)
    runner.add_argument("--prompt-arg", type=pathlib.Path)
    runner.add_argument("--launch-message-id", default="",
                        help="for a resumed native session whose program takes the message "
                             "that restarts it as its launch argument (Codex, Cursor): that "
                             "message's id")
    runner.add_argument("--terminal", action="store_true")
    runner.add_argument("--env-file", type=pathlib.Path)
    runner.add_argument("--session-agent", default="")
    runner.add_argument("--session-file", type=pathlib.Path)
    runner.add_argument("--plan-only", action="store_true")
    runner.add_argument("--persistent", action="store_true")
    runner.add_argument("--run-root", type=pathlib.Path)
    runner.add_argument("--native-dir", type=pathlib.Path,
                        help="where a native terminal session's hook settings and lifecycle "
                             "journal live (default: beside --log)")
    runner.add_argument("--boundary-record", type=json.loads, default=None)
    runner.add_argument("--boundary-role", choices=("coder", "tester"), default="")
    runner.add_argument("--coordinator-proof", type=pathlib.Path)
    runner.add_argument("--coordinator-proof-sha", default="")
    runner.add_argument("--ready-channel", default="",
                        help="tmux wait-for channel signalled once the lane registers or ends")
    runner.add_argument("lane_command", nargs=argparse.REMAINDER)
    arguments = parser.parse_args(argv)
    try:
        if arguments.command == "describe":
            chosen = agent(arguments.agent)
            _nul(
                chosen.executable,
                chosen.prompt_via,
                "terminal" if chosen.terminal else "headless",
                "metered" if chosen.metered else "unmetered",
            )
            return 0
        if arguments.command == "family":
            agent(arguments.agent)
            print(lane_family(arguments.agent, arguments.model, arguments.codex_home))
            return 0
        if arguments.command == "seat":
            if arguments.seat_action == "confirm":
                confirm_seat(arguments.root, role=arguments.role, slot=arguments.slot)
                return 0
            agent(arguments.agent)
            record = claim_seat(arguments.root, role=arguments.role, slot=arguments.slot,
                                agent_name=arguments.agent, model=arguments.model,
                                codex_home=arguments.codex_home, gap=arguments.gap,
                                pid=arguments.pid or os.getppid())
            print(json.dumps(record, sort_keys=True, separators=(",", ":")))
            return 0
        if arguments.command == "codex-model":
            model, overrides = codex_model_selection(arguments.codex_home)
            _nul(model, *overrides)
            return 0
        if arguments.command == "agy-model":
            _nul(agy_model_selection(arguments.operator_home) if arguments.operator_home is not None
                 else validate_agy_model(arguments.model))
            return 0
        if arguments.command == "host-path":
            _nul(trusted_start.native_host_path(arguments.path))
            return 0
        if arguments.command == "environment":
            cache_env, runtime_dirs = arguments.cache_env, arguments.runtime_dir
            if arguments.record:
                record = json.loads(arguments.record)
                cache_env = [f"{name}={value}" for name, value in record["cache_env"].items()]
                runtime_dirs = record["runtime_dirs"]
            lane = lane_environment(cache_env, runtime_dirs)
            _nul(lane.shell_policy(), lane.path(arguments.path),
                 json.dumps(lane.record(), sort_keys=True, separators=(",", ":")), lane.notice(),
                 lane.assignments())
            return 0
        if arguments.command == "preflight":
            how = preflight(arguments.agent, environ=os.environ, timeout=arguments.timeout,
                            billing=arguments.billing, model=arguments.model,
                            executable=arguments.executable,
                            boundary_record=arguments.boundary_record,
                            boundary_role=arguments.boundary_role, cwd=arguments.cwd,
                            control=arguments.control)
            print(how)
            return 0
        wake = _Wake(arguments.ready_channel) if arguments.ready_channel else None
        try:
            return run_lane(
                arguments.lane_command,
                slot=arguments.slot,
                log=arguments.log,
                exits=arguments.exits,
                prompt=arguments.prompt_arg,
                terminal=arguments.terminal,
                env_file=arguments.env_file,
                session_agent=arguments.session_agent,
                session_file=arguments.session_file,
                plan_only=arguments.plan_only,
                boundary_record=arguments.boundary_record,
                boundary_role=arguments.boundary_role,
                persistent=arguments.persistent,
                run_root=arguments.run_root,
                ready=wake,
                native_dir=arguments.native_dir,
                launch_message_id=arguments.launch_message_id,
                coordinator_proof=arguments.coordinator_proof,
                coordinator_proof_sha=arguments.coordinator_proof_sha,
            )
        except (OSError, ValueError, UnicodeDecodeError, KeyError, TypeError) as error:
            if wake is not None and not wake.sent:
                # Refused before it ran. A launcher is waiting on this lane: record the refusal
                # as its exit, so the launcher reports it now instead of timing out.
                try:
                    _append(arguments.log, f"lane-agent: {error}\n".encode())
                    record_exit(arguments.exits, slot=arguments.slot, rc=70, stopped=False)
                except OSError:
                    pass
                wake()
            raise
    except PreflightRefused as refused:
        print(f"lane-agent: {refused}", file=sys.stderr)
        print(f"lane-agent: remediation: {refused.remediation}", file=sys.stderr)
        return os.EX_UNAVAILABLE if isinstance(refused, AgentUnavailable) else REFUSED
    except (OSError, ValueError, UnicodeDecodeError, KeyError, TypeError) as error:
        print(f"lane-agent: {error}", file=sys.stderr)
        return 70


if __name__ == "__main__":
    raise SystemExit(main())
