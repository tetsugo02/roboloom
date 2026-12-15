"""Align the leader to held follower targets before manual pickup."""

from __future__ import annotations

import time
from copy import deepcopy
from dataclasses import replace

import pytest
from conftest import rakuda2_tree
from test_control_laws import GRAVITY, FlatGravity
from test_homing import SECOND, leader_device
from test_policy_takeover import Plus

from roboloom.config import parse_config
from roboloom.control.device import HOME_SETTLE_S, JointDevice, build_laws, parse_groups
from roboloom.control.takeover import TakeoverSync
from roboloom.controllers.joint import JointController
from roboloom.controllers.policy import PolicyController
from roboloom.core.protocol import Envelope, Publisher
from roboloom.drivers.mock import MockBus
from roboloom.errors import ConfigError
from roboloom.inputs.base import SYNC_CANCEL_COMMANDS, ActuatedReader
from roboloom.runtime import node as runtime
from roboloom.runtime.flow import build_flow

SYNC = {"max_speed": 400, "settle_tolerance": 10, "timeout_s": 5}
TRIGGERS = {"triggers": True}
LOCKED = "torso_yaw"
OTHER = "head_yaw"
HELD = "head_pitch"
GRIP = "r_arm_grip"
FREE = "r_arm_sh_pitch1"


def tree(*, sync=True, current=False):
    cfg = rakuda2_tree(["policy", "policy_teleop"])
    cfg["settings"]["mode"] = "mock"
    policy = cfg["controllers"]["policy"]
    if sync:
        policy["teleop_sync"] = dict(SYNC)
    policy["teleop_hold"] = True
    policy["hold"] = [f"follower.{HELD}"]
    leader = cfg["inputs"]["leader"]
    if current:
        del leader["registers"]["operating_mode"]
        leader["control"][0] = {
            "group": "body",
            "law": "impedance",
            "joints": [LOCKED, OTHER, HELD],
            "kp": 0,
            "max_current_mA": 100,
            "max_velocity": 1000,
            "range": [[0, 4095]] * 3,
            "homing": {"kp_mA_per_count": 1, "max_mA": 20},
        }
    else:
        leader["control"][0]["law"] = "position"
    names = [limit["name"] for limit in cfg["followers"]["follower"]["limits"]]
    mapping = [
        {"leader": name, "follower": name, "sign": 1, "offset": 0, "scale": 1}
        for name in names
    ]
    mapping[names.index(LOCKED)].update(sign=-1, offset=6200, scale=2)
    policy["teleop"]["controller"]["joints"] = mapping
    policy["teleop"]["controller"]["alignment_tolerance"] = 20
    return cfg


def takeover(cfg):
    policy = cfg.controllers["policy"]
    assert isinstance(policy, PolicyController)
    joint = policy.teleop["controller"]
    assert isinstance(joint, JointController)
    held = [2100.0] * len(joint.follower.joint_names)
    now = time.monotonic_ns()
    policy.observe(
        "follower",
        Envelope(
            "follower_state",
            "follower",
            "boot",
            0,
            now,
            now,
            {"positions": [2048.0] * len(held), "target": held, "mode": "ACTIVE"},
        ),
    )
    return policy, joint, held


def intent(joint, seq, now, mapped):
    pose = joint.leader_pose(mapped)
    return Envelope(
        "joint_intent",
        "leader",
        "boot",
        seq,
        now,
        now,
        {"positions": [pose[j] for j in joint.source_joints]},
    )


@pytest.mark.parametrize("enabled", [False, True])
def test_sync_flow_and_disabled_takeover(enabled):
    cfg = parse_config(tree(sync=enabled))
    nodes = {n["id"]: n for n in build_flow(cfg)["nodes"]}
    assert ("sync" in nodes["policy"]["outputs"]) is enabled
    assert nodes["leader"]["inputs"].get("sync") == (
        {"source": "policy/sync", "queue_size": 1, "queue_policy": "drop_oldest"}
        if enabled
        else None
    )
    policy, joint, _ = takeover(cfg)
    requests = policy.begin_teleop()
    assert joint.state == ("syncing" if enabled else "picking_up")
    if not enabled:
        assert requests is None
        assert joint.pickup is not None and "syncing" not in policy.status()


@pytest.mark.parametrize(
    ("key", "value", "match"),
    [
        ("unknown", True, "unknown keys unknown"),
        ("max_speed", 0, r"teleop_sync.max_speed: expected positive"),
        ("settle_tolerance", -1, r"teleop_sync.settle_tolerance: expected positive"),
        ("timeout_s", float("nan"), r"teleop_sync.timeout_s: expected positive"),
    ],
)
def test_sync_settings_are_checked(key, value, match):
    cfg = tree()
    cfg["controllers"]["policy"]["teleop_sync"][key] = value
    with pytest.raises(ConfigError, match=match):
        parse_config(cfg)


def test_sync_requires_joint_teleop():
    cfg = tree()
    policy = cfg["controllers"]["policy"]
    policy["teleop_hold"] = False
    teleop = policy.pop("teleop")
    with pytest.raises(ConfigError, match="teleop_sync needs teleop"):
        parse_config(deepcopy(cfg))
    policy["teleop"] = teleop
    teleop["controller"]["type"] = "pose_ik"
    with pytest.raises(
        ConfigError, match=r"teleop_sync: teleop.controller needs a joint"
    ):
        parse_config(cfg)


def test_only_selected_current_groups_need_homing():
    cfg = tree(current=True)
    leader = cfg["inputs"]["leader"]
    del leader["control"][0]["homing"]
    with pytest.raises(
        ConfigError, match=r"teleop_sync: leader leader.*group body needs homing"
    ):
        parse_config(deepcopy(cfg))
    cfg["controllers"]["policy"]["hold"].extend(
        [f"follower.{LOCKED}", f"follower.{OTHER}"]
    )
    _, joint, _ = takeover(parse_config(deepcopy(cfg)))
    assert joint.sync_indices == ()  # no move, all active joints are excluded
    cfg["controllers"]["policy"]["hold"].clear()
    leader["control"][0]["homing"] = {"kp_mA_per_count": 1, "max_mA": 20}
    _, joint, _ = takeover(parse_config(cfg))
    assert joint.sync_indices == (0, 1, 2)


def test_policy_sends_inverse_held_goal_on_each_takeover():
    policy, joint, _ = takeover(parse_config(tree()))
    first = policy.begin_teleop()["leader"]
    assert first.kind == "sync"
    assert first.payload == {
        "joints": [LOCKED, OTHER],
        "goal": [2050.0, 2100.0],  # (6200 - 2100) / 2 and the unscaled held target
        "max_speed": 400,
        "timeout_s": 5,
    }
    assert not {GRIP, HELD, FREE}.intersection(first.payload["joints"])
    # The policy's runtime options can change which joints are held.
    policy.configure(1, [f"follower.{LOCKED}"], 1)
    second = policy.begin_teleop()["leader"]
    assert second.seq > first.seq
    assert set(second.payload["joints"]) == {HELD, OTHER}
    assert joint.status()["state"] == "syncing"


