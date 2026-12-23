"""What a policy is given besides the latest frame: the observation history, the joints
it leaves alone (`hold`) and fresh sensor samples only."""

from __future__ import annotations

import time

import numpy as np
import pytest
from test_policy_interpolation import _project, _state

from roboloom.config import load_config
from roboloom.core.protocol import Envelope, Publisher
from roboloom.runtime import node as runtime

PERIOD_NS = 100_000_000  # rate_hz 10, one command per action


class Recorder:
    """Returns the state plus `step` on every joint; keeps what it was given."""

    def __init__(self, horizon: int = 1, step: float = 10.0, bad: int | None = None):
        self.horizon, self.step, self.bad = horizon, step, bad
        self.seen: list[dict] = []
        self.resets = 0

    def reset(self) -> None:
        self.resets += 1

    def infer(self, observation: dict) -> np.ndarray:
        self.seen.append(observation)
        state = np.asarray(observation["observation.state"], dtype=float)
        chunk = state[None, :] + self.step * np.arange(1, self.horizon + 1)[:, None]
        if self.bad is not None:
            chunk[:, self.bad] = np.nan
        return chunk


def _controller(tmp_path, **policy):
    settings = {
        "rate_hz": 10,
        "interpolation_multiplier": 1,
        "action_horizon": 1,
        "observe": [],
        "max_speed": {"follower": 1e6},
        **policy,
    }
    cfg = load_config(_project(tmp_path, **settings), options=["policy"])
    return cfg, cfg.controllers["policy"]


def _run(controller, ticks: int, start: float = 2048.0) -> list[list[float]]:
    """The follower reaches every target; returns the targets sent."""
    n = len(controller.names)
    pose = [start] * n
    sent = []
    for k in range(ticks):
        t = 1_000_000_000 + k * PERIOD_NS
        controller.observe("follower", _state(t, pose, pose))
        pose = list(controller.tick(t)["follower"].payload["positions"])
        sent.append(pose)
    return sent


def test_policy_status_keeps_episode_and_first_end_reason(tmp_path):
    _, controller = _controller(tmp_path)
    controller.policy = Recorder()
    controller.start("first", episode_id=7)
    _run(controller, 2)
    fields = controller.status()
    assert (fields["episode"], fields["running"], fields["step"]) == (7, True, 2)
    assert "ended" not in fields

    controller.reset("x silent")
    controller.stop("discarded")
    fields = controller.status()
    assert (fields["episode"], fields["running"], fields["step"]) == (7, False, 2)
    assert fields["ended"] == "interrupted"

    controller.start("next", episode_id=8)
    fields = controller.status()
    assert (fields["episode"], fields["running"], fields["step"]) == (8, True, 0)
    assert "ended" not in fields


def test_policy_node_reports_start_id_and_refusal(tmp_path, monkeypatch):
    class RefusesSecondStart(Recorder):
        def reset(self):
            super().reset()
            if self.resets == 2:
                raise RuntimeError("policy still busy")

    _, controller = _controller(tmp_path)
    controller.policy = RefusesSecondStart()
    publisher = Publisher("session")

    def command(name, **extra):
        return ("session", publisher.make("session", {"command": name, **extra}))

    batches = iter(
        [
            [command("start", id=7, task="first", episode_index=2)],
            [command("stop"), command("start", id=9, task="second")],
            [command("discard"), command("quit")],
        ]
    )
    statuses = []
    monkeypatch.setattr(runtime, "_prepare", lambda *a, **kw: True)
    monkeypatch.setattr(runtime, "_events", lambda _: next(batches))
    monkeypatch.setattr(
        runtime, "_send", lambda _, port, msg: statuses.append((port, msg.payload))
    )
    runtime._policy(object(), controller)

    (first_port, first), (second_port, second) = statuses
    assert first_port == second_port == "status"
    assert first["fields"]["episode"] == 7
    assert first["fields"]["running"] is True
    assert second["fields"]["episode"] == 9
    assert second["fields"]["running"] is False
    assert second["fields"]["ended"] == "refused"
    assert second["fields"]["error"] == "start: policy still busy"
    assert controller.status()["ended"] == "refused"


