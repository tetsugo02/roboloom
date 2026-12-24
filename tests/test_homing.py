"""Moving the leader and follower to a saved pose (`home`) before an episode."""

from __future__ import annotations

import time
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
import yaml
from conftest import mock_project, rakuda2_tree, run_session_node
from test_control_laws import GRAVITY, FlatGravity

from roboloom.config import parse_config
from roboloom.control.device import JointDevice, build_laws, parse_groups
from roboloom.control.homing import (
    HomeSpec,
    Pose,
    Trajectory,
    available_homes,
    load_pose,
)
from roboloom.controllers.joint import JointController
from roboloom.core.protocol import Envelope
from roboloom.drivers.mock import MockBus
from roboloom.errors import ConfigError, SetupError
from roboloom.robots.safety import FollowerSafety
from roboloom.runtime.flow import STATUS_SUFFIX
from roboloom.runtime.node import home_warning, start_warning
from roboloom.setup import capture_pose

SECOND = 1_000_000_000


def test_trajectory_moves_every_joint_together_within_the_speed() -> None:
    path = Trajectory([0, 100, 50], [400, 100, -50], max_speed=200)
    assert path.duration_s == pytest.approx(np.pi / 2 * 400 / 200)
    times = np.linspace(0, path.duration_s, 2001)
    points = np.array([path.at(t) for t in times])
    speed = np.abs(np.diff(points, axis=0)) / np.diff(times)[:, None]
    assert speed.max() <= 200 * 1.001
    assert path.at(path.duration_s) == [400, 100, -50]
    assert path.at(path.duration_s / 2) == pytest.approx([200, 100, 0])
    assert Trajectory([1, 2], [1, 2], 10).at(0) == [1, 2]  # already there


def write_pose(path: Path, values: dict, **extra) -> Path:
    body = {
        "follower": "follower",
        "model": "rakuda2",
        "unit": "dynamixel_count",
        "pose": values,
        **extra,
    }
    path.write_text(yaml.safe_dump(body))
    return path


JOINTS = ("a", "b")
LIMITS = [{"min": 0, "max": 4095}] * 2


@pytest.mark.parametrize(
    ("values", "extra", "match"),
    [
        ({"a": 1}, {}, "joints differ"),
        ({"a": 1, "b": 2, "c": 3}, {}, "joints differ"),
        ({"a": 1, "b": 5000}, {}, "outside"),
        ({"a": 1, "b": float("nan")}, {}, "outside"),
        ({"a": 1, "b": 2}, {"model": "other"}, "saved for other"),
        ({"a": 1, "b": 2}, {"follower": "left"}, "follower 'left', not 'follower'"),
    ],
)
def test_pose_files_are_checked_against_the_robot(tmp_path, values, extra, match):
    path = write_pose(tmp_path / "p.yaml", values, **extra)
    with pytest.raises(ConfigError, match=match):
        load_pose(path, "follower", "rakuda2", "dynamixel_count", JOINTS, LIMITS)


def test_missing_pose_file_hints_capture_pose(tmp_path):
    with pytest.raises(ConfigError, match="capture-pose"):
        load_pose(
            tmp_path / "missing.yaml",
            "follower",
            "rakuda2",
            "dynamixel_count",
            JOINTS,
            LIMITS,
        )


def test_capture_pose_saves_the_follower_pose_by_name(tmp_path):
    project = mock_project(tmp_path / ".roboloom")
    path = capture_pose(project / "config.yaml", "ready")
    assert path == project / "poses" / "follower" / "ready.yaml"
    saved = yaml.safe_load(path.read_text())
    assert saved["model"] == "rakuda2" and saved["pose"]["torso_yaw"] == 2048
    assert saved["follower"] == "follower"
    assert len(saved["pose"]) == 17
    with pytest.raises(SetupError, match="exists"):
        capture_pose(project / "config.yaml", "ready")
    capture_pose(project / "config.yaml", "ready", force=True)
    with pytest.raises(ConfigError, match="pose name"):
        capture_pose(project / "config.yaml", "../escape")


