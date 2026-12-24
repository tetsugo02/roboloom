"""`joints:` of the Rakuda2 follower and leader: a configuration that uses some of the 17
joints, and what the others do meanwhile (`unused: hold | torque_off`).

The bus tests run the real driver over the registers of 17 simulated motors, so they see
what each motor is sent, by ID and in order."""

from __future__ import annotations

import time
from copy import deepcopy
from dataclasses import replace

import numpy as np
import pytest
import yaml
from conftest import make_fake_session, mock_project, rakuda2_tree

from roboloom import setup
from roboloom.config import load_config, parse_config
from roboloom.control.homing import load_pose
from roboloom.controllers.base import FollowerView
from roboloom.core.protocol import Envelope, Publisher
from roboloom.drivers import dynamixel
from roboloom.drivers.dynamixel_table import REGISTERS, model_by_name
from roboloom.errors import ConfigError
from roboloom.inputs.rakuda_mini.arm import RakudaMini
from roboloom.recording.schema import features
from roboloom.robots.rakuda2 import spec
from roboloom.robots.rakuda2.follower import RakudaFollower
from roboloom.robots.rakuda2.spec import JOINTS, MOTOR_IDS, PARTS
from roboloom.robots.safety import FollowerSafety, make_command

RIGHT = JOINTS[3:10]  # the right arm and its gripper
RIGHT_IDS = [1, 3, 5, 7, 9, 11, 31]
LEFT_OUT = tuple(j for j in JOINTS if j not in RIGHT)
ID = dict(zip(JOINTS, MOTOR_IDS, strict=True))
LEFT_OUT_IDS = [ID[j] for j in LEFT_OUT]


def _use(node: dict, joints=RIGHT, **keys) -> dict:
    """The node file `node` of the template, cut down to `joints`."""
    at = [JOINTS.index(j) for j in joints]
    node.update(joints=list(joints), motor_ids=[MOTOR_IDS[i] for i in at], **keys)
    if "limits" in node:
        node["limits"] = [node["limits"][i] for i in at]
        currents = node["health"]["max_current_mA"]
        node["health"]["max_current_mA"] = [currents[i] for i in at]
    else:  # a leader: its groups keep their joints that are used
        groups = [
            {**g, "joints": [j for j in g["joints"] if j in joints]}
            for g in node["control"]
        ]
        node["control"] = [g for g in groups if g["joints"]]
    return node


def _tree(joints=RIGHT, leader=False, **keys) -> dict:
    tree = deepcopy(rakuda2_tree([]))
    _use(tree["followers"]["follower"], joints, **{"unused": "hold", **keys})
    if leader:
        _use(tree["inputs"]["leader"], joints)
    return tree


def _follower(joints=RIGHT, change=None, **keys) -> RakudaFollower:
    cfg = _tree(joints, **keys)["followers"]["follower"]
    if change is not None:
        change(cfg)
    return RakudaFollower("follower", cfg)


def _leader(change=None) -> RakudaMini:
    cfg = _use(deepcopy(rakuda2_tree([])["inputs"]["leader"]))
    if change is not None:
        change(cfg)
    return RakudaMini("leader", cfg)


# -- the configuration -----------------------------------------------------------------


def test_the_robot_description_stays_as_it_is():
    assert len(JOINTS) == len(MOTOR_IDS) == 17
    assert sum(PARTS.values(), ()) == JOINTS
    assert RakudaFollower.PARTS is PARTS


@pytest.mark.parametrize("listed", [None, "all", "null"])
def test_without_joints_or_with_every_joint_nothing_changes(listed):
    tree = deepcopy(rakuda2_tree([]))
    plain = parse_config(deepcopy(tree))
    for node in (tree["followers"]["follower"], tree["inputs"]["leader"]):
        if listed is not None:
            node["joints"] = list(JOINTS) if listed == "all" else None
    cfg = parse_config(tree)
    follower = cfg.followers["follower"]
    assert follower.joint_names == cfg.inputs["leader"].joint_names == JOINTS
    assert follower.parts() == PARTS and follower.held_joints == ()
    assert features(cfg) == features(plain)
    before = plain.followers["follower"]
    assert follower.expected_eeprom() == before.expected_eeprom()
    assert follower.safety_config() == before.safety_config()


@pytest.mark.parametrize("unused", ["hold", "torque_off"])
def test_only_the_used_joints_are_recorded_and_commanded(unused):
    cfg = parse_config(_tree(leader=True, unused=unused))
    follower = cfg.followers["follower"]
    assert follower.joint_names == cfg.inputs["leader"].joint_names == RIGHT
    recorded = features(cfg)
    named = [f"follower.{j}" for j in RIGHT]
    for key in ("action", "observation.state", "observation.effort"):
        assert recorded[key]["names"] == named and recorded[key]["shape"] == (7,)
    assert recorded["observation.leader"]["names"] == list(RIGHT)
    assert [limit["name"] for limit in follower.limits] == list(RIGHT)


