"""Owner-local machine observations are evidence, never launch/acceptance authority."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import pathlib
import re
import select
import stat
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from typing import Any

SCHEMA = "factory-machine-invocation/1"
VALIDATION_SCHEMA = "factory-validation-invocation/1"
MAX_METADATA = 128 * 1024
MAX_TASK_BYTES = 16 * 1024 * 1024
_MAX_BEGIN_STATE = 4096
_BEGIN_STATE_SCHEMA = "factory-machine-begin-state/1"
_HEX32 = re.compile(r"[0-9a-f]{32}")
_INSTANCE = re.compile(r"[0-9a-f]{48}")
_TASK = re.compile(r"sha256:[0-9a-f]{64}")
_SLOT = re.compile(r"[a-zA-Z0-9_.-]{1,128}")
_OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_UNKNOWN_METERS = dict(input_tokens=None, output_tokens=None, cost_microusd=None,
                       cpu_seconds=None, person_hours=None)


def _json_bytes(value: dict[str, Any]) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()


def _sha(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def wall_now() -> str:
    return dt.datetime.now(dt.UTC).isoformat()


def _closed_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate metadata member")
        result[key] = value
    return result


def _identity(info):
    return (info.st_dev, info.st_ino)


def _version(info):
    return (*_identity(info), info.st_size, info.st_mtime_ns, info.st_ctime_ns,
            info.st_mode, info.st_uid, info.st_nlink)


def _directory(fd: int, *, private: bool) -> None:
    info = os.fstat(fd)
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or (info.st_mode & (0o077 if private else 0o022))):
        raise ValueError("unsafe machine observation directory")


@contextmanager
def _root(root: pathlib.Path):
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        _directory(fd, private=False)
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _child(parent: int, name: str, *, create: bool = False):
    if create:
        try:
            os.mkdir(name, 0o700, dir_fd=parent)
        except FileExistsError:
            pass
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                 dir_fd=parent)
    try:
        _directory(fd, private=True)
        yield fd
    finally:
        os.close(fd)


def _read(parent: int, name: str) -> bytes:
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                 dir_fd=parent)
    try:
        before = os.fstat(fd)
        if (not stat.S_ISREG(before.st_mode) or before.st_uid != os.getuid()
                or before.st_nlink != 1 or before.st_size < 1 or before.st_size > MAX_METADATA):
            raise ValueError("unsafe machine observation source")
        raw = bytearray()
        while len(raw) <= MAX_METADATA:
            block = os.read(fd, min(65536, MAX_METADATA + 1 - len(raw)))
            if not block:
                break
            raw.extend(block)
        after = os.fstat(fd)
        current = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if (len(raw) != before.st_size or _version(before) != _version(after)
                or _version(after) != _version(current)):
            raise ValueError("machine observation source changed")
        return bytes(raw)
    finally:
        os.close(fd)


def _task_sha(parent: int) -> str:
    """Bounded streaming identity only; never retain task text in an observation."""
    fd = os.open("TASK.md", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                 dir_fd=parent)
    try:
        before = os.fstat(fd)
        if (not stat.S_ISREG(before.st_mode) or before.st_uid != os.getuid()
                or before.st_nlink != 1 or before.st_size < 1 or before.st_size > MAX_TASK_BYTES):
            raise ValueError("unsafe machine observation task")
        count = 0
        digest = hashlib.sha256()
        while count <= MAX_TASK_BYTES:
            chunk = os.read(fd, min(65536, MAX_TASK_BYTES + 1 - count))
            if not chunk:
                break
            count += len(chunk)
            digest.update(chunk)
        after = os.fstat(fd)
        current = os.stat("TASK.md", dir_fd=parent, follow_symlinks=False)
        if (count != before.st_size or _version(before) != _version(after)
                or _version(after) != _version(current)):
            raise ValueError("machine observation task changed")
        return digest.hexdigest()
    finally:
        os.close(fd)


def _metadata(root: pathlib.Path, fd: int) -> dict[str, Any]:
    raw = _read(fd, "harness.json")
    doc = json.loads(raw, object_pairs_hook=_closed_object)
    if (not isinstance(doc, dict) or doc.get("schema_version") != "factory-harness/3"
            or doc.get("run_id") != root.name or not _SLOT.fullmatch(root.name)
            or not isinstance(doc.get("task_digest"), str)
            or not _TASK.fullmatch(doc["task_digest"])):
        raise ValueError("invalid retained machine observation identity")
    if "sha256:" + _task_sha(fd) != doc["task_digest"]:
        raise ValueError("retained task digest changed")
    instance = doc.get("dash_reporting_instance")
    if "dash_reporting_instance" in doc and (
            not isinstance(instance, str) or not _INSTANCE.fullmatch(instance)):
        raise ValueError("invalid retained run instance")
    return dict(run_id=doc["run_id"], run_instance=instance,
                metadata_sha256=_sha(raw), task_digest=doc["task_digest"])


def retained_identity(root: pathlib.Path) -> dict[str, Any]:
    with _root(root) as fd:
        return _metadata(root, fd)


def _write_once(fd: int, name: str, raw: bytes) -> None:
    """Fully write/fsync a private temporary file then publish without replacement."""
    temp = ".pending-" + uuid.uuid4().hex
    writer = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                     0o600, dir_fd=fd)
    try:
        with os.fdopen(writer, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temp, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
    finally:
        os.unlink(temp, dir_fd=fd)
    os.fsync(fd)


class Invocation:
    """One wrapper-owned launch attempt; append-only observation phases."""

    def __init__(self, root: pathlib.Path, slot: str):
        if not _SLOT.fullmatch(slot):
            raise ValueError("invalid invocation slot")
        self.root = root
        self.invocation_id = uuid.uuid4().hex
        self.start_ns = time.monotonic_ns()
        self.launch_ns: int | None = None
        self.running_sha: str | None = None
        self.running_observed_at: str | None = None
        self.finished = False
        with _root(root) as fd:
            self.root_identity = _identity(os.fstat(fd))
            identity = _metadata(root, fd)
            self.common = dict(schema=SCHEMA, invocation_id=self.invocation_id,
                               **identity, slot=slot, generation=None,
                               artifact_commit=None, artifact_tree=None, authority="none")
            with _child(fd, "machine-invocations", create=True) as parent:
                self.parent_identity = _identity(os.fstat(parent))
                os.mkdir(self.invocation_id, 0o700, dir_fd=parent)
                os.fsync(parent)
                with _child(parent, self.invocation_id) as child:
                    self.dir_identity = _identity(os.fstat(child))
                    raw = _json_bytes(dict(**self.common, phase="begin", at=wall_now()))
                    _write_once(child, "begin.json", raw)
                    self.begin_sha = _sha(raw)
            os.fsync(fd)

    @contextmanager
    def _open(self):
        with _root(self.root) as fd:
            if (_identity(os.fstat(fd)) != self.root_identity
                    or _metadata(self.root, fd) != {k: self.common[k] for k in
                         ("run_id", "run_instance", "metadata_sha256", "task_digest")}):
                raise ValueError("machine observation run identity changed")
            with _child(fd, "machine-invocations") as parent:
                if _identity(os.fstat(parent)) != self.parent_identity:
                    raise ValueError("machine observation directory changed")
                with _child(parent, self.invocation_id) as child:
                    if (_identity(os.fstat(child)) != self.dir_identity
                            or _sha(_read(child, "begin.json")) != self.begin_sha):
                        raise ValueError("machine observation begin changed")
                    if (self.running_sha is not None
                            and _sha(_read(child, "running.json")) != self.running_sha):
                        raise ValueError("machine observation running changed")
                    yield child

    def running(self, receipt: dict[str, Any]) -> None:
        if self.running_sha is not None or self.finished:
            raise ValueError("machine invocation already observed")
        if (receipt.get("schema") != "factory-worker-process/1"
                or receipt.get("slot") != self.common["slot"]
                or receipt.get("status") != "running"):
            raise ValueError("invalid worker receipt")
        for key in ("worker", "wrapper"):
            identity = receipt.get(key)
            if (not isinstance(identity, dict) or type(identity.get("pid")) is not int
                    or identity["pid"] <= 0 or not isinstance(identity.get("started"), str)
                    or not identity["started"]):
                raise ValueError("unverified worker identity")
        raw = _json_bytes(dict(**self.common, phase="running",
                              at=self.running_observed_at or wall_now(),
                              worker_receipt_sha256=_sha(_json_bytes(receipt).rstrip(b"\n"))))
        with self._open() as child:
            _write_once(child, "running.json", raw)
        self.running_sha = _sha(raw)

    def launching(self) -> None:
        """Mark the process-call boundary after begin receipt I/O, not kernel spawn time."""
        self.launch_ns = time.monotonic_ns()

    def finish(self, *, child_created: bool | None, child_returncode: int | None,
               wrapper_returncode: int, stopped: bool, end_ns: int, end_at: str,
               launch_cancelled: bool = False) -> None:
        if self.finished:
            raise ValueError("machine invocation already terminal")
        if ((child_created is not None and type(child_created) is not bool)
                or type(stopped) is not bool or type(launch_cancelled) is not bool
                or type(wrapper_returncode) is not int
                or type(end_ns) is not int
                or (child_returncode is not None and type(child_returncode) is not int)
                or (not child_created and (self.running_sha is not None
                                           or child_returncode is not None))):
            raise ValueError("invalid invocation terminal evidence")
        if launch_cancelled:
            if child_created is not False or not stopped or self.launch_ns is not None:
                raise ValueError("invalid cancelled launch evidence")
            state = "launch-cancelled"
        elif child_created is None:
            state = "launch-unconfirmed"
        elif not child_created:
            state = "launch-failed"
        elif child_returncode is None:
            state = "child-unconfirmed"
        else:
            state = "child-exited" if self.running_sha else "child-exited-unregistered"
        # The wrapper measures invocation to observed return, not actual CPU time or
        # an unobserved kernel-exit instant. A missing launch/return observation is unknown.
        elapsed = (end_ns - self.launch_ns
                   if child_created and child_returncode is not None and self.launch_ns is not None
                   else None)
        if elapsed is not None and elapsed < 0:
            raise ValueError("machine observation monotonic time inverted")
        raw = _json_bytes(dict(**self.common, phase="terminal", at=end_at,
                              running_receipt_sha256=self.running_sha, state=state,
                              child_returncode=child_returncode,
                              wrapper_returncode=wrapper_returncode,
                              stopped_by_signal=stopped, launch_to_return_ns=elapsed,
                              **_UNKNOWN_METERS))
        with self._open() as child:
            _write_once(child, "terminal.json", raw)
        self.finished = True


def _begin_state(invocation: Invocation, nonce: str) -> bytes:
    """Private handoff from the one-shot trusted begin publisher, not a receipt schema."""
    return _json_bytes(dict(
        schema=_BEGIN_STATE_SCHEMA, nonce=nonce, root=str(invocation.root),
        common=invocation.common, start_ns=invocation.start_ns,
        root_identity=invocation.root_identity, parent_identity=invocation.parent_identity,
        dir_identity=invocation.dir_identity, begin_sha=invocation.begin_sha,
    ))


def _restore_begin(root: pathlib.Path, slot: str, nonce: str, raw: bytes) -> Invocation:
    state = json.loads(raw, object_pairs_hook=_closed_object)
    if (not isinstance(state, dict) or set(state) != {
            "schema", "nonce", "root", "common", "start_ns", "root_identity",
            "parent_identity", "dir_identity", "begin_sha"}
            or state["schema"] != _BEGIN_STATE_SCHEMA or state["nonce"] != nonce
            or state["root"] != str(root) or type(state["start_ns"]) is not int
            or state["start_ns"] < 0 or not isinstance(state["begin_sha"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", state["begin_sha"])):
        raise ValueError("invalid native machine begin state")
    common = state["common"]
    if (not isinstance(common, dict) or set(common) != {
            "schema", "invocation_id", "run_id", "run_instance", "metadata_sha256",
            "task_digest", "slot", "generation", "artifact_commit", "artifact_tree", "authority"}
            or common["schema"] != SCHEMA or common["slot"] != slot
            or common["run_id"] != root.name or common["authority"] != "none"
            or any(common[k] is not None for k in
                   ("generation", "artifact_commit", "artifact_tree"))
            or not isinstance(common["invocation_id"], str)
            or not _HEX32.fullmatch(common["invocation_id"])
            or (common["run_instance"] is not None and (
                not isinstance(common["run_instance"], str)
                or not _INSTANCE.fullmatch(common["run_instance"])))
            or not isinstance(common["metadata_sha256"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", common["metadata_sha256"])
            or not isinstance(common["task_digest"], str)
            or not _TASK.fullmatch(common["task_digest"])):
        raise ValueError("invalid native machine begin identity")
    ids = []
    for key in ("root_identity", "parent_identity", "dir_identity"):
        pair = state[key]
        if (not isinstance(pair, list) or len(pair) != 2
                or any(type(value) is not int or value < 0 for value in pair)):
            raise ValueError("invalid native machine begin directory identity")
        ids.append(tuple(pair))
    # No arbitrary objects are decoded and no parent-side filesystem read can
    # stall the launch. Subsequent phases still revalidate all retained bytes.
    result = Invocation.__new__(Invocation)
    result.root = root
    result.invocation_id = common["invocation_id"]
    result.start_ns = state["start_ns"]
    result.launch_ns = None
    result.running_sha = None
    result.running_observed_at = None
    result.finished = False
    result.common = common
    result.root_identity, result.parent_identity, result.dir_identity = ids
    result.begin_sha = state["begin_sha"]
    return result


def begin_native(root: pathlib.Path, slot: str, timeout: float) -> Invocation:
    """Bound native optional begin without a parent thread at Terminal's preexec."""
    root = root.absolute()
    nonce = uuid.uuid4().hex
    deadline = time.monotonic() + timeout
    python = pathlib.Path(sys.executable)
    if not python.is_absolute():
        raise ValueError("unqualified machine observation helper interpreter")
    helper = pathlib.Path(__file__).absolute()
    # Only this trusted stdlib file runs. Nothing from the provider environment
    # is needed and there is no child-controlled command or deserialization.
    process = subprocess.Popen(
        [str(python), "-I", "-S", str(helper), "--begin-state", str(root), slot, nonce],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env={}, close_fds=True,
    )
    try:
        assert process.stdout is not None
        fd = process.stdout.fileno()
        os.set_blocking(fd, False)
        raw = bytearray()
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([fd], [], [], remaining)[0]:
                raise ValueError("native machine begin deadline exceeded")
            try:
                block = os.read(fd, _MAX_BEGIN_STATE + 1 - len(raw))
            except BlockingIOError:
                continue
            if not block:
                break
            raw.extend(block)
            if len(raw) > _MAX_BEGIN_STATE:
                raise ValueError("native machine begin state too large")
        while process.poll() is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ValueError("native machine begin exit deadline exceeded")
            time.sleep(min(0.005, remaining))
        if process.returncode != 0 or time.monotonic() > deadline:
            raise ValueError("native machine begin unavailable")
        return _restore_begin(root, slot, nonce, bytes(raw))
    finally:
        # Do not use Popen's context manager or wait on an uninterruptible I/O
        # syscall. This handle belongs only to our helper, not a native worker.
        if process.poll() is None:
            try:
                process.kill()
            except OSError:
                pass
            process.poll()
        if process.stdout is not None:
            process.stdout.close()


