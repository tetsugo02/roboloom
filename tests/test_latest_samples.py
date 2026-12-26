"""Reading a running robot from Python: `on_tick` ends an episode, and
`Session.launch(latest=[...])` with `Session.latest` gives the newest samples."""

from __future__ import annotations

import inspect
import queue
import sys
import threading
import time
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pytest
from conftest import make_fake_session, mock_project

from roboloom import Latest
from roboloom.config import RobotConfig, load_config
from roboloom.core.protocol import Publisher
from roboloom.errors import ConfigError
from roboloom.runtime import latest_samples
from roboloom.runtime.flow import build_flow, write_flow
from roboloom.runtime.session import EpisodeResult, Session, SessionError

MOCK = "examples/mock/config.yaml"


# -- on_tick ends the episode ----------------------------------------------------------


@pytest.mark.parametrize(
    ("answer", "ends"),
    [
        (True, True),
        (np.True_, True),  # a comparison of joint values
        (None, False),
        (False, False),
        (np.False_, False),
        (1, False),  # a callback that returns a count, not a decision
        ("x", False),
    ],
)
def test_on_tick_ends_the_episode_with_true_only(tmp_path, answer, ends):
    session = make_fake_session(tmp_path)
    stopped = EpisodeResult("pick", False, 5)
    for name in ("wait_ready", "start", "discard"):
        setattr(session, name, Mock())
    session._check_running = Mock(return_value={"follower": {}})
    session.stop = Mock(return_value=stopped)
    session.save = Mock(return_value=EpisodeResult("pick", True, 5, 0))
    on_tick, keep = Mock(return_value=answer), Mock(return_value=True)
    result = session.record(
        "pick",
        30.0 if ends else 0.05,
        on_tick=on_tick,
        tick_s=0.01,
        keep=keep,
        label=lambda ep: "success" if ep is stopped else None,
    )
    assert on_tick.call_count == 1 if ends else on_tick.call_count > 1
    on_tick.assert_called_with({"follower": {}})
    # the same way as when the time is up: kept, labelled and saved
    keep.assert_called_once_with(stopped)
    session.save.assert_called_once_with(label="success", note=None)
    session.discard.assert_not_called()
    assert result.saved


# -- the flow --------------------------------------------------------------------------


def test_the_flow_changes_only_when_streams_are_asked_for(tmp_path):
    cfg = load_config(MOCK)
    before = build_flow(cfg)
    assert build_flow(cfg, latest=()) == before
    assert write_flow(cfg, tmp_path / "a").read_text() == (
        write_flow(cfg, tmp_path / "b", latest=()).read_text()
    )
    flow = build_flow(cfg, latest=["follower", "camera"])
    *others, added = flow["nodes"]
    assert (
        others == before["nodes"]
    )  # nobody waits for its status, nothing else reads it
    assert added["id"] == "latest" and added["outputs"] == []
    assert added["args"].split()[-2:] == ["latest", cfg.path]
    newest = {"queue_size": 1, "queue_policy": "drop_oldest"}
    assert added["inputs"] == {
        "session": "session/control",
        "follower": {"source": "follower/state", **newest},
        "camera": {"source": "camera/sample", **newest},
    }


def test_the_names_are_recorded_streams():
    cfg = load_config(MOCK)
    checked = latest_samples.check_names(cfg, ["camera", "follower", "camera"])
    assert checked == ("camera", "follower")
    assert latest_samples.check_names(cfg, None) == ()
    with pytest.raises(ConfigError, match=r"latest: unknown .*camrea.*camera"):
        latest_samples.check_names(cfg, ["camrea"])
    with pytest.raises(ConfigError, match="latest: .*list of names"):
        latest_samples.check_names(cfg, "camera")


def _with_a_node_named_latest(tmp_path: Path) -> RobotConfig:
    project = mock_project(tmp_path / ".roboloom")
    config = project / "config.yaml"
    config.write_text(config.read_text().replace("  camera: ", "  latest: "))
    recorder = project / "nodes" / "recorder.yaml"
    recorder.write_text(recorder.read_text().replace("  camera:", "  latest:"))
    return load_config(config, mock=True)


