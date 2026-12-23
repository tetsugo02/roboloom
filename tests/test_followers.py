"""Several followers in one configuration: names, flow, recording, poses."""

import json
import shutil
import time
from pathlib import Path

import numpy as np
import pytest
import yaml
from conftest import FakeDataset, dual_mock

from roboloom.config import load_config, parse_config, read_config
from roboloom.controllers.base import Controller
from roboloom.controllers.joint import JointController
from roboloom.controllers.policy import PolicyController
from roboloom.core.protocol import Envelope
from roboloom.core.source import Joined
from roboloom.errors import ConfigError
from roboloom.recording import EpisodeRecorder, features
from roboloom.recording.schema import joined_parts
from roboloom.runtime.flow import build_flow
from roboloom.setup import capture_pose

MS = 1_000_000


def test_two_followers_join_state_and_action_in_configuration_order(tmp_path):
    cfg = load_config(dual_mock(tmp_path))
    assert cfg.robot == "dual" and list(cfg.followers) == ["follower", "left"]
    f = features(cfg)
    names = f["action"]["names"]
    assert f["action"]["shape"] == (34,) and len(names) == 34
    assert names[0] == "follower.torso_yaw" and names[17] == "left.torso_yaw"
    assert f["observation.state"]["names"] == names
    for follower in ("follower", "left"):
        assert f[f"action.meta.{follower}.valid"]["shape"] == (1,)
        assert f"observation.meta.{follower}.valid" in f
    assert "action.seq" not in f and "action.sent_ns" not in f
    assert f["observation.leader"]["names"][0] == "torso_yaw"


def test_flow_wires_each_follower_to_its_own_controller_and_recorder_input(tmp_path):
    cfg = load_config(dual_mock(tmp_path))
    nodes = {n["id"]: n for n in build_flow(cfg)["nodes"]}
    left = nodes["left"]["inputs"]["command"]["source"]
    assert left == "left_controller/command_left"
    assert (
        nodes["follower"]["inputs"]["command"]["source"]
        == "controller/command_follower"
    )
    recorder = nodes["recorder"]["inputs"]
    assert recorder["action_left"]["source"] == "left/action"
    assert recorder["action_follower"]["source"] == "follower/action"
    assert nodes["left_controller"]["inputs"]["state_left"] == "left/state"
    assert nodes["left_controller"]["outputs"][0] == "command_left"
    # an input without a rate of its own runs at its follower's control rate
    assert nodes["left_leader"]["inputs"]["tick"].endswith(
        f"/{int(cfg.followers['left'].control_hz)}"
    )


@pytest.mark.parametrize("name", ["action_left", "left_status", "recorder", "tick"])
def test_node_names_that_collide_with_dataflow_ids_are_refused(tmp_path, name):
    tree = read_config(dual_mock(tmp_path))
    tree["followers"][name] = tree["followers"].pop("left")
    with pytest.raises(ValueError, match="invalid node name"):
        parse_config(tree)


def test_unknown_and_removed_top_level_keys_are_refused(tmp_path):
    path = dual_mock(tmp_path)
    text = path.read_text()
    path.write_text("robot_id: dual\n" + text)
    with pytest.raises(
        ConfigError, match="robot_id: the robot's name is its directory"
    ):
        read_config(path)
    path.write_text("colour: red\n" + text)
    with pytest.raises(ConfigError, match=r"unknown keys \['colour'\]"):
        read_config(path)
    path.write_text(text.replace("followers:", "robots:", 1))
    with pytest.raises(ConfigError, match="robots: renamed to followers"):
        read_config(path)


def test_controller_and_estimator_keys_name_followers(tmp_path):
    tree = read_config(dual_mock(tmp_path))
    controller = tree["controllers"]["left_controller"]
    controller["robot"] = controller.pop("followers")[0]
    with pytest.raises(ConfigError, match="use followers"):
        parse_config(tree)


def msg(kind, seq, t, payload, source):
    return Envelope(kind, source, "boot", seq, t, t, payload, t_receive_ns=t)


def test_a_silent_follower_fills_its_action_with_the_target_it_held(tmp_path):
    cfg = load_config(dual_mock(tmp_path))
    recorder = EpisodeRecorder(cfg)
    t = time.monotonic_ns()
    recorder.start("two arms", t, write=False)
    for name, value in (("follower", 2000), ("left", 1000)):
        recorder.ingest(
            name,
            msg(
                "follower_state",
                0,
                t - MS,
                {"positions": [value] * 17, "target": [value + 1] * 17},
                name,
            ),
        )
    sent = t + 20 * MS
    recorder.ingest(
        "action_follower",
        msg(
            "action",
            1,
            sent,
            {
                "valid": True,
                "clamped": True,
                "positions": [2050] * 17,
                "command_seq": 7,
                "t_sent_ns": sent,
            },
            "follower",
        ),
    )
    recorder.stop(t + 100 * MS)
    row = recorder.frames()[0]
    assert row["observation.state"][0] == 2000 and row["observation.state"][17] == 1000
    assert row["action"][0] == 2050 and row["action"][17] == 1001  # left held 1001
    assert row["action.valid"][0] == 0 and row["action.clamped"][0] == 1
    assert row["action.meta.follower.valid"][0] == 1
    assert row["action.meta.follower.seq"][0] == 7
    assert (
        row["action.meta.left.valid"][0] == 0 and row["action.meta.left.seq"][0] == -1
    )


