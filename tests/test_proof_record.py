"""Proof tied to one commit, and an outside arbiter that finishes a run or leaves it open."""
from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from harness import lane_watchdog, proof_record, run_lifecycle, run_record

HARNESS = Path(__file__).resolve().parents[1] / "harness"
URL = "https://github.com/example/shop/pull/17"
KEPT = (
    "repository: example/shop\n"
    'keep: cp -R "$PROOF_DIR" "$KEEP_IN"\n'
    "kept-at: https://proof.example.test/{run}/{commit}\n"
    "readers: engineering, support\n"
)
SHOOT = "picture: cart:: printf pixels > \"$PROOF_FILE.png\"\n"


def git(repo: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=t@example.test",
         *arguments], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    repo = tmp_path / "shop"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "cart.html").write_text("<p>one</p>\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "base")
    return repo


def prove(shop: Path, conf: str, **env: str) -> tuple[subprocess.CompletedProcess[str], Path]:
    home = shop / ".factory"
    (home / "runs" / "r1").mkdir(parents=True, exist_ok=True)
    (home / "target.conf").write_text(conf)
    clean = {key: value for key, value in os.environ.items()
             if key not in ("HARNESS_RUN_ROOT", "FACTORY_HARNESS_ROOT", "FACTORY_PROOF_MAKER")}
    done = subprocess.run(
        ["bash", str(HARNESS / "proof.sh"), "r1"], cwd=shop, text=True, capture_output=True,
        env={**clean, "HARNESS_DIR": str(home), "FACTORY_PYTHON": sys.executable,
             "KEEP_IN": str(shop.parent / "kept"), **env})
    return done, home / "runs" / "r1" / "proof"


# --- capture, record and keep ----------------------------------------------------


def test_record_names_the_commit_each_file_and_where_it_is_kept(shop: Path) -> None:
    conf = (
        "provision: touch up\nteardown: rm up\n" + KEPT + SHOOT
        + "probe: tests:: echo 3 passed\n"
        + "video: turn:: printf frames > \"$PROOF_FILE.webm\"\n"
        + "link: sandbox:: https://sandbox.example.test/17\n"
    ).replace("keep: cp", "keep: test -f up && cp")
    done, proof = prove(shop, conf, FACTORY_PROOF_MAKER="validator")
    assert done.returncode == 0, done.stdout + done.stderr
    record = json.loads((proof / "proof.json").read_text())
    head = git(shop, "rev-parse", "HEAD")
    assert (record["schema"], record["repository"], record["commit"]) == (
        "thesmos-proof/1", "example/shop", head)
    assert record["kept_at"] == f"https://proof.example.test/r1/{head}"
    assert record["readers"] == ["engineering", "support"] and record["data"] == "made-up"
    assert (record["worked_by"], record["made_by"]) == ("r1/coder", "r1/validator")
    assert {item["kind"]: item for item in record["items"]} == {
        "output": {"kind": "output", "shows": "tests", "file": "tests.out",
                   "command": "echo 3 passed", "exit": 0,
                   "sha256": hashlib.sha256(b"3 passed\n").hexdigest()},
        "picture": {"kind": "picture", "shows": "cart", "file": "cart.png",
                    "sha256": hashlib.sha256(b"pixels").hexdigest()},
        "video": {"kind": "video", "shows": "turn", "file": "turn.webm",
                  "sha256": hashlib.sha256(b"frames").hexdigest()},
        "link": {"kind": "link", "shows": "sandbox", "url": "https://sandbox.example.test/17"},
    }
    # What was kept is complete, and it was kept while the environment was still up.
    assert (shop.parent / "kept" / "proof.json").read_bytes() == (
        proof / "proof.json").read_bytes()
    assert not (shop / "up").exists()


def test_a_maker_nobody_named_reads_as_the_author(shop: Path) -> None:
    done, proof = prove(shop, "provision: true\n" + KEPT + SHOOT)
    assert done.returncode == 0, done.stderr
    record = json.loads((proof / "proof.json").read_text())
    assert record["made_by"] == record["worked_by"]


def test_a_failed_check_is_recorded_as_failed(shop: Path) -> None:
    done, proof = prove(shop, "provision: true\nprobe: tests:: echo broke; exit 4\n" + KEPT)
    assert done.returncode == 1
    item, = json.loads((proof / "proof.json").read_text())["items"]
    assert (item["command"], item["exit"]) == ("echo broke; exit 4", 4)


@pytest.mark.parametrize(("line", "why"), [
    ("keep: false", "keep failed"),
    ("probe: edit:: echo changed >> cart.html", "no longer at"),
    ("probe: move:: git -c user.name=T -c user.email=t@example.test commit -q "
     "--allow-empty -m later", "no longer at"),
], ids=["not-kept", "edited", "moved"])
def test_no_record_without_kept_proof_of_this_commit(shop: Path, line: str, why: str) -> None:
    conf = "provision: true\n" + KEPT + SHOOT
    first, proof = prove(shop, conf)
    assert first.returncode == 0 and (proof / "proof.json").is_file()
    if line.startswith("keep:"):
        conf = "\n".join(line if row.startswith("keep:") else row for row in conf.splitlines())
    else:
        conf += line
    done, proof = prove(shop, conf + "\n", KEEP_IN=str(shop.parent / "again"))
    assert done.returncode == 1 and why in done.stderr
    assert not (proof / "proof.json").exists()  # the earlier attempt's record is gone too


def test_uncommitted_files_prove_nothing(shop: Path) -> None:
    (shop / "new.html").write_text("not in the commit\n")
    done, proof = prove(shop, "provision: true\n" + KEPT + SHOOT)
    assert done.returncode == 1 and "new.html" in done.stderr
    assert not (proof / "proof.json").exists()


def test_an_old_picture_never_stands_for_a_new_one(shop: Path) -> None:
    assert prove(shop, "provision: true\n" + KEPT + SHOOT)[0].returncode == 0
    done, proof = prove(shop, "provision: true\n" + KEPT + "picture: cart:: true\n",
                        KEEP_IN=str(shop.parent / "again"))
    assert done.returncode == 1 and "picture cart left 0 files" in done.stderr
    assert not (proof / "cart.png").exists()


@pytest.mark.parametrize("conf", [
    SHOOT, "repository: example/shop\n" + SHOOT, KEPT + SHOOT + SHOOT,
    KEPT + "picture: ../cart:: true\n", KEPT + "data: customer\n",
], ids=["no-place", "half", "same-name", "outside", "unknown-data"])
def test_a_half_declared_record_stops_before_anything_runs(shop: Path, conf: str) -> None:
    done, _ = prove(shop, "provision: touch provisioned\n" + conf)
    assert done.returncode == 64
    assert not (shop / "provisioned").exists()


# --- ask -------------------------------------------------------------------------


def arbiter(folder: Path, body: str) -> Path:
    """A stand-in for an arbiter: it answers the way ``thesmos done`` does."""
    path = folder / "arbiter"
    path.write_text(
        "#!/usr/bin/env python3\nimport json, os, pathlib, subprocess, sys, time\n"
        "given = dict(zip(sys.argv[1::2], sys.argv[2::2]))\n"
        "answer = {'verdict': 'done', 'message': 'Done.', 'head': given['--head'],\n"
        "          'repository': given['--repository'], 'laws': []}\n"
        + body + "\nprint(json.dumps(answer))\n")
    path.chmod(0o700)
    return path


def tracked(shop: Path, tmp_path: Path) -> tuple[Path, dict, dict]:
    """A run whose candidate commit exists only in another clone, as an author's does."""
    root = run_record.create(tmp_path / "runs", "r1", shop, b"add a second item")
    lane = tmp_path / "lane"
    git(tmp_path, "clone", "-q", str(shop), str(lane))
    (lane / "cart.html").write_text("<p>two</p>\n")
    git(lane, "commit", "-qam", "change")
    run_lifecycle.track(root, URL, git(lane, "rev-parse", "HEAD"), repository=lane)
    doc = run_record.load(root.parent, root.name)[1]
    return root, doc, run_record.read_json(root / run_lifecycle.TRACK)


def test_only_done_for_this_very_work_counts(shop, tmp_path, monkeypatch) -> None:
    said = tmp_path / "said"
    path = arbiter(tmp_path, f"exec(pathlib.Path({str(said)!r}).read_text())")
    monkeypatch.setenv("FACTORY_PROOF_ARBITER", f"{path} --company 'the company'")
    monkeypatch.setattr(proof_record, "ARBITER_TIMEOUT_S", 2)
    root, doc, pr = tracked(shop, tmp_path)
    (root / "proof").mkdir()

    said.write_text(
        "assert given['--company'] == 'the company' and given['--proof']\n"
        "names = subprocess.run(['git', '-C', given['--repo'], 'diff-tree', '-r', '--name-only',"
        " given['--base'], given['--head']], check=True, capture_output=True, text=True).stdout\n"
        "assert names.split() == ['cart.html'], names\n")
    ruled = proof_record.ruling(root, doc, pr)
    assert ruled is not None and ruled["done"], ruled
    for other in ("answer['verdict'] = 'unfinished'", "answer['verdict'] = 'no-law'",
                  "answer['head'] = 'b' * 40", "answer['repository'] = 'example/other'",
                  "del answer['message']", "answer = ['done']", "sys.exit(2)", "time.sleep(9)",
                  "print('not json')"):
        said.write_text(other)
        ruled = proof_record.ruling(root, doc, pr)
        assert ruled is not None and not ruled["done"], other
    path.unlink()
    ruled = proof_record.ruling(root, doc, pr)
    assert ruled is not None and not ruled["done"]


def test_the_authors_git_settings_never_reach_the_arbiter(shop, tmp_path, monkeypatch) -> None:
    planted = tmp_path / "planted"
    path = arbiter(tmp_path, "subprocess.run(['git', '-C', given['--repo'], 'diff', "
                             "given['--base'], given['--head']], check=True, "
                             "capture_output=True)")
    monkeypatch.setenv("FACTORY_PROOF_ARBITER", str(path))
    root, doc, pr = tracked(shop, tmp_path)
    git(tmp_path / "lane", "config", "diff.external", f"touch {planted}; true")
    ruled = proof_record.ruling(root, doc, pr)
    assert ruled is not None and ruled["done"], ruled
    assert not planted.exists()


def test_the_arbiter_is_pinned_and_lives_outside_the_work(shop, tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("FACTORY_PROOF_ARBITER", str(arbiter(shop, "")))
    with pytest.raises(ValueError, match="outside the target"):
        run_record.create(tmp_path / "runs", "inside", shop, b"task")
    monkeypatch.setenv("FACTORY_PROOF_ARBITER", "no-such-arbiter")
    with pytest.raises(ValueError, match="names no command"):
        run_record.create(tmp_path / "runs", "missing", shop, b"task")
    assert not (tmp_path / "runs" / "inside").exists()
    monkeypatch.setenv("FACTORY_PROOF_ARBITER", str(arbiter(tmp_path, "")))
    root = run_record.create(tmp_path / "runs", "kept", shop, b"task")
    monkeypatch.delenv("FACTORY_PROOF_ARBITER")
    assert run_record.load(root.parent, "kept")[1]["proof_arbiter"] == [
        str(tmp_path / "arbiter")]


def test_passing_checks_do_not_finish_a_run_without_proof(shop, tmp_path, monkeypatch) -> None:
    if not shutil.which("tmux"):
        pytest.skip("tmux unavailable")
    monkeypatch.setenv("TMUX_TMPDIR", "/tmp")
    # The stand-in rules as the real one does: no record, no picture, not done.
    monkeypatch.setenv("FACTORY_PROOF_ARBITER", str(arbiter(tmp_path, (
        "if not os.path.exists(os.path.join(given.get('--proof', ''), 'proof.json')):\n"
        "    answer.update(verdict='unfinished', message='picture: none is attached.')"))))
    root, doc, pr = tracked(shop, tmp_path)
    fake = tmp_path / "fake"
    fake.mkdir()
    view = json.dumps({"headRefOid": pr["head"], "isDraft": False, "mergeStateStatus": "CLEAN",
                       "state": "OPEN"})
    checks = json.dumps([{"name": "verify", "workflow": "CI", "state": "SUCCESS"}])
    polls = tmp_path / "polls"
    (fake / "gh").write_text(
        f'#!/bin/sh\nif [ "$2" = view ]; then echo {shlex.quote(view)}; '
        f"else echo asked >> {shlex.quote(str(polls))}; echo {shlex.quote(checks)}; fi\n")
    (fake / "gh").chmod(0o700)
    monkeypatch.setenv("PATH", f"{fake}{os.pathsep}{os.environ['PATH']}")

    def tmux(*arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([*run_record.tmux_command(doc), *arguments], text=True,
                              capture_output=True, timeout=6)

    def wait_until(predicate):
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if found := predicate():
                return found
            time.sleep(0.05)
        pytest.fail("timed out waiting for the watcher")

    try:
        tmux("new-session", "-d", "-s", root.name, "-n", "validator",
             "exec sleep 120").check_returncode()
        pid = int(tmux("list-panes", "-t", root.name, "-F", "#{pane_pid}").stdout)
        table = wait_until(lambda: lane_watchdog.process_snapshot())
        (root / "validator-process.json").write_text(json.dumps({
            "schema": "factory-worker-process/1", "slot": "validator",
            "worker": {"pid": pid, "started": table[pid]["started"]}}))
        watcher = threading.Thread(target=run_lifecycle.watch, args=(root,), daemon=True,
                                   kwargs={"interval": 0.05, "ci_interval": 0.05})
        watcher.start()
        wait_until(lambda: polls.is_file() and len(polls.read_text().split()) >= 4)
        assert not (root / run_lifecycle.TERMINAL).exists()
        assert tmux("has-session", "-t", f"={root.name}").returncode == 0
        told = [json.loads(row)["text"]
                for row in (root / "validator" / "inbox.jsonl").read_text().splitlines()]
        assert len(told) == 1  # asked at every poll, said once
        assert "picture: none is attached." in told[0] and "proof.sh" in told[0]

        (root / "proof").mkdir()
        (root / "proof" / "proof.json").write_text("{}")

        def stopped():
            if (root / run_lifecycle.TERMINAL).exists():
                record = json.loads((root / run_lifecycle.TERMINAL).read_text())
                return record if record["teardown"] == "stopped" else None
            return None

        ended = wait_until(stopped)
        assert ended["outcome"] == "ci-green"
        assert ended["evidence"]["proof"]["verdict"] == "done"
        watcher.join(timeout=5)
    finally:
        tmux("kill-session", "-t", f"={root.name}")
