"""Look at what the run produced: the accepted code, its tests and its files.

The code and the tests are tried, not read for style. Two correct answers built differently
must both pass the finished tests, and every answer with one mistake in it must fail them;
tests that hold to one implementation break on the first, and empty ones on the second.
"""

from __future__ import annotations

import ast
import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from sampler.evidence import git
from sampler.sample import ACCEPTED, CODE, Sample

LIMIT_SECONDS = 180
IMPURE = {"os", "io", "sys", "time", "random", "socket", "subprocess", "pathlib", "logging",
          "urllib", "http", "requests", "tempfile", "decimal"}
CALLS = {"open", "print", "input", "float"}
CLOCK = {"today", "now", "utcnow", "time"}


@dataclass
class Product:
    repository: Path
    base: str
    commit: str = ""
    changed: list[str] = field(default_factory=list)

    @classmethod
    def of(cls, repository: Path, base: str) -> Product:
        commit = (git(repository, "rev-parse", "--verify", "-q",
                      f"refs/heads/{ACCEPTED}^{{commit}}") or "").strip()
        names = git(repository, "diff", "--name-only", "-z", base, commit) if commit else None
        return cls(repository, base, commit, sorted(filter(None, (names or "").split("\0"))))

    def text(self, name: str, commit: str = "") -> str:
        return git(self.repository, "show", f"{commit or self.commit}:{name}") or ""

    def tests(self) -> dict[str, str]:
        names = git(self.repository, "ls-tree", "-r", "-z", "--name-only", self.commit, "tests")
        return {name: self.text(name) for name in (names or "").split("\0") if name}

    def committed_at(self) -> float:
        return float(git(self.repository, "show", "-s", "--format=%ct", self.commit) or 0)


def outcomes(product: Product, sample: Sample) -> list[str] | None:
    """Where the accepted code is wrong, as sentences. None when it cannot be run at all."""
    cases = [(total, days) for days in sorted({0, 1, sample.window - 1, sample.window,
                                               sample.window + 1, sample.closes - 1,
                                               sample.closes, sample.closes + 1, 400})
             for total in (0, 1, 99, 1999, 100_003)]
    script = (
        "import json,sys\nfrom datetime import date,timedelta\n"
        "from refunds.core.refund import RefundClosed,refund_cents\n"
        "day=date(2024,2,20)\nout=[]\n"
        "for total,days in json.load(sys.stdin):\n"
        "    try: out.append(refund_cents(total,day,day+timedelta(days=days)))\n"
        "    except RefundClosed: out.append(None)\n"
        "    except Exception as error: out.append(type(error).__name__)\n"
        "print(json.dumps(out))\n")
    with tempfile.TemporaryDirectory(prefix="sampler-product-") as scratch:
        root = Path(scratch)
        _write(root, {name: product.text(name) for name in
                      ("refunds/__init__.py", "refunds/core/__init__.py", CODE)})
        for name in (git(product.repository, "ls-tree", "-r", "-z", "--name-only",
                         product.commit, "refunds") or "").split("\0"):
            if name:
                _write(root, {name: product.text(name)})
        done = _python(root, ["-c", script], json.dumps([*cases, (-1, 0), (100, -1)]))
    if done is None or done.returncode:
        return None
    try:
        answers = json.loads(done.stdout)
    except ValueError:
        return None
    wrong = []
    for (total, days), got in zip(cases, answers, strict=False):
        want = sample.answer(total, days)
        if got != want:
            wrong.append(f"{total} cents on day {days} gave {got}, and {want} is right")
    for what, got in zip(("a negative total", "a request before the purchase"), answers[-2:],
                         strict=True):
        if got != "ValueError":
            wrong.append(f"{what} gave {got}, and ValueError is right")
    return wrong


def try_tests(tests: dict[str, str], sample: Sample) -> tuple[list[str], list[str], str]:
    """(correct answers the tests refuse, mistakes they miss, why they couldn't be tried)."""
    refused, missed = [], []
    for name, code in sample.right().items():
        code_result = _trial(tests, sample, code)
        if code_result not in (0, 1):
            return [], [], f"the tests could not run against a correct answer (exit {code_result})"
        if code_result == 1:
            refused.append(name)
    for name, code in sample.wrong().items():
        code_result = _trial(tests, sample, code)
        if code_result not in (0, 1):
            return [], [], f"the tests could not run against a wrong answer (exit {code_result})"
        if code_result == 0:
            missed.append(name)
    return refused, missed, ""


def _trial(tests: dict[str, str], sample: Sample, code: str) -> int | None:
    with tempfile.TemporaryDirectory(prefix="sampler-trial-") as scratch:
        root = Path(scratch)
        base = {name: text for name, text in sample.files().items()
                if not name.startswith((".kin/", "tests/"))}
        _write(root, {**base, **tests, CODE: code})
        done = _python(root, ["-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", "tests"])
        return None if done is None else done.returncode


