import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "harness"))
from model_settings import RouteSelectionError, author_effort, resolve  # noqa: E402

MODEL = "gpt-6.3-astra"
AGENTS = ("codex", "codex-interactive")
ROLES = ("coder", "tester", "validator", "orchestrator")


class AuthorEffortIndependent(unittest.TestCase):
    def deny(self, call):
        with self.assertRaises(RouteSelectionError) as ctx:
            call()
        self.assertEqual(ctx.exception.code, "invalid-selection")

    def test_exact_hosted_persistent(self):
        for agent in AGENTS:
            with self.subTest(agent=agent):
                self.assertIsNone(author_effort(agent, "persistent", MODEL))

    def test_missing_and_inexact_model(self):
        for agent in AGENTS:
            self.deny(lambda agent=agent: author_effort(agent, "persistent"))
            for model in (
                "",
                "gpt-6.3-astra ",
                "GPT-6.3-ASTRA",
                "gpt-6.3",
                "gpt-6.3-astra-preview",
                "gpt-5",
            ):
                with self.subTest(agent=agent, model=model):
                    self.deny(
                        lambda agent=agent, model=model: author_effort(agent, "persistent", model)
                    )

    def test_other_adapters_and_unknown(self):
        for agent in ("codex-ollama", "claude", "agy", "muse", "cursor-agent", "unknown"):
            with self.subTest(agent=agent):
                self.deny(lambda agent=agent: author_effort(agent, "persistent", MODEL))
        self.deny(lambda: author_effort("codex", "unrecognized-effort", MODEL))

    def test_retained_ordinary(self):
        for agent in AGENTS:
            for effort in ("", "minimal", "low", "medium", "high", "xhigh", "max"):
                with self.subTest(agent=agent, effort=effort):
                    self.assertIsNone(author_effort(agent, effort))
        for agent in ("cursor-agent", "codex-ollama"):
            self.deny(lambda agent=agent: author_effort(agent, "high"))

    def test_resolve_all_roles_no_fallback(self):
        with tempfile.TemporaryDirectory() as home:
            for role in ROLES:
                for agent in AGENTS:
                    with self.subTest(role=role, agent=agent):
                        self.assertIsNotNone(
                            resolve(
                                role,
                                explicit={"agent": agent, "model": MODEL, "effort": "persistent"},
                                environ={"HOME": home},
                            )
                        )
                        self.deny(
                            lambda role=role, agent=agent: resolve(
                                role,
                                explicit={
                                    "agent": agent,
                                    "model": "gpt-6.3",
                                    "effort": "persistent",
                                },
                                environ={"HOME": home},
                            )
                        )

    def test_cli_exact_triplet_and_refusal(self):
        with tempfile.TemporaryDirectory() as home:
            env = {"HOME": home, "PATH": "/usr/bin:/bin"}

            def cli(agent, model):
                return subprocess.run(
                    [
                        sys.executable,
                        str(ROOT / "harness/model_settings.py"),
                        "coder",
                        "--agent",
                        agent,
                        "--model",
                        model,
                        "--effort",
                        "persistent",
                    ],
                    env=env,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    timeout=10,
                )

            for agent in AGENTS:
                with self.subTest(agent=agent):
                    good = cli(agent, MODEL)
                    self.assertEqual(good.returncode, 0)
                    self.assertEqual(
                        good.stdout.split(b"\0"),
                        [agent.encode(), MODEL.encode(), b"persistent", b""],
                    )
                    bad = cli(agent, "gpt-6.3")
                    self.assertNotEqual(bad.returncode, 0)
                    self.assertEqual(bad.stdout, b"")


if __name__ == "__main__":
    unittest.main(verbosity=2)