def test_a_whole_leader_drives_some_joints_of_the_follower():
    cfg = parse_config(_tree())
    assert cfg.inputs["leader"].joint_names == JOINTS
    pairs = cfg.controllers["controller"].mapping
    assert [(p["leader"], p["follower"]) for p in pairs] == [(j, j) for j in RIGHT]


def _shorter_limits(f):
    f["limits"] = f["limits"][3:10]


def _shorter_ids(f):
    f["motor_ids"] = RIGHT_IDS


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (_shorter_limits, r"follower\.limits needs 17 explicit bounds.*`joints`"),
        (_shorter_ids, r"canonical mapping.*\[27, 28.*30\].*`joints`"),
    ],
)
def test_shortening_a_list_alone_says_how_to_leave_joints_out(change, message):
    tree = rakuda2_tree([])
    change(tree["followers"]["follower"])
    with pytest.raises(ValueError, match=message):
        parse_config(tree)


def test_the_leader_says_it_too():
    tree = rakuda2_tree([])
    _shorter_ids(tree["inputs"]["leader"])
    with pytest.raises(ValueError, match=r"leader: .*canonical mapping.*`joints`"):
        parse_config(tree)


@pytest.mark.parametrize(
    ("keys", "message"),
    [
        (
            {"unused": None},
            r"follower\.unused: .*torso_yaw.*l_arm_grip.*hold.*torque_off",
        ),
        ({"unused": "limp"}, r"follower\.unused: .*hold.*torque_off.*'limp'"),
        ({"unused": True}, r"follower\.unused: .*hold.*torque_off"),
        ({"joints": []}, r"follower\.joints: expected unique, non-empty"),
        ({"joints": ["r_arm_grip"] * 2}, r"follower\.joints: expected unique"),
        ({"joints": "r_arm_grip"}, r"follower\.joints: expected unique"),
        ({"joints": ["elbow"]}, r"follower\.joints: .*elbow.*r_arm_el_yaw"),
        (
            {"joints": [*RIGHT[1:], RIGHT[0]]},
            r"follower\.joints: .*order.*sh_pitch1, r",
        ),
        (
            {"motor_ids": list(MOTOR_IDS)},
            r"canonical mapping.*\[1, 3, 5, 7, 9, 11, 31\]",
        ),
        (
            {"motor_ids": RIGHT_IDS[::-1]},
            r"canonical mapping.*\[1, 3, 5, 7, 9, 11, 31\]",
        ),
        (
            {"limits": rakuda2_tree([])["followers"]["follower"]["limits"]},
            "needs 7 exp",
        ),
        ({"health": {"max_current_mA": [400] * 17}}, "max_current_mA needs one value"),
        ({"parts": {"look": ["head_yaw"]}}, "unknown joints.*head_yaw"),
    ],
)
def test_a_wrong_selection_is_refused_when_the_configuration_is_loaded(keys, message):
    tree = _tree()
    tree["followers"]["follower"].update(keys)
    with pytest.raises(ValueError, match=message):
        parse_config(tree)


def test_the_key_is_refused_when_it_was_left_out_altogether():
    tree = _tree()
    del tree["followers"]["follower"]["unused"]
    with pytest.raises(ValueError, match=r"follower\.unused: .*hold.*torque_off"):
        parse_config(tree)


@pytest.mark.parametrize("joints", [None, list(JOINTS)])
def test_unused_without_an_unused_joint_is_refused(joints):
    tree = rakuda2_tree([])
    tree["followers"]["follower"].update(joints=joints, unused="hold")
    with pytest.raises(ValueError, match=r"follower\.unused: .*no joint"):
        parse_config(tree)


def test_the_leader_has_no_unused_key():
    tree = _tree(leader=True)
    tree["inputs"]["leader"]["unused"] = "hold"
    with pytest.raises(ConfigError, match=r"leader: unknown keys unused"):
        parse_config(tree)


def _controlled(f):
    f["registers"].pop("operating_mode")
    f["control"] = [{"group": "arm", "law": "position", "joints": list(RIGHT)}]


def test_control_laws_need_the_other_joints_limp():
    with pytest.raises(ValueError, match=r"follower: .*control.*unused: hold"):
        _follower(change=_controlled)
    follower = _follower(change=_controlled, unused="torque_off")
    assert len(follower.open_device(True).read_positions()) == 7


def test_only_whole_parts_are_offered():
    """An arm without one of its joints would give the inverse kinematics another chain."""
    follower = _follower()
    assert set(follower.parts()) == {"right_arm", "right_gripper"}
    assert follower.part("right_arm").kinematics() is not None
    assert follower.kinematics("left_arm") is None  # its file is in the template
    with pytest.raises(ValueError, match="no part 'left_arm'"):
        follower.part("left_arm")
    some = _follower(joints=("torso_yaw", *RIGHT[1:]))
    assert set(some.parts()) == {"right_gripper"}
    named = _follower(joints=("torso_yaw", *RIGHT), parts={"torso": ["torso_yaw"]})
    assert set(named.parts()) == {"right_arm", "right_gripper", "torso"}