def test_episode_takeover_sends_sync_and_can_hand_back_while_syncing():
    policy, joint, _ = takeover(parse_config(tree()))
    policy.policy = Plus()
    policy.start("task")
    assert policy.begin_teleop()["leader"].kind == "sync"
    assert joint.state == "syncing"
    assert policy.episode["interventions"] == 1 and policy.tick() == {}
    policy.resume_policy()
    assert policy.control == "policy" and policy.policy.resets == 2
    policy.stop()


def test_each_leader_has_its_own_latest_queue():
    raw = tree()
    raw["followers"]["right"] = deepcopy(raw["followers"]["follower"])
    raw["inputs"]["right_leader"] = deepcopy(raw["inputs"]["leader"])
    raw["followers"]["right"]["port"] = "/dev/right_follower"
    raw["inputs"]["right_leader"]["port"] = "/dev/right_leader"
    ages = raw["recorder"]["max_age_ms"]
    ages.update(right=ages["follower"], right_leader=ages["leader"])
    policy_config = raw["controllers"]["policy"]
    policy_config["followers"].append("right")
    policy_config["max_speed"]["right"] = policy_config["max_speed"]["follower"]
    right = deepcopy(policy_config["teleop"]["controller"])
    right.update(input="right_leader", followers=["right"])
    policy_config["teleop"]["right"] = right
    cfg = parse_config(raw)
    nodes = {n["id"]: n for n in build_flow(cfg)["nodes"]}
    assert nodes["leader"]["inputs"]["sync"]["source"] == "policy/sync"
    assert (
        nodes["right_leader"]["inputs"]["sync"]["source"] == "policy/sync_right_leader"
    )

    policy, _, _ = takeover(cfg)
    status = policy.latest["follower"].payload
    right_state = Publisher("right").make(
        "follower_state", {**status, "target": [2200.0] * len(status["target"])}
    )
    policy.observe("right", right_state)
    requests = policy.begin_teleop()
    assert requests["leader"].payload["goal"] == [2050.0, 2100.0]
    assert requests["right_leader"].payload["goal"] == [2000.0, 2200.0, 2200.0]


def test_policy_node_routes_sync_and_input_drops_a_cancelled_request(monkeypatch):
    cfg = parse_config(tree())
    policy, _, _ = takeover(cfg)
    session = Publisher("session")
    take = session.make("session", {"command": "teleop"})
    quit = session.make("session", {"command": "quit"})
    events = iter([("session", take), ("session", quit)])
    monkeypatch.setattr(runtime, "_prepare", lambda *args, **kwargs: True)
    monkeypatch.setattr(runtime, "_event", lambda node: next(events))
    sent = {}
    monkeypatch.setattr(
        runtime, "_send", lambda node, port, msg: sent.update({port: msg})
    )
    runtime._policy(object(), policy)
    sync = sent["sync"]
    assert sync.kind == "sync" and sync.t_capture_ns == take.t_ready_ns
    assert sync.payload["joints"] == [LOCKED, OTHER]

    leader = cfg.inputs["leader"]
    reader = leader.open(mock=True, dataset_fps=cfg.dataset_fps)
    monkeypatch.setattr(leader, "open", lambda *args: reader)
    seen = []
    on_sync = reader.on_sync

    def receive(msg):
        on_sync(msg)
        seen.append(msg)
        assert reader.status()["home"] == "takeover_sync"

    monkeypatch.setattr(reader, "on_sync", receive)
    stop = session.make("session", {"command": "stop_teleop"})
    take_again = session.make("session", {"command": "teleop"})
    new_sync = policy.begin_teleop(take_again.t_ready_ns)["leader"]
    events = iter(
        [("session", stop), ("sync", sync), ("sync", new_sync), ("session", quit)]
    )
    runtime._source(object(), leader, cfg, "input")
    assert seen == [new_sync]


def test_follower_holds_until_all_synced_joints_settle_then_picks_up(monkeypatch):
    policy, joint, held = takeover(parse_config(tree()))
    policy.begin_teleop()
    names = joint.follower.joint_names
    locked, other, grip, free = (names.index(j) for j in (LOCKED, OTHER, GRIP, FREE))
    mapped = list(held)
    mapped[other], mapped[grip], mapped[free] = 2050, 2300, 2200
    for seq, locked_value in enumerate([2089, 2095, 2112]):
        mapped[locked] = (
            locked_value  # enters pickup tolerance and crosses while syncing
        )
        sample = intent(joint, seq, time.monotonic_ns(), mapped)
        command = policy.teleop_update("leader", sample)["follower"]
        assert command.payload["positions"] == held
        assert command.payload["intervention"] is False
        assert joint.pickup is None
        assert policy.status()["teleop_state"] == "syncing"
        assert policy.status()["syncing"][OTHER] == -50

    mapped[locked], mapped[other] = 2109, 2100
    t0 = time.monotonic_ns()
    monkeypatch.setattr(time, "monotonic_ns", lambda: t0)
    command = policy.teleop_update("leader", intent(joint, 3, t0, mapped))["follower"]
    # within the tolerance, but not yet for settle_s (0.3 s by default)
    assert command.payload["intervention"] is False and joint.state == "syncing"
    later = t0 + 3 * SECOND // 10
    monkeypatch.setattr(time, "monotonic_ns", lambda: later)
    sample = intent(joint, 4, later, mapped)
    command = policy.teleop_update("leader", sample)["follower"]
    assert command.payload["intervention"] is True
    assert joint.state == "picking_up"
    assert joint.status()["pickup"] == {GRIP: 200.0, FREE: 100.0}
    assert command.payload["positions"][grip] == held[grip]

    mapped[grip], mapped[free] = 2070, 2070  # cross held without entering tolerance
    now = later + SECOND // 10
    monkeypatch.setattr(time, "monotonic_ns", lambda: now)
    command = joint.step(intent(joint, 5, now, mapped), held, now)
    assert joint.state == "following"
    assert command.payload["positions"][grip] == 2070


def test_teleop_hold_stays_fixed_after_sync_and_blended_pickup(monkeypatch):
    cfg = tree()
    raw_policy = cfg["controllers"]["policy"]
    raw_policy["teleop_sync"]["settle_s"] = 0
    raw_policy["teleop"]["controller"]["pickup_blend_s"] = 0.4
    policy, joint, held = takeover(parse_config(cfg))
    policy.begin_teleop()
    mapped = list(held)
    fixed = joint.follower.joint_names.index(HELD)
    mapped[fixed] += 100
    mapped[joint.follower.joint_names.index(LOCKED)] += 9
    now = time.monotonic_ns()
    monkeypatch.setattr(time, "monotonic_ns", lambda: now)
    command = policy.teleop_update("leader", intent(joint, 0, now, mapped))["follower"]
    assert joint.state == "picking_up" and command.payload["positions"] == held

    now += SECOND // 2
    command = policy.teleop_update("leader", intent(joint, 1, now, mapped))["follower"]
    mapped[fixed] = held[fixed]
    assert joint.state == "following" and command.payload["positions"] == mapped


