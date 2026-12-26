"""`roboloom check-policy`: a policy and its hooks on a recorded episode, through the real
policy controller, without dora or a device."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq
import pytest
import yaml
from conftest import add_tests_pythonpath, dual_mock, mock_project
from test_policy_remote import _serve

from roboloom.cli import main
from roboloom.config import load_config, load_experiment
from roboloom.core.protocol import Envelope
from roboloom.core.source import Source
from roboloom.errors import ConfigError
from roboloom.hooks import Hook, Requirements
from roboloom.policy.offline import OPEN_LOOP, _Episode, check_policy
from roboloom.recording import EpisodeRecorder
from roboloom.robots.base import Follower
from roboloom.runtime.session import Session
from roboloom.sensors.vision.base import ImageSensor

ROWS = 12
CAMERA = "observation.images.camera"
GRIP, YAW = "follower.r_arm_grip", "follower.torso_yaw"
STALE = range(5, 9)  # rows of episode 1 without a fresh image


# -- what the checks load by reference ("test_policy_offline:echo") -------------------


class Policy:
    """Returns `value(observation)` for every step of a chunk; keeps what it was given."""

    def __init__(self, value, horizon=1, **options):
        self.value, self.horizon, self.wanted = value, horizon, options
        self.seen: list[dict] = []
        self.resets = 0
        self.closed = False
        self.cwd = os.getcwd()

    def options(self):
        return self.wanted

    def reset(self):
        self.resets += 1

    def infer(self, observation):
        self.seen.append(observation)
        step = np.asarray(self.value(observation), dtype=float)
        return np.repeat(step[None, :], self.horizon, axis=0)

    def close(self):
        self.closed = True


MADE: list[Policy] = []  # the last policy a factory here returned


def _made(policy: Policy) -> Policy:
    MADE[:] = [policy]
    return policy


def state(horizon=1, wait_s=0.0, **options) -> Policy:
    def value(observation):
        time.sleep(wait_s)
        return observation["observation.state"]

    return _made(Policy(value, horizon, **options))


def echo() -> Policy:
    """The action executed before the frame."""
    return _made(Policy(lambda o: o["history"]["action"][-1], observation_history=2))


def far() -> Policy:
    return _made(Policy(lambda o: o["observation.state"] + 1000))


def left_alone() -> Policy:
    """NaN for a joint it does not drive."""

    def value(observation):
        out = np.asarray(observation["observation.state"], dtype=float)
        out[0] = np.nan
        return out

    return _made(Policy(value, hold=[YAW]))


def breaks(after: int) -> Policy:
    def value(observation):
        if len(MADE[0].seen) > after:
            raise ValueError("out of range")
        return observation["observation.state"]

    return _made(Policy(value))


def with_a_hook() -> Policy:
    """Brings its own hook (`Policy.hooks()`)."""
    policy = state()
    policy.hooks = lambda: [gate()]
    return policy


class Gate(Hook):
    """Closes the gripper from row 3 on; the state of joint 0 says which row it is."""

    def __init__(self, on_error=None):
        self.on_error = on_error
        self.calls: list[tuple] = []
        self.events: list = []
        self.closed = False

    def requirements(self):
        return Requirements(
            observe=("observation.state", CAMERA),
            writes=(GRIP,),
            sources=("policy", "teleop"),
            on_error=self.on_error,
            budget_ms=5000,
        )

    def step(self, action, ctx):
        row = round((ctx.observation["observation.state"][0] - 2000) / 10)
        image = float(ctx.observation[CAMERA].mean())
        self.calls.append((row, ctx.held.copy(), ctx.previous.copy(), image))
        if self.on_error and row == 3:
            raise RuntimeError("gate broke")
        if row < 3:
            return None
        action[ctx.index(GRIP)] = 1500
        return action

    def on_event(self, event):
        self.events.append(event)

    def close(self):
        self.closed = True


GATES: list[Gate] = []


def gate(on_error=None) -> Gate:
    GATES[:] = [Gate(on_error)]
    return GATES[0]


# -- a small recording ----------------------------------------------------------------


def _states(rows=ROWS) -> np.ndarray:
    return 2000.0 + 10 * np.arange(rows)[:, None] + np.arange(17)[None, :]


def _actions(rows=ROWS) -> np.ndarray:
    return _states(rows) + 4


def _project(root: Path, fps: int = 15) -> Path:
    """A mock Rakuda2 with a small camera."""
    project = mock_project(root / ".roboloom")
    camera = project / "nodes" / "camera.yaml"
    node = yaml.safe_load(camera.read_text())
    camera.write_text(yaml.safe_dump({**node, "width": 64, "height": 48}))
    config = project / "config.yaml"
    config.write_text(
        config.read_text().replace("dataset_fps: 15", f"dataset_fps: {fps}")
    )
    return project / "config.yaml"


def _record(
    config: Path, output: Path, fresh=(range(ROWS),), age_ms=30.0, options=None
) -> Path:
    """One episode per entry of `fresh` (its rows with a new image), as the recorder of a
    session writes them. Row k has the state, the action and the grey level of its own;
    the second follower's are 1000 higher, and each episode is 10 brighter."""
    cfg = load_config(config, options=options)
    cfg.output = str(output)
    recorder = EpisodeRecorder(cfg, background_save=False)
    period = recorder.period_ns
    t0 = 1_000_000_000

    def send(stream, kind, payload, capture, ready):
        recorder.ingest(
            stream,
            Envelope(
                kind, stream, "boot", 0, int(capture), int(ready), payload,
                t_receive_ns=int(ready),
            ),
        )  # fmt: skip

    for episode, images in enumerate(fresh):
        start = t0 + episode * 100_000_000_000
        recorder.preroll.clear()
        for k in range(ROWS):
            t = start + k * period
            ready, capture = t - 1e6, t - age_ms * 1e6
            pose = _states()[k].tolist()
            for name, source in cfg.inputs.items():
                leader = {"positions": pose, "unit": source.unit}
                send(name, "joint_intent", leader, capture, ready)
            for i, (name, follower) in enumerate(cfg.followers.items()):
                at = [x + 1000 * i for x in pose]
                effort = {follower.effort_signal[0]: [float(k)] * 17}
                held = {"positions": at, "target": at, **effort}
                send(name, "follower_state", held, capture, ready)
            if k in images:
                grey = np.full((48, 64, 3), 20 * k + 10 * episode, np.uint8)
                send("camera", "image", {"image": grey}, capture, ready)
            if k == 0:
                recorder.start(f"task {episode}", start)
            sent = int(t + 2e6)
            for i, name in enumerate(cfg.followers):
                send(
                    f"action_{name}", "action",
                    {"valid": True, "t_sent_ns": sent, "command_seq": k,
                     "positions": (_actions()[k] + 1000 * i).tolist(),
                     "intervention": k >= 8},
                    sent, sent,
                )  # fmt: skip
        recorder.stop(start + ROWS * period)
        assert recorder.save() == ROWS
    recorder.close()
    return output


