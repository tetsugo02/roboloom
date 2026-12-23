"""`mock_motion`: a mock leader that moves, so that alignment, following, the controller's
filters and recordings with motion can be tried without hardware."""

from __future__ import annotations

import math
from copy import deepcopy
from types import SimpleNamespace

import numpy as np
import pytest
from conftest import mock_project, rakuda2_tree

from roboloom.config import parse_config
from roboloom.drivers import mock
from roboloom.drivers.mock import MockBus, MockMotion
from roboloom.inputs.rakuda_mini import arm
from roboloom.robots.rakuda2.spec import JOINTS

MOTION = {"amplitude": 60, "period_s": 8}
QUARTER_S = 2.0  # the sine's peak


@pytest.fixture
def clock(monkeypatch):
    """The mock bus's time: `clock.now` seconds."""
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(
        mock, "time", SimpleNamespace(monotonic=lambda: clock.now), raising=False
    )
    return clock


def _leader(motion: object = None, change=None) -> arm.RakudaMini:
    leader = deepcopy(rakuda2_tree([])["inputs"]["leader"])
    if motion is not None:
        leader["mock_motion"] = motion
    if change is not None:
        change(leader)
    return arm.RakudaMini("leader", leader)


def _hold_head(leader: dict) -> None:
    """The torso and the head are held by position, as a leader with a fixed camera."""
    next(g for g in leader["control"] if g["group"] == "body")["law"] = "position"


def _moved(leader: arm.RakudaMini, clock) -> np.ndarray:
    """How far each joint of the mock leader reads from its rest at the sine's peak."""
    reader = leader.open(True, 15)
    reader.read()  # the first control step pulls the triggers to their rest
    rest = reader.read().value
    for _ in range(5):  # the laws write their goals on every tick
        clock.now += QUARTER_S / 5
        value = reader.read().value
    return value - rest


# -- the bus ---------------------------------------------------------------------------


def test_a_bus_without_motion_reads_what_was_written(clock):
    bus = MockBus(dimension=2)
    bus.write_positions([10.0, 20.0])
    clock.now += QUARTER_S
    assert bus.read_positions() == [10.0, 20.0]
    state = bus.read_state()
    assert (state.positions, state.velocities) == ([10.0, 20.0], [0.0, 0.0])


def test_the_motion_starts_at_zero_and_is_only_read_never_stored(clock):
    bus = MockBus(dimension=3, motion=MockMotion(60, 8, (0, 2)))
    clock.now += 5.0  # opened long before the first read: still starts from zero
    assert bus.read_positions() == [2048.0] * 3
    clock.now += QUARTER_S
    assert bus.read_positions() == pytest.approx([2108.0, 2048.0, 2108.0])
    assert bus.read_state().positions == pytest.approx([2108.0, 2048.0, 2108.0])
    bus.write_positions([1000.0] * 3)  # it moves around what was last written
    assert bus.read_positions() == pytest.approx([1060.0, 1000.0, 1060.0])
    clock.now += 2 * QUARTER_S
    assert bus.read_positions() == pytest.approx([940.0, 1000.0, 940.0])
    assert bus.values == [1000.0] * 3


def test_the_velocity_is_the_slope_of_the_positions(clock):
    bus = MockBus(dimension=2, motion=MockMotion(60, 8, (0,)))
    before = bus.read_state()
    clock.now += 0.001
    after = bus.read_state()
    slope = (after.positions[0] - before.positions[0]) / 0.001
    assert before.velocities == pytest.approx([2 * math.pi / 8 * 60, 0.0])
    assert before.velocities[0] == pytest.approx(slope, rel=1e-3)


# -- the key of the leader -------------------------------------------------------------


def test_without_the_key_the_mock_leader_stays_still(clock):
    np.testing.assert_array_equal(_moved(_leader(), clock), 0)
    off = _leader(change=lambda c: c.update(mock_motion=None))  # `null` in a YAML file
    np.testing.assert_array_equal(_moved(off, clock), 0)


def test_every_joint_moves_by_default_also_the_sprung_triggers(clock):
    leader = _leader(MOTION)
    assert leader.actuated  # the triggers' spring writes its rest on every tick
    np.testing.assert_allclose(_moved(leader, clock), 60)


def test_a_leader_that_is_only_read_moves_too(clock):
    leader = _leader(MOTION, lambda c: c.pop("control"))
    assert not leader.actuated
    np.testing.assert_allclose(_moved(leader, clock), 60)


def test_current_mode_joints_move(clock):
    """As gravity-compensated arms: a mock bus ignores their currents."""

    def arms(leader):
        leader["registers"].pop("operating_mode")
        for group in leader["control"]:
            if group["group"].endswith("_arm"):
                group.update(law="impedance", kp=0.1, max_current_mA=50)
                group.update(max_velocity=3000, range=[[0, 4095]] * 6)

    np.testing.assert_allclose(_moved(_leader(MOTION, arms), clock), 60)