def test_stale_input_holds_and_timeout_starts_a_fresh_pickup(monkeypatch):
    policy, joint, held = takeover(parse_config(tree()))
    policy.begin_teleop()
    now = time.monotonic_ns()
    mapped = [2200.0] * len(held)
    assert joint.step(intent(joint, 0, now - SECOND, mapped), held, now) is None
    assert joint.state == "input_stale" and joint.aligned
    later = now + 5 * SECOND
    monkeypatch.setattr(time, "monotonic_ns", lambda: later)
    command = joint.step(intent(joint, 1, later, mapped), held, later)
    assert command.payload["positions"] == held
    assert joint.state == "picking_up" and joint.status()["sync_timeout"] is True
    assert policy.status()["sync_timeout"] is True
    policy.begin_teleop()
    assert "sync_timeout" not in policy.status()


def request(**updates):
    payload = {"joints": ["a", "c"], "goal": [2200.0, 2300.0], "max_speed": 400}
    return Publisher("policy").make("sync", {**payload, **updates})


@pytest.mark.parametrize(
    "command", ["start", "policy", "stop_teleop", "stop", "estop", "release", "quit"]
)
def test_actuated_input_moves_and_session_cancels(command):
    device, bus = leader_device()
    reader = ActuatedReader(device)
    reader.on_sync(request())
    assert device.home is not None
    assert device.home.trajectory.goal == [2200.0, 2300.0]
    assert device.home.tolerance == 1.0 and not bus.torque[3]
    assert reader.status()["home"] == "takeover_sync"
    assert reader.status()["home_state"] == "moving"
    reader.on_session(command)
    assert device.home is None and "home" not in reader.status()
    if device.enabled:
        reader.read()
        assert bus.values[2] == 2048.0  # cancelling never sends the final position goal
    else:
        assert not any(bus.torque)


@pytest.mark.parametrize(
    ("updates", "reason"),
    [
        ({"joints": [{}]}, "sync.joints"),
        ({"joints": ["a", "a"]}, "sync.joints"),
        ({"joints": ["a", "d"]}, "cannot move joints"),
        ({"goal": [1, float("inf")]}, "finite value"),
        ({"goal": [True, 2200]}, "finite value"),
        ({"goal": [1]}, "one finite value per joint"),
        ({"max_speed": 0}, "sync.max_speed"),
        ({"timeout_s": -1}, "sync.timeout_s"),
    ],
)
def test_actuated_input_rejects_malformed_sync(updates, reason):
    device, _ = leader_device()
    reader = ActuatedReader(device)
    reader.on_sync(request(**updates))
    assert device.home is None and reason in reader.status()["sync_rejected"]


def test_actuated_input_rejects_wrong_kind_and_disabled_torque():
    device, _ = leader_device()
    reader = ActuatedReader(device)
    reader.on_sync(Publisher("policy").make("feedback", {}))
    assert "unexpected message kind" in reader.status()["sync_rejected"]
    reader.on_session("release")
    reader.on_sync(request())
    assert (
        device.home is None and "torque is disabled" in reader.status()["sync_rejected"]
    )


def test_actuated_input_cancels_a_move_at_the_timeout(monkeypatch):
    device, bus = leader_device()
    reader = ActuatedReader(device)
    msg = request(max_speed=1, timeout_s=1)
    reader.on_sync(msg)
    monkeypatch.setattr(time, "monotonic_ns", lambda: msg.t_ready_ns + SECOND)
    reader.read()
    assert device.home is None and bus.values[2] == 2048


# -- a stronger spring for the takeover move (kp_mA_per_count, max_mA) --------------


def test_sync_spring_settings_go_together_and_are_checked():
    cfg = tree(current=True)
    options = {"kp_mA_per_count": 2.0}
    cfg["controllers"]["policy"]["teleop_sync"]["leader"] = options
    with pytest.raises(ConfigError, match="go together"):
        parse_config(cfg)
    options["max_mA"] = 0
    with pytest.raises(ConfigError, match=r"sync.leader.max_mA: expected positive"):
        parse_config(cfg)


def test_policy_sends_the_sync_spring_only_when_set():
    cfg = tree(current=True)
    options = {"kp_mA_per_count": 2.0, "max_mA": 60}
    cfg["controllers"]["policy"]["teleop_sync"]["leader"] = options
    policy, _, _ = takeover(parse_config(cfg))
    assert policy.begin_teleop()["leader"].payload["leader"] == options


def test_actuated_input_uses_the_sync_spring_capped_by_the_law():
    device, bus = leader_device()
    reader = ActuatedReader(device)
    reader.on_sync(
        request(
            joints=["a", "b"],
            goal=[3048.0, 1048.0],
            leader={"kp_mA_per_count": 2.0, "max_mA": 25},
        )
    )
    assert device.home is not None and "sync_rejected" not in reader.status()
    assert device.home.springs == {0: (2.0, 25, 80, 0.0), 1: (2.0, 25, 80, 0.0)}
    t0 = device.home.since_ns
    device.read_state()
    device.command(None, t0 + int(device.home.trajectory.duration_s * SECOND))
    # FlatGravity gives b -50 mA; the sync spring adds 25 (homing would add 20);
    # a's 100 + 25 stays at the law's 80 mA cap
    assert bus.goal_current[1] == pytest.approx(-50 - 25)
    assert bus.goal_current[0] == pytest.approx(80)


@pytest.mark.parametrize(
    ("options", "reason"),
    [
        ({"kp_mA_per_count": 1.0}, "go together"),
        ({"kp_mA_per_count": 0, "max_mA": 5}, "kp_mA_per_count"),
        ({"kp_mA_per_count": 1, "max_mA": -5}, "max_mA"),
    ],
)
def test_actuated_input_rejects_a_bad_sync_spring(options, reason):
    device, _ = leader_device()
    reader = ActuatedReader(device)
    reader.on_sync(request(leader=options))
    assert device.home is None and reason in reader.status()["sync_rejected"]


def test_a_leader_swinging_through_the_held_pose_does_not_start_the_pickup(monkeypatch):
    policy, joint, held = takeover(parse_config(tree()))
    policy.begin_teleop()
    names = joint.follower.joint_names
    other = names.index(OTHER)
    t0 = time.monotonic_ns()
    for k, value in enumerate([2100, 2160, 2100, 2100]):  # in, out (overshoot), in, in
        now = t0 + k * 2 * SECOND // 10
        monkeypatch.setattr(time, "monotonic_ns", lambda now=now: now)
        mapped = list(held)
        mapped[other] = value
        joint.step(intent(joint, k, now, mapped), held, now)
        # 0.2 s steps: the swing out restarts the settle clock, so 0.6 s after the
        # start the leader has been within the tolerance for only 0.2 s
        assert joint.state == "syncing", k
    now = t0 + 10 * SECOND // 10
    monkeypatch.setattr(time, "monotonic_ns", lambda: now)
    joint.step(intent(joint, 9, now, list(held)), held, now)
    assert joint.state in ("picking_up", "following")


def test_sync_settle_time_is_checked():
    cfg = tree()
    cfg["controllers"]["policy"]["teleop_sync"]["settle_s"] = float("nan")
    with pytest.raises(ConfigError, match=r"teleop_sync.settle_s"):
        parse_config(cfg)