@pytest.fixture(scope="module")
def recorded(tmp_path_factory) -> Path:
    """Episode 0 is whole; in episode 1 the camera stops for a while and in episode 2 it
    starts late."""
    root = tmp_path_factory.mktemp("recorded")
    fresh = (range(ROWS), [k for k in range(ROWS) if k not in STALE], range(2, ROWS))
    return _record(_project(root), root / "data", fresh)


@pytest.fixture
def project(tmp_path, monkeypatch) -> Path:
    """The project the checks run in; nothing may start a session or open a device."""

    def refuse(*args, **kwargs):
        raise AssertionError("a check must not launch a session or open a device")

    monkeypatch.setattr(Session, "launch", refuse)
    for cls in (Source, ImageSensor, *_subclasses(Source)):
        monkeypatch.setattr(cls, "open", refuse)
    for cls in (Follower, *_subclasses(Follower)):
        monkeypatch.setattr(cls, "open_bus", refuse)
        monkeypatch.setattr(cls, "open_device", refuse)
    config = _project(tmp_path)
    monkeypatch.chdir(tmp_path)
    return config


def _subclasses(cls) -> list[type]:
    return [s for c in cls.__subclasses__() for s in (c, *_subclasses(c))]


def _cfg(config: Path, options=("policy",), **policy):
    node = config.parent / "nodes" / "policy.yaml"
    settings = yaml.safe_load(node.read_text()) | {"action_horizon": 1} | policy
    node.write_text(yaml.safe_dump(settings))
    return load_config(config, options=options, mock=True)


def _column(result, key) -> np.ndarray:
    return np.array([row[key] for row in result.rows], dtype=float)


