"""Parts of a follower, and several inputs driving one follower (`type: parts`)."""

from __future__ import annotations

import pytest
import yaml
from conftest import mock_project

from roboloom.config import load_config
from roboloom.controllers.base import FollowerView
from roboloom.core.protocol import Envelope
from roboloom.runtime.flow import build_flow
from roboloom.runtime.node import controller_warning, start_warning

JOINT = {
    "type": "joint",
    "input": "leader",
    "alignment_tolerance": 300,
    "max_speed": 2048,
    "command_deadline_ms": 100,
    "input_timeout_ms": 150,
}


def _write_parts(project, parts: dict[str, dict], **extra):
    nodes = project / "nodes"
    for name, node in parts.items():
        (nodes / f"{name}.yaml").write_text(yaml.safe_dump(node))
    (nodes / "controller.yaml").write_text(
        yaml.safe_dump(
            {
                "type": "parts",
                "followers": ["follower"],
                "command_deadline_ms": 100,
                "parts": [f"{name}.yaml" for name in parts],
                **extra,
            }
        )
    )
    return project / "config.yaml"


def _project(tmp_path, parts: dict[str, dict], **extra):
    """The Rakuda2 mock with its controller replaced by a parts controller."""
    return _write_parts(mock_project(tmp_path / ".roboloom"), parts, **extra)


def _arms(tmp_path):
    return _project(
        tmp_path,
        {
            "right": {**JOINT, "followers": ["follower.right_arm"]},
            "right_grip": {**JOINT, "followers": ["follower.right_gripper"]},
            "left": {**JOINT, "followers": ["follower.left_arm"]},
        },
    )


def test_a_follower_names_its_parts():
    from conftest import rakuda2_tree

    from roboloom.config import parse_config

    tree = rakuda2_tree()
    tree["followers"]["follower"]["parts"] = {"neck": ["head_yaw", "head_pitch"]}
    follower = parse_config(tree).followers["follower"]
    parts = follower.parts()
    assert list(parts) == [
        "body",
        "right_arm",
        "right_gripper",
        "left_arm",
        "left_gripper",
        "neck",
    ]
    assert sum(len(parts[p]) for p in list(parts)[:5]) == 17
    arm = follower.part("right_arm")
    assert arm.name == "follower.right_arm" and arm.unit == follower.unit
    assert arm.joint_names == parts["right_arm"] and len(arm.limits) == 6
    assert [limit["name"] for limit in arm.limits] == list(arm.joint_names)
    with pytest.raises(ValueError, match="no part 'tail'"):
        follower.part("tail")
    tree["followers"]["follower"]["parts"] = {"bad": ["elbow"]}
    with pytest.raises(ValueError, match="unknown joints"):
        parse_config(tree)


def _leader(t_ns: int, positions: list[float], seq: int) -> Envelope:
    payload = {"positions": positions, "unit": "dynamixel_count"}
    return Envelope("joint_intent", "leader", "boot", seq, t_ns, t_ns, payload)


def test_each_part_follows_its_input_and_the_rest_holds(tmp_path):
    cfg = load_config(_arms(tmp_path))
    controller = cfg.controllers["controller"]
    follower = cfg.followers["follower"]
    names = list(follower.joint_names)
    held = [2048.0] * 17
    view = FollowerView(held, held, None, "ACTIVE", 0)
    leader = [2100.0] * 17
    t = 1_000_000_000
    out = controller.update_from("leader", _leader(t, leader, 1), {"follower": view}, t)
    sent = out["follower"].payload["positions"]
    assert out["follower"].payload["follower"] == "follower" and len(sent) == 17
    moved = {n for n, x in zip(names, sent, strict=True) if x != 2048.0}
    driven = {
        *follower.parts()["right_arm"],
        "r_arm_grip",
        *follower.parts()["left_arm"],
    }
    assert moved == driven  # torso, head and the left gripper stay where they are held
    assert controller.status()["state"] == "following"
    assert set(controller.status()["parts"]) == {"right", "right_grip", "left"}
    assert controller.intent_inputs() == ["leader"]

    controller.reset()  # a latched follower: every part re-aligns
    far = FollowerView([1000.0] * 17, [1000.0] * 17, None, "ACTIVE", 0)
    t += 10_000_000
    assert (
        controller.update_from("leader", _leader(t, leader, 2), {"follower": far}, t)
        == {}
    )
    assert controller.status()["state"] == "aligning"


def test_parts_report_worst_alignment_and_gate_start_and_teleop(tmp_path):
    cfg = load_config(
        _project(
            tmp_path,
            {
                "right": {**JOINT, "followers": ["follower.right_arm"]},
                "left": {
                    **JOINT,
                    "followers": ["follower.left_arm"],
                    "alignment_tolerance": 600,
                },
            },
        )
    )
    controller = cfg.controllers["controller"]
    follower = cfg.followers["follower"]
    right, left = (follower.parts()[name][0] for name in ("right_arm", "left_arm"))
    held = [2048.0] * 17
    view = {"follower": FollowerView(held, held, None, "HOLD", 0)}
    leader = held.copy()
    right_idx, left_idx = (follower.joint_names.index(j) for j in (right, left))
    leader[right_idx] += 400
    leader[left_idx] += 500  # larger absolute difference, but a smaller ratio
    t = 1_000_000_000
    controller.update_from("leader", _leader(t, leader, 1), view, t)
    fields = controller.status()
    assert fields == {
        "state": "aligning",
        "parts": {"right": "aligning", "left": "following"},
        "worst_joint": f"right/{right}",
        "worst_diff": 400,
        "tolerance": 300,
    }
    latest = {"controller": {"t_ns": t, "fields": fields}}
    warning = start_warning(cfg, latest, t)
    assert warning and f"right/{right} differs by 400.0" in warning
    warning = controller_warning(cfg, latest, t, retry="teleop")
    assert warning and warning.endswith("retry teleop")

    leader[right_idx] = held[right_idx] + 200
    t += 10_000_000
    controller.update_from("leader", _leader(t, leader, 2), view, t)
    fields = controller.status()
    assert fields == {
        "state": "following",
        "parts": {"right": "following", "left": "following"},
        "worst_joint": f"left/{left}",
        "worst_diff": 500,
        "tolerance": 600,
    }
    assert start_warning(cfg, {"controller": {"t_ns": t, "fields": fields}}, t) is None

    leader[right_idx] = held[right_idx] + 400
    t += 10_000_000
    controller.update_from("leader", _leader(t, leader, 3), view, t)
    fields = controller.status()
    assert fields["state"] == "following"
    warning = start_warning(cfg, {"controller": {"t_ns": t, "fields": fields}}, t)
    assert warning and f"right/{right} differs by 400.0" in warning