def test_joints_held_by_position_stay_still(clock):
    moved = _moved(_leader(MOTION, _hold_head), clock)
    held = [JOINTS.index(j) for j in ("torso_yaw", "head_yaw", "head_pitch")]
    np.testing.assert_array_equal(moved[held], 0)
    np.testing.assert_allclose(np.delete(moved, held), 60)


def test_a_force_limited_hold_stays_still_a_return_spring_moves(clock):
    """`current_position` holds its pose; with a `target` it is a spring (as a trigger)."""

    def triggers(target):
        def change(leader):
            group = next(g for g in leader["control"] if g["group"] == "trigger")
            del group["rest"]
            group.update(law="current_position", **target)

        return change

    grips = [JOINTS.index("r_arm_grip"), JOINTS.index("l_arm_grip")]
    held = _moved(_leader(MOTION, triggers({})), clock)
    np.testing.assert_allclose(held[grips], 0)
    sprung = _moved(_leader(MOTION, triggers({"target": 2500})), clock)
    np.testing.assert_allclose(sprung[grips], 60)
    with pytest.raises(ValueError, match=r"mock_motion\.joints:.*r_arm_grip.*hold"):
        _leader({**MOTION, "joints": ["r_arm_grip"]}, triggers({}))


def test_only_the_listed_joints_move(clock):
    listed = ["r_arm_el_yaw", "head_yaw"]
    moved = _moved(_leader({**MOTION, "joints": listed}), clock)
    assert {JOINTS[i] for i in np.flatnonzero(moved)} == set(listed)


@pytest.mark.parametrize(
    ("motion", "message"),
    [
        (True, r"leader\.mock_motion: expected a mapping"),
        ({"period_s": 8}, r"leader\.mock_motion\.amplitude: expected positive"),
        ({"amplitude": 60}, r"leader\.mock_motion\.period_s: expected positive"),
        ({**MOTION, "amplitude": 0}, r"mock_motion\.amplitude: expected positive"),
        ({**MOTION, "period_s": -1}, r"mock_motion\.period_s: expected positive"),
        ({**MOTION, "period": 8}, r"mock_motion: unknown keys period \(did you mean"),
        ({**MOTION, "joints": []}, r"mock_motion\.joints: expected unique, non-empty"),
        ({**MOTION, "joints": ["elbow"]}, r"mock_motion\.joints: unknown.*elbow"),
    ],
)
@pytest.mark.parametrize("mode", ["mock", "hardware"])
def test_a_bad_value_is_refused_when_the_configuration_is_loaded(mode, motion, message):
    tree = rakuda2_tree()
    tree["settings"]["mode"] = mode
    tree["inputs"]["leader"]["mock_motion"] = motion
    with pytest.raises(ValueError, match=message):
        parse_config(tree)


def test_a_joint_held_by_its_law_is_not_moved():
    with pytest.raises(ValueError, match=r"mock_motion\.joints:.*head_yaw.*hold"):
        _leader({**MOTION, "joints": ["head_yaw", "r_arm_el_yaw"]}, _hold_head)


def test_the_hardware_bus_does_not_see_the_key(monkeypatch):
    calls = []
    monkeypatch.setattr(arm, "open_rakuda_bus", lambda *a: calls.append(a) or "bus")
    leader = _leader(MOTION)
    assert leader.open_bus(False) == "bus"
    ((port, mocked, models, cfg, name),) = calls
    assert (port, mocked, name) == ("/dev/serial/by-id/leader", False, "leader")
    assert models is arm.RAKUDA_MINI_MODELS and cfg is leader.cfg


# -- the dataflow ----------------------------------------------------------------------


@pytest.mark.e2e
def test_the_follower_follows_a_moving_mock_leader_and_the_motion_is_recorded(tmp_path):
    import pandas as pd

    from roboloom.runtime.session import Session

    project = mock_project(tmp_path / ".roboloom")
    amplitude = 60
    experiment = {
        "nodes": {
            "inputs.leader": {"mock_motion": {"amplitude": amplitude, "period_s": 2}}
        }
    }
    with Session.launch(
        project / "config.yaml", experiment=experiment, screen=False
    ) as s:
        s.wait_ready(30)
        for _ in range(2):  # the second starts where the first left the follower
            s.record("wave", 3.0)
            (result,) = s.wait_saves()
            assert result.saved
    root = project / "datasets" / "rakuda2"
    files = sorted((root / "data").rglob("*.parquet"))
    frames = pd.concat(pd.read_parquet(p) for p in files)
    assert sorted(frames["episode_index"].unique()) == [0, 1]
    for _, episode in frames.groupby("episode_index"):
        columns = {
            key: np.stack(episode[key].tolist())[5:]  # after HOLD -> ACTIVE
            for key in ("observation.leader", "observation.state", "action")
        }
        for key, values in columns.items():
            swing = np.ptp(values, axis=0)
            assert np.all(swing > 1.5 * amplitude), (key, swing)
        lag = np.abs(columns["observation.state"] - columns["observation.leader"])
        assert np.median(lag) < amplitude / 3, np.median(lag)
