"""Operator input contracts. Inputs never talk to the follower; a controller converts them."""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Protocol, runtime_checkable

import numpy as np

from ..control.device import (
    HOME_SETTLE_S,
    GroupSpec,
    JointDevice,
    build_laws,
    check_hardware,
    law_class,
    parse_groups,
    return_spring_law,
    takeover_home_law,
)
from ..control.homing import HomeSpec
from ..control.laws import ControlLaw
from ..control.trace import Trace
from ..core.checks import finite, names, positions, positive, unknown_keys
from ..core.protocol import Envelope
from ..core.source import Features, Reader, Sample, Source
from ..core.traits import WORST_CASE, SafetyTraits
from ..errors import ConfigError
from ..robots.base import JointBus

SYNC_CANCEL_COMMANDS = (
    "start",
    "policy",
    "stop_teleop",
    "stop",
    "discard",
    "home",
    "estop",
    "release",
    "quit",
)
SYNC_HOME_TOLERANCE = 1.0  # leader units, for the home result only


@dataclass(frozen=True)
class SyncPlan:
    """Leader joints classified for a policy takeover.

    `drive` joints move to a target. `rest` joints move their resting position
    and require a mapping to at least one follower joint outside the takeover hold.
    `unavailable` explains why a joint cannot sync when mapped.
    """

    drive: tuple[str, ...]
    rest: tuple[str, ...] = ()
    unavailable: Mapping[str, str] = field(default_factory=dict)


@runtime_checkable
class TakeoverSyncInput(Protocol):
    def takeover_sync_plan(self, options: Mapping[str, Any]) -> SyncPlan:
        """Validate the leader options and describe its capabilities from config."""
        ...


@dataclass(frozen=True)
class LeaderSync:
    spring: tuple[float, float] | None
    damping: float
    triggers: bool


def parse_leader_sync(options: Mapping[str, Any], where: str) -> LeaderSync:
    """Parse the same leader options at config time and when a request arrives."""
    unknown_keys(
        options, ("kp_mA_per_count", "max_mA", "kd_mA_per_count_s", "triggers"), where
    )
    if ("kp_mA_per_count" in options) != ("max_mA" in options):
        raise ValueError(f"{where}: kp_mA_per_count and max_mA go together")
    spring = (
        (
            positive(options["kp_mA_per_count"], f"{where}.kp_mA_per_count"),
            positive(options["max_mA"], f"{where}.max_mA"),
        )
        if "kp_mA_per_count" in options
        else None
    )
    damping = options.get("kd_mA_per_count_s", 0.0)
    if not finite(damping) or damping < 0:
        raise ValueError(f"{where}.kd_mA_per_count_s: expected a finite number >= 0")
    triggers = options.get("triggers", False)
    if not isinstance(triggers, bool):
        raise ConfigError(f"{where}.triggers must be true or false")
    return LeaderSync(spring, float(damping), triggers)


def _sync_driveable(
    law: type[ControlLaw], cfg: Mapping[str, object], homing: object
) -> bool:
    return takeover_home_law(law, cfg) and (not law.current_mode or homing is not None)


def _check_sync_current_options(
    options: Mapping[str, Any], current: bool, where: str
) -> None:
    if (
        not current
        and {"kp_mA_per_count", "max_mA", "kd_mA_per_count_s"} & options.keys()
    ):
        raise ValueError(
            f"{where}: spring and damping options need a driveable current-mode group"
        )


class InputDevice(Source):
    """A source that drives a controller rather than only being recorded."""

    keys: ClassVar[tuple[str, ...]] = ("type", "poll_hz")

    def rate_hz(self, dataset_fps: float) -> float | None:
        poll = self.cfg.get("poll_hz")
        return None if poll is None else positive(poll, f"{self.name}.poll_hz")


class BusReader:
    """Reads a position bus as timestamped joint samples."""

    def __init__(self, bus: JointBus):
        self.bus = bus

    def read(self) -> Sample:
        values = self.bus.read_positions()
        return Sample(np.asarray(values, dtype=np.float64), time.monotonic_ns())

    def close(self) -> None:
        self.bus.close()