def test_a_parts_controller_moves_a_part_and_keeps_the_rest_of_the_used_joints(
    tmp_path,
):
    project = _right_project(tmp_path)
    controller = yaml.safe_load((project / "nodes/controller.yaml").read_text())
    controller.pop("couplings")
    controller["followers"] = ["follower.right_arm"]
    (project / "nodes/right.yaml").write_text(yaml.safe_dump(controller))
    (project / "nodes/controller.yaml").write_text(
        "type: parts\nfollowers: [follower]\ncommand_deadline_ms: 100\n"
        "parts: [right.yaml]\n"
    )
    cfg = load_config(project / "config.yaml", options=["right_arm"])
    held = [2048.0] * 7
    view = {"follower": FollowerView(held, held, None, "ACTIVE", 0)}
    t = 1_000_000_000
    payload = {"positions": [2100.0] * 17, "unit": "dynamixel_count"}
    msg = Envelope("joint_intent", "leader", "boot", 1, t, t, payload)
    out = cfg.controllers["controller"].update_from("leader", msg, view, t)
    sent = out["follower"].payload["positions"]
    assert len(sent) == 7 and sent[6] == 2048.0  # the gripper is driven by no part
    assert all(x > 2048.0 for x in sent[:6])


def test_the_mock_leader_moves_the_joints_it_has():
    leader = _leader(lambda c: c.update(mock_motion={"amplitude": 60, "period_s": 8}))
    bus = leader.open_bus(True)
    assert len(bus.values) == 7 and bus.motion.joints == tuple(range(7))
    with pytest.raises(ValueError, match=r"mock_motion\.joints: unknown.*head_yaw"):
        _leader(
            lambda c: c.update(
                mock_motion={"amplitude": 60, "period_s": 8, "joints": ["head_yaw"]}
            )
        )


# -- the bus: 17 simulated motors ------------------------------------------------------

BY_ADDRESS = {(r.address, r.size): name for name, r in REGISTERS.items()}
START = 1500  # where every motor lies when the test begins


class Motors:
    """Rakuda2's motors: their registers, and every write to them in order. A motor with
    torque follows its goal at once, `sag` short of it (a joint under load)."""

    def __init__(self, models: tuple[str, ...] = spec.FOLLOWER_MODELS):
        self.log: list[tuple[str, dict[int, int]]] = []
        self.buses: list[list[int]] = []  # the IDs of every bus opened
        self.opened = False
        self.sag = 0
        self.broken = False
        self.at: dict[int, dict[str, int]] = {
            motor: {
                **dict.fromkeys(REGISTERS, 0),
                "model_number": model_by_name(model),
                "firmware_version": 46,
                "operating_mode": 5 if joint.endswith("grip") else 3,
                "drive_mode": 5 if joint.endswith("grip") else 0,
                "current_limit": 20 if joint.endswith("grip") else 1193,
                "shutdown": 52,
                "max_position_limit": 4095,
                "present_temperature": 30,
                "present_position": START,
                "goal_position": 3000,  # left from an earlier run
            }
            for joint, motor, model in zip(JOINTS, MOTOR_IDS, models, strict=True)
        }

    def joint(self, joint: str) -> dict[str, int]:
        return self.at[ID[joint]]

    def write(self, name: str, values: dict[int, int]) -> None:
        if self.broken:
            raise ConnectionError("Dynamixel sync write failed")
        self.log.append((name, dict(values)))
        for motor, value in values.items():
            m = self.at[motor]
            low, high = m["min_position_limit"], m["max_position_limit"]
            inside = m["operating_mode"] != 3 or low <= value <= high
            if name != "goal_position" or inside:  # refused without an answer
                m[name] = value
            if m["torque_enable"]:
                m["present_position"] = m["goal_position"] - self.sag

    def written(self, name: str) -> list[dict[int, int]]:
        return [values for register, values in self.log if register == name]

    def left_out(self, name: str) -> list[int]:
        return [self.at[i][name] for i in LEFT_OUT_IDS]