def test_rows_wait_for_the_slowest_follower_then_for_grace(tmp_path):
    cfg = load_config(dual_mock(tmp_path))
    dataset = FakeDataset()
    recorder = EpisodeRecorder(cfg, dataset, grace_ms=500, background_save=False)
    t = time.monotonic_ns()
    recorder.start("two arms", t)
    late = t + 250 * MS  # the follower's stream has passed two rows (10 fps)
    recorder.ingest(
        "action_follower", msg("action", 1, late, {"valid": False}, "follower")
    )
    assert recorder.poll(late) == 0  # left has not passed row 0 yet
    recorder.ingest("action_left", msg("action", 1, late, {"valid": False}, "left"))
    assert recorder.poll(late) == 2
    assert (
        recorder.poll(t + 1000 * MS) > 0
    )  # silent streams: rows still come after grace


def test_parts_of_one_feature_must_share_their_unit():
    class Part:
        def __init__(self, unit):
            self.unit = unit

        def joined(self, fps):
            return {"observation.effort": Joined(("j",), unit=self.unit)}

    same: dict = {"a": Part("mA"), "b": Part("mA")}
    joined_parts(same, 10)
    mixed: dict = {"a": Part("mA"), "b": Part("N m")}
    with pytest.raises(ValueError, match="cannot mix units"):
        joined_parts(mixed, 10)


def test_capture_pose_needs_the_follower_when_there_are_several(tmp_path):
    path = dual_mock(tmp_path)
    with pytest.raises(ConfigError, match="name the follower"):
        capture_pose(path, "ready")
    saved = capture_pose(path, "ready", follower="left")
    assert saved == path.parent / "poses" / "left" / "ready.yaml"
    assert yaml.safe_load(saved.read_text())["follower"] == "left"
    with pytest.raises(ConfigError, match="no follower"):
        capture_pose(path, "ready", follower="right")


@pytest.mark.e2e
def test_two_followers_record_one_episode_in_mock(tmp_path):
    from roboloom.runtime.session import Session

    path = dual_mock(tmp_path)
    with Session.launch(path, log_dir=tmp_path / "logs") as s:
        s.wait_ready(30)
        s.record("two arms", 1.0)
        (result,) = s.wait_saves()
    assert result.saved and result.frames > 5, result
    assert set(result.metrics["action_missing_rate"]) == {"follower", "left"}
    info = json.loads((Path(path.parent) / "datasets/dual/meta/info.json").read_text())
    action = info["features"]["action"]
    assert action["shape"] == [34] and action["names"][17] == "left.torso_yaw"
    assert info["robot_type"] == "dual"
    assert np.isfinite(result.metrics["action_valid_rate"])


# -- one controller, several followers ------------------------------------------


def policy_tree(tmp_path: Path) -> dict:
    """The dual mock driven by one policy controller for both followers (no leaders)."""
    tree = read_config(dual_mock(tmp_path))
    tree["inputs"] = {}
    tree["controllers"] = {
        "policy": {
            "type": "policy",
            "followers": ["follower", "left"],
            "factory": "policies:creep",
            "observe": ["camera"],
            "rate_hz": 10,
            "action_horizon": 2,
            "max_speed": {"follower": 50, "left": 50},
            "command_deadline_ms": 300,
        }
    }
    for name in ("leader", "left_leader"):
        del tree["recorder"]["max_age_ms"][name]
    return tree


def follower_state(name: str, positions: list[float], mode: str = "HOLD") -> Envelope:
    t = time.monotonic_ns()
    payload = {"positions": positions, "target": positions, "mode": mode}
    return Envelope("follower_state", name, "boot", 0, t, t, payload)


def test_a_policy_splits_its_action_over_the_followers_in_order(tmp_path):
    from roboloom.controllers.policy import PolicyController

    cfg = parse_config(policy_tree(tmp_path))
    policy = cfg.controllers["policy"]
    assert isinstance(policy, PolicyController)
    policy.load("policies:creep", {"step": 1000.0, "horizon": 1})
    policy.observe("follower", follower_state("follower", [2000.0] * 17))
    policy.observe("left", follower_state("left", [1000.0] * 17))
    t = time.monotonic_ns()
    camera = cfg.sensors["camera"]
    frame = camera.open(True, 10).read()
    assert frame is not None
    policy.observe(
        "camera",
        Envelope(
            "image",
            "camera",
            "boot",
            0,
            t,
            t,
            camera.encode(frame),
        ),
    )
    policy.start("creep")
    commands = policy.tick()
    assert set(commands) == {"follower", "left"}
    first, left = commands["follower"].payload, commands["left"].payload
    assert first["follower"] == "follower" and left["follower"] == "left"
    # the first entry moved +1000; the speed limit (50/s per command period, the
    # policy's rate times the computed interpolation_multiplier) keeps it small
    assert policy.command_hz > policy.rate_hz  # interpolated by default
    assert first["positions"][0] == pytest.approx(2000.0 + 50 / policy.command_hz)
    assert left["positions"] == [1000.0] * 17  # left's part of the action: unchanged


