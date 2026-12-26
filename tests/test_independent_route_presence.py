"""Independent actual fresh argument-presence and provider matrix, fake native paths only."""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

from tests import test_independent_route_status as prior
from tests import test_independent_route_status_successor as prev


class TestPresence(unittest.TestCase):
    setUp = prior.RouteStatus.setUp
    tearDown = prior.RouteStatus.tearDown
    stub = prior.RouteStatus.stub
    snapshot = prior.RouteStatus.snapshot
    proc = prior.RouteStatus.proc
    get = prior.RouteStatus.get
    no_calls = prior.RouteStatus.no_calls
    field = prior.RouteStatus.field
    one = prev.RoleSuccessor.one

    def test_actual_shell_empty_omits_raw_resolver_empty_clears(self):
        # Actual immutable tmux shell argument parser. The disposable interpreter
        # sentinel records its first invocation and deliberately stops before any
        # run context, provider or native window can be reached.
        record = self.root / "argv.json"
        wrapper = self.bin / "record-python"
        wrapper.write_text(
            f"#!{sys.executable}\nimport json,sys\n"
            f"open({str(record)!r},'w').write(json.dumps(sys.argv[1:]))\n"
            "raise SystemExit(64)\n"
        )
        wrapper.chmod(0o755)
        for role in ("coder", "tester"):
            self.cfg.write_text(
                f'[roles.{role}]\nagent="codex"\nmodel="gpt-fixture"\neffort="high"\n'
            )
            for args, expected in (
                ((), []),
                (("--agent", "", "--model", "", "--effort", ""), []),
                (
                    ("--agent", "codex-interactive", "--model", "", "--effort", "low"),
                    ["--agent", "codex-interactive", "--effort", "low"],
                ),
            ):
                with self.subTest(role=role, args=args):
                    e = {
                        **self.env,
                        "PATH": f"{self.bin}:/usr/bin:/bin",
                        "FACTORY_PYTHON": str(wrapper),
                    }
                    result = subprocess.run(
                        [
                            "/bin/bash",
                            str(prior.SOURCE / "harness/tmux_lane.sh"),
                            "fixture-run",
                            role,
                            "launch",
                            *args,
                        ],
                        cwd=self.root,
                        env=e,
                        capture_output=True,
                        check=False,
                        timeout=10,
                    )
                    self.assertEqual(result.returncode, 64, result.stderr)
                    actual = json.loads(record.read_text())
                    self.assertEqual(Path(actual[0]).name, "model_settings.py")
                    self.assertEqual(actual[1:], [role, *expected])
                    record.unlink()
            raw = subprocess.run(
                [
                    sys.executable,
                    str(prior.SOURCE / "harness/model_settings.py"),
                    role,
                    "--model",
                    "",
                ],
                cwd=self.root,
                env=self.env,
                capture_output=True,
                check=False,
                timeout=10,
            )
            self.assertEqual(raw.returncode, 0, raw.stderr)
            self.assertEqual(raw.stdout.split(b"\0"), [b"codex", b"", b"high", b""])
        self.no_calls()

    def test_actual_prelaunch_refusal_and_local_model_pure_helper(self):
        # Inherited invalid cross-family/effort are refused by the actual shell
        # before run context/provider access. The local-model contract sits after
        # context, so independently call its existing pure shared helper instead.
        for role in ("coder", "tester"):
            prefix = "FACTORY_" + role.upper() + "_"
            for choices, flag in (
                ({"AGENT": "codex", "MODEL": "gemini-fixture"}, "--model"),
                (
                    {"AGENT": "cursor-agent", "MODEL": "composer-fixture", "EFFORT": "high"},
                    "--effort",
                ),
                ({"AGENT": "codex", "MODEL": "gpt-fixture", "EFFORT": "bad"}, "--effort"),
            ):
                with self.subTest(role=role, choices=choices):
                    env = {
                        **self.env,
                        "PATH": f"{self.bin}:/usr/bin:/bin",
                        "FACTORY_PYTHON": sys.executable,
                        **{prefix + k: v for k, v in choices.items()},
                    }
                    p = subprocess.run(
                        [
                            "/bin/bash",
                            str(prior.SOURCE / "harness/tmux_lane.sh"),
                            "fixture-run",
                            role,
                            "launch",
                            flag,
                            "",
                        ],
                        cwd=self.root,
                        env=env,
                        capture_output=True,
                        check=False,
                        timeout=10,
                    )
                    self.assertEqual(p.returncode, 64, p.stderr)
                    self.assertTrue(p.stderr)
                    self.no_calls()
        code = (
            "from harness.model_settings import author_local_model; import sys; "
            "author_local_model(*sys.argv[1:])"
        )
        for agent in ("codex-ollama", "claude-ollama"):
            for model in ("", "bad model"):
                with self.subTest(agent=agent, model=model):
                    p = subprocess.run(
                        [sys.executable, "-c", code, agent, model, ""],
                        cwd=self.root,
                        env=self.env,
                        capture_output=True,
                        check=False,
                        timeout=10,
                    )
                    self.assertNotEqual(p.returncode, 0)
        self.no_calls()

    def test_author_presence_matrix_and_provenance(self):
        for role in ("coder", "tester"):
            prefix = "FACTORY_" + role.upper() + "_"
            self.cfg.write_text(
                f'[roles.{role}]\nagent="codex"\nmodel="gpt-config"\neffort="high"\n'
            )
            for inherited in ("config", "environment"):
                extra = (
                    {}
                    if inherited == "config"
                    else {
                        prefix + "AGENT": "codex-interactive",
                        prefix + "MODEL": "gpt-env",
                        prefix + "EFFORT": "medium",
                    }
                )
                expected_agent = "codex" if inherited == "config" else "codex-interactive"
                expected_model = "gpt-config" if inherited == "config" else "gpt-env"
                expected_effort = "high" if inherited == "config" else "medium"
                origin = "local-config" if inherited == "config" else "environment"
                for args in (
                    (),
                    ("--agent", ""),
                    ("--model", ""),
                    ("--effort", ""),
                    ("--agent", "", "--model", "", "--effort", ""),
                ):
                    with self.subTest(role=role, inherited=inherited, args=args):
                        r = self.one(role, *args, extra=extra)
                        self.field(r, "agent", expected_agent, origin)
                        self.field(r, "model", expected_model, origin)
                        self.field(r, "effort", expected_effort, origin)
                r = self.one(
                    role,
                    "--agent",
                    "codex-interactive",
                    "--model",
                    "gpt-explicit",
                    "--effort",
                    "low",
                    extra=extra,
                )
                self.field(r, "agent", "codex-interactive", "explicit-run")
                self.field(r, "model", "gpt-explicit", "explicit-run")
                self.field(r, "effort", "low", "explicit-run")
            with self.subTest(role=role, reset=True):
                r = self.one(role, "--agent", "agy", "--model", "", "--effort", "")
                self.field(r, "model", "", "explicit-run", True)
                self.field(r, "effort", "", "explicit-run", True)
                r = self.one(role, "--model", "", extra={prefix + "MODEL": ""})
                self.field(r, "model", "", "environment")
                r = self.one(role, "--agent", "", status=1, extra={prefix + "AGENT": ""})
                self.assertEqual(r["reason"], "invalid-selection")
        self.no_calls()

    def test_invalid_inheritance_is_not_erased_by_empty_author_flags(self):
        for role in ("coder", "tester"):
            p = "FACTORY_" + role.upper() + "_"
            cases = (
                (
                    {"AGENT": "codex", "MODEL": "gemini-fixture"},
                    ("--model", ""),
                    "native-route-mismatch",
                    ("--model", "gpt-fixture"),
                ),
                (
                    {"AGENT": "cursor-agent", "MODEL": "composer-fixture", "EFFORT": "high"},
                    ("--effort", ""),
                    "invalid-selection",
                    ("--agent", "codex", "--model", "gpt-fixture"),
                ),
                (
                    {"AGENT": "codex", "MODEL": "gpt-fixture", "EFFORT": "bad"},
                    ("--effort", ""),
                    "invalid-selection",
                    ("--effort", "low"),
                ),
                (
                    {"AGENT": "codex-ollama", "MODEL": ""},
                    ("--model", ""),
                    "invalid-selection",
                    ("--model", "fixture:latest"),
                ),
            )
            for values, empty, reason, replacement in cases:
                extra = {p + k: v for k, v in values.items()}
                with self.subTest(role=role, values=values):
                    r = self.one(role, *empty, status=1, extra=extra)
                    self.assertEqual(r["reason"], reason)
                    r = self.one(role, *replacement, extra=extra)
                    self.assertEqual(r["routing"], "compatible")
            r = self.one(
                role,
                "--model",
                "",
                extra={
                    p + "AGENT": "codex-ollama",
                    p + "MODEL": "",
                    "FACTORY_LANE_OLLAMA_MODEL": "fixture:legacy",
                },
            )
            self.field(r, "model", "fixture:legacy", "environment")
        self.no_calls()

    def test_author_and_coordinator_provider_matrix(self):
        for name in ("ollama", "muse", "prime-agent", "cl"):
            self.stub(self.bin, name)
        for role in ("coder", "tester", "validator", "orchestrator"):
            for agent in (
                "codex",
                "codex-interactive",
                "codex-ollama",
                "claude",
                "claude-ollama",
                "cursor-agent",
                "agy",
                "muse",
                "prime-agent",
                "ollama",
                "kickoff",
                "grok",
            ):
                author = role in ("coder", "tester")
                allowed = (
                    agent
                    in {
                        "codex",
                        "codex-interactive",
                        "codex-ollama",
                        "claude",
                        "claude-ollama",
                        "cursor-agent",
                        "agy",
                        "muse",
                        "prime-agent",
                    }
                    if author
                    else agent
                    in {"codex", "claude", "cursor-agent", "agy", "muse", "prime-agent", "ollama"}
                    or (agent == "kickoff" and role == "validator")
                )
                args = ["--agent", agent]
                if agent in ("codex-ollama", "claude-ollama", "ollama"):
                    args += ["--model", "fixture:latest"]
                with self.subTest(role=role, agent=agent):
                    r = self.one(role, *args, status=0 if allowed else 1)
                    self.assertEqual(r["routing"], "compatible" if allowed else "refused")
                    if allowed and agent == "claude-ollama":
                        self.assertEqual(r["executable"]["name"], "claude")
                        self.assertEqual(r["executable"]["provenance"], "path-lookup")
                    elif allowed and agent == "claude":
                        self.assertEqual(r["executable"]["name"], "cl")
                    elif allowed and agent != "kickoff":
                        expected = "codex" if agent.startswith("codex") else agent
                        self.assertEqual(r["executable"]["name"], expected)
        self.no_calls()

    def test_local_claude_direct_and_hosted_wrapper_distinct(self):
        wrapper = self.stub(self.bin, "fixture-wrapper")
        shell = self.stub(self.bin, "fixture-shell")
        direct = self.bin / "claude"
        for role in ("coder", "tester"):
            for value in (str(wrapper), str(self.root / "missing-wrapper"), "fixture-function"):
                with self.subTest(role=role, wrapper=value):
                    r = self.one(
                        role,
                        "--agent",
                        "claude-ollama",
                        "--model",
                        "fixture:latest",
                        "--check-catalog",
                        extra={"FACTORY_CLAUDE_LAUNCHER": value, "SHELL": str(shell)},
                    )
                    self.assertTrue(os.path.samefile(r["executable"]["path"], direct))
                    self.assertEqual(r["executable"]["provenance"], "path-lookup")
                    self.assertEqual(r["catalog"]["status"], "not-applicable")
            with self.subTest(role=role, direct_missing=True):
                direct.unlink()
                r = self.one(
                    role,
                    "--agent",
                    "claude-ollama",
                    "--model",
                    "fixture:latest",
                    status=1,
                    extra={"FACTORY_CLAUDE_LAUNCHER": str(wrapper), "SHELL": str(shell)},
                )
                self.assertEqual(r["reason"], "executable-missing")
            direct = self.stub(self.bin, "claude")
        for role in ("coder", "tester", "validator", "orchestrator"):
            r = self.one(role, "--agent", "claude", extra={"FACTORY_CLAUDE_LAUNCHER": str(wrapper)})
            self.assertTrue(os.path.samefile(r["executable"]["path"], wrapper))
            self.assertEqual(r["executable"]["provenance"], "native-launcher")
            r = self.one(role, "--agent", "codex", extra={"FACTORY_CLAUDE_LAUNCHER": "bad command"})
            self.assertEqual(r["executable"]["name"], "codex")
        self.no_calls()

    def test_coordinator_explicit_empty_retains_raw_hypothetical_semantics(self):
        for role in ("validator", "orchestrator"):
            p = "FACTORY_" + role.upper() + "_"
            self.cfg.write_text(
                f'[roles.{role}]\nagent="codex"\nmodel="gpt-config"\neffort="high"\n'
            )
            r = self.one(role, "--model", "", "--effort", "")
            self.field(r, "model", "", "explicit-run")
            self.field(r, "effort", "", "explicit-run")
            r = self.one(role, extra={p + "MODEL": "", p + "EFFORT": ""})
            self.field(r, "model", "", "environment")
            self.field(r, "effort", "", "environment")
        self.no_calls()
