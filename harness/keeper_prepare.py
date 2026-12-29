"""Pin the checked bytes before launch and keep acceptance outside the editable checkout."""

import hashlib
import os
import re
from collections.abc import Collection, Sequence
from pathlib import Path

from factory_runtime.host_git import HostGitError, run_host_git
from harness import keeper_settings as defaults
from harness.keeper_source import Refused, Task, read, save


def hold_path(root: Path) -> Path:
    return root.parent.parent / defaults.HOLDS / (root.name + ".json")


def hold_state(run_root: Path) -> str:
    path = hold_path(run_root)
    if run_root.parent.name != defaults.RUNS:
        return "none"
    try:
        state = read(path)["state"]
    except FileNotFoundError:
        # A claimed run was given its hold before its lease, so here the hold went missing.
        return "held" if claimed(run_root) else "none"
    if state not in ("held", "accepted"):
        raise ValueError("invalid keeper hold state")
    return state


def lease_path(root: Path) -> Path:
    return root.parent.parent / defaults.LEASES / (root.name + ".json")


def set_stop_at(root: Path, time: float) -> None:
    """Tell the run's own watcher when to stop it, so no keeper has to be running then."""
    path = lease_path(root)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    save(path, {"stop_at": time})


def seen_path(root: Path) -> Path:
    """Beside the lease, so it outlives the run's own folder and everything that wrote it."""
    return root.parent.parent / defaults.LEASES / (root.name + ".processes")


def remember(root: Path, processes: list[dict]) -> None:
    """Note a claimed run's processes. Once tmux and the watcher are gone nothing else can."""
    seen_path(root).parent.mkdir(mode=0o700, exist_ok=True)
    save(seen_path(root), {"processes": processes})


def remembered(root: Path) -> list[dict]:
    return read(seen_path(root), {"processes": []})["processes"]


def claimed(root: Path) -> bool:
    """Whether a keeper started this run under a claim that can end."""
    return root.parent.name == defaults.RUNS and lease_path(root).is_file()


def claim_ending(root: Path, time: float) -> bool:
    """Whether a keeper started this run and its claim is about to lapse."""
    return root.parent.name == defaults.RUNS and time >= read(lease_path(root), {}).get(
        "stop_at", float("inf")
    )


def checked(task: Task, names: Collection[str]) -> dict[str, bytes]:
    if not all(((task.approval or {}).get(key) or "").strip() for key in ("by", "at", "source")):
        raise Refused("no-approval")
    if not (task.repo.is_absolute() and task.handover_dir.is_absolute()):
        raise Refused("relative-path")  # It would mean another folder for every caller.
    contents = {}
    missing = []
    order = task.handover_order
    spec = task.specification_file
    for name in dict.fromkeys((*order, spec)):
        path = task.handover_dir / name
        if Path(name).name != name or path.is_symlink() or not path.is_file():
            missing.append(name)
        else:
            contents[name] = path.read_bytes()
    if (
        spec in contents
        and hashlib.sha256(contents[spec]).hexdigest() != task.specification_sha256.lower()
    ):
        raise Refused("specification-changed")
    if len(order) < 2 or len(set(order)) != len(order) or order[1] != spec:
        raise Refused("handover-incomplete", {"missing": missing, "order": "invalid"})
    if missing:
        raise Refused("handover-incomplete", {"missing": missing})
    if task.workstream == "all":
        raise Refused("reserved-name")
    if (
        len(task.workstream) > defaults.MAX_WORKSTREAM_LENGTH
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", task.full_name or task.workstream)
        or task.workstream in names
    ):
        raise Refused("name-in-use")
    return contents


def digests(folder: Path, order: Sequence[str]) -> dict[str, str | None]:
    """What the private handover copy holds now, so a restart can tell that it changed."""
    found = {}
    for name in order:
        path = folder / name
        plain = path.is_file() and not path.is_symlink()
        found[name] = hashlib.sha256(path.read_bytes()).hexdigest() if plain else None
    return found


def reminder(folder: Path, order: Sequence[str]) -> str:
    return f"Read the handover again from {folder} in this order: " + ", ".join(order)


def _carry_origin(source: Path, clone: Path) -> None:
    """Read only local Git configuration. No transport or URL resolution is needed."""
    names = run_host_git(source, ["remote"]).splitlines()
    if b"origin" not in names:
        return
    url = run_host_git(source, ["config", "--local", "--null", "--get", "remote.origin.url"])
    if value := url.removesuffix(b"\0"):
        run_host_git(clone, ["config", "--local", "remote.origin.url", os.fsdecode(value)])


def _clone_record(task: Task, repo: Path) -> dict:
    # A replacement directory at the same path does not inherit the original clone's record.
    identity = repo.stat()
    return dict(
        task=task.id, source=str(task.repo.resolve()), device=identity.st_dev, inode=identity.st_ino
    )


def _reuse(task: Task, repo: Path, record: Path, branch: str) -> None:
    """Refuse unknown or changed work without refreshing its index or cleaning anything."""
    try:
        if (
            repo.is_symlink()
            or not (repo / ".git").is_dir()
            or record.is_symlink()
            or read(record) != _clone_record(task, repo)
        ):
            raise Refused("leftover-repo")
        head = run_host_git(repo, ["symbolic-ref", "HEAD"]).strip()
        if head != f"refs/heads/{branch}".encode() or run_host_git(
            repo,
            [
                "--no-optional-locks",
                "status",
                "--porcelain",
                "--untracked-files=all",
                "--ignore-submodules=none",
            ],
        ):
            raise Refused("leftover-repo")
    except (HostGitError, OSError, ValueError) as exc:
        raise Refused("leftover-repo") from exc


def prepare(home: Path, task: Task, contents: dict[str, bytes], branch: str) -> tuple[Path, Path]:
    name = task.workstream
    folder = home / defaults.HANDOVER / name
    repo = home / defaults.REPOS / name
    task_file = home / defaults.TASKS / name
    hold = hold_path(home / defaults.RUNS / name)
    for parent in (folder.parent, repo.parent, task_file.parent, hold.parent):
        parent.mkdir(mode=0o700, exist_ok=True)
    record = home / defaults.CLONES / (name + ".json")
    if os.path.lexists(repo):
        _reuse(task, repo, record, branch)
    else:
        run_host_git(
            home,
            [
                "-c",
                "protocol.file.allow=always",
                "clone",
                "--local",
                "--no-hardlinks",
                "--",
                str(task.repo.resolve(strict=True)),
                str(repo),
            ],
        )
        run_host_git(repo, ["checkout", "-b", branch])
        _carry_origin(task.repo, repo)
        record.parent.mkdir(mode=0o700, exist_ok=True)
        save(record, _clone_record(task, repo))
    folder.mkdir(mode=0o700, exist_ok=True)
    for filename, data in contents.items():
        dest = folder / filename
        with dest.open("wb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(data)
    called = f"The full name of this run is {task.full_name}. " if task.full_name else ""
    prompt = (
        f"Task: {task.title}\nGoal: {task.goal}\n\n"
        + called + reminder(folder, task.handover_order) + ". Repeat after every restart. "
        "Explain the job back as a question to the operator in your Validator inbox. "
        "The launcher blocks Coder and Tester lanes until the operator records acceptance. "
        "Wait for acceptance or a correction in your inbox. If the keeper asks what you "
        "are waiting on, reply in your own session. "
        f"{task.completion if task.completion is not None else defaults.COMPLETION}\n\n"
    )
    task_file.write_bytes(prompt.encode() + b"\n\n".join(contents.values()))
    save(hold, {"state": "held"})
    return task_file, repo