def test_a_latched_follower_stops_the_whole_policy(tmp_path):
    from roboloom.controllers.policy import PolicyController

    cfg = parse_config(policy_tree(tmp_path))
    policy = cfg.controllers["policy"]
    assert isinstance(policy, PolicyController)
    policy.load("policies:creep", {})
    policy.observe("follower", follower_state("follower", [2000.0] * 17))
    policy.observe("left", follower_state("left", [1000.0] * 17, mode="FAULT"))
    policy.start("creep")
    assert policy.tick() == {}


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            lambda t: t["controllers"]["policy"].update(followers=["left", "follower"]),
            "in configuration order",
        ),
        (
            lambda t: t["controllers"]["policy"].update(followers=["follower"]),
            "a policy drives every follower",
        ),
        (
            lambda t: t["controllers"]["policy"].update(followers=["follower", "x"]),
            "unknown: x",
        ),
    ],
)
def test_policy_followers_are_checked(tmp_path, change, message):
    tree = policy_tree(tmp_path)
    change(tree)
    with pytest.raises(ValueError, match=message):
        parse_config(tree)


def test_each_follower_has_exactly_one_controller_and_joint_controllers_one_follower(
    tmp_path,
):
    tree = read_config(dual_mock(tmp_path))
    tree["controllers"]["controller"]["followers"] = ["follower", "left"]
    with pytest.raises(ValueError, match="drives 1 follower"):
        parse_config(tree)
    tree = read_config(dual_mock(tmp_path / "b"))
    tree["controllers"]["left_controller"]["followers"] = ["follower"]
    with pytest.raises(ValueError, match="'follower' needs exactly one controller"):
        parse_config(tree)


class Recorder:
    """A two-follower controller that records what the node loop asks of it."""

    def __init__(self, controller):
        self.inner = controller
        self.updates = 0
        self.resets = 0

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def update(self, intent, views, now_ns=None):
        self.updates += 1
        return {
            name: self.inner.command(name, v.positions, time.monotonic_ns())
            for name, v in views.items()
        }

    def reset(self):
        self.resets += 1

    def status(self):
        return {"state": "following"}


def run_controller(monkeypatch, controller, events, statuses=None) -> list[str]:
    """Feed `events` (event id, message or None) to the controller node; the outputs sent
    (the status messages go to `statuses`)."""
    from roboloom.runtime import node as runtime

    quit = Envelope("session", "session", "b", 0, 0, 0, {"command": "quit"})
    queue = iter([*events, ("session", quit)])

    def event(node):
        item = next(queue)
        return item() if callable(item) else item  # a callable: evaluated when due

    monkeypatch.setattr(runtime, "_event", event)
    sent: list[str] = []

    class Node:
        def send_output(self, output, value):
            sent.append(output)
            if output == "status" and statuses is not None:
                statuses.append(Envelope.decode(value).payload)

    runtime._controller(Node(), controller)
    return [s for s in sent if s != "status"]


def test_one_latched_follower_stops_commands_to_the_whole_group(tmp_path, monkeypatch):
    cfg = parse_config(policy_tree(tmp_path))
    controller = Recorder(cfg.controllers["policy"])
    intent = Envelope("joint_intent", "leader", "b", 0, 0, 0, {})
    ok = follower_state("follower", [2000.0] * 17)
    sent = run_controller(
        monkeypatch,
        controller,
        [
            ("intent", intent),  # no follower state yet: nothing moves
            ("state_follower", ok),
            ("intent", intent),  # left has not reported: nothing moves
            ("state_left", follower_state("left", [1000.0] * 17, mode="FAULT")),
            ("intent", intent),  # left latched: nobody in the group moves
        ],
    )
    assert controller.resets == 1 and controller.updates == 0 and sent == []
    healthy = Recorder(cfg.controllers["policy"])
    sent = run_controller(
        monkeypatch,
        healthy,
        [
            ("state_follower", ok),
            ("state_left", follower_state("left", [1000.0] * 17)),
            ("intent", intent),
        ],
    )
    assert healthy.updates == 1 and sent == ["command_follower", "command_left"]


def test_a_silent_follower_resets_the_group(tmp_path, monkeypatch):
    cfg = parse_config(policy_tree(tmp_path))
    cfg.controllers["policy"].cfg["follower_timeout_ms"] = 1
    controller = Recorder(cfg.controllers["policy"])
    intent = Envelope("joint_intent", "leader", "b", 0, 0, 0, {})

    events = [
        ("state_follower", follower_state("follower", [1000.0] * 17)),
        ("state_left", follower_state("left", [1000.0] * 17)),
    ]
    from roboloom.runtime import node as runtime

    real = runtime.time.monotonic_ns
    offset = {"ns": 0}
    monkeypatch.setattr(runtime.time, "monotonic_ns", lambda: real() + offset["ns"])

    def later():
        offset["ns"] = 10_000_000  # 10 ms later: both states older than 1 ms
        return ("intent", intent)

    sent = run_controller(monkeypatch, controller, [*events, later])
    assert controller.resets == 1 and controller.updates == 0 and sent == []


