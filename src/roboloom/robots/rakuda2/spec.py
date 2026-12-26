"""Rakuda2 hardware description: 17 Dynamixel joints in robopy's canonical order.

Shared by the follower and by Rakuda-mini, its teleoperation arm (`roboloom.inputs.rakuda_mini`).
"""

from __future__ import annotations

import sys

from ...core.checks import names
from ...drivers.dynamixel_table import model_by_name
from ...drivers.mock import MockBus
from ..base import JointBus

JOINTS = (
    "torso_yaw",
    "head_yaw",
    "head_pitch",
    "r_arm_sh_pitch1",
    "r_arm_sh_roll",
    "r_arm_sh_pitch2",
    "r_arm_el_yaw",
    "r_arm_wr_roll",
    "r_arm_wr_yaw",
    "r_arm_grip",
    "l_arm_sh_pitch1",
    "l_arm_sh_roll",
    "l_arm_sh_pitch2",
    "l_arm_el_yaw",
    "l_arm_wr_roll",
    "l_arm_wr_yaw",
    "l_arm_grip",
)
MOTOR_IDS = (27, 28, 29, 1, 3, 5, 7, 9, 11, 31, 2, 4, 6, 8, 10, 12, 30)
# joints several controllers can drive separately (`type: parts`)
PARTS = {
    "body": JOINTS[0:3],
    "right_arm": JOINTS[3:9],
    "right_gripper": JOINTS[9:10],
    "left_arm": JOINTS[10:16],
    "left_gripper": JOINTS[16:17],
}
UNIT = "dynamixel_count"

_SHOULDER = (
    "torso_yaw",
    "r_arm_sh_pitch1",
    "r_arm_sh_roll",
    "l_arm_sh_pitch1",
    "l_arm_sh_roll",
)
FOLLOWER_MODELS = tuple(
    "XM540-W270" if j in _SHOULDER else "XM430-W350" for j in JOINTS
)
RAKUDA_MINI_MODELS = tuple(
    "XM430-W350" if j == "torso_yaw" else "XC330-T288" for j in JOINTS
)

# EEPROM registers verified at startup; a node YAML `registers:` section can name more.
# Values: operating_mode/drive_mode/shutdown raw, current_limit in mA, return_delay in us.
REGISTERS = (
    "operating_mode",
    "drive_mode",
    "homing_offset",
    "current_limit",
    "return_delay",
    "shutdown",
)


COUNTS_PER_TURN = 4096  # Dynamixel X series position resolution
# the tip link of each arm in model/assembly_2.urdf (the fixed gripper mount), and the
# joint frame both arms hang from
ARM_TIP = {"right_arm": "gripper_right_dof", "left_arm": "gripper_left_dof"}
ARM_BASE = "torso_yaw_dof"


def used_joints(cfg: dict, name: str) -> tuple[str, ...]:
    """The joints a node uses: its `joints:`, in the robot's order; all 17 without it."""
    if cfg.get("joints") is None:
        return JOINTS
    used = names(cfg["joints"], f"{name}.joints")
    if unknown := [j for j in used if j not in JOINTS]:
        raise ValueError(
            f"{name}.joints: Rakuda2 has no {', '.join(unknown)}; its joints are "
            f"{', '.join(JOINTS)}"
        )
    ordered = tuple(j for j in JOINTS if j in used)
    if used != ordered:
        raise ValueError(
            f"{name}.joints: write them in the robot's order: {', '.join(ordered)}"
        )
    return used


def left_out_joints(cfg: dict, name: str) -> tuple[str, ...]:
    """The joints of the robot that the node's `joints:` does not name."""
    used = used_joints(cfg, name)
    return tuple(j for j in JOINTS if j not in used)


def leave_out_hint(cfg: dict) -> str:
    """For a list that is too short: how to use only some of the joints."""
    if cfg.get("joints") is not None:
        return ""
    return "; to use only some of the 17 joints, name them in `joints`"


def check_motor_ids(cfg: dict, name: str) -> None:
    used = used_joints(cfg, name)
    ids = [MOTOR_IDS[JOINTS.index(j)] for j in used]
    if cfg.get("motor_ids") != ids:
        raise ValueError(
            f"{name}: Rakuda2 motor IDs/order must match explicit canonical mapping "
            f"{ids}{leave_out_hint(cfg)}"
        )


