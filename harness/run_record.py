"""Local task inputs and results. This is a record, not an approval authority.

The Validator owns task decisions. Agents own their conversations. The host records
exact inputs/results and never turns status text into terminal input.
"""

from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import hashlib
import importlib
import json
import math
import os
import re
import secrets
import shlex
import stat
import sys
import time
from collections.abc import Callable, Sequence
from io import BufferedReader
from pathlib import Path
from subprocess import CompletedProcess
from types import ModuleType
from typing import TYPE_CHECKING, Any, NamedTuple, NoReturn, cast

if TYPE_CHECKING:
    from dash_admission import Controller

    from harness.capacity_scope import Binding
    from harness.host_capacity import Broker, Decision

# Direct invocations use the Factory package beside this script.
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

seat_attention = (importlib.import_module("harness.seat_attention") if __package__
                  else importlib.import_module("seat_attention"))
dash_status = (importlib.import_module("harness.dash_status") if __package__
               else importlib.import_module("dash_status"))

LEGACY_SCHEMA, SCHEMA = SCHEMAS = ("factory-harness/3", "factory-harness/4")
START_LOG = "coordinator-starts.jsonl"
START_SCHEMA = "factory-coordinator-start/1"


def _dash_requested() -> bool:
    if os.environ.get("FACTORY_REQUIRE_DASH") == "0":
        return False
    return ("FACTORY_DASH_CONTRACT" in os.environ or "FACTORY_DASH_DIGEST" in os.environ
            or os.environ.get("FACTORY_REQUIRE_DASH", "0") != "0")


def _dash_required(root: Path, doc: dict) -> bool:
    # A missing selector on resume must never silently turn the pilot into an ordinary run.
    return ("dash_admission" in doc or os.path.lexists(root / "lifecycle-dash.json")
            or _dash_requested())


def agent_entrypoints(directory: str, *, legacy_recorded_agent: bool = False) -> dict[str, str]:
    path = Path(directory)
    if not path.is_absolute() or os.pathsep in directory:
        raise ValueError(f"FACTORY_AGENT_BIN must name one absolute directory: {directory}")
    if not path.exists():
        raise ValueError(f"agent entrypoint directory (FACTORY_AGENT_BIN) is missing: {directory}")
    if not path.is_dir():
        raise ValueError(
            f"agent entrypoint directory (FACTORY_AGENT_BIN) is not a directory: {directory}")
    import importlib

    # Ollama is a coordinator command and a lane model provider, not an author harness.
    agents = (importlib.import_module("harness.agents") if __package__
              else importlib.import_module("agents"))
    names = {agent.executable for agent in agents.HARNESSES.values()} | {"ollama"}
    if legacy_recorded_agent:
        # Integrity only: an old immutable binding may name bare agent.
        # New bindings and native launch selection never admit that alias.
        names.add("agent")
    entries = {}
    for entry in path.iterdir():
        if entry.name not in names:
            if entry.is_file() and not os.access(entry, os.X_OK):
                continue
            if entry.name == "agent":
                # The name Cursor's CLI also installs itself under. It is left alone: no role
                # is started through it, and `cursor-agent` is the entry that names Cursor.
                continue
            raise ValueError(f"FACTORY_AGENT_BIN contains an unexpected entry: {entry}")
        if not entry.is_file() or not os.access(entry, os.X_OK):
            raise ValueError(f"agent entrypoint is not an executable file: {entry}")
        entries[entry.name] = str(entry.resolve(strict=True))
    return entries


def fresh_agent_bin(directory: str) -> tuple[str, dict[str, str]]:
    """Read and validate a new entrypoint directory; no run/target state is created."""
    if not directory:
        return "", {}
    if not Path(directory).is_absolute():
        raise ValueError(f"FACTORY_AGENT_BIN must name one absolute directory: {directory}")
    # Not strict: a missing directory is reported by name below, not as a bare OSError.
    try:
        canonical = str(Path(directory).resolve())
    except (OSError, RuntimeError):
        raise ValueError("FACTORY_AGENT_BIN cannot be resolved") from None
    entries = agent_entrypoints(canonical)
    if not entries:
        raise ValueError(f"FACTORY_AGENT_BIN contains no agent entrypoints: {canonical}")
    return canonical, entries


def retained_agent_bin(doc: dict) -> tuple[str, bool]:
    binding = doc.get("agent_bin")
    if binding is None:
        return "", False
    if (not isinstance(binding, dict) or not isinstance(binding.get("directory"), str)
            or not isinstance(binding.get("entries"), dict)):
        raise ValueError("invalid retained agent entrypoints")
    directory, recorded = binding["directory"], binding["entries"]
    entries = agent_entrypoints(directory, legacy_recorded_agent="agent" in recorded)
    if entries != recorded:
        # Name each difference: the operator restores entries, not a directory.
        changes = [f"added {name}" for name in sorted(entries.keys() - recorded.keys())]
        changes += [f"removed {name}" for name in sorted(recorded.keys() - entries.keys())]
        changes += [f"retargeted {name}" for name in sorted(entries.keys() & recorded.keys())
                    if entries[name] != recorded[name]]
        raise ValueError(
            f"retained agent entrypoints changed in {directory}: {', '.join(changes)}")
    return directory, "claude" in entries


def read_json(path: Path) -> dict:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd) as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > 4 * 1024 * 1024:
            raise ValueError(f"not a bounded regular record: {path}")
        value = json.load(stream)
    if not isinstance(value, dict):
        raise ValueError(f"not an object: {path}")
    return value


def read_bounded_json(path: Path) -> dict:
    """Strict nonblocking input for the report-only handoff; never restore state."""
    from factory_runtime.state_admission import read_stable_regular_bytes

    def unique(items: list[tuple[str, object]]) -> dict[str, object]:
        value = dict(items)
        if len(value) != len(items):
            raise ValueError("duplicate retained record member")
        return value

    def reject_constant(_value: str) -> object:
        raise ValueError("invalid retained record constant")

    doc = json.loads(read_stable_regular_bytes(
        path, label="retained record", max_bytes=4 * 1024 * 1024
    ).decode("utf-8"), object_pairs_hook=unique, parse_constant=reject_constant)
    if not isinstance(doc, dict):
        raise ValueError("invalid retained record")
    return doc


def write_new(path: Path, value: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(value)
        stream.flush()
        os.fsync(stream.fileno())


def run_root(runs: Path, run: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", run):
        raise ValueError("invalid run name")
    root = runs.resolve() / run
    if root.is_symlink():
        raise ValueError("run directory is a symlink")
    return root


def resource_home() -> Path:
    """Select doctrine only; executable helpers and Python imports stay with this checkout."""
    value = os.environ.get("FACTORY_HOME", str(Path(__file__).resolve().parent.parent))
    if not value:
        raise ValueError("FACTORY_HOME is empty; unset it or select a complete resource directory")
    home = Path(value).resolve()
    required = ("prompts/validate.md", "prompts/orchestrate.md", "prompts/test.md",
                "docs/SOFTWARE-FACTORY.md", "docs/standards/TESTING.md")
    missing = [name for name in required if not (home / name).is_file()]
    if missing:
        raise ValueError(f"FACTORY_HOME {home} is missing required resources: {', '.join(missing)}")
    return home


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def seconds_left(doc: dict) -> float | None:
    """Run time remaining, zero when expired and None for an unlimited run."""
    if "deadline_at" not in doc:
        return None
    try:
        deadline = dt.datetime.fromisoformat(doc["deadline_at"])
        return max(0.0, (deadline - utc_now()).total_seconds())
    except (TypeError, ValueError):
        raise ValueError("invalid retained run deadline") from None


def require_time_remaining(doc: dict) -> float | None:
    remaining = seconds_left(doc)
    if remaining == 0:
        raise ValueError(f"run time limit reached at {doc['deadline_at']}")
    return remaining


def create(
    runs: Path,
    run: str,
    repository: Path,
    task: bytes,
    *,
    budget: float | None = None,
    max_minutes: int | None = None,
    log: str = os.devnull,
    prepared: dict[str, Any] | None = None,
    exceptional: str | None = None,
) -> Path:
    from factory_runtime.host_git import run_host_git

    resource_home()  # Refuse invalid resource selection before creating any run state.
    root = run_root(runs, run)
    repository = repository.resolve(strict=True)
    agent_bin = os.environ.get("FACTORY_AGENT_BIN", "")
    agent_binding = None
    if agent_bin:
        directory, entries = fresh_agent_bin(agent_bin)
        for candidate in (directory, *entries.values()):
            path = Path(candidate)
            if path.is_relative_to(repository) or path.is_relative_to(root.parent):
                raise ValueError(f"agent entrypoint must be outside the target and runs: {path}")
        agent_binding = {"directory": directory, "entries": entries}
    if not task.strip():
        raise ValueError("task is empty")
    task.decode("utf-8")
    if budget is not None and (not math.isfinite(budget) or budget <= 0):
        raise ValueError("budget must be positive and finite")
    if exceptional is not None and not exceptional.strip():
        raise ValueError("--exceptional needs the reason this job is exceptional")
    if log != os.devnull and not Path(log).is_absolute():
        log = str(Path(log).resolve())
    # Pin inputs without checking out, cleaning, signing or modifying the user's repository.
    commit = run_host_git(repository, ["rev-parse", "--verify", "HEAD^{commit}"]).decode().strip()
    tree = (
        run_host_git(repository, ["rev-parse", "--verify", f"{commit}^{{tree}}"]).decode().strip()
    )
    top = Path(run_host_git(repository, ["rev-parse", "--show-toplevel"]).decode().strip())
    if top.resolve() != repository:
        raise ValueError("--repo must name the repository root")
    if prepared is not None:
        # Compare the very commit and tree retained below, not a second HEAD
        # lookup that could observe another checkout revision.
        if (prepared.get("run_id") != run or prepared.get("commit") != commit
                or prepared.get("tree") != tree or prepared.get("task_sha256")
                != hashlib.sha256(task).hexdigest()):
            raise ValueError("prepared work does not match this run, task or checked-out target")
    import importlib

    from factory_runtime.version import build_identity

    # Freeze the namespace before starting a server so cleanup can prove absence
    # even if the caller later changes TMUX_TMPDIR.
    socket_dir = Path(os.environ.get("TMUX_TMPDIR") or "/tmp").resolve()
    created = utc_now()
    kept_rules, rules_digest = _run_policy().retained(run, _run_policy().configured())
    record = dict(
        dash_instruction=dash_status.SCHEMA,
        dash_reporting_instance=secrets.token_hex(24),
        factory_version=build_identity(),
        run_rules=rules_digest,
        schema_version=SCHEMA,
        run_id=run,
        repository=str(repository),
        resolved_commit=commit,
        resolved_tree=tree,
        task_digest="sha256:" + hashlib.sha256(task).hexdigest(),
        budget_usd=budget,
        log=log,
        tmux_tmpdir=str(socket_dir),
        tmux_socket="factory-" + hashlib.sha256(str(root).encode()).hexdigest()[:20],
        created_at=created.isoformat(),
    )
    if max_minutes is not None:
        if type(max_minutes) is not int or max_minutes <= 0:
            raise ValueError("--max-minutes must be a positive integer")
        try:
            record["deadline_at"] = (created + dt.timedelta(minutes=max_minutes)).isoformat()
        except OverflowError:
            raise ValueError("--max-minutes is too large") from None
    record[_run_policy().EXCEPTIONAL] = exceptional.strip() if exceptional else None
    if agent_binding is not None:
        record["agent_bin"] = agent_binding
    if prepared is not None:
        record["prepared_work"] = prepared
    owner = None
    if _dash_requested():
        owner = importlib.import_module("harness.dash_policy").policy(root, record)
    root.parent.mkdir(parents=True, exist_ok=True)
    root.mkdir(mode=0o700)  # Existing runs, including failed launches, are never overwritten.
    from factory_runtime.kindex_workspace import mark_no_index

    mark_no_index(root)
    write_new(root / "TASK.md", task)
    if owner is not None:
        importlib.import_module("harness.dash_admission").initialize(root, record, owner)
    write_new(root / _run_policy().KEPT, kept_rules)
    write_new(root / "harness.json", (json.dumps(record, indent=2) + "\n").encode())
    return root


def load(runs: Path, run: str, *, bounded: bool = False) -> tuple[Path, dict]:
    root = run_root(runs, run)
    if bounded:
        from factory_runtime.state_admission import read_stable_regular_bytes

        doc = read_bounded_json(root / "harness.json")
    else:
        doc = read_json(root / "harness.json")
    if doc.get("schema_version") not in SCHEMAS or doc.get("run_id") != run:
        raise ValueError(
            "this command requires a local task record; "
            "historical signed runs are preserved, not adopted"
        )
    if (
        not re.fullmatch(r"factory-[0-9a-f]{20}", doc.get("tmux_socket", ""))
        or doc["tmux_socket"] != "factory-" + hashlib.sha256(str(root).encode()).hexdigest()[:20]
    ):
        raise ValueError("run socket does not match its directory")
    if "tmux_tmpdir" in doc:
        directory = doc["tmux_tmpdir"]
        if not isinstance(directory, str) or not Path(directory).is_absolute() or "\0" in directory:
            raise ValueError("invalid retained tmux directory")
    task = root / "TASK.md"
    if (
        task.is_symlink()
        or "sha256:" + hashlib.sha256(
            read_stable_regular_bytes(task, label="retained task", max_bytes=4 * 1024 * 1024)
            if bounded else task.read_bytes()
        ).hexdigest() != doc["task_digest"]
    ):
        raise ValueError("retained task changed")
    if not Path(doc["repository"]).is_absolute() or not Path(doc["repository"]).is_dir():
        raise ValueError("recorded repository is unavailable")
    return root, doc


def builder_attribution(doc: dict) -> dict:
    """Render only the retained builder identity; never consult the current installation."""
    identity = doc.get("factory_version")
    identity = dict(identity) if isinstance(identity, dict) else {}
    if doc.get("schema_version") in SCHEMAS and identity:
        identity.setdefault("name", "Factory")  # Name implicit in older Factory run records.
    name, version = identity.get("name"), identity.get("version")
    known = all(isinstance(value, str)
                and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._+-]{0,127}", value)
                for value in (name, version))
    builder = f"{name} v{version}" if known else None
    trailers = f"FactoryRun: {doc['run_id']}"
    if builder:
        trailers += f"\nBuilt-By: {builder}"
    return dict(identity=identity, commit_trailers=trailers,
                pr_line=f"PR built by {builder}" if builder else None)


def check_builder(root: Path, doc: dict, repository: Path, commit: str,
                  *, pr: dict | None = None) -> dict:
    """Check actual task commit messages and, when supplied, a fetched PR snapshot.

    Consistency with a retained local record is not cryptographic authorship proof.
    Projection/target bases are excluded; later imported history needs attribution review.
    """
    from factory_runtime.host_git import run_host_git

    exact = run_host_git(repository, ["rev-parse", "--verify", "--end-of-options",
                                     f"{commit}^{{commit}}"]).decode().strip()
    expected = builder_attribution(doc)
    result: dict[str, Any] = dict(status="unknown", expected=expected, commit=exact,
                                  commits=[], findings=[],
                                  repository=str(repository.resolve()), pr=pr,
                                  commit_trailers={}, pr_lines=[], pr_verification="not-checked")
    if not expected["pr_line"]:
        result["findings"].append("Retained builder identity/version is unknown.")
        return result
    bases = [doc["resolved_commit"]]
    if (root / "inputs").is_symlink():
        raise ValueError("input receipts directory is a symlink")
    for path in (root / "inputs").glob("*.json"):
        receipt = read_json(path)
        if receipt.get("source_commit") == doc["resolved_commit"]:
            bases.append(receipt["initial_commit"])
    ancestors = []
    for base in bases:
        if not isinstance(base, str) or not re.fullmatch(r"[0-9a-f]{40,64}", base):
            raise ValueError("invalid retained provenance base")
        try:
            run_host_git(repository, ["merge-base", "--is-ancestor", base, exact])
        except RuntimeError:
            continue  # Another author projection need not exist in this object database.
        ancestors.append(base)
    if not ancestors:
        result["findings"].append("Candidate has no retained task/projection base; scope unknown.")
        return result
    commits = run_host_git(repository, ["rev-list", exact, "--not", *ancestors]).decode().split()
    result["commits"] = commits
    for oid in commits:
        body = run_host_git(repository, ["show", "-s", "--format=%B", oid]).decode()
        # Read canonical raw trailers. Repository trailer aliases/config must not rename
        # another field into Built-By, or promote body prose into attribution.
        trailers = body.rstrip().rsplit("\n\n", 1)[-1].splitlines()
        canonical_block = all(re.fullmatch(r"[A-Za-z0-9-]+: .*", line) for line in trailers)
        actual = ([line for line in trailers
                   if line.lower().startswith(("factoryrun:", "built-by:"))]
                  if canonical_block else [])
        result["commit_trailers"][oid] = actual
        if sorted(actual) != sorted(expected["commit_trailers"].splitlines()):
            result["findings"].append(
                f"Commit {oid} needs attribution review: missing or conflicting builder trailers.")
    if pr is not None:
        if pr.get("headRefOid") != exact:
            result["findings"].append("PR head differs from the checked candidate.")
        lines = pr.get("body", "").splitlines()
        stamps = [line for line in lines
                  if line.lower().startswith(("pr built by ", "factoryrun:"))]
        result.update(pr_lines=stamps, pr_verification="checked")
        if sorted(stamps) != sorted([expected["pr_line"], f"FactoryRun: {doc['run_id']}"]):
            result["findings"].append("PR body has missing or conflicting builder attribution.")
    result["status"] = "mismatch" if result["findings"] else "consistent"
    return result


def github_command(argv: list[str], *, timeout: int = 60) -> CompletedProcess[str]:
    """Keep gh's transitive Git reads outside candidate repositories and configuration."""
    import subprocess
    import tempfile

    env = {key: os.environ[key] for key in (
        "HOME", "USER", "PATH", "LANG", "LC_ALL", "TMPDIR", "XDG_CONFIG_HOME", "GH_CONFIG_DIR",
        "GH_TOKEN", "GITHUB_TOKEN",
    ) if key in os.environ}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GH_HOST="github.com")
    with tempfile.TemporaryDirectory(prefix="factory-github-") as temporary:
        # Kindex skips a folder with this file. `factory receipts` runs without the packages that
        # `factory_runtime` imports, so it isn't written with the function there.
        (Path(temporary) / ".kindex-no-index").touch(mode=0o600)
        return subprocess.run(["gh", *argv], cwd=temporary, env=env, capture_output=True,
                              text=True, timeout=timeout)


