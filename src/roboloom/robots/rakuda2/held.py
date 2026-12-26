"""The joints a configuration leaves out of `joints:` (`unused: hold | torque_off`).

A motor nobody addresses is not limp: it keeps whatever the last run left it with, often
torque and a goal, with nothing watching its temperature. So the left-out joints are either
held on purpose (`HeldJointsBus`) or must be without torque before anything starts
(`check_limp`). roboloom never switches their torque off by itself: an arm would fall.
"""

from __future__ import annotations

from collections.abc import Sequence

from ...drivers.base import Health, JointState
from ...drivers.dynamixel import DynamixelBus
from ...drivers.dynamixel_table import OPERATING_MODES

# the modes in which a motor with torque keeps a goal position
HOLDING_MODES = {
    OPERATING_MODES[m] for m in ("position", "extended_position", "current_position")
}


def check_limp(
    bus: DynamixelBus,
    joints: Sequence[str],
    left_out: Sequence[str],
    name: str,
    can_hold: bool,
) -> None:
    """Refuse to go on while a left-out joint has torque. Reads only."""
    torque = dict(zip(joints, bus.read_register("torque_enable"), strict=True))
    if on := [j for j in left_out if torque[j]]:
        raise RuntimeError(
            f"{name}: {', '.join(on)} still have torque, but `joints` leaves them out and "
            "expects them limp. roboloom does not switch it off by itself, because an arm "
            f"would fall. Support the arms, then run {name} once with all 17 joints and "
            "`release` it, or cut the motors' power"
            + ("; to keep them stiff instead, set `unused: hold`" if can_hold else "")
        )


def not_holdable(
    bus: DynamixelBus, joints: Sequence[str], left_out: Sequence[str]
) -> list[str]:
    """The left-out joints whose operating mode would not keep a position."""
    modes = dict(zip(joints, bus.read_register("operating_mode"), strict=True))
    return [
        f"{j}: operating_mode {modes[j]} keeps no position; `unused: hold` needs one of "
        f"{sorted(HOLDING_MODES)}"
        for j in left_out
        if modes[j] not in HOLDING_MODES
    ]


class HeldJointsBus:
    """The bus of all motors, showing only the `used` joints; the others are held.

    Until torque goes on nothing is written to the others. `enable_torque` reads where
    they are, makes that their goal, checks that every motor without torque (also of the
    used joints) took its goal, then gives torque to every motor. From then on each write
    repeats those goals unchanged, `read_health` covers every motor, and `disable_torque`
    releases every joint.
    """

    def __init__(
        self,
        bus: DynamixelBus,
        joints: Sequence[str],
        used: Sequence[str],
        name: str,
    ) -> None:
        self.bus = bus  # `bus` as in a JointDevice: the status line looks there
        self.joints, self.name = tuple(joints), name
        self.used = [i for i, j in enumerate(joints) if j in used]
        self.others = [i for i, j in enumerate(joints) if j not in used]
        self.held: dict[int, float] | None = None  # goals of the others, while held
        self.sent: dict[int, float] = {}  # goals last written to the used joints

    def _used(self, values: Sequence[float]) -> list[float]:
        return [values[i] for i in self.used]

    def read_positions(self) -> list[float]:
        return self._used(self.bus.read_positions())

    def read_state(self) -> JointState:
        state = self.bus.read_state()
        return JointState(
            self._used(state.positions),
            None if state.velocities is None else self._used(state.velocities),
            None if state.currents_mA is None else self._used(state.currents_mA),
        )

    def read_health_field(self, name: str) -> list[int]:
        """Of every motor, also of the held ones: a fault of theirs stops the robot too."""
        return self.bus.read_health_field(name)

    def read_health(self) -> Health:
        return self.bus.read_health()

    def write_positions(self, values: list[float]) -> None:
        self.sent = dict(zip(self.used, values, strict=True))
        goals = self.sent | (self.held or {})
        self.bus.write_goal_positions(sorted(goals), [goals[i] for i in sorted(goals)])

    def enable_torque(self) -> None:
        positions = self.bus.read_positions()
        held = {i: positions[i] for i in self.others}
        self.bus.write_goal_positions(list(held), list(held.values()))
        # A motor refuses a goal outside its EEPROM position limits and keeps the old one,
        # to which torque would send the joint at full speed. One that has torque already
        # follows the goal it kept: nothing moves.
        goals = self.bus.read_register("goal_position")
        on = self.bus.read_register("torque_enable")
        refused = [
            f"{self.joints[i]} is at {x:.0f} but its motor kept the goal {goals[i]}"
            for i, x in sorted((self.sent | held).items())
            if goals[i] != round(x) and not on[i]
        ]
        if refused:
            raise RuntimeError(
                f"{self.name}: cannot give torque: {'; '.join(refused)}. Torque stays as "
                "it was. Move them by hand inside the motors' position limits (roboloom "
                "probe shows them), then start again"
            )
        self.held = held
        self.bus.enable_torque()

    def disable_torque(self) -> None:
        self.bus.disable_torque()
        self.held = None

    def close(self) -> None:
        self.bus.close()