@pytest.fixture
def motors(monkeypatch) -> Motors:
    motors = Motors()

    class Bus(dynamixel.DynamixelBus):
        """The driver, with the motors' registers in place of the serial port."""

        def __init__(self, port, motor_ids, models=None):
            assert not motors.opened, "the port is taken"  # as claim_serial would say
            motors.opened = True
            motors.buses.append(list(motor_ids))
            self.ids, self.models = list(motor_ids), models and list(models)
            self._units, self.fast_read, self.retries = None, False, 0
            self.read_note = ""

        def _read(self, address, size, fields=None):
            if motors.broken:
                raise ConnectionError("Dynamixel sync read failed")
            names = [BY_ADDRESS[f] for f in fields or [(address, size)]]
            return [[motors.at[i][n] for n in names] for i in self.ids]

        def _write(self, address, size, values, ids=None):
            pairs = zip(ids or self.ids, map(int, values), strict=True)
            motors.write(BY_ADDRESS[address, size], dict(pairs))

        def close(self):
            motors.opened = False

    monkeypatch.setattr(dynamixel, "DynamixelBus", Bus)
    return motors


def _start(follower: RakudaFollower) -> FollowerSafety:
    safety = FollowerSafety(follower.safety_config(), follower.open_device(False))
    safety.start()
    return safety


class Clock:
    """Ticks the follower at 120 Hz, in a time of its own behind the real one."""

    def __init__(self, safety: FollowerSafety):
        self.safety, self.publisher = safety, Publisher("controller")
        self.now = time.monotonic_ns() - 60 * 10**9

    def tick(self, target: list[float] | None = None) -> dict:
        self.now += 8_333_333
        if target is not None:
            command = make_command(
                self.publisher,
                follower="follower",
                unit="dynamixel_count",
                target=target,
                now_ns=self.now,
                deadline_ms=100,
            )
            self.safety.accept(replace(command, t_ready_ns=self.now))
        return self.safety.tick(self.now)[0].payload


def test_with_every_joint_the_bus_gets_what_it_got_before(motors):
    follower = RakudaFollower("follower", rakuda2_tree([])["followers"]["follower"])
    bus = follower.open_device(False)
    assert type(bus) is dynamixel.DynamixelBus and motors.buses == [list(MOTOR_IDS)]
    safety = FollowerSafety(follower.safety_config(), bus)
    safety.start()
    safety.tick()
    assert motors.log == [
        ("bus_watchdog", dict.fromkeys(MOTOR_IDS, 0)),
        ("goal_position", dict.fromkeys(MOTOR_IDS, START)),
        ("torque_enable", dict.fromkeys(MOTOR_IDS, 1)),
        ("goal_position", dict.fromkeys(MOTOR_IDS, START)),
    ]


def test_hold_writes_the_present_pose_before_torque_and_never_changes_it(motors):
    pose = {j: START + 10 * i for i, j in enumerate(JOINTS)}
    for joint, count in pose.items():
        motors.joint(joint)["present_position"] = count
    held = {ID[j]: pose[j] for j in LEFT_OUT}
    follower = _follower()
    bus = follower.open_device(False)
    # opening and reading (as `capture-pose` does) commands nothing
    assert bus.read_positions() == [pose[j] for j in RIGHT]
    assert {name for name, _ in motors.log} <= {"bus_watchdog"}

    safety = FollowerSafety(follower.safety_config(), bus)
    safety.start()
    names = [name for name, _ in motors.log]
    torque = names.index("torque_enable")
    seeded: dict[int, int] = {}
    for name, values in motors.log[:torque]:
        if name == "goal_position":
            seeded.update(values)
    assert seeded == {ID[j]: pose[j] for j in JOINTS}  # every goal, before torque
    assert motors.log[torque][1] == dict.fromkeys(MOTOR_IDS, 1)
    assert {j: motors.joint(j)["present_position"] for j in JOINTS} == pose  # no jump

    motors.sag = 7  # under load every joint reads a little below its goal
    safety.arm()
    clock = Clock(safety)
    before = len(motors.log)
    for step in range(1, 21):
        payload = clock.tick([pose[j] + 5 * step for j in RIGHT])
        assert payload["mode"] == "ACTIVE" and len(payload["positions"]) == 7
    assert motors.joint("r_arm_el_yaw")["goal_position"] == pose["r_arm_el_yaw"] + 100
    safety.stop()
    clock.tick()
    safety.home([START + 200.0] * 7, 300, "ready", clock.now)
    while safety.homing is not None:
        clock.tick()
    safety.stop(estop=True)
    clock.tick()
    assert safety.mode == "ESTOP"
    written = motors.log[before:]
    assert {name for name, _ in written} == {"goal_position"}
    for _, goals in written:  # one packet with all 17, the held goals always the same
        assert set(goals) == set(MOTOR_IDS)
        assert {i: goals[i] for i in LEFT_OUT_IDS} == held
    assert motors.left_out("torque_enable") == [1] * 10


def test_a_follower_without_torque_does_not_hold_either(motors):
    safety = _start(_follower(torque=False))
    assert safety.mode == "RELEASED"
    Clock(safety).tick()
    assert {name for name, _ in motors.log} == {"bus_watchdog"}