def fetch_pr(url: str) -> dict:
    """Read GitHub's current body/head, without changing the PR or invoking a shell."""
    import subprocess

    if not re.fullmatch(r"https://github\.com/[^/]+/[^/]+/pull/[0-9]+", url):
        raise ValueError("--pr requires a GitHub pull request URL")
    try:
        fetched = github_command(["pr", "view", url, "--json", "url,body,headRefOid"])
        fetched.check_returncode()
    except (subprocess.SubprocessError, OSError) as error:
        raise ValueError("could not read PR metadata; no provenance verdict retained") from error
    pr = json.loads(fetched.stdout)
    if (not isinstance(pr, dict) or pr.get("url") != url
            or not isinstance(pr.get("body"), str) or not isinstance(pr.get("headRefOid"), str)):
        raise ValueError("unexpected PR metadata; no provenance verdict retained")
    return pr


def system_one_review(report: dict) -> dict:
    import importlib

    screen = (importlib.import_module("harness.jev_screen") if __package__
              else importlib.import_module("jev_screen"))
    return screen.builder_review(report)


def retain_provenance(root: Path, report: dict) -> Path:
    import uuid

    directory = root / "provenance"
    if directory.is_symlink():
        raise ValueError("provenance directory is a symlink")
    directory.mkdir(mode=0o700, exist_ok=True)
    path = directory / f"{uuid.uuid4().hex}.json"
    report.setdefault("pr_verification", "not-checked")
    report["system_one"] = system_one_review(report)
    report = dict(report, observed_at=dt.datetime.now(dt.UTC).isoformat())
    temporary = path.with_suffix(".tmp")
    try:
        write_new(temporary, (json.dumps(report, indent=2) + "\n").encode())
        os.link(temporary, path, follow_symlinks=False)  # Publish complete bytes, never overwrite.
    finally:
        temporary.unlink(missing_ok=True)
    message(root, "orchestrator", "host",
            f"Builder provenance {report['status']} for {report['commit']}: {path}. "
            f"PR verification: {report['pr_verification']}. "
            f"System One: {report['system_one']['status']} "
            f"({report['system_one'].get('reason', 'see retained observation')}). "
            f"Findings: {json.dumps(report['findings'])}. This checks retained identity "
            "consistency, not product acceptance or cryptographic authorship. "
            "Read the report and send the Validator a concrete assessment citing this path, "
            "uncovered claims and the next action (or why no correction is needed), using "
            "run_record.py message. Delivery alone is not a completed review.")
    return path


def publish_pr(runs: Path, run: str, repository: Path, commit: str, operation: str, *,
               body_file: Path, title: str | None = None, pr: str | None = None,
               head: str | None = None, base: str | None = None, draft: bool = False,
               github_repo: str | None = None,
               shutdown_checks: tuple[str, ...] = ()) -> dict:
    """Perform one authorized PR mutation, then inspect GitHub's actual result.

    Publication and verification are separate outcomes. Never retry a mutation because its
    subsequent read failed; the retained inbox tells the Orchestrator what remains unknown.
    """
    import subprocess

    from factory_runtime.host_git import run_host_git

    root, doc = load(runs, run)
    lifecycle = importlib.import_module("harness.run_lifecycle")
    lifecycle.refuse_terminal(root)
    require_time_remaining(doc)
    lifecycle.validate_check_names(shutdown_checks)
    actual = run_host_git(repository, ["rev-parse", "--verify", "HEAD^{commit}"]).decode().strip()
    if commit != actual:
        raise ValueError("PR operation requires the exact current candidate commit")
    if operation not in {"create", "edit"}:
        raise ValueError("PR operation must be create or edit")
    argv = ["pr", operation]
    if operation == "create":
        if (not head or not title or not github_repo
                or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", github_repo)):
            raise ValueError("PR create requires --head, --title and --github-repo OWNER/REPO")
        argv += [f"--head={head}", f"--repo=github.com/{github_repo}", "--label=Factory"]
        if base:
            argv += [f"--base={base}"]
        if draft:
            argv.append("--draft")
    else:
        if head or base or draft:
            raise ValueError("--head, --base and --draft apply only to PR create")
        if not pr or not re.fullmatch(r"https://github\.com/[^/]+/[^/]+/pull/[0-9]+", pr):
            raise ValueError("PR edit requires a GitHub PR URL")
        argv.append(pr)
    if title is not None:
        argv += [f"--title={title}"]
    argv += [f"--body-file={body_file.resolve(strict=True)}"]
    require_time_remaining(doc)
    outcome = dict(operation=operation, mutation="uncertain", verification="unavailable", pr=pr)
    if operation == "create":
        # GitHub can open it and this process die before the answer is written down.
        lifecycle.store(root / lifecycle.ASKED, dict(
            github_repo=github_repo, head=head, commit=actual,
            repository=str(repository.resolve()), expected_checks=sorted(set(shutdown_checks))))
    try:
        completed = github_command(argv)
        if completed.returncode:
            outcome["reason"] = "GitHub command failed; inspect remote state before retrying."
        else:
            outcome["mutation"] = "completed"
            url = pr if operation == "edit" else completed.stdout.strip()
            outcome["pr"] = url
            snapshot = fetch_pr(url or "")
            report = check_builder(root, doc, repository, commit, pr=snapshot)
            evidence = retain_provenance(root, report)
            if url and snapshot["headRefOid"] == actual:
                # A draft too: green checks still count only once it is no longer one.
                lifecycle.track(root, url, actual, shutdown_checks,
                                preserve_checks=operation == "edit")
                (root / lifecycle.ASKED).unlink(missing_ok=True)
            return dict(outcome, verification=report["status"], evidence=str(evidence))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        outcome["reason"] = (
            "PR mutation completed, but verification is unavailable; recheck the PR, "
            "do not repeat the mutation." if outcome["mutation"] == "completed" else
            "PR mutation outcome uncertain; inspect GitHub before retrying.")
    message(root, "orchestrator", "host", json.dumps(outcome) +
            " Review the actual remote state and report the remaining gap to the Validator.")
    return outcome


def context(runs: Path, run: str, *, with_agent_bin: bool = False) -> None:
    root, doc = load(runs, run)
    # Shell consumers parse NUL-separated values, never eval record contents.
    fields = [
        str(root),
        doc["repository"],
        doc["resolved_commit"],
        doc["resolved_tree"],
        doc["task_digest"],
        doc["tmux_socket"],
        doc["log"],
        doc.get("tmux_tmpdir", ""),
    ]
    if with_agent_bin:
        require_time_remaining(doc)
        agent_bin, custom_claude = retained_agent_bin(doc)
        entries = (doc.get("agent_bin") or {}).get("entries", {})
        legacy_cursor = "agent" in entries and "cursor-agent" not in entries
        fields.extend((agent_bin, "claude" if custom_claude else "",
                       "1" if legacy_cursor else ""))
    for value in fields:
        if not isinstance(value, str) or "\0" in value:
            raise ValueError("invalid context field")
        sys.stdout.buffer.write(value.encode() + b"\0")


#: How long a supervisor (a lane watchdog) waits for another writer's lock on an inbox; then it
#: gives up and retries at its next check rather than block its supervision.
SUPERVISOR_WAIT_S = 5.0


def append_record(path: Path, payload: bytes, *, wait_s: float | None = None,
                  once: Callable[[bytes], bool] | None = None, since: int | None = None,
                  at_offset: Callable[[int], None] | None = None) -> bool:
    """Serialize appends; retain a killed writer's fragment separately from later rows.

    With ``wait_s``, a writer that cannot take the lock within that long raises instead of
    waiting on whoever holds it: a supervisor must not block on another writer.

    With ``once``, a writer that may already have written this row (a retry) decides under the
    lock, so two retrying at once write it once: ``once`` says whether rows read from ``since``
    (or the last 64 KiB) hold it. When the complete rows do, nothing is written. When the
    unterminated tail is it whole (a writer killed before its newline), only the newline is
    written, which completes that row. Returns whether anything was written.

    With ``at_offset``, report the durable payload's byte offset from this writer's own
    file position. A size observed before taking the lock can belong to another event.
    """
    fd = os.open(
        path, os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600
    )
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"message sink is not a regular file: {path}")
        _flock(fd, fcntl.LOCK_EX, wait_s, "message sink", path)
        start = os.fstat(fd).st_size
        interrupted = start and os.pread(fd, 1, start - 1) != b"\n"
        if once is not None:
            begin = (_row_start(fd, since) if since is not None and 0 <= since <= start
                     else max(0, start - 65536))
            complete, _, tail = os.pread(fd, start - begin, begin).rpartition(b"\n")
            if once(complete):
                return False
            if interrupted and once(tail):
                payload, interrupted = b"\n", False
        if interrupted:
            payload = b"\n" + payload
        try:
            written = 0
            while written < len(payload):
                count = os.write(fd, payload[written:])
                if count < 1:
                    raise OSError("message append made no progress")
                written += count
            os.fsync(fd)
        except OSError:
            # The same inode lock excludes other appenders until rollback completes.
            os.ftruncate(fd, start)
            os.fsync(fd)
            raise
        if at_offset is not None:
            position = os.lseek(fd, 0, os.SEEK_CUR) - len(payload) + int(bool(interrupted))
        if interrupted:
            print(f"factory: preserved interrupted message fragment in {path}", file=sys.stderr)
    finally:
        os.close(fd)
    parent = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(parent)
    finally:
        os.close(parent)
    if at_offset is not None:
        at_offset(position)
    return True


def _flock(fd: int, operation: int, wait_s: float | None, what: str, path: object) -> None:
    """Take ``operation`` (``LOCK_EX`` or ``LOCK_SH``) on ``fd``, waiting on whoever holds the
    lock; with ``wait_s``, at most that long, then raising OSError."""
    if wait_s is None:
        fcntl.flock(fd, operation)
        return
    deadline = time.monotonic() + wait_s
    while True:
        try:
            fcntl.flock(fd, operation | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise OSError(f"{what} stayed locked for {wait_s:g} s: {path}") from None
            time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))


#: Who may write to an inbox.
SENDERS = frozenset({"validator", "orchestrator", "coder", "tester", "host", "dispatcher",
                     "founder", "seat-supervisor"})


def message(root: Path, recipient: str, sender: str, text: str, *, log: str = os.devnull,
            wait_s: float | None = None, once_since: int | None = None) -> None:
    """Append ``text`` to the recipient's inbox (and, optionally, ``log``).

    With ``once_since`` (an ``inbox_end`` taken before a first attempt), a retry: the message is
    written only if the inbox does not already hold it from there, decided under the inbox's
    lock (``append_record``), and the log gets nothing when it is not written.
    """
    if recipient not in {"validator", "orchestrator"}:
        raise ValueError("author messages use tmux_lane_message.sh to preserve role boundaries")
    if sender not in SENDERS:
        raise ValueError("unknown sender")
    if root.is_symlink():
        raise ValueError("run directory is a symlink")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory = root / recipient
    if directory.is_symlink():
        raise ValueError("inbox directory is a symlink")
    directory.mkdir(mode=0o700, exist_ok=True)
    payload = (
        json.dumps(dict(sender=sender, text=text, ts=dt.datetime.now(dt.UTC).isoformat(),
                        message_digest=hashlib.sha256(text.encode()).hexdigest())) + "\n"
    ).encode()
    # Decisions and handoffs always persist, regardless of optional console logging.
    if not append_record(
            directory / "inbox.jsonl", payload, wait_s=wait_s, since=once_since,
            once=None if once_since is None else (lambda rows: _holds(rows, sender, text))):
        return  # already in the inbox: nothing was written, so nothing to log
    if log != os.devnull:
        try:
            append_record(Path(log), payload, wait_s=wait_s)
        except OSError as error:
            print(f"factory: message queued; optional log failed: {error}", file=sys.stderr)


def _inbox_directory(root: Path, recipient: str) -> int:
    """The recipient's directory, opened only where ``message`` writes: not through a linked
    run directory or a linked recipient directory. Raises OSError otherwise."""
    if root.is_symlink():
        raise OSError(f"{root} is a symlink")
    return os.open(root / recipient, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)


