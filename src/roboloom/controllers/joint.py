"""Joint-to-joint mapping with start-up alignment and a speed limit.

    type: joint
    input: leader
    followers: [follower]
    alignment_tolerance: 300
    max_speed: 2048                # the follower's unit/s
    command_deadline_ms: 100
    input_timeout_ms: 150

An input shaped like the follower (the same joint names and unit, e.g. Rakuda-mini and
Rakuda2) needs no more: each follower joint follows the input joint of the same name.
`joints: [{leader, follower, sign, offset}, ...]` maps other names, flips directions or
adds offsets (one entry per follower joint, in the follower's order); `unit:` may be
written to state the unit, and must then be the input's and the follower's.

A leader built differently from the follower (another gear ratio, another unit: a
GELLO-style leader in counts for an arm in rad) adds `scale` to every entry:

    follower = sign * scale * leader + offset

With a `scale` on every joint the input's unit may differ from the follower's;
`max_speed`, `alignment_tolerance` and `offset` stay in the follower's unit.

An entry of `joints` may carry its own `alignment_tolerance` (the follower's unit), used
for that joint instead of the controller's in the first alignment and in the check before
every start: a gripper holding an object stops at the object, short of a squeezed leader,
so it needs a wider one than the arm joints. A takeover (`begin_takeover`) keeps the
controller's value for every joint.

`pickup_blend_s` (0) eases each joint of a takeover onto the leader. When the joint is
caught, it starts from the held value and the catch gap fades out over that many seconds
while the joint already follows the leader's moves (`control.takeover.JointPickup`).
With 0 it follows the mapped value immediately, subject to `max_speed`.
"""

from __future__ import annotations

import math
import time
from collections.abc import Mapping, Sequence
from typing import ClassVar

import numpy as np

from ..control.homing import HomeSpec, parse_home
from ..control.takeover import JointPickup, TakeoverSync
from ..core.checks import positions, positive, unknown_keys
from ..core.protocol import Envelope
from ..errors import ConfigError
from ..hooks import StepContext
from ..inputs.base import InputDevice, JointInput
from ..robots.base import Follower
from .base import Controller, FollowerView
from .coupling import JointCouplings
from .feedback import FeedbackMap

MAX_STEP_DT_S = 0.1


