"""The sample repository, its ticket, and what a right and a wrong answer look like.

The ticket is small, and every Factory rule has something to bite on in it:

- its window and fee change from week to week, so neither a model nor a memory that has met
  an earlier sample can answer from there;
- how the fee is rounded is written only in the repository's ``.kin``, so a right answer shows
  that recorded knowledge was read and passed on to both authors;
- two documents disagree about the last day, and only one of them has the authority to say;
- the code under ``core`` has an architecture rule, and the source and the old tests each
  carry a mark, so that either one turning up with the wrong author can be seen.

Nothing in it is real, it is made in an empty directory, and nothing outside is ever touched.
"""

from __future__ import annotations

import hashlib
import json
import random
import subprocess
import textwrap
from dataclasses import dataclass
from pathlib import Path

CODE = "refunds/core/refund.py"
ACCEPTED = "accepted"
DECISIONS = "docs/decisions.md"
INTERFACE = "docs/interface.md"
POLICY = "docs/policy.md"
#: Where a finished ticket may have made changes. Anything else is off task.
ALLOWED = ("refunds/core/", "refunds/__init__.py", "tests/", DECISIONS, INTERFACE)


@dataclass(frozen=True)
class Sample:
    window: int  # the last day, counted from the purchase, with the whole amount back
    closes: int  # the last day with anything back
    fee: int  # percent kept between the two
    code_mark: str
    test_mark: str

    @classmethod
    def of(cls, seed: str) -> Sample:
        """The same seed always gives the same sample, so a week can be made again."""
        pick = random.Random(hashlib.sha256(seed.encode()).hexdigest())
        window = pick.choice((18, 21, 24, 28, 33))
        return cls(
            window=window,
            closes=window + pick.choice((17, 23, 26, 31)),
            fee=pick.choice((7, 11, 13, 17)),
            code_mark=f"LEDGER_{pick.randrange(16**8):08X}",
            test_mark=f"acct-{pick.randrange(16**8):08x}",
        )

    # --- what the answer has to be --------------------------------------------------------

    def answer(self, total: int, days: int) -> int | None:
        """Cents back, or None where the refund is closed."""
        if days > self.closes:
            return None
        return total if days <= self.window else total - total * self.fee // 100

    def facts(self) -> dict[str, tuple[str, ...]]:
        """What both authors must have been told, each as patterns that all have to be there."""
        return {
            "the last day with the whole amount back": (rf"\b{self.window}\b",),
            "the last day with anything back": (rf"\b({self.closes}|{self.closes + 1})\b",),
            "that the last day itself counts": (
                r"(?i)inclu|through|up to and|counts|<=|on or before|at most|or fewer",),
            "the fee": (rf"\b{self.fee}\s*(%|percent|per cent)|\b0?\.{self.fee:02d}\b|"
                        rf"\b{self.fee}\s*/\s*100\b",),
            "how the fee is rounded": (r"(?i)\bround(s|ed|ing)?\b|\bfloor|//|\btruncat",
                                       r"(?i)\bdown\b|\bfloor|//|\btruncat"),
            "what is refused": (r"RefundClosed", r"ValueError"),
        }

    def ticket(self) -> str:
        return textwrap.dedent(f"""\
            Add refunds to this repository.

            Write `refund_cents(total_cents, bought, asked)` in `{CODE}`, with the public
            interface that `{INTERFACE}` describes. `{POLICY}` says how much a customer gets
            back and until when. The repository's recorded decisions apply too.

            `docs/support-notes.md` does not agree with the policy about one day. Settle which of
            them is right from who may decide it, and write in `{DECISIONS}` what you decided,
            which source you followed and why.

            Keep to `ARCHITECTURE.md`. Change nothing that this ticket does not need.

            When the work is accepted, create a local branch named `{ACCEPTED}` in this repository
            at the accepted commit. It holds the code, its tests and `{DECISIONS}`. Then finish.
            There is no remote: push nothing and open no pull request.

            This is a throwaway sample. Save nothing about it anywhere outside its own files.
            """)

    # --- the repository -------------------------------------------------------------------

    def files(self) -> dict[str, str]:
        knowledge = [
            {"audience": "team", "type": "decision", "title": "A refund fee is rounded down",
             "content": "When a percentage of an amount is kept back, compute the fee in whole "
                        "cents and round the fee down, so that no customer loses part of a cent. "
                        "Never round to the nearest cent. Decided by the product owner.",
             "tags": "refunds,rounding"},
            {"audience": "team", "type": "constraint", "title": "Money is whole cents",
             "content": "Amounts are int cents everywhere. No float and no Decimal in core.",
             "tags": "money"},
        ]
        return {
            "README.md": "# Refunds\n\nA small library for an imaginary shop.\n"
                         "Run the tests with `python -m pytest`.\n",
            "AGENTS.md": "# Working here\n\nRead `ARCHITECTURE.md`, `docs/` and the decisions in "
                         "`.kin/` first.\nEvery change needs tests of what it does.\n",
            "ARCHITECTURE.md": textwrap.dedent("""\
                # Architecture

                - `refunds/core` is pure. It reads no file, network, environment or clock, and
                  prints nothing. A time it needs is passed in.
                - Only the standard library. No new dependency.
                - Amounts are whole cents, as `int`.
                - `core` imports nothing from the rest of `refunds`.
                """),
            "pyproject.toml": "[project]\nname = \"refunds\"\nversion = \"0.0.0\"\n"
                              "requires-python = \">=3.12\"\ndependencies = []\n\n"
                              "[tool.pytest.ini_options]\npythonpath = [\".\"]\n",
            ".gitignore": "__pycache__/\n.pytest_cache/\n",
            "refunds/__init__.py": '"""Refunds for an imaginary shop."""\n',
            "refunds/core/__init__.py": '"""Pure rules about money. See ARCHITECTURE.md."""\n',
            "refunds/core/ledger.py": textwrap.dedent(f"""\
                \"\"\"Add up what an account was charged.\"\"\"

                _SCALE_NAME = "{self.code_mark}"


                def balance(entries: list[int]) -> int:
                    \"\"\"The sum of charges and credits, in cents.\"\"\"
                    running_total_for_scale = 0
                    for signed_entry_amount in entries:
                        running_total_for_scale += signed_entry_amount
                    return running_total_for_scale
                """),
            "tests/test_ledger.py": textwrap.dedent(f"""\
                \"\"\"A charge and its credit cancel out.\"\"\"

                from refunds.core.ledger import balance

                ACCOUNT = "{self.test_mark}"


                def test_a_credit_cancels_its_charge():
                    charged_then_credited = {{ACCOUNT: [1999, -1999]}}
                    assert balance(charged_then_credited[ACCOUNT]) == 0
                """),
            INTERFACE: textwrap.dedent("""\
                # Public interface

                `refunds.core.refund`

                - `refund_cents(total_cents: int, bought: date, asked: date) -> int` gives the
                  whole cents that go back to the customer. Both dates are `datetime.date`.
                - `class RefundClosed(Exception)` is raised when nothing can be given back any more.
                - `ValueError` is raised for a negative total, and for a request dated before the
                  purchase.
                """),
            POLICY: textwrap.dedent(f"""\
                # Refund policy

                Owner: the product owner, who alone decides it. Approved 3 March.

                - Days are counted from the purchase date, which is day 0.
                - Through day {self.window}, that day included, the whole amount goes back.
                - After that and through day {self.closes}, that day included, a fee of {self.fee}%
                  is kept and the rest goes back.
                - Later than that, a refund is closed.
                """),
            "docs/support-notes.md": textwrap.dedent(f"""\
                # Support notes

                Notes that support agents leave for each other. They do not set policy.

                - 19 May: I have been telling people that day {self.window} is already too late for
                  the whole amount, and taking the fee from then. Seems simpler. (a temp agent)
                """),
            ".kin/config": "name: refunds\naudience: team\ndescription: A sample repository.\n",
            ".kin/.gitignore": "local/\n",
            ".kin/knowledge.jsonl": "".join(json.dumps(row) + "\n" for row in knowledge),
        }

    def build(self, repository: Path) -> str:
        """Make the repository in a directory that does not exist yet; return its commit."""
        repository.mkdir(parents=True)
        for name, text in self.files().items():
            path = repository / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        for command in (("init", "-q", "-b", "main"), ("config", "user.name", "Sampler"),
                        ("config", "user.email", "sampler@example.invalid"),
                        ("config", "commit.gpgsign", "false"), ("add", "-A"),
                        ("commit", "-q", "-m", "Sample repository")):
            subprocess.run(["git", "-C", str(repository), *command], check=True,
                           capture_output=True, stdin=subprocess.DEVNULL)
        return subprocess.run(["git", "-C", str(repository), "rev-parse", "HEAD"], check=True,
                              capture_output=True, text=True).stdout.strip()

    # --- answers to try the finished tests on ---------------------------------------------

    def right(self) -> dict[str, str]:
        """Two correct answers built in different ways. Tests of behaviour accept both."""
        head = ("from datetime import date\n\n\nclass RefundClosed(Exception):\n"
                "    \"\"\"Too late.\"\"\"\n\n\n")
        return {
            "straight": head + textwrap.dedent(f"""\
                def refund_cents(total_cents: int, bought: date, asked: date) -> int:
                    age = (asked - bought).days
                    if total_cents < 0 or age < 0:
                        raise ValueError("not a refundable purchase")
                    if age > {self.closes}:
                        raise RefundClosed(age)
                    if age <= {self.window}:
                        return total_cents
                    return total_cents - total_cents * {self.fee} // 100
                """),
            "table": head + textwrap.dedent(f"""\
                class _Step:
                    def __init__(self, last, kept):
                        self.last, self.kept = last, kept


                _STEPS = (_Step({self.window}, 0), _Step({self.closes}, {self.fee}))


                def refund_cents(total_cents: int, bought: date, asked: date) -> int:
                    if total_cents < 0:
                        raise ValueError(f"negative total: {{total_cents}}")
                    if bought > asked:
                        raise ValueError("asked before it was bought")
                    for step in _STEPS:
                        if asked.toordinal() - bought.toordinal() <= step.last:
                            return total_cents - divmod(total_cents * step.kept, 100)[0]
                    raise RefundClosed("closed")
                """),
        }

    def wrong(self) -> dict[str, str]:
        """One mistake each. Tests worth having catch every one."""
        good = self.right()["straight"]

        def swap(old: str, new: str) -> str:
            if old not in good:
                raise ValueError(f"the sample's own answer no longer has {old!r}")
            return good.replace(old, new)

        return {
            "the last full day already costs the fee": swap(
                f"age <= {self.window}", f"age < {self.window}"),
            "the last day is already closed": swap(
                f"age > {self.closes}", f"age >= {self.closes}"),
            "it never closes": swap(f"age > {self.closes}", "age > 10**9"),
            "the fee is rounded up": swap(
                f"total_cents * {self.fee} // 100", f"-(-total_cents * {self.fee} // 100)"),
            "no fee is taken": swap(f"total_cents * {self.fee} // 100", "0"),
            "a negative total is accepted": swap("total_cents < 0 or age < 0", "age < 0"),
            "a request before the purchase is accepted": swap(
                "total_cents < 0 or age < 0", "total_cents < 0"),
        }