def inbox_end(root: Path, recipient: str, *, wait_s: float | None = None) -> int:
    """The recipient's inbox size, read under the inbox's lock: a message written after this
    is at or past it.

    A writer holds the lock from its append to its sync or its rollback (``append_record``), so
    a size read without it could count a row that is then rolled back, and a message written
    next would start before the offset, or wholly before it. Under the lock the size is where
    committed rows end (or a killed writer's unterminated row). With ``wait_s``, a reader that
    cannot take the lock within that long raises OSError, as a writer does.

    An inbox that is not a regular file in a real directory (missing, a link, a folder, or
    under a linked directory) is 0: a message can be written only once it is one, and then
    from its start.
    """
    try:
        directory = _inbox_directory(root, recipient)
    except OSError:
        return 0
    try:
        fd = os.open("inbox.jsonl", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                     dir_fd=directory)
    except OSError:
        return 0
    finally:
        os.close(directory)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return 0
        _flock(fd, fcntl.LOCK_SH, wait_s, "inbox", root / recipient / "inbox.jsonl")
        return os.fstat(fd).st_size
    finally:
        os.close(fd)


def _row_start(fd: int, offset: int) -> int:
    """Where the row holding byte ``offset`` starts: ``offset`` itself at a row's start.

    ``inbox_end`` takes an offset under the inbox's lock: a row's start, or the end of a row a
    killed writer left unterminated. One saved before it did (a watcher's state from an earlier
    version) can count another writer's append that was then rolled back, so the row written
    next starts before it. A read from the offset starts at that row."""
    position = offset
    while position > 0:
        size = min(4096, position)
        newline = os.pread(fd, size, position - size).rfind(b"\n")
        if newline >= 0:
            return position - size + newline + 1
        position -= size
    return 0


def _holds(rows: bytes, sender: str, text: str, digest: str | None = None) -> bool:
    """Whether ``rows`` hold this message from ``sender``."""
    digest = digest or hashlib.sha256(text.encode()).hexdigest()
    for line in rows.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if (isinstance(row, dict) and row.get("message_digest") == digest
                and row.get("sender") == sender and row.get("text") == text):
            return True
    return False


#: The Kindex tools a coordinator calls (observed on Antigravity seats in two runs, each asking
#: a person every time; `status` in the d07-kit run): reads, Kindex's own reads of company
#: knowledge, its session tag, and saving what it learned. Changing or removing what is
#: already there still asks.
AGY_SEAT_KINDEX_TOOLS = ("search", "show", "context", "ask", "list_nodes", "watch_list", "status",
                         "kinbase_status", "kinbase_explain", "add", "learn",
                         "tag_start", "tag_update", "tag_resume")
#: The same reads as typed commands (an Antigravity Orchestrator typed `kin search`).
AGY_SEAT_KINDEX_COMMANDS = ("search", "show", "context")
#: The harness programs a coordinator runs (prompts/orchestrate.md, the dispatcher loop and
#: inbox_wake stop in the start prompt, status.sh in the field runs).
AGY_SEAT_SCRIPTS = ("dispatcher.py", "run_record.py", "inbox_wake.py", "tmux_lane_message.sh",
                    "status.sh", "git_read.py", "lane_needs.py")


def agy_kindex_servers(home: Path, repository: Path,
                       authorized: Sequence[str]) -> tuple[list[str], list[str]]:
    """Which Kindex connections a seat may use without asking, and why any other is left to ask.

    The operator says which they are (``[antigravity] kindex``, `model_settings.kindex`): a name
    that merely looks like Kindex's gets nothing. One of the operator's own two Antigravity lists
    has to define each. The plugins of the repository the seat trusts (native_session.AGY_PLUGIN)
    load too, and can only take a name away, by defining it differently. A list or plugin folder
    that can't be read leaves it unknown which server a name reaches, so every name asks."""

    own = [home / ".gemini/config/mcp_config.json",
           home / ".gemini/antigravity-cli/mcp_config.json"]
    plugins = repository / ".agents/plugins"
    try:
        # Not glob, which passes over a folder it may not open.
        theirs = [plugins / name / "mcp_config.json" for name in sorted(os.listdir(plugins))]
    except FileNotFoundError:
        theirs = []
    except OSError:
        return [], [f"{plugins} can't be read, so every Kindex call asks"]
    found: dict[str, list[object]] = {}
    mine: set[str] = set()
    for path in [*own, *theirs]:
        try:
            servers = json.loads(path.read_text(encoding="utf-8")).get("mcpServers", {})
            for name, server in servers.items():
                found.setdefault(name, []).append(server)
                if path in own and isinstance(server, dict) and server:
                    mine.add(name)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except (OSError, ValueError, AttributeError, RecursionError):
            return [], [f"{path} can't be read, so every Kindex call asks"]
    allowed, asks = [], []
    for name in authorized:
        entries = found.get(name, [])
        if name not in mine:
            asks.append(f"your own Antigravity lists define no connection named {name}")
        elif any(entry != entries[0] for entry in entries):
            asks.append(f"Antigravity's lists disagree about {name}, so its calls ask")
        else:
            allowed.append(name)
    return allowed, asks


def agy_seat_settings(repository: str, root: Path, tools: Path, python: str, role: str,
                      kindex: Sequence[str] = ("kindex",)) -> str:
    """Antigravity's own per-session settings (`--settings`, never saved) for a coordinator
    seat, so its dispatcher loop (which is how it reads its inbox) runs with nobody at the pane.

    Its terminal sandbox cannot start this runtime's Python ("operation not permitted"), and
    Auto mode runs an allowed command inside it, so the seat runs in accept-edits mode with the
    sandbox off (resident_command): exactly the commands listed here run without asking, as a
    person approved them in the field runs; every other command asks. It trusts the run's
    folders and reads outside the workspace (Factory's prompts, the lane clones it reviews).

    ``kindex`` names the operator's Kindex connections (agy_kindex_servers)."""

    allow = [f"mcp({server}/{tool})" for server in kindex for tool in AGY_SEAT_KINDEX_TOOLS]
    allow.append("command(ls)")
    allow += [f"command(kin {name})" for name in AGY_SEAT_KINDEX_COMMANDS]
    native = shlex.quote(python)
    for script in AGY_SEAT_SCRIPTS:
        path = shlex.quote(str(tools / script))
        # The model sometimes writes `python3 <script>` instead of the full interpreter path,
        # and the rules are literal prefixes; the script path is still exact either way.
        allow += ([f"command(bash {path})", f"command({path})"] if script.endswith(".sh")
                  else [f"command({native} {path})", f"command(python3 {path})",
                        f"command(python {path})"])
    # dash_status.py is allowed by command, not as a program. Either seat reads this run's report
    # status, and the Validator, whose instructions have it report, also prepares its arguments:
    # `update` prints them and writes nothing (an older run is told to name the run, not its
    # folder: dash_status.instruction). `record` writes the report's row, and asks. What
    # follows an allowed prefix can neither make these write nor point them at another run.
    # Antigravity matches word by word, so a path with a space is quoted as a shell command has to.
    status = shlex.quote(str(tools / "dash_status.py"))
    run = shlex.quote(str(root))
    reads = [f"show --root {run}", "--help"]
    if role == "validator":
        reads += [f"update --root {run}", f"update --run {shlex.quote(root.name)}"]
    allow += [f"command({name} {status} {read})" for read in reads
              for name in (native, "python3", "python")]
    # Raising an alarm must not itself wait for a person. Only ``post``: ``answer`` records the
    # person's own word, and ``resolve`` closes what they were told.
    alarm = shlex.quote(str(tools / "escalate.py"))
    allow += [f"command({name} {alarm} post {option})"
              for option in (f"--root {run}", "--help")
              for name in (native, "python3", "python")]
    return json.dumps({"trustedWorkspaces": [repository, str(root)],
                       "allowNonWorkspaceAccess": True, "enableTerminalSandbox": False,
                       "permissions": {"allow": allow}})


def agy_seat_support(executable: str | None, root: Path) -> str:
    """Empty when the installed Antigravity takes per-session ``--settings`` and ``--mode``
    (neither is in its published CLI reference, and no seat contract probes them); otherwise
    why not, and the seat starts as before. Probed once per run, kept in the run root."""

    import subprocess

    record = root / "agy-seat-support.json"
    try:
        kept = json.loads(record.read_text())
        if kept.get("executable") == executable and isinstance(kept.get("reason"), str):
            return kept["reason"]
    except (OSError, ValueError):
        pass
    reason = "" if executable else "agy is not on PATH"
    if executable:
        try:
            # A one-shot read of its help, not a session: Popen, apart from run() calls.
            with subprocess.Popen([executable, "--help"], stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, text=True,
                                  env=_without_otel()) as shown:
                text, _ = shown.communicate(timeout=20)
            # Whole flags only: every Antigravity lists --model, which contains "--mode".
            missing = [flag for flag in ("--settings", "--mode")
                       if not re.search(rf"(?<![\w-]){flag}(?![\w-])", text or "")]
            if missing:
                reason = f"{executable} --help does not list {' or '.join(missing)}"
        except (OSError, subprocess.SubprocessError) as error:
            reason = f"{executable} --help could not be read ({error})"
    try:
        write_new(record, json.dumps({"executable": executable, "reason": reason}).encode())
    except OSError:
        pass  # Kept only to probe once; a retry probes again.
    return reason


def resident_command(agent: str, model: str, effort: str, prompt: str, root: Path,
                     settings: str = "", policy_args: Sequence[str] = ()) -> list[str]:
    """CLI adapters describe syntax, never an approved-model list.

    ``policy_args`` are Codex settings the run rules decided, last so they outrank the rest."""
    settings_module = importlib.import_module("harness.model_settings")
    settings_module.resident_program(agent, model)
    sandbox = os.environ.get("FACTORY_LANE_SANDBOX", "on")
    if sandbox not in {"on", "off"}:
        raise ValueError("FACTORY_LANE_SANDBOX must be on or off")
    unrestricted = sandbox == "off"
    model_args = ["--model", model] if model else []
    if agent == "codex":
        effort_args = ["-c", f'model_reasoning_effort="{effort}"'] if effort else []
        permission_args = (
            ["--dangerously-bypass-approvals-and-sandbox"] if unrestricted
            else ["--sandbox", "workspace-write", "--ask-for-approval", "on-request"]
        )
        return [
            "codex",
            *permission_args,
            "--add-dir",
            str(root),
            # Not the operator's login shell: its profile can rebuild PATH (booking#199).
            "-c",
            "allow_login_shell=false",
            "--no-alt-screen",
            *model_args,
            *effort_args,
            *policy_args,
            prompt,
        ]
    if agent in {"claude", "agy"}:
        effort_args = ["--effort", effort] if effort else []
        head = [agent, "--add-dir", str(root),
                *(["--dangerously-skip-permissions"] if unrestricted else []),
                # Without prompts the seat gets no mode: one started with both still asked.
                *(["--mode", "accept-edits"]
                  if agent == "agy" and settings and not unrestricted else []),
                *(["--settings", settings] if agent == "agy" and settings else []),
                *model_args, *effort_args]
        return [*head, *(["--prompt-interactive"] if agent == "agy" else ["--"]), prompt]
    if agent == "muse":
        return ["muse", *(["--yolo"] if unrestricted else []), *model_args,
                *(["--reasoning-effort", effort] if effort else []), prompt]
    if agent == "cursor-agent":
        return ["cursor-agent", *(["--yolo", "--sandbox", "disabled", "--trust"]
                           if unrestricted else []), *model_args, prompt]
    if agent == "prime-agent":
        return [
            "prime-agent",
            *model_args,
            *(["--thinking", effort] if effort else []),
            "--",
            prompt,
        ]
    if agent == "ollama":
        return [
            "ollama",
            "launch",
            "codex",
            "--model",
            model,
            "--",
            "--sandbox",
            "workspace-write",
            prompt,
        ]
    raise ValueError(
        f"no resident CLI adapter for {agent}; add its invocation syntax, not a model approval"
    )


def capture_output(root: Path, role: str) -> None:
    """Retain tmux's output stream; this endpoint never writes to the terminal."""
    path = root / f"{role}-lane.log"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW
                 | os.O_NONBLOCK, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("terminal output log must be a regular file")
        while data := cast(BufferedReader, sys.stdin.buffer).read1(65536):
            offset = 0
            while offset < len(data):
                count = os.write(fd, data[offset:])
                if count <= 0:
                    raise OSError("terminal log append made no progress")
                offset += count
    finally:
        os.close(fd)


# A seat registers within a second or two; this bounds a seat that hangs before it can.
SEAT_REGISTRATION_SECONDS = 30


class SeatStartFailed(RuntimeError):
    """A coordinator's window opened, but its seat stopped or never registered."""


def sandboxed() -> bool:
    """Whether a macOS sandbox confines this process. The first tmux client forks the run's
    server, so the server and every seat inherit that sandbox: the seats cannot exec setuid
    tools such as ps, and their writes outside the sandbox fail."""
    if sys.platform != "darwin":
        return False
    import ctypes

    try:
        check = ctypes.CDLL("/usr/lib/libSystem.B.dylib").sandbox_check
    except (OSError, AttributeError):
        return False
    check.restype = ctypes.c_int
    check.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
    return check(os.getpid(), None, 0) != 0


def last_lane_line(log: Path) -> str:
    """The wrapper's last word on a seat, from the tail of its lane log."""
    try:
        with open(log, "rb") as stream:
            stream.seek(max(0, os.fstat(stream.fileno()).st_size - 65536))
            lines = stream.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        lines = []
    # Pane output shares the log and may leave a partial line ahead of the wrapper's.
    said = [line[line.index("lane-agent:"):] for line in lines if "lane-agent:" in line]
    return said[-1] if said else f"see {log}"


# gh reads these before its own keyring; a user signed in only through them keeps that sign-in.
GITHUB_ENV = ("GH_TOKEN", "GITHUB_TOKEN", "GH_HOST")
OTEL_ENV = ("FACTORY_OTEL", "FACTORY_OTEL_ENDPOINT", "FACTORY_OTEL_HEADERS",
            "FACTORY_OTEL_USER_ID")
# What tmux may carry. Never a header value: a tmux server keeps the argv of the client that
# started it, -e values included, for its whole life, and any local process can read it.
# Seats and lanes read headers from ~/.harness/secrets/FACTORY_OTEL_HEADERS instead.
TMUX_OTEL_ENV = ("FACTORY_OTEL", "FACTORY_OTEL_ENDPOINT", "FACTORY_OTEL_USER_ID")


def _telemetry_on() -> bool:
    return bool(os.environ.get("FACTORY_OTEL_ENDPOINT", "").strip()) and os.environ.get(
        "FACTORY_OTEL") != "off"
# Certificate-trust paths, not secrets; harness/run_context.sh lists the same for lanes.
CA_ENV = ("NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE",
          "CURL_CA_BUNDLE", "NIX_SSL_CERT_FILE")


def _without_otel() -> dict[str, str]:
    return {key: value for key, value in os.environ.items()
            if key not in {"FACTORY_OTEL", "FACTORY_REQUIRE_DASH"}
            and not key.startswith(("FACTORY_OTEL_", "FACTORY_DASH_"))}


