"""Joint locking and measured-motion coupling without connecting to a robot."""

from __future__ import annotations

import time

import pytest
from conftest import rakuda2_tree

from roboloom.config import load_config, parse_config
from roboloom.control.device import JointDevice, build_laws, parse_groups
from roboloom.controllers.coupling import JointCouplings
from roboloom.controllers.joint import JointController
from roboloom.core.protocol import Envelope
from roboloom.drivers.mock import MockBus
from roboloom.inputs.base import ActuatedReader, JointInput
from roboloom.robots.safety import FollowerSafety

LINK = {"joint": "head_yaw", "source": "torso_yaw", "scale": -1.0, "reference": 2048}


def controller(*, max_speed: float = 500) -> JointController:
    base = load_config("examples/mock/config.yaml").controllers["controller"]
    assert isinstance(base, JointController) and base.source is not None
    return JointController(
        base.name,
        {**base.cfg, "couplings": [LINK], "max_speed": max_speed},
        base.source,
        base.followers,
    )


def intent(seq: int, values: list[float], now: int, boot: str = "boot") -> Envelope:
    return Envelope(
        "joint_intent", "leader", boot, seq, now, now, {"positions": values}
    )


def test_compensation_uses_measured_motion_after_mapping() -> None:
    ctl = controller(max_speed=4000)
    # Sign and offset are applied to leader input before coupling.
    ctl.cfg["joints"][1].update(sign=-1, offset=4096)
    now = time.monotonic_ns() - 10_000_000_000
    initial = [2048.0] * 17
    assert ctl.step(intent(0, initial, now), initial, now) is not None
    actual, leader = initial.copy(), initial.copy()
    actual[0] += 100
    leader[0] += 400  # commanded torso is ahead of its measured pose
    leader[1] -= 20  # mapped head is 2068, including the operator's own head input
    tick = now + 100_000_000
    cmd = ctl.step(intent(1, leader, tick), actual, tick)
    assert cmd is not None
    assert cmd.payload["positions"][:3] == [2448, 1968, 2048]
    assert actual[1] == 2048 and leader[1] == 2028  # input snapshots stay untouched


def test_coupling_keeps_speed_limit_and_follower_target_reference() -> None:
    ctl = controller()
    now = time.monotonic_ns() - 10_000_000_000
    hold = [2048.0] * 17
    assert ctl.step(intent(0, hold, now), hold, now, hold) is not None
    current = hold.copy()
    current[0] += 200
    for seq in range(1, 4):
        tick = now + seq * 10_000_000
        cmd = ctl.step(intent(seq, hold, tick), current, tick, hold)
        assert cmd is not None
        assert cmd.payload["positions"][1] == pytest.approx(2048 - 500 * 0.01)


def test_reference_is_configured_not_the_pose_at_alignment() -> None:
    ctl = controller(max_speed=1000)
    now = time.monotonic_ns() - 10_000_000_000
    # The leader torso is 100 counts from the follower's, within alignment tolerance.
    leader, actual = [2048.0] * 17, [2048.0] * 17
    actual[0], actual[1] = 2148, 1948  # follower camera heading already compensated
    cmd = ctl.step(intent(0, leader, now), actual, now)
    assert cmd is not None
    assert cmd.payload["positions"][:2] == pytest.approx([2148, 1948], abs=0.01)
    # Once the torso reaches the leader's pose, the head is the leader's head again;
    # a reference latched at alignment would leave it 100 counts off.
    actual[0] = 2048
    interval = 100_000_000
    cmd = ctl.step(intent(1, leader, now + interval), actual, now + interval)
    assert cmd is not None and cmd.payload["positions"][:2] == [2048, 2048]
    # A leader restart realigns but keeps the same reference.
    actual[1] = 2048
    assert ctl.step(
        intent(0, leader, now + 2 * interval, "restart"), actual, now + 2 * interval
    )
    cmd = ctl.step(
        intent(1, leader, now + 3 * interval, "restart"), actual, now + 3 * interval
    )
    assert cmd is not None and cmd.payload["positions"][:2] == [2048, 2048]