def _main() -> int:
    if len(sys.argv) != 5 or sys.argv[1] != "--begin-state" or not _HEX32.fullmatch(sys.argv[4]):
        return 64
    try:
        invocation = Invocation(pathlib.Path(sys.argv[2]), sys.argv[3])
        raw = _begin_state(invocation, sys.argv[4])
        if len(raw) > _MAX_BEGIN_STATE:
            return 70
        sys.stdout.buffer.write(raw)
        sys.stdout.buffer.flush()
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RuntimeError):
        return 70
    return 0


def validation_observation(root: pathlib.Path, result_root: pathlib.Path,
                           result: dict[str, Any], identity: dict[str, Any],
                           start_ns: int, end_ns: int,
                           command_elapsed_ns: int | None = None) -> dict[str, Any]:
    if (retained_identity(root) != identity or not _HEX32.fullmatch(result_root.name)
            or result.get("run") != identity["run_id"] or end_ns < start_ns
            or (command_elapsed_ns is not None and (type(command_elapsed_ns) is not int
                or not 0 <= command_elapsed_ns <= end_ns-start_ns))):
        raise ValueError("validation observation identity changed")
    c = result.get("candidate")
    commit = c.get("commit") if isinstance(c, dict) else None
    tree = c.get("tree") if isinstance(c, dict) else None
    if not (isinstance(commit, str) and _OID.fullmatch(commit)
            and isinstance(tree, str) and _OID.fullmatch(tree)):
        commit = tree = None
    status = result.get("status")
    if status not in ("tests-passed", "tests-failed", "tests-timed-out",
                      "command-not-found", "command-not-executable",
                      "validation-failed", "validation-unavailable"):
        raise ValueError("unqualified validation command status")
    return dict(schema=VALIDATION_SCHEMA, invocation_id=result_root.name, **identity,
                artifact_commit=commit, artifact_tree=tree, generation=None,
                linked_machine_invocation_id=None, started_at=result["started_at"],
                finished_at=result["finished_at"], elapsed_ns=end_ns-start_ns,
                command_elapsed_ns=command_elapsed_ns,
                command_status=status, exit_code=result["exit_code"],
                acceptance="not-evaluated", authority="none", **_UNKNOWN_METERS)


if __name__ == "__main__":
    raise SystemExit(_main())