# -- controllers of your own: observed samples, and a timer instead of an input ---------


class Untimed(Controller):
    """Follows no operator input, and nothing says when to call it."""

    uses_input = False
    keys = (*Controller.keys, "rate_hz", "observe")

    def __init__(self, *args):
        super().__init__(*args)
        self.samples: list[tuple[str, int]] = []
        self.calls = self.resets = 0

    def observes(self):
        return list(self.cfg.get("observe", []))

    def observe(self, name, msg):
        self.samples.append((name, msg.seq))

    def update(self, intent, views, now_ns=None):
        raise AssertionError("it has no input")

    def reset(self):
        self.resets += 1


class Sweep(Untimed):
    """The node calls it `rate_hz` times a second."""

    def update_timed(self, views, now_ns=None):
        self.calls += 1
        now = time.monotonic_ns()
        return {n: self.command(n, v.target, now) for n, v in views.items()}


class Both(JointController):
    """An input-following controller that expects a timer as well."""

    def update_timed(self, views, now_ns=None):
        raise AssertionError("never called")


class Deaf(JointController):
    """A leader's controller that names a sensor but has no `observe`."""

    def observes(self):
        return ["camera"]


class Touch(Deaf):
    """A leader's controller that also reads a sensor."""

    def observe(self, name, msg):
        self.__dict__.setdefault("samples", []).append((name, msg.seq))


class SameDict(Sweep):
    """`status()` gives the dict it keeps, not a new one."""

    def __init__(self, *args):
        super().__init__(*args)
        self.fields = {"note": "sweeping"}

    def status(self):
        return self.fields


class TimedPolicy(PolicyController):
    """A policy controller that expects a timer of its own as well."""

    def update_timed(self, views, now_ns=None):
        raise AssertionError("never called")


class PassesOn(PolicyController):
    """A policy that hands what it observes to its teleop controllers."""

    def observe(self, name, msg):
        super().observe(name, msg)
        for inner in self.nested():
            inner.observe(name, msg)


def sweep_tree(tmp_path: Path, **settings) -> dict:
    """The dual mock without leaders, both followers driven by one `Sweep`."""
    tree = policy_tree(tmp_path)
    tree["controllers"] = {
        "sweep": {
            "type": "test_followers:Sweep",
            "followers": ["follower", "left"],
            "command_deadline_ms": 100,
            "follower_timeout_ms": 1000,
            **settings,
        }
    }
    return tree


def camera_sample(seq: int) -> Envelope:
    return Envelope("image", "camera", "boot", seq, 0, 0, {})


def both_states(left: str = "HOLD"):
    return [
        lambda: ("state_follower", follower_state("follower", [2000.0] * 17)),
        lambda: ("state_left", follower_state("left", [1000.0] * 17, mode=left)),
    ]


def test_a_controller_without_an_input_runs_on_the_timer_with_its_samples(
    tmp_path, monkeypatch
):
    cfg = parse_config(sweep_tree(tmp_path, rate_hz=50, observe=["camera"]))
    sweep = cfg.controllers["sweep"]
    assert isinstance(sweep, Sweep) and sweep.command_hz == 50
    ticks = [
        event
        for k in range(40)
        for event in (("observe_camera", camera_sample(k)), ("tick", None))
    ]
    sent = run_controller(monkeypatch, sweep, [*both_states(), *ticks])
    assert sweep.calls == 40 and sweep.resets == 0
    assert sent == ["command_follower", "command_left"] * 40
    assert sweep.samples == [("camera", k) for k in range(40)]

    nodes = {n["id"]: n for n in build_flow(cfg)["nodes"]}
    inputs = nodes["sweep"]["inputs"]
    assert inputs["tick"]["source"] == "dora/timer/hz/50"
    assert inputs["tick"]["queue_size"] == 1  # a stall is not made up for in a burst
    assert inputs["observe_camera"]["source"] == "camera/sample"


def test_a_timed_controller_waits_for_fresh_and_healthy_followers(
    tmp_path, monkeypatch
):
    clock = [time.monotonic_ns()]
    monkeypatch.setattr(time, "monotonic_ns", lambda: clock[0])

    def after(ms: int):
        def tick():
            clock[0] += ms * MS
            return ("tick", None)

        return tick

    cfg = parse_config(sweep_tree(tmp_path, rate_hz=50))
    sweep = cfg.controllers["sweep"]
    assert isinstance(sweep, Sweep)
    statuses: list[dict] = []
    sent = run_controller(
        monkeypatch,
        sweep,
        [
            ("tick", None),  # no follower has reported
            *both_states(),
            after(300),  # the only tick that commands
            after(2000),  # both states are older than follower_timeout_ms
            *both_states(left="FAULT"),
            after(300),
            *both_states(left="FAULT"),
        ],
        statuses,
    )
    assert sweep.calls == 1 and sent == ["command_follower", "command_left"]
    # once when the followers went silent, then at every state of the latched one
    assert sweep.resets == 3
    fields = [s["fields"] for s in statuses]
    assert [f["state"] for f in fields] == [
        "waiting_follower",
        "ready",
        "follower_fault",
        "follower_fault",
    ]
    assert fields[0]["waiting_state"] == "follower, left"
    assert fields[2]["stopped_by"] == "follower silent"
    assert fields[3]["stopped_by"] == "left FAULT"
    assert [s["level"] for s in statuses] == ["warn", "ok", "warn", "warn"]