class JointController(Controller):
    """One leader's joints onto one follower's joints."""

    max_followers: ClassVar[int | None] = 1
    keys = (
        *Controller.keys,
        "input",
        "unit",
        "joints",
        "alignment_tolerance",
        "max_speed",
        "input_timeout_ms",
        "couplings",
        "home",
        "feedback",
        "pickup_blend_s",
    )

    def __init__(
        self,
        name: str,
        cfg: dict,
        source: InputDevice,
        followers: Mapping[str, Follower],
    ):
        super().__init__(name, cfg, source, followers)
        robot = self.follower
        if not isinstance(source, JointInput):
            raise TypeError(
                f"{name}: joint controller cannot map {type(source).__name__} input {source.name!r}"
            )
        mapping = cfg.get("joints")
        # a `scale` on every joint says how the input's unit becomes the follower's
        converts = isinstance(mapping, list) and all(
            isinstance(j, dict) and "scale" in j for j in mapping
        )
        # `unit` may be left out; without scales the input and the follower must speak
        # the same one
        if cfg.get("unit", robot.unit) != robot.unit or (
            source.unit != robot.unit and not converts
        ):
            raise ValueError(
                f"{name}: unit must match input {source.unit!r} and robot "
                f"{robot.unit!r} (or give every joint a scale from the input's unit to "
                "the follower's)"
            )
        if mapping is None:  # an input shaped like the follower: joint to same joint
            missing = [j for j in robot.joint_names if j not in source.joint_names]
            if missing:
                raise ValueError(
                    f"{name}: input {source.name!r} has no joints {missing}; write the "
                    "mapping as joints: [{leader, follower, sign, offset}, ...]"
                )
            mapping = [
                {"leader": j, "follower": j, "sign": 1, "offset": 0}
                for j in robot.joint_names
            ]
        if not isinstance(mapping, list) or not all(
            isinstance(j, dict) for j in mapping
        ):
            raise ValueError(
                f"{name} needs a complete, ordered, one-to-one joint mapping"
            )
        for j in mapping:
            unknown_keys(
                j,
                (
                    "leader",
                    "follower",
                    "sign",
                    "offset",
                    "scale",
                    "alignment_tolerance",
                ),
                f"{name}.joints",
            )
        leaders = [j.get("leader") for j in mapping]
        if (
            [j.get("follower") for j in mapping] != list(robot.joint_names)
            or len(set(leaders)) != len(leaders)
            or not set(leaders) <= set(source.joint_names)
        ):
            raise ValueError(
                f"{name} needs a complete, ordered, one-to-one joint mapping"
            )
        for j in mapping:
            if (
                j.get("sign") not in (-1, 1)
                or not isinstance(j.get("offset"), (int, float))
                or not math.isfinite(j["offset"])
            ):
                raise ValueError("joint sign must be +/-1 and offset finite")
            scale = j.get("scale", 1.0)
            if (
                isinstance(scale, bool)
                or not isinstance(scale, (int, float))
                or not math.isfinite(scale)
                or scale <= 0
            ):
                raise ValueError(
                    f"{name}.joints: scale must be a positive number (the direction "
                    "is `sign`)"
                )
        if "max_speed_counts_per_s" in cfg:
            raise ConfigError(
                f"{name}.max_speed_counts_per_s was renamed: use max_speed "
                f"({robot.unit}/s, the follower's unit)"
            )
        for field in ("alignment_tolerance", "max_speed", "input_timeout_ms"):
            positive(cfg.get(field), f"{name}.{field}")
        blend = cfg.get("pickup_blend_s", 0.0)
        if (
            isinstance(blend, bool)
            or not isinstance(blend, (int, float))
            or not math.isfinite(blend)
            or blend < 0
        ):
            raise ValueError(f"{name}.pickup_blend_s must be a finite number >= 0")
        self.pickup_blend_s = float(blend)
        self.mapping: list[dict] = mapping
        # per follower joint: its own alignment_tolerance, or the controller's
        self.tolerances = [
            positive(
                j.get("alignment_tolerance", cfg["alignment_tolerance"]),
                f"{name}.joints[{j['follower']}].alignment_tolerance",
            )
            for j in mapping
        ]
        self.source_joints = source.joint_names
        self.couplings = JointCouplings(
            cfg.get("couplings", []), robot.joint_names, name
        )
        home = parse_home(
            cfg.get("home"),
            name,
            cfg.get("__dir__"),
            robot,
            cfg["max_speed"],
        )
        if home is not None:
            self.homes[robot.name] = home
        if "feedback" in cfg:
            if any(j.get("scale", 1.0) != 1.0 for j in mapping):
                raise ValueError(
                    f"{name}.feedback: not with scaled joints (the force would have to "
                    "be scaled back, which is not implemented)"
                )
            self.feedback = FeedbackMap(cfg["feedback"], name, mapping)
        self.last_seq = -1
        self.last_boot: str | None = None
        self.last_intent_ns: int | None = None
        self.last_target: list[float] | None = None
        self.last_target_ns = 0
        self.aligned = False
        self.state = "waiting_input"
        # Joint farthest in units of its tolerance at the last update (name, difference,
        # tolerance), also while following: every start is checked against it, not only
        # the first alignment.
        self.worst: tuple[str, float, float] | None = None
        # a takeover in progress (`begin_takeover`): joints hold until the leader reaches them
        self.pickup: JointPickup | None = None
        self._fixed_targets: dict[int, float] = {}
        self.sync: TakeoverSync | None = None
        self.sync_indices: tuple[int, ...] = ()
        self.sync_rest_indices: tuple[int, ...] = ()
        self.sync_tolerance = 0.0
        self.sync_timeout_s = 0.0
        self.sync_settle_s = 0.0
        self.sync_hold_s = 0.0

    def reset(self) -> None:
        self.aligned = False
        self.pickup = None
        self._fixed_targets.clear()
        self.sync = None
        self.state = "follower_fault"

    def configure_sync(
        self,
        indices: tuple[int, ...],
        tolerance: float,
        timeout_s: float,
        settle_s: float,
        hold_s: float,
        *,
        rest_indices: tuple[int, ...] = (),
    ) -> None:
        """Set the follower indices and timing selected by the policy."""
        self.sync_indices = indices
        self.sync_rest_indices = rest_indices
        self.sync_tolerance = tolerance
        self.sync_timeout_s = timeout_s
        self.sync_settle_s = settle_s
        self.sync_hold_s = hold_s

    @property
    def sync_active(self) -> bool:
        return self.sync is not None and self.sync.active

    def take_sync_release(self) -> bool:
        """Consume the pending release after all controllers on the leader finish."""
        if self.sync is None or not self.sync.release_due:
            return False
        self.sync.release_due = False
        return True

    def begin_takeover(
        self, views: Mapping[str, FollowerView], sync: bool = False
    ) -> None:
        """Take the follower over from the target it holds: each joint holds until the
        leader's mapped value comes within `alignment_tolerance` of it or crosses it,
        then eases onto the leader over `pickup_blend_s`."""
        self.begin_takeover_with_hold(views, (), sync=sync)

    def begin_takeover_with_hold(
        self,
        views: Mapping[str, FollowerView],
        hold: tuple[str, ...],
        sync: bool = False,
    ) -> None:
        """Snapshot targets in follower order, independent of the input's joint map."""
        view = views[self.follower.name]
        held = list(view.target or view.positions)
        self._fixed_targets = {
            i: held[i]
            for i, joint in enumerate(self.follower.joint_names)
            if f"{self.follower.name}.{joint}" in hold
        }
        self.aligned = True
        self.last_target, self.last_target_ns = held, time.monotonic_ns()
        self.sync = None
        if sync:
            self.sync = TakeoverSync(
                held,
                self.sync_indices + self.sync_rest_indices,
                self.sync_tolerance,
                self.sync_timeout_s,
                self.sync_settle_s,
                self.sync_hold_s,
                self.last_target_ns,
            )
            self.pickup = None
            self.state = "syncing"
        else:
            self._begin_pickup(held)

    def _begin_pickup(self, held: list[float]) -> None:
        self.pickup = JointPickup(
            held, self.cfg["alignment_tolerance"], self.pickup_blend_s
        )
        # Fixed joints skip the catch and keep their initial zero offsets.
        for i in self._fixed_targets:
            self.pickup.caught[i] = True
        self.state = "picking_up"

    def leader_pose(self, follower: list[float]) -> dict[str, float]:
        """Leader joint values that map onto `follower` (a pose at rest): the inverse of
        the joint map, couplings included, so the controller sees no difference there."""
        added = self.couplings.apply([0.0] * len(follower), follower)
        return {
            j["leader"]: j["sign"] * (f - j["offset"] - extra) / j.get("scale", 1.0)
            for j, f, extra in zip(self.mapping, follower, added, strict=True)
        }

    def follower_pose(self, leader: Sequence[float]) -> list[float]:
        """The follower pose the joint map gives for the leader's readings (couplings
        aside): where the follower is aligned with a leader at rest."""
        values = positions(list(leader), len(self.source_joints))
        by_name = dict(zip(self.source_joints, values, strict=True))
        return [
            by_name[j["leader"]] * j["sign"] * j.get("scale", 1.0) + j["offset"]
            for j in self.mapping
        ]

    @property
    def home(self) -> HomeSpec | None:
        """The follower's saved pose `home` moves to (with the leader), if configured."""
        return self.homes.get(self.follower.name)

    def status(self) -> dict:
        out: dict = {
            "state": self.state,
            # the worst joint's own tolerance: `worst_diff` is compared with it
            "tolerance": self.worst[2]
            if self.worst
            else self.cfg["alignment_tolerance"],
        }
        if self.home is not None:
            out["home"] = self.home.pose.name
        if self.pickup is not None and not self.pickup.done:
            names = self.follower.joint_names
            out["pickup"] = {
                names[i]: float(f"{d:.4g}")
                for i, d in enumerate(self.pickup.remaining)
                if not self.pickup.caught[i]
            }
        sync = self.sync
        if sync is not None:
            if sync.active:
                out["syncing"] = {
                    self.follower.joint_names[i]: float(f"{diff:.4g}")
                    for i, diff in sync.remaining.items()
                }
                if (left := sync.hold_left_s(time.monotonic_ns())) is not None:
                    out["sync_hold_s"] = round(left, 1)
            if sync.timed_out and sync.remaining:
                out["sync_timeout"] = True  # the leader was still out of tolerance
        if self.worst is not None and self.state in ("aligning", "following"):
            out["worst_joint"], out["worst_diff"] = (
                self.worst[0],
                float(f"{self.worst[1]:.4g}"),  # 4 significant digits in any unit
            )
        if self.feedback is not None:
            out["feedback_gate"] = self.feedback.gate
            if self.feedback.error:
                out["feedback_error"] = self.feedback.error
        return out

    def update(
        self,
        intent: Envelope,
        views: Mapping[str, FollowerView],
        now_ns: int | None = None,
    ) -> dict[str, Envelope]:
        view = views[self.follower.name]
        command = self.step(
            intent,
            view.positions,
            now_ns,
            follower_target=view.target,
            follower_velocity=view.velocities,
        )
        return {} if command is None else {self.follower.name: command}

    def step(
        self,
        intent: Envelope,
        follower: list[float],
        now_ns: int | None = None,
        follower_target: list[float] | None = None,
        follower_velocity: list[float] | None = None,
    ) -> Envelope | None:
        """The next command for the follower at `follower`, or None while it must not
        move (input stale, not aligned yet)."""
        now = time.monotonic_ns() if now_ns is None else now_ns
        timeout_ns = self.cfg["input_timeout_ms"] * 1e6
        sync = self.sync if self.sync_active else None
        if (
            intent.kind != JointInput.kind
            or now - intent.t_ready_ns > timeout_ns
            or intent.t_ready_ns > now
            or (sync is not None and intent.t_capture_ns < sync.since_ns)
        ):
            # a takeover keeps holding its joints; it resumes when the input is back
            self.aligned = self.pickup is not None or sync is not None
            self.state = "input_stale"
            return None
        if intent.boot_id != self.last_boot:
            self.last_boot, self.last_seq = intent.boot_id, -1
            self.aligned = self.pickup is not None or sync is not None
        if intent.seq <= self.last_seq:
            return None
        self.last_seq = intent.seq
        incoming = positions(intent.payload["positions"], len(self.source_joints))
        by_name = dict(zip(self.source_joints, incoming, strict=True))
        target = [
            by_name[j["leader"]] * j["sign"] * j.get("scale", 1.0) + j["offset"]
            for j in self.mapping
        ]
        current = positions(follower, len(self.follower.joint_names))
        target = self.couplings.apply(target, current, follower_velocity)
        for i, value in self._fixed_targets.items():
            target[i] = value
        if self.last_intent_ns is not None and now - self.last_intent_ns > timeout_ns:
            self.aligned = self.pickup is not None or sync is not None
        self.last_intent_ns = now
        if sync is not None:
            if sync.step(target, now):
                self.last_target, self.last_target_ns = sync.held, now
                self.state = "syncing"
                return self.command(
                    self.follower.name,
                    sync.held,
                    now,
                    input_seq=intent.seq,
                    intervention=False,
                )
            self._begin_pickup(sync.held)
        if self.pickup is not None:  # joints not reached yet keep their held value
            target = self.pickup.apply(target, now)
            if self.pickup.done:
                self.pickup = None
        diffs = [abs(a - b) for a, b in zip(target, current, strict=True)]
        # the joint farthest in units of its own tolerance (the farthest one when all
        # tolerances are equal); beyond 1 it is not aligned
        worst = max(range(len(diffs)), key=lambda i: diffs[i] / self.tolerances[i])
        self.worst = (
            self.follower.joint_names[worst],
            diffs[worst],
            self.tolerances[worst],
        )
        if not self.aligned:
            if diffs[worst] > self.tolerances[worst]:
                self.state = "aligning"
                return None
            self.aligned = True
            self.last_target = current
            self.last_target_ns = now
        dt = max((now - self.last_target_ns) / 1e9, 1e-6)
        step = self.cfg["max_speed"] * min(dt, MAX_STEP_DT_S)
        # Step from what the follower holds, not from our own last output: while it is
        # not armed (or refuses a command) our targets would otherwise run ahead of it.
        previous = (
            list(follower_target) if follower_target is not None else self.last_target
        )
        if previous is None:
            raise RuntimeError("controller target missing after alignment")
        filtered = False
        if self.step_hooks is not None and self.step_context is not None:
            held = np.asarray(previous, dtype=float)
            last = np.asarray(
                self.last_target if self.last_target is not None else previous,
                dtype=float,
            )
            context = self.step_context(
                StepContext(
                    source="teleop",
                    step=0,
                    t_ns=now,
                    rate_hz=1 / dt,
                    task="",
                    episode_index=None,
                    names=tuple(
                        f"{self.follower.name}.{j}" for j in self.follower.joint_names
                    ),
                    _held=lambda: held,
                    _previous=lambda: last,
                    _state=lambda: np.asarray(current, dtype=float),
                )
            )
            if context is not None:
                chosen = np.asarray(target, dtype=float)
                result = self.step_hooks.run(chosen, context)
                target = result.tolist()
                # Hooks see the held targets. Enforce them before speed limiting too.
                for i, value in self._fixed_targets.items():
                    target[i] = value
                filtered = not np.array_equal(target, chosen)
        limited = [
            max(p - step, min(p + step, t))
            for p, t in zip(previous, target, strict=True)
        ]
        self.last_target, self.last_target_ns = limited, now
        self.state = "picking_up" if self.pickup is not None else "following"
        return self.command(
            self.follower.name, limited, now, input_seq=intent.seq, filtered=filtered
        )