def seat_status(root: Path, role: str) -> dict[str, Any]:
    """What a coordinator seat's native session has itself reported, and nothing inferred.

    ``phase`` names the session's last report: ``starting`` until it reports that it started
    (it may be showing the operator a folder-trust or sign-in question), then ``started``,
    ``prompt-observed`` and ``stop-reported``. The operator's own hooks may reject a prompt or
    continue past a stop, so neither report is called acceptance or completion. A delivery is
    ``queued``, ``submitted``, ``observed`` or ``unknown`` (``persistent_lane.OUTSTANDING``);
    ``observed`` means the session reported receiving it, and nothing stronger is known.
    ``background`` counts what the last stop report said will wake the session again by itself.
    """
    import importlib

    if not (root / f"{role}-persistent.json").exists():
        return {"native": False,
                "detail": "this seat has no resident native session record"}
    lane = (importlib.import_module("harness.persistent_lane") if __package__
            else importlib.import_module("persistent_lane"))
    try:
        seen = lane.inspect(root, role)
    except (OSError, ValueError, KeyError) as error:
        return {"native": True, "process_state": "unavailable", "detail": str(error)}
    return {
        "native": True,
        "transport": seen.get("transport", "stream"),
        "launcher": seen.get("launcher"),
        "session_id": seen.get("session_id"),
        "session_started": seen.get("session_started"),
        "phase": seen.get("phase"),
        "background": seen.get("background", 0),
        "last_native_event": seen.get("last_native_event"),
        "prompt_reports": seen.get("prompt_reports"),
        "stop_reports": seen.get("stop_reports", seen.get("turns")),
        "process_state": seen.get("process_state"),
        "worker": seen.get("worker"),
        "deliveries": {key: value.get("state")
                       for key, value in (seen.get("deliveries") or {}).items()},
    }


def status_summary(root: Path, doc: dict[str, Any]) -> str:
    """A few lines a person can read: seats, lanes, the latest validation and open questions.
    ``status`` without ``--summary`` keeps the full record for tools."""
    import importlib

    lines = [f"run {root.name}: {doc.get('repository')} @ {str(doc.get('resolved_commit'))[:12]}"]
    if "deadline_at" in doc:
        state = " (reached)" if seconds_left(doc) == 0 else ""
        lines.append(f"  time limit   {doc['deadline_at']}{state}")
    for role, seat in doc.get("seats", {}).items():
        state = (f"{seat['phase']}, process {seat.get('process_state')}"
                 if seat.get("native") and seat.get("phase")
                 else seat.get("detail", "no native session"))
        lines.append(f"  {role:<12} {state}")
    for watch in sorted((root / "tmux-lanes").glob("*-watch.json")):
        slot = watch.name[:-len("-watch.json")]
        try:
            record = read_json(watch)
            native = root / "tmux-lanes" / f"{slot}-persistent.json"
            phase = read_json(native).get("phase") if native.is_file() else None
        except (OSError, ValueError):
            lines.append(f"  {slot:<12} lane record unreadable")
            continue
        dialog = record.get("dialog")
        kinds = (dialog.get("kinds") or []) if isinstance(dialog, dict) else []
        held = [kind for kind in kinds if kind not in seat_attention.NOTICE_ONLY]
        lines.append(f"  {slot:<12} lane {record.get('status')}"
                     + (f", session {phase}" if phase else "")
                     + (", done line seen" if record.get("completion_claim") else "")
                     + (f", waiting at a dialog ({', '.join(held)})" if held else "")
                     + (", open question" if "open_question" in kinds else ""))
    validation = [row for row in doc.get("validation") or [] if isinstance(row, dict)]
    if validation:
        # Attempt directories are random ids: the latest is the one that finished last.
        last = max(validation, key=lambda row: str(row.get("finished_at")
                                                   or row.get("started_at") or ""))
        commit = (last.get("candidate") or {}).get("commit") or last.get("requested_commit", "")
        lines.append(f"  validation   {len(validation)} attempt(s); latest {last.get('status')} "
                     f"exit {last.get('exit_code')} on {str(commit)[:12]}"
                     + (f" ({last['error']})" if last.get("error") else ""))
    else:
        lines.append("  validation   none yet")
    dialogue = (importlib.import_module("harness.lane_dialogue") if __package__
                else importlib.import_module("lane_dialogue"))
    try:
        for row in dialogue.pending_questions(root):
            first = (str(row.get("text") or "").strip().splitlines() or [""])[0]
            lines.append(f"  question     {row.get('question_id')} from {row.get('lane')}: "
                         f"{first[:100]}")
    except (OSError, ValueError, dialogue.LaneDialogueError):
        lines.append("  questions    dialogue journal unreadable")
    lines.append("Full record: run without --summary.")
    return "\n".join(lines)


def tmux_command(doc: dict) -> list[str]:
    import shutil

    selector = os.environ.get("FACTORY_TMUX") or "tmux"
    executable = shutil.which(selector)
    if executable is None:
        raise ValueError(f"FACTORY_TMUX executable is unavailable: {selector}")
    return [str(Path(executable).absolute()), "-L", doc["tmux_socket"]]


def attach(runs: Path, run: str) -> NoReturn:
    """Replace the CLI with the client for this run's private session."""
    _, doc = load(runs, run)
    tmux = tmux_command(doc)
    env = _without_otel()
    if directory := doc.get("tmux_tmpdir"):
        env["TMUX_TMPDIR"] = directory
    os.execve(tmux[0], [*tmux, "attach", "-t", f"={run}"], env)


def _capacity_binding(root: Path) -> Binding:
    """Read the original pins. Never retrofit a new identity or adopt untracked work."""
    from harness.capacity_scope import Binding

    # Reject non-regular entries before reading task bytes, including a FIFO.
    with os.scandir(root) as entries:
        names = set()
        for entry in entries:
            if not entry.is_file(follow_symlinks=False):
                raise ValueError("unaccounted run state requires reconciliation")
            names.add(entry.name)
    _, doc = load(root.parent, root.name)
    binding = Binding.retained(root, doc)
    allowed = {"TASK.md", "harness.json", ".kindex-no-index", _run_policy().KEPT}
    if "dash_admission" in doc:
        # Only the provisioned marker and this simulation's fenced journal. Never
        # treat an ordinary resident launch, or arbitrary files, as accounted work.
        admission = importlib.import_module("harness.dash_admission")
        allowed.update(admission.capacity_files(root, doc, binding.key))
    if names - allowed:
        raise ValueError("unaccounted run state requires reconciliation")
    retained_agent_bin(doc)
    return binding


def _select_dispatch(root: Path, only: str, *, synthetic: bool = False) -> Controller | None:
    """Freeze the owner selection under the resident locks, before preparing either launch."""
    if only and os.path.lexists(root / "lifecycle-terminal.json"):
        raise ValueError(f"run {root.name} has finished; nothing is restarted")
    if not _dash_required(root, read_json(root / "harness.json")):
        return None
    _, doc = load(root.parent, root.name)
    admission = importlib.import_module("harness.dash_admission")
    controller = admission.Controller(root, doc)
    controller.select(only, synthetic=synthetic)
    return controller


def operator_command(action: str, run: str, runs: Path, *extra: str) -> str:
    """The command that reaches this run with the Factory that holds it.

    Only a run started by `factory` can name `factory`: the one on PATH may be another
    installation, which cannot read a run this checkout made."""
    if os.environ.get("FACTORY_ATTACH_VIA_CLI") == "1":
        return shlex.join(["factory", action, run, "--runs", str(runs), *extra])
    return shlex.join([sys.executable, str(Path(__file__).resolve()), action,
                       "--runs", str(runs), "--run", run, *extra])


def _require_restart_window(tmux: list[str], run: str, only: str, env: dict[str, str],
                            runs: Path) -> None:
    """Observe the exact retained server and window, without creating either."""
    import subprocess

    state = _session_state(tmux, run, env)
    if state == "absent":
        raise ValueError(f"run {run}'s session is gone; restart the whole run with "
                         f"`{operator_command('resume', run, runs)}`")
    if state != "live":
        raise ValueError(f"run {run}'s session could not be read; nothing was started")
    try:
        windows = subprocess.run([*tmux, "list-windows", "-t", f"={run}", "-F", "#W"],
                                 capture_output=True, text=True, env=env, timeout=10)
    except (OSError, subprocess.SubprocessError):
        raise ValueError(f"run {run}'s windows could not be read; nothing was started") from None
    if windows.returncode:
        raise ValueError(f"run {run}'s windows could not be read; nothing was started")
    if only in windows.stdout.splitlines():
        raise ValueError(f"run {run} still has its {only} window; nothing was started")


def _require_new_session(tmux: list[str], run: str, env: dict[str, str]) -> None:
    """A whole-run start must see the retained session absent without changing it."""
    state = _session_state(tmux, run, env)
    if state == "live":
        raise ValueError("run session already exists; existing sessions are never replaced")
    if state != "absent":
        raise ValueError(f"run {run}'s session could not be read; nothing was started")


def _coordinator_prompt(root: Path, doc: dict, resources: Path, role: str, agent: str,
                        declaration: str = "") -> tuple[str, str]:
    """Render the same selected seat text for read-only admission and startup."""
    tools = Path(__file__).resolve().parent
    run = root.name
    directive = "validate" if role == "validator" else "orchestrate"
    agy_observer = role == "orchestrator" and agent == "agy"
    completion = (
        "Remain in this conversation until the Validator completes the task. "
        f"At completion run {sys.executable} {tools}/inbox_wake.py stop "
        f"--root {root} to stop inbox polling. "
    )
    if agy_observer:
        completion = (
            "After giving a review, immediately return to the dispatcher loop. An assessment "
            "or an empty observation leaves the run open for another review. Keep polling in "
            "this same conversation until the Validator explicitly stops the run's inbox "
            "polling. Use the dispatcher's inbox_stopped result to tell when to exit. "
        )
    waiting = ""
    agents = (importlib.import_module("harness.agents") if __package__
              else importlib.import_module("agents"))
    if role == "validator" and not agents.coordinator_wake_resume(agent):
        # Only a Validator seat Factory runs in Claude Code is woken (inbox_wake). Any other,
        # the kickoff conversation included, sees a lane's question only if it waits for it.
        wait = shlex.join([sys.executable, str(tools / "dispatcher.py"), "--run", run,
                           "--root", str(root), "--observe", "--inbox", "validator",
                           "--until-inbox-stopped", "--after", "CURSORS_JSON"])
        waiting = (
            "Nothing wakes you when a lane asks a question, reports or exits, so never stop "
            f"without a wait running: {wait} --wait-seconds 30. It returns as soon as a "
            "message reaches your inbox or a lane exits, or inbox_stopped is true. Begin "
            "with {}; retain and pass the returned cursors to the next call. If you can run "
            "a command in the background and be told when it exits, run it that way with "
            "--wait-seconds 3600 and start it again after acting on each result; otherwise "
            "call it again after each action. "
        )
        completion = waiting + completion
    prompt = (
        f"Act as Factory {role}. Read {resources}/prompts/{directive}.md, "
        f"{resources}/docs/SOFTWARE-FACTORY.md and {root}/TASK.md. "
        f"Run {run}; repository {doc['repository']}; commit {doc['resolved_commit']}. "
        f"Use the harness at {tools}. Read {root}/{role}/inbox.jsonl when checking progress. "
        "Both coordinators review actual code and tests at the initial approach, first useful "
        "increment, material progress and each correction round under Regular quality "
        "check-ins. Guide early; drop unproductive arguments immediately. Escalate an "
        "unresolved issue or disputed importance to the user after three to four meaningful "
        "correction rounds; consensus is not required. "
        f"{completion}"
        "Use relevant Kindex history before scans and material decisions. "
        "Current user instructions govern. Preserve assigned agents and models. "
        "Do not create a catalog, signatures, waivers or approval paperwork."
    )
    if "deadline_at" in doc:
        prompt += (f" The run stops at {doc['deadline_at']}. Leave time for checks and "
                   "handoff. Report unfinished work and stop at the limit.")
    if doc.get("dash_instruction") == dash_status.SCHEMA:
        prompt += f" Script {tools}/dash_status.py, run directory {root}. "
        prompt += dash_status.instruction(
            run, role, binding=doc.get("dash_admission"),
            instance=dash_status.reporting_instance(doc),
        )
    # Old runs retain their exact initial prompt; upgrading must not break resume.
    if declaration:
        prompt += " " + declaration
    if isinstance(doc.get("factory_version"), dict) and doc["factory_version"].get("name"):
        prompt += f" Retained builder attribution: {json.dumps(builder_attribution(doc))}."
    if role == "orchestrator":
        until_stopped = " --until-inbox-stopped" if agy_observer else ""
        prompt += (
            f" Continuously read all lane activity using {tools}/dispatcher.py "
            f"--run {run} --root {root} --observe{until_stopped} "
            "--wait-seconds 30 --after CURSORS_JSON. "
            "Begin with {}; retain and pass the returned cursors to the next call."
        )
        if not agy_observer:
            prompt += " Keep observing and acting on concrete findings until task completion."
    if agent == "agy":
        # Only the harness commands are allowed for this seat (agy_seat_settings); a
        # helper script it writes for itself asks a person, as the field runs showed.
        prompt += (
            f" Run harness programs as {sys.executable} {tools}/<program>, and read their "
            "output directly: do not write or run helper scripts or python -c to parse it. "
            f"Read any repository's git history only with {sys.executable} "
            f"{tools}/git_read.py -C <path> <log|show|diff|status|rev-parse|merge-base|"
            "ls-files|branch --list> [args]; it runs the same git read without asking."
        )
    return prompt, waiting


def _coordinator_directory(root: Path, role: str) -> Path:
    directory = root / role
    if directory.is_symlink():
        raise ValueError(f"{role} inbox directory is a symlink")
    if os.path.lexists(directory) and not directory.is_dir():
        raise FileExistsError(f"{role} inbox directory is not a directory")
    return directory


def _check_retained_prompt(path: Path, prompt: str, prior: str = "") -> bool:
    """Check the retained input without creating it; kickoff accepts its earlier text."""
    if not os.path.lexists(path):
        return False
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("retained initial coordinator input is not a regular file")
        if path.name == "BRIEF.md":
            # Preserve the established compatibility with the pre-inbox-wait brief.
            retained = stream.read(len(prompt.encode()) + 1)
            if retained not in (prompt.encode(), prior.encode()):
                raise ValueError("retained kickoff brief changed")
        else:
            # Match the original text comparison (including universal newlines)
            # but refuse substituted files and avoid buffering an unbounded input.
            data = stream.read(len(prompt.encode()) * 2 + 1)
            if data.decode().replace("\r\n", "\n").replace("\r", "\n") != prompt:
                raise ValueError("retained initial coordinator prompt changed")
    return True


def _coordinator_inputs(root: Path, doc: dict, resources: Path, role: str, agent: str,
                        declaration: str = "", *, create: bool = False,
                        required: bool = False) -> tuple[Path, str]:
    directory = _coordinator_directory(root, role)
    prompt, waiting = _coordinator_prompt(root, doc, resources, role, agent, declaration)
    if create and not required:
        directory.mkdir(mode=0o700, exist_ok=True)
    if agent == "claude" or doc.get("dash_instruction") == dash_status.SCHEMA:
        path = directory / "initial-prompt.txt"
        if not _check_retained_prompt(path, prompt):
            if required:
                raise ValueError("missing retained initial coordinator prompt")
            if create:
                write_new(path, prompt.encode())
    if agent == "kickoff" and role == "validator":
        path = directory / "BRIEF.md"
        if not _check_retained_prompt(path, prompt, prompt.replace(waiting, "", 1)):
            if required:
                raise ValueError("missing retained kickoff brief")
            if not create:
                return directory, prompt
            try:
                write_new(path, prompt.encode())
            except FileExistsError:
                # Preserve the existing exact validation of a concurrently retained brief.
                if not _check_retained_prompt(path, prompt, prompt.replace(waiting, "", 1)):
                    raise
    return directory, prompt