def test_following_reports_how_far_the_follower_is_from_the_leader() -> None:
    ctl = controller()
    now = time.monotonic_ns() - 10_000_000_000
    hold = [2048.0] * 17
    assert ctl.step(intent(0, hold, now), hold, now) is not None
    leader = hold.copy()
    leader[5] += 500  # the leader moved away; the follower has not caught up yet
    assert ctl.step(intent(1, leader, now + 1), hold, now + 1) is not None
    status = ctl.status()
    assert status["state"] == "following"
    assert (status["worst_joint"], status["worst_diff"]) == ("r_arm_sh_pitch2", 500)


@pytest.mark.parametrize(
    "raw",
    [
        None,
        {},
        ["head_yaw"],
        [{"joint": "head_yaw", "source": "torso_yaw", "scale": -1.0}],
        [{**LINK, "typo": 1}],
        [{**LINK, "joint": "missing"}],
        [{**LINK, "source": "missing"}],
        [{**LINK, "source": "head_yaw"}],
        [{**LINK, "scale": True}],
        [{**LINK, "scale": "-1"}],
        [{**LINK, "scale": float("nan")}],
        [{**LINK, "scale": float("inf")}],
        [{**LINK, "reference": None}],
        [{**LINK, "reference": True}],
        [{**LINK, "reference": float("nan")}],
        [LINK, LINK],
        [{**LINK, "lead_ms": -1}],
        [{**LINK, "lead_ms": 501}],
        [{**LINK, "lead_ms": True}],
        [{**LINK, "lead_ms": float("nan")}],
    ],
)
def test_invalid_couplings_fail_when_loading_yaml(raw: object) -> None:
    with pytest.raises(ValueError, match="couplings"):
        JointCouplings(raw, ("torso_yaw", "head_yaw"), "test")


def test_invalid_couplings_fail_through_parse_config() -> None:
    tree = rakuda2_tree()
    tree["controllers"]["controller"]["couplings"] = [{**LINK, "typo": 1}]
    with pytest.raises(ValueError, match="couplings"):
        parse_config(tree)


def test_couplings_work_with_other_joint_names_and_snapshot_sources() -> None:
    links = JointCouplings(
        [
            {"joint": "tool", "source": "base", "scale": 0.5, "reference": 10},
            {"joint": "base", "source": "slider", "scale": -2, "reference": 30},
        ],
        ("base", "tool", "slider"),
        "test",
    )
    assert links.apply([100, 200, 300], [14, 20, 32]) == [96, 202, 300]
    overflow = JointCouplings(
        [{"joint": "tool", "source": "base", "scale": 1e308, "reference": 0}],
        ("base", "tool"),
        "test",
    )
    with pytest.raises(ValueError, match="finite"):
        overflow.apply([0, 0], [1e308, 0])


def test_lead_looks_ahead_along_the_measured_source_velocity() -> None:
    links = JointCouplings([{**LINK, "lead_ms": 70}], ("torso_yaw", "head_yaw"), "test")
    # torso 100 counts past the reference, turning at 1000 counts/s: 70 more ahead
    assert links.apply([2048, 2048], [2148, 2048], [1000, 0]) == [2048, 1878]
    assert links.apply([2048, 2048], [2148, 2048]) == [
        2048,
        1948,
    ]  # no velocity: no lead


def test_controller_passes_the_follower_velocity_to_the_lead() -> None:
    base = controller()
    ctl = JointController(
        base.name,
        {**base.cfg, "couplings": [{**LINK, "lead_ms": 100}]},
        base.source,
        base.followers,
    )
    now = time.monotonic_ns() - 10_000_000_000
    hold = [2048.0] * 17
    assert ctl.step(intent(0, hold, now), hold, now) is not None
    velocity = [0.0] * 17
    velocity[0] = -200.0  # torso turning; position still at the reference
    tick = now + 100_000_000
    cmd = ctl.step(intent(1, hold, tick), hold, tick, None, velocity)
    assert cmd is not None and cmd.payload["positions"][1] == 2068  # -1 * (-200 * 0.1)


