"""Pin the checked bytes before launch and keep acceptance outside the editable checkout."""

import hashlib
import os
import re
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from factory_runtime.host_git import HostGitError, run_host_git
from factory_runtime.runs_location import NOINDEX_SUFFIX
from harness import keeper_settings as defaults
from harness.keeper_source import Refused, Task, read, save

FROM_A_FOLDER = ("-c", "protocol.file.allow=always")


@dataclass(frozen=True)
class Base:
    """What a run starts from. All of it came from the remote."""

    repository: Path
    commit: str
    # How many commits the default branch has that this base lacks.
    newer: int
    # The approved document of a prepared request.
    document: bytes | None = None


def in_keeper_runs(root: Path) -> bool:
    """Whether this run is under a keeper's runs directory, or the directory macOS links it to."""
    return root.parent.name in (defaults.RUNS, defaults.RUNS + NOINDEX_SUFFIX)


def hold_path(root: Path) -> Path:
    return root.parent.parent / defaults.HOLDS / (root.name + ".json")


def hold_state(run_root: Path) -> str:
    path = hold_path(run_root)
    if not in_keeper_runs(run_root):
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
    return in_keeper_runs(root) and lease_path(root).is_file()


def claim_ending(root: Path, time: float) -> bool:
    """Whether a keeper started this run and its claim is about to lapse."""
    return in_keeper_runs(root) and time >= read(lease_path(root), {}).get(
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


def reminder(folder: Path, order: Iterable[str]) -> str:
    return f"Read the handover again from {folder} in this order: " + ", ".join(order)


def origin_url(source: Path) -> str | None:
    """Read only local Git configuration. No transport or URL resolution is needed."""
    names = run_host_git(source, ["remote"]).splitlines()
    if b"origin" not in names:
        return None
    url = run_host_git(source, ["config", "--local", "--null", "--get", "remote.origin.url"])
    return os.fsdecode(url.removesuffix(b"\0")) or None


def _carry_origin(source: Path, clone: Path) -> None:
    if url := origin_url(source):
        run_host_git(clone, ["config", "--local", "remote.origin.url", url])


def _clone_record(task: Task, repo: Path) -> dict:
    # A replacement directory at the same path does not inherit the original clone's record.
    identity = repo.stat()
    return dict(
        task=task.id, source=str(task.repo.resolve()), device=identity.st_dev, inode=identity.st_ino
    )


def _reuse(task: Task, repo: Path, record: Path, branch: str, base: Base, run: Path) -> Base:
    """Refuse unknown or changed work without refreshing its index or cleaning anything.

    The base it returns is where the clone stands, for a run that is on record keeps its own."""
    try:
        if (
            repo.is_symlink()
            or not (repo / ".git").is_dir()
            or record.is_symlink()
            or read(record) != _clone_record(task, repo)
        ):
            raise Refused("leftover-repo")
        at = run_host_git(repo, ["rev-parse", "HEAD"]).decode().strip()
        # An older keeper cloned the checkout as it stood, whatever commit was approved.
        if task.request is not None and at != base.commit:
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
        if at == base.commit:
            return base
        # What the remote doesn't have is somebody's work. This fails for a commit that it lacks.
        run_host_git(base.repository, ["merge-base", "--is-ancestor", at, base.commit])
        begun = read(run / defaults.RECORD, {}).get("resolved_commit")
        if begun is None:
            run_host_git(repo, [*FROM_A_FOLDER, "fetch", "--quiet", str(base.repository),
                                "+refs/heads/*:refs/remotes/origin/*"])
            run_host_git(repo, ["merge", "--quiet", "--ff-only", base.commit])
            return base
        if begun != at:
            raise Refused("leftover-repo")
        return replace(base, commit=at, newer=behind(base.repository, at, base.commit))
    except (HostGitError, OSError, ValueError) as exc:
        raise Refused("leftover-repo") from exc


def behind(repository: Path, commit: str, tip: str) -> int:
    return int(run_host_git(repository, ["rev-list", "--count", f"{commit}..{tip}"]))


def _approved(base: Base) -> str:
    """The same words at every try, because a run that is on record keeps the text it has."""
    return (
        f"This branch starts at {base.commit}, the commit this request was approved for. "
        "origin/HEAD can have newer work that is not in it. Never undo or overwrite that work, and "
        "name this base in the pull request. If your change conflicts with newer work or needs it, "
        "ask the operator. "
    ) + (
        f"{defaults.DOCUMENT} is the approved request itself, checked against its digest. If "
        "another file here asks for something else, ask the operator. "
        if base.document is not None else ""
    )


def prepare(
    home: Path, task: Task, contents: dict[str, bytes], branch: str, base: Base
) -> tuple[Path, Path, Base]:
    """The run's task file and clone, and the base that this clone really has."""
    name = task.workstream
    folder = home / defaults.HANDOVER / name
    repo = home / defaults.REPOS / name
    task_file = home / defaults.TASKS / name
    hold = hold_path(home / defaults.RUNS / name)
    for parent in (folder.parent, repo.parent, task_file.parent, hold.parent):
        parent.mkdir(mode=0o700, exist_ok=True)
    record = home / defaults.CLONES / (name + ".json")
    if os.path.lexists(repo):
        base = _reuse(task, repo, record, branch, base, home / defaults.RUNS / name)
    else:
        run_host_git(
            home,
            [
                *FROM_A_FOLDER,
                "clone",
                "--local",
                "--no-hardlinks",
                "--no-checkout",
                "--",
                str(base.repository),
                str(repo),
            ],
        )
        run_host_git(repo, ["checkout", "-b", branch, base.commit])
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
        + called + reminder(folder, contents) + ". Repeat after every restart. "
        # Nobody approved another task's commit, and it can have moved by the next try.
        + (_approved(base) if task.request is not None else "") +
        "Explain the job back as a question to the operator in your Validator inbox. "
        "The launcher blocks Coder and Tester lanes until the operator records acceptance. "
        "Wait for acceptance or a correction in your inbox. If the keeper asks what you "
        "are waiting on, reply in your own session. "
        f"{task.completion if task.completion is not None else defaults.COMPLETION}\n\n"
    )
    task_file.write_bytes(prompt.encode() + b"\n\n".join(contents.values()))
    save(hold, {"state": "held"})
    return task_file, repo, base