def _coordinator_session(root: Path, role: str) -> str | None:
    """An absent id permits a new conversation; a retained id must be usable."""
    import uuid

    path = root / f"{role}-session-id"
    if not os.path.lexists(path):
        return None
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("retained coordinator session id is not a regular file")
        data = stream.read(4097)
        try:
            if len(data) > 4096:
                raise ValueError("oversized id")
            session = data.decode("utf-8").strip()
            uuid.UUID(session)
        except ValueError:
            raise ValueError("retained coordinator session id is malformed") from None
    return session


class _CoordinatorReadiness(NamedTuple):
    choices: dict[str, dict[str, str]]
    agent_bin: str
    custom_claude: bool
    resources: Path
    declaration: str
    required: bool
    # The selected invocation path and its resolved local target are both significant.
    executables: dict[str, tuple[str, str, str]]
    sessions: dict[str, str | None]
    deliveries: dict[str, dict]
    launchers: dict[str, tuple[str, ...]]
    probe_cache: dict[tuple, str]
    prompts: dict[str, str]
    remaining: Callable[[], float]


def _run_policy() -> ModuleType:
    return (importlib.import_module("harness.run_policy") if __package__
            else importlib.import_module("run_policy"))


def _process_worker(root: Path, role: str) -> dict[str, Any] | None:
    """The process a coordinator registered, or None without a well-formed receipt."""
    try:
        row = read_json(root / f"{role}-process.json")
    except (OSError, ValueError):
        return None
    worker = row.get("worker")
    if (row.get("schema") != "factory-worker-process/1" or row.get("slot") != role
            or not isinstance(worker, dict)):
        return None
    identity = {key: worker.get(key) for key in ("pid", "started")}
    return identity if _is_worker(identity) else None


def _is_worker(value: object) -> bool:
    return (isinstance(value, dict) and value.keys() == {"pid", "started"}
            and type(value["pid"]) is int and value["pid"] > 1
            and isinstance(value["started"], str) and 0 < len(value["started"]) <= 128)


def _is_choices(value: object) -> bool:
    settings = (importlib.import_module("harness.model_settings") if __package__
                else importlib.import_module("model_settings"))
    return (isinstance(value, dict) and value.keys() == set(settings.ROLES)
            and all(isinstance(chosen, dict) and chosen.keys() == set(settings.FIELDS)
                    and all(isinstance(field, str) and "\0" not in field
                            for field in chosen.values()) and chosen["agent"]
                    for chosen in value.values()))