def test_position_locks_only_selected_leader_joints_and_seeds_before_torque() -> None:
    joints = ("base", "neck", "tilt")
    groups = parse_groups(
        [
            {"group": "free", "law": "free", "joints": ["base"]},
            {"group": "locked", "law": "position", "joints": ["neck", "tilt"]},
        ],
        joints,
        "leader",
    )

    class ObservedBus(MockBus):
        def __init__(self) -> None:
            super().__init__(dimension=3)
            self.events: list[tuple[str, list[int], list[float] | bool]] = []

        def write_goal_positions(self, indices: list[int], values: list[float]) -> None:
            self.events.append(("goal", indices.copy(), values.copy()))
            super().write_goal_positions(indices, values)

        def set_torque(self, indices: list[int], on: bool) -> None:
            self.events.append(("torque", indices.copy(), on))
            super().set_torque(indices, on)

    bus = ObservedBus()
    bus.values = [1000.0, 2000.0, 2500.0]
    reader = ActuatedReader(JointDevice(bus, joints, build_laws(groups, joints)))
    try:
        assert bus.events[:2] == [
            ("goal", [1, 2], [2000, 2500]),
            ("torque", [1, 2], True),
        ]
        assert bus.torque == [False, True, True] and not bus.eeprom_writes
        bus.values = [1200.0, 1990.0, 2490.0]
        reader.read()
        assert bus.values == [1200, 2000, 2500]
        reader.on_session("estop")
        assert not any(bus.torque)
        bus.values = [1300.0, 1900.0, 2400.0]
        sample = reader.read()  # a limp leader keeps publishing, it does not crash
        assert list(sample.value) == bus.values and not any(bus.torque)
    finally:
        reader.close()


def test_rakuda_leader_locking_uses_the_normal_yaml_control_groups() -> None:
    tree = rakuda2_tree()
    tree["settings"]["mode"] = "mock"
    groups = tree["inputs"]["leader"]["control"]
    groups[0]["joints"] = ["torso_yaw"]
    groups.append(
        {"group": "fixed_head", "law": "position", "joints": ["head_yaw", "head_pitch"]}
    )
    cfg = parse_config(tree)
    leader = cfg.inputs["leader"]
    assert isinstance(leader, JointInput)
    reader = leader.open(True, cfg.dataset_fps)
    assert isinstance(reader, ActuatedReader)
    try:
        assert reader.device.bus.torque[:3] == [False, True, True]
        reader.read()
    finally:
        reader.close()


def test_compensated_commands_still_pass_through_robot_safety_limits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctl = controller(max_speed=2500)
    bus = MockBus(dimension=17)
    limits = [
        {"min": 0, "max": 4095, "max_speed": 3000, "max_jump": 400} for _ in range(17)
    ]
    limits[1]["min"] = 2000  # head has little travel left in this direction
    safety = FollowerSafety(
        {
            "name": ctl.follower.name,
            "unit": ctl.follower.unit,
            "limits": limits,
            "control_hz": 30,
        },
        bus,
    )
    safety.start()
    safety.arm()
    now = time.monotonic_ns() - 1_000_000_000
    tick = now
    monkeypatch.setattr("roboloom.core.protocol.time.monotonic_ns", lambda: tick)
    safety.tick(now)
    initial = bus.values.copy()
    assert ctl.step(intent(0, initial, now), initial, now) is not None
    actual, leader = initial.copy(), initial.copy()
    actual[0] += 300
    leader[0] += 300
    bus.values = actual
    tick = now + 100_000_000
    cmd = ctl.step(intent(1, leader, tick), actual, tick)
    assert cmd is not None and cmd.payload["positions"][1] == 1798
    safety.accept(cmd)
    _, action = safety.tick(tick)
    assert action.payload["valid"] and action.payload["clamped"]
    assert bus.values[1] == 2000  # compensation cannot bypass a head travel limit
    safety.stop()
    safety.release()