def test_policy_sends_damping_and_the_input_damps_the_sync_springs():
    cfg = tree(current=True)
    options = {"kd_mA_per_count_s": 0.1}
    cfg["controllers"]["policy"]["teleop_sync"]["leader"] = options
    policy, _, _ = takeover(parse_config(cfg))
    assert policy.begin_teleop()["leader"].payload["leader"] == options
    device, bus = leader_device()
    reader = ActuatedReader(device)
    reader.on_sync(request(joints=["a", "b"], goal=[2048.0, 2048.0], leader=options))
    assert device.home is not None and device.home.springs[1][3] == 0.1
    # at rest at the goal (zero reference velocity), b moving at +100 counts/s:
    # the damping adds -0.1 * 100 = -10 mA to what the same instant gives at rest
    when = device.home.since_ns + SECOND // 10
    device.state = replace(device.state, velocities=[0.0, 0.0, 0.0, 0.0])
    device.command(None, when)
    still = bus.goal_current[1]
    device.state = replace(device.state, velocities=[0.0, 100.0, 0.0, 0.0])
    device.command(None, when)
    assert bus.goal_current[1] - still == pytest.approx(-10)
    reader.on_sync(request(leader={"kd_mA_per_count_s": -1}))
    assert "sync.leader.kd_mA_per_count_s" in reader.status()["sync_rejected"]


# -- hold the leader at the synced pose before the pickup (hold_s) --------------------


@pytest.mark.parametrize(
    ("key", "value", "match"),
    [
        ("hold_s", -1, r"teleop_sync.hold_s: expected a finite number >= 0"),
        ("hold_s", float("nan"), r"teleop_sync.hold_s: expected a finite number >= 0"),
        ("hold_s", True, r"teleop_sync.hold_s: expected a finite number >= 0"),
    ],
)
def test_sync_hold_settings_are_checked(key, value, match):
    cfg = tree()
    cfg["controllers"]["policy"]["teleop_sync"][key] = value
    with pytest.raises(ConfigError, match=match):
        parse_config(cfg)


def test_sync_hold_defaults_to_no_hold():
    cfg = tree()
    cfg["controllers"]["policy"]["teleop_sync"]["hold_s"] = 0
    policy, joint, _ = takeover(parse_config(cfg))
    assert joint.sync_hold_s == 0.0
    payload = policy.begin_teleop()["leader"].payload
    assert not {"hold", "settle_s", "hold_s"} & set(payload)
    assert policy.take_sync_releases() == {}


def test_policy_sends_hold_only_when_set():
    cfg = tree()
    cfg["controllers"]["policy"]["teleop_sync"]["hold_s"] = 2.0
    policy, joint, _ = takeover(parse_config(cfg))
    assert joint.sync_hold_s == 2.0
    payload = policy.begin_teleop()["leader"].payload
    assert payload["hold"] is True
    assert payload["settle_s"] == 0.3 and payload["hold_s"] == 2.0
    assert policy.take_sync_releases() == {}  # still syncing


def test_hold_keeps_syncing_after_settle_then_releases_once(monkeypatch):
    cfg = tree()
    cfg["controllers"]["policy"]["teleop_sync"].update(hold_s=2.0, timeout_s=1)
    policy, joint, held = takeover(parse_config(cfg))
    policy.begin_teleop()
    t0 = time.monotonic_ns()
    monkeypatch.setattr(time, "monotonic_ns", lambda: t0)
    command = policy.teleop_update("leader", intent(joint, 0, t0, list(held)))[
        "follower"
    ]
    assert command.payload["intervention"] is False and joint.state == "syncing"
    assert "sync_hold_s" not in joint.status()  # settling, not holding yet
    # settled (0.3 s) and holding: past timeout_s, but the hold runs to its end
    for seq, elapsed in enumerate([0.5, 1.5], start=1):
        now = t0 + int(elapsed * SECOND)
        monkeypatch.setattr(time, "monotonic_ns", lambda now=now: now)
        command = policy.teleop_update("leader", intent(joint, seq, now, list(held)))[
            "follower"
        ]
        assert command.payload["positions"] == held
        assert command.payload["intervention"] is False and joint.state == "syncing"
        assert joint.status()["syncing"] == {}
        assert policy.take_sync_releases() == {}
    assert joint.status()["sync_hold_s"] == pytest.approx(0.8, abs=0.05)
    assert policy.status()["sync_hold_s"] == pytest.approx(0.8, abs=0.05)
    now = t0 + int(2.4 * SECOND)  # settle_s + hold_s over: the pickup starts
    monkeypatch.setattr(time, "monotonic_ns", lambda: now)
    command = policy.teleop_update("leader", intent(joint, 3, now, list(held)))[
        "follower"
    ]
    assert command.payload["intervention"] is True
    assert joint.state in ("picking_up", "following")  # the leader is at the held pose
    assert "sync_hold_s" not in joint.status()
    releases = policy.take_sync_releases()
    assert set(releases) == {"leader"}
    assert releases["leader"].kind == "sync"
    assert releases["leader"].payload == {"release": True}
    assert releases["leader"].t_capture_ns == now  # a cancelled earlier sync keeps it
    assert policy.take_sync_releases() == {}  # one release only


def test_leaving_the_tolerance_during_the_hold_restarts_the_settle(monkeypatch):
    cfg = tree()
    cfg["controllers"]["policy"]["teleop_sync"]["hold_s"] = 2.0
    policy, joint, held = takeover(parse_config(cfg))
    policy.begin_teleop()
    other = joint.follower.joint_names.index(OTHER)
    t0 = time.monotonic_ns()
    monkeypatch.setattr(time, "monotonic_ns", lambda: t0)
    joint.step(intent(joint, 0, t0, list(held)), held, t0)
    now = t0 + SECOND  # settled and 0.7 s into the hold
    monkeypatch.setattr(time, "monotonic_ns", lambda: now)
    mapped = list(held)
    mapped[other] = held[other] + 100  # outside settle_tolerance (10)
    command = joint.step(intent(joint, 1, now, mapped), held, now)
    assert command.payload["positions"] == held and joint.state == "syncing"
    assert "sync_hold_s" not in joint.status()
    assert policy.take_sync_releases() == {}
    now = t0 + 12 * SECOND // 10  # back within the tolerance: the settle restarts
    monkeypatch.setattr(time, "monotonic_ns", lambda: now)
    assert joint.step(intent(joint, 2, now, list(held)), held, now) is not None
    assert joint.state == "syncing"
    now = t0 + 34 * SECOND // 10  # 2.2 s back in: settle + hold (2.3 s) not over
    monkeypatch.setattr(time, "monotonic_ns", lambda: now)
    command = joint.step(intent(joint, 3, now, list(held)), held, now)
    assert command.payload["intervention"] is False and joint.state == "syncing"
    now = t0 + 36 * SECOND // 10
    monkeypatch.setattr(time, "monotonic_ns", lambda: now)
    command = joint.step(intent(joint, 4, now, list(held)), held, now)
    assert command.payload["intervention"] is True
    assert joint.state in ("picking_up", "following")
    assert set(policy.take_sync_releases()) == {"leader"}


