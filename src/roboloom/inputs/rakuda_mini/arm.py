"""Rakuda-mini arm: joint intents with optional per-group motor control laws."""

from __future__ import annotations

from ...control.device import law_class, return_spring_law
from ...control.laws import Position
from ...core.checks import identity
from ...core.traits import SafetyTraits
from ...drivers.mock import MockBus, MockMotion, parse_mock_motion
from ...robots.base import JointBus
from ...robots.rakuda2.spec import (
    JOINTS,
    MOTOR_IDS,
    RAKUDA_MINI_MODELS,
    UNIT,
    check_motor_ids,
    expected_registers,
    mock_modes,
    open_rakuda_bus,
    used_joints,
)
from ..base import JointInput


class RakudaMini(JointInput):
    keys = (
        "type",
        "poll_hz",
        "joints",
        "control",
        "bus_watchdog_ms",
        "port",
        "motor_ids",
        "registers",
        "mock_motion",
    )
    # the arms fall without torque; closing the reader releases every joint
    safety_traits = SafetyTraits(torque_off="falls", unattended="torque_off")
    mock_motion: MockMotion | None = None  # of the mock bus only; None: it stays still

    def __init__(self, name: str, cfg: dict):
        super().__init__(name, cfg, used_joints(cfg, name), UNIT)
        check_motor_ids(cfg, name)
        expected_registers(cfg, name)
        self.port = identity(cfg.get("port"), f"{name}.port")
        if cfg.get("mock_motion") is not None:
            self.mock_motion = parse_mock_motion(
                cfg["mock_motion"],
                self.joint_names,
                f"{name}.mock_motion",
                self._held_joints(),
            )

    def _held_joints(self) -> set[str]:
        """Joints whose motors keep a pose, so no hand moves them (not the triggers: a
        return spring gives way)."""
        return {
            joint
            for g in self.control or []
            if issubclass(law_class(g.law), Position)
            and not return_spring_law(law_class(g.law), g.cfg)
            for joint in g.joints
        }

    def expected_eeprom(
        self,
    ) -> tuple[list[str], list[int], dict[str, dict[str, float]]]:
        """Joints, motor IDs and the EEPROM values `roboloom commission` writes: of all 17
        motors, since the start checks those of unused joints too."""
        return list(JOINTS), list(MOTOR_IDS), expected_registers(self.cfg, self.name)

    def current_limits_mA(self) -> dict[str, float]:
        return expected_registers(self.cfg, self.name).get("current_limit", {})

    def device_ids(self) -> tuple[str, ...]:
        return (self.port,)

    def open_bus(self, mock: bool) -> JointBus:
        if mock and self.mock_motion is not None:  # never on hardware
            modes = mock_modes(self.cfg, self.name)
            return MockBus(
                dimension=len(self.joint_names), modes=modes, motion=self.mock_motion
            )
        return open_rakuda_bus(self.port, mock, RAKUDA_MINI_MODELS, self.cfg, self.name)
