#!/usr/bin/env python3
"""proof_record — tie a run's proof to one commit, and let an outside arbiter rule on it.

Two halves meet at ``<run>/proof/proof.json``. ``proof.sh`` writes it through ``version`` and
``write``: which commit the evidence shows, the SHA-256 of each file, who made it and where it
is kept. The host watcher reads the ruling through ``ruling`` before it calls a run finished.

The invariant: Factory never rules on its own work. It records what happened, a failed command
included, and hands that over. Only an exact ``done`` for the exact commit and repository counts;
an arbiter that is missing, slow, broken or answers about something else leaves the run
unfinished. A run started without an arbiter is not judged and behaves as before.

Stdlib only at import: ``proof.sh`` calls this file by path.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

RECORD = "proof.json"
SCHEMA = "thesmos-proof/1"
#: What a capture command may leave behind, by the kind of evidence it was asked for.
SUFFIXES = {
    "picture": (".png", ".jpg", ".jpeg", ".webp", ".gif"),
    "video": (".mp4", ".mov", ".webm"),
}
#: target.conf lines that turn the record on. They describe one thing together, so all or none.
SETTINGS = ("repository", "keep", "kept-at", "readers")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
ARBITER_TIMEOUT_S = 60.0
MAX_MESSAGE = 4000


def settings(conf: Path) -> dict[str, str] | None:
    """The record's settings, or None when the target declares none of them."""
    found: dict[str, str] = {}
    captures: list[tuple[str, str]] = []
    for line in conf.read_text(encoding="utf-8").splitlines():
        key, colon, value = line.partition(":")
        if not colon:
            continue
        if key in ("probe", *SUFFIXES, "link"):
            captures.append((key, value.split("::", 1)[0].strip()))
        elif key in (*SETTINGS, "data"):
            found.setdefault(key, value.strip())
    declared = [key for key in SETTINGS if found.get(key)]
    extra = sorted({kind for kind, _ in captures if kind != "probe"})
    if not declared and not extra and "data" not in found:
        return None
    if missing := [key for key in SETTINGS if key not in declared]:
        raise ValueError(f"target.conf keeps proof but doesn't declare: {', '.join(missing)}")
    names = [name for _, name in captures]
    if bad := [name for name in names if not NAME.fullmatch(name)]:
        raise ValueError(f"evidence names are plain file names, not {bad[0]!r}")
    if len(set(names)) != len(names):
        raise ValueError("two pieces of evidence in target.conf have the same name")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", found["repository"]):
        raise ValueError("target.conf repository: must be OWNER/NAME")
    if found.setdefault("data", "made-up") not in ("made-up", "real"):
        raise ValueError("target.conf data: must be made-up or real")
    if not any(reader.strip() for reader in found["readers"].split(",")):
        raise ValueError("target.conf readers: names nobody")
    return found


def _git(*arguments: str) -> str:
    # The caller's own checkout, where proof.sh already runs the target's commands.
    return subprocess.run(["git", *arguments], check=True, capture_output=True,
                          text=True).stdout


def version(outside: Sequence[Path], *, untracked: bool) -> str:
    """The commit in this checkout, refused when its files are not that commit's.

    ``outside`` are the harness's own folders, which may live in the checkout.
    """
    top = Path(_git("rev-parse", "--show-toplevel").rstrip("\n")).resolve()
    commit = _git("rev-parse", "--verify", "HEAD^{commit}").strip()
    ignored = [f":(top,exclude,literal){path.resolve().relative_to(top)}" for path in outside
               if path.resolve() != top and path.resolve().is_relative_to(top)]
    changed = _git("status", "--porcelain", f"--untracked-files={'all' if untracked else 'no'}",
                   "--", ":(top)", *ignored)
    if changed:
        raise ValueError("the files here are not the ones in the commit, so nothing made from "
                         f"them can prove it: {changed.splitlines()[0][3:]}")
    return commit