def test_a_reused_status_dict_does_not_keep_the_state_of_the_node(
    tmp_path, monkeypatch
):
    clock = [time.monotonic_ns()]
    monkeypatch.setattr(time, "monotonic_ns", lambda: clock[0])

    def later():
        clock[0] += 300 * MS
        return ("tick", None)

    tree = sweep_tree(tmp_path, rate_hz=50)
    tree["controllers"]["sweep"]["type"] = "test_followers:SameDict"
    statuses: list[dict] = []
    run_controller(
        monkeypatch,
        parse_config(tree).controllers["sweep"],
        [("tick", None), *both_states(), later],
        statuses,
    )
    first, last = (s["fields"] for s in statuses)
    assert first["state"] == "waiting_follower" and first["note"] == "sweeping"
    assert last["state"] == "ready" and "waiting_state" not in last


def test_a_joint_controller_gets_what_it_observes_and_still_follows_its_input(
    tmp_path, monkeypatch
):
    tree = read_config(dual_mock(tmp_path))
    tree["controllers"]["controller"]["type"] = "test_followers:Touch"
    cfg = parse_config(tree)
    nodes = {n["id"]: n for n in build_flow(cfg)["nodes"]}
    assert "tick" not in nodes["controller"]["inputs"]
    assert "tick" not in nodes["left_controller"]["inputs"]
    controller = cfg.controllers["controller"]
    assert isinstance(controller, Touch)

    def intent(seq: int):
        t = time.monotonic_ns()
        payload = {"positions": [2000.0] * 17}
        return ("intent", Envelope("joint_intent", "leader", "b", seq, t, t, payload))

    sent = run_controller(
        monkeypatch,
        controller,
        [
            both_states()[0],
            ("observe_camera", camera_sample(0)),
            lambda: intent(0),
            ("observe_camera", camera_sample(1)),
            lambda: intent(1),
        ],
    )
    assert controller.samples == [("camera", 0), ("camera", 1)]
    assert sent == ["command_follower"] * 2 and controller.state == "following"


def _leader_controller(tree: dict, name: str) -> dict:
    return {**tree["controllers"]["controller"], "type": f"test_followers:{name}"}


def _policy_with_teleop(tree: dict, policy: str, teleop: str) -> None:
    """One follower, driven by a policy that observes the camera, with one leader."""
    inner = _leader_controller(tree, teleop)
    for role, left in (
        ("followers", "left"),
        ("inputs", "left_leader"),
        ("controllers", "left_controller"),
    ):
        del tree[role][left]
    del tree["controllers"]["controller"]
    tree["controllers"]["policy"] = {
        "type": policy,
        "followers": ["follower"],
        "factory": "policies:creep",
        "observe": ["camera"],
        "rate_hz": 10,
        "max_speed": {"follower": 50},
        "command_deadline_ms": 300,
        "teleop": {"by_hand": inner},
    }


@pytest.mark.parametrize(
    ("name", "settings", "message"),
    [
        ("Sweep", {}, r"sweep\.rate_hz: .*Sweep.*update_timed"),
        ("Untimed", {"rate_hz": 50}, r"sweep: Untimed follows no input.*update_timed"),
        ("Sweep", {"rate_hz": 0}, r"sweep\.rate_hz: expected positive"),
    ],
)
def test_a_controller_nothing_would_call_is_refused(tmp_path, name, settings, message):
    tree = sweep_tree(tmp_path, **settings)
    tree["controllers"]["sweep"]["type"] = f"test_followers:{name}"
    with pytest.raises(ValueError, match=message):
        parse_config(tree)


def test_a_timer_is_refused_for_a_controller_that_follows_an_input(tmp_path):
    tree = read_config(dual_mock(tmp_path))
    tree["controllers"]["controller"] = {
        **_leader_controller(tree, "Both"),
        "rate_hz": 50,
    }
    with pytest.raises(ConfigError, match=r"rate_hz: Both .*uses_input = False"):
        parse_config(tree)


@pytest.mark.parametrize(
    ("policy", "teleop", "message"),
    [
        ("policy", "Both", r"policy\.by_hand: Both defines update_timed.*PolicyContr"),
        (
            "test_followers:TimedPolicy",
            "Touch",
            r"policy: TimedPolicy defines update_t",
        ),
    ],
)
def test_a_timer_is_refused_where_a_policy_node_would_not_call_it(
    tmp_path, policy, teleop, message
):
    tree = read_config(dual_mock(tmp_path))
    _policy_with_teleop(tree, policy, teleop)
    with pytest.raises(ConfigError, match=message):
        parse_config(tree)


