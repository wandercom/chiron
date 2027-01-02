"""Regression for F-chiron-fin-ci-nested-github-1, docs/CI-RECEIPTS.md § What it holds.

Green jobs cannot excuse a change under .github or a rename out of it.
Similar names remain eligible and configured prefixes stay rooted.
"""

import json
import signal
from dataclasses import replace

import pytest

from harness.ci_receipts import Receipts, watch
from tests.test_ci_receipts import CI, HEAD, LINK, SHOP, GitHub, Ledger, changed, job

ACTION = "packages/widget/.github/actions/check/action.yml"
MIXED_ACTION = "packages/widget/.GiThUb/actions/check/action.yml"
OUTSIDE = "packages/widget/actions/check/action.yml"
NOTES = "packages/widget/.github-notes/actions/check/action.yml"
RULES = "lib/.github/rules.yml"
SCOPED = replace(SHOP, protected=(*SHOP.protected, "ci/"), tests=(*SHOP.tests, "checks/"))


def run_once(capsys, *files, repo=SHOP):
    """Run Receipts.look through the one-shot reporter with account separation assumed."""
    ledger = Ledger()
    [waiting] = ledger.waiting
    github = GitHub()
    github.ran(1, CI, job("unit"))  # Drop the fixture's unrelated failing lint job.
    github.files = list(files)
    receipts = Receipts(ledger, {waiting["repo"]: repo}, github, separate=lambda builder: None)

    # Even a single pass installs the watcher's process-wide shutdown handler.
    previous = signal.getsignal(signal.SIGTERM)
    try:
        code = watch(receipts, every=1, once=True)
    finally:
        signal.signal(signal.SIGTERM, previous)
    assert code == 0
    row = json.loads(capsys.readouterr().out)
    assert (row["task"], row["commit"], row["link"]) == (waiting["task"], HEAD, LINK)
    return row, ledger.sent


def assert_held(result, reason, *protected):
    row, sent = result
    assert row.get("held") == "validated", row
    assert row.get("receipt") != "validated"
    assert row["reason"] == reason
    assert isinstance(row["files"], list)
    assert sorted(row["files"]) == sorted(protected)
    assert not sent


@pytest.mark.parametrize(("change", "protected"), [
    pytest.param(changed(ACTION), ACTION, id="modified-nested-action"),
    pytest.param(changed(RULES, "removed"), RULES, id="removed-non-action-one-level-down"),
    pytest.param(changed(OUTSIDE, "renamed", previous_filename=MIXED_ACTION), MIXED_ACTION,
                 id="renamed-out-of-mixed-case-directory"),
    pytest.param(changed(MIXED_ACTION, "renamed", previous_filename=OUTSIDE), MIXED_ACTION,
                 id="renamed-into-mixed-case-directory"),
])
def test_nested_github_holds_validation_and_names_the_protected_path(capsys, change, protected):
    result = run_once(capsys, change)
    assert_held(result, "changes-its-own-checks", protected)


def test_a_rename_reports_both_protected_paths_and_excludes_ordinary_changes(capsys):
    old = ".github/labels.yml"
    new = "packages/widget/tools/.GITHUB/labels.yml"
    rename = changed(new, "renamed", previous_filename=old)
    result = run_once(capsys, changed(NOTES), rename, repo=SCOPED)
    assert_held(result, "changes-its-own-checks", old, new)


@pytest.mark.parametrize(("path", "reason"), [
    ("CI/run.sh", "changes-its-own-checks"),
    ("Checks/run.sh", "changes-existing-tests"),
])
def test_configured_folders_still_protect_only_root_paths(capsys, path, reason):
    result = run_once(capsys, changed(f"packages/widget/{path}"), changed(path), repo=SCOPED)
    assert_held(result, reason, path)


@pytest.mark.parametrize(("change", "repo"), [
    pytest.param(changed(NOTES), SHOP, id="github-notes"),
    pytest.param(changed(OUTSIDE, "renamed", previous_filename="lib/docs.github/check.yml"), SHOP,
                 id="github-suffix-in-previous-name"),
    pytest.param(changed("packages/widget/ci/run.sh"), SCOPED, id="nested-configured-prefix"),
])
def test_unprotected_siblings_still_send_validation(capsys, change, repo):
    row, sent = run_once(capsys, change, repo=repo)
    assert row.get("receipt") == "validated", row
    assert "held" not in row
    [(path, body)] = sent
    assert path == "receipt/validated"
    assert (body["task"], body["commit"], body["link"]) == (row["task"], HEAD, LINK)