def test_without_history_the_observation_is_as_before(tmp_path):
    _, controller = _controller(tmp_path)
    controller.policy = policy = Recorder()
    controller.start("task")
    _run(controller, 3)
    assert all("history" not in seen for seen in policy.seen)
    assert controller.spec().history == 1 and controller.spec().hold == ()
    assert controller.spec().units == ("dynamixel_count",) * 17


def test_the_history_holds_the_last_frames_oldest_first(tmp_path):
    _, controller = _controller(tmp_path, observation_history=3)
    controller.policy = policy = Recorder()
    controller.start("task")
    sent = _run(controller, 4)
    first = policy.seen[0]["history"]
    # the first frame fills the history; no action yet, so the held target stands in
    assert first["observation.state"].shape == (3, 17)
    assert np.allclose(first["observation.state"], 2048.0)
    assert np.allclose(first["action"], 2048.0) and first["action"].dtype == np.float32
    last = policy.seen[3]["history"]
    assert np.allclose(last["observation.state"][:, 0], [2058.0, 2068.0, 2078.0])
    # the current frame is the last one; its action is what was executed before it
    assert np.allclose(
        last["observation.state"][-1], policy.seen[3]["observation.state"]
    )
    assert np.allclose(last["action"][:, 0], [2058.0, 2068.0, 2078.0])
    assert sent[3][0] == pytest.approx(2088.0)
    assert controller.spec().history == 3


def test_the_history_is_sampled_once_per_action(tmp_path):
    _, controller = _controller(
        tmp_path, observation_history=2, action_horizon=2, interpolation_multiplier=4
    )
    controller.policy = policy = Recorder(horizon=2)
    controller.start("task")
    n = len(controller.names)
    pose = [2048.0] * n
    for k in range(16):  # 4 actions of 4 commands each: 2 inferences
        t = 1_000_000_000 + k * 25_000_000
        controller.observe("follower", _state(t, pose, pose))
        pose = list(controller.tick(t)["follower"].payload["positions"])
    assert len(policy.seen) == 2
    # frames one action apart (the action in between was not inferred, yet sampled)
    states = policy.seen[1]["history"]["observation.state"][:, 0]
    assert np.allclose(states, [2058.0, 2068.0])


def test_a_new_episode_starts_with_an_empty_history(tmp_path):
    _, controller = _controller(tmp_path, observation_history=2)
    controller.policy = policy = Recorder()
    controller.start("task")
    _run(controller, 3)
    controller.stop()
    controller.start("task")
    _run(controller, 1, start=1000.0)
    assert np.allclose(policy.seen[-1]["history"]["observation.state"], 1000.0)
    assert np.allclose(policy.seen[-1]["history"]["action"], 1000.0)


def test_held_joints_keep_their_target_whatever_the_policy_returns(tmp_path):
    hold = ["follower.torso_yaw", "follower.head_pitch"]
    _, controller = _controller(tmp_path, hold=hold)
    controller.policy = Recorder(bad=0)  # NaN where the policy does not drive
    controller.start("task")
    sent = _run(controller, 3)
    assert [row[0] for row in sent] == [2048.0] * 3  # torso_yaw held
    assert [row[2] for row in sent] == [2048.0] * 3  # head_pitch held, though finite
    assert sent[2][1] == pytest.approx(2078.0)
    assert controller.spec().hold == tuple(hold)


def test_a_non_finite_target_outside_hold_fails(tmp_path):
    _, controller = _controller(tmp_path, hold=["follower.torso_yaw"])
    controller.policy = Recorder(bad=1)
    controller.start("task")
    with pytest.raises(ValueError, match="non-finite"):
        _run(controller, 1)


@pytest.mark.parametrize(
    ("policy", "message"),
    [
        ({"hold": ["follower.elbow"]}, "hold"),
        ({"hold": "follower.torso_yaw"}, "hold must be a list"),
        ({"observation_history": 0}, "observation_history"),
        ({"observation_history": 1.5}, "observation_history"),
    ],
)
def test_bad_history_and_hold_are_refused(tmp_path, policy, message):
    with pytest.raises(ValueError, match=message):
        _controller(tmp_path, **policy)