def test_release_waits_for_every_controller_sharing_the_input(monkeypatch):
    raw = tree()
    raw["followers"]["right"] = deepcopy(raw["followers"]["follower"])
    raw["followers"]["right"]["port"] = "/dev/right_follower"
    raw["recorder"]["max_age_ms"]["right"] = raw["recorder"]["max_age_ms"]["follower"]
    policy_config = raw["controllers"]["policy"]
    policy_config["followers"].append("right")
    policy_config["max_speed"]["right"] = policy_config["max_speed"]["follower"]
    right = deepcopy(policy_config["teleop"]["controller"])
    right.update(followers=["right"])  # the same leader input
    policy_config["teleop"]["right"] = right
    policy_config["teleop_sync"]["hold_s"] = 1.0
    cfg = parse_config(raw)
    policy, joint, held = takeover(cfg)
    right_joint = policy.teleop["right"]
    assert isinstance(right_joint, JointController)
    policy.observe(
        "right",
        Publisher("right").make(
            "follower_state", dict(policy.latest["follower"].payload)
        ),
    )
    right_state = policy.latest["right"]
    different = replace(
        right_state, payload={**right_state.payload, "target": [2200.0] * len(held)}
    )
    policy.observe("right", different)
    with pytest.raises(RuntimeError, match=rf"leader.{LOCKED}: conflicting sync goals"):
        policy.begin_teleop()
    assert not joint.sync_active and not right_joint.sync_active

    policy.observe("right", right_state)
    policy.begin_teleop()
    t0 = time.monotonic_ns()
    monkeypatch.setattr(time, "monotonic_ns", lambda: t0)
    joint.step(intent(joint, 0, t0, list(held)), held, t0)
    now = t0 + 2 * SECOND  # settle (0.3 s) + hold (1 s) over for the first controller
    monkeypatch.setattr(time, "monotonic_ns", lambda: now)
    command = joint.step(intent(joint, 1, now, list(held)), held, now)
    assert command.payload["intervention"] is True
    assert policy.take_sync_releases() == {}  # right is still syncing
    right_joint.step(intent(right_joint, 0, now, list(held)), held, now)
    assert right_joint.state == "syncing"
    later = now + 2 * SECOND
    monkeypatch.setattr(time, "monotonic_ns", lambda: later)
    right_joint.step(intent(right_joint, 1, later, list(held)), held, later)
    assert right_joint.state in ("picking_up", "following")
    releases = policy.take_sync_releases()
    assert set(releases) == {"leader"}
    assert releases["leader"].payload == {"release": True}
    assert policy.take_sync_releases() == {}


def test_policy_node_sends_the_release_after_teleop_update(monkeypatch):
    cfg = tree()
    cfg["controllers"]["policy"]["teleop_sync"].update(hold_s=1.0, settle_s=0)
    policy, joint, held = takeover(parse_config(cfg))
    session = Publisher("session")
    take = session.make("session", {"command": "teleop"})
    quit = session.make("session", {"command": "quit"})
    monkeypatch.setattr(runtime, "_prepare", lambda *args, **kwargs: True)
    sent = {}
    monkeypatch.setattr(
        runtime, "_send", lambda node, port, msg: sent.update({port: msg})
    )
    t0 = time.monotonic_ns()
    monkeypatch.setattr(time, "monotonic_ns", lambda: t0)
    events = iter([("session", take), ("session", quit)])
    monkeypatch.setattr(runtime, "_event", lambda node: next(events))
    runtime._policy(object(), policy)
    assert sent["sync"].payload["hold"] is True
    # drive the controller through the hold to the pickup (the settle clock starts
    # at the first sample within the tolerance)
    now = t0 + 2 * SECOND
    monkeypatch.setattr(time, "monotonic_ns", lambda: now)
    joint.step(intent(joint, 0, now, list(held)), held, now)
    assert joint.state == "syncing"
    now = t0 + 4 * SECOND
    monkeypatch.setattr(time, "monotonic_ns", lambda: now)
    joint.step(intent(joint, 1, now, list(held)), held, now)
    assert joint.state in ("picking_up", "following")
    events = iter(
        [("intent_leader", intent(joint, 2, now, list(held))), ("session", quit)]
    )
    monkeypatch.setattr(runtime, "_event", lambda node: next(events))
    runtime._policy(object(), policy)
    assert sent["sync"].kind == "sync" and sent["sync"].payload == {"release": True}
    assert sent["sync"].t_capture_ns == now


def test_hold_keeps_the_springs_on_until_the_release(monkeypatch):
    device, bus = leader_device()
    reader = ActuatedReader(device)
    reader.on_sync(
        request(
            joints=["a", "b"],
            goal=[3048.0, 1048.0],
            hold=True,
            settle_s=0.3,
            hold_s=2.0,
            timeout_s=5,
        )
    )
    assert device.home is not None and device.home.settle_s is None
    assert "sync_rejected" not in reader.status()
    t0 = device.home.since_ns
    when = t0 + int((device.home.trajectory.duration_s + HOME_SETTLE_S + 0.5) * SECOND)
    monkeypatch.setattr(time, "monotonic_ns", lambda: when)
    device.read_state()
    device.command(None, when)
    assert device.home is not None  # no HOME_SETTLE_S finish
    assert device.home_status(when)["home_state"] == "holding"
    assert reader.status()["home_state"] == "holding"
    assert bus.goal_current[1] == pytest.approx(-50 - 20)  # the spring still pulls
    reader.on_sync(Publisher("policy").make("sync", {"release": True}))
    assert device.home is None and reader._sync_window is None
    assert "sync_rejected" not in reader.status()
    device.read_state()
    device.command(None, when + SECOND)
    assert bus.goal_current[1] == pytest.approx(-50)  # gravity only: the leader is free


def test_hold_safety_cap_ends_the_move(monkeypatch):
    device, bus = leader_device()
    reader = ActuatedReader(device)
    msg = request(hold=True, settle_s=0.3, hold_s=2.0, timeout_s=1)
    reader.on_sync(msg)
    assert device.home is not None
    cap = 1 + 0.3 + 2.0 + 2.0
    monkeypatch.setattr(
        time, "monotonic_ns", lambda: msg.t_ready_ns + int(cap * SECOND) - 1
    )
    reader.read()
    assert (
        device.home is not None
    )  # the release has not come, but the cap is not reached
    monkeypatch.setattr(
        time, "monotonic_ns", lambda: msg.t_ready_ns + int(cap * SECOND)
    )
    reader.read()
    # the cap ends the hold where the arm is (c arrived during the move)
    assert device.home is None and bus.values[2] == 2300


def test_release_without_an_active_sync_is_a_noop():
    device, _ = leader_device()
    reader = ActuatedReader(device)
    reader.on_sync(Publisher("policy").make("sync", {"release": True}))
    assert device.home is None and "sync_rejected" not in reader.status()