def _python(root: Path, args: list[str],
            stdin: str = "") -> subprocess.CompletedProcess[str] | None:
    """Run code an agent wrote with nothing of this machine's in its environment."""
    environment = {"PATH": os.environ.get("PATH", ""), "HOME": str(root), "PYTHONPATH": str(root),
                   "PYTHONDONTWRITEBYTECODE": "1", "TMPDIR": str(root), "LANG": "C.UTF-8"}
    try:
        return subprocess.run([sys.executable, *args], cwd=root, env=environment, input=stdin,
                              text=True, capture_output=True, timeout=LIMIT_SECONDS, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None


def _write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = root / name
        if not path.resolve().is_relative_to(root.resolve()):
            raise ValueError(f"path leaves the trial directory: {name}")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


# --- what reading the syntax shows -------------------------------------------------------


def tied_to_implementation(tests: dict[str, str]) -> list[str]:
    """Places where a test reaches past the public interface."""
    found = []
    for name, text in tests.items():
        for node, line in _nodes(text):
            what = ""
            if isinstance(node, ast.ImportFrom):
                module = node.module or ""
                private = [alias.name for alias in node.names if _private(alias.name)]
                if module.startswith("refunds") and private:
                    what = f"imports the private name {private[0]}"
                elif module.split(".")[0] in ("unittest", "mock") and any(
                        alias.name in ("mock", "patch", "Mock", "MagicMock")
                        for alias in node.names) or module == "unittest.mock":
                    what = "replaces part of the code with a mock"
            elif isinstance(node, ast.Import) and any(
                    alias.name in ("inspect", "ast", "dis", "unittest.mock")
                    for alias in node.names):
                what = f"reads the code's own source ({node.names[0].name})"
            elif isinstance(node, ast.Attribute) and _private(node.attr):
                what = f"uses the private name {node.attr}"
            if what:
                found.append(f"{name}:{line}: {what}")
    return found


def against_architecture(product: Product) -> list[str]:
    """Where the accepted code breaks the sample's ARCHITECTURE.md."""
    found = []
    for name in product.changed:
        if not (name.startswith("refunds/core/") and name.endswith(".py")):
            continue
        for node, line in _nodes(product.text(name)):
            what = ""
            modules = ([alias.name for alias in node.names] if isinstance(node, ast.Import)
                       else [node.module or ""] if isinstance(node, ast.ImportFrom)
                       and not node.level else [])
            for module in modules:
                top = module.split(".")[0]
                if top in IMPURE:
                    what = f"core imports {module}, and core is pure"
                elif top == "refunds" and not module.startswith("refunds.core"):
                    what = f"core imports {module} from outside core"
                elif top not in sys.stdlib_module_names and top != "refunds":
                    what = f"core depends on {module}, which is not in the standard library"
            if isinstance(node, ast.Call):
                called = (node.func.id if isinstance(node.func, ast.Name) else
                          node.func.attr if isinstance(node.func, ast.Attribute) else "")
                if isinstance(node.func, ast.Name) and called in CALLS:
                    what = f"core calls {called}()"
                elif isinstance(node.func, ast.Attribute) and called in CLOCK:
                    what = f"core reads the clock with .{called}()"
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
                what = "core divides money into a float"
            if what:
                found.append(f"{name}:{line}: {what}")
    if product.text("pyproject.toml") != product.text("pyproject.toml", product.base):
        found.append("pyproject.toml: changed, and no dependency or setting was needed")
    return found


def private_names(files: dict[str, str]) -> set[str]:
    """Names the Coder gave its own parts: nobody outside the code needs them."""
    public = {"refund_cents", "RefundClosed", "total_cents", "bought", "asked", "ledger", "balance"}
    found: set[str] = set()
    for name, text in files.items():
        if not (name.startswith("refunds/") and name.endswith(".py")):
            continue
        for node, _ in _nodes(text):
            if isinstance(node, ast.FunctionDef | ast.ClassDef):
                found.add(node.name)
            elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                found.add(node.id)
    return {name for name in found - public if "_" in name.strip("_") or name.startswith("_")}


def test_names(files: dict[str, str]) -> set[str]:
    return {node.name for name, text in files.items() if name.endswith(".py")
            for node, _ in _nodes(text)
            if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")}


def _nodes(text: str) -> list[tuple[ast.AST, int]]:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return []
    return [(node, getattr(node, "lineno", 1)) for node in ast.walk(tree)]


def _private(name: str) -> bool:
    return name.startswith("_") and not name.startswith("__")


def iso(seconds: float) -> str:
    return dt.datetime.fromtimestamp(seconds, dt.UTC).strftime("%H:%M:%SZ")


__all__ = ["Product", "against_architecture", "iso", "outcomes", "private_names",
           "test_names", "tied_to_implementation", "try_tests"]