def test_observed_samples_nobody_would_read_are_refused(tmp_path):
    tree = read_config(dual_mock(tmp_path / "own"))
    tree["controllers"]["controller"] = _leader_controller(tree, "Deaf")
    with pytest.raises(ConfigError, match=r"controller: Deaf observes camera.*observe"):
        parse_config(tree)
    # a controller inside another one gets samples only if its owner passes them on
    tree = read_config(dual_mock(tmp_path / "policy"))
    _policy_with_teleop(tree, "policy", "Touch")
    with pytest.raises(ConfigError, match=r"policy\.by_hand: Touch observes camera"):
        parse_config(tree)
    tree = read_config(dual_mock(tmp_path / "passes"))
    _policy_with_teleop(tree, "test_followers:PassesOn", "Touch")
    policy = parse_config(tree).controllers["policy"]
    policy.observe("camera", camera_sample(3))
    (inner,) = policy.nested()
    assert isinstance(inner, Touch) and inner.samples == [("camera", 3)]
    inner_node = tree["controllers"]["policy"]["teleop"]["by_hand"]
    inner_node["type"] = "test_followers:Deaf"  # passed on, but not taken
    with pytest.raises(ConfigError, match=r"by_hand: Deaf .*not define observe"):
        parse_config(tree)
    inner_node["type"] = "test_followers:Touch"
    tree["controllers"]["policy"]["observe"] = []  # then the owner gets none either
    with pytest.raises(ConfigError, match=r"policy\.by_hand: Touch observes camera"):
        parse_config(tree)


def test_the_in_process_session_refuses_controllers_only_a_node_can_serve(tmp_path):
    """It steps one controller on one input: no timer, and no samples for `observe`."""
    from roboloom.api import InProcessSession

    config = Path("examples/mock").resolve() / "config.yaml"
    for name, message in (
        ("Touch", r"controller: Touch observes camera.*use roboloom\.Session"),
        ("Sweep", r"controller: .*without an input.*use roboloom\.Session"),
    ):
        path = tmp_path / name / "config.yaml"
        shutil.copytree(config.parent, path.parent)
        node = path.parent / "nodes" / "controller.yaml"
        settings = yaml.safe_load(node.read_text())
        if name == "Sweep":
            settings = {
                "followers": ["follower"],
                "rate_hz": 50,
                "command_deadline_ms": 100,
            }
        node.write_text(yaml.safe_dump({**settings, "type": f"test_followers:{name}"}))
        with pytest.raises(ConfigError, match=message):
            InProcessSession.from_yaml(path)


OWN_CONTROLLERS = """
import time

from roboloom.controllers.base import Controller
from roboloom.controllers.joint import JointController


class Counts:
    def __init__(self, *args):
        super().__init__(*args)
        self.samples = self.calls = 0

    def observes(self):
        return ["camera"]

    def observe(self, name, msg):
        self.samples += 1

    def status(self):
        return {**super().status(), "samples": self.samples, "calls": self.calls}


class Sweep(Counts, Controller):
    uses_input = False

    def update(self, intent, views, now_ns=None):
        return {}

    def update_timed(self, views, now_ns=None):
        self.calls += 1
        now = time.monotonic_ns()
        return {
            name: self.command(name, [view.target[0] + 2, *view.target[1:]], now)
            for name, view in views.items()
        }

    def reset(self):
        pass


class Touch(Counts, JointController):
    pass
"""


@pytest.mark.e2e
def test_own_controllers_get_samples_and_ticks_in_mock(tmp_path):
    """One follower follows its leader, the other a controller without an input; both
    controllers read the camera."""
    from roboloom.runtime.session import Session

    path = dual_mock(tmp_path)
    nodes = path.parent / "nodes"
    (path.parent / "own_sweep.py").write_text(OWN_CONTROLLERS)
    touch = yaml.safe_load((nodes / "controller.yaml").read_text())
    touch["type"] = "own_sweep:Touch"
    (nodes / "controller.yaml").write_text(yaml.safe_dump(touch))
    sweep = {
        "type": "own_sweep:Sweep",
        "followers": ["left"],
        "rate_hz": 50,
        "command_deadline_ms": 100,
    }
    (nodes / "left_controller.yaml").write_text(yaml.safe_dump(sweep))
    with Session.launch(path, log_dir=tmp_path / "logs") as s:
        s.wait_ready(30)
        s.record("sweep", 1.5)
        (result,) = s.wait_saves()
        status = s.status()
        root = Path(s.cfg.output)
    assert result.saved and result.metrics["action_valid_rate"] > 0.5, result.metrics
    for name in ("controller", "left_controller"):
        fields = status[name]["fields"]
        assert fields["samples"] > 5 and fields["command_hz"] > 20, fields
    assert status["controller"]["fields"]["state"] == "following"
    fields = status["left_controller"]["fields"]
    assert fields["state"] == "ready" and fields["calls"] > 50, fields
    assert status["left_controller"]["level"] == "ok"
    import pyarrow.parquet as pq

    (table,) = (pq.read_table(f) for f in (root / "data").rglob("*.parquet"))
    action = np.asarray(table["action"].to_pylist())
    assert action[-1, 17] > action[0, 17] + 20  # left.torso_yaw moved on the timer