class Declaring(Recorder):
    def options(self) -> dict:
        return {
            "observation_history": 4,
            "hold": ["follower.head_yaw"],
            "action_horizon": 3,
        }


def declaring() -> Declaring:
    return Declaring(horizon=3)


def test_a_policy_states_what_it_needs(tmp_path):
    _, controller = _controller(tmp_path)
    controller.load("test_policy_observation:declaring", {})
    spec = controller.spec()
    assert spec.history == 4 and spec.hold == ("follower.head_yaw",)
    assert controller.horizon == 3
    controller.start("task")
    _run(controller, 1)
    assert controller.policy.seen[0]["history"]["observation.state"].shape == (4, 17)


def test_unknown_policy_options_are_refused(tmp_path, monkeypatch):
    _, controller = _controller(tmp_path)

    class Odd(Recorder):
        def options(self):
            return {"rate_hz": 5}

    monkeypatch.setattr("roboloom.policy.load_policy", lambda *a, **k: Odd())
    with pytest.raises(ValueError, match=r"options\(\)"):
        controller.load("unused:odd", {})


class Timed(Recorder):
    def options(self) -> dict:
        return {"timing": True, "action_horizon": self.horizon}


def test_the_observation_has_no_timing_unless_the_policy_asks(tmp_path, monkeypatch):
    _, controller = _controller(tmp_path)
    policy = Declaring(horizon=3)  # options() without timing
    monkeypatch.setattr("roboloom.policy.load_policy", lambda *a, **k: policy)
    controller.load("unused:policy", {})
    controller.start("task")
    _run(controller, 1)
    assert set(policy.seen[0]) == {*controller.spec().observation, "task", "history"}


@pytest.mark.parametrize("history", [1, 2])
def test_a_policy_can_ask_for_the_times_of_its_observation(
    tmp_path, monkeypatch, history
):
    cfg, controller = _controller(
        tmp_path, observe=["camera"], observation_history=history
    )
    controller.bind({**cfg.inputs, **cfg.sensors}, cfg.dataset_fps)
    policy = Timed(horizon=2)
    monkeypatch.setattr("roboloom.policy.load_policy", lambda *a, **k: policy)
    controller.load("unused:policy", {})
    pose = [2048.0] * len(controller.names)

    def episode(ticks: int) -> list[dict]:
        policy.seen.clear()
        controller.start("task")
        for k in range(ticks):
            now = 1_000_000_000 + k * PERIOD_NS
            controller.observe("follower", _state(now - 4_000_000, pose, pose))
            controller.observe("camera", _image(cfg, now - 30_000_000))
            assert controller.tick(now)
            # what the hooks read of this period
            assert "timing" not in controller._hook_observation()
        controller.stop()
        return [seen["timing"] for seen in policy.seen]

    for _ in range(2):  # the steps count from the start of each episode
        times = episode(5)  # chunks of 2 actions: inferred at the ticks 0, 2 and 4
        assert [t["step"] for t in times] == [0, 2, 4]
        assert [t["dropped"] for t in times] == [0, 0, 0]
        last = 1_000_000_000 + 4 * PERIOD_NS
        assert times[-1] == {
            "now_ns": last,
            "step": 4,
            "dropped": 0,
            "sources": {
                "follower": {"capture_ns": last - 4_000_000, "age_ms": 4.0},
                "camera": {"capture_ns": last - 30_000_000, "age_ms": 30.0},
            },
        }
    assert "timing" not in policy.seen[-1].get("history", {})


def test_timing_is_off_again_after_a_policy_that_does_not_ask(tmp_path, monkeypatch):
    _, controller = _controller(tmp_path)
    policies = iter([Timed(), Recorder()])
    monkeypatch.setattr("roboloom.policy.load_policy", lambda *a, **k: next(policies))
    controller.load("unused:first", {})
    assert controller.timing is True
    controller.load("unused:second", {})
    assert controller.timing is False