class ActuatedReader:
    """Leader whose motors run control laws (e.g. gravity compensation) while it is read.

    Each read runs one control step. After `estop` or `release` the leader stays limp
    (no re-enable until the dataflow restarts) and reads keep publishing its positions.
    Any failure leaves its current-mode joints limp
    (JointDevice) and propagates; closing the reader releases every joint, so the node stops publishing and the follower's command deadline
    expires into HOLD.
    """

    def __init__(
        self, device: JointDevice, feedback_units: dict[str, str] | None = None
    ):
        self.device = device
        self.home_goal: dict[str, float] | None = None  # leader pose of the pair's home
        self.home_goals: dict[str, dict[str, float]] = {}
        self.home_spec: HomeSpec | None = None
        self.home_error = ""
        self.sync_rejected = ""
        self._sync_window: tuple[int, float] | None = None
        # joints that take force feedback -> unit (see JointInput.feedback_units)
        self.feedback_units = dict(feedback_units or {})
        self.feedback_received = 0
        self.feedback_rejected = ""
        device.read_state()
        device.enable_torque()

    def set_home(
        self,
        goal: dict[str, float],
        spec: HomeSpec,
        *,
        goals: Mapping[str, dict[str, float]] | None = None,
    ) -> None:
        """The leader pose `home` moves to (the controller maps the saved follower pose)."""
        self.home_goal, self.home_spec = goal, spec
        self.home_goals = dict(goals) if goals is not None else {}
        self.home_goals[spec.pose.name] = goal

    def read(self) -> Sample:
        state = self.device.read_state()
        run = self.device.home
        if self._sync_window is not None and run is not None and run.releasing is None:
            since, timeout = self._sync_window
            if (time.monotonic_ns() - since) / 1e9 >= timeout:
                self._end_sync(fade=True)  # as a release: the springs fade out
        if self.device.enabled:
            self.device.command(None)
        if self._sync_window is not None and self.device.home is None:
            self._sync_window = None
        return Sample(
            np.asarray(state.positions, dtype=np.float64), time.monotonic_ns()
        )

    def on_session(self, command: str, argument: str = "") -> None:
        if command in SYNC_CANCEL_COMMANDS:
            self._set_trigger_rest({})
            if command not in ("estop", "release", "quit"):
                self._end_sync()
        if command in ("estop", "release", "quit"):
            self._sync_window = None
            self.device.disable_torque()
        elif command == "start":
            self.device.end_home()  # the operator takes over from the held pose
        elif command == "home":
            self.home_error = ""
            if self.home_goal is None or self.home_spec is None:
                self.home_error = "no home pose configured for this leader's controller"
            elif not self.device.enabled:
                self.home_error = "leader is limp (estop or release); restart to home"
            else:
                spec = self.home_spec
                pose_name = argument.strip() or spec.pose.name
                goal = self.home_goals.get(pose_name)
                if goal is None:
                    self.home_error = f"unknown home pose {pose_name!r}"
                    return
                try:
                    self.device.begin_home(
                        goal, spec.max_speed, spec.tolerance, pose_name
                    )
                except (RuntimeError, ValueError, ConnectionError) as exc:
                    self.home_error = str(exc)

    def _end_sync(self, *, fade: bool = False) -> None:
        """End the sync move; with `fade` its springs fade out over the request's
        `release_s` (a release, or the safety cap), otherwise at once (a cancel)."""
        if self._sync_window is not None:
            self.device.end_home(hold_current=True, fade=fade)
            if self.device.home is None:
                self._sync_window = None

    def _parse_trigger_rest(self, raw: object) -> dict[int, float]:
        """Validate sync rest values and translate joint names to device indices."""
        if not isinstance(raw, Mapping) or not raw:
            raise ValueError("sync.rest must be a non-empty mapping of joint to value")
        springs = {
            self.device.joint_names[i]: i
            for law in self.device.return_springs()
            for i in law.joints
        }
        overrides: dict[int, float] = {}
        for joint, value in raw.items():
            if joint not in springs:
                raise ValueError(f"sync.rest: {joint!r} is not a return-spring joint")
            if not finite(value):
                raise ValueError(f"sync.rest.{joint} must be a finite number")
            overrides[springs[joint]] = float(value)
        return overrides

    def _set_trigger_rest(self, overrides: Mapping[int, float]) -> None:
        """Replace every return-spring override, restoring rests omitted by this sync."""
        for law in self.device.return_springs():
            law.set_rest({i: overrides[i] for i in law.joints if i in overrides})

    def on_sync(self, msg: Envelope) -> None:
        """Move the leader to the held pose, release a sync hold, or cancel the sync.

        A release keeps the requested spring rests until the next move or session cancel.
        A cancel (the policy reset its teleop, e.g. a follower FAULT) ends the move at
        once and restores the spring rests, as a cancelling session command does, but
        keeps torque on.
        """
        try:
            if msg.kind != "sync":
                raise ValueError(f"unexpected message kind {msg.kind!r}")
            if not isinstance(msg.payload, Mapping):
                raise TypeError("sync needs a payload mapping")
            if "cancel" in msg.payload:
                if msg.payload.get("cancel") is not True or len(msg.payload) != 1:
                    raise ValueError("sync cancel needs exactly cancel: true")
                # a cancel without an active sync or rest override does nothing
                self._set_trigger_rest({})
                self._end_sync()
                self.sync_rejected = ""
                return
            if "release" in msg.payload:
                if msg.payload.get("release") is not True or len(msg.payload) != 1:
                    raise ValueError("sync release needs exactly release: true")
                # a release without an active sync does nothing
                self._end_sync(fade=True)
                self.sync_rejected = ""
                return
            unknown_keys(
                msg.payload,
                (
                    "joints",
                    "goal",
                    "max_speed",
                    "timeout_s",
                    "hold",
                    "settle_s",
                    "hold_s",
                    "release_s",
                    "leader",
                    "rest",
                ),
                "sync",
            )
            joints, goal = msg.payload.get("joints"), msg.payload.get("goal")
            if not isinstance(joints, list) or not isinstance(goal, list):
                raise TypeError("sync needs joints and goal lists")
            selected = names(joints, "sync.joints") if joints else ()
            if len(goal) != len(selected) or not all(finite(value) for value in goal):
                raise ValueError("sync goal must be one finite value per joint")
            speed = positive(msg.payload.get("max_speed"), "sync.max_speed")
            options = msg.payload.get("leader", {})
            if not isinstance(options, Mapping):
                raise TypeError("sync.leader: expected a mapping")
            leader = parse_leader_sync(options, "sync.leader")
            rest: dict[int, float] = {}
            if "rest" in msg.payload:
                if not leader.triggers:
                    raise ValueError("sync.rest needs sync.leader.triggers: true")
                rest = self._parse_trigger_rest(msg.payload["rest"])
            hold = msg.payload.get("hold", False)
            if not isinstance(hold, bool):
                raise TypeError("sync.hold must be true or false")
            settle_s = msg.payload.get("settle_s", 0.0)
            hold_s = msg.payload.get("hold_s", 0.0)
            release_s = msg.payload.get("release_s", 0.0)
            for key, value in (
                ("settle_s", settle_s),
                ("hold_s", hold_s),
                ("release_s", release_s),
            ):
                if not finite(value) or value < 0:
                    raise ValueError(f"sync.{key} must be a finite number >= 0")
            timeout = (
                positive(msg.payload["timeout_s"], "sync.timeout_s")
                if "timeout_s" in msg.payload
                else float("inf")
            )
            laws = [
                law
                for law in self.device.laws
                if _sync_driveable(type(law), law.cfg, getattr(law, "homing", None))
            ]
            _check_sync_current_options(
                options, any(law.current_mode for law in laws), "sync.leader"
            )
            driveable = {self.device.joint_names[i] for law in laws for i in law.joints}
            if unsupported := set(selected) - driveable:
                raise ValueError(f"sync cannot move joints {sorted(unsupported)}")
            if not self.device.enabled:
                raise RuntimeError("leader torque is disabled")
            if (time.monotonic_ns() - msg.t_ready_ns) / 1e9 >= timeout:
                raise ValueError("sync request timed out")
            self._end_sync()
            if selected:
                self.device.begin_home(
                    dict(zip(selected, goal, strict=True)),
                    speed,
                    tolerance=SYNC_HOME_TOLERANCE,
                    name="takeover_sync",
                    spring=leader.spring,
                    damping=leader.damping,
                    settle_s=None if hold else HOME_SETTLE_S,
                    release_s=float(release_s),
                )
                # with hold, the springs stay on until the release; the window only
                # caps the wait (the whole sync plus 2 s) in case it never comes
                self._sync_window = (
                    msg.t_ready_ns,
                    timeout + settle_s + hold_s + 2.0 if hold else timeout,
                )
            self._set_trigger_rest(rest)
        except (TypeError, RuntimeError, ValueError, OSError, OverflowError) as exc:
            self.sync_rejected = str(exc)
            return
        self.sync_rejected = ""

    def on_feedback(self, msg: Envelope) -> None:
        """The controller's force feedback (`roboloom.controllers.feedback`). A message
        naming joints or a unit this leader does not take is dropped, and the status says why."""
        payload = msg.payload
        joints, effort = payload.get("joints"), payload.get("effort")
        problem = ""
        if msg.kind != "feedback":
            problem = f"unexpected message kind {msg.kind!r}"
        elif not isinstance(joints, list) or not isinstance(effort, list):
            problem = "feedback needs joints and effort lists"
        elif len(joints) != len(effort) or not all(finite(e) for e in effort):
            problem = "feedback effort must be one finite value per joint"
        elif not set(joints) <= set(self.feedback_units):
            problem = f"no feedback configured for {sorted(set(joints) - set(self.feedback_units))}"
        elif any(payload.get("unit") != self.feedback_units[j] for j in joints):
            problem = f"feedback unit {payload.get('unit')!r} does not match"
        if problem or joints is None or effort is None:
            self.feedback_rejected = problem
            return
        index = {name: i for i, name in enumerate(self.device.joint_names)}
        self.device.set_feedback(
            {index[j]: float(e) for j, e in zip(joints, effort, strict=True)},
            bool(payload.get("gate")),
            int(payload.get("deadline_ns", 0)),
        )
        self.feedback_received += 1

    def start_trace(self, path: str | Path) -> None:
        """Record every control tick; written on close (see `roboloom.control.trace`)."""
        self.device.trace = Trace(path, self.device.joint_names)

    def status(self) -> dict:
        """Sent and measured current (mA) of the joints a law is pushing, for the screen."""
        state = self.device.state
        measured = (state.currents_mA if state else None) or []
        feedback = (
            {
                "feedback": {
                    "wanted": self.device.feedback.gate,
                    "received": self.feedback_received,
                    **self.device.feedback_status(),
                },
                **(
                    {"feedback_rejected": self.feedback_rejected}
                    if self.feedback_rejected
                    else {}
                ),
            }
            if self.feedback_units
            else {}
        )
        trigger_rest = self.device.trigger_rest()
        return {
            **self.device.home_status(),
            **({"home_error": self.home_error} if self.home_error else {}),
            **({"sync_rejected": self.sync_rejected} if self.sync_rejected else {}),
            **({"trigger_rest": trigger_rest} if trigger_rest else {}),
            **feedback,
            "current_mA": {
                self.device.joint_names[i]: [
                    round(v),
                    round(measured[i]) if i < len(measured) else None,
                ]
                for i, v in sorted(self.device.last_currents.items())
                if abs(v) >= 0.5
            },
        }

    def close(self) -> None:
        try:
            self.device.disable_torque()
        finally:
            try:
                if self.device.trace is not None:
                    self.device.trace.save()
            finally:
                self.device.close()