def test_release_frees_every_joint_and_the_operator_is_told(motors, tmp_path):
    cfg = parse_config(_tree())
    follower = cfg.followers["follower"]
    safety = _start(follower)
    safety.release()
    assert [m["torque_enable"] for m in motors.at.values()] == [0] * 17
    writes = len(motors.log)
    Clock(safety).tick()
    assert safety.mode == "RELEASED" and len(motors.log) == writes
    note = make_fake_session(tmp_path, cfg).release_note()
    assert "support" in note and "l_arm_sh_pitch1" in note and "torso_yaw" in note
    limp = parse_config(_tree(unused="torque_off"))
    whole = parse_config(rakuda2_tree([]))
    assert make_fake_session(tmp_path, limp).release_note() == (
        make_fake_session(tmp_path, whole).release_note()
    )


@pytest.mark.parametrize(
    ("register", "value", "message"),
    [
        ("hardware_error", 32, "hardware error"),
        ("present_temperature", 90, "temperature 90"),
        ("bus_watchdog", -1, "watchdog"),
    ],
)
def test_a_fault_of_a_held_joint_stops_the_robot_and_keeps_holding(
    motors, register, value, message
):
    safety = _start(_follower())
    safety.arm()
    clock = Clock(safety)
    held = motors.left_out("goal_position")
    motors.joint("l_arm_sh_pitch1")[register] = value
    for _ in range(31):  # one of the three registers every 10 ticks
        clock.tick([START + 1.0] * 7)
    assert safety.mode == "FAULT" and message in safety.reason
    assert motors.left_out("goal_position") == held
    assert motors.left_out("torque_enable") == [1] * 10  # nothing falls on a FAULT


@pytest.mark.parametrize("joints", [RIGHT, JOINTS])
def test_an_over_current_names_the_joint(motors, joints):
    """A number would count the used joints here and the robot's joints elsewhere."""
    unused = "hold" if joints is RIGHT else None
    safety = _start(_follower(joints, unused=unused))
    clock = Clock(safety)
    motors.joint("r_arm_el_yaw")["present_current"] = 1000  # 2690 mA, the limit is 2000
    for _ in range(260):  # over_current_s: 2.0 at 120 Hz
        clock.tick()
    assert safety.mode == "FAULT"
    assert safety.reason == "r_arm_el_yaw current 2690 mA > 2000 mA"


def test_a_bus_failure_latches_and_writes_nothing_more(motors):
    safety = _start(_follower())
    clock = Clock(safety)
    clock.tick()
    motors.broken = True
    clock.tick()
    motors.broken = False
    writes = len(motors.log)
    clock.tick()
    assert safety.mode == "FAULT" and len(motors.log) == writes
    assert motors.left_out("torque_enable") == [1] * 10


def _from_1000(f):
    """Software limits of r_arm_sh_roll inside an EEPROM range that starts at 1000."""
    f["limits"][RIGHT.index("r_arm_sh_roll")]["min"] = 1000


@pytest.mark.parametrize(
    ("at", "lowest"),
    [(900, 1000), (-8, 0)],  # -8: turned past zero by hand while limp
)
@pytest.mark.parametrize("joint", ["l_arm_sh_roll", "r_arm_sh_roll"])
def test_a_joint_that_cannot_take_its_goal_is_not_torqued(motors, joint, at, lowest):
    """Outside its EEPROM limits the motor refuses the goal and keeps the old one: torque
    would send the arm there at full speed, whether `joints` names the joint or not."""
    motors.joint(joint).update(present_position=at, min_position_limit=lowest)
    motors.joint("head_pitch")["torque_enable"] = 1  # says nothing about the others
    with pytest.raises(RuntimeError, match=rf"{joint} is at {at} .* 3000") as exc:
        _start(_follower(change=_from_1000))
    assert str(exc.value).count("kept the goal") == 1  # the other motors took theirs
    assert not motors.written("torque_enable")


@pytest.mark.parametrize("joint", ["l_arm_sh_roll", "r_arm_sh_roll"])
def test_a_joint_that_is_already_held_at_its_limit_does_not_stop_the_start(
    motors, joint
):
    """After a session that ended holding, a loaded joint reads a little outside the limit
    its goal is at. Its motor refuses that as a goal, but torque is on: nothing moves."""
    motors.sag = 7
    motors.joint(joint).update(
        torque_enable=1,
        min_position_limit=1000,
        goal_position=1000,
        present_position=993,
    )
    safety = _start(_follower(change=_from_1000))
    Clock(safety).tick()
    assert safety.mode == "HOLD"
    assert motors.joint(joint)["goal_position"] == 1000
    assert motors.joint(joint)["present_position"] == 993


def test_a_joint_in_a_mode_without_a_position_goal_cannot_be_held(motors):
    def unlisted(f):  # nothing in `registers` checks the mode of the left gripper
        f["registers"]["operating_mode"] = dict.fromkeys(RIGHT[:6], 3)

    motors.joint("l_arm_grip")["operating_mode"] = 0  # current mode
    with pytest.raises(RuntimeError, match=r"l_arm_grip.*operating_mode 0"):
        _follower(change=unlisted).open_device(False)
    assert not motors.log and not motors.opened