def home_tree(tmp_path: Path, **home) -> dict:
    tree = rakuda2_tree()
    names = [limit["name"] for limit in tree["followers"]["follower"]["limits"]]
    pose = {j: 2048 for j in names}
    pose["torso_yaw"], pose["head_yaw"] = 2148, 2000
    directory = tmp_path / "poses" / "follower"
    directory.mkdir(parents=True, exist_ok=True)
    path = write_pose(directory / "ready.yaml", pose)
    controller = tree["controllers"]["controller"]
    controller["home"] = {"pose": str(path), "max_speed": 200, "tolerance": 30, **home}
    controller["couplings"] = [
        {"joint": "head_yaw", "source": "torso_yaw", "scale": -1.0, "reference": 2048}
    ]
    return tree


def test_home_discovers_and_filters_candidates(tmp_path):
    tree = home_tree(tmp_path)
    poses = tmp_path / "poses" / "follower"
    saved = yaml.safe_load((poses / "ready.yaml").read_text())["pose"]
    write_pose(poses / "stow.yaml", saved)
    write_pose(poses / "center.yaml", {**saved, "head_yaw": 2048})
    write_pose(poses / "wrong.yaml", saved, follower="other")
    (poses / "broken.yaml").write_text("pose: [")
    (poses / "binary.yaml").write_bytes(b"\xff")
    write_pose(poses / "bad-joints.yaml", {**saved, 99: 0, "extra": 0})
    home = parse_config(tree).controllers["controller"].homes["follower"]
    assert list(home.poses) == ["ready", "center", "stow"]
    assert home.choices is None
    assert home.get() is home.get("") is home.get("ready")
    assert home.get("center").values["head_yaw"] == 2048
    assert set(home.invalid) == {"bad-joints", "binary", "broken", "wrong"}
    assert "joints differ" in home.invalid["bad-joints"]
    assert "UTF-8 text" in home.invalid["binary"]
    with pytest.raises(ConfigError, match="saved for follower 'other'"):
        home.get("wrong")

    tree["controllers"]["controller"]["home"]["choices"] = ["stow", "ready", "missing"]
    cfg = parse_config(tree)
    home = cfg.controllers["controller"].homes["follower"]
    assert home.choices == ("stow", "ready", "missing")
    assert list(home.poses) == ["ready", "stow"]
    assert home.invalid == {"missing": "no such pose"}
    with pytest.raises(ConfigError, match="unknown home pose 'center'"):
        home.get("center")
    assert "valid poses: ready, stow" in home_warning(cfg, {}, 0, "center")
    assert "follower: no such pose" in home_warning(cfg, {}, 0, "missing")

    (poses / "ready.yaml").write_text("pose: [")
    with pytest.raises(ConfigError, match="ready.yaml"):
        parse_config(tree)


@pytest.mark.parametrize(
    "choices", [None, [], "ready", ["ready", ""], ["a/b"], [r"a\b"], [1]]
)
def test_home_choices_require_pose_names(tmp_path, choices):
    with pytest.raises(ConfigError, match="home.choices must be a non-empty list"):
        parse_config(home_tree(tmp_path, choices=choices))


def test_home_choices_require_the_default(tmp_path):
    with pytest.raises(
        ConfigError, match="home.choices must include the default pose 'ready'"
    ):
        parse_config(home_tree(tmp_path, choices=["stow"]))


def test_available_homes_requires_a_valid_pose_for_each_follower(tmp_path):
    cfg = parse_config(home_tree(tmp_path))
    homes = cfg.controllers["controller"].homes
    ready = homes["follower"]
    center, stow = Pose("center", {}), Pose("stow", {})
    homes["follower"] = replace(
        ready,
        poses={"ready": ready.pose, "center": center, "stow": stow},
        invalid={"broken": "wrong model"},
    )
    homes["left"] = replace(ready, poses={"ready": ready.pose, "center": center})
    assert available_homes(cfg) == (
        ("ready", "center"),
        {"broken": "follower: wrong model", "stow": "left: missing pose"},
        "ready",
    )
    homes["left"] = replace(homes["left"], pose=center)
    assert available_homes(cfg) == (
        ("center", "ready"),
        {"broken": "follower: wrong model", "stow": "left: missing pose"},
        "",
    )
    homes.clear()
    assert available_homes(cfg) == ((), {}, "")


def test_estimate_uses_unrounded_duration_for_the_timeout():
    pose = Pose("ready", {"a": 10, "b": 20})
    spec = HomeSpec(pose, 100, 1, 0.3)
    assert spec.get("ready") == pose
    assert spec.estimate([5, 40], JOINTS) == {
        "worst_joint": "b",
        "dist": 20.0,
        "eta_s": 0.3,
        "over_timeout": True,
    }