def _coordinator_starts(root: Path) -> list[dict[str, Any]]:
    """Every retained coordinator start, oldest first. One row that is not exactly what this
    module writes makes the whole record unusable: what it says is then not known."""
    try:
        fd = os.open(root / START_LOG, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return []
    with os.fdopen(fd, encoding="utf-8") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > 4 * 1024 * 1024:
            raise ValueError("coordinator starts are not a bounded regular record")
        rows = [json.loads(line) for line in stream.read().splitlines()]
    for row in rows:
        if (not isinstance(row, dict) or row.get("schema_version") != START_SCHEMA
                or row.get("role") not in ("validator", "orchestrator")
                or not _is_choices(row.get("choices"))
                or not isinstance(row.get("session"), str | None)
                or not (row.get("state") == "planned" and row.get("worker") is None
                        or row.get("state") in ("started", "bound")
                        and _is_worker(row.get("worker")))):
            raise ValueError("coordinator starts are malformed")
    return rows


def _append_starts(root: Path, rows: list[dict[str, Any]]) -> None:
    fd = os.open(root / START_LOG, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write("".join(json.dumps(row, sort_keys=True) + "\n" for row in rows).encode())
        stream.flush()
        os.fsync(stream.fileno())


def _confirmed_start(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """One role's last confirmed start, with the conversation bound to it later if its id was
    not known at the time. A start is bound once, and only on its own worker."""
    start = None
    for row in rows:
        if row["state"] == "started":
            start = row
        elif row["state"] == "bound":
            if (start is None or start["session"] is not None or row["session"] is None
                    or (row["worker"], row["choices"]) != (start["worker"], start["choices"])):
                raise ValueError("a conversation is bound to no such start")
            start = {**start, "session": row["session"]}
    return start


def _record_coordinator_starts(root: Path, state: str, choices: dict[str, dict[str, str]],
                               judged: dict[str, Any],
                               prior: dict[str, dict[str, Any] | None]) -> None:
    """Keep what each coordinator is about to start on, and again once it has: only the second
    is evidence. A seat whose own process did not register is not confirmed."""
    rows = []
    for role, decision in judged.items():
        if state == "planned":
            _started_selection(root, role, bind=True)  # Before the next worker takes its place.
        worker = _process_worker(root, role) if state == "started" else None
        if state == "started" and worker in (None, prior[role]):
            continue
        rows.append({
            "schema_version": START_SCHEMA, "state": state, "role": role, "choices": choices,
            "ts": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
            "session": _coordinator_session(root, role), "worker": worker,
            "policy": decision.record() if decision.fast else None,
        })
    if rows:
        _append_starts(root, rows)


def _legacy_selection(root: Path, role: str) -> dict[str, str] | None:
    """What a coordinator from before START_LOG ran on, from the launcher its process receipt
    followed. A launcher newer than the receipt belongs to an attempt that never registered."""
    if _process_worker(root, role) is None:
        return None
    registered = (root / f"{role}-process.json").stat().st_mtime_ns
    launchers = [(path.stat().st_mtime_ns, path) for path in (root / role).glob("launch-*.sh")
                 if path.is_file() and not path.is_symlink()]
    earlier = [entry for entry in launchers if entry[0] <= registered]
    if not earlier:
        return None
    given = dict(word.split("=", 1) for word in shlex.split(max(earlier)[1].read_text(),
                                                          comments=True) if "=" in word)
    chosen = {field: given.get(f"FACTORY_{role.upper()}_{field.upper()}")
              for field in ("agent", "model", "effort")}
    return cast(dict[str, str], chosen) if None not in chosen.values() else None


def _started_selection(root: Path, role: str, bind: bool = False) -> dict[str, str] | None:
    """The exact selection this coordinator is known to have started on, or None.

    A start whose conversation is known is recognized by that conversation. Until then it is
    recognized by its worker, which must be the last one this role registered; a conversation
    that worker has reported since is bound to the start, once, when ``bind`` says a start has
    passed every check: one that is refused leaves the record as it was. Evidence that is absent,
    malformed or another start's is never permission: the start is then judged as a new one."""
    try:
        rows = [row for row in _coordinator_starts(root) if row["role"] == role]
        if not rows:
            # Only a run from before starts were recorded may go by its launcher instead.
            legacy = _run_policy().generation(root)["schema_version"] == LEGACY_SCHEMA
            return _legacy_selection(root, role) if legacy else None
        start = _confirmed_start(rows)
        session = _coordinator_session(root, role)
        if start is None:
            return None
        if start["session"] is not None:
            if session != start["session"]:
                return None
        elif _process_worker(root, role) != start["worker"]:
            return None
        elif bind and session is not None:
            _append_starts(root, [{
                **start, "state": "bound", "session": session,
                "ts": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
            }])
    except (OSError, ValueError):
        return None
    return cast(dict[str, str], start["choices"][role])


def _coordinator_policy(root: Path, doc: dict, role: str, chosen: dict[str, str]) -> Any:
    """Judge one coordinator's start. Restarting exactly what is known to have started is never
    refused, and only Fast is settled anew; a restart on another selection is a new choice."""
    policy = _run_policy()
    resume = _started_selection(root, role) == chosen
    decision = policy.decide(
        lambda: policy.facts(run=root.name, repository=Path(doc["repository"]), role=role,
                             **chosen),
        resume=resume,
        rules=lambda: policy.held_to(root),
    )
    policy.require_reason(root, chosen["agent"], chosen["model"], restart=resume)
    return decision


def _coordinator_choices(root: Path) -> dict[str, dict[str, str]]:
    """What each role runs on. While the operator's configuration cannot be read, a run that
    started before comes back on what it is known to have started on; a new one does not start."""
    settings = (importlib.import_module("harness.model_settings") if __package__
                else importlib.import_module("model_settings"))
    billing = os.environ.get("FACTORY_SEAT_BILLING", "plan")
    if billing not in {"plan", "metered"}:
        raise ValueError("FACTORY_SEAT_BILLING must be plan or metered")
    if billing == "metered":
        raise ValueError(
            "resident coordination uses the signed-in plan; "
            "metered authors require explicit lane spend caps"
        )
    try:
        settings.configuration(os.environ)
    except (OSError, ValueError):
        try:
            started = [row for row in _coordinator_starts(root) if row["state"] == "started"]
        except (OSError, ValueError):
            started = []
        if not started:
            raise
        # Each coordinator's own last start speaks for it, and the newest for the other roles.
        return {**started[-1]["choices"],
                **{row["role"]: row["choices"][row["role"]] for row in started}}
    # A coordinator whose model used up its plan stays on what took over, for the whole run.
    next_best = (importlib.import_module("harness.next_best") if __package__
                 else importlib.import_module("next_best"))
    return {**{role: settings.resolve(role) for role in settings.ROLES}, **next_best.seats(root)}


def coordinator_executable_on_path(
    program: str, agent_bin: str, entries: dict[str, str], path: str,
) -> str | None:
    """The coordinator uses a retained binding, then ordinary PATH (never lane runtime dirs)."""
    if agent_bin and program == "cursor-agent" and "agent" in entries and program not in entries:
        raise ValueError(
            "retained Cursor binding uses ambiguous agent; select a new run with dedicated "
            "cursor-agent; nothing was started"
        )
    if agent_bin and program in entries:
        return str(Path(agent_bin) / program)
    settings = (importlib.import_module("harness.model_settings") if __package__
                else importlib.import_module("model_settings"))
    return settings.executable_on_path(program, path)


def _coordinator_executable(role: str, program: str, agent_bin: str, doc: dict) -> str:
    executable = coordinator_executable_on_path(
        program, agent_bin, doc["agent_bin"]["entries"] if agent_bin else {},
        os.environ.get("PATH", os.defpath),
    )
    if executable is None:
        raise ValueError(f"{role} executable is unavailable: {program}")
    # A bare name could fall through PATH after ENOENT from a missing interpreter.
    return executable


def _coordinator_host_path(agent_bin: str) -> str:
    trusted = (importlib.import_module("harness.trusted_start") if __package__
               else importlib.import_module("trusted_start"))
    path = trusted.native_host_path(os.environ.get("PATH", ""))
    return os.pathsep.join((agent_bin, path)) if agent_bin else path


def _coordinator_seat_env(root: Path, doc: dict, resources: Path,
                          choices: dict[str, dict[str, str]], agent: str,
                          agent_bin: str, custom_claude: bool, *,
                          seat_settings: str = "") -> dict[str, str]:
    """Build the seat's shared non-secret invocation context, also used by discovery."""
    agents = (importlib.import_module("harness.agents") if __package__
              else importlib.import_module("agents"))
    home = Path(__file__).resolve().parent.parent
    tmux = tmux_command(doc)
    socket_directory = doc.get("tmux_tmpdir")
    agent_path = _coordinator_host_path(agent_bin)
    env = {
        key: os.environ[key]
        # TMUX_TMPDIR places the run's tmux socket; a seat without it reaches another server.
        # CLAUDE_CONFIG_DIR and CODEX_HOME are the operator's agent profiles, and
        # FACTORY_CLAUDE_LAUNCHER the command they start Claude Code with.
        # FACTORY_OPERATOR_PATH reaches the Validator's endgame checks, never the seat's PATH.
        for key in ("HOME", "USER", "PATH", "TMPDIR", "TMUX_TMPDIR", "TERM", "SHELL", "LANG",
                    "CODEX_HOME", "CLAUDE_CONFIG_DIR", "FACTORY_CLAUDE_LAUNCHER",
                    "FACTORY_OPERATOR_PATH",
                    # What the operator chose for the lanes this seat will start.
                    "FACTORY_LANE_GUIDANCE", "FACTORY_READABLE_ROOTS")
        if key in os.environ
    }
    # Certificate-trust paths (e.g. a TLS-inspecting network's CA bundle), opt-in only.
    if os.environ.get("FACTORY_SEAT_TRUST") == "1":
        env["FACTORY_SEAT_TRUST"] = "1"
    if os.environ.get("FACTORY_PASS_CA_CERTS") == "1":
        env["FACTORY_PASS_CA_CERTS"] = "1"
        env.update({key: os.environ[key] for key in CA_ENV if os.environ.get(key)})
    env["PATH"] = agent_path
    if seat_settings:
        # Its allow rules also accept `python3 <script>`; that must be this interpreter.
        env["PATH"] = os.pathsep.join((str(Path(sys.executable).parent),
                                       env.get("PATH", os.defpath)))
    if custom_claude:
        env["FACTORY_CLAUDE_LAUNCHER"] = "claude"
    if socket_directory:
        env["TMUX_TMPDIR"] = socket_directory
    # Reuse the adapter's credential declarations. Plan mode never inherits API keys.
    adapter = agents.harness("codex" if agent == "ollama" else agent)
    for key in adapter.api_env:
        env.pop(key, None)
    env.update(
        TERM=(env["TERM"] if env.get("TERM") not in {None, "", "dumb"} else "xterm-256color"),
        FACTORY_HOME=str(resources),
        FACTORY_TMUX=tmux[0],
        PYTHONPATH=str(home),
        FACTORY_PYTHON=sys.executable,
        FACTORY_RUNS_DIR=str(root.parent),
        FACTORY_CONTROL_ROOT=str(root),
        FACTORY_TMUX_SOCKET=doc["tmux_socket"],
        FACTORY_LANE_SANDBOX=os.environ.get("FACTORY_LANE_SANDBOX", "on"),
        FACTORY_LOG=doc["log"],
        CLAUDE_CODE_ENABLE_PROMPT_SUGGESTION="false",
    )
    # Explicit role/model assignments reach the Validator so delegation preserves them.
    for assigned_role, settings in choices.items():
        for field, value in settings.items():
            env[f"FACTORY_{assigned_role.upper()}_{field.upper()}"] = value
    return env


def _coordinator_launcher(program: str, agent_bin: str, custom_claude: bool,
                          cwd: Path, remaining: Callable[[], float], *,
                          seat_env: dict[str, str] | None = None) -> tuple[str, ...]:
    """Choose a launcher in its seat context."""
    native = (importlib.import_module("harness.native_session") if __package__
              else importlib.import_module("native_session"))
    # Direct callers may supply a minimal fixture context; production always
    # supplies the shared seat environment, without role credentials.
    env = dict(seat_env) if seat_env is not None else {
        name: os.environ[name] for name in (
            "HOME", "USER", "PATH", "TMPDIR", "TERM", "SHELL", "LANG",
            "CODEX_HOME", "CLAUDE_CONFIG_DIR", "FACTORY_CLAUDE_LAUNCHER",
            "FACTORY_OPERATOR_PATH",
        ) if name in os.environ
    }
    if seat_env is None:
        env["TERM"] = (env["TERM"] if env.get("TERM") not in {None, "", "dumb"}
                       else "xterm-256color")
        if agent_bin:
            env["PATH"] = os.pathsep.join((agent_bin, env.get("PATH", os.defpath)))
        if custom_claude:
            env["FACTORY_CLAUDE_LAUNCHER"] = "claude"
    launcher = native.resolve_launcher(env, executable=program, cwd=cwd)
    if remaining() <= 0:
        raise ValueError("expired prelaunch proof")
    # Bind the inputs even when a different environment would resolve to the
    # same path.
    context = hashlib.sha256(json.dumps([str(cwd), env], sort_keys=True).encode()).hexdigest()
    return (*launcher.pin(), context)


def _coordinator_readiness(
    root: Path, doc: dict, only: str = "", declaration: str = "", *, required: bool = False,
    binding: tuple[str, ...] = (), probe_cache: dict[tuple, str] | None = None,
    remaining: Callable[[], float] = lambda: 30.0,
) -> _CoordinatorReadiness:
    """Resolve exact local coordinator inputs without starting native clients."""
    choices = _coordinator_choices(root)
    resources = resource_home()
    lifecycle = importlib.import_module("harness.run_lifecycle")
    lifecycle.check_validator_mode(root, choices["validator"]["agent"], required=required)
    agent_bin, custom_claude = retained_agent_bin(doc)
    agents = (importlib.import_module("harness.agents") if __package__
              else importlib.import_module("agents"))
    executables = {}
    sessions = {}
    deliveries = {}
    launchers = {}
    prompts = {}
    if probe_cache is None:
        probe_cache = {}
    for role in ((only,) if only else ("validator", "orchestrator")):
        chosen = choices[role]
        agent, model, effort = (chosen[k] for k in ("agent", "model", "effort"))
        directory, prompt = _coordinator_inputs(
            root, doc, resources, role, agent, declaration, required=required,
        )
        if role == "validator" and agent == "kickoff":
            # A human-held Validator has no local program to probe or launch.
            continue
        _coordinator_policy(root, doc, role, chosen)  # Refused before anything is spent.
        if agents.coordinator_wake_resume(agent):
            prompt_path = directory / "initial-prompt.txt"
            if os.path.lexists(prompt_path):
                fd = os.open(prompt_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, "rb") as stream:
                    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                        raise ValueError("retained coordinator prompt is not a regular file")
                    raw = stream.read(len(prompt.encode()) * 2 + 1)
                if raw.decode().replace("\r\n", "\n").replace("\r", "\n") != prompt:
                    raise ValueError("retained initial coordinator prompt changed")
            else:
                raw = prompt.encode()
            prompts[role] = hashlib.sha256(raw).hexdigest()
            session = _coordinator_session(root, role)
            lane = (importlib.import_module("harness.persistent_lane") if __package__
                    else importlib.import_module("persistent_lane"))
            try:
                prior = lane.retained(root, role, session or "")
            except (OSError, ValueError):
                if role not in binding or session is not None:
                    raise ValueError(
                        "retained coordinator delivery record conflicts with session",
                    ) from None
                # A just-launched native seat can publish its marker and receive
                # input between our two reads. Only that expected transition may
                # be retried, and it must name the conversation in the receipt.
                session = _coordinator_session(root, role)
                try:
                    prior = lane.retained(root, role, session or "")
                    confirmed = session is not None and prior.get("session_id") == session
                except (OSError, ValueError):
                    confirmed = False
                if not confirmed:
                    raise ValueError(
                        "retained coordinator delivery record conflicts with session",
                    ) from None
            if role in binding and session is not None:
                if _coordinator_session(root, role) != session:
                    raise ValueError("selected coordinator session changed")
            sessions[role] = session
            deliveries[role] = prior
        argv = (
            agents.harness(agent).persistent_turn(
                model=model, effort=effort, cwd=Path(doc["repository"]),
            ).argv if agents.coordinator_wake_resume(agent) else resident_command(
                agent, model, effort, "", root)
        )
        program = argv[0]
        if agent == "claude":
            # An explicit launcher or the operator's `cl` may work without
            # an independently discoverable claude program.
            try:
                path = _coordinator_executable(role, program, agent_bin, doc)
            except ValueError:
                path = program
            launchers[role] = _coordinator_launcher(
                path, agent_bin, custom_claude, Path(doc["repository"]), remaining,
                seat_env=_coordinator_seat_env(
                    root, doc, resources, choices, agent, agent_bin, custom_claude,
                ),
            )
        else:
            path = _coordinator_executable(role, program, agent_bin, doc)
        resolved = str(Path(path).resolve())
        if model and agent in {"agy", "cursor-agent"}:
            key = ("native-model", role, path, resolved, model)
            if key not in probe_cache:
                lane_agent = importlib.import_module("harness.lane_agent")
                budget = min(20.0, remaining())
                if budget <= 0:
                    raise ValueError("native model availability deadline elapsed")
                lane_agent.verify_native_catalog(
                    agent, model, path, cwd=Path(doc["repository"]), timeout=budget,
                    environ=_coordinator_seat_env(
                        root, doc, resources, choices, agent, agent_bin, custom_claude,
                    ),
                )
                probe_cache[key] = model
        executables[role] = (program, path, resolved)
    return _CoordinatorReadiness(
        choices, agent_bin, custom_claude, resources, declaration, required, executables, sessions,
        deliveries, launchers, probe_cache, prompts, remaining,
    )


def _check_coordinator_readiness(
    root: Path, doc: dict, expected: _CoordinatorReadiness, only: str = "", *,
    materialized: bool = False, launched: tuple[str, ...] = (),
) -> None:
    current = _coordinator_readiness(
        root, doc, only, expected.declaration, required=expected.required or materialized,
        binding=tuple(role for role in launched
                      if role in expected.sessions and expected.sessions[role] is None),
        probe_cache=expected.probe_cache, remaining=expected.remaining,
    )
    # A newly launched client may choose its conversation. The first observed id
    # becomes retained immediately; later observations cannot lose or replace it.
    newly_bound = {
        role: session for role, session in current.sessions.items()
        if role in launched and role in expected.sessions
        and expected.sessions[role] is None and session is not None
    }
    retained_sessions = {**expected.sessions, **newly_bound}
    if (current._replace(required=expected.required, deliveries=expected.deliveries)
            != expected._replace(sessions=retained_sessions)):
        raise ValueError("selected coordinator inputs changed; nothing new was started")
    lane = (importlib.import_module("harness.persistent_lane") if __package__
            else importlib.import_module("persistent_lane"))
    for role, prior in expected.deliveries.items():
        lane.require_delivery_progress(prior, current.deliveries[role])
    expected.sessions.update(newly_bound)
    expected.deliveries.update(current.deliveries)


def start(runs: Path, run: str, only: str = "", *,
          capacity: Broker | None = None) -> Decision | None:
    """Start a run's coordinators, or with ``only`` just that one seat again, in the run's live
    session: the one way back for an Orchestrator that ended while lanes still work."""
    mode = os.environ.get("FACTORY_HOST_CAPACITY", "off")
    if capacity is not None or mode != "off":
        from harness import host_capacity

        # An exclusive preview or an injected offline simulation. Neither reaches
        # tmux, agent setup or the native startup unwind, including on --seat.
        try:
            root = run_root(runs, run)
        except (OSError, ValueError) as error:
            return host_capacity.Decision("refused", str(error))
        return host_capacity.start(root, only, lambda: _capacity_binding(root), capacity, mode)

    from factory_runtime.storage import run_storage_lock

    root = run_root(runs, run)
    guard: Callable[[], None] | None = None
    readiness: _CoordinatorReadiness | None = None
    with run_storage_lock(root), run_storage_lock(root, lifecycle=True):
        # Even a resumable exit must keep its terminal record when the budget is spent.
        require_time_remaining(load(runs, run)[1])
        controller = _select_dispatch(root, only)
        if controller is None:
            lifecycle = importlib.import_module("harness.run_lifecycle")
            if not only and lifecycle.reopen_incomplete(root):
                print(f"Factory {run}: resuming a run its Validator left incomplete",
                      file=sys.stderr)
            _start_locked(runs, run, only)
            return None
        tmux = tmux_command(controller.doc)
        env = _without_otel()
        if directory := controller.doc.get("tmux_tmpdir"):
            env["TMUX_TMPDIR"] = directory

        if only:
            # Keep the existing zero-connection refusal for invalid restart windows.
            _require_restart_window(tmux, run, only, env, root.parent)

        def budget() -> float:
            wall = min(controller.operation["identity_expires_at"],
                       controller.grant["expires_at"]) - time.time()
            if controller.proof_deadline:
                return min(wall, controller.proof_deadline - time.monotonic())
            if controller.preclaim_deadline:
                return min(wall, controller.preclaim_deadline - time.monotonic())
            return wall

        def check_eligibility() -> None:
            nonlocal readiness
            refusal = importlib.import_module("harness.dash_policy").DashError

            if time.time() >= controller.operation["identity_expires_at"]:
                raise refusal("expired prelaunch proof")
            try:
                require_time_remaining(controller.doc)
                if tmux_command(controller.doc) != tmux:
                    raise ValueError("configured tmux changed; nothing was started")
                if only:
                    _require_restart_window(tmux, run, only, env, root.parent)
                else:
                    _require_new_session(tmux, run, env)
                if readiness is None:
                    readiness = _coordinator_readiness(
                        root, controller.doc, only, controller.owner.declaration,
                        # A higher authorized generation follows a confirmed start.
                        # Freeze this fact even while the claim updates local state.
                        required=controller.operation["generation"] > 1, remaining=budget,
                    )
                else:
                    _check_coordinator_readiness(root, controller.doc, readiness, only)
            except (OSError, RuntimeError, ValueError) as error:
                # Before this attempt's fence there is nothing to reconcile.
                # Once fenced, the normal interrupted-dispatch path holds it.
                if controller.state.get("operation_id") == controller.operation["operation_id"]:
                    raise
                raise refusal(str(error)) from None

        guard = check_eligibility
    # Recheck under the controller's locks just before spending the generation
    # and at launch. An eligibility loss after claim is held, not retried.
    with controller.dispatch(guard=guard):
        print(controller.owner.declaration, flush=True)
        _start_locked(runs, run, only, dispatch=controller, readiness=readiness)
    return None


def _start_locked(runs: Path, run: str, only: str = "", *,
                  dispatch: Controller | None = None,
                  readiness: _CoordinatorReadiness | None = None) -> None:
    import importlib
    import shutil
    import subprocess

    agents = (importlib.import_module("harness.agents") if __package__
              else importlib.import_module("agents"))

    root, doc = load(runs, run)
    if _dash_required(root, doc):
        if dispatch is None or dispatch.root != root or dispatch.only != only:
            raise ValueError("Dash admission held: missing dispatch proof")
        if readiness is None:
            raise ValueError("Dash admission held: missing coordinator readiness")
        dispatch.require_dispatch()
    # A warning, not a refusal: stub seats in tests run anywhere. Real agents in a sandbox fail
    # when they save state outside it, so the operator hears it before they do.
    confined = sandboxed()
    if confined:
        print("factory: warning: this shell is inside a macOS sandbox, which the run's tmux "
              "server and every seat inherit; start runs from a shell outside it", file=sys.stderr)
    tools = Path(__file__).resolve().parent
    home = tools.parent
    resources = readiness.resources if readiness else resource_home()
    agent_bin, custom_claude = (
        (readiness.agent_bin, readiness.custom_claude) if readiness else retained_agent_bin(doc)
    )
    agent_path = _coordinator_host_path(agent_bin)
    # Panes change cwd to the target repository; keep the executable selected here.
    tmux = tmux_command(doc)
    socket_directory = doc.get("tmux_tmpdir")
    tmux_env = _without_otel()
    if socket_directory:
        tmux_env["TMUX_TMPDIR"] = socket_directory
    otel = {key: os.environ[key] for key in TMUX_OTEL_ENV
            if key in os.environ} if _telemetry_on() else {}
    if otel and "FACTORY_OTEL_HEADERS" in os.environ:
        print("Factory telemetry: FACTORY_OTEL_HEADERS from the environment reaches only this "
              "process; seats and lanes read ~/.harness/secrets/FACTORY_OTEL_HEADERS",
              file=sys.stderr)
    otel_args = [arg for key, value in otel.items() for arg in ("-e", f"{key}={value}")]
    # Keep header values out of the command retained by tmux for each pane.
    clean_env = ["env", "-i"]
    if otel:
        clean_env = ["env", "-S", "-i " + " ".join(f"{key}=${{{key}}}" for key in otel)]
    socket_env = ["env", f"TMUX_TMPDIR={socket_directory}"] if socket_directory else []
    retry = shlex.join([sys.executable, str(tools / "run_record.py"), "start",
                        "--runs", str(root.parent), "--run", run,
                        *(["--seat", only] if only == "orchestrator" else [])])
    if only:
        _require_restart_window(tmux, run, only, tmux_env, root.parent)
    elif dispatch is not None:
        _require_new_session(tmux, run, tmux_env)
    elif subprocess.run([*tmux, "has-session", "-t", f"={run}"],
                        capture_output=True, env=tmux_env).returncode == 0:
        raise ValueError("run session already exists; existing sessions are never replaced")
    # A seat's earlier life may still be stopping although its tmux session is gone: a wrapper
    # that was signalled waits for its program and writes its exit record last. Below, a seat
    # is said to have stopped during startup when its exits journal grows, and that journal is
    # one file for every life of the seat, its rows naming no process. So the earlier life is
    # waited for first, by the exact processes its receipt names (PID and start time), and
    # for a bounded time; if it is still stopping, nothing is started. It is never signalled.
    lane_watchdog = (importlib.import_module("harness.lane_watchdog") if __package__
                     else importlib.import_module("lane_watchdog"))
    prior_workers: dict[str, dict] = {}
    for role in ((only,) if only else ("validator", "orchestrator")):
        receipt = root / f"{role}-process.json"
        earlier = lane_watchdog.await_previous_owner(receipt)
        if earlier is None:
            raise ValueError(
                f"cannot tell whether the previous {role} has stopped ({receipt.name} or the "
                f"process table could not be read); nothing was started. Retry with: {retry}")
        if earlier:
            named = ", ".join(f"{row['role']} pid {row['pid']}" for row in earlier)
            raise ValueError(
                f"the previous {role} is still stopping ({named}) after "
                f"{lane_watchdog.PREVIOUS_OWNER_WAIT_S:g}s; nothing was started and it was not "
                f"signalled. Retry once it has ended, with: {retry}")
        if dispatch is not None and receipt.exists():
            prior_workers[role] = read_json(receipt)["worker"]
    if os.path.isdir(root / "telemetry" / "open"):
        try:
            telemetry = importlib.import_module("harness.telemetry")
        except ImportError:
            pass
        else:
            telemetry.close_abandoned(root)
    choices = readiness.choices if readiness else _coordinator_choices(root)
    if not only:
        importlib.import_module("harness.seat_takeover").supersede(root)
    (importlib.import_module("harness.next_best") if __package__
     else importlib.import_module("next_best")).keep(root, choices, whole=not only)
    selected = {role: choices[role]["agent"] for role in ("validator", "orchestrator")}
    # The task record stays immutable; startup records the actual selected adapter separately.
    lifecycle = importlib.import_module("harness.run_lifecycle")
    # A run recorded before validator-mode.json names its kickoff Validator only in harness.json.
    kickoff = ("kickoff" in (selected["validator"], doc.get("validator_agent"))
               or importlib.import_module("harness.seat_supervisor").kickoff_validator(root))
    required = readiness is not None and readiness.required
    if required:
        lifecycle.check_validator_mode(root, selected["validator"], required=True)
    else:
        lifecycle.record_validator_mode(root, selected["validator"])
    commands = []
    # Scripts are emitted only once the final role-specific dispatch guard has
    # completed. Its retained delivery witness travels to the actual consumer.
    launch_files: dict[str, tuple[Path, list[str], list[str], list[str], Path | None]] = {}
    judged: dict[str, Any] = {}
    prior_processes: dict[str, dict[str, Any] | None] = {}
    for role, agent in selected.items():
        if only and role != only:
            continue
        model, effort = choices[role]["model"], choices[role]["effort"]
        directory, prompt = _coordinator_inputs(
            root, doc, resources, role, agent,
            dispatch.owner.declaration if dispatch is not None else "", create=True,
            required=required,
        )
        prompt_file = directory / "initial-prompt.txt"
        if agent == "kickoff" and role == "validator":
            continue
        decision = _coordinator_policy(root, doc, role, choices[role])
        if decision.warning:
            print(f"factory: warning: run rules: {decision.warning}", file=sys.stderr)
        judged[role] = decision
        prior_processes[role] = _process_worker(root, role)
        # Claude Code's own files are never read or written here. A folder it has not seen asks
        # its trust question in the seat's window, for the operator to answer; until the session
        # reports that it started, the seat's status is "starting" and nothing is typed into it.
        # Only Claude Code is hosted for a seat by the lane wrapper. An Antigravity seat is
        # its own interactive session in its window. Nothing is typed into it: it reads its
        # inbox through its own dispatcher loop, which its per-session settings allow.
        native_stream = agents.coordinator_wake_resume(agent)
        seat_settings = ""
        if agent == "agy":
            selected_bin = agent_bin and "agy" in doc["agent_bin"]["entries"]
            installed = (
                readiness.executables[role][1] if readiness else
                str(Path(agent_bin) / "agy") if selected_bin else shutil.which("agy")
            )
            why = agy_seat_support(installed, root)
            if why:
                print(f"Factory {run}: the {role} seat is Antigravity's own interactive session, "
                      f"started as before and worked by a person in its window: {why}.")
            else:
                settings = (importlib.import_module("harness.model_settings") if __package__
                            else importlib.import_module("model_settings"))
                following = (importlib.import_module("harness.next_best") if __package__
                             else importlib.import_module("next_best"))
                kindex, asks = agy_kindex_servers(
                    Path.home(), Path(doc["repository"]),
                    settings.kindex(following.environment(root)))
                for reason in asks:
                    print(f"factory: warning: {role} seat: {reason}", file=sys.stderr)
                seat_settings = agy_seat_settings(doc["repository"], root, tools, sys.executable,
                                                  role, kindex)
                print(f"Factory {run}: the {role} seat is Antigravity's own interactive session. "
                      "It reads its inbox through its own dispatcher loop; its harness commands "
                      "Kindex, and git reads are allowed for this session only.")
        if native_stream:
            extra = ["--add-dir", str(root)]
            if os.environ.get("FACTORY_LANE_SANDBOX", "on") == "off":
                # FACTORY_LANE_SANDBOX=off selects the permissive mode, as the native flag.
                extra.append("--dangerously-skip-permissions")
            # A flag after --add-dir terminates its variadic arguments in both CLIs.
            # A retained session id means this start is a retry: resume that conversation, or the
            # lane refuses the new one as "native conversation changed".
            session = root / f"{role}-session-id"
            resume = ((readiness.sessions[role] or "") if readiness is not None else
                      session.read_text().strip() if session.is_file() else "")
            built = agents.harness(agent).persistent_turn(
                model=model, effort=effort, cwd=Path(doc['repository']), resume=resume,
                extra=extra)
            argv = list(built.argv)
            # Claude Code gets no permission mode from here: neither "default" forced over
            # the configured one, nor a bypass. FACTORY_LANE_SANDBOX=off is the configuration
            # that adds its native permissive flag (above).
        else:
            argv = resident_command(
                agent, model, effort, prompt, root, settings=seat_settings,
                policy_args=_run_policy().codex_arguments(decision.fast),
            )
        if readiness:
            program, executable, _ = readiness.executables[role]
            if argv[0] != program:
                raise ValueError(f"{role} executable selection changed")
            argv[0] = executable
        else:
            argv[0] = _coordinator_executable(role, argv[0], agent_bin, doc)
        if agent == "ollama":
            # Reuse the authors' availability guard: `ollama launch` can otherwise
            # download a missing model. Naming a model is not permission to install it.
            available = subprocess.run(
                ["bash", "-c", 'source "$1"; factory_require_ollama_model factory "$2" "$3"',
                 "factory-model-availability", str(tools / "model_availability.sh"),
                 f"FACTORY_{role.upper()}_MODEL", model],
                capture_output=True, text=True,
                env={**tmux_env, "PATH": agent_path},
            )
            if available.returncode:
                raise ValueError(available.stderr.strip() or "Ollama model is unavailable")
        env = _coordinator_seat_env(root, doc, resources, choices, agent, agent_bin,
                                    custom_claude, seat_settings=seat_settings)
        if agent == "claude":
            env.update(_run_policy().claude_environment(decision.fast))
        if readiness is None and model and agent in {"agy", "cursor-agent"}:
            lane_agent = importlib.import_module("harness.lane_agent")
            lane_agent.verify_native_catalog(
                agent, model, argv[0], environ=env, cwd=Path(doc["repository"]),
            )
        # Only the Validator receives the existing, explicit GitHub environment.
        if role == "validator":
            env.update({key: os.environ[key] for key in GITHUB_ENV if key in os.environ})
        channel = f"factory-ready-{role}-{secrets.token_hex(8)}"
        handoff = (directory / f"handoff-{channel}.json"
                   if native_stream and readiness is not None else None)
        exits = root / f"{role}-exits.jsonl"
        wrapper = [
            sys.executable,
            str(tools / "lane_agent.py"),
            "run",
            "--slot",
            role,
            "--run-root", str(root),
            *(["--persistent", "--session-agent", agent,
               "--session-file", str(root / f"{role}-session-id"),
               "--prompt-arg", str(prompt_file), "--plan-only"]
              if native_stream else ["--terminal"]),
            "--log",
            str(root / f"{role}-lane.log"),
            "--exits",
            str(exits),
            "--ready-channel",
            channel,
        ]
        capture = shlex.join([
            sys.executable, str(tools / "run_record.py"), "capture",
            "--runs", str(root.parent), "--run", run, "--to", role,
        ])
        # Install the output pipe from inside this pane before starting the CLI,
        # so even the first model output reaches resident oversight. No input pipe.
        # Use this pane identity even in a detached window. A bare =target expands in zsh.
        pipe = shlex.join([*socket_env, *tmux, "pipe-pane", "-O", "-t"])
        pipe += ' "$TMUX_PANE" ' + shlex.quote(capture)
        # tmux takes a command of at most ~16 KB, and a long operator PATH, the prompt and a
        # seat's settings exceed it. The command goes in a launcher file made for this attempt;
        # credentials stay on the short tmux command, as before, and never reach the disk.
        secrets_here = [key for key in GITHUB_ENV if key in env]
        launcher = directory / f"launch-{channel}.sh"
        prefix = [shlex.join(clean_env),
                  *(shlex.quote(f"{k}={v}") for k, v in env.items() if k not in secrets_here),
                  *(f'${{{key}+"{key}=${key}"}}' for key in secrets_here)]
        launch_files[role] = (launcher, prefix, wrapper, argv, handoff)
        start = shlex.join(["env", *(f"{key}={env[key]}" for key in secrets_here),
                            "/bin/sh", str(launcher)])
        commands.append((role, channel, exits.stat().st_size if exits.exists() else 0,
                         pipe + " && exec " + start))
    def stopped(role: str, before: int) -> str:
        exits = root / f"{role}-exits.jsonl"
        if exits.exists() and exits.stat().st_size > before:
            return (f"the {role} stopped during startup; "
                    f"{last_lane_line(root / f'{role}-lane.log')}")
        return ""

    # A restarted run's seats wait on their inbox. A stop an earlier seat left at completion
    # would keep the new ones from ever being woken (and end an agy Orchestrator's loop), so
    # once nothing can refuse the start it moves aside, kept. A kickoff Validator's stop is its
    # close, which stays final.
    kept = None
    # A restarted seat joins the live session; only a whole start creates (and on failure ends) one.
    require_time_remaining(doc)
    created = bool(only)
    creating = False  # tmux may make the session before an interrupt reaches us
    window_created = False
    if dispatch is not None:
        dispatch.require_dispatch()
        if not only and lifecycle.reopen_incomplete(root):
            dispatch.terminal = None
            print(f"Factory {run}: resuming a run its Validator left incomplete", file=sys.stderr)
    launched: list[str] = []

    def watcher(words: list[str] | None = None, **options: Any) -> subprocess.Popen:
        # The host watcher stays outside tmux so it can verify teardown after the session
        # disappears. It inherits GitHub access and Factory telemetry settings.
        lifecycle_env = {key: os.environ[key] for key in (
            "HOME", "USER", "PATH", "LANG", "LC_ALL", "TMPDIR", "XDG_CONFIG_HOME",
            "GH_CONFIG_DIR", *GITHUB_ENV, *CA_ENV, *OTEL_ENV,
            # A kickoff Validator's human is told through the desktop session.
            "DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR",
            "FACTORY_ATTACH_VIA_CLI",  # which command its notices name (operator_command)
            # What a seat is started with: the watcher starts one again when its model has used
            # up its plan (seat_takeover.py).
            "FACTORY_CONFIG", "TERM", "SHELL", "CODEX_HOME", "CLAUDE_CONFIG_DIR",
            "FACTORY_CLAUDE_LAUNCHER", "FACTORY_OPERATOR_PATH", "FACTORY_SEAT_TRUST",
            "FACTORY_PASS_CA_CERTS", "FACTORY_LANE_SANDBOX", "FACTORY_SEAT_BILLING",
            "FACTORY_LANE_GUIDANCE", "FACTORY_READABLE_ROOTS",
            *(f"FACTORY_{role}_{field}" for role in ("VALIDATOR", "ORCHESTRATOR", "CODER", "TESTER")
              for field in ("AGENT", "MODEL", "EFFORT")),
        ) if key in os.environ}
        lifecycle_env.update(FACTORY_TMUX=tmux[0], PYTHONPATH=str(home))
        fd = os.open(root / "lifecycle.log", os.O_CREAT | os.O_APPEND | os.O_WRONLY
                     | os.O_NOFOLLOW, 0o600)
        try:
            return subprocess.Popen(
                [sys.executable, "-m", "harness.run_lifecycle", *(words or []), str(root)],
                cwd=home, env=lifecycle_env, stdin=subprocess.DEVNULL, stdout=fd,
                stderr=fd, start_new_session=True, **options,
            )
        finally:
            os.close(fd)

    startup = None
    try:
        # A keeper that dies during this start must not leave seats that nobody would stop.
        if not only and lifecycle.claimed(root):
            startup = lifecycle.StartupGuard(root, watcher)
        if not only and not kickoff:
            if kept := importlib.import_module("harness.inbox_wake").reopen(root):
                print(f"Factory {run}: inbox polling resumes; the earlier stop is kept as "
                      f"inbox-wake/{kept.name}", file=sys.stderr)
        _record_coordinator_starts(root, "planned", choices, judged, prior_processes)
        for role, _, _, shell_command in commands:
            # The first pane creates the session and releases the absence guard;
            # both exact executable selections must still hold for every pane.
            if readiness is not None:
                _check_coordinator_readiness(
                    root, doc, readiness, only, materialized=True, launched=tuple(launched),
                )
            args = (
                ["new-session", "-d", "-s", run]
                if not created
                else ["new-window", "-d", "-t", f"={run}"]
            )
            # new-session -e seeds its session environment; only the first pane needs it.
            clear_otel = [arg for key in otel for arg in (
                ";", "set-environment", "-u", "-t", f"={run}", key,
            )] if not created else []
            if dispatch is not None:
                dispatch.require_dispatch(role)
            launcher, prefix, wrapper, argv, handoff = launch_files[role]
            if handoff is not None:
                assert readiness is not None
                lane = (importlib.import_module("harness.persistent_lane") if __package__
                        else importlib.import_module("persistent_lane"))
                raw = json.dumps({
                    "schema": "factory-native-handoff/1",
                    "root": str(root.resolve()), "slot": role,
                    "session_id": readiness.sessions[role],
                    "launcher": list(readiness.launchers[role][:-1]),
                    "delivery": lane.delivery_witness(readiness.deliveries[role]),
                    "prompt_sha256": readiness.prompts[role],
                }, sort_keys=True, separators=(",", ":")).encode()
                if len(raw) > lane.LIMIT:
                    raise ValueError("coordinator native handoff exceeds retained record bound")
                write_new(handoff, raw)
                wrapper = [*wrapper, "--coordinator-proof", str(handoff),
                           "--coordinator-proof-sha", hashlib.sha256(raw).hexdigest()]
            write_new(launcher, ("#!/bin/sh\nexec " + " ".join(
                [*prefix, shlex.join([*wrapper, "--", *argv])]) + "\n").encode())
            # Manifest and script creation must not stretch the authenticated deadline.
            if readiness is not None and readiness.remaining() <= 0:
                raise ValueError("expired prelaunch proof")
            # An earlier seat's launch or this preparation can use up the run's time.
            require_time_remaining(doc)
            # The checks above can take minutes. A keeper's claim must still be good here.
            if lifecycle.claim_ending(root):
                raise ValueError("the keeper's claim on this run is ending; nothing was started")
            if startup:
                startup.check()
            creating = not created
            subprocess.run(
                [*tmux, *args, "-n", role, "-c", doc["repository"], *otel_args, shell_command,
                 *clear_otel],
                check=True, env=tmux_env
            )
            if creating and dispatch is not None:
                # The first seat just created this whole run's session. Do not
                # require absence for the remaining seats; dispatch and per-role
                # proof checks still run, and restarts never use this branch.
                dispatch.guard = None
            created = True
            window_created = True
            launched.append(role)
        # A window can outlive its seat: the wrapper stops an agent whose process it cannot
        # record. Each seat signals once it registers or ends, and its exits journal says which.
        for role, channel, before, _ in commands:
            try:
                waited = subprocess.run([*tmux, "wait-for", channel], capture_output=True,
                                        text=True, timeout=SEAT_REGISTRATION_SECONDS, env=tmux_env)
            except subprocess.TimeoutExpired:
                raise SeatStartFailed(
                    f"the {role} did not register within {SEAT_REGISTRATION_SECONDS} seconds; "
                    f"{last_lane_line(root / f'{role}-lane.log')}"
                ) from None
            if seat := stopped(role, before):
                raise SeatStartFailed(seat)
            if waited.returncode:
                raise SeatStartFailed(f"the {role} did not register: {waited.stderr.strip()}")
        if readiness is not None:
            _check_coordinator_readiness(
                root, doc, readiness, only, materialized=True, launched=tuple(launched),
            )
        if dispatch is not None:
            dispatch.registered([role for role, _, _, _ in commands], prior_workers)
        try:
            _record_coordinator_starts(root, "started", choices, judged, prior_processes)
        except (OSError, ValueError) as error:
            # They run. Losing the record costs a later restart its recognition, not this work.
            print(f"factory: warning: this start could not be recorded: {error}",
                  file=sys.stderr)
        if any(agents.coordinator_wake_resume(agent) for agent in selected.values()):
            wake = shlex.join([*(socket_env or ["env"]), f"FACTORY_TMUX={tmux[0]}",
                               sys.executable, str(tools / "inbox_wake.py"),
                               "run", "--root", str(root)])
            # A restarted seat's wake may have ended with the seat it woke (no recipient left).
            if not only or "inbox-wake" not in subprocess.run(
                    [*tmux, "list-windows", "-t", f"={run}", "-F", "#W"],
                    capture_output=True, text=True, env=tmux_env).stdout.split():
                subprocess.run([*tmux, "new-window", "-d", "-t", f"={run}",
                                "-n", "inbox-wake", "-c", doc['repository'], wake],
                               check=True, env=tmux_env)
        if only:
            if only == "validator":
                watcher()  # the one before it was bound to the Validator this one replaces
            # Otherwise the host watcher is still running.
            print(f"Factory {run}: the {only} seat started again in the run's session")
            return
        if startup:
            startup.check()
        if (root / "orchestrator-process.json").is_file():
            if startup:
                startup.hand_over()
            else:
                watcher()
        # This marker only selects the printed hint; startup still uses the recorded tmux.
        if os.environ.get("FACTORY_ATTACH_VIA_CLI") == "1":
            hint = ["env", f"FACTORY_TMUX={tmux[0]}", "factory", "attach", run,
                    "--runs", str(root.parent)]
        else:
            hint = [*socket_env, *tmux, "attach", "-t", run]
        print(f"Factory {run}: {shlex.join(hint)}")
        if selected["validator"] == "kickoff":
            print(f"Existing Validator: read {root}/validator/BRIEF.md")
    except BaseException as error:
        unrestored = ""
        close = shlex.join([*socket_env, *tmux, "kill-session", "-t", f"={run}"])
        # Only a session this attempt is known to have made is ended. One tmux refused (a
        # duplicate that appeared after the checks above), or one an interrupt left unconfirmed,
        # may be someone else's: it is left running, and reported.
        ours = created
        state = "absent"
        try:
            if only and (dispatch is None or window_created):
                # Never the live session the lanes work in: only the window this attempt opened.
                subprocess.run([*tmux, "kill-window", "-t", f"={run}:={only}"],
                               capture_output=True, env=tmux_env)
            elif not only and ours:
                subprocess.run([*tmux, "kill-session", "-t", f"={run}"],
                               capture_output=True, env=tmux_env)
        finally:
            if not only and (ours or creating):
                state = _session_state(tmux, run, tmux_env)
            # No seat of this attempt runs: the run stays as stopped as it was before it. A
            # session that outlived cleanup, or one that cannot be checked, keeps its seats'
            # polling, and the stop stays aside, kept.
            if state != "absent":
                how = "is still running" if state == "live" else "could not be checked"
                unrestored = (
                    f"The run's tmux session {how}; close it with `{close}` before retrying. "
                    + (f"Its inbox stays open; the earlier stop is kept as "
                       f"inbox-wake/{kept.name}. " if kept else ""))
                if dispatch is not None:
                    unrestored = (f"The run's tmux session {how}. Reconcile its exact processes "
                                  "and the named Dash task before any further dispatch.")
                print(f"Factory {run}: {unrestored}", file=sys.stderr)
            elif kept:
                try:
                    importlib.import_module("harness.inbox_wake").restore(root, kept)
                except (OSError, ValueError) as restore_error:
                    unrestored = (f"The earlier inbox stop could not be put back "
                                  f"({restore_error}); it is kept as inbox-wake/{kept.name}. ")
                    print(f"Factory {run}: {unrestored}", file=sys.stderr)
        if dispatch is not None:
            # The controller records a scoped hold. Never queue a blind retry after a claim.
            raise
        if created and isinstance(error, subprocess.CalledProcessError):
            # A first window whose seat already exited took the session with it, so the next
            # window failed for want of one: report the seat, not tmux's exit status.
            seat = next((s for role, _, before, _ in commands if (s := stopped(role, before))), "")
            if seat:
                error = SeatStartFailed(seat)
        if isinstance(error, (subprocess.CalledProcessError, SeatStartFailed)):
            cause = (f"with exit {error.returncode}"
                     if isinstance(error, subprocess.CalledProcessError) else f"because {error}")
            where = (" from a shell outside the macOS sandbox this one runs in, which the run's "
                     "tmux server and every seat inherited," if confined else "")
            notice = (
                f"Coordinator startup failed {cause}. {unrestored}"
                + (f"The {only} window was closed; the run's session and lanes are untouched"
                   if only else "The run's tmux session is not running" if state == "absent"
                   else "Nothing else was changed")
                + f" and its task inputs are preserved; correct the cause, then retry{where} "
                f"with: {retry}"
            )
            message(root, "validator", "host", notice, log=doc["log"])
            raise ValueError(notice) from None
        raise
    finally:
        if startup:
            startup.close()


def _session_state(tmux: list[str], run: str, env: dict[str, str]) -> str:
    """"live", "absent" (tmux says so), or "unknown" (it could not be asked)."""
    import subprocess

    try:
        shown = subprocess.run([*tmux, "has-session", "-t", f"={run}"], capture_output=True,
                               text=True, env=env, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    if shown.returncode == 0:
        return "live"
    gone = ("can't find session", "no server running", "No such file or directory")
    return "absent" if any(sign in (shown.stderr or "") for sign in gone) else "unknown"


#: An author lane's slot: its role, an instance name and a round tag.
AUTHOR_SLOT = (r"(?:coder|tester)(?:-[a-z0-9][a-z0-9-]{0,15})?"
               r"(?:\.[A-Za-z0-9][A-Za-z0-9_-]{0,39})?")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["create", "start", "resume", "attach", "context",
                                           "status", "message", "notify", "capture", "provenance",
                                           "pr", "validator-context", "dash-check", "hand-on",
                                           "time-check"])
    parser.add_argument("--runs", type=Path, required=True)
    parser.add_argument("--run", required=True)
    parser.add_argument("--agent-entrypoints", action="store_true")
    parser.add_argument("--summary", action="store_true",
                        help="status: print a short readable summary instead of the full record")
    parser.add_argument("--repo", type=Path)
    task_input = parser.add_mutually_exclusive_group()
    task_input.add_argument("--task-file", type=Path)
    task_input.add_argument("--prepared-request", type=Path,
                            help="create: one revisioned prepared request JSON file")
    parser.add_argument("--repository-id", help="create: selected opaque prepared repository ID")
    parser.add_argument("--commit", help="exact candidate or revision to check")
    parser.add_argument("--expect-digest",
                        help="validator-context: refuse if the retained context has changed")
    parser.add_argument("--pr", help="GitHub PR URL to inspect, or edit with pr --operation edit")
    parser.add_argument("--operation", choices=["create", "edit"])
    parser.add_argument("--body-file", type=Path)
    parser.add_argument("--title")
    parser.add_argument("--head")
    parser.add_argument("--github-repo", help="explicit OWNER/REPO for authorized PR creation")
    parser.add_argument("--base")
    parser.add_argument("--draft", action="store_true")
    parser.add_argument("--shutdown-check", action="append", default=[],
                        help="expected workflow/check; repeat for the full set")
    parser.add_argument("--budget", type=float)
    parser.add_argument("--max-minutes", type=int)
    parser.add_argument("--exceptional", metavar="WHY", help=(
        "create: why this job needs a model kept for exceptional jobs; kept in the run's record"))
    parser.add_argument("--log", default=os.environ.get("FACTORY_LOG", os.devnull))
    parser.add_argument("--to", choices=["validator", "orchestrator"])
    parser.add_argument("--seat", choices=["orchestrator"],
                        help="start: start only this seat again, in the run's live session")
    parser.add_argument("--slot", help="capture: the author slot; hand-on: the author slot or "
                                       "coordinator whose model has used up its plan")
    parser.add_argument("--from", dest="sender", default="host")
    parser.add_argument("--message-file", type=Path)
    parser.add_argument("--kind", help=(
        "notify: the notice's kind (validator_input.KINDS). Exits 0 delivered, 75 recorded and "
        "still owed, 74 recorded but delivery unknown, 65 id already used for another notice "
        "(not sent), 70 not recorded (a record stayed locked or failed; retry)"))
    parser.add_argument("--id", dest="notice_id", help="notify: the notice's id, told once")
    args = parser.parse_args()
    if args.max_minutes is not None and args.action != "create":
        parser.error("--max-minutes applies only to create")
    try:
        if args.action == "create":
            if args.repo is None or (args.task_file is None and args.prepared_request is None):
                parser.error("create requires --repo and --task-file or --prepared-request")
            prepared = None
            if args.prepared_request is not None:
                from factory_runtime.prepared_request import prepare_queue_handoff, read_fixture

                if not args.repository_id:
                    parser.error("create with --prepared-request requires --repository-id")
                handoff = prepare_queue_handoff(
                    read_fixture(args.prepared_request), repository=args.repo,
                    repository_id=args.repository_id,
                )
                if handoff["disposition"] != "prepared":
                    raise ValueError("prepared request is held; no run created")
                prepared = handoff["queue_receipt"]
                task = handoff["task_markdown"].encode("utf-8")
            else:
                if args.repository_id is not None:
                    parser.error("--repository-id requires --prepared-request")
                task = args.task_file.read_bytes()
            print(create(
                args.runs, args.run, args.repo, task, budget=args.budget,
                max_minutes=args.max_minutes, log=args.log, prepared=prepared,
                exceptional=args.exceptional,
            ))
        elif args.action in {"start", "resume"}:
            if args.action == "resume":
                root = run_root(args.runs, args.run)
                if importlib.import_module("harness.inbox_wake").stopped(root):
                    print("this run is retiring or stopped; create a new run", file=sys.stderr)
                    return 70
            try:
                decision = start(args.runs, args.run, args.seat or "")
                if decision is not None:
                    print(json.dumps(decision.report(), sort_keys=True), file=sys.stderr)
                    return 75 if decision.status == "deferred" else 70
            except BlockingIOError:
                # Another run operation (a candidate's validation, an archive) holds the run.
                raise ValueError(f"run {args.run} is busy with another Factory operation (a "
                                 "validation or an archive); retry once it has finished") from None
        elif args.action == "dash-check":
            from factory_runtime.storage import run_storage_lock

            root = run_root(args.runs, args.run)
            with run_storage_lock(root), run_storage_lock(root, lifecycle=True):
                _, doc = load(args.runs, args.run)
                admission = importlib.import_module("harness.dash_admission")
                controller = admission.Controller(root, doc)
            print(json.dumps(controller.check(), sort_keys=True))
        elif args.action == "attach":
            attach(args.runs, args.run)
        elif args.action == "context":
            context(args.runs, args.run, with_agent_bin=args.agent_entrypoints)
        elif args.action == "time-check":
            # Shell launchers ask again after preparation, just before they start an author.
            require_time_remaining(load(args.runs, args.run)[1])
        elif args.action == "validator-context":
            # A harness script, so a seat that may run only listed harness programs (the
            # Antigravity allowlist) can index its evidence without asking anyone.
            if not args.commit:
                parser.error("validator-context requires --commit (the tracked candidate)")
            from factory_runtime.validator_context import validator_context

            print(json.dumps(validator_context(args.runs, args.run, args.commit,
                                               expected_digest=args.expect_digest),
                             sort_keys=True, separators=(",", ":")))
        else:
            root, doc = load(args.runs, args.run)
            if args.action == "pr":
                if not all((args.repo, args.commit, args.operation, args.body_file)):
                    parser.error("pr requires --repo, --commit, --operation and --body-file")
                outcome = publish_pr(args.runs, args.run, args.repo, args.commit, args.operation,
                                     body_file=args.body_file, title=args.title, pr=args.pr,
                                     head=args.head, base=args.base, draft=args.draft,
                                     github_repo=args.github_repo,
                                     shutdown_checks=tuple(args.shutdown_check))
                print(json.dumps(outcome, indent=2))
                return 0 if outcome["mutation"] == "completed" else 1
            elif args.action == "provenance":
                if not args.commit:
                    if args.pr:
                        parser.error("--pr requires --commit")
                    print(json.dumps(builder_attribution(doc), indent=2))
                else:
                    pr = fetch_pr(args.pr) if args.pr else None
                    report = check_builder(root, doc, args.repo or Path(doc["repository"]),
                                           args.commit, pr=pr)
                    path = retain_provenance(root, report)
                    print(json.dumps(dict(report, evidence=str(path)), indent=2))
                    return 0 if report["status"] == "consistent" else 1
            elif args.action == "capture":
                if args.slot is not None:
                    if args.to or not re.fullmatch(AUTHOR_SLOT, args.slot):
                        parser.error("capture requires one valid author slot or coordinator")
                    capture_output(root / "tmux-lanes", args.slot)
                else:
                    if args.to is None:
                        parser.error("capture requires --to or --slot")
                    capture_output(root, args.to)
            elif args.action == "hand-on":
                if args.slot in ("validator", "orchestrator"):
                    takeover = importlib.import_module("harness.seat_takeover")
                    print(takeover.ask(root, doc, args.slot, args.sender))
                elif args.slot and re.fullmatch(AUTHOR_SLOT, args.slot):
                    watchdog = importlib.import_module("harness.lane_watchdog")
                    print(watchdog.LaneWatch(root=root, slot=args.slot).hand_on(args.sender))
                else:
                    parser.error("hand-on requires --slot with one author slot or coordinator")
            elif args.action == "message":
                if args.to is None or args.message_file is None:
                    parser.error("message requires --to and --message-file")
                message(root, args.to, args.sender, args.message_file.read_text(), log=doc["log"])
            elif args.action == "notify":
                if not (args.kind and args.notice_id and args.message_file):
                    parser.error("notify requires --kind, --id and --message-file")
                import validator_input

                try:
                    told = validator_input.notify(root, args.notice_id, args.kind, args.sender,
                                                  args.message_file.read_text(),
                                                  wait_s=SUPERVISOR_WAIT_S)
                except validator_input.LedgerUnreadable as error:
                    print(f"factory: {args.notice_id} is recorded, but whether it was delivered "
                          f"is unknown: {error}", file=sys.stderr)
                    return 74
                except validator_input.NoticeIdReused as error:
                    print(f"factory: {error}", file=sys.stderr)
                    return 65
                if not told:
                    print(f"factory: {args.notice_id} is recorded and still owed to the "
                          "Validator; the next delivery retries it", file=sys.stderr)
                    return 75
                print(f"factory: {args.notice_id} delivered to the Validator's inbox")
            else:
                try:
                    doc["dash"] = dash_status.status(root)
                except dash_status.LedgerBusy:
                    doc["dash"] = {"error": "reporting-unavailable"}
                except (OSError, ValueError):
                    # Optional reporting must never hide the authoritative run status.
                    doc["dash"] = {"error": "unreadable"}
                doc["validation"] = [
                    read_json(p) for p in sorted(root.glob("validation/*/result.json"))
                ]
                doc["seats"] = {role: seat_status(root, role)
                                for role in ("validator", "orchestrator")}
                print(status_summary(root, doc) if args.summary else json.dumps(doc, indent=2))
        return 0
    except (ValueError, OSError, RuntimeError) as error:
        print(f"factory: {error}", file=sys.stderr)
        return 70


if __name__ == "__main__":
    raise SystemExit(main())