HOOK = {
    "factory": "test_policy_offline:gate",
    "writes": [GRIP],
    "sources": ["policy"],
    "name": "release_gate",
}


# -- the observation and what is compared ----------------------------------------------


def test_hold_returns_the_recorded_state_of_every_row(project, recorded):
    result = check_policy(_cfg(project), recorded, 0)  # the template's policy: hold
    assert result.error == "" and result.names[0] == YAW
    assert [row["row"] for row in result.rows] == list(range(ROWS))
    assert np.allclose(_column(result, "t_s"), np.arange(ROWS) / 15)
    assert np.allclose(_column(result, "policy"), _states())
    assert np.allclose(_column(result, "recorded"), _actions())
    # 8 commands per action (interpolation_multiplier: auto): the last one arrives
    assert np.allclose(_column(result, "command"), _states())
    assert all(row["infer_ms"] >= 0 and not row["changed"] for row in result.rows)
    assert all(row["intervention"] is None for row in result.rows)


def test_the_policy_gets_the_recorded_observation(project, recorded):
    result = check_policy(_cfg(project), recorded, 0, "test_policy_offline:state")
    policy = MADE[0]
    assert len(policy.seen) == len(result.rows) == ROWS and policy.resets == 1
    for k, seen in enumerate(policy.seen):
        assert set(seen) == {"observation.state", "observation.effort", CAMERA, "task"}
        assert seen["task"] == "task 0"
        image = seen[CAMERA]
        assert image.shape == (48, 64, 3) and image.dtype == np.uint8
        assert abs(image.mean() - 20 * k) < 4  # decoded from the video
        assert seen["observation.state"].dtype == np.float32
        assert np.allclose(seen["observation.effort"], k)
    assert policy.closed


def test_the_history_has_the_recorded_actions(project, recorded):
    result = check_policy(_cfg(project), recorded, 0, "test_policy_offline:echo")
    # before the first row nothing was recorded: where the follower stood
    expected = np.concatenate([_states()[:1], _actions()[:-1]])
    assert np.allclose(_column(result, "policy"), expected)
    history = MADE[0].seen[-1]["history"]["observation.state"]
    assert np.allclose(history, _states()[-2:])


def test_the_replay_of_the_same_episode_has_no_error(project, recorded):
    result = check_policy(
        _cfg(project),
        recorded,
        0,
        "roboloom.policy.replay:load",
        {"path": str(recorded), "horizon": 4},
    )
    assert np.allclose(_column(result, "policy"), _actions())
    assert np.allclose(_column(result, "command"), _actions())


def test_chunks_follow_the_action_horizon(project, recorded):
    result = check_policy(
        _cfg(project, action_horizon=5),
        recorded,
        0,
        "test_policy_offline:state",
        {"horizon": 8},
    )
    asked = [row["row"] for row in result.rows if row["infer_ms"] is not None]
    assert asked == [0, 5, 10]
    assert [row["chunk"] for row in result.rows] == [1] * 5 + [2] * 5 + [3] * 2


def test_a_policy_slower_than_the_recording(project, recorded):
    cfg = _cfg(project, rate_hz=5)
    result = check_policy(cfg, recorded, 0, "test_policy_offline:echo")
    assert [row["row"] for row in result.rows] == [0, 3, 6, 9]
    expected = [_states()[0], *(_actions()[k - 1] for k in (3, 6, 9))]
    assert np.allclose(_column(result, "policy"), expected)


def test_a_policy_faster_than_the_recording(project, recorded):
    cfg = _cfg(project, rate_hz=30)
    result = check_policy(cfg, recorded, 0, "test_policy_offline:echo")
    assert [row["row"] for row in result.rows] == [k for k in range(ROWS) for _ in "ab"]
    # within a row its action has been sent already
    expected = [_states()[0], *np.repeat(_actions(), 2, axis=0)[:-1]]
    assert np.allclose(_column(result, "policy"), expected)


def test_the_command_is_cut_by_max_speed(project, recorded):
    cfg = _cfg(project, max_speed={"follower": 150})  # 10 counts per action
    result = check_policy(cfg, recorded, 0, "test_policy_offline:far")
    assert np.allclose(_column(result, "policy"), _states() + 1000)
    held = np.concatenate([_states()[:1], _actions()[:-1]])
    assert np.allclose(_column(result, "command"), held + 10)


