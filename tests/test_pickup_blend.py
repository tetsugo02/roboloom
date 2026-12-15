"""Blend a joint takeover from the held target onto a passive leader."""

import time

import pytest
from test_control import _intent, _scaled

from roboloom.controllers.base import FollowerView

SECOND = 1_000_000_000


def test_pickup_blend_eases_the_follower_from_the_held_pose(monkeypatch):
    joint = _scaled(pickup_blend_s=0.4)
    assert joint.pickup_blend_s == 0.4
    held = [0.3, -0.2]
    views = {
        "arm": FollowerView([0.25, -0.25], held, None, "ACTIVE", time.monotonic_ns())
    }
    joint.begin_takeover(views)
    assert joint.last_target_ns is not None
    caught_at = joint.last_target_ns + SECOND // 50

    # Both joints catch within tolerance. The leader keeps moving during the blend.
    for seq, (elapsed, mapped, expected) in enumerate(
        [
            (0.0, [0.38, -0.28], held),
            (0.2, [0.40, -0.30], [0.36, -0.26]),
            (0.4, [0.42, -0.32], [0.42, -0.32]),
        ]
    ):
        now = caught_at + int(elapsed * SECOND)
        monkeypatch.setattr(time, "monotonic_ns", lambda now=now: now)
        leader = joint.leader_pose(mapped)
        command = joint.update(_intent(seq, list(leader.values()), now), views, now)[
            "arm"
        ]
        assert command.payload["positions"] == pytest.approx(expected)
        assert joint.state == ("picking_up" if seq < 2 else "following")
    assert joint.pickup is None


@pytest.mark.parametrize("value", [-0.1, "0.4", True, float("inf"), float("nan")])
def test_pickup_blend_is_checked(value):
    with pytest.raises(ValueError, match="pickup_blend_s"):
        _scaled(pickup_blend_s=value)


def test_held_joint_keeps_its_target_during_and_after_pickup_blend(monkeypatch):
    joint = _scaled(pickup_blend_s=0.4)
    held = [0.5, 0.0]
    views = {"arm": FollowerView([0.3, 0.0], held, None, "ACTIVE", time.monotonic_ns())}
    joint.begin_takeover_with_hold(views, ("arm.a",))
    assert joint.pickup is not None
    assert joint.pickup.caught == [True, False]
    assert joint.pickup.offset[0] == 0.0
    assert joint.last_target_ns is not None
    caught_at = joint.last_target_ns + SECOND // 50

    for seq, (elapsed, arm_input, expected) in enumerate(
        [(0.0, 0.58, 0.0), (0.2, 1.0, 0.04), (0.4, 0.0, 0.08), (0.5, -0.1, 0.08)]
    ):
        now = caught_at + int(elapsed * SECOND)
        monkeypatch.setattr(time, "monotonic_ns", lambda now=now: now)
        leader = joint.leader_pose([arm_input, 0.08])
        command = joint.update(_intent(seq, list(leader.values()), now), views, now)[
            "arm"
        ]
        assert command.payload["positions"] == pytest.approx([held[0], expected])
    assert joint.pickup is None