def test_a_node_already_named_latest_is_refused_only_with_the_argument(
    tmp_path, monkeypatch
):
    import dora

    from roboloom.runtime import node as runtime

    cfg = _with_a_node_named_latest(tmp_path)
    assert "latest" in cfg.sensors
    assert "latest" in {n["id"] for n in build_flow(cfg)["nodes"]}
    monkeypatch.setattr("roboloom.runtime.session.check_video_encoding", Mock())
    monkeypatch.setattr("roboloom.runtime.session._dora", Mock(return_value="no dora"))
    with pytest.raises(ConfigError, match="a node named 'latest'"):
        Session.launch(cfg, latest=["follower"])
    # its own process still runs the sensor
    seen = []
    monkeypatch.setattr(runtime, "config_from_env", lambda path, env: cfg)
    monkeypatch.setattr(dora, "Node", lambda: "the-node")
    monkeypatch.setattr(
        runtime, "_source", lambda node, source, cfg, role: seen.append(source.name)
    )
    monkeypatch.setattr(sys, "argv", ["node.py", "latest", cfg.path])
    monkeypatch.delenv("ROBOLOOM_LATEST", raising=False)
    runtime.main()
    assert seen == ["latest"]
    monkeypatch.setattr(latest_samples, "run", lambda node, cfg: seen.append(node))
    monkeypatch.setenv("ROBOLOOM_LATEST", "somewhere")
    runtime.main()
    assert seen == ["latest", "the-node"]


def test_launch_refuses_a_wrong_name_before_anything_starts(tmp_path, monkeypatch):
    monkeypatch.setattr("roboloom.runtime.session._dora", Mock(return_value="no dora"))
    project = mock_project(tmp_path / ".roboloom")
    with pytest.raises(ConfigError, match="latest: unknown"):
        Session.launch(project / "config.yaml", mock=True, latest=["folower"])
    assert not list(project.glob("*.fifo")) and not (project / "logs").exists()


def test_latest_is_the_last_argument_of_launch():
    assert list(inspect.signature(Session.launch).parameters)[-1] == "latest"


# -- the node and the call -------------------------------------------------------------


class _Node:
    """A dora node fed by the test."""

    def __init__(self) -> None:
        self.events: queue.Queue = queue.Queue()

    def next(self, timeout=None):
        try:
            return self.events.get(timeout=timeout)
        except queue.Empty:
            return None

    def drain(self):
        return []

    def give(self, source: str, msg) -> None:
        self.events.put({"type": "INPUT", "id": source, "value": msg.encode()})


@pytest.fixture
def running(tmp_path, monkeypatch):
    """A fake session next to a running `latest` node: (session, node, its thread)."""
    session = make_fake_session(tmp_path, load_config(MOCK))
    session._workdir.name = str(tmp_path)
    session._latest_names = ("follower", "camera")
    monkeypatch.setenv(
        "ROBOLOOM_LATEST", str(latest_samples.socket_path(session._workdir.name))
    )
    node = _Node()
    thread = threading.Thread(
        target=latest_samples.run, args=(node, session.cfg), daemon=True
    )
    yield session, node, thread
    if thread.is_alive():
        node.give("session", Publisher("session").make("control", {"command": "quit"}))
        thread.join(5)
    assert not thread.is_alive()


def _until(read, condition):
    end = time.monotonic() + 5
    while not condition(value := read()):
        assert time.monotonic() < end, value
        time.sleep(0.01)
    return value


def test_latest_gives_the_newest_sample_with_the_datasets_names(running):
    session, node, thread = running
    assert session.latest("follower") is None  # the node is not up yet
    thread.start()
    camera, follower = Publisher("camera"), Publisher("follower")
    size = session.cfg.sensors["camera"].shape
    for value in (10, 20):
        image = np.full(size, value, np.uint8)
        node.give("camera", camera.make("image", {"image": image}, 1000 + value))
    seen = _until(
        lambda: session.latest("camera"),
        lambda x: x is not None and x.capture_ns == 1020,
    )
    assert isinstance(seen, Latest)
    assert set(seen.values) == {"observation.images.camera"}
    shown = seen.values["observation.images.camera"]
    assert shown.dtype == np.uint8 and shown.shape == size and (shown == 20).all()
    assert session.latest("follower") is None  # nothing sent yet

    began = time.monotonic_ns()
    payload = {"positions": list(range(17)), "mode": "ACTIVE"}
    node.give("follower", follower.make("follower_state", payload, began))
    seen = _until(lambda: session.latest("follower"), lambda x: x is not None)
    state = seen.values["observation.state"]
    assert state.dtype == np.float32 and state.tolist() == list(range(17))
    assert seen.payload == payload
    assert 0 <= seen.age_ms <= (time.monotonic_ns() - began) / 1e6


