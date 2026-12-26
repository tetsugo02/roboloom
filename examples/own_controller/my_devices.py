"""The leader and the follower of this example: two joints each, with mock buses.

A robot that already has a `joint` controller does not need this file. Start from
`MyLeader` for an input device roboloom does not ship, and from `examples/own_robot`
for a follower.
"""

from __future__ import annotations

from roboloom.core.traits import SafetyTraits
from roboloom.drivers.mock import MockBus, MockMotion
from roboloom.inputs.base import InputDevice, JointInput
from roboloom.robots.base import FOLLOWER_KEYS, Follower, JointBus

JOINTS = ("shoulder", "elbow")


class MyLeader(JointInput):
    """A leader arm moved by hand. The base class turns its positions into samples,
    dataset columns and rows, so only the bus is left to write."""

    keys = (*InputDevice.keys, "address")  # `type`, `poll_hz` and its own
    safety_traits = SafetyTraits(torque_off="falls", unattended="torque_off")

    def __init__(self, name: str, cfg: dict):
        super().__init__(name, cfg, JOINTS, "rad")
        self.address = str(cfg.get("address"))

    def device_ids(self) -> tuple[str, ...]:
        return (self.address,)

    def open_bus(self, mock: bool) -> JointBus:
        """The node calls `read_positions` `poll_hz` times a second, and `close`."""
        if mock:  # as if a hand moved both joints by 0.2 rad, back and forth in 4 s
            hand = MockMotion(amplitude=0.2, period_s=4.0, joints=(0, 1))
            return MockBus(initial=0.0, dimension=len(JOINTS), motion=hand)
        raise NotImplementedError(f"{self.name}: connect to {self.address} here")


class MyArm(Follower):
    model = "my_arm"
    keys = (*FOLLOWER_KEYS, "address")
    # `unattended` is unknown until `roboloom check-hold` measures it on the hardware
    safety_traits = SafetyTraits(torque_off="falls", unattended="unknown")

    def __init__(self, name: str, cfg: dict):
        super().__init__(name, cfg, JOINTS, "rad")
        self.address = str(cfg.get("address"))

    def device_ids(self) -> tuple[str, ...]:
        return (self.address,)

    def open_bus(self, mock: bool) -> JointBus:
        if mock:
            return MockBus(initial=0.0, dimension=len(JOINTS))
        raise NotImplementedError(f"{self.name}: connect to {self.address} here")
