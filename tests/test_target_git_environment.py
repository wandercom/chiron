"""Regression for F-chiron-fin-target-git-environment-1.

Git can follow a foreign repository or index even with an explicit -C. Observe the
arguments and environment sent to each public runner. Canned local Git replies let
both operations finish even on a host where the inherited selectors would win.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from factory_core.manifest import digest_obj
from factory_core.target import TargetManifest, load_target_manifest
from factory_runtime.target_state import (
    TargetResolutionError,
    TargetResolver,
    normalize_repository_url,
    verify_target_state,
)
from tests.conftest import SYNTHETIC_TARGET

COMMIT = "a" * 40
TREE = "b" * 40
SELECTORS = {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE"}
RESTRICTIONS = {
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_COUNT": "1",
    "GIT_CONFIG_KEY_0": "commit.gpgsign",
    "GIT_CONFIG_VALUE_0": "false",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_ASKPASS": os.devnull,
    "SSH_ASKPASS": os.devnull,
}


@pytest.fixture
def caller(tmp_path: Path) -> Iterator[dict[str, str]]:
    foreign = tmp_path / "foreign"
    common = foreign / "objects.git"
    git_dir = common / "worktrees" / "other"
    git_dir.mkdir(parents=True)
    (foreign / "other").mkdir()
    (git_dir / "index").touch()
    values = {
        **RESTRICTIONS,
        "GIT_DIR": str(git_dir),
        "GIT_WORK_TREE": str(foreign / "other"),
        "GIT_COMMON_DIR": str(common),
        "GIT_INDEX_FILE": str(git_dir / "index"),
        "PATH": str(tmp_path / "bin"),
        "GIT_CONFIG_GLOBAL": str(foreign / "gitconfig"),
    }
    previous = {key: os.environ.get(key) for key in values}
    try:
        os.environ.update(values)
        yield values
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


@pytest.fixture
def manifest(tmp_path: Path) -> TargetManifest:
    # Qualify the branch before loading so its digest covers the exact request.
    path = tmp_path / "target.toml"
    path.write_bytes(
        SYNTHETIC_TARGET.read_bytes().replace(b'ref = "main"', b'ref = "refs/heads/main"')
    )
    return load_target_manifest(path)


class LocalGit:
    def __init__(self, root: Path, manifest: TargetManifest, caller: dict[str, str]) -> None:
        self.caller = caller
        self.source = root / "local-source"
        self.run_dir = root / "run-1"
        self.store = self.run_dir / "target" / "objects.git"
        self.checkout = self.run_dir / "target" / "source"
        self.origin = str(manifest.repo["url"])
        self.ref = str(manifest.repo["ref"])
        self.head = COMMIT
        self.status = ""
        self.calls: list[tuple[tuple[str, ...], dict[str, str]]] = []

    def __call__(
        self, command: Sequence[str], *, env: Mapping[str, str], **_: Any
    ) -> subprocess.CompletedProcess[str]:
        # Also catch temporary removal from the parent followed by restoration.
        self.assert_caller_unchanged()
        argv = tuple(command)
        keys = SELECTORS | RESTRICTIONS.keys() | {"PATH"}
        self.calls.append((argv, {k: env[k] for k in keys if k in env}))
        output = self._reply(argv)
        return subprocess.CompletedProcess(command, 0, f"{output}\n" if output else "", "")

    def _reply(self, command: tuple[str, ...]) -> str:
        if "init" in command:
            assert command[-2:] == ("--bare", str(self.store))
            self.store.mkdir()
            return ""
        if "-C" in command:
            repo = Path(command[command.index("-C") + 1])
            if "status" in command or "HEAD^{commit}" in command:
                assert repo == self.checkout
                return self.status if "status" in command else self.head
            assert repo == self.source
            return {
                "origin": self.origin,
                self.ref: COMMIT,
                self.ref + "^{commit}": COMMIT,
            }[command[-1]]

        assert command[command.index("--git-dir") + 1] == str(self.store)
        if "fetch" in command:
            assert {self.source.as_uri(), f"file://{self.source}"}.intersection(command)
            return ""
        if "worktree" in command:
            assert command[-4:] == ("add", "--detach", str(self.checkout), COMMIT)
            self.checkout.mkdir()
            return ""
        assert "rev-parse" in command
        return {COMMIT + "^{commit}": COMMIT, COMMIT + "^{tree}": TREE}[command[-1]]

    def assert_caller_unchanged(self) -> None:
        assert {k: os.environ.get(k) for k in self.caller} == self.caller

    def assert_isolated(self) -> None:
        self.assert_caller_unchanged()
        assert any("--git-dir" in cmd for cmd, _ in self.calls)
        assert any(cmd[-2:] == ("rev-parse", "HEAD^{commit}") for cmd, _ in self.calls)
        status = ("status", "--porcelain", "--untracked-files=all")
        assert any(cmd[-3:] == status for cmd, _ in self.calls)
        for command, child in self.calls:
            assert "credential.helper=" in command
            leaked = SELECTORS.intersection(child)
            assert not leaked, f"{' '.join(command)} inherited {sorted(leaked)}"
            assert child == {"PATH": self.caller["PATH"], **RESTRICTIONS}, command


@pytest.fixture
def git(tmp_path: Path, manifest: TargetManifest, caller: dict[str, str]) -> LocalGit:
    return LocalGit(tmp_path, manifest, caller)


def _resolve(manifest: TargetManifest, git: LocalGit) -> dict[str, Any]:
    (git.source / ".git").mkdir(parents=True)
    request = {
        "schema_version": "factory-target-resolution-request/1",
        "request_id": "local-resolution",
        "run_id": "run-1",
        "repository_id": "fixture",
        "generation": 1,
        "target_manifest_digest": manifest.source_digest,
        "normalized_url": normalize_repository_url(str(manifest.repo["url"])),
        "requested_ref": manifest.repo["ref"],
        "subpath": "",
        "allowed_contact_operations": ["git-local-object-read"],
        "lane_execution": False,
        "nonce": "local-resolution-nonce",
        "created_at": 100,
        "expires_at": 200,
    }
    resolver = TargetResolver(
        git.run_dir,
        "run-1",
        repository_id="fixture",
        generation=1,
        clock=lambda: 150,
        runner=git,
    )
    return resolver.resolve(manifest=manifest, request=request, object_source=git.source)


def test_resolution_ignores_foreign_git_selectors(manifest: TargetManifest, git: LocalGit) -> None:
    """A leak on even the initial source lookup can resolve a different commit."""
    state = _resolve(manifest, git)

    assert state["resolved_commit"] == COMMIT
    assert state["resolved_tree"] == TREE
    assert state["source_root"] == str(git.checkout)
    assert state["object_store"] == str(git.store)
    assert any("remote" in cmd for cmd, _ in git.calls)
    assert any("fetch" in cmd for cmd, _ in git.calls)
    assert any("worktree" in cmd for cmd, _ in git.calls)
    git.assert_isolated()


@pytest.fixture
def receipt(tmp_path: Path, manifest: TargetManifest, caller: dict[str, str]) -> dict[str, Any]:
    # Use a separate runner so resolution can never satisfy the verification assertions.
    return _resolve(manifest, LocalGit(tmp_path, manifest, caller))


def test_revalidation_ignores_foreign_git_selectors(receipt: dict[str, Any], git: LocalGit) -> None:
    """A foreign HEAD or index must not decide whether a retained checkout is clean."""
    verify_target_state(receipt, expected_digest=digest_obj(receipt), runner=git)
    git.assert_isolated()


@pytest.mark.parametrize(
    ("head", "status"), [("c" * 40, ""), (COMMIT, "?? extra.txt")], ids=["moved-head", "dirty"]
)
def test_revalidation_rejects_checkout_divergence(
    receipt: dict[str, Any], git: LocalGit, head: str, status: str
) -> None:
    """Ignoring inherited selectors must not suppress real HEAD or status mismatches."""
    git.head = head
    git.status = status
    with pytest.raises(TargetResolutionError) as raised:
        verify_target_state(receipt, expected_digest=digest_obj(receipt), runner=git)
    assert raised.value.code == "target-state-diverged"
    changed = "status" if status else "HEAD^{commit}"
    assert any(changed in cmd for cmd, _ in git.calls)
    git.assert_caller_unchanged()
