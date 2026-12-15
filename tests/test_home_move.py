"""Device-level home trajectories, springs, holds, and releases."""

import numpy as np
import pytest
from test_homing import SECOND, leader_device

from roboloom.control.device import HOME_SETTLE_S, JointDevice
from roboloom.control.homing import Trajectory
from roboloom.drivers.mock import MockBus

GOAL = {"a": 3048.0, "b": 1048.0}


def _tick(device: JointDevice, bus: MockBus, now: int) -> float:
    device.read_state()
    device.command(None, now)
    return bus.goal_current[1]


def _held_home(release_s: float = 0.0) -> tuple[JointDevice, MockBus, int]:
    device, bus = leader_device()
    device.begin_home(
        GOAL,
        max_speed=200,
        tolerance=5,
        name="ready",
        settle_s=None,
        release_s=release_s,
    )
    run = device.home
    assert run is not None
    assert device.home_status(run.since_ns)["home_state"] == "moving"
    when = run.since_ns + int((run.trajectory.duration_s + HOME_SETTLE_S + 1) * SECOND)
    assert _tick(device, bus, when) == pytest.approx(-70)
    assert device.home_status(when)["home_state"] == "holding"
    return device, bus, when


def test_trajectory_velocity_is_the_derivative_of_the_reference():
    trajectory = Trajectory([0.0, 100.0], [1000.0, 100.0], max_speed=400)
    mid, dt = trajectory.duration_s / 2, 1e-4
    numeric = (trajectory.at(mid + dt)[0] - trajectory.at(mid - dt)[0]) / (2 * dt)
    assert trajectory.velocity(mid)[0] == pytest.approx(numeric, rel=1e-3)
    assert trajectory.velocity(mid) == pytest.approx([400.0, 0.0])
    assert trajectory.velocity(-1) == [0.0, 0.0]
    assert trajectory.velocity(trajectory.duration_s) == [0.0, 0.0]


def test_home_keeps_the_homing_spring():
    device, _ = leader_device()
    device.begin_home(GOAL, max_speed=200, tolerance=5, name="ready")
    assert device.home is not None
    assert device.home.springs == {0: (1.0, 20, 80, 0.0), 1: (1.0, 20, 80, 0.0)}


def test_home_spring_override_is_capped_by_the_law():
    device, bus = leader_device()
    device.begin_home(GOAL, max_speed=200, tolerance=5, name="ready", spring=(2.0, 25))
    run = device.home
    assert run is not None
    assert run.springs == {0: (2.0, 25, 80, 0.0), 1: (2.0, 25, 80, 0.0)}
    when = run.since_ns + int(run.trajectory.duration_s * SECOND)
    assert _tick(device, bus, when) == pytest.approx(-75)
    assert bus.goal_current[0] == pytest.approx(80)


def test_home_damping_uses_the_reference_and_measured_velocities():
    device, bus = leader_device()
    device.begin_home(
        {"b": 2248}, max_speed=100, tolerance=5, name="ready", damping=0.1
    )
    run = device.home
    assert run is not None
    assert run.springs[1][3] == 0.1
    when = run.since_ns + round(run.trajectory.duration_s * SECOND / 2)
    bus.values[1] = 2148  # at the reference position halfway through the move
    assert _tick(device, bus, when) == pytest.approx(
        -40
    )  # reference moves at 100 counts/s
    bus.velocities[1] = 100
    assert _tick(device, bus, when) == pytest.approx(-50)  # no velocity error


def test_release_fades_the_springs_out_then_ends_the_move():
    device, bus, when = _held_home(release_s=0.25)
    device.end_home(fade=True, now_ns=when)
    assert device.home_status(when)["home_state"] == "releasing"
    hz = 120
    currents = [_tick(device, bus, when + k * SECOND // hz) for k in range(hz // 4 + 1)]
    steps = np.diff(currents)
    assert currents[0] == pytest.approx(-70) and currents[-1] == pytest.approx(-50)
    assert np.all(steps >= -1e-9)
    assert steps.max() <= np.pi / 2 * 20 / 0.25 / hz * 1.001
    assert all(-80 <= current <= 80 for current in currents)
    assert device.home is None and device.home_status(when + SECOND) == {}
    assert _tick(device, bus, when + SECOND) == pytest.approx(-50)


def test_release_without_release_s_lets_go_at_once():
    device, bus, when = _held_home()
    device.end_home(fade=True, now_ns=when)
    assert device.home is None
    assert _tick(device, bus, when + SECOND // 100) == pytest.approx(-50)


def test_limp_during_the_fade_ends_it():
    device, bus, when = _held_home(release_s=0.25)
    device.end_home(fade=True, now_ns=when)
    assert device.home_status(when)["home_state"] == "releasing"
    device.limp()
    assert device.home is None
    assert bus.goal_current[:2] == [0.0, 0.0]
    assert bus.torque[:2] == [False, False]


def test_home_fades_out_after_settling():
    device, bus = leader_device()
    device.begin_home(GOAL, max_speed=200, tolerance=5, name="ready", release_s=0.25)
    run = device.home
    assert run is not None and run.settle_s == HOME_SETTLE_S
    when = run.since_ns + int((run.trajectory.duration_s + HOME_SETTLE_S) * SECOND) + 1
    assert _tick(device, bus, when) == pytest.approx(-70)
    assert device.home is run and device.home_status(when)["home_state"] == "releasing"
    assert _tick(device, bus, when + SECOND // 4) == pytest.approx(-50)
    assert device.home is None
    result = device.home_status(when + SECOND // 4)
    assert result["home_state"] == "short"
    assert result["home_far"] == {"a": -1000, "b": 1000}


def test_home_release_can_keep_the_measured_position():
    device, bus = leader_device()
    device.begin_home(
        {**GOAL, "c": 2248}, max_speed=200, tolerance=5, name="ready", release_s=0.25
    )
    run = device.home
    assert run is not None
    when = run.since_ns + SECOND
    device.end_home(hold_current=True, fade=True, now_ns=when)
    end = when + SECOND // 4
    _tick(device, bus, end)
    assert device.home is None
    _tick(device, bus, end + SECOND // 100)
    assert bus.values[2] == 2048