def test_two_followers_and_an_observed_input(tmp_path):
    config = dual_mock(tmp_path)
    dataset = _record(config, tmp_path / "data")
    both = {"follower": 3000, "left": 3000}
    policy = {
        "type": "policy",
        "followers": list(both),
        "factory": "test_policy_offline:state",
        "observe": ["leader", "camera"],
        "rate_hz": 10,
        "max_speed": both,
        "command_deadline_ms": 300,
        "hold": ["left.torso_yaw"],
    }
    (config.parent / "nodes" / "policy.yaml").write_text(yaml.safe_dump(policy))
    settings = yaml.safe_load(config.read_text())
    settings["controllers"] = {"policy": "nodes/policy.yaml"}
    config.write_text(yaml.safe_dump(settings))
    result = check_policy(load_config(config, mock=True), dataset, 0)
    states = np.hstack([_states(), _states() + 1000])
    actions = np.hstack([_actions(), _actions() + 1000])
    assert np.allclose(_column(result, "policy"), states)
    assert np.allclose(_column(result, "recorded"), actions)
    states[1:, 17] = actions[:-1, 17]  # the held joint: what the follower held
    assert np.allclose(_column(result, "command"), states)
    assert np.allclose([seen["observation.leader"] for seen in MADE[0].seen], _states())


# -- hold and hooks ---------------------------------------------------------------------


def test_hold_and_a_hook_change_only_their_columns(project, recorded, caplog):
    cfg = _cfg(project, hooks=[HOOK])
    result = check_policy(cfg, recorded, 0, "test_policy_offline:left_alone")
    grip = result.names.index(GRIP)
    policy, filtered = _column(result, "policy"), _column(result, "filtered")
    held = np.concatenate([_states()[:1], _actions()[:-1]])
    assert np.isnan(policy[:, 0]).all() and result.hold == (YAW,)
    assert np.allclose(filtered[:, 0], held[:, 0])
    assert np.allclose(filtered[:3, grip], _states()[:3, grip])
    assert (filtered[3:, grip] == 1500).all()
    others = [i for i in range(17) if i not in (0, grip)]
    assert np.allclose(filtered[:, others], policy[:, others])
    assert [row["changed"] for row in result.rows] == [False] * 3 + [True] * 9
    (stats,) = result.hooks
    assert (stats["name"], stats["changed"], stats["errors"]) == ("release_gate", 9, 0)

    hook = GATES[0]
    assert [call[0] for call in hook.calls] == list(range(ROWS))
    for k, at_held, previous, image in hook.calls:
        assert np.allclose(at_held, held[k]) and np.allclose(previous, held[k])
        assert abs(image - 20 * k) < 4
    assert [e.kind for e in hook.events] == ["episode_started", "episode_ended"]
    assert hook.events[-1].reason == "stopped" and hook.closed
    assert "release_gate (test_policy_offline:gate)" in caplog.text
    text = result.describe()
    assert "changed 9 of 12 actions (rows 3-11)" in text and OPEN_LOOP in text


def test_reading_the_video_is_not_counted_as_the_hooks_time(
    project, recorded, monkeypatch
):
    """Also in the rows whose action comes from the queue, which `infer` never sees."""
    inside, decoded = [], []
    step, item = Gate.step, _Episode._item

    def timed(self, action, ctx):
        inside.append(True)
        try:
            return step(self, action, ctx)
        finally:
            inside.clear()

    def decode(self, row):
        decoded.append((row, bool(inside)))
        return item(self, row)

    monkeypatch.setattr(Gate, "step", timed)
    monkeypatch.setattr(_Episode, "_item", decode)
    cfg = _cfg(project, action_horizon=4, hooks=[HOOK])
    check_policy(cfg, recorded, 0, "test_policy_offline:state", {"horizon": 4})
    assert [call[0] for call in GATES[0].calls] == list(range(ROWS))
    assert decoded == [(row, False) for row in range(ROWS)]  # once each, outside


def test_a_hook_of_the_policy_is_named_too(project, recorded, caplog):
    hooks = [{"from": "policy", "writes": [GRIP], "sources": ["policy"]}]
    cfg = _cfg(project, hooks=hooks)
    result = check_policy(cfg, recorded, 0, "test_policy_offline:with_a_hook")
    assert result.hooks[0]["changed"] == 9
    assert caplog.text.count("hooks run as on the robot") == 1
    assert "Gate:0" in caplog.text