def test_leader_pose_maps_back_through_signs_offsets_and_couplings(tmp_path):
    cfg = parse_config(home_tree(tmp_path))
    controller = cfg.controllers["controller"]
    assert isinstance(controller, JointController)
    assert controller.home is not None and controller.home.pose.name == "ready"
    follower = controller.home.target(cfg.followers["follower"].joint_names)
    leader = controller.leader_pose(follower)
    # the head target gets -(torso - reference) = -100 added: the leader neck sits 100 higher
    assert leader["head_yaw"] == 2100 and leader["torso_yaw"] == 2148
    from roboloom.core.protocol import Envelope

    now = time.monotonic_ns()
    intent = Envelope(
        "joint_intent",
        "leader",
        "boot",
        0,
        now,
        now,
        {"positions": [leader[j] for j in cfg.inputs["leader"].joint_names]},
    )
    controller.step(intent, follower, now)
    assert controller.status()["worst_diff"] == pytest.approx(0, abs=1e-6)
    assert controller.status()["home"] == "ready"


def test_home_settings_are_checked(tmp_path):
    with pytest.raises(ConfigError, match="exceeds the controller's max_speed"):
        parse_config(home_tree(tmp_path, max_speed=10_000))
    tree = home_tree(tmp_path)
    tree["controllers"]["controller"]["home"].pop("max_speed")
    with pytest.raises(ConfigError, match="needs pose, max_speed and tolerance"):
        parse_config(tree)


def test_gravity_leader_groups_need_a_homing_spring(tmp_path):
    from test_tools import gravity_tree

    tree = gravity_tree(tmp_path)
    tree["controllers"]["controller"]["home"] = home_tree(tmp_path)["controllers"][
        "controller"
    ]["home"]
    tree["settings"]["mode"] = "mock"
    for group in tree["inputs"]["leader"]["control"]:
        group.pop("homing", None)  # the template ships one; take it away
    with pytest.raises(ConfigError, match="need homing"):
        parse_config(deepcopy(tree))
    for group in tree["inputs"]["leader"]["control"]:
        if group["law"] == "gravity_comp":
            group["homing"] = {"kp_mA_per_count": 0.5, "max_mA": 40}
    controller = parse_config(tree).controllers["controller"]
    assert isinstance(controller, JointController) and controller.home is not None


def safety() -> tuple[FollowerSafety, MockBus]:
    bus = MockBus(dimension=2)
    limit = {"min": 0, "max": 4095, "max_speed": 3000, "max_jump": 400}
    ctl = FollowerSafety(
        {
            "name": "r",
            "unit": "dynamixel_count",
            "limits": [limit, limit],
            "control_hz": 100,
        },
        bus,
    )
    ctl.start()
    return ctl, bus


def test_follower_moves_home_slowly_then_holds_there():
    ctl, bus = safety()
    t0 = time.monotonic_ns() - 30 * SECOND  # ticks must not be in the future
    ctl.home([2448, 1848], max_speed=200, name="ready", now_ns=t0)
    assert ctl.mode == "HOMING"
    previous, fastest = list(bus.values), 0.0
    t = t0
    while ctl.mode == "HOMING" and t < t0 + 10 * SECOND:
        t += SECOND // 100
        ctl.tick(t)
        fastest = max(
            fastest, *(abs(a - b) * 100 for a, b in zip(bus.values, previous))
        )
        previous = list(bus.values)
    assert ctl.mode == "HOLD" and ctl.home_reached and bus.values == [2448, 1848]
    assert fastest <= 200 * 1.01  # slow by design
    ctl.tick(t + SECOND)  # holds the pose, does not creep
    assert bus.values == [2448, 1848] and ctl.hold_target == [2448, 1848]