class JointInput(InputDevice):
    """Joint-space intent, e.g. a physical leader arm. Used directly when the caller supplies readings.

    With a `control` section the leader's motors run control laws (actuated leader).
    """

    kind = "joint_intent"
    keys: ClassVar[tuple[str, ...]] = (
        "type",
        "poll_hz",
        "joints",
        "unit",
        "control",
        "bus_watchdog_ms",
    )
    # What its joints do when torque goes off (core.traits); an actuated leader goes limp
    # when the session ends, so the operator is told what to support. Every model declares
    # it; a leader nobody described gets the worst case.
    safety_traits: ClassVar[SafetyTraits] = WORST_CASE

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if "safety_traits" not in cls.__dict__:
            raise TypeError(
                f"{cls.__name__}: declare safety_traits: what the joints do when torque "
                "goes off (roboloom.core.traits)"
            )

    def __init__(
        self,
        name: str,
        cfg: dict,
        joint_names: Sequence[str] | None = None,
        unit: str | None = None,
    ):
        super().__init__(name, cfg)
        self.joint_names = names(
            cfg.get("joints") if joint_names is None else joint_names, f"{name}.joints"
        )
        declared = unit or cfg.get("unit")
        if not isinstance(declared, str) or not declared:
            raise ValueError(
                f"{name}.unit: declare the unit of the joint positions (e.g. rad)"
            )
        self.unit = declared
        self.rate_hz(0)
        self.control: list[GroupSpec] | None = (
            parse_groups(cfg["control"], self.joint_names, name)
            if "control" in cfg
            else None
        )
        if self.control:
            build_laws(self.control, self.joint_names, cfg.get("__dir__"))
            for g in self.control:
                if "feedback" in g.cfg and not law_class(g.law).current_mode:
                    raise ValueError(
                        f"{name}.control.{g.name}: feedback needs a current-mode law, not {g.law}"
                    )

    @property
    def actuated(self) -> bool:
        return bool(self.control) and any(g.law != "free" for g in self.control or [])

    def takeover_sync_plan(self, options: Mapping[str, Any]) -> SyncPlan:
        if not self.actuated:
            raise ValueError(
                f"{self.name}: teleop_sync needs an actuated leader (a control: section); "
                "a passive leader can use the joint controller's pickup_blend_s"
            )
        where = f"{self.name} sync.leader"
        leader = parse_leader_sync(options, where)
        drive: list[str] = []
        rest: list[str] = []
        unavailable: dict[str, str] = {}
        current = False
        for group in self.control or []:
            law = law_class(group.law)
            if _sync_driveable(law, group.cfg, group.cfg.get("homing")):
                drive.extend(group.joints)
                current |= law.current_mode
            elif leader.triggers and return_spring_law(law, group.cfg):
                rest.extend(group.joints)
            elif takeover_home_law(law, group.cfg) and law.current_mode:
                reason = f"group {group.name} needs homing: {{kp_mA_per_count, max_mA}}"
                unavailable.update(dict.fromkeys(group.joints, reason))
        _check_sync_current_options(options, current, where)
        if leader.triggers and not rest:
            raise ValueError(
                f"teleop_sync.leader.triggers: leader {self.name} has no return-spring joint"
            )
        return SyncPlan(tuple(drive), tuple(rest), unavailable=unavailable)

    def feedback_units(self) -> dict[str, str]:
        """Joints that take force feedback (current-mode groups with `feedback:`) -> unit."""
        return {
            j: "mA" for g in self.control or [] if "feedback" in g.cfg for j in g.joints
        }

    def open_bus(self, mock: bool) -> JointBus:
        raise RuntimeError(f"{self.name}: no bus driver; pass a reader instead")

    def current_limits_mA(self) -> dict[str, float]:
        return {}

    def check_hardware(self) -> None:
        if self.control:
            check_hardware(self.control, self.cfg, self.name, self.current_limits_mA())

    def open(self, mock: bool, dataset_fps: float) -> Reader:
        bus = self.open_bus(mock)
        if not self.actuated or self.control is None:
            return BusReader(bus)
        try:
            device = JointDevice(
                bus,
                self.joint_names,
                build_laws(self.control, self.joint_names, self.cfg.get("__dir__")),
                self.name,
                self.cfg.get("bus_watchdog_ms"),
            )
            return ActuatedReader(device, self.feedback_units())
        except BaseException:
            bus.close()
            raise

    def encode(self, sample: Sample) -> dict:
        return {
            "positions": positions(
                np.asarray(sample.value).tolist(), len(self.joint_names)
            ),
            "unit": self.unit,
        }

    def features(self, dataset_fps: float) -> Features:
        return {
            f"observation.{self.name}": {
                "dtype": "float32",
                "shape": (len(self.joint_names),),
                "names": list(self.joint_names),
            }
        }

    def frame(self, msg: Envelope | None, dataset_fps: float) -> dict[str, Any]:
        values = msg.payload["positions"] if msg else [0] * len(self.joint_names)
        return {f"observation.{self.name}": np.asarray(values, dtype=np.float32)}