class Alarm(Gate):
    """Tells and asks in every step from row 3 on."""

    def step(self, action, ctx):
        row = round((ctx.observation["observation.state"][0] - 2000) / 10)
        if row >= 3:
            ctx.notify("it slips", "warn")
            ctx.request("stop", f"seen in row {row}")
            ctx.request("teleop")

    def on_event(self, event):
        if event.kind == "episode_ended":
            self.link.notify(f"ended: {event.reason}")


def alarm() -> Alarm:
    return Alarm()


def test_what_a_hook_says_and_asks_for_is_kept_and_nothing_happens(project, recorded):
    entry = {**HOOK, "factory": "test_policy_offline:alarm", "requests": ["stop"]}
    cfg = _cfg(project, hooks=[entry])
    result = check_policy(cfg, recorded, 0, "test_policy_offline:state")
    assert result.error == "" and len(result.rows) == ROWS  # to the end, by the policy
    first = {"row": 3, "hook": "release_gate"}
    assert result.requests == [
        {**first, "command": "notify", "text": "it slips", "level": "warn",
         "allowed": True},
        {**first, "command": "stop", "text": "seen in row 3", "level": "info",
         "allowed": True},
        {**first, "command": "teleop", "text": "", "level": "info", "allowed": False},
        {**first, "row": ROWS - 1, "command": "notify", "text": "ended: stopped",
         "level": "info", "allowed": True},
    ]  # fmt: skip
    text = result.describe()
    assert "what the hooks said and asked for (nothing was done):" in text
    assert "  row 3, release_gate: [warn] it slips\n" in text
    assert "  row 3, release_gate: asks for stop (seen in row 3)\n" in text
    assert "asks for teleop; requests: in the YAML does not allow it" in text
    result.requests *= 5
    assert "  ... and 8 more" in result.describe()
    result.requests = []
    assert "nothing was done" not in result.describe()


def test_a_policy_with_teleop_on_an_episode_with_an_intervention(tmp_path):
    config = _project(tmp_path)
    options = ["policy", "policy_teleop"]
    dataset = _record(config, tmp_path / "data", options=options)
    cfg = _cfg(config, options, hooks=[{**HOOK, "sources": ["policy", "teleop"]}])
    result = check_policy(cfg, dataset, 0, "test_policy_offline:state")
    assert [row["intervention"] for row in result.rows] == [False] * 8 + [True] * 4
    assert result.hooks[0]["changed"] == 9 and result.error == ""


def test_hooks_are_not_given_a_dataset_to_write_next_to(project, recorded):
    cfg = _cfg(project, hooks=[HOOK])
    check_policy(cfg, recorded, 0, "test_policy_offline:state")
    started = GATES[0].events[0]
    assert (started.task, started.episode_index) == ("task 0", 0)
    assert started.dataset_root == MADE[0].cwd
    assert started.dataset_root not in (str(recorded), cfg.output)
    assert not Path(started.dataset_root).exists()  # gone with the check


def test_a_hook_that_fails_the_episode_ends_the_check(project, recorded):
    cfg = _cfg(project, hooks=[{**HOOK, "kwargs": {"on_error": "fail"}}])
    result = check_policy(cfg, recorded, 0, "test_policy_offline:state")
    assert result.error == "row 3: hook release_gate: gate broke"
    assert len(result.rows) == 3 and result.hooks[0]["errors"] == 1
    assert GATES[0].closed


# -- time ---------------------------------------------------------------------------------


@pytest.mark.parametrize("wait_s", [0.0, 0.1])  # a slow policy: the same result
def test_missing_images_make_the_observation_stale(project, recorded, wait_s):
    cfg = _cfg(project)
    result = check_policy(
        cfg, recorded, 1, "test_policy_offline:state", {"wait_s": wait_s}
    )
    # 30 ms old at row 4, then 97, 163 and 230 ms: past max_age_ms (200) in row 7
    raw = [row["row"] for row in result.rows]
    assert raw == [0, 1, 2, 3, 4, 5, 6, 9, 10, 11]
    grey = [seen[CAMERA].mean() for seen in MADE[0].seen]  # rows 5 and 6 repeat 4
    shown = [4 if row in (5, 6) else row for row in raw]
    assert np.allclose(grey, 20 * np.array(shown) + 10, atol=4)  # of this episode
    assert MADE[0].resets == 2  # it starts over once the images are back
    assert result.error == ""
    assert (
        "no command for 0.13 s: stale_observation: camera is stale" in result.describe()
    )