@pytest.mark.parametrize("unused", ["hold", "torque_off"])
def test_the_status_counts_the_repeated_reads(motors, unused):
    bus = _follower(unused=unused).open_device(False)
    # where the follower node looks for them
    assert isinstance(getattr(bus, "bus", bus), dynamixel.DynamixelBus)


def test_the_eeprom_of_every_motor_is_checked(motors):
    motors.joint("l_arm_el_yaw")["drive_mode"] = 1
    for unused in ("hold", "torque_off"):
        with pytest.raises(RuntimeError, match="l_arm_el_yaw: drive_mode 1"):
            _follower(unused=unused).open_device(False)
    assert not motors.log and not motors.opened


def test_the_limits_of_the_used_joints_are_checked(motors):
    motors.joint("r_arm_el_yaw")["max_position_limit"] = 2000
    motors.joint("l_arm_el_yaw")["max_position_limit"] = 2000  # has no limits here
    with pytest.raises(RuntimeError) as exc:
        _follower().open_device(False)
    assert "r_arm_el_yaw: software limits" in str(exc.value)
    assert "l_arm_el_yaw" not in str(exc.value)


def test_torque_off_never_writes_to_the_left_out_motors(motors):
    safety = _start(_follower(unused="torque_off"))
    assert motors.buses == [list(MOTOR_IDS), RIGHT_IDS]
    safety.arm()
    clock = Clock(safety)
    for _ in range(12):
        assert len(clock.tick([START + 5.0] * 7)["positions"]) == 7
    safety.stop()
    safety.release()
    assert motors.log
    for name, values in motors.log:
        assert set(values) <= set(RIGHT_IDS), name
    assert motors.left_out("goal_position") == [3000] * 10


@pytest.mark.parametrize("torque", [True, False])
def test_torque_off_refuses_to_start_while_a_left_out_joint_has_torque(motors, torque):
    motors.joint("l_arm_sh_roll")["torque_enable"] = 1
    motors.joint("head_pitch")["torque_enable"] = 1
    motors.joint("r_arm_sh_roll")["torque_enable"] = 1  # used: its torque is its own
    with pytest.raises(RuntimeError) as exc:
        _follower(unused="torque_off", torque=torque).open_device(False)
    message = str(exc.value)
    assert "head_pitch, l_arm_sh_roll" in message and "r_arm_sh_roll" not in message
    assert "Support the arms" in message and "unused: hold" in message
    assert not motors.log and not motors.opened  # nobody's torque was switched off


def test_a_leader_never_holds_the_joints_it_leaves_out(motors):
    for joint, model in zip(JOINTS, spec.RAKUDA_MINI_MODELS, strict=True):
        motors.joint(joint)["model_number"] = model_by_name(model)
        motors.joint(joint)["drive_mode"] = 5 if joint == "r_arm_grip" else 0
        motors.joint(joint)["current_limit"] = 30 if joint.endswith("grip") else 910
    motors.joint("l_arm_sh_roll")["torque_enable"] = 1
    with pytest.raises(RuntimeError) as exc:
        _leader().open(False, 15)
    assert "l_arm_sh_roll" in str(exc.value) and "unused" not in str(exc.value)
    assert not motors.log

    motors.joint("l_arm_sh_roll")["torque_enable"] = 0
    motors.buses.clear()
    reader = _leader().open(False, 15)
    assert motors.buses == [list(MOTOR_IDS), RIGHT_IDS]
    assert len(reader.read().value) == 7
    reader.close()
    for name, values in motors.log:
        assert set(values) <= set(RIGHT_IDS), name


# -- the setup steps and poses ---------------------------------------------------------


@pytest.mark.parametrize("node", ["follower", "leader"])
def test_commission_covers_every_motor(node):
    cfg = parse_config(_tree(leader=True))
    whole = parse_config(rakuda2_tree([]))
    joints, ids, registers = {**cfg.inputs, **cfg.followers}[node].expected_eeprom()
    assert (joints, ids) == (list(JOINTS), list(MOTOR_IDS))
    assert registers == {**whole.inputs, **whole.followers}[node].expected_eeprom()[2]


def test_a_pose_holds_the_used_joints_and_another_selection_is_refused(
    motors, tmp_path
):
    cfg = parse_config(_tree())
    cfg.path = str(tmp_path / "config.yaml")
    path = setup.capture_pose(cfg, "ready")
    assert not [name for name, _ in motors.log if name != "bus_watchdog"]
    assert yaml.safe_load(path.read_text())["pose"] == dict.fromkeys(RIGHT, START)
    follower = cfg.followers["follower"]

    def load(robot):
        args = (robot.name, robot.model, robot.unit, robot.joint_names, robot.limits)
        return load_pose(path, *args)

    assert set(load(follower).values) == set(RIGHT)
    with pytest.raises(ConfigError, match="joints differ"):
        load(parse_config(rakuda2_tree([])).followers["follower"])