@pytest.mark.parametrize("value", [1, "yes", None])
def test_timing_must_be_true_or_false(tmp_path, monkeypatch, value):
    _, controller = _controller(tmp_path)

    class Odd(Recorder):
        def options(self):
            return {"timing": value}

    monkeypatch.setattr("roboloom.policy.load_policy", lambda *a, **k: Odd())
    with pytest.raises(ValueError, match="timing must be true or false"):
        controller.load("unused:odd", {})


def _image(cfg, t_ns: int) -> Envelope:
    camera = cfg.sensors["camera"]
    frame = camera.open(True, cfg.dataset_fps).read()
    assert frame is not None
    return Envelope("image", "camera", "boot", 0, t_ns, t_ns, camera.encode(frame))


def test_a_stale_sensor_stops_the_policy_until_it_is_fresh_again(tmp_path):
    cfg, controller = _controller(tmp_path, observe=["camera"])
    assert controller.max_age_ms == {"camera": 200}
    controller.policy = policy = Recorder()
    controller.start("task")
    pose = [2048.0] * 17
    t0 = 1_000_000_000

    def tick(k: int) -> dict:
        t = t0 + k * PERIOD_NS
        controller.observe("follower", _state(t, pose, pose))
        return controller.tick(t)

    controller.observe("camera", _image(cfg, t0))
    assert tick(0) and tick(2)  # 200 ms old: still within max_age_ms
    assert tick(3) == {}  # 300 ms: nothing sent, the follower holds
    assert controller.status()["state"] == "stale_observation"
    assert "camera" in controller.status()["error"]
    inferred, resets = len(policy.seen), policy.resets
    assert tick(4) == {} and len(policy.seen) == inferred
    controller.observe("camera", _image(cfg, t0 + 5 * PERIOD_NS))
    assert tick(5)  # fresh again: the policy starts over
    assert policy.resets == resets + 1
    assert (
        controller.status()["state"] == "running" and "error" not in controller.status()
    )


@pytest.fixture
def slow_sync_camera(tmp_path, monkeypatch):
    def start(horizon: int, *, history: int = 1):
        cfg, controller = _controller(
            tmp_path,
            observe=["camera"],
            action_horizon=horizon,
            observation_history=history,
        )
        elapsed_ns = 0
        monkeypatch.setattr(time, "perf_counter_ns", lambda: elapsed_ns)

        class Slow(Recorder):
            def infer(self, observation):
                nonlocal elapsed_ns
                elapsed_ns += 600_000_000
                return super().infer(observation)

        controller.policy = policy = Slow(horizon=horizon)
        controller.start("task")
        t0 = 1_000_000_000
        pose = [2048.0] * 17

        def sample(offset_ms: int, *, pixel: int = 0):
            frame = _image(cfg, t0 + offset_ms * 1_000_000)
            frame.payload["image"][0, 0, 0] = pixel
            controller.observe("camera", frame)

        def tick(offset_ms: int):
            now = t0 + offset_ms * 1_000_000
            controller.observe("follower", _state(now, pose, pose))
            return controller.tick(now)

        sample(-50)  # fresh at the start of inference
        return controller, policy, sample, tick

    return start


def test_slow_sync_chunk_survives_a_backlogged_camera_sample(slow_sync_camera):
    controller, policy, sample, tick = slow_sync_camera(4)
    assert tick(0)
    sample(210)  # captured during the block, delivered at the first tick after it
    assert tick(605)
    assert controller.status()["queued"] == 2
    sample(620)  # the camera has caught up
    assert tick(625) and tick(695)
    assert len(policy.seen) == policy.resets == 1
    fields = controller.status()
    assert fields["state"] == "running" and fields["step"] == 4
    assert fields["stale_drops"] == 0
    assert fields["slow_inference"] == "600.0 ms > max_age_ms.camera 200 ms"