@pytest.mark.parametrize(
    ("updates", "reason"),
    [
        ({"release": False}, "release"),
        ({"release": 1}, "release"),
        ({"release": True, "joints": ["a"]}, "release"),
        ({"hold": "yes"}, "sync.hold"),
        ({"hold": True, "hold_s": -1}, "sync.hold_s"),
        ({"hold": True, "settle_s": float("nan")}, "sync.settle_s"),
    ],
)
def test_actuated_input_rejects_malformed_hold_and_release(updates, reason):
    device, _ = leader_device()
    reader = ActuatedReader(device)
    reader.on_sync(request(**updates))
    assert device.home is None and reason in reader.status()["sync_rejected"]


@pytest.mark.parametrize("command", ["start", "policy", "stop_teleop", "estop"])
def test_session_cancels_a_held_sync(command):
    device, bus = leader_device()
    reader = ActuatedReader(device)
    reader.on_sync(request(hold=True, settle_s=0.3, hold_s=2.0, timeout_s=5))
    assert device.home is not None and device.home.settle_s is None
    reader.on_session(command)
    assert device.home is None and "home" not in reader.status()
    if device.enabled:
        reader.read()
        assert bus.values[2] == 2048  # cancelling never sends the final position goal
    else:
        assert not any(bus.torque)


def test_policy_sends_release_s_only_when_set():
    policy, _, _ = takeover(parse_config(tree()))
    assert "release_s" not in policy.begin_teleop()["leader"].payload
    cfg = tree()
    cfg["controllers"]["policy"]["teleop_sync"]["release_s"] = 0.25
    policy, _, _ = takeover(parse_config(cfg))
    assert policy.begin_teleop()["leader"].payload["release_s"] == 0.25
    cfg["controllers"]["policy"]["teleop_sync"]["release_s"] = -1
    with pytest.raises(ConfigError, match="release_s"):
        parse_config(cfg)


def _held_sync(monkeypatch, **updates):
    """A leader holding a sync (b pulled by -20 mA on top of -50 mA gravity)."""
    device, bus = leader_device()
    reader = ActuatedReader(device)
    reader.on_sync(
        request(
            joints=["a", "b"],
            goal=[3048.0, 1048.0],
            hold=True,
            settle_s=0.3,
            hold_s=2.0,
            timeout_s=5,
            **updates,
        )
    )
    assert device.home is not None
    when = device.home.since_ns + int(
        (device.home.trajectory.duration_s + 2.0) * SECOND
    )
    monkeypatch.setattr(time, "monotonic_ns", lambda: when)
    device.read_state()
    device.command(None, when)
    assert bus.goal_current[1] == pytest.approx(-50 - 20)
    return device, bus, reader, when


def test_safety_cap_fades_and_cancels_do_not(monkeypatch):
    device, _, reader, _ = _held_sync(monkeypatch, release_s=0.25)
    since = reader._sync_window[0]
    cap = since + int((5 + 0.3 + 2.0 + 2.0) * SECOND)
    monkeypatch.setattr(time, "monotonic_ns", lambda: cap)
    reader.read()
    assert device.home is not None and device.home.releasing is not None
    # a new sync while fading replaces the move at once
    reader.on_sync(request(joints=["a", "b"], goal=[2048.0, 2048.0], release_s=0.25))
    assert device.home is not None and device.home.releasing is None
    reader.on_session("stop")  # a cancel lets go at once
    assert device.home is None


def test_actuated_input_rejects_a_bad_release_s():
    device, _ = leader_device()
    reader = ActuatedReader(device)
    reader.on_sync(request(release_s=-1))
    assert "sync.release_s" in reader.status()["sync_rejected"]


def test_sync_requires_an_actuated_leader():
    cfg = tree()
    del cfg["inputs"]["leader"]["control"]
    with pytest.raises(
        ConfigError, match=r"teleop_sync.*actuated leader.*pickup_blend_s"
    ):
        parse_config(cfg)


def test_position_leader_works_without_leader_options():
    policy, _, _ = takeover(parse_config(tree()))
    assert "leader" not in policy.begin_teleop()["leader"].payload


@pytest.mark.parametrize(
    ("options", "reason"),
    [
        ({"unknown": 1}, "unknown keys unknown"),
        ({"kd_mA_per_count_s": 0}, "driveable current-mode group"),
        ({"kp_mA_per_count": 2, "max_mA": 60}, "driveable current-mode group"),
        ({"kd_mA_per_count_s": -1}, r"sync.leader.kd_mA_per_count_s"),
        ({"triggers": "yes"}, "must be true or false"),
    ],
)
def test_invalid_leader_options_fail_in_config_and_at_the_reader(options, reason):
    raw = tree()
    raw["controllers"]["policy"]["teleop_sync"]["leader"] = options
    with pytest.raises(ConfigError, match=reason):
        parse_config(raw)

    cfg = parse_config(tree())
    reader = cfg.inputs["leader"].open(mock=True, dataset_fps=cfg.dataset_fps)
    try:
        assert isinstance(reader, ActuatedReader)
        reader.on_sync(request(joints=[LOCKED], goal=[2100], leader=options))
        assert reader.device.home is None
        assert reason.replace(r"\.", ".") in reader.status()["sync_rejected"]
    finally:
        reader.close()


def trigger_device(law: str = "spring") -> tuple[JointDevice, MockBus]:
    """a, b gravity-compensated (current), c locked (position), d free, e a trigger spring."""
    rest_key = "rest" if law == "spring" else "target"
    groups = [
        {**GRAVITY, "homing": {"kp_mA_per_count": 1.0, "max_mA": 20}},
        {"group": "c", "law": "position", "joints": ["c"]},
        {"group": "d", "law": "free", "joints": ["d"]},
        {
            "group": "trigger",
            "law": law,
            "joints": ["e"],
            rest_key: 2500,
            "goal_current_mA": 30,
        },
    ]
    joints = ("a", "b", "c", "d", "e")
    specs = parse_groups(groups, joints, "dev")
    laws = build_laws(specs, joints, models={"arm": FlatGravity()})
    bus = MockBus(dimension=5, modes=[0, 0, 3, 3, 5])
    device = JointDevice(bus, joints, laws, "leader")
    device.read_state()
    device.enable_torque()
    return device, bus


def test_sync_triggers_default_off():
    policy, joint, _ = takeover(parse_config(tree()))
    assert joint.sync_rest_indices == ()
    assert "rest" not in policy.begin_teleop()["leader"].payload


def test_sync_triggers_need_a_return_spring():
    cfg = tree()
    cfg["controllers"]["policy"]["teleop_sync"]["leader"] = TRIGGERS
    trigger = next(
        g for g in cfg["inputs"]["leader"]["control"] if g["group"] == "trigger"
    )
    trigger.clear()  # no longer a return spring: a free group
    trigger.update(group="trigger", law="free", joints=[GRIP, "l_arm_grip"])
    with pytest.raises(ConfigError, match="no return-spring"):
        parse_config(cfg)