def test_nothing_is_asked_before_the_first_image(project, recorded):
    result = check_policy(_cfg(project), recorded, 2, "test_policy_offline:state")
    assert [row["row"] for row in result.rows] == list(range(2, ROWS))
    assert list(result.waiting) == ["waiting_observation"]


def test_a_slow_recording_is_not_stale_between_its_rows(tmp_path):
    config = _project(tmp_path, fps=5)  # a row every 200 ms, max_age_ms 200
    camera = config.parent / "nodes" / "camera.yaml"
    camera.write_text(camera.read_text() + "storage: image\n")  # PNG: exact values
    dataset = _record(config, tmp_path / "data", age_ms=100)
    cfg = _cfg(config, rate_hz=5)
    result = check_policy(
        cfg, dataset, 0, "test_policy_offline:state", {"timing": True}
    )
    assert [row["row"] for row in result.rows] == list(range(ROWS))
    assert not result.waiting
    timing = [seen["timing"] for seen in MADE[0].seen]
    assert [t["step"] for t in timing] == list(range(ROWS))
    assert np.allclose(np.diff([t["now_ns"] for t in timing]), 2e8)
    assert np.allclose([t["sources"]["camera"]["age_ms"] for t in timing], 100)
    assert all((seen[CAMERA] == 20 * k).all() for k, seen in enumerate(MADE[0].seen))


def test_a_dataset_without_times_counts_as_fresh(project, recorded, tmp_path):
    from lerobot.datasets import LeRobotDataset
    from lerobot.datasets.dataset_tools import remove_feature

    source = LeRobotDataset("local/data", root=recorded)
    times = [k for k in source.meta.features if k.startswith("observation.meta.")]
    remove_feature(source, times, output_dir=tmp_path / "bare", repo_id="local/bare")
    result = check_policy(_cfg(project), tmp_path / "bare", 1)
    assert len(result.rows) == ROWS and not result.waiting
    assert "note: the dataset has no observation.meta.camera.*" in result.describe()


def test_a_policy_server(project, recorded, monkeypatch):
    served = Policy(lambda o: o["observation.state"])
    address, thread = _serve(monkeypatch, served)
    cfg = _cfg(project, backend="server", server={"address": address})
    result = check_policy(cfg, recorded, 0)
    assert np.allclose(_column(result, "policy"), _states()) and served.resets == 1
    assert result.policy == f"server {address}"
    thread.join(5)  # it served one connection, and the check has closed it
    assert not thread.is_alive()


# -- failures ----------------------------------------------------------------------------


def test_a_policy_that_raises_ends_the_check(project, recorded):
    cfg = _cfg(project)
    cwd = os.getcwd()
    result = check_policy(cfg, recorded, 0, "test_policy_offline:breaks", {"after": 4})
    assert result.error == "row 4: ValueError: out of range"
    assert len(result.rows) == 4 and MADE[0].closed
    assert result.error in result.describe()
    assert os.getcwd() == cwd != MADE[0].cwd  # it ran elsewhere, like the node
    # the configuration can be used again
    assert check_policy(cfg, recorded, 0, "test_policy_offline:state").error == ""


def test_what_does_not_fit_is_refused(project, recorded, tmp_path):
    MADE.clear()

    def refused(match, dataset=recorded, episode=0, **policy):
        with pytest.raises(ConfigError, match=match):
            check_policy(
                _cfg(project, **policy), dataset, episode, "test_policy_offline:state"
            )

    refused("not a LeRobot dataset", tmp_path)
    refused("no episode 3.*0 to 2", episode=3)
    refused("inference: async", inference="async")
    camera = project.parent / "nodes" / "camera.yaml"
    before = camera.read_text()
    camera.write_text(before.replace("width: 64", "width: 32"))
    refused(
        rf"{CAMERA}: recorded shape \[48, 64, 3\], .* \[48, 32, 3\]", inference="sync"
    )
    camera.write_text(before)

    copy = tmp_path / "copy"
    (copy / "meta").mkdir(parents=True)
    info = json.loads((recorded / "meta" / "info.json").read_text())
    del info["features"][CAMERA]
    names = info["features"]["action"]["names"]
    names[0], names[1] = names[1], names[0]
    (copy / "meta" / "info.json").write_text(json.dumps(info))
    refused(rf"{CAMERA}: it is not recorded\n.*action: recorded names", copy)
    assert not MADE  # nothing was loaded for any of them

    words = ["check-policy", "--dataset", str(recorded), "--episode", "0"]
    with pytest.raises(SystemExit, match="error: policy_kwargs: expected a mapping"):
        main([*words, "--policy-kwargs", "[1]"])
    with pytest.raises(ConfigError, match="no `type: policy` controller"):
        check_policy(load_config(project, mock=True), recorded, 0)