def test_sync_history_skips_a_backlogged_camera_sample_while_waiting(slow_sync_camera):
    controller, policy, sample, tick = slow_sync_camera(1, history=2)
    camera = "observation.images.camera"
    assert tick(0) and not controller.queue
    sample(210, pixel=1)
    assert tick(605) == {}
    assert controller.status()["state"] == "waiting_observation"
    assert not controller.sampled
    assert [frame[camera][0, 0, 0] for frame in controller.frames] == [0, 0]
    assert len(policy.seen) == 1

    sample(620, pixel=2)
    assert tick(625)
    _, observation = policy.seen
    history = observation["history"][camera]
    assert history[:, 0, 0, 0].tolist() == [0, 2]
    np.testing.assert_array_equal(history[-1], observation[camera])


@pytest.mark.parametrize("horizon", [1, 4])
def test_frozen_camera_still_expires_after_a_slow_sync_inference(
    slow_sync_camera, horizon
):
    controller, policy, sample, tick = slow_sync_camera(horizon)
    assert tick(0)
    # 50 ms old before the block plus 150 ms after it. The chunk can continue,
    # but starting a new inference would reuse a frame that is now 800 ms old.
    assert bool(tick(750)) == (horizon == 4)
    assert len(policy.seen) == 1
    if horizon == 1:
        assert controller.status()["state"] == "waiting_observation"
    assert tick(751) == {} and tick(800) == {}
    fields = controller.status()
    assert (
        fields["state"] == "stale_observation" and fields["error"] == "camera is stale"
    )
    assert fields["stale_drops"] == (1 if horizon == 4 else 0)
    sample(810)
    assert tick(810) and policy.resets == 2
    assert controller.status()["stale_drops"] == fields["stale_drops"]
    controller.stop()
    controller.start("next")
    assert controller.status()["stale_drops"] == 0


def test_policy_node_warns_about_stale_drops_after_resuming(
    slow_sync_camera, monkeypatch
):
    controller, _, sample, tick = slow_sync_camera(4)
    assert tick(0)
    assert tick(751) == {}
    sample(810)
    assert tick(810) and controller.status()["state"] == "running"

    quit_msg = Publisher("session").make("session", {"command": "quit"})
    batches = iter([[], [("session", quit_msg)]])
    statuses = []
    monkeypatch.setattr(runtime, "_prepare", lambda *args, **kwargs: True)
    monkeypatch.setattr(runtime, "_events", lambda _: next(batches))
    monkeypatch.setattr(
        runtime, "_send", lambda _, port, msg: statuses.append((port, msg))
    )
    runtime._policy(object(), controller)

    ((port, status),) = statuses
    assert port == "status"
    assert status.payload["level"] == "warn"
    assert status.payload["fields"]["stale_drops"] == 1


def test_the_history_holds_the_commands_sent_not_the_policy_output(tmp_path):
    # 10 counts per action asked, 40 counts/s allowed at 10 Hz: 4 counts are sent
    _, controller = _controller(
        tmp_path, observation_history=2, max_speed={"follower": 40.0}
    )
    controller.policy = policy = Recorder()
    controller.start("task")
    sent = _run(controller, 3)
    assert sent[0][0] == pytest.approx(2052.0)
    actions = policy.seen[2]["history"]["action"][:, 0]
    assert np.allclose(actions, [sent[0][0], sent[1][0]])


def test_a_sensor_going_stale_stops_the_steps_between_two_actions(tmp_path):
    cfg, controller = _controller(
        tmp_path, observe=["camera"], rate_hz=1, interpolation_multiplier=10
    )
    controller.policy = Recorder()
    controller.start("task")
    pose = [2048.0] * 17
    t0 = 1_000_000_000
    controller.observe("camera", _image(cfg, t0))
    out = []
    for k in range(5):  # 100 ms apart; the camera is 200 ms fresh
        t = t0 + k * PERIOD_NS
        controller.observe("follower", _state(t, pose, pose))
        out.append(bool(controller.tick(t)))
    assert out == [True, True, True, False, False]
    assert controller.status()["state"] == "stale_observation"
    assert controller.status()["stale_drops"] == 1