def test_latest_reads_only_what_was_asked_for(running):
    session, _, _ = running
    with pytest.raises(ConfigError, match=r"latest=\['follower', 'camera', 'leader'\]"):
        session.latest("leader")
    plain = make_fake_session(session.log_dir)
    with pytest.raises(ConfigError, match=r"latest=\['camera'\]"):
        plain.latest("camera")


def test_latest_says_when_the_dataflow_has_ended(running):
    session, node, thread = running
    thread.start()
    node.give("session", Publisher("session").make("control", {"command": "quit"}))
    thread.join(5)
    session.process.poll.return_value = session.process.returncode = 0
    with pytest.raises(SessionError, match="dataflow exited"):
        session.latest("camera")


def test_a_reader_that_goes_away_does_not_stop_the_node(running):
    import socket

    session, node, thread = running
    thread.start()
    path = latest_samples.socket_path(session._workdir.name)
    _until(path.exists, bool)
    image = np.zeros(session.cfg.sensors["camera"].shape, np.uint8)
    node.give("camera", Publisher("camera").make("image", {"image": image}, 5))
    _until(lambda: session.latest("camera"), lambda x: x is not None)
    for request in (b"camera\n", b""):  # leaves before the answer, or asks nothing
        with socket.socket(socket.AF_UNIX) as gone:
            gone.connect(str(path))
            gone.sendall(request)
    assert session.latest("camera").capture_ns == 5


def test_many_threads_may_read_at_once(running):
    session, node, thread = running
    thread.start()
    image = np.zeros(session.cfg.sensors["camera"].shape, np.uint8)
    node.give("camera", Publisher("camera").make("image", {"image": image}, 5))
    _until(lambda: session.latest("camera"), lambda x: x is not None)
    failed = []

    def read():
        try:
            for _ in range(10):
                assert session.latest("camera").capture_ns == 5
        except Exception as exc:  # noqa: BLE001 - raised below, in the test's thread
            failed.append(exc)

    readers = [threading.Thread(target=read) for _ in range(24)]
    for reader in readers:
        reader.start()
    for reader in readers:
        reader.join(30)
    assert not failed, failed[0]


def test_a_temporary_directory_too_long_for_a_socket_is_refused():
    with pytest.raises(ConfigError, match="TMPDIR"):
        latest_samples.socket_path("/tmp/" + "x" * 120)


@pytest.mark.e2e
def test_a_script_ends_an_episode_by_what_it_sees(tmp_path):
    project = mock_project(tmp_path / ".roboloom")
    path = project / "config.yaml"
    seen, judged = [], []

    with Session.launch(path, latest=["follower", "camera", "leader"]) as s:
        assert "latest" not in s.status()
        s.wait_ready(30)

        def enough(status: dict) -> bool:
            now = s.latest("follower")
            if now is not None:
                seen.append(now)
            return len(seen) >= 4

        def verdict(stopped: EpisodeResult) -> str:
            judged.append(s.latest("camera"))  # the recording has stopped
            return "success"

        began = time.monotonic()
        result = s.record("reach", 30.0, on_tick=enough, label=verdict)
        assert time.monotonic() - began < 20
        (saved,) = s.wait_saves()
        camera = s.cfg.sensors["camera"]
        joints = len(s.cfg.followers["follower"].joint_names)
        with pytest.raises(ConfigError, match="latest="):
            s.latest("controller")
    assert result.pending and saved.saved and saved.label == "success"
    assert all(x.values["observation.state"].shape == (joints,) for x in seen)
    times = [x.capture_ns for x in seen]
    assert times == sorted(set(times)) and all(x.age_ms > 0 for x in seen)
    (image,) = judged
    assert image.values["observation.images.camera"].shape == camera.shape
    assert not (project / "config.fifo").exists()
    with pytest.raises(SessionError, match="dataflow exited"):
        s.latest("follower")
