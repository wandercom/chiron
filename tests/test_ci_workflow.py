from __future__ import annotations

from pathlib import Path

WORKFLOW = Path(__file__).parents[1] / ".github" / "workflows" / "ci.yml"
MAKEFILE = Path(__file__).parents[1] / "Makefile"


def test_factory_ci_checkouts_fetch_acceptance_tags() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    factory_checkouts = text.split("      - name: Check out Factory\n")[1:]

    assert len(factory_checkouts) == 3
    for job in ("verify", "isolation", "owner-http"):
        section = text.split(f"\n  {job}:\n", 1)[1]
        # Stop only at the next two-space job declaration, not a job step.
        job_lines = section.splitlines()
        end = next(
            (index for index, line in enumerate(job_lines)
             if line.startswith("  ") and not line.startswith("   ")),
            len(job_lines),
        )
        assert job_lines[:end].count("      - name: Check out Factory") == 1
        if job == "owner-http":
            checkout = "\n".join(job_lines[:end]).split(
                "      - name: Check out Factory\n", 1
            )[1].split("\n      - name:", 1)[0]
            assert "          persist-credentials: false\n" in checkout
    for remainder in factory_checkouts:
        checkout = remainder.split("\n      - name:", 1)[0]
        assert "          fetch-depth: 0\n" in checkout
        assert "          fetch-tags: true\n" in checkout


def test_both_ci_platforms_run_every_tessera_gated_test_file() -> None:
    workflow = WORKFLOW.read_text(encoding="utf-8")
    assert workflow.count("        run: make test-tessera\n") == 2

    makefile = MAKEFILE.read_text(encoding="utf-8")
    target = makefile.split("test-tessera:", 1)[1].split("\nlint:", 1)[0]
    assert {
        "tests/test_tessera_cli_integration.py",
        "tests/test_repair_ceremony.py",
        "tests/test_trust_root.py",
    } <= set(target.split())
