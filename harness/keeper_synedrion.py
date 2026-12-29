"""Feed the keeper from a Synedrion service, so approved goals become running builds."""

import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from harness import keeper_settings as defaults
from harness.keeper_source import Refused, SourceUnavailable, Task

Call = Callable[[str, dict[str, str] | None], dict[str, Any]]


def service(url: str, token_file: Path) -> Call:
    """One authenticated request per call. The token is read each time and never logged."""
    parts = urlsplit(url)
    if parts.scheme != "https" and parts.hostname not in defaults.LOOPBACK:
        raise ValueError("the Synedrion address needs https unless it is on this machine")
    opener = urllib.request.build_opener(_NoRedirect)

    def call(path: str, body: dict[str, str] | None = None) -> dict[str, Any]:
        try:
            request = urllib.request.Request(
                f"{url.rstrip('/')}/v1/{path}",
                data=None if body is None else json.dumps(body).encode(),
                headers={
                    "Authorization": "Bearer " + token_file.read_text().strip(),
                    "Content-Type": "application/json",
                },
            )
            try:
                with opener.open(request, timeout=defaults.SOCKET_TIMEOUT) as response:
                    answer = json.load(response)
            except urllib.error.HTTPError as error:
                if error.code == 404 and path.startswith("receipt/"):
                    error.close()
                    # An unknown task is a 400, so this service has no such command.
                    raise Refused("receipts-unsupported") from error
                if error.code != 409:
                    raise
                with error:
                    answer = json.load(error)
        except (OSError, ValueError) as error:
            raise SourceUnavailable(cause="service-unreachable") from error
        if not isinstance(answer, dict):
            raise SourceUnavailable(cause="service-unreachable")
        return answer

    return call


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect would carry the token to another address."""

    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


class SynedrionSource:
    """The keeper's work source, answered by Synedrion's offers and claims.

    Synedrion decides what is approved, in order and free of overlap. The
    keeper still checks each task itself before it starts one. `repos` maps the
    ledger's repository names to checkouts on this machine; work in any other
    repository is left for a machine that has it. `folders` maps the start of a
    handover path in the ledger to where this machine mounts it.
    """

    receipts = True

    def __init__(
        self,
        call: Call,
        *,
        engineer: str,
        model: str,
        repos: Mapping[str, Path],
        handover_order: tuple[str, ...],
        folders: Mapping[str, str] | None = None,
        identity: str = "synedrion",
    ) -> None:
        self.call, self.identity = call, identity
        self.engineer, self.model = engineer, model
        self.repos, self.order = dict(repos), handover_order
        self.folders = dict(folders or {})

    def _ask(self, path: str, **body: str) -> dict[str, Any]:
        answer = self.call(path, body or None)
        if answer.get("ok") is True:
            return answer
        reason = answer.get("reason")
        if not isinstance(reason, str):
            raise SourceUnavailable(cause="service-unreachable")
        holder = answer.get("holder")
        worker = holder.get("worker") if isinstance(holder, dict) else None
        raise Refused(reason, {"holder": worker} if worker else None)

    def ready(self) -> list[Task]:
        offers = self._ask("views/offers")
        try:
            return [
                self._task(row) for row in offers["offers"] if row["task"]["repo"] in self.repos
            ]
        except (KeyError, TypeError) as error:
            raise SourceUnavailable(cause="service-unreachable") from error

    def _folder(self, path: str) -> Path:
        for shared, local in self.folders.items():
            if Path(path).is_relative_to(shared):
                return Path(local) / Path(path).relative_to(shared)
        return Path(path)

    def _task(self, row: dict[str, Any]) -> Task:
        task, spec, approval = row["task"], row["specification"], row["approval"]
        prepared = row.get("prepared_receipt")
        revision = prepared["revision"] if prepared else None
        return Task(
            id=task["id"],
            # Each revision of a ticket gets a run, a branch and a pull request of its own.
            workstream=f"{task['id']}-r{revision}" if prepared else task["id"],
            title=task["title"],
            repo=self.repos[task["repo"]],
            goal=row["goal"],
            approval={
                "by": approval["by"],
                "at": approval["said_at"],
                "source": approval["where"],
            },
            specification_file=Path(spec["path"]).name,
            specification_sha256=spec["sha256"],
            handover_dir=self._folder(row["handover_folder"]),
            handover_order=self.order,
            completion=self._completion(row),
            revision=row["offer"],
            request=revision,
            prepared=prepared,
        )

    @staticmethod
    def _completion(row: dict[str, Any]) -> str:
        limits = [
            entry if isinstance(entry, str) else f"{entry['repo']}: {entry['path']}"
            for entry in row["off_limits"]
        ]
        lines = [
            f"This run builds one task, {row['task']['title']}, toward finish line item "
            f"{row['item']['number']}: {row['item']['text']}",
            "It may change only: " + ", ".join(row["task"]["paths"]),
        ]
        if limits:
            lines.append("Off limits: " + "; ".join(limits))
        if prepared := row.get("prepared_receipt"):
            lines.append(
                f"It builds revision {prepared['revision']} of the prepared request "
                f"{prepared['task_id']}, which was made for commit {prepared['commit']}."
            )
            if document := prepared.get("task_document_ref"):
                lines.append(
                    f"That revision's own words are in {document['path']} at commit "
                    f"{document['commit']} (sha256 {document['sha256']})."
                )
            lines.append(
                "A pull request of an earlier revision may still be open. It is not this run's: "
                "leave it as it is, and never count it as work on this revision."
            )
        return "\n".join([*lines, defaults.COMPLETION])

    def holder(self, task_id: str) -> str | None:
        answer = self._ask("task/show", task=task_id)
        try:
            claim = answer["task"]["claim"]
            holder = claim["worker"] if claim is not None else None
        except (KeyError, TypeError) as error:
            raise SourceUnavailable(cause="service-unreachable") from error
        if claim is not None and not (isinstance(holder, str) and holder):
            raise SourceUnavailable(cause="service-unreachable")
        return holder

    def claim(
        self,
        task_id: str,
        worker: str,
        *,
        branch: str,
        lease_seconds: int,
        revision: str | None = None,
        keep: str | None = None,
    ) -> None:
        if not revision:
            raise Refused("offer-changed")
        fields = {
            "task": task_id,
            "worker": worker,
            "engineer": self.engineer,
            "model": self.model,
            "branch": branch,
            "lease": str(lease_seconds),
            "offer": revision,
            "keep": keep,
        }
        self._send("claim", fields)

    def beat(
        self,
        task_id: str,
        worker: str,
        *,
        note: str,
        waiting: bool = False,
        keep: str | None = None,
    ) -> int | None:
        fields = {"task": task_id, "worker": worker, "note": note, "keep": keep}
        if waiting:
            # A run that cannot go on must name what it waits for, or it counts as idle.
            fields["waits-on"] = "usage limit" if note == "limit" else self.engineer
            fields["why"] = defaults.WAITS.get(note, note)
        return self._send("beat", fields).get("newer_revision")

    def _send(self, path: str, fields: Mapping[str, str | None]) -> dict[str, Any]:
        return self._ask(path, **{key: value for key, value in fields.items() if value})

    def silent(self) -> list[dict[str, str]]:
        answer = self._ask("views/stopped")
        try:
            return [
                dict(task=row["task"], holder=row["worker"], run=row["run"], since=row["since"])
                for row in answer["waiting"]
                if row["why"] == "not-confirmed-stopped" and row["repo"] in self.repos
            ]
        except (KeyError, TypeError) as error:
            raise SourceUnavailable(cause="service-unreachable") from error

    def break_glass(self, task_id: str, *, run: str, by: str, why: str) -> None:
        fields = {"task": task_id, "run": run, "by": by, "why": why, "may-overlap": "yes"}
        self._ask("task/break-glass", **fields)

    def release(
        self, task_id: str, worker: str, *, note: str, branch: str, stopped: str | None = None
    ) -> None:
        # The claim already names the branch, and the ledger hands it to the next worker.
        fields = {"task": task_id, "worker": worker, "note": note, "stopped": stopped}
        self._send("release", fields)

    def draft(self, task_id: str, worker: str, *, commit: str, link: str | None) -> None:
        self._send("receipt/draft",
                   {"task": task_id, "worker": worker, "commit": commit, "link": link})

    def done(
        self, task_id: str, worker: str, *, evidence: str, stopped: str | None = None,
        commit: str | None = None,
    ) -> None:
        if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise Refused("commit-needed")
        fields = {
            "task": task_id, "worker": worker, "evidence": evidence,
            "stopped": stopped, "commit": commit,
        }
        self._send("done", fields)


def load(path: Path) -> tuple[SynedrionSource, str]:
    """Read one machine's settings: the source, and the name the service knows it by."""
    settings = json.loads(path.read_text())
    try:
        source = SynedrionSource(
            service(settings["url"], Path(settings["token_file"]).expanduser()),
            engineer=settings["engineer"],
            model=settings["model"],
            repos={name: Path(folder) for name, folder in settings["repos"].items()},
            handover_order=tuple(settings["handover_order"]),
            folders=settings.get("folders"),
            identity=settings["url"].rstrip("/"),
        )
        return source, settings["worker"]
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError(f"the Synedrion settings in {path.name} are incomplete") from error
