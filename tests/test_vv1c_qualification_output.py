"""Check the public receipt and process status in docs/DASH-QUALIFICATION.md."""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import NoReturn


def _run_unknown_client() -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [sys.executable, "-B", "-m", "scripts.dash_qualification", "--client", "fixture-unknown"],
        cwd=Path(__file__).resolve().parents[1],
        env={"PATH": os.defpath},
        capture_output=True,
        timeout=30,
        check=False,
    )


def _reject_non_json_number(token: str) -> NoReturn:
    raise ValueError(f"Invalid JSON number: {token}")


def test_unsupported_receipt() -> None:
    """Extra output, non-JSON numbers or a different evidence category invalidate the receipt."""
    result = _run_unknown_client()
    receipt = json.loads(result.stdout.decode("utf-8"), parse_constant=_reject_non_json_number)
    assert isinstance(receipt, dict)
    assert receipt["evidence"] == "unsupported"


def test_unsupported_exit_status() -> None:
    """Reporting success for an unsupported client would mislead automation."""
    result = _run_unknown_client()
    assert result.returncode == 2, result.stderr
