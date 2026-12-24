"""Inert native event observation: no process, terminal IO, or actual socket."""
import importlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

SESSION = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
OTHER = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


@pytest.mark.parametrize("event", ["SessionStart", "Stop"])
@pytest.mark.parametrize("collision", [False, True])
def test_marker_publication_is_complete_and_no_overwrite(tmp_path, monkeypatch, event, collision):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "harness"))
    driver = importlib.import_module("persistent_lane")
    native = importlib.import_module("native_session")
    marker = tmp_path / "validator-session-id"
    (tmp_path / "validator-process.json").write_text(json.dumps({
        "schema": "factory-worker-process/1", "slot": "validator", "status": "running",
        "worker": {"pid": 9001}, "wrapper": {"pid": os.getpid()},
    }))
    terminal = SimpleNamespace(
        process=SimpleNamespace(pid=9001, poll=lambda: 0, wait=lambda: 0),
        drain=lambda _remember: None,
    )

    class InertSocket:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def bind(self, _address):
            pass

        def listen(self, _limit):
            pass

    monkeypatch.setattr(driver.socket, "socket", lambda *_args: InertSocket())
    monkeypatch.setattr(driver.dash_status, "host_event", lambda *_args: None)
    monkeypatch.setattr(native, "Journal", lambda *_args: SimpleNamespace(
        read=lambda: [{"event": event, "session_id": SESSION}],
    ))
    observed = []
    collisions = []
    real_open, real_link, real_replace = os.open, os.link, os.replace

    def is_marker(path):
        return isinstance(path, (str, os.PathLike)) and Path(path) == marker

    def competing_writer():
        if collision and not collisions:
            fd = real_open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as stream:
                stream.write(OTHER + "\n")
            collisions.append(True)

    def open_observed(path, flags, *args, **kwargs):
        publishing = is_marker(path) and flags & os.O_CREAT
        if publishing:
            competing_writer()
        fd = real_open(path, flags, *args, **kwargs)
        if publishing:
            observed.append(marker.read_bytes())
        return fd

    def link_observed(source, dest, *args, **kwargs):
        if is_marker(dest):
            competing_writer()
        result = real_link(source, dest, *args, **kwargs)
        if is_marker(dest):
            observed.append(marker.read_bytes())
        return result

    def replace_observed(source, dest, *args, **kwargs):
        if is_marker(dest):
            competing_writer()
        result = real_replace(source, dest, *args, **kwargs)
        if is_marker(dest):
            observed.append(marker.read_bytes())
        return result

    monkeypatch.setattr(os, "open", open_observed)
    monkeypatch.setattr(os, "link", link_observed)
    monkeypatch.setattr(os, "replace", replace_observed)

    def run():
        return driver.run_terminal(
            terminal, root=tmp_path, slot="validator", agent="claude", prompt="fixture",
            session_file=marker, session_id=SESSION, journal=tmp_path / "events",
            journal_offset=0, launcher={}, note=lambda _line: None,
        )

    if collision:
        with pytest.raises((OSError, ValueError)):
            run()
        assert collisions
        assert marker.read_text() == OTHER + "\n"
    else:
        assert run() == 0
        assert observed
        assert all(value == (SESSION + "\n").encode() for value in observed)
        assert marker.read_text() == SESSION + "\n"
        assert marker.stat().st_mode & 0o777 == 0o600
