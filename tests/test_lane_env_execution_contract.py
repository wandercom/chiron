"""Lane execution contract from S-chiron-126-1, observed through a real child."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

WRAPPER = Path(__file__).resolve().parents[1] / "harness" / "lane_env.sh"
ARGUMENTS = ("first", "", "two words", "*", "--last", "")
PROBE = """
import json
import os
import sys

keys = ("HOME", "TERM", "LANG", "SAMPLE_SECRET", "SECOND_SECRET")
print(json.dumps({"args": sys.argv[1:], "env": {key: os.getenv(key) for key in keys}}))
"""


class TestLaneExecution(unittest.TestCase):
    def test_arguments_status_and_supplied_environment(self) -> None:
        """Catch dropped or split arguments, remapped failures and baseline overrides."""
        self.check_child(term="test-terminal", expected_term="test-terminal", status=37)

    def test_blank_lines_allow_secret_and_absent_term_defaults(self) -> None:
        """Reject early manifest termination, blank-line errors and missing TERM fallback."""
        self.check_child(term=None, expected_term="dumb", status=0)

    def test_empty_term_defaults(self) -> None:
        """An explicitly empty TERM must also produce dumb."""
        self.check_child(term="", expected_term="dumb", status=0)

    def check_child(self, *, term: str | None, expected_term: str, status: int) -> None:
        env = {
            "PATH": os.defpath,
            "FACTORY_PYTHON": sys.executable,
        }
        if term is not None:
            env["TERM"] = term

        with TemporaryDirectory() as directory:
            cwd = Path(directory).resolve()
            home = cwd / "caller-home"
            secrets = home / ".harness" / "secrets"
            secrets.mkdir(parents=True)
            (secrets / "SAMPLE_SECRET").write_text("synthetic-value", encoding="utf-8")
            (secrets / "SECOND_SECRET").write_text("another-value", encoding="utf-8")
            env["HOME"] = str(home)
            manifest = cwd / "manifest"
            manifest.write_text(
                "\n# synthetic grants\nSAMPLE_SECRET\n\nSECOND_SECRET\n\n", encoding="utf-8"
            )
            child = cwd / "report.py"
            child.write_text(PROBE + f"sys.exit({status})\n", encoding="utf-8")
            result = subprocess.run(
                [WRAPPER, manifest, "--", sys.executable, "-I", "-S", child, *ARGUMENTS],
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=10,
            )

        self.assertEqual(result.returncode, status, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["args"], list(ARGUMENTS))
        self.assertEqual(report["env"]["HOME"], str(cwd))
        self.assertEqual(report["env"]["TERM"], expected_term)
        self.assertEqual(report["env"]["LANG"], "C.UTF-8")
        self.assertEqual(report["env"]["SAMPLE_SECRET"], "synthetic-value")
        self.assertEqual(report["env"]["SECOND_SECRET"], "another-value")