@pytest.mark.e2e
def test_one_policy_drives_two_followers_in_mock(tmp_path, tests_pythonpath):
    from roboloom.runtime.session import Session

    path = dual_mock(tmp_path)
    tree = policy_tree(tmp_path / "unused")
    (path.parent / "nodes" / "policy.yaml").write_text(
        yaml.safe_dump(tree["controllers"]["policy"])
    )
    recorder = yaml.safe_load((path.parent / "nodes" / "recorder.yaml").read_text())
    for name in ("leader", "left_leader"):
        del recorder["max_age_ms"][name]
    (path.parent / "nodes" / "recorder.yaml").write_text(yaml.safe_dump(recorder))
    config = yaml.safe_load(path.read_text())
    config["inputs"] = {}
    config["controllers"] = {"policy": "nodes/policy.yaml"}
    path.write_text(yaml.safe_dump(config, sort_keys=False))
    with Session.launch(
        path, policy_kwargs={"step": 5.0}, log_dir=tmp_path / "logs"
    ) as s:
        s.wait_ready(30)
        s.record("creep", 1.5)
        (result,) = s.wait_saves()
    assert result.saved, result
    assert result.metrics["action_valid_rate"] > 0.5, result.metrics
    assert max(result.metrics["action_missing_rate"].values()) < 0.5, result.metrics


# -- units ----------------------------------------------------------------------


def test_followers_and_inputs_declare_their_unit():
    from roboloom.inputs.base import JointInput
    from roboloom.robots.base import Follower
    from roboloom.robots.safety import FollowerSafety

    limits = [{"name": "a", "min": 0, "max": 1, "max_speed": 1, "max_jump": 1}]
    with pytest.raises(ValueError, match="declare the unit"):
        Follower("arm", {"limits": limits, "control_hz": 30}, ["a"])
    assert (
        Follower("arm", {"limits": limits, "control_hz": 30, "unit": "rad"}, ["a"]).unit
        == "rad"
    )
    with pytest.raises(ValueError, match="declare the unit"):
        JointInput("leader", {}, ["a"])
    with pytest.raises(ValueError, match="unit"):
        FollowerSafety({"name": "arm", "limits": limits}, None)


def test_count_specific_keys_were_renamed(tmp_path):
    tree = read_config(dual_mock(tmp_path))
    controller = tree["controllers"]["left_controller"]
    controller["max_speed_counts_per_s"] = controller.pop("max_speed")
    with pytest.raises(ConfigError, match="renamed: use max_speed"):
        parse_config(tree)
    tree = policy_tree(tmp_path / "p")
    tree["controllers"]["policy"]["max_speed"] = 50
    with pytest.raises(ValueError, match="one value per follower"):
        parse_config(tree)


def test_a_policy_stops_its_episode_when_a_follower_goes_silent(tmp_path, monkeypatch):
    from roboloom.runtime import node as runtime

    cfg = parse_config(policy_tree(tmp_path))
    policy = cfg.controllers["policy"]
    policy.cfg["follower_timeout_ms"] = 1
    stops = []
    monkeypatch.setattr(policy, "load", lambda *a: setattr(policy, "state", "ready"))
    monkeypatch.setattr(policy, "stop", lambda *a: stops.append(True))
    monkeypatch.setattr(policy, "tick", dict)
    policy.running = True
    real = runtime.time.monotonic_ns
    offset = {"ns": 0}
    monkeypatch.setattr(runtime.time, "monotonic_ns", lambda: real() + offset["ns"])

    def later():
        offset["ns"] = 10_000_000
        return ("tick", None)

    quit = Envelope("session", "session", "b", 0, 0, 0, {"command": "quit"})
    events = iter(
        [
            ("state_follower", follower_state("follower", [2000.0] * 17)),
            ("state_left", follower_state("left", [1000.0] * 17)),
            later,
            ("session", quit),
        ]
    )

    def event(node):
        item = next(events)
        return item() if callable(item) else item

    monkeypatch.setattr(runtime, "_event", event)

    class Node:
        def send_output(self, output, value):
            pass

    runtime._policy(Node(), policy)
    assert stops == [True]