def capture(proof: Path, kind: str, name: str) -> Path:
    """The one file a capture command left under its own name."""
    found = [path for suffix in SUFFIXES[kind] if (path := proof / f"{name}{suffix}").is_file()
             and not path.is_symlink() and path.stat().st_size]
    if len(found) != 1:
        raise ValueError(f"{kind} {name} left {len(found)} files; it writes one to "
                         f"$PROOF_FILE with one of {', '.join(SUFFIXES[kind])}")
    return found[0]


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write(proof: Path, conf: Path, run: str, commit: str, evidence: bytes) -> str:
    """Write proof.json from what ran, and return where the proof will be kept.

    ``evidence`` is NUL-separated: kind, name, command or address, exit status. A command that
    failed is recorded with its real status: refusing it is the arbiter's decision, not ours.
    """
    found = settings(conf)
    if found is None:
        raise ValueError("target.conf declares no proof record")
    fields = evidence.decode("utf-8").split("\0")[:-1]
    items: list[dict[str, Any]] = []
    for kind, name, what, status in zip(*[iter(fields)] * 4, strict=True):
        if kind == "link":
            items.append({"kind": kind, "shows": name, "url": what})
            continue
        if kind in SUFFIXES and status != "0":
            continue  # No picture was taken, and the arbiter says that one is missing.
        path = proof / f"{name}.out" if kind == "output" else capture(proof, kind, name)
        item = {"kind": kind, "shows": name, "file": path.name, "sha256": _sha256(path)}
        if kind == "output":
            item.update(command=what.strip(), exit=int(status))
        items.append(item)
    kept_at = found["kept-at"].replace("{run}", run).replace("{commit}", commit)
    # Unless the caller says who is asking, assume the author made it: a law that wants another
    # pair of eyes must not be met by a name nobody gave.
    worked_by = f"{run}/coder"
    maker = os.environ.get("FACTORY_PROOF_MAKER", "").strip()
    record = {
        "schema": SCHEMA, "repository": found["repository"], "commit": commit,
        "worked_by": worked_by, "made_by": f"{run}/{maker}" if maker else worked_by,
        "data": found["data"], "kept_at": kept_at,
        "readers": [reader.strip() for reader in found["readers"].split(",") if reader.strip()],
        "items": items,
    }
    temporary = proof / f".{RECORD}.new"
    temporary.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, proof / RECORD)
    return kept_at


def arbiter(command: str, repository: Path, runs: Path) -> list[str]:
    """Pin the operator's arbiter for a run; its judge may not live where agents write."""
    argv = shlex.split(command)
    found = shutil.which(argv[0]) if argv else None
    if not found:
        raise ValueError("FACTORY_PROOF_ARBITER names no command that can run")
    # Keep the named entry, since a virtual environment's launcher may be a link, and check
    # both ends of it.
    entry = Path(os.path.abspath(found))
    for path in (entry, entry.resolve()):
        if path.is_relative_to(repository) or path.is_relative_to(runs):
            raise ValueError(f"the proof arbiter must be outside the target and runs: {path}")
    return [str(entry), *argv[1:]]


def _objects(repository: str) -> str:
    from factory_runtime.host_git import run_host_git

    return run_host_git(repository, ["rev-parse", "--path-format=absolute", "--git-path",
                                     "objects"]).decode().rstrip("\n")