@pytest.mark.parametrize("law", ["spring", "current_position"])
def test_policy_sends_trigger_goals_from_the_held_gripper(law):
    cfg = tree()
    raw_policy = cfg["controllers"]["policy"]
    raw_policy["teleop_sync"]["leader"] = TRIGGERS
    for entry in raw_policy["teleop"]["controller"]["joints"]:
        if entry["leader"] == GRIP:
            entry.update(sign=-1, offset=6200, scale=2)
    if law == "current_position":
        trigger = next(
            g for g in cfg["inputs"]["leader"]["control"] if g["group"] == "trigger"
        )
        trigger.update(law=law, target=trigger.pop("rest"))
    policy, joint, _ = takeover(parse_config(cfg))
    names = joint.follower.joint_names
    assert joint.sync_rest_indices == (names.index(GRIP), names.index("l_arm_grip"))
    payload = policy.begin_teleop()["leader"].payload
    assert payload["joints"] == [LOCKED, OTHER]  # the arm move is unchanged
    assert payload["goal"] == [2050.0, 2100.0]
    assert payload["rest"] == {GRIP: 2050.0, "l_arm_grip": 2100.0}


def test_teleop_hold_excludes_held_triggers():
    cfg = tree()
    cfg["controllers"]["policy"]["teleop_sync"]["leader"] = TRIGGERS
    cfg["controllers"]["policy"]["hold"].append(f"follower.{GRIP}")
    policy, joint, _ = takeover(parse_config(cfg))
    names = joint.follower.joint_names
    assert joint.sync_rest_indices == (names.index("l_arm_grip"),)
    assert policy.begin_teleop()["leader"].payload["rest"] == {"l_arm_grip": 2100.0}


def test_trigger_joints_join_the_settle_check(monkeypatch):
    cfg = tree()
    cfg["controllers"]["policy"]["teleop_sync"]["leader"] = TRIGGERS
    policy, joint, held = takeover(parse_config(cfg))
    policy.begin_teleop()
    grip = joint.follower.joint_names.index(GRIP)
    t0 = time.monotonic_ns()
    monkeypatch.setattr(time, "monotonic_ns", lambda: t0)
    mapped = list(held)
    mapped[grip] = held[grip] + 100  # arms at the held pose, trigger still squeezed
    command = policy.teleop_update("leader", intent(joint, 0, t0, mapped))["follower"]
    assert command.payload["intervention"] is False and joint.state == "syncing"
    assert joint.status()["syncing"][GRIP] == 100
    mapped[grip] = held[grip]  # let the trigger go: it rests at the held value now
    command = policy.teleop_update("leader", intent(joint, 1, t0, mapped))["follower"]
    assert command.payload["intervention"] is False and joint.state == "syncing"
    now = t0 + SECOND  # within the tolerance for settle_s (0.3 s): the pickup starts
    monkeypatch.setattr(time, "monotonic_ns", lambda: now)
    command = policy.teleop_update("leader", intent(joint, 2, now, mapped))["follower"]
    assert command.payload["intervention"] is True
    assert joint.state in ("picking_up", "following")


@pytest.mark.parametrize("law", ["spring", "current_position"])
def test_trigger_rest_override_moves_the_trigger_goal(law):
    device, bus = trigger_device(law)
    reader = ActuatedReader(device)
    assert bus.values[4] == 2500  # the configured rest
    reader.on_sync(request(leader=TRIGGERS, rest={"e": 2100.0}))
    assert device.home is not None and "sync_rejected" not in reader.status()
    assert reader.status()["trigger_rest"] == {"e": 2100.0}
    device.read_state()
    device.command(None)
    assert bus.values[4] == 2100  # the spring now rests at the synced value
    assert bus.goal_current[4] == 30  # moved by its own current cap


def test_trigger_rest_survives_the_release():
    device, bus = trigger_device()
    reader = ActuatedReader(device)
    reader.on_sync(
        request(
            leader=TRIGGERS, rest={"e": 2100.0}, hold=True, settle_s=0.3, hold_s=2.0
        )
    )
    reader.on_sync(Publisher("policy").make("sync", {"release": True}))
    assert device.home is None  # the arm move ended
    assert reader.status()["trigger_rest"] == {"e": 2100.0}  # the override stays
    device.read_state()
    device.command(None)
    assert bus.values[4] == 2100


def test_next_sync_replaces_the_trigger_rest():
    device, _ = trigger_device()
    reader = ActuatedReader(device)
    reader.on_sync(request(leader=TRIGGERS, rest={"e": 2100.0}))
    reader.on_sync(request(leader=TRIGGERS, rest={"e": 2200.0}))
    assert reader.status()["trigger_rest"] == {"e": 2200.0}


@pytest.mark.parametrize("command", SYNC_CANCEL_COMMANDS)
def test_session_restores_the_trigger_rest(command):
    device, bus = trigger_device()
    reader = ActuatedReader(device)
    reader.on_sync(request(leader=TRIGGERS, rest={"e": 2100.0}))
    assert reader.status()["trigger_rest"] == {"e": 2100.0}
    reader.on_session(command)
    assert "trigger_rest" not in reader.status()
    if device.enabled:
        device.read_state()
        device.command(None)
        assert bus.values[4] == 2500  # back to the configured rest
    else:
        assert not any(bus.torque)


@pytest.mark.parametrize(
    ("updates", "reason"),
    [
        ({"rest": {}}, "sync.rest"),
        ({"rest": [2100]}, "sync.rest"),
        ({"rest": {"e": float("inf")}}, "finite"),
        ({"rest": {"e": True}}, "finite"),
        ({"rest": {"a": 2100}}, "not a return-spring"),
        ({"rest": {"zzz": 2100}}, "not a return-spring"),
    ],
)
def test_actuated_input_rejects_malformed_triggers(updates, reason):
    device, _ = trigger_device()
    reader = ActuatedReader(device)
    reader.on_sync(request(leader=TRIGGERS, **updates))
    assert device.home is None and reason in reader.status()["sync_rejected"]
    assert "trigger_rest" not in reader.status()


def test_sync_triggers_need_a_mapped_rest_joint_outside_teleop_hold():
    cfg = tree()
    policy = cfg["controllers"]["policy"]
    policy["teleop_sync"]["leader"] = TRIGGERS
    policy["hold"].extend((f"follower.{GRIP}", "follower.l_arm_grip"))
    with pytest.raises(ConfigError, match="no mapped rest joint outside teleop_hold"):
        parse_config(cfg)


def test_trigger_rest_can_sync_without_drive_joints_and_is_cleared_by_next_move():
    device, bus = trigger_device()
    reader = ActuatedReader(device)
    reader.on_sync(request(joints=[], goal=[], leader=TRIGGERS, rest={"e": 2100}))
    reader.read()
    assert device.home is None and bus.values[4] == 2100

    reader.on_sync(request())
    reader.read()
    assert device.home is not None and bus.values[4] == 2500
    assert "trigger_rest" not in reader.status()


def test_trigger_rest_requires_the_leader_option():
    device, _ = trigger_device()
    reader = ActuatedReader(device)
    reader.on_sync(request(rest={"e": 2100}))
    assert "sync.leader.triggers" in reader.status()["sync_rejected"]
    assert device.home is None and "trigger_rest" not in reader.status()


def test_sync_only_adds_ports_to_the_flow():
    enabled = build_flow(parse_config(tree()))
    disabled = build_flow(parse_config(tree(sync=False)))
    for node in enabled["nodes"]:
        if node["id"] == "policy":
            node["outputs"].remove("sync")
        elif node["id"] == "leader":
            del node["inputs"]["sync"]
    assert enabled == disabled