def test_a_policy_node_warms_followers_and_waits_for_post_warmup_state(
    tmp_path, monkeypatch
):
    import threading

    from roboloom.runtime import node as runtime

    cfg = parse_config(policy_tree(tmp_path))
    policy = cfg.controllers["policy"]
    clock = {"ns": 1_000_000_000}
    monkeypatch.setattr(runtime.time, "monotonic_ns", lambda: clock["ns"])

    def state(name: str, at_ns: int) -> Envelope:
        payload = {"positions": [1000.0] * 17, "target": [1000.0] * 17, "mode": "HOLD"}
        return Envelope("follower_state", name, "boot", 0, at_ns, at_ns, payload)

    sent_commands: list[str] = []
    statuses: list[dict] = []

    class Node:
        def send_output(self, output, value):
            if output == "status":
                statuses.append(Envelope.decode(value).payload["fields"])
            else:
                sent_commands.append(output)

    first_seen = threading.Event()
    load_finished = threading.Event()
    step = {"n": 0}
    events = iter(
        [
            ("state_follower", state("follower", 1_000_000_000)),  # sent during load()
            (
                "state_left",
                state("left", 1_100_000_000),
            ),  # sent in main loop -> warming
            # follower ticks back only 10 ms after warm_sent (1_100 ms): still warming
            ("state_follower", state("follower", 1_110_000_000)),
            # both tick back past WARMUP_SETTLE_NS -> ready
            (
                "state_follower",
                state("follower", 1_100_000_000 + runtime.WARMUP_SETTLE_NS),
            ),
            ("state_left", state("left", 1_200_000_000 + runtime.WARMUP_SETTLE_NS)),
            (
                "session",
                Envelope("session", "session", "b", 0, 0, 0, {"command": "quit"}),
            ),
        ]
    )

    def event(node):
        if step["n"] == 1:
            first_seen.set()
            assert load_finished.wait(5)
        step["n"] += 1
        clock["ns"] += 100_000_000
        return next(events)

    def load(*_args):
        assert first_seen.wait(5)
        policy.state = "ready"
        load_finished.set()

    monkeypatch.setattr(runtime, "_event", event)
    monkeypatch.setattr(policy, "load", load)
    runtime._policy(Node(), policy)

    assert sent_commands == ["command_follower", "command_left"]
    assert statuses[0]["state"] == "warming"
    assert "left" in statuses[0]["waiting_state"]
    assert statuses[-1]["state"] == "ready"
    assert "waiting_state" not in statuses[-1]


def test_a_slow_sync_inference_drains_events_and_waits_before_declaring_silent(
    tmp_path, monkeypatch
):
    from roboloom.runtime import node as runtime

    cfg = parse_config(policy_tree(tmp_path))
    policy = cfg.controllers["policy"]
    policy.cfg["follower_timeout_ms"] = 50
    clock = {"ns": 1_000_000_000}
    monkeypatch.setattr(runtime.time, "monotonic_ns", lambda: clock["ns"])

    def raw_state(name: str) -> dict:
        t = clock["ns"]
        payload = {"positions": [1000.0] * 17, "target": [1000.0] * 17, "mode": "HOLD"}
        return {
            "type": "INPUT",
            "id": f"state_{name}",
            "value": Envelope(
                "follower_state", name, "boot", 0, t, t, payload
            ).encode(),
        }

    def raw_tick() -> dict:
        return {"type": "INPUT", "id": "tick", "value": b""}

    resets: list[bool] = []
    ticks: list[int] = []
    statuses: list[dict] = []

    def slow_tick() -> dict:
        ticks.append(clock["ns"])
        # Blocks 80 ms (> follower_timeout_ms 50 ms) in synchronous infer()
        clock["ns"] += 80_000_000
        return {}

    monkeypatch.setattr(policy, "load", lambda *a: setattr(policy, "state", "ready"))
    monkeypatch.setattr(policy, "tick", slow_tick)
    monkeypatch.setattr(policy, "reset", lambda *a: resets.append(True))
    policy.running = True

    class Node:
        def __init__(self) -> None:
            self.step = 0
            self.drained: list[dict] = []

        def next(self, timeout=0.1):
            self.step += 1
            if self.step == 1:
                return raw_state("follower")
            if self.step == 2:
                return raw_state("left")
            if self.step == 3:
                return raw_tick()  # triggers slow_tick #1 (+80 ms)
            if self.step == 4:
                # Backlog while slow_tick #1 blocked: extra ticks + fresh states
                self.drained = [
                    raw_tick(),
                    raw_tick(),
                    raw_state("follower"),
                    raw_state("left"),
                    raw_tick(),
                ]
                return raw_tick()  # drained states arrive before tick #2 (+80 ms)
            if self.step == 5:
                # 10 ms after slow_tick #2, state is 90 ms old (> 50 ms), but only
                # 10 ms elapsed since slow_tick #2 ended -> hold, do not reset yet
                clock["ns"] += 10_000_000
                return raw_tick()
            if self.step == 6:
                # Still silent past follower_timeout_ms (50 ms) and status period -> reset
                clock["ns"] += 100_000_000
                return raw_tick()
            return {
                "type": "INPUT",
                "id": "session",
                "value": Envelope(
                    "session", "session", "b", 0, 0, 0, {"command": "quit"}
                ).encode(),
            }

        def drain(self):
            out, self.drained = self.drained, []
            return out

        def send_output(self, output, value):
            if output == "status":
                statuses.append(Envelope.decode(value).payload["fields"])

    runtime._policy(Node(), policy)
    # Backlog collapsed to 1 tick after slow_tick #1; step 5 held without calling tick()
    assert len(ticks) == 2
    assert len(resets) == 1
    assert statuses[-1]["stopped_by"] == "follower silent"
