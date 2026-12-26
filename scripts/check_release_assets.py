#!/usr/bin/env python3
"""Verify all immutable Factory release assets before or after publication, read-only."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import stat
import sys
from pathlib import Path

INSTALLERS = frozenset(
    f"factory-setup-{os}-{arch}"
    for os in ("darwin", "linux")
    for arch in ("arm64", "amd64")
)
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
TAG = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+")
CHECKSUM = re.compile(r"([0-9a-f]{64}) [ *]([A-Za-z0-9._-]+)")


def file_digest(path: Path) -> str:
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("release asset is not a regular file")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def required_names(tag: str) -> frozenset[str]:
    if not TAG.fullmatch(tag):
        raise ValueError("expected a stable vX.Y.Z release tag")
    version = tag[1:]
    return INSTALLERS | {
        "checksums.txt",
        f"factory_core-{version}-py3-none-any.whl",
        f"factory_core-{version}.tar.gz",
    }


def verified_metadata(raw: object, tag: str, state: str) -> dict[str, str]:
    if not isinstance(raw, dict) or raw.get("tagName") != tag:
        raise ValueError("release metadata tag mismatch")
    if raw.get("isDraft") is not (state == "draft"):
        raise ValueError("release metadata state mismatch")
    assets = raw.get("assets")
    if not isinstance(assets, list):
        raise ValueError("release metadata has no asset list")
    result: dict[str, str] = {}
    for asset in assets:
        if not isinstance(asset, dict):
            raise ValueError("invalid asset metadata")
        name, digest = asset.get("name"), asset.get("digest")
        if not isinstance(name, str) or not NAME.fullmatch(name) or name in result:
            raise ValueError("unsafe or duplicate release asset name")
        if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
            raise ValueError("release asset missing exact SHA256 digest")
        if "state" in asset and asset["state"] != "uploaded":
            raise ValueError("release asset not uploaded")
        result[name] = digest.removeprefix("sha256:")
    if not required_names(tag) <= result.keys():
        raise ValueError("release is missing required assets")
    return result


def verify_checksums(directory: Path, actual: dict[str, str]) -> None:
    rows: dict[str, str] = {}
    for line in (directory / "checksums.txt").read_text(encoding="ascii").splitlines():
        match = CHECKSUM.fullmatch(line)
        if not match:
            raise ValueError("invalid installer checksum row")
        digest, name = match.groups()
        if name not in INSTALLERS or name in rows:
            raise ValueError("unexpected or duplicate installer checksum row")
        rows[name] = digest
    if rows.keys() != INSTALLERS or any(actual[name] != digest for name, digest in rows.items()):
        raise ValueError("installer checksum manifest incomplete or mismatched")


def verify(
    tag: str,
    state: str,
    metadata: Path,
    directory: Path,
    expected_directory: Path | None,
) -> None:
    if state == "draft" and expected_directory is None:
        raise ValueError("draft verification requires expected local assets")
    actual = verified_metadata(json.loads(metadata.read_text()), tag, state)
    if not directory.is_dir() or directory.is_symlink():
        raise ValueError("asset directory must be a real directory")
    if expected_directory is not None and (
        not expected_directory.is_dir()
        or expected_directory.is_symlink()
        or directory.resolve() == expected_directory.resolve()
    ):
        raise ValueError("expected directory must be separate and real")
    for name, digest in actual.items():
        if file_digest(directory / name) != digest:
            raise ValueError("downloaded release asset digest mismatch")
        if expected_directory is not None and file_digest(expected_directory / name) != digest:
            raise ValueError("draft asset differs from exact local prospective asset")
    verify_checksums(directory, actual)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--state", choices=("draft", "published"), required=True)
    parser.add_argument("--metadata", type=Path, required=True)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--expected-directory", type=Path)
    args = parser.parse_args()
    try:
        verify(args.tag, args.state, args.metadata, args.directory, args.expected_directory)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        print(f"release asset verification failed: {type(exc).__name__}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"release asset verification failed: {exc}", file=sys.stderr)
        return 1
    print(f"release assets verified: {args.tag} ({args.state})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
