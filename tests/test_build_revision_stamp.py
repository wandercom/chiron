"""A packaged Factory identifies its revision from the packager's stamp, not from Git."""

import os
import shutil
import subprocess

import pytest

from factory_runtime import host_git, version

REVISION = "0123456789abcdef0123456789abcdef01234567"


@pytest.fixture
def stamp(tmp_path, monkeypatch):
    package = tmp_path / "factory_runtime"
    package.mkdir()
    monkeypatch.setattr(version, "__file__", str(package / "version.py"))
    return package / "BUILD_REVISION"


@pytest.mark.parametrize("revision", [REVISION, REVISION + "89abcdef" * 3])
def test_a_stamped_build_reports_its_revision_without_running_git(stamp, monkeypatch, revision):
    def no_git(*arguments, **options):
        raise AssertionError("a stamped build must not ask Git for its identity")

    monkeypatch.setattr(host_git, "run_host_git", no_git)
    stamp.write_text(revision + "\n")
    identity = version.build_identity()
    assert (identity["revision"], identity["dirty"]) == (revision, False)
    assert revision in version.format_version()
    assert "dirty" not in version.format_version()


@pytest.mark.parametrize("content", [
    b"", b"\n", REVISION[:7].encode() + b"\n", REVISION.upper().encode() + b"\n", b"v0.8.30\n",
    REVISION.encode() + b"\n\n", REVISION.encode() + b"\ndirty\n", b" " + REVISION.encode() + b"\n",
    b"\xff",
])
def test_a_stamp_that_is_not_one_full_revision_is_refused_by_name(stamp, content):
    stamp.write_bytes(content)
    with pytest.raises(ValueError, match="BUILD_REVISION must hold one full lowercase Git"):
        version.build_identity()


def test_without_a_stamp_a_package_reports_unknown(stamp):
    identity = version.build_identity()
    assert (identity["revision"], identity["dirty"]) == (None, None)


def test_a_checkout_reports_live_git_identity_even_with_an_invalid_stamp(stamp, tmp_path):
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)
    subprocess.run(
        [
            "git", "-C", str(tmp_path), "-c", "user.name=Fixture", "-c",
            "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false",
            "-c", "core.hooksPath=/dev/null",
            "commit", "--allow-empty", "--quiet", "-m", "Fixture",
        ],
        check=True,
    )
    revision = subprocess.check_output(
        ["git", "-C", str(tmp_path), "rev-parse", "HEAD"], text=True,
    ).strip()
    (tmp_path / "pyproject.toml").touch()
    stamp.write_bytes(b"\xff")

    identity = version.build_identity()

    assert (identity["revision"], identity["dirty"]) == (revision, True)


def test_a_checkout_that_another_account_owns_still_names_its_revision(
        stamp, tmp_path, monkeypatch):
    """Factory is often installed by root for accounts that can't change it. Git refuses to read a
    repository of another owner, and the build was then on record without its commit."""
    commit = ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
              "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null",
              "commit", "--allow-empty", "--quiet", "-m", "Fixture"]
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), *commit], check=True)
    revision = subprocess.check_output(
        ["git", "-C", str(tmp_path), "rev-parse", "HEAD"], text=True).strip()
    (tmp_path / "pyproject.toml").touch()
    # Git's own switch for its tests, set where the closed environment can't drop it.
    folder = tmp_path / "bin"
    folder.mkdir()
    (folder / "git").write_text(
        f"#!/bin/sh\nGIT_TEST_ASSUME_DIFFERENT_OWNER=1 exec '{shutil.which('git')}' \"$@\"\n")
    (folder / "git").chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    with pytest.raises(host_git.HostGitError, match="dubious ownership"):
        host_git.run_host_git(tmp_path, ["rev-parse", "HEAD"])

    identity = version.build_identity()

    assert (identity["revision"], identity["dirty"]) == (revision, True)
