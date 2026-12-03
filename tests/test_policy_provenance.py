"""Metadata describes the loaded policy and stays small enough for node status."""

import json
import os
from pathlib import Path
from unittest.mock import Mock

import pytest
from test_policy_observation import Recorder, _controller

from roboloom import policy
from roboloom.policy import provenance


def test_configured_policy_records_file_and_directory_metadata(tmp_path, monkeypatch):
    _, controller = _controller(tmp_path / "project")
    assert "policy" not in controller.status()
    cwd = tmp_path / "work"
    cwd.mkdir()
    robot = tmp_path / "robot"
    robot.mkdir()
    monkeypatch.chdir(cwd)
    (cwd / "weights").write_bytes(b"1234")
    (robot / "weights").write_bytes(b"preferred only as a fallback")
    os.utime(cwd / "weights", (100, 100))
    checkpoint = robot / "checkpoints"
    checkpoint.mkdir()
    (checkpoint / "nested").mkdir()
    files = [checkpoint / "a", checkpoint / "nested" / "b"]
    for seconds, path in enumerate(files, start=200):
        path.write_bytes(b"abc")
        os.utime(path, (seconds, seconds))
    (checkpoint / "loop").symlink_to(checkpoint, target_is_directory=True)

    metadata = {
        "file": "weights",
        "dirs": ["checkpoints", "missing"],
        "created": "generated",
    }
    not_json = Path("custom-object")
    controller.cfg.update(
        factory="demo:configured",
        kwargs={"nested": metadata, "object": not_json},
        __robot_dir__=str(robot),
    )
    loaded = Recorder()

    def factory(reference, kwargs, *, search):
        assert reference == "demo:configured" and search == [str(robot)]
        assert kwargs["object"] is not_json
        kwargs["nested"]["file"] = "mutated by factory"
        (cwd / "generated").write_bytes(b"generated during load")
        os.utime(cwd / "generated", (300, 300))
        return loaded

    monkeypatch.setattr(policy, "load_policy", factory)
    controller.load()

    result = controller.status()["policy"]
    assert result["factory"] == "demo:configured" and result["backend"] == "local"
    assert result["source"] == {"factory": "config", "kwargs": "config"}
    assert result["kwargs"] == {
        "nested": {
            "file": "weights",
            "dirs": ["checkpoints", "missing"],
            "created": "generated",
        },
        "object": repr(not_json),
    }
    assert result["files"] == [
        {
            "key": "/nested/file",
            "path": "weights",
            "resolved": str(cwd / "weights"),
            "base": "cwd",
            "size": 4,
            "mtime": "1970-01-01T00:01:40+00:00",
        },
        {
            "key": "/nested/dirs/0",
            "path": "checkpoints",
            "resolved": str(checkpoint),
            "base": "robot",
            "size": 6,
            "mtime": "1970-01-01T00:03:21+00:00",
        },
        {
            "key": "/nested/created",
            "path": "generated",
            "resolved": str(cwd / "generated"),
            "base": "cwd",
            "size": 21,
            "mtime": "1970-01-01T00:05:00+00:00",
        },
    ]
    assert json.loads(json.dumps(result, allow_nan=False)) == result


def test_policy_metadata_reports_truncation(tmp_path, monkeypatch):
    checkpoint = tmp_path / "checkpoint"
    checkpoint.mkdir()
    for index in range(3):
        (checkpoint / str(index)).write_bytes(b"123")
    monkeypatch.setattr(provenance, "MAX_DIR_ENTRIES", 2)
    monkeypatch.setattr(provenance, "MAX_FILES", 1)
    data = provenance.local_policy(
        "demo:load",
        provenance.snapshot_arguments(
            {
                "checkpoint": str(checkpoint),
                "another": str(checkpoint),
                "text": "x" * 4096,
            }
        ),
        {},
        str(tmp_path),
    )
    (entry,) = data["files"]
    assert entry["base"] == "absolute" and entry["size"] == 6
    assert entry["truncated"] is True and data["truncated"] is True
    assert len(data["kwargs"]["text"]) == provenance.MAX_TEXT


@pytest.mark.parametrize("description", ["valid", "raises", "non-dict"])
def test_overridden_policy_describes_itself_once_after_bind(
    tmp_path, monkeypatch, description
):
    _, controller = _controller(tmp_path)
    calls = []

    class Described(Recorder):
        def bind(self, spec):
            calls.append("bind")

        def describe(self):
            calls.append("describe")
            if description == "raises":
                raise ValueError("training run missing")
            if description == "non-dict":
                return None
            return {"step": 1000, "run": Path("run-id")}

    loaded = Described()
    factory = Mock(return_value=loaded)
    monkeypatch.setattr(policy, "load_policy", factory)
    controller.load("demo:overridden", {"seed": 42})
    assert factory.call_args.args == ("demo:overridden", {"seed": 42})
    result = controller.status()["policy"]
    assert controller.status()["policy"] == result and calls == ["bind", "describe"]
    assert controller.status()["state"] == "ready"
    assert result["factory"] == "demo:overridden"
    assert result["kwargs"] == {"seed": 42}
    assert result["source"] == {"factory": "override", "kwargs": "override"}
    if description == "valid":
        assert result["describe"] == {"step": 1000, "run": repr(Path("run-id"))}
    elif description == "raises":
        assert result["describe_error"] == "ValueError: training run missing"
    else:
        assert result["describe_error"] == "TypeError: describe() must return a dict"