def expected_registers(cfg: dict, name: str) -> dict[str, dict[str, float]]:
    """`registers: {operating_mode: {default: 3, r_arm_grip: 5}, ...}` -> per-joint values
    of all 17 motors, also of those `joints:` leaves out: they are checked too.

    With a `control` section, Operating Mode follows from the laws; listed values must agree.
    """
    raw = cfg.get("registers")
    has_control = "control" in cfg
    if (
        not isinstance(raw, dict)
        or not set(raw) <= set(REGISTERS)
        or ("operating_mode" not in raw and not has_control)
    ):
        raise ValueError(
            f"{name}.registers must list operating_mode (or use control) and may list {', '.join(REGISTERS[1:])}"
        )
    out: dict[str, dict[str, float]] = {}
    for register, values in raw.items():
        if not isinstance(values, dict) or not set(values) <= {"default", *JOINTS}:
            raise ValueError(
                f"{name}.registers.{register}: map 'default' or joint names to values"
            )
        default = values.get("default")
        chosen = {j: values.get(j, default) for j in JOINTS}
        out[register] = {j: float(v) for j, v in chosen.items() if v is not None}
    if has_control:
        from ...control.device import expected_modes, parse_groups

        joints = used_joints(cfg, name)
        derived = expected_modes(parse_groups(cfg["control"], joints, name))
        clash = [
            j
            for j, v in out.get("operating_mode", {}).items()
            if j in derived and derived[j] != v
        ]
        if clash:
            raise ValueError(
                f"{name}: registers.operating_mode disagrees with control laws for {clash}"
            )
        out["operating_mode"] = {**out.get("operating_mode", {}), **derived}
    return out


def mock_modes(cfg: dict, name: str) -> list[int]:
    """Operating modes a commissioned robot would report, for the mock bus."""
    modes = expected_registers(cfg, name).get("operating_mode", {})
    return [int(modes.get(j, 3)) for j in used_joints(cfg, name)]


def open_rakuda_bus(
    port: str,
    mock: bool,
    models: tuple[str, ...],
    cfg: dict,
    name: str,
    limits: list[dict] | None = None,
) -> JointBus:
    """Open the bus and refuse to continue when the motors' EEPROM differs from `cfg.registers`.

    The bus has the joints of `used_joints`. All 17 motors are checked first. What the
    others then do is the node's `unused:`: with `hold` they stay on the bus and are held
    (`HeldJointsBus`); otherwise (a leader always) they must be without torque already,
    and nothing is ever written to them.
    """
    used, left_out = used_joints(cfg, name), left_out_joints(cfg, name)
    hold = bool(left_out) and cfg.get("unused") == "hold"
    if mock:
        return MockBus(dimension=len(used), modes=mock_modes(cfg, name))
    from ...drivers.dynamixel import DynamixelBus, latency_timer_ms, verify
    from .held import HeldJointsBus, check_limp, not_holdable

    latency = latency_timer_ms(port)
    if latency is not None and latency > 1:
        print(
            f"{name}: {port} latency_timer is {latency} ms; set it to 1 ms for full bus speed",
            file=sys.stderr,
        )
    bus = DynamixelBus(port, list(MOTOR_IDS), [model_by_name(m) for m in models])
    try:
        by_name = {limit["name"]: limit for limit in limits or []}
        problems = verify(
            bus,
            list(JOINTS),
            expected_registers(cfg, name),
            None if limits is None else [by_name.get(j) for j in JOINTS],
        )
        if hold:
            problems += not_holdable(bus, JOINTS, left_out)
        if problems:
            raise RuntimeError(
                f"{name}: motor configuration differs from {name} YAML:\n  "
                + "\n  ".join(problems)
            )
        if left_out and not hold:
            check_limp(bus, JOINTS, left_out, name, can_hold="unused" in cfg)
            bus.close()  # the others are never addressed again
            at = [JOINTS.index(j) for j in used]
            bus = DynamixelBus(
                port,
                [MOTOR_IDS[i] for i in at],
                [model_by_name(models[i]) for i in at],
            )
        bus.set_bus_watchdog(cfg.get("bus_watchdog_ms"))
        if not bus.use_fast_read():
            print(f"{name}: {port}: {bus.read_note}", file=sys.stderr)
    except BaseException:
        bus.close()
        raise
    return HeldJointsBus(bus, JOINTS, used, name) if hold else bus
