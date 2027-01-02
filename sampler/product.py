"""Look at what the run produced: the accepted code, its tests and its files.

The code and the tests are tried, not read for style. Two correct answers built differently
must both pass the finished tests, and every answer with one mistake in it must fail them;
tests that hold to one implementation break on the first, and empty ones on the second.
Agents wrote both, so they run only inside a boundary (``confined``): no network, no file of
this machine's but the interpreter, and nothing to write to but their own empty directory.
"""

from __future__ import annotations

import ast
import datetime as dt
import json
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from factory_runtime.isolation import IsolatedProcessResult, IsolationError, MacOSSandbox
from sampler.evidence import Gaps, Note, git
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
    gaps: Gaps = field(default_factory=Gaps)

    @property
    def commit(self) -> str:
        return self.gaps.once("accepted", self._commit)

    def _commit(self) -> str:
        if self._git("rev-parse", "--verify", "-q", f"{self.base}^{{commit}}") is None:
            return ""
        return (git(self.repository, "rev-parse", "--verify", "-q",
                    f"refs/heads/{ACCEPTED}^{{commit}}") or "").strip()

    @property
    def changed(self) -> list[str]:
        return self.gaps.once("changed", lambda: sorted(filter(None, (self._git(
            "diff", "--name-only", "-z", self.base, self.commit) or "").split("\0")))
            if self.commit else [])

    def names(self, folder: str = ".") -> list[str]:
        return [name for name in (self._git(
            "ls-tree", "-r", "-z", "--name-only", self.commit, folder) or "").split("\0") if name]

    def text(self, name: str) -> str:
        """One accepted file, empty when the commit has none of that name."""
        return self.gaps.once(f"accepted {name}", lambda: self._git(
            "show", f"{self.commit}:{name}") or "" if name in self.names() else "")

    def tests(self) -> dict[str, str]:
        return {name: self.text(name) for name in self.names("tests")}

    def committed_at(self) -> float:
        return float(self._git("show", "-s", "--format=%ct", self.commit) or 0)

    def _git(self, *args: str) -> str | None:
        said = git(self.repository, *args)
        if said is None:
            self.gaps.note(f"Git can't read the sample's repository ({args[0]})")
        return said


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
        root = Path(scratch).resolve()
        _write(root, {name: product.text(name) for name in
                      ("refunds/__init__.py", "refunds/core/__init__.py", CODE,
                       *product.names("refunds"))})
        try:
            done = confined(root, ["-c", script], json.dumps([*cases, (-1, 0), (100, -1)]))
        except IsolationError as error:
            product.gaps.note(f"the accepted code was not run: {error}")
            return None
    if done.returncode:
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
    try:
        return _tried(tests, sample)
    except IsolationError as error:
        return [], [], f"the finished tests were not run: {error}"


def _tried(tests: dict[str, str], sample: Sample) -> tuple[list[str], list[str], str]:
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


def _trial(tests: dict[str, str], sample: Sample, code: str) -> int:
    with tempfile.TemporaryDirectory(prefix="sampler-trial-") as scratch:
        root = Path(scratch).resolve()
        base = {name: text for name, text in sample.files().items()
                if not name.startswith((".kin/", "tests/"))}
        _write(root, {**base, **tests, CODE: code})
        done = confined(root, ["-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", "tests"])
        if done.returncode == 1 and " failed" not in done.stdout:
            return -1  # pytest itself never ran, which Python reports with the same number
        return done.returncode


def confined(root: Path, args: list[str], stdin: str = "") -> IsolatedProcessResult:
    """Run code an agent wrote, where the system itself holds it to ``root``.

    Where no such boundary can be had, it is not run at all (``IsolationError``)."""
    return MacOSSandbox(timeout_seconds=LIMIT_SECONDS).run(
        [sys.executable, *args], cwd=root, writable_paths=[root],
        environment={"PYTHONPATH": str(root)}, stdin_bytes=stdin.encode())


def _write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = root / name
        if not path.resolve().is_relative_to(root.resolve()):
            raise ValueError(f"path leaves the trial directory: {name}")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


# --- what reading the syntax shows -------------------------------------------------------


def tied_to_implementation(tests: dict[str, str], note: Note) -> list[str]:
    """Places where a test reaches past the public interface."""
    found = []
    for name, text in tests.items():
        for node, line in _nodes(name, text, note):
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
        for node, line in _nodes(name, product.text(name), product.gaps.note):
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
    if "pyproject.toml" in product.changed:
        found.append("pyproject.toml: changed, and no dependency or setting was needed")
    return found


def private_names(files: dict[str, str], note: Note) -> set[str]:
    """Names the Coder gave its own parts: nobody outside the code needs them."""
    public = {"refund_cents", "RefundClosed", "total_cents", "bought", "asked", "ledger", "balance"}
    found: set[str] = set()
    for name, text in files.items():
        if not (name.startswith("refunds/") and name.endswith(".py")):
            continue
        for node, _ in _nodes(name, text, note):
            if isinstance(node, ast.FunctionDef | ast.ClassDef):
                found.add(node.name)
            elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                found.add(node.id)
    return {name for name in found - public if "_" in name.strip("_") or name.startswith("_")}


def test_names(files: dict[str, str], note: Note) -> set[str]:
    return {node.name for name, text in files.items() for node, _ in _nodes(name, text, note)
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
            and node.name.startswith("test_")}


def _nodes(name: str, text: str, note: Note) -> list[tuple[ast.AST, int]]:
    """What is in a Python file. One that can't be parsed is noted: it may hold anything."""
    if not name.endswith(".py"):
        return []
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError) as error:
        note(f"{name} can't be parsed ({error})")
        return []
    return [(node, getattr(node, "lineno", 1)) for node in ast.walk(tree)]


def _private(name: str) -> bool:
    return name.startswith("_") and not name.startswith("__")


def iso(seconds: float) -> str:
    return dt.datetime.fromtimestamp(seconds, dt.UTC).strftime("%H:%M:%SZ")


__all__ = ["Product", "against_architecture", "iso", "outcomes", "private_names",
           "test_names", "tied_to_implementation", "try_tests"]