def test_home_is_interrupted_by_stop_and_refused_while_following():
    ctl, bus = safety()
    t0 = time.monotonic_ns() - 30 * SECOND  # ticks must not be in the future
    ctl.home([2448, 2048], 200, "ready", t0)
    ctl.tick(t0 + SECOND // 2)
    reached = list(bus.values)
    ctl.stop()
    ctl.tick(t0 + SECOND)
    assert ctl.mode == "HOLD" and bus.values == reached and 2048 < reached[0] < 2448
    ctl.arm()
    with pytest.raises(RuntimeError, match="stopped in HOLD"):
        ctl.home([2048, 2048], 200, "ready")
    ctl.stop(estop=True)
    with pytest.raises(RuntimeError, match="ESTOP"):
        ctl.home([2048, 2048], 200, "ready")


def leader_device() -> tuple[JointDevice, MockBus]:
    """a, b gravity-compensated (current), c locked (position), d free in position mode."""
    groups = [
        {**GRAVITY, "homing": {"kp_mA_per_count": 1.0, "max_mA": 20}},
        {"group": "c", "law": "position", "joints": ["c"]},
        {"group": "d", "law": "free", "joints": ["d"]},
    ]
    joints = ("a", "b", "c", "d")
    specs = parse_groups(groups, joints, "dev")
    laws = build_laws(specs, joints, models={"arm": FlatGravity()})
    bus = MockBus(dimension=4, modes=[0, 0, 3, 3])
    device = JointDevice(bus, joints, laws, "leader")
    device.read_state()
    device.enable_torque()
    return device, bus


def test_leader_moves_home_by_capped_springs_then_gravity_comp_resumes():
    device, bus = leader_device()
    assert bus.torque == [True, True, True, False]  # d is free
    t0 = time.monotonic_ns()
    goal = {"a": 2048 + 1000, "b": 2048 - 1000, "c": 2248, "d": 1848}
    device.begin_home(goal, max_speed=200, tolerance=5, name="ready", now_ns=t0)
    assert bus.torque[3]  # the free joint is driven during the move
    duration = device.home.trajectory.duration_s
    device.read_state()
    device.command(None, t0 + int(duration * SECOND))  # at the end of the move
    # FlatGravity gives a 100 and b -50 mA; each spring adds at most 20 mA
    assert bus.goal_current[1] == pytest.approx(-50 - 20)
    assert bus.goal_current[0] == pytest.approx(GRAVITY["max_current_mA"])  # total cap
    assert bus.values[2:] == [2248, 1848]  # position goals reached the pose
    assert device.home_status(t0)["home_state"] == "moving"  # settling
    settled = t0 + int((duration + 1.5) * SECOND)
    device.read_state()
    device.command(None, settled)  # settling over: back to the normal laws
    result = device.home_status(settled)
    # springs left a and b short (the mock does not move current joints)
    assert result["home_state"] == "short"
    assert result["home_far"] == {"a": -1000, "b": 1000}
    assert not bus.torque[3]  # the free joint is limp again
    device.read_state()
    device.command(None, settled + SECOND)
    assert bus.values[2] == 2248  # the lock keeps the home pose
    assert bus.goal_current[1] == pytest.approx(-50)  # gravity only, no spring
    device.end_home()  # start clears the result
    assert device.home_status() == {}


def test_estop_during_home_leaves_the_leader_limp():
    device, bus = leader_device()
    device.begin_home({"a": 2100, "b": 2048, "c": 2048, "d": 2048}, 200, 5, "ready")
    device.disable_torque()
    assert not any(bus.torque) and device.home is None


def status(t_ns: int, **fields) -> dict:
    return {"t_ns": t_ns, "fields": fields}


def test_session_refuses_home_while_recording_and_start_while_moving(tmp_path):
    cfg = parse_config(home_tree(tmp_path))
    now = time.monotonic_ns()
    latest = {"recorder": status(now, state="recording")}
    assert "stop the episode" in home_warning(cfg, latest, now)
    latest = {
        "recorder": status(now, state="idle"),
        "follower": status(now, armed=True),
    }
    assert "following" in home_warning(cfg, latest, now)
    latest = {"follower": status(now, armed=False)}
    assert home_warning(cfg, latest, now) is None
    ready = status(now, state="following", worst_diff=0, tolerance=300)
    moving = {
        "controller": ready,
        "follower": status(now, home="ready", home_state="moving"),
    }
    assert "moving home" in start_warning(cfg, moving, now)
    moving["follower"] = status(now, home="ready", home_state="reached")
    assert start_warning(cfg, moving, now) is None


@pytest.mark.parametrize("ended", ["stop", "discard", "stop_teleop"])
def test_home_and_teleop_right_after_a_stop_are_not_refused(
    tmp_path, monkeypatch, ended
):
    """The followers' last status, up to 250 ms old, still says that they follow."""
    cfg = parse_config(home_tree(tmp_path))
    follows = {"follower": {"armed": True, "mode": "ACTIVE"}}
    ready = {"controller": {"state": "following", "worst_diff": 0, "tolerance": 300}}
    statuses = iter([follows, ready, {}, {}, follows, {}, ready])

    def events(node, now):
        if (status := next(statuses, None)) is None:  # after `quit`
            payload = {"command": "quit"}
            return "report", Envelope("report", "recorder", "b", 1, now, now, payload)
        for name, fields in status.items():
            payload = {"node": name, "level": "ok", "fields": fields}
            msg = Envelope("status", name, "b", 1, now, now, payload)
            return f"{name}{STATUS_SUFFIX}", msg
        return None, None

    end = f"{ended}\n".encode()
    sent, reports, _, _, _ = run_session_node(
        tmp_path,
        monkeypatch,
        [
            b"",
            b"",
            b"home\nteleop\n",  # the operator still teleoperates: refused
            end + b"home\n",
            b"",  # sent before the follower took the stop, this status still says armed
            b"home stow\n" + end + b"teleop\nhome\n",  # ... and following again
            b"quit\n",
        ],
        cfg=cfg,
        events=events,
    )
    assert [m["command"] for m in sent] == [ended, "home", ended, "teleop", "quit"]
    refused = [(r["command"], r["warning"]) for r in reports if "warning" in r]
    assert [c for c, _ in refused] == ["home", "teleop", "home", "home"]
    assert "is following" in refused[0][1] and "already" in refused[1][1]
    assert "unknown home pose" in refused[2][1] and "is following" in refused[3][1]


@pytest.mark.e2e
def test_session_moves_home_then_records_from_there(tmp_path):
    from roboloom.runtime.session import Session, SessionError

    project = mock_project(tmp_path / ".roboloom")
    capture_pose(project / "config.yaml", "ready")
    pose = project / "poses" / "follower" / "ready.yaml"
    saved = yaml.safe_load(pose.read_text())
    saved["pose"]["torso_yaw"], saved["pose"]["r_arm_sh_pitch1"] = 2100, 2000
    pose.write_text(yaml.safe_dump(saved))
    saved["pose"]["torso_yaw"] = 2080
    write_pose(pose.with_name("stow.yaml"), saved["pose"])
    write_pose(pose.with_name("invalid.yaml"), saved["pose"], model="other")
    controller = project / "nodes" / "controller.yaml"
    controller.write_text(
        controller.read_text()
        + "home:\n  pose: ../poses/follower/ready.yaml\n  max_speed: 400\n  tolerance: 30\n"
        "  timeout_s: 20\n"
    )
    with Session.launch(project / "config.yaml") as s:
        s.wait_ready(30)
        with pytest.raises(SessionError, match="follower: .*saved for other"):
            s.home(pose="invalid")
        with pytest.raises(SessionError, match="valid poses: ready, stow"):
            s.home(pose="unknown")
        s.home(20, pose="stow")
        fields = s.status()
        assert fields["leader"]["fields"]["home"] == "stow"
        robot = fields["follower"]["fields"]
        assert robot["home"] == "stow" and robot["home_state"] == "reached"
        assert robot["home_estimates"] == {
            "ready": {
                "worst_joint": "torso_yaw",
                "dist": 20.0,
                "eta_s": 0.1,
                "over_timeout": False,
            },
            "stow": {
                "worst_joint": s.cfg.followers["follower"].joint_names[0],
                "dist": 0.0,
                "eta_s": 0.0,
                "over_timeout": False,
            },
        }

        sent_ns = time.monotonic_ns()
        s.client.send("home ready")
        deadline = time.monotonic() + 20
        while s.home_waiting(sent_ns):
            assert time.monotonic() < deadline
            time.sleep(0.1)
        fields = s.status()
        assert fields["leader"]["fields"]["home"] == "ready"
        assert fields["follower"]["fields"]["home"] == "ready"
        # one episode after another: `home` comes right after the stop of the last one
        for _ in range(4):
            s.record("from home", 0.6, home="stow")
        results = s.wait_saves()
    assert len(results) == 4 and all(r.saved and r.frames > 3 for r in results)