# -- as a project ----------------------------------------------------------------------

# the files of the guide (docs/*/robots/rakuda2/index.md, "Using only some of the joints")
FOLLOWER_RIGHT = """\
extends: follower.yaml
without: [limits]
joints: [r_arm_sh_pitch1, r_arm_sh_roll, r_arm_sh_pitch2, r_arm_el_yaw, r_arm_wr_roll, r_arm_wr_yaw, r_arm_grip]
unused: hold
motor_ids: [1, 3, 5, 7, 9, 11, 31]
health:
  max_current_mA: [3500, 3500, 2000, 2000, 2000, 2000, 400]
limits:
- {name: r_arm_sh_pitch1, min: 0, max: 4095, max_speed: 3072, max_jump: 300}
- {name: r_arm_sh_roll, min: 0, max: 4095, max_speed: 3072, max_jump: 300}
- {name: r_arm_sh_pitch2, min: 0, max: 4095, max_speed: 3072, max_jump: 300}
- {name: r_arm_el_yaw, min: 0, max: 4095, max_speed: 3072, max_jump: 300}
- {name: r_arm_wr_roll, min: 0, max: 4095, max_speed: 3072, max_jump: 300}
- {name: r_arm_wr_yaw, min: 0, max: 4095, max_speed: 3072, max_jump: 300}
- {name: r_arm_grip, min: 0, max: 2600, max_speed: 3072, max_jump: 300}
"""
LEADER_RIGHT = """\
extends: leader.yaml
without: [control]
joints: [r_arm_sh_pitch1, r_arm_sh_roll, r_arm_sh_pitch2, r_arm_el_yaw, r_arm_wr_roll, r_arm_wr_yaw, r_arm_grip]
motor_ids: [1, 3, 5, 7, 9, 11, 31]
control:
- group: right_arm
  law: free
  joints: [r_arm_sh_pitch1, r_arm_sh_roll, r_arm_sh_pitch2, r_arm_el_yaw, r_arm_wr_roll, r_arm_wr_yaw]
- group: trigger
  law: spring
  joints: [r_arm_grip]
  rest: 2500
  goal_current_mA: 30
"""


OPTIONS = """\
options:
  right_arm:
    help: only the right arm; the other joints are held
    conflicts: [bilateral, pika]
    set:
      followers.follower: nodes/follower_right.yaml
    dataset: right-arm
  right_leader:
    help: with right_arm, a leader of the right arm only
    requires: [right_arm]
    conflicts: [gravity, policy]
    set:
      inputs.leader: nodes/leader_right.yaml
    dataset: right-leader
"""


def _right_project(tmp_path, options: str = OPTIONS):
    """A mock project with the files of the guide."""
    project = mock_project(tmp_path / ".roboloom")
    (project / "nodes/follower_right.yaml").write_text(FOLLOWER_RIGHT)
    (project / "nodes/leader_right.yaml").write_text(
        LEADER_RIGHT.replace("rest: 2500", "rest: 2048")
    )
    config = yaml.safe_load((project / "config.yaml").read_text())
    config["options"] |= yaml.safe_load(options)["options"]
    (project / "config.yaml").write_text(yaml.safe_dump(config, sort_keys=False))
    return project


@pytest.mark.parametrize(
    ("options", "leader", "dataset"),
    [
        (["right_arm"], JOINTS, "right-arm"),
        (["right_arm", "right_leader"], RIGHT, "right-arm-right-leader"),
        (["right_arm", "digit", "policy"], None, "digit-eval-right-arm"),
        (["right_arm", "policy", "policy_teleop"], JOINTS, "eval-teleop-right-arm"),
    ],
)
def test_an_option_selects_the_joints_and_names_its_own_dataset(
    tmp_path, options, leader, dataset
):
    config = _right_project(tmp_path) / "config.yaml"
    cfg = load_config(config, options=options)
    assert cfg.followers["follower"].joint_names == RIGHT
    assert getattr(cfg.inputs.get("leader"), "joint_names", None) == leader
    assert cfg.repo_id == f"local/rakuda2-{dataset}"
    assert load_config(config).followers["follower"].joint_names == JOINTS


def test_an_experiment_does_not_select_joints(tmp_path):
    project = _right_project(tmp_path)
    nodes = {"followers.follower": "nodes/follower_right.yaml"}
    with pytest.raises(ConfigError, match="follower"):
        load_config(project / "config.yaml", experiment={"nodes": nodes})


def test_an_option_without_its_own_dataset_is_refused(tmp_path):
    options = OPTIONS.replace("    dataset: right-arm\n", "")
    config = _right_project(tmp_path, options) / "config.yaml"
    with pytest.raises(ConfigError, match="changes the recorded features"):
        load_config(config, options=["right_arm"])