POSE_FIELDS = ("x", "y", "z", "qx", "qy", "qz", "qw", "gripper", "tracking", "engaged")


class PoseInput(InputDevice):
    """A hand-held 6-DoF pose, e.g. a tracked controller; a pose controller (`pose_ik`)
    turns it into joint targets.

    A reader's sample is the vector `POSE_FIELDS`: position (m) and orientation
    (quaternion xyzw) in the tracker's world frame `world_frame`, the hand-held gripper's
    opening (rad; NaN when the device has none), whether the pose is tracked now (1/0),
    and whether the operator has engaged teleoperation (1/0, the device's clutch). The
    device is not actuated: it has no torque to release.
    """

    kind = "pose_intent"
    world_frame = "world"  # the name of the tracker's world frame (subclasses set it)

    def tracker_system(self) -> str | None:
        """The tracking system node (under `trackers:`) this input reads its pose from,
        if any. Its reader then gets that node's poses through `on_tracker(msg)`."""
        return None

    def encode(self, sample: Sample) -> dict:
        v = np.asarray(sample.value, dtype=float)
        if v.shape != (len(POSE_FIELDS),):
            raise ValueError(
                f"{self.name}: a pose sample has {len(POSE_FIELDS)} values"
            )
        if not np.all(np.isfinite(np.delete(v, 7))):
            raise ValueError(f"{self.name}: pose sample is not finite: {v.tolist()}")
        gripper = float(v[7])
        return {
            "position": [float(x) for x in v[0:3]],
            "quaternion": [float(x) for x in v[3:7]],
            "frame": self.world_frame,
            "gripper": None if np.isnan(gripper) else gripper,
            "tracking": bool(v[8]),
            "engaged": bool(v[9]),
        }

    def features(self, dataset_fps: float) -> Features:
        """`observation.<name>`: every `POSE_FIELDS` entry. `tracking` tells rows with a
        held (stale) pose apart, which hand-held recordings filter or fill."""
        return {
            f"observation.{self.name}": {
                "dtype": "float32",
                "shape": (len(POSE_FIELDS),),
                "names": list(POSE_FIELDS),
            }
        }

    def frame(self, msg: Envelope | None, dataset_fps: float) -> dict[str, Any]:
        if msg is None:
            values = [0.0] * len(POSE_FIELDS)
        else:
            p = msg.payload
            values = [
                *p["position"],
                *p["quaternion"],
                p["gripper"] if p.get("gripper") is not None else 0.0,
                1.0 if p["tracking"] else 0.0,
                1.0 if p["engaged"] else 0.0,
            ]
        return {f"observation.{self.name}": np.asarray(values, dtype=np.float32)}