def test_parts_are_checked_at_load(tmp_path):
    project = mock_project(tmp_path / ".roboloom")
    cases = [
        (
            {
                "one": {**JOINT, "followers": ["follower.right_arm"]},
                "two": {**JOINT, "followers": ["follower.right_arm"]},
            },
            ValueError,
            "driven by both",
        ),
        ({"one": {**JOINT, "followers": ["follower"]}}, Exception, "parts of follower"),
        (
            {"one": {**JOINT, "followers": ["follower.tail"]}},
            ValueError,
            "no part 'tail'",
        ),
        (
            {"one": {**JOINT, "input": "nobody", "followers": ["follower.body"]}},
            Exception,
            "configured input",
        ),
        ({}, Exception, "list of controller YAML paths"),
    ]
    for parts, exc_type, match in cases:
        with pytest.raises(exc_type, match=match):
            load_config(_write_parts(project, parts))


def test_the_flow_gives_the_follower_one_command_source(tmp_path):
    cfg = load_config(_arms(tmp_path))
    flow = build_flow(cfg)
    nodes = {n["id"]: n for n in flow["nodes"]}
    assert nodes["controller"]["inputs"]["intent_leader"] == "leader/sample"
    assert "intent" not in nodes["controller"]["inputs"]
    command = nodes["follower"]["inputs"]["command"]
    source = command["source"] if isinstance(command, dict) else command
    assert source.startswith("controller/")


@pytest.mark.e2e
def test_a_parts_controller_teleoperates_in_the_dataflow(tmp_path):
    from roboloom.runtime.session import Session

    with Session.launch(_arms(tmp_path), log_dir=tmp_path / "logs") as s:
        s.wait_ready(60)
        s.record("pick", 2.0)
        (result,) = s.wait_saves()
        fields = s.status()["controller"]["fields"]
    assert result.saved and result.metrics["action_valid_rate"] > 0.5, result.metrics
    assert fields["state"] == "following" and fields["command_hz"] > 50, fields


def test_a_part_whose_input_stopped_is_not_commanded_again(tmp_path):
    """Another input's updates must not renew a part's old target: the follower may
    have been short of it (speed-limited), and would keep moving without an input."""
    path = _project(
        tmp_path,
        {
            "right": {**JOINT, "followers": ["follower.right_arm"]},
            "left": {**JOINT, "input": "other", "followers": ["follower.left_arm"]},
        },
    )
    node = yaml.safe_load((path.parent / "nodes" / "leader.yaml").read_text())
    node["port"] = str(node["port"]) + "-other"
    (path.parent / "nodes" / "other.yaml").write_text(yaml.safe_dump(node))
    config = yaml.safe_load(path.read_text())
    config["inputs"]["other"] = "nodes/other.yaml"
    path.write_text(yaml.safe_dump(config))
    recorder = path.parent / "nodes" / "recorder.yaml"
    settings = yaml.safe_load(recorder.read_text())
    settings["max_age_ms"]["other"] = settings["max_age_ms"]["leader"]
    recorder.write_text(yaml.safe_dump(settings))
    cfg = load_config(path)
    controller = cfg.controllers["controller"]
    follower = cfg.followers["follower"]
    right = [follower.joint_names.index(j) for j in follower.parts()["right_arm"]]
    left = [follower.joint_names.index(j) for j in follower.parts()["left_arm"]]
    held = [2048.0] * 17
    view = {"follower": FollowerView(held, held, None, "ACTIVE", 0)}
    t = 1_000_000_000

    def intent(source: str, seq: int, at: int) -> Envelope:
        payload = {"positions": [2100.0] * 17, "unit": "dynamixel_count"}
        return Envelope("joint_intent", source, "boot", seq, at, at, payload)

    out = controller.update_from("leader", intent("leader", 1, t), view, t)
    assert all(out["follower"].payload["positions"][i] != 2048.0 for i in right)
    # 50 ms later the other input moves the left arm: the right target is still valid
    t += 50_000_000
    sent = controller.update_from("other", intent("other", 1, t), view, t)[
        "follower"
    ].payload["positions"]
    assert all(sent[i] != 2048.0 for i in right + left)
    # the right input is silent past its deadline: the right arm gets what is held
    t += 100_000_000
    sent = controller.update_from("other", intent("other", 2, t), view, t)[
        "follower"
    ].payload["positions"]
    assert [sent[i] for i in right] == [2048.0] * len(right)
    assert all(sent[i] != 2048.0 for i in left)
