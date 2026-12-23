"""In-memory bus for tests and mock configurations.

Position modes move instantly to the goal while torque is on. Current mode keeps
the position and records the goal current, so control laws can be tested. With a
`MockMotion` some joints are read moving, as if a hand moved them.
"""

from __future__ import annotations

import math
import time
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass

from ..core.checks import names, positive, unknown_keys
from ..errors import ConfigError
from .base import Health, JointState
from .dynamixel_table import OPERATING_MODES


@dataclass(frozen=True)
class MockMotion:
    """An imaginary hand on a mock bus: a sine that starts from zero at the first read."""

    amplitude: float  # in the unit of the bus
    period_s: float
    joints: tuple[int, ...]  # indices on the bus

    def at(self, t: float) -> tuple[float, float]:
        """Offset and velocity `t` seconds after the first read."""
        w = 2 * math.pi / self.period_s
        return self.amplitude * math.sin(w * t), self.amplitude * w * math.cos(w * t)


def parse_mock_motion(
    raw: object, joint_names: Sequence[str], where: str, held: Collection[str] = ()
) -> MockMotion:
    """`{amplitude, period_s, joints}` of an input's YAML. `held` joints are kept in place
    by the input's motors: they do not move, and naming one is refused."""
    if not isinstance(raw, Mapping):
        raise ConfigError(f"{where}: expected a mapping with amplitude and period_s")
    unknown_keys(raw, ("amplitude", "period_s", "joints"), where)
    amplitude = positive(raw.get("amplitude"), f"{where}.amplitude")
    period_s = positive(raw.get("period_s"), f"{where}.period_s")
    if "joints" in raw:
        chosen = names(raw["joints"], f"{where}.joints")
        if unknown := sorted(set(chosen) - set(joint_names)):
            raise ValueError(f"{where}.joints: unknown joints {unknown}")
        if fixed := sorted(set(chosen) & set(held)):
            raise ValueError(
                f"{where}.joints: {fixed} do not move: their control law holds them"
            )
    else:
        chosen = tuple(j for j in joint_names if j not in held)
    return MockMotion(amplitude, period_s, tuple(joint_names.index(j) for j in chosen))


class MockBus:
    def __init__(
        self,
        initial: float = 2048,
        dimension: int = 17,
        modes: list[int] | None = None,
        motion: MockMotion | None = None,
    ):
        self.values = [float(initial)] * dimension
        self.velocities = [0.0] * dimension
        self.enabled = False
        self.torque = [False] * dimension
        self.modes = (
            list(modes)
            if modes is not None
            else [OPERATING_MODES["position"]] * dimension
        )
        self.goal_current = [0.0] * dimension
        self.health = Health([0] * dimension, [30.0] * dimension)
        self.eeprom_writes: list[tuple[str, list[int], list[int]]] = []
        self.fail = False  # fault injection: every read and write raises
        self.watchdog = [0] * dimension  # -1 once fired (fault injection)
        # added when reading, never stored: the laws of a leader write `values` every tick
        self.motion = motion
        self.motion_since: float | None = None  # the first read

    def _check(self) -> None:
        if self.fail:
            raise ConnectionError("mock bus failure")

    def _measured(self) -> tuple[list[float], list[float]]:
        """Positions and velocities as read: the stored ones, moved by `motion`."""
        positions, velocities = self.values.copy(), self.velocities.copy()
        if self.motion is not None:
            now = time.monotonic()
            if self.motion_since is None:
                self.motion_since = now
            offset, velocity = self.motion.at(now - self.motion_since)
            for i in self.motion.joints:
                positions[i] += offset
                velocities[i] += velocity
        return positions, velocities

    def read_positions(self) -> list[float]:
        self._check()
        return self._measured()[0]

    def read_state(self) -> JointState:
        self._check()
        return JointState(*self._measured(), self.goal_current.copy())

    def read_health(self) -> Health:
        self._check()
        return self.health

    def read_health_field(self, name: str) -> list[int]:
        self._check()
        if name == "bus_watchdog":
            fired = self.health.watchdog_fired
            return [-1] * len(self.watchdog) if fired else self.watchdog.copy()
        if name == "hardware_error":
            return list(self.health.hardware_error)
        if name == "present_temperature":
            return [round(t) for t in self.health.temperature_c]
        raise KeyError(name)

    def read_register(self, name: str) -> list[int]:
        self._check()
        if name == "operating_mode":
            return self.modes.copy()
        if name == "torque_enable":
            return [int(t) for t in self.torque]
        if name == "bus_watchdog":
            return self.watchdog.copy()
        raise KeyError(name)

    def write_positions(self, values: list[float]) -> None:
        self.write_goal_positions(list(range(len(self.values))), values)

    def write_goal_positions(self, indices: list[int], values: list[float]) -> None:
        self._check()
        for i, v in zip(indices, values, strict=True):
            if self.modes[i] != OPERATING_MODES["current"]:
                self.values[i] = float(v)

    def write_goal_currents(self, indices: list[int], values_mA: list[float]) -> None:
        self._check()
        for i, v in zip(indices, values_mA, strict=True):
            self.goal_current[i] = float(v)

    def set_torque(self, indices: list[int], on: bool) -> None:
        self._check()
        for i in indices:
            self.torque[i] = on
        self.enabled = any(self.torque)

    def write_eeprom(self, name: str, indices: list[int], values: list[int]) -> None:
        self._check()
        if any(self.torque[i] for i in indices):
            raise RuntimeError("torque must be off before writing EEPROM")
        self.eeprom_writes.append((name, list(indices), list(values)))
        if name == "operating_mode":
            for i, v in zip(indices, values, strict=True):
                self.modes[i] = v

    def enable_torque(self) -> None:
        self.set_torque(list(range(len(self.values))), True)

    def disable_torque(self) -> None:
        self.set_torque(list(range(len(self.values))), False)

    def close(self) -> None:
        self.torque = [False] * len(self.values)
        self.enabled = False