# -- the command --------------------------------------------------------------------------


def test_the_command_writes_the_rows(project, recorded, tmp_path, capsys):
    _cfg(project)
    experiment = {
        "robot": "rakuda2",
        "nodes": {
            "controllers.policy": {
                "factory": "test_policy_offline:state",
                "hooks": [HOOK],
            }
        },
        "options": ["policy"],
    }
    path = tmp_path / "configs" / "roboloom" / "gated.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(yaml.safe_dump(experiment))
    assert load_experiment("gated").robot == "rakuda2"
    dataset = os.path.relpath(recorded)
    words = ["check-policy", "--dataset", dataset, "--episode", "0"]
    main([*words, "--experiment", "gated", "--out", "checks/a"])
    out = capsys.readouterr().out
    assert OPEN_LOOP in out and "rows: checks/a/rows.parquet" in out
    assert "release_gate" in out and "inference: 12 calls" in out
    table = pq.read_table(tmp_path / "checks" / "a" / "rows.parquet")
    assert table.column_names == [
        "row", "t_s", "chunk", "infer_ms", "policy", "filtered", "command", "recorded",
        "changed", "intervention",
    ]  # fmt: skip
    assert table.num_rows == ROWS
    assert json.loads(table.schema.metadata[b"names"])[0] == YAW
    recorded_action = np.array(table.column("recorded").to_pylist())
    assert np.allclose(recorded_action, _actions())

    failing = ["--policy", "test_policy_offline:breaks", "--policy-kwargs"]
    with pytest.raises(SystemExit) as end:  # the option `policy` comes by itself
        main(["check-policy", "rakuda2", *words[1:], *failing, '{"after": 1}'])
    assert end.value.code == 1
    assert "row 1: ValueError: out of range" in capsys.readouterr().out


def test_the_policy_is_loaded_before_the_dataset_library(project, recorded, tmp_path):
    """In a process of its own, as a policy has to patch LeRobot before it is imported."""
    (project.parent / "early.py").write_text(
        "import sys\n"
        "from roboloom.policy import hold\n"
        "def load():\n"
        "    assert not any(m.split('.')[0] == 'lerobot' for m in sys.modules)\n"
        "    print('loaded early')\n"
        "    return hold()\n"
    )
    _cfg(project, factory="early:load", kwargs={}, hooks=[HOOK])
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).parent)}
    run = subprocess.run(
        [sys.executable, "-m", "roboloom.cli", "check-policy", "rakuda2",
         "--dataset", str(recorded), "--episode", "0"],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120,
        check=False,
    )  # fmt: skip
    assert run.returncode == 0, run.stderr
    assert run.stdout.startswith("loaded early") and OPEN_LOOP in run.stdout
    assert "release_gate (test_policy_offline:gate)" in run.stderr


@pytest.mark.e2e
def test_an_episode_recorded_by_the_mock_dataflow(tmp_path, monkeypatch):
    add_tests_pythonpath(monkeypatch)
    config = _project(tmp_path)
    with Session.launch(config, mock=True, log_dir=tmp_path / "logs") as s:
        s.wait_ready(60)
        s.record("creep", 2.0)
        (saved,) = s.wait_saves()
        dataset = Path(s.cfg.output)
    cfg = _cfg(config, hooks=[HOOK], action_horizon=4)
    # a busy machine leaves gaps in the mock samples, also at the start: no matter here
    cfg.max_age_ms = dict.fromkeys(cfg.max_age_ms, 10_000.0)
    result = check_policy(cfg, dataset, 0, "policies:creep")
    waited = round(sum(result.waiting.values()) * result.fps)
    assert result.error == "" and len(result.rows) + waited == saved.frames
    # each chunk goes up in steps of 5 from the state in its first row
    chunks, target = _column(result, "chunk"), _column(result, "policy")[:, 0]
    assert np.allclose(np.diff(target)[np.diff(chunks) == 0], 5)
    assert len(set(chunks)) >= 2