def test_takeover_sync_settles_only_after_all_selected_joints_are_in_tolerance():
    sync = TakeoverSync([100, 200, 300], [0, 2], 10, 5, 0.3, 0, 0)
    assert sync.step([90, 250, 311], 0)
    assert sync.remaining == {2: 11}
    assert sync.step([90, 250, 310], SECOND)
    assert sync.remaining == {}
    assert sync.step([90, 250, 310], 13 * SECOND // 10 - 1)
    assert not sync.step([90, 250, 310], 13 * SECOND // 10)
    assert not sync.timed_out and not sync.release_due


def test_takeover_sync_hold_restarts_when_a_joint_leaves_tolerance():
    sync = TakeoverSync([100], [0], 10, 5, 0.25, 1, 0)
    assert sync.step([100], 0)
    assert sync.hold_left_s(SECOND // 8) is None
    assert sync.step([100], SECOND // 2)
    assert sync.hold_left_s(SECOND // 2) == 0.75
    assert sync.step([111], 3 * SECOND // 4)
    assert sync.hold_left_s(3 * SECOND // 4) is None
    assert sync.step([100], SECOND)
    assert sync.step([100], 2 * SECOND)
    assert sync.hold_left_s(2 * SECOND) == 0.25
    assert not sync.step([100], 9 * SECOND // 4)
    assert sync.release_due and not sync.timed_out
    assert sync.hold_left_s(9 * SECOND // 4) is None


def test_takeover_sync_timeout_only_interrupts_an_unsettled_wait():
    waiting = TakeoverSync([100], [0], 10, 1, 0.25, 2, 0)
    assert waiting.step([111], SECOND - 1)
    assert not waiting.step([111], SECOND)
    assert waiting.timed_out and waiting.release_due

    settling = TakeoverSync([100], [0], 10, 1, 0.25, 2, 0)
    assert settling.step([100], 9 * SECOND // 10)
    assert not settling.step([100], SECOND)
    assert settling.timed_out and settling.release_due and settling.remaining == {}

    holding = TakeoverSync([100], [0], 10, 1, 0.25, 2, 0)
    assert holding.step([100], 0)
    assert holding.step([100], SECOND)
    assert not holding.step([100], 9 * SECOND // 4)
    assert not holding.timed_out and holding.release_due


def test_sync_ignores_an_intent_captured_before_takeover(monkeypatch):
    policy, joint, held = takeover(parse_config(tree()))
    now = time.monotonic_ns()
    monkeypatch.setattr(time, "monotonic_ns", lambda: now)
    policy.begin_teleop()
    ready_late = replace(intent(joint, 0, now, held), t_capture_ns=now - 1)
    assert policy.teleop_update("leader", ready_late) == {}
    assert joint.state == "input_stale" and joint.sync_active
    assert joint.pickup is None


def test_a_queued_sync_expires_against_its_ready_timestamp(monkeypatch):
    device, _ = leader_device()
    reader = ActuatedReader(device)
    msg = request(timeout_s=1)
    monkeypatch.setattr(time, "monotonic_ns", lambda: msg.t_ready_ns + SECOND)
    reader.on_sync(msg)
    assert device.home is None
    assert "timed out" in reader.status()["sync_rejected"]


def test_a_sync_release_starts_a_fade_that_a_cancel_ends_immediately(monkeypatch):
    device, _, reader, _ = _held_sync(monkeypatch, release_s=0.25)
    reader.on_sync(Publisher("policy").make("sync", {"release": True}))
    assert reader.status()["home_state"] == "releasing"
    reader.on_session("policy")
    assert device.home is None
    assert device.enabled


CANCEL = {"cancel": True}


def test_reset_during_a_sync_cancels_each_synced_leader_once():
    policy, joint, _ = takeover(parse_config(tree()))
    policy.begin_teleop()
    assert joint.state == "syncing"
    policy.reset("follower FAULT")
    cancels = policy.take_sync_cancels()
    assert {name: msg.payload for name, msg in cancels.items()} == {"leader": CANCEL}
    assert policy.take_sync_cancels() == {}
    assert policy.take_sync_releases() == {}  # the cancel supersedes a pending release
    policy.reset("again")  # nothing synced since the cancel
    assert policy.take_sync_cancels() == {}


def test_reset_without_a_sync_sends_no_cancel():
    policy, _, _ = takeover(parse_config(tree()))
    policy.reset("no takeover yet")
    assert policy.take_sync_cancels() == {}
    policy, _, _ = takeover(parse_config(tree(sync=False)))
    policy.begin_teleop()
    policy.reset("no teleop_sync")
    assert policy.take_sync_cancels() == {}


def test_cancel_ends_a_held_sync_at_once_and_restores_the_trigger_rest(monkeypatch):
    device, _, reader, _ = _held_sync(monkeypatch, release_s=0.25)
    reader.on_sync(Publisher("policy").make("sync", dict(CANCEL)))
    assert device.home is None and reader._sync_window is None  # no fade
    assert "sync_rejected" not in reader.status()
    device, bus = trigger_device()
    reader = ActuatedReader(device)
    reader.on_sync(request(leader=TRIGGERS, rest={"e": 2100.0}))
    reader.on_sync(Publisher("policy").make("sync", dict(CANCEL)))
    assert "trigger_rest" not in reader.status() and device.enabled
    device.read_state()
    device.command(None)
    assert bus.values[4] == 2500  # back to the configured rest, torque still on


def test_cancel_without_a_sync_is_a_noop_and_malformed_cancels_are_rejected():
    device, _ = leader_device()
    reader = ActuatedReader(device)
    reader.on_sync(Publisher("policy").make("sync", dict(CANCEL)))
    assert device.home is None and "sync_rejected" not in reader.status()
    for payload in ({"cancel": False}, {"cancel": True, "release": True}):
        reader.on_sync(Publisher("policy").make("sync", payload))
        assert "cancel" in reader.status()["sync_rejected"]


def test_policy_node_cancels_the_sync_when_the_follower_faults(monkeypatch):
    policy, joint, held = takeover(parse_config(tree()))
    session = Publisher("session")
    take = session.make("session", {"command": "teleop"})
    quit = session.make("session", {"command": "quit"})
    monkeypatch.setattr(runtime, "_prepare", lambda *args, **kwargs: True)
    sent = []
    monkeypatch.setattr(
        runtime, "_send", lambda node, port, msg: sent.append((port, msg))
    )
    now = time.monotonic_ns()
    fault = Envelope(
        "follower_state",
        "follower",
        "boot",
        1,
        now,
        now,
        {"positions": [2048.0] * len(held), "target": held, "mode": "FAULT"},
    )
    events = iter(
        [
            ("session", take),
            (f"{runtime.STATE_PREFIX}follower", fault),
            ("session", quit),
        ]
    )
    monkeypatch.setattr(runtime, "_event", lambda node: next(events))
    runtime._policy(object(), policy)
    syncs = [msg.payload for port, msg in sent if port == "sync"]
    assert syncs[0].get("joints") is not None  # the request on t
    assert syncs[-1] == CANCEL  # the follower FAULT cancelled it
    assert joint.state == "follower_fault"
