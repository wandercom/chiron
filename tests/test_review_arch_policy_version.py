"""Review accepts only v1 authority even when standalone scanning understands v2."""

import hashlib
import json
import os
import random
import subprocess

import pytest

from factory_runtime.cli import main


def digest(data):
    return hashlib.sha256(data).hexdigest()


def authority(root, seed, version):
    repo = root / "store"
    repo.mkdir()
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(root),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_DATE": "2001-01-01T00:00:00Z",
        "GIT_COMMITTER_DATE": "2001-01-01T00:00:00Z",
    }

    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "user.name=sky", "-c", "user.email=sky@sky.invalid", *args],
            cwd=repo, env=env, text=True, timeout=5,
        ).strip()

    rng = random.Random(seed)
    rule = {
        "id": "cloud" if seed == 0 else f"cloud-{seed}",
        "kind": "forbidden-dependency",
        "from": ["src/"],
        "to": ["rain/", "snow/"],
    }
    if seed:
        rng.shuffle(rule["to"])
    arch = {"schema": f"factory-arch-policy/{version}", "revision": "r1", "rules": [rule]}
    if version == 2:
        arch["functional_core"] = {"rule_id": rule["id"], "shell": ["wind/"]}
    anchor = json.dumps(arch, indent=rng.randrange(1, 5)).encode()
    (repo / "rule.json").write_bytes(anchor)
    git("init", "-q")
    git("add", "rule.json")
    git("commit", "-qm", "cloud")
    tip = git("rev-parse", "HEAD")
    blob = git("rev-parse", "HEAD:rule.json")
    owner = {
        "schema": "factory-owner-refactor/1",
        "repo": "sky",
        "revision": "r1",
        "effective_merge_base": tip,
        "owners": [],
        "refactors": [],
        "architecture": arch,
    }
    external = json.dumps(owner, sort_keys=True).encode()
    (root / "owner.json").write_bytes(external)
    common = ["--repo", str(repo), "--base", tip, "--head", tip]
    review = [
        "review-scan", *common, "--repo-id", "sky", "--expect-merge-base", tip,
        "--path", "rule.json", "--anchor-path", "rule.json", "--anchor-blob", blob,
        "--anchor-sha256", digest(anchor), "--policy", str(root / "owner.json"),
        "--policy-sha256", digest(external),
    ]
    return review, common, anchor, blob, external


def scan(root, capfd, args):
    before = set(root.rglob("*"))
    code = main(args)
    out, err = capfd.readouterr()
    assert set(root.rglob("*")) == before
    return code, out, err


def check_packet(packet, mode, anchor, blob, owner):
    assert packet["schema"] == "factory-review-scan/1"
    assert packet["mode"] == mode
    if mode == "portfolio":
        assert packet["candidates"] == []
    source = {
        "status": "present", "blob": blob, "bytes": len(anchor),
        "mode": "100644", "sha256": "sha256:" + digest(anchor),
    }
    rows = [{"path": "rule.json", "base": source, "head": source}]
    inventory = packet["inventory"]
    assert inventory["requested"] == rows
    assert inventory["sources"]["items"] == rows
    assert inventory["sources"]["count"] == 1
    assert inventory["changed"]["total"] == 0
    assert inventory["changed"]["paths"]["items"] == []
    policy = packet["policy"]
    assert policy["sha256"] == "sha256:" + digest(owner)
    assert policy["anchor"]["sha256"] == source["sha256"]
    arch = json.loads(anchor)
    canonical = json.dumps(arch, sort_keys=True, separators=(",", ":")).encode()
    assert policy["projection_sha256"] == "sha256:" + digest(canonical)
    assert [row["rule_id"] for row in policy["rules"]] == [arch["rules"][0]["id"]]
    lens = packet["lenses"]["architecture"]
    assert lens["findings"] == lens["history"] == []
    coverage = lens["coverage"]
    assert coverage["selected_paths"] == 1
    assert coverage["changed_paths"] == 0
    for side in ("base", "head"):
        assert coverage[side]["unsupported-language"] == 1
        assert sum(coverage[side].values()) == 1


@pytest.mark.parametrize("seed", range(10))
@pytest.mark.parametrize("mode", ["pr", "portfolio"])
@pytest.mark.parametrize("version", [1, 2])
def test_embedded_review_authority(tmp_path, capfd, seed, mode, version):
    review, _, anchor, blob, owner = authority(tmp_path, seed, version)
    args = [*review, "--mode", mode]
    first = scan(tmp_path, capfd, args)
    assert scan(tmp_path, capfd, args) == first
    code, out, err = first
    if version == 2:
        assert code == 2
        assert out == ""
        assert err == "factory review-scan refused (policy-invalid)\n"
    else:
        assert code == 0, err
        assert err == ""
        check_packet(json.loads(out), mode, anchor, blob, owner)


def test_standalone_v2_projection(tmp_path, capfd):
    _, common, anchor, _, _ = authority(tmp_path, 0, 2)
    policy = tmp_path / "architecture.json"
    policy.write_bytes(anchor)
    args = ["arch-scan", *common, "--policy", str(policy), "--policy-sha256", digest(anchor)]
    code, out, err = scan(tmp_path, capfd, args)
    assert code == 0, err
    report = json.loads(out)
    for side in ("base", "head"):
        core = report["snapshots"][side]["functional_core"]
        assert core["rule_id"] == "cloud"
        assert core["files"] == []
        assert core["policy"] == {"sha256": digest(anchor), "revision": "r1"}
