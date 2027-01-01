"""Prepare an exact task from a source witness and a skill-authored brief, without dispatch.

The input source witness is caller custody, not authentication or approval. This
adapter renders the existing Factory task's three concerns; it does not choose
product parameters, a target, commands, roles or models.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from factory_core.manifest import digest_bytes, digest_obj
from factory_runtime.state_admission import read_stable_regular_bytes

_MAX_BYTES = 65_536
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
_SHA256 = re.compile(r"[a-f0-9]{64}")
_GIT_OBJECT = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")
_PATH_PART = re.compile(r"[A-Za-z0-9_.-]+")
_STATES = frozenset({"verified", "unknown", "conflict", "unavailable", "tombstone"})


class TaskDocumentMissing(ValueError):
    """The named commit has no ordinary file at the named path."""


def _object(value: object, fields: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict) or value.keys() != fields:
        raise ValueError("prepared request has invalid fields")
    return value


def _matches(value: object, pattern: re.Pattern[str]) -> str:
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        raise ValueError("prepared request has invalid identity or digest")
    return value


def _text(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 8192:
        raise ValueError("prepared request has invalid plan text")
    if any(ord(char) < 32 and char not in "\n\t" for char in value):
        raise ValueError("prepared request has invalid plan text")
    try:
        value.encode("utf-8", errors="strict")
    except UnicodeError:
        raise ValueError("prepared request has invalid plan text") from None
    return value


def prepare_request(document: object) -> dict[str, Any]:
    """Return a deterministic task handoff or fixed held disposition, never a run."""
    data = _object(document, {"schema", "request", "target", "plan"})
    if data["schema"] != "factory-prepared-request/1":
        raise ValueError("prepared request schema is unsupported")
    request = _object(data["request"], {"id", "source_ref", "source_state", "evidence_sha256"})
    request_id = _matches(request["id"], _ID)
    source_ref = _matches(request["source_ref"], _ID)
    state = request["source_state"]
    if not isinstance(state, str) or state not in _STATES:
        raise ValueError("prepared request has invalid source state")
    witness = request["evidence_sha256"]
    if witness is not None:
        witness = _matches(witness, _SHA256)
    target = None
    if data["target"] is not None:
        supplied = _object(data["target"], {"repository_id", "commit", "tree"})
        target = {
            "repository_id": _matches(supplied["repository_id"], _ID),
            "commit": _matches(supplied["commit"], _GIT_OBJECT),
            "tree": _matches(supplied["tree"], _GIT_OBJECT),
        }
        if len(target["commit"]) != len(target["tree"]):
            raise ValueError("prepared request target object formats differ")
    plan = None
    if data["plan"] is not None:
        supplied = _object(data["plan"], {"capability", "architecture", "testing"})
        plan = {
            field: _text(supplied[field]) for field in ("capability", "architecture", "testing")
        }
    result: dict[str, Any] = {
        "schema": "factory-prepared-handoff/1",
        "disposition": "held",
        "reason": None,
        "request_id": request_id,
        "source_ref": source_ref,
        "source_evidence_sha256": witness,
        "target": None,
        "task_markdown": None,
        "task_sha256": None,
        "handoff_sha256": None,
        "run_id": None,
        "authority": "none",
        "dispatch": False,
        "acceptance": "not-evaluated",
    }
    if state != "verified" or witness is None:
        result["reason"] = "source-unverified"
    elif target is None:
        result["reason"] = "target-missing"
    elif plan is None:
        result["reason"] = "plan-missing"
    else:
        # These are the Factory's existing task concerns, not a new approval
        # or stage gate. The supplied plan remains verbatim within each section.
        task = (
            f"# Prepared request {request_id}\n\n"
            f"Source reference: {source_ref}\nSource evidence SHA-256: {witness}\n"
            f"Target repository: {target['repository_id']}\n"
            f"Target commit: {target['commit']}\nTarget tree: {target['tree']}\n\n"
            f"## Capability\n\n{plan['capability']}\n\n"
            f"## Architecture guidance\n\n{plan['architecture']}\n\n"
            f"## Testing and monitoring\n\n{plan['testing']}\n"
        )
        address = digest_obj(data).removeprefix("sha256:")
        result.update(
            disposition="prepared",
            target=target,
            task_markdown=task,
            task_sha256=digest_bytes(task.encode("utf-8")).removeprefix("sha256:"),
            handoff_sha256=address,
            run_id=f"prepared-{address}",
        )
    return result


def prepare_queue_handoff(
    document: object, *, repository: Path, repository_id: str,
) -> dict[str, Any]:
    """Render a revisioned queue receipt against an explicitly selected local Git root.

    The caller supplies the repository-ID binding. This is a local object check,
    not source authentication, access authorization, queue admission or dispatch.
    """
    from factory_runtime.host_git import HostGitError, resolve_commit_tree, run_host_git

    if isinstance(document, dict) and document.get("schema") == "factory-prepared-request/3":
        return _documented_queue_handoff(
            document, repository=repository, repository_id=repository_id,
        )
    data = _object(document, {"schema", "request", "target", "plan"})
    if data["schema"] != "factory-prepared-request/2":
        raise ValueError("revisioned prepared request schema is unsupported")
    request = _object(
        data["request"], {"id", "revision", "source_ref", "source_state", "evidence_sha256"}
    )
    revision = request["revision"]
    if type(revision) is not int or not 1 <= revision <= 2**53 - 1:
        raise ValueError("prepared request has invalid revision")
    binding = _matches(repository_id, _ID)
    legacy = {
        **data,
        "schema": "factory-prepared-request/1",
        "request": {key: value for key, value in request.items() if key != "revision"},
    }
    result = prepare_request(legacy)
    result.update(
        schema="factory-prepared-handoff/2", request_revision=revision, queue_receipt=None,
    )
    if result["disposition"] != "prepared":
        return result
    target = result["target"]
    if target["repository_id"] != binding:
        raise ValueError("prepared request repository does not match selected repository ID")
    try:
        root = repository.resolve(strict=True)
        top = Path(run_host_git(root, ["rev-parse", "--show-toplevel"]).decode().strip())
        if top.resolve() != root:
            raise ValueError("prepared request requires the repository root")
        actual_tree = resolve_commit_tree(root, target["commit"])
    except (OSError, HostGitError, RuntimeError, UnicodeError):
        # Do not disclose local paths, repository diagnostics or caller input.
        raise ValueError("prepared request target commit could not be verified") from None
    if actual_tree != target["tree"]:
        raise ValueError("prepared request target tree does not match exact commit")

    # The full canonical input, including revision, binds the immutable artifact.
    # A queue must reconcile different revisions of the same task ID itself.
    address = digest_obj(data).removeprefix("sha256:")
    task = result["task_markdown"].replace(
        "\n\nSource reference:", f"\n\nRequest revision: {revision}\nSource reference:", 1
    )
    task_sha256 = digest_bytes(task.encode("utf-8")).removeprefix("sha256:")
    run_id = f"prepared-{address}"
    result.update(
        task_markdown=task, task_sha256=task_sha256, handoff_sha256=address, run_id=run_id,
        queue_receipt={
            "schema": "factory-prepared-queue-receipt/1",
            "task_id": result["request_id"],
            "revision": revision,
            "repository_id": binding,
            "commit": target["commit"],
            "tree": target["tree"],
            "task_sha256": task_sha256,
            "handoff_sha256": address,
            "run_id": run_id,
            "authority": "none",
            "dispatch": False,
            "acceptance": "not-evaluated",
        },
    )
    return result


def _document_reference(value: object) -> dict[str, str]:
    reference = _object(value, {"repository_id", "commit", "path", "sha256"})
    path = reference["path"]
    if (not isinstance(path, str) or len(path) > 1024
            or any(part in {".", ".."} or _PATH_PART.fullmatch(part) is None
                   for part in path.split("/"))):
        raise ValueError("prepared task document path must be normalized and repo-relative")
    return {
        "repository_id": _matches(reference["repository_id"], _ID),
        "commit": _matches(reference["commit"], _GIT_OBJECT),
        "path": path,
        "sha256": _matches(reference["sha256"], _SHA256),
    }


def _read_task_document(repository: Path, reference: dict[str, str]) -> bytes:
    """Verify an ordinary tracked blob without checkout, provider reads or external paths."""
    from factory_runtime.host_git import (
        HostGitError,
        resolve_commit_tree,
        run_host_git_bounded,
    )

    try:
        resolve_commit_tree(repository, reference["commit"])
        listed = run_host_git_bounded(
            repository, ["ls-tree", "--full-tree", "-z", reference["commit"],
                         "--", reference["path"]], max_bytes=2048, timeout=15,
        )
        match = re.fullmatch(
            rb"(100644|100755) blob ([0-9a-f]{40}|[0-9a-f]{64})\t([^\x00]+)\x00",
            listed,
        )
        if match is None or match[3] != reference["path"].encode("ascii"):
            raise TaskDocumentMissing("prepared task document is not one ordinary tracked blob")
        raw = run_host_git_bounded(
            repository, ["cat-file", "blob", match[2].decode("ascii")],
            max_bytes=_MAX_BYTES, timeout=15,
        )
    except (OSError, HostGitError, RuntimeError, UnicodeError):
        raise ValueError("prepared task document could not be verified") from None
    if digest_bytes(raw) != "sha256:" + reference["sha256"]:
        raise ValueError("prepared task document content digest does not match")
    return raw


def _check_task_document(
    repository: Path, reference: dict[str, str], expected: object,
) -> None:
    raw = _read_task_document(repository, reference)
    try:
        observed = _parse_document(raw)
        equivalent = digest_obj(observed) == digest_obj(expected)
    except (ValueError, TypeError, RecursionError):
        raise ValueError("prepared task document is invalid") from None
    if not equivalent:
        raise ValueError("prepared task document does not match source and spec descriptors")


def _documented_queue_handoff(
    document: object, *, repository: Path, repository_id: str,
) -> dict[str, Any]:
    """Source-only extension: describe identity, never assert that a spec was approved."""
    data = _object(document, {"schema", "request", "target", "plan",
                              "task_document_ref", "spec_identity"})
    reference = (
        _document_reference(data["task_document_ref"])
        if data["task_document_ref"] is not None else None
    )
    identity = (
        {key: _text(value) for key, value in
         _object(data["spec_identity"], {"goal", "contract", "risk"}).items()}
        if data["spec_identity"] is not None else None
    )
    legacy = {"schema": "factory-prepared-request/2",
              **{field: data[field] for field in ("request", "target", "plan")}}
    result = prepare_queue_handoff(legacy, repository=repository, repository_id=repository_id)
    result.update(
        schema="factory-prepared-handoff/3", task_document_ref=None, spec_identity_sha256=None,
    )
    if result["disposition"] != "prepared":
        return result
    if reference is None or identity is None:
        result.update(
            disposition="held", reason=("task-document-missing" if reference is None
                                        else "spec-identity-missing"),
            target=None, task_markdown=None, task_sha256=None, handoff_sha256=None,
            run_id=None, queue_receipt=None,
        )
        return result
    if reference["repository_id"] != repository_id:
        raise ValueError("prepared task document does not match selected repository ID")
    expected = {**legacy, "schema": "factory-prepared-task-document/1",
                "spec_identity": identity}
    _check_task_document(repository, reference, expected)
    spec_digest = digest_obj(identity).removeprefix("sha256:")
    address = digest_obj(data).removeprefix("sha256:")
    task = result["task_markdown"].replace(
        "\n\n## Capability", f"\nTask document SHA-256: {reference['sha256']}\n"
        f"Descriptive spec identity SHA-256: {spec_digest}\n\n## Capability", 1,
    )
    task_digest = digest_bytes(task.encode("utf-8")).removeprefix("sha256:")
    run_id = f"prepared-{address}"
    receipt = {
        **result["queue_receipt"],
        "schema": "factory-prepared-queue-receipt/2",
        "source_ref": result["source_ref"],
        "source_evidence_sha256": result["source_evidence_sha256"],
        "task_document_ref": reference,
        "spec_identity_sha256": spec_digest,
        "handoff_sha256": address,
        "task_sha256": task_digest,
        "run_id": run_id,
    }
    result.update(
        task_document_ref=reference, spec_identity_sha256=spec_digest, task_markdown=task,
        task_sha256=task_digest, handoff_sha256=address, run_id=run_id, queue_receipt=receipt,
    )
    return result


def receipt_document(repository: Path, receipt: Mapping[str, Any]) -> bytes:
    """The exact bytes of a queue receipt's own task document, or ValueError.

    The receipt pins the document by commit, path and digest. The receipt regenerated from
    that document must identify the same request, revision, target, source and descriptive spec.
    """
    reference = _document_reference(receipt["task_document_ref"])
    raw = _read_task_document(repository, reference)
    try:
        document = _parse_document(raw)
        if not isinstance(document, dict):
            raise ValueError("prepared task document is invalid")
        request = {
            **{part: document[part] for part in ("request", "target", "plan", "spec_identity")},
            "schema": "factory-prepared-request/3", "task_document_ref": reference,
        }
        handoff = prepare_queue_handoff(
            request, repository=repository, repository_id=receipt["repository_id"],
        )
        made = handoff["queue_receipt"] or {}
        # Factory versions can word the rendered task differently, so task_sha256 may vary.
        same = all(made.get(name) == receipt[name] for name in (
            "task_id", "revision", "repository_id", "commit", "tree", "handoff_sha256",
            "source_ref", "source_evidence_sha256", "spec_identity_sha256",
        ))
    except (KeyError, TypeError, RecursionError):
        raise ValueError("prepared task document is invalid") from None
    if not same:
        raise ValueError("prepared task document does not match its receipt")
    return raw


def _parse_document(raw: bytes) -> object:
    """Parse bounded strict UTF-8 JSON without duplicate or nonfinite members."""

    """Read one bounded strict UTF-8 document without writing or starting."""

    def unique(items: list[tuple[str, Any]]) -> dict[str, Any]:
        if len(dict(items)) != len(items):
            raise ValueError("duplicate prepared request member")
        return dict(items)

    def constant(_value: str) -> Any:
        raise ValueError("nonfinite prepared request value")

    return json.loads(
        raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=constant,
    )


def read_fixture(path: Path) -> object:
    """Read one bounded strict UTF-8 document without writing or starting."""
    try:
        raw = read_stable_regular_bytes(
            path, label="prepared request fixture", max_bytes=_MAX_BYTES
        )
        document = _parse_document(raw)
    except (OSError, ValueError, RecursionError):
        raise ValueError(
            "prepared request fixture must be one bounded strict UTF-8 JSON file"
        ) from None
    return document
