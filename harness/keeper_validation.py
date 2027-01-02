"""What the run's own Validator recorded about one commit, to name what a held build lacks.

This never becomes a validation receipt. The keeper starts the Validator, on its own account,
and a result names no seat and carries no signature. The keeper, the Coder or the Validator
could each have written it, so passing it on as somebody else's word would be the keeper
validating its own claim."""

from dataclasses import dataclass
from pathlib import Path

from harness import run_record

FAILED = {"tests-failed", "tests-timed-out"}
PASSED = "tests-passed"


@dataclass(frozen=True)
class Validation:
    """Why the commit has no independent validation yet, and the results that say so."""

    reason: str
    results: tuple[str, ...] = ()


def recorded(root: Path, commit: str) -> Validation:
    results: list[str] = []
    latest: dict[str, tuple[str, str]] = {}  # A check that ran again counts by its last result.
    elsewhere = False
    unreadable: list[str] = []
    # A check that was cut off leaves its folder and no result.
    for path in sorted(folder / "result.json" for folder in root.glob("validation/*")):
        name = str(path.relative_to(root))
        try:
            row = run_record.read_json(path)
            status, finished, command = row["status"], row["finished_at"], str(row["command"])
            tested = row["candidate"]["commit"] if "candidate" in row else row["requested_commit"]
            ran = status == PASSED or status in FAILED
            if tested == commit:
                results.append(name)
                if ran:
                    latest[command] = max(latest.get(command, ("", "")), (finished, status))
            elsewhere |= ran and tested != commit
        except (OSError, ValueError, KeyError, TypeError):
            unreadable.append(name)
    outcomes = {status for _, status in latest.values()}
    if outcomes & FAILED:
        reason = "validation-failed"
    elif unreadable:
        return Validation("validation-unreadable", tuple(unreadable))
    elif outcomes:
        reason = "needs-independent-validation"
    else:
        reason = "validated-another-commit" if elsewhere else "not-validated"
    return Validation(reason, tuple(results))