# also of the guide: the controller is shared with the configuration of all 17 joints, so
# what it says of other joints is replaced for the runs with some of them
EXPERIMENT = """\
robot: rakuda2
options: [right_arm]
nodes:
  controllers.controller:
    couplings: []
    home: null
"""


def _pose(path, joints, count: int) -> None:
    body = {"follower": "follower", "model": "rakuda2", "unit": "dynamixel_count"}
    path.parent.mkdir(parents=True, exist_ok=True)
    pose = dict.fromkeys(joints, count)
    path.write_text(yaml.safe_dump({**body, "pose": pose}, sort_keys=False))


def _with_home(project):
    """The shared controller moves home to a pose of 17 joints and turns the head
    against the torso."""
    _pose(project / "poses/follower/ready.yaml", JOINTS, 2100)
    controller = project / "nodes/controller.yaml"
    data = yaml.safe_load(controller.read_text())
    data["home"] = {
        "pose": "../poses/follower/ready.yaml",
        "max_speed": 500,
        "tolerance": 30,
    }
    data["couplings"] = [
        {"joint": "head_yaw", "source": "torso_yaw", "scale": -1.0, "reference": 2048}
    ]
    controller.write_text(yaml.safe_dump(data, sort_keys=False))
    return project / "config.yaml"


def test_a_shared_controller_gets_its_own_home_for_some_joints(tmp_path):
    config = _with_home(_right_project(tmp_path))
    for given in (None, {"nodes": {"controllers.controller": {"couplings": []}}}):
        with pytest.raises(ConfigError, match="couplings: unknown|joints differ"):
            load_config(config, options=["right_arm"], experiment=given)

    experiment = yaml.safe_load(EXPERIMENT)
    cfg = load_config(config, options=["right_arm"], experiment=experiment)
    path = setup.capture_pose(cfg, "right_ready")  # a mock follower rests at 2048
    assert yaml.safe_load(path.read_text())["pose"] == dict.fromkeys(RIGHT, 2048)
    experiment["nodes"]["controllers.controller"]["home"] = {
        "pose": "../poses/follower/right_ready.yaml"
    }
    cfg = load_config(config, options=["right_arm"], experiment=experiment)
    home = cfg.controllers["controller"].homes["follower"]
    assert home.pose.name == "right_ready" and set(home.pose.values) == set(RIGHT)
    assert home.max_speed == 500  # the rest as in the controller's file
    assert set(home.poses) == {"right_ready"} and set(home.invalid) == {"ready"}
    whole = load_config(config).controllers["controller"].homes["follower"]
    assert set(whole.poses) == {"ready"} and set(whole.invalid) == {"right_ready"}


def test_the_guide_shows_these_files():
    for language in ("en", "ja"):
        with open(f"docs/{language}/robots/rakuda2/index.md", encoding="utf-8") as f:
            page = f.read()
        for text in (FOLLOWER_RIGHT, LEADER_RIGHT, OPTIONS, EXPERIMENT):
            assert text in page, language


@pytest.mark.e2e
@pytest.mark.parametrize("right_leader", [False, True])
def test_one_arm_moves_home_and_is_recorded_in_the_dataflow(tmp_path, right_leader):
    import pandas as pd

    from roboloom.runtime.session import Session

    project = _right_project(tmp_path)
    config = _with_home(project)
    _pose(project / "poses/follower/right_ready.yaml", RIGHT, 2100)
    options = ["right_arm", *(["right_leader"] if right_leader else [])]
    controller = {
        "couplings": [],
        "home": {"pose": "../poses/follower/right_ready.yaml", "tolerance": 200},
    }
    motion = {"mock_motion": {"amplitude": 60, "period_s": 2}}
    experiment = {
        "nodes": {"controllers.controller": controller, "inputs.leader": motion}
    }
    with Session.launch(
        config, options=options, experiment=experiment, screen=False
    ) as s:
        s.wait_ready(30)
        s.home(20)
        fields = s.status()["follower"]["fields"]
        assert (fields["home"], fields["home_state"]) == ("right_ready", "reached")
        s.record("wave", 2.0)
        (result,) = s.wait_saves()
    assert result.saved and result.metrics["action_valid_rate"] > 0.5, result.metrics
    suffix = "-right-leader" if right_leader else ""
    root = project / "datasets" / f"rakuda2-right-arm{suffix}"
    files = sorted((root / "data").rglob("*.parquet"))
    frames = pd.concat(pd.read_parquet(p) for p in files)
    for key in ("observation.leader", "observation.state", "action"):
        values = np.stack(frames[key].tolist())[5:]
        joints = 17 if key == "observation.leader" and not right_leader else 7
        assert values.shape[1] == joints and np.all(np.ptp(values, axis=0) > 60), key