def _ask(root: Path, doc: dict[str, Any], pr: dict[str, Any]) -> dict[str, Any]:
    from factory_runtime.host_git import run_host_git

    head = pr["head"]
    name = "/".join(pr["url"].split("/")[3:5])
    sources = dict.fromkeys([pr.get("repository") or doc["repository"], doc["repository"]])
    with tempfile.TemporaryDirectory(prefix="factory-proof-") as folder:
        # Agents wrote the candidate's repository, configuration and hooks included. The arbiter
        # gets an empty one of ours that borrows only the objects, which are named by content.
        run_host_git(folder, ["init", "-q", "--template="])
        alternates = Path(folder, ".git", "objects", "info", "alternates")
        alternates.parent.mkdir(exist_ok=True)
        alternates.write_text("".join(f"{_objects(source)}\n" for source in sources))
        argv = [*doc["proof_arbiter"], "--repo", folder, "--base", doc["resolved_commit"],
                "--head", head, "--repository", name, "--format", "json"]
        proof = root / "proof"
        if proof.is_dir() and not proof.is_symlink():
            argv += ["--proof", str(proof)]
        answer = subprocess.run(argv, cwd=folder, stdin=subprocess.DEVNULL, text=True,
                                capture_output=True, timeout=ARBITER_TIMEOUT_S)
    if answer.returncode:
        raise ValueError(f"the proof arbiter couldn't rule: {answer.stderr.strip()}")
    ruled = json.loads(answer.stdout)
    if (not isinstance(ruled, dict) or not isinstance(ruled.get("verdict"), str)
            or not isinstance(ruled.get("message"), str)):
        raise ValueError("the proof arbiter's answer isn't a verdict")
    if ruled.get("head") != head or ruled.get("repository") != name:
        raise ValueError("the proof arbiter answered about other work")
    return {"done": ruled["verdict"] == "done", "verdict": ruled["verdict"],
            "message": ruled["message"][:MAX_MESSAGE], "laws": ruled.get("laws")}


def ruling(root: Path, doc: dict[str, Any], pr: dict[str, Any]) -> dict[str, Any] | None:
    """The arbiter's word on the tracked PR; None when the run was started without one."""
    if "proof_arbiter" not in doc:
        return None
    try:
        return _ask(root, doc, pr)
    except (OSError, KeyError, TypeError, ValueError, RuntimeError,
            subprocess.SubprocessError) as error:
        return {"done": False, "verdict": "no-answer",
                "message": f"{type(error).__name__}: {error}"[:MAX_MESSAGE]}


def notice(root: Path, pr: dict[str, Any], ruled: dict[str, Any]) -> str:
    """What the Validator needs to act on an unfinished ruling, and nothing it must ask for."""
    command = shlex.join(["env", "FACTORY_PROOF_MAKER=validator", f"HARNESS_RUN_ROOT={root}",
                          "bash", str(Path(__file__).resolve().parent / "proof.sh"), root.name])
    return (f"FACTORY_PROOF_UNFINISHED (from host): the required checks for {pr['url']} pass at "
            f"{pr['head']}, but the run is not finished: {ruled['message']}\n"
            f"Make the proof in a clean checkout of that commit with: {command}\n"
            "The host asks again by itself; this notice repeats only when the answer changes.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parts = parser.add_subparsers(dest="part", required=True)
    check = parts.add_parser("check", help="exit 0 if the target keeps proof, 3 if it doesn't")
    check.add_argument("conf", type=Path)
    at = parts.add_parser("version")
    at.add_argument("--tracked-only", action="store_true")
    at.add_argument("outside", type=Path, nargs="*")
    one = parts.add_parser("capture")
    one.add_argument("proof", type=Path)
    one.add_argument("kind", choices=sorted(SUFFIXES))
    one.add_argument("name")
    record = parts.add_parser("write", help="evidence arrives on stdin")
    record.add_argument("proof", type=Path)
    record.add_argument("conf", type=Path)
    record.add_argument("run")
    record.add_argument("commit")
    arguments = parser.parse_args()
    try:
        if arguments.part == "check":
            return 0 if settings(arguments.conf) else 3
        if arguments.part == "version":
            print(version(arguments.outside, untracked=not arguments.tracked_only))
        elif arguments.part == "capture":
            print(capture(arguments.proof, arguments.kind, arguments.name).name)
        else:
            print(write(arguments.proof, arguments.conf, arguments.run, arguments.commit,
                        sys.stdin.buffer.read()))
    except subprocess.CalledProcessError as error:
        print(f"proof record: {error.stderr.strip() or error}", file=sys.stderr)
        return 1
    except (OSError, ValueError) as error:
        print(f"proof record: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
