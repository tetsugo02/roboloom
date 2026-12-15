"""JointDevice: control-law groups in front of a bus, presenting the plain bus contract.

`FollowerSafety` (and an actuated leader) talk to a JointDevice exactly as to a
bus: `read_state`, `write_positions(target)`, `enable_torque`, `disable_torque`.
The device routes each joint to its law and writes position and current goals.

Torque-on sequence: verify operating modes (never written here), zero Goal
Current and read it back for current-mode joints, seed position goals, reset the
laws, then enable torque on non-free joints.

On any failure while commanding, current-mode joints go limp (zero current,
torque off) before the error propagates: their last goal current would otherwise
stay applied at a pose it was not computed for. Position-mode joints keep torque
and hold their last goal, so a follower does not drop; `disable_torque` releases all.
"""

from __future__ import annotations

import math
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path

import yaml

from ..core.checks import names as check_names
from ..core.checks import unknown_keys
from ..drivers.base import Health, JointState, read_health, read_state
from ..drivers.dynamixel_table import OPERATING_MODES
from ..dynamics.base import GravityModel, load_gravity_model
from . import LAWS
from .feedback import FeedbackCommand, FeedbackTerm
from .homing import Trajectory
from .laws import ControlLaw, CurrentLaw, CurrentPosition, Position, Spring, _per_joint
from .trace import Trace


@dataclass
class GroupSpec:
    name: str
    law: str
    joints: tuple[str, ...]
    cfg: dict


def parse_groups(
    raw: object, joint_names: tuple[str, ...], owner: str
) -> list[GroupSpec]:
    """`control: [{group, law, joints, ...}]`; every joint in exactly one group."""
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"{owner}.control must be a non-empty list of groups")
    groups: list[GroupSpec] = []
    seen: list[str] = []
    for item in raw:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("group"), str)
            or item.get("law") not in LAWS
        ):
            raise ValueError(
                f"{owner}.control: each group needs a name and law in {sorted(LAWS)}"
            )
        unknown_keys(
            item,
            law_class(item["law"]).keys,
            f"{owner}.control.{item['group']} (law {item['law']})",
        )
        joints = check_names(
            item.get("joints"), f"{owner}.control.{item['group']}.joints"
        )
        if not set(joints) <= set(joint_names):
            raise ValueError(
                f"{owner}.control.{item['group']}: unknown joints {sorted(set(joints) - set(joint_names))}"
            )
        seen += joints
        groups.append(GroupSpec(item["group"], item["law"], joints, item))
    if sorted(seen) != sorted(joint_names):
        raise ValueError(f"{owner}.control must cover every joint exactly once")
    if len({g.name for g in groups}) != len(groups):
        raise ValueError(f"{owner}.control group names must be unique")
    return groups


def law_class(law: str) -> type[ControlLaw]:
    module, _, cls = LAWS[law].partition(":")
    return getattr(import_module(module), cls)


def takeover_home_law(law: type[ControlLaw], cfg: Mapping[str, object]) -> bool:
    """Whether takeover can move this law, with a `homing` spring for current laws."""
    return issubclass(law, CurrentLaw) or (
        issubclass(law, Position) and not return_spring_law(law, cfg)
    )


def return_spring_law(law: type[ControlLaw], cfg: Mapping[str, object]) -> bool:
    """Whether this law is a current-position law with a fixed rest."""
    return issubclass(law, CurrentPosition) and (
        issubclass(law, Spring) or cfg.get("target") is not None
    )


def build_laws(
    groups: list[GroupSpec],
    joint_names: tuple[str, ...],
    base_dir: str | None = None,
    models: Mapping[str, GravityModel] | None = None,
) -> list[ControlLaw]:
    """Instantiate each group's law. `models` injects gravity models by group name (tests, tools)."""
    laws = []
    for g in groups:
        gravity: GravityModel | None = (models or {}).get(g.name)
        if gravity is None and g.cfg.get("gravity_model"):
            path = Path(g.cfg["gravity_model"])
            gravity = load_gravity_model(
                str(
                    path
                    if path.is_absolute() or base_dir is None
                    else Path(base_dir) / path
                )
            )
        cfg = g.cfg
        if isinstance(cfg.get("range"), str):
            cfg = {**cfg, "range": load_travel(cfg["range"], g.joints, base_dir)}
        if cfg.get("tuning") is not None:
            cfg = {**cfg, **load_tuning(cfg["tuning"], g.joints, base_dir, g.name, cfg)}
        indices = [joint_names.index(j) for j in g.joints]
        laws.append(law_class(g.law)(g.name, indices, joint_names, cfg, gravity))
    return laws


TUNED = ("gravity_gain", "hold_mA", "hold_kp")


def tuning_path(path: str, base_dir: str | None = None) -> Path:
    file = Path(path)
    return file if file.is_absolute() or base_dir is None else Path(base_dir) / file


def load_tuning(
    path: str, joints: Sequence[str], base_dir: str | None, group: str, cfg: dict
) -> dict:
    """gravity_gain / hold_mA per joint and hold_kp from a file written by `roboloom tune-gravity`."""
    inline = [k for k in TUNED if k in cfg]
    if inline:
        raise ValueError(f"{group}: {inline} are set both inline and in tuning {path}")
    file = tuning_path(path, base_dir)
    if not file.exists():
        raise ValueError(f"{file}: no tuning file; run roboloom tune-gravity")
    data = yaml.safe_load(file.read_text()) or {}
    per_joint = data.get("joints") or {}
    missing = [j for j in joints if j not in per_joint]
    if missing:
        raise ValueError(f"{file}: no tuning for {missing}")
    return {
        "gravity_gain": [float(per_joint[j].get("gain", 0.0)) for j in joints],
        "hold_mA": [float(per_joint[j].get("hold_mA", 0.0)) for j in joints],
        "hold_kp": float(data.get("hold_kp", 1.0)),
    }


def load_travel(
    path: str, joints: Sequence[str], base_dir: str | None = None
) -> list[list[float]]:
    """[min, max] counts per joint from a travel file written by `roboloom measure-travel`."""
    file = Path(path)
    if not file.is_absolute() and base_dir is not None:
        file = Path(base_dir) / file
    if not file.exists():
        raise ValueError(f"{file}: not measured yet; run roboloom measure-travel")
    travel = (yaml.safe_load(file.read_text()) or {}).get("travel") or {}
    missing = [j for j in joints if j not in travel]
    if missing:
        raise ValueError(f"{file}: no measured travel for {missing}")
    return [[float(v) for v in travel[j]] for j in joints]


def expected_modes(groups: list[GroupSpec]) -> dict[str, float]:
    """Operating Mode each joint must already have (free joints are not checked)."""
    out = {}
    for g in groups:
        mode = law_class(g.law).mode
        if mode is not None:
            out.update({j: float(OPERATING_MODES[mode]) for j in g.joints})
    return out


def check_hardware(
    groups: list[GroupSpec], cfg: dict, owner: str, current_limits_mA: dict[str, float]
) -> None:
    """Refuse current-mode laws on hardware without watchdog and EEPROM current limits."""
    for g in groups:
        cls = law_class(g.law)
        if not cls.hardware_validated and g.cfg.get("allow_unvalidated") is not True:
            raise ValueError(
                f"{owner}.control.{g.name}: {g.law} is not validated on hardware; set allow_unvalidated: true to override"
            )
        if issubclass(cls, CurrentPosition):
            # Goal Current above the EEPROM Current Limit is refused by the motor at run time
            goals = _per_joint(
                g.cfg.get("goal_current_mA"), len(g.joints), f"{g.name}.goal_current_mA"
            )
            for joint, goal in zip(g.joints, goals, strict=True):
                eeprom = current_limits_mA.get(joint)
                if eeprom is not None and goal > eeprom:
                    raise ValueError(
                        f"{owner}: {joint} goal_current_mA {goal} exceeds registers.current_limit {eeprom}"
                    )
        if cls.current_mode:
            if not cfg.get("bus_watchdog_ms"):
                raise ValueError(
                    f"{owner}: current-mode law {g.law} needs bus_watchdog_ms"
                )
            per_joint = _per_joint(
                g.cfg.get("max_current_mA"), len(g.joints), f"{g.name}.max_current_mA"
            )
            feedback = g.cfg.get("feedback")
            if isinstance(feedback, dict) and feedback.get("max_mA") is not None:
                fed = _per_joint(
                    feedback["max_mA"], len(g.joints), f"{g.name}.feedback.max_mA"
                )
                for joint, extra, allowed in zip(g.joints, fed, per_joint, strict=True):
                    if extra > allowed:
                        raise ValueError(
                            f"{owner}: {joint} feedback.max_mA {extra} exceeds max_current_mA {allowed}"
                        )
            for joint, allowed in zip(g.joints, per_joint, strict=True):
                eeprom = current_limits_mA.get(joint)
                if eeprom is None or eeprom > allowed:
                    raise ValueError(
                        f"{owner}: {joint} needs registers.current_limit <= {allowed} mA for {g.law} (motor-side clip)"
                    )


POSITION_MODES = {
    OPERATING_MODES[m] for m in ("position", "extended_position", "current_position")
}


HOME_SETTLE_S = 1.0  # springs keep pulling this long after the move, then normal laws


@dataclass
class HomeRun:
    """A move of a JointDevice to a saved pose, kept until `end_home` (episode start)."""

    name: str
    trajectory: Trajectory
    since_ns: int
    joints: list[int]  # device indices moved, in trajectory order
    springs: dict[
        int, tuple[float, float, float, float]
    ]  # current joint -> (kp, max_mA, limit, kd)
    positions: set[int]  # position-law joints: goal follows the move
    free: list[int]  # free joints in a position mode: torque on during the move
    skipped: list[str]  # joints the move cannot drive
    tolerance: float
    # how long the springs keep pulling after the move; None: until `end_home`
    settle_s: float | None = HOME_SETTLE_S
    # how long the springs fade out when they let go (`end_home(fade=True)` or the end
    # of settle_s); 0: at once
    release_s: float = 0.0
    # while they fade out: (since_ns, hold_current, home result to keep at the end)
    releasing: tuple[int, bool, dict] | None = None

    def release_weight(self, now_ns: int) -> float:
        """How much of the springs' pull is left: 1 until they let go, then a half
        cosine down to 0 over `release_s`."""
        if self.releasing is None:
            return 1.0
        elapsed = (now_ns - self.releasing[0]) / 1e9
        if elapsed >= self.release_s:
            return 0.0
        return 0.5 * (1.0 + math.cos(math.pi * max(0.0, elapsed) / self.release_s))

    def reference(self, now_ns: int) -> dict[int, float]:
        ref = self.trajectory.at((now_ns - self.since_ns) / 1e9)
        return dict(zip(self.joints, ref, strict=True))

    def reference_velocity(self, now_ns: int) -> dict[int, float]:
        ref = self.trajectory.velocity((now_ns - self.since_ns) / 1e9)
        return dict(zip(self.joints, ref, strict=True))


WATCHDOG_CHECK_MS = 100  # Bus Watchdog read at least this often while currents are sent


class WatchdogFired(RuntimeError):
    """The motors stopped accepting goals because the control loop went silent too long."""


class JointDevice:
    def __init__(
        self,
        bus,
        joint_names: tuple[str, ...],
        laws: list[ControlLaw],
        name: str = "device",
        watchdog_ms: float | None = None,
    ):
        missing = sorted(
            {
                f"{law.name} ({type(law).__name__}) needs {m}"
                for law in laws
                for m in law.needs
                if not hasattr(bus, m)
            }
        )
        if missing:
            raise TypeError(
                f"{name}: {type(bus).__name__} cannot run these control laws: "
                + "; ".join(missing)
            )
        self.bus, self.joint_names, self.laws, self.name = bus, joint_names, laws, name
        self.state: JointState | None = None
        self.target: list[float] | None = None
        self.enabled = False
        self.last_ns: int | None = None
        self.trace: Trace | None = None
        self.last_currents: dict[int, float] = {}
        # Bus Watchdog checks: a read costs 2-3 ms per tick on 17 Dynamixels, so read it when
        # the goals may have gone stale (no write for half the watchdog period) and else
        # every WATCHDOG_CHECK_MS as a safety net.
        self.watchdog_ms = watchdog_ms or None
        self.last_write_ns: int | None = None
        self.last_watchdog_ns: int | None = None
        self.home: HomeRun | None = None
        self.home_result: dict = {}  # how the last move ended, shown until start or home
        self.feedback = (
            FeedbackCommand()
        )  # latest from the controller (actuated leader)

    def set_feedback(self, effort_mA: dict[int, float], gate: bool, deadline_ns: int):
        """The controller's latest force feedback (device joint index -> mA), handed to the
        laws that take it; they apply it on the next control ticks."""
        self.feedback = FeedbackCommand(dict(effort_mA), gate, deadline_ns)
        for term in self._feedback_terms():
            term.set(self.feedback)

    def _feedback_terms(self) -> list[FeedbackTerm]:
        return [
            term
            for law in self.laws
            if (term := getattr(law, "feedback", None)) is not None
        ]

    def feedback_status(self) -> dict:
        """Gate (0..1) and the current each feedback joint received last tick (mA)."""
        terms = self._feedback_terms()
        return {
            "gate": round(max((t.gate for t in terms), default=0.0), 2),
            "mA": {
                self.joint_names[i]: round(v, 1)
                for t in terms
                for i, v in sorted(t.last_mA.items())
            },
        }

    def _indices(self, predicate) -> list[int]:
        return sorted(i for law in self.laws if predicate(law) for i in law.joints)

    def return_springs(self) -> list[CurrentPosition]:
        """The current-position laws with a fixed rest."""
        return [
            law
            for law in self.laws
            if isinstance(law, CurrentPosition) and law.fixed is not None
        ]

    def trigger_rest(self) -> dict[str, float]:
        """Active return-spring rest overrides by joint name."""
        return {
            self.joint_names[i]: value
            for law in self.return_springs()
            for i, value in sorted(law.rest_override.items())
        }

    # -- bus contract ------------------------------------------------------------

    def read_positions(self) -> list[float]:
        return self.read_state().positions

    def read_state(self) -> JointState:
        self.state = read_state(self.bus)
        return self.state

    def read_health(self) -> Health | None:
        return read_health(self.bus)

    @property
    def read_health_field(self):
        """The bus's one-register health read, or None when it has none."""
        return getattr(self.bus, "read_health_field", None)

    def write_positions(self, values: list[float] | None) -> None:
        self.target = None if values is None else list(values)
        if self.enabled:
            self.command(self.target)

    def enable_torque(self) -> None:
        self.check_modes()
        state = self.read_state()
        current = self._indices(lambda law: law.current_mode)
        if current:
            self.bus.write_goal_currents(current, [0.0] * len(current))
            reader = getattr(self.bus, "read_goal_currents", None)
            if reader is not None and any(abs(reader()[i]) > 1e-6 for i in current):
                raise ConnectionError(
                    f"{self.name}: goal current did not read back as zero"
                )
        for law in self.laws:
            law.reset(state)
        for term in self._feedback_terms():
            term.reset()
        self.enabled = True
        self.last_ns = None
        try:
            self.command(self.target)
            self.bus.set_torque(self._indices(lambda law: law.mode is not None), True)
            free = self._indices(lambda law: law.mode is None)
            if free:
                self.bus.set_torque(free, False)
        except BaseException:
            self._safe(self.limp)
            raise

    def disable_torque(self) -> None:
        """Release every joint (operator supports the arm)."""
        self.enabled = False
        self.home, self.home_result = None, {}
        self._safe(self.limp)
        self.bus.set_torque(list(range(len(self.joint_names))), False)

    def close(self) -> None:
        try:
            self._safe(self.limp)
        finally:
            self.bus.close()

    @staticmethod
    def _safe(action) -> None:
        """Best effort during error handling: never mask the original error."""
        try:
            action()
        except Exception:  # noqa: BLE001, S110 - the bus may be the thing that failed
            pass

    # -- control -------------------------------------------------------------------

    def check_modes(self) -> None:
        reader = getattr(self.bus, "read_register", None)
        if reader is None:
            return
        modes = reader("operating_mode")
        wrong = [
            f"{self.joint_names[i]} is mode {modes[i]}, {law.name} needs {law.mode}"
            for law in self.laws
            if law.mode is not None
            for i in law.joints
            if modes[i] != OPERATING_MODES[law.mode]
        ]
        if wrong:
            raise RuntimeError(
                f"{self.name}: operating modes differ; run `roboloom commission`:\n  "
                + "\n  ".join(wrong)
            )

    def watchdog_due(self, now_ns: int) -> bool:
        """Whether `check_watchdog` must read the register this tick (see __init__)."""
        if self.last_watchdog_ns is None or self.last_write_ns is None:
            return True
        if now_ns - self.last_watchdog_ns >= WATCHDOG_CHECK_MS * 1_000_000:
            return True
        gap_ms = (now_ns - self.last_write_ns) / 1e6
        return self.watchdog_ms is not None and gap_ms >= self.watchdog_ms / 2

    def check_watchdog(self, now_ns: int | None = None) -> None:
        """A fired Bus Watchdog freezes Goal Current at its last value (the motor keeps
        pushing; bench-tested on XC330, 2026-10-23) and rejects new goals silently, so a
        stalled control loop must be caught here: the caller limps the joints."""
        reader = getattr(self.bus, "read_register", None)
        if reader is None:
            return
        now = time.monotonic_ns() if now_ns is None else now_ns
        if not self.watchdog_due(now):
            return
        self.last_watchdog_ns = now
        watchdog = reader("bus_watchdog")
        fired = [
            self.joint_names[i]
            for i in self._indices(lambda law: law.current_mode)
            if watchdog[i] < 0
        ]
        if fired:
            raise WatchdogFired(
                f"{self.name}: bus watchdog fired on {fired} (control loop stalled); "
                "goal currents are frozen, releasing"
            )

    def command(self, target: list[float] | None, now_ns: int | None = None) -> None:
        if not self.enabled:
            raise RuntimeError(f"{self.name}: torque is not enabled")
        if self.state is None:
            raise RuntimeError(f"{self.name}: read the state before commanding")
        now = time.monotonic_ns() if now_ns is None else now_ns
        dt = 0.0 if self.last_ns is None else (now - self.last_ns) / 1e9
        self.last_ns = now
        try:
            positions: dict[int, float] = {}
            currents: dict[int, float] = {}
            if self.home is not None:  # the move, not a breakaway hold, places the arm
                for law in self.laws:
                    anchor = getattr(law, "anchor", None)
                    if anchor is not None:
                        anchor.update({i: self.state.positions[i] for i in law.joints})
            for term in self._feedback_terms():
                term.advance(now, dt)
            for law in self.laws:
                goals = law.compute(self.state, target, dt)
                positions.update(goals.positions)
                currents.update(goals.currents_mA)
            if self.home is not None:
                self._home_goals(now, positions, currents)
                run = self.home
                if run.releasing is not None:
                    since, hold_current, result = run.releasing
                    if (now - since) / 1e9 >= run.release_s:  # faded out (pull 0)
                        self.end_home(hold_current=hold_current)
                        self.home_result = result
                elif run.settle_s is not None and (now - run.since_ns) / 1e9 >= (
                    run.trajectory.duration_s + run.settle_s
                ):
                    self._finish_home(now)
            self.last_currents = currents
            if self.trace is not None:
                model = {
                    i: v
                    for law in self.laws
                    for i, v in getattr(law, "model_mA", {}).items()
                }
                fed = {
                    i: v for t in self._feedback_terms() for i, v in t.last_mA.items()
                }
                self.trace.add(now, self.state, model, currents, fed)
            if currents:
                self.check_watchdog(now)
                keys = sorted(currents)
                self.bus.write_goal_currents(keys, [currents[i] for i in keys])
            if positions:
                keys = sorted(positions)
                self.bus.write_goal_positions(keys, [positions[i] for i in keys])
            self.last_write_ns = now
        except BaseException:
            self._safe(self.limp)
            raise

    # -- home: move to a saved pose and hold it until the episode starts ----------------

    def begin_home(
        self,
        goal: Mapping[str, float],
        max_speed: float,
        tolerance: float,
        name: str,
        now_ns: int | None = None,
        spring: tuple[float, float] | None = None,
        damping: float = 0.0,
        settle_s: float | None = HOME_SETTLE_S,
        release_s: float = 0.0,
    ) -> None:
        """Move every joint this device can drive to `goal` (joint name -> value), slowly:
        current laws with `homing` by a capped spring added to their output, position laws
        by their goal, free joints whose motor is in a position mode with torque on. The springs
        keep pulling `settle_s` (HOME_SETTLE_S) after the move, then the normal laws resume;
        None keeps them pulling until `end_home`. `spring` (kp_mA_per_count, max_mA)
        replaces the configured `homing` spring for this move. The law's max current
        still caps the total.
        `damping` (mA per count/s) adds kd * (reference velocity - velocity) to those
        springs for this move, against overshoot (0: none, as `home`).
        `release_s` fades the springs out over that long when they let go (after
        `settle_s`, or `end_home(fade=True)`) instead of at once (0, as `home`)."""
        if not self.enabled or self.state is None:
            raise RuntimeError(f"{self.name}: torque is not enabled")
        self.end_home()
        modes = self._modes()
        joints, springs, position_joints, free, skipped = [], {}, set(), [], []
        for law in self.laws:
            for k, i in enumerate(law.joints):
                joint = self.joint_names[i]
                if joint not in goal:
                    continue
                if isinstance(law, CurrentLaw):
                    if law.homing is None:
                        skipped.append(f"{joint} (no homing in {law.name})")
                        continue
                    springs[i] = (*(spring or law.homing), law.max_current[k], damping)
                elif isinstance(law, CurrentPosition) and law.fixed is not None:
                    continue  # a return spring (trigger) keeps its rest
                elif isinstance(law, Position):
                    position_joints.add(i)
                elif (
                    law.mode is None
                    and modes is not None
                    and modes[i] in POSITION_MODES
                ):
                    free.append(i)
                else:
                    skipped.append(f"{joint} (free, not in a position mode)")
                    continue
                joints.append(i)
        start = [self.state.positions[i] for i in joints]
        trajectory = Trajectory(
            start, [goal[self.joint_names[i]] for i in joints], max_speed
        )
        now = time.monotonic_ns() if now_ns is None else now_ns
        self.home = HomeRun(
            name,
            trajectory,
            now,
            joints,
            springs,
            position_joints,
            free,
            skipped,
            tolerance,
            settle_s,
            release_s,
        )
        if free:
            self.bus.write_goal_positions(free, [self.state.positions[i] for i in free])
            self.bus.set_torque(free, True)

    def end_home(
        self,
        *,
        hold_current: bool = False,
        fade: bool = False,
        now_ns: int | None = None,
    ) -> None:
        """Back to the normal laws (after arriving, or at start): position laws keep the
        pose (or the measured position when cancelling with `hold_current`), free
        joints go limp again, breakaway holds anchor where the arm is. With `fade` and a
        move begun with `release_s`, the springs first fade out over `release_s`
        (the control ticks end the move then); without, they let go at once."""
        run = self.home
        if (
            fade
            and run is not None
            and run.release_s > 0
            and run.springs
            and self.enabled
        ):
            if run.releasing is None:
                now = time.monotonic_ns() if now_ns is None else now_ns
                run.releasing = (now, hold_current, {})
            return
        run, self.home = self.home, None
        self.home_result = {}
        if run is None:
            return
        values = (
            [self.state.positions[i] for i in run.joints]
            if hold_current and self.state is not None
            else run.trajectory.goal
        )
        goal = dict(zip(run.joints, values, strict=True))
        for law in self.laws:
            if isinstance(law, Position):
                law.goal.update({i: goal[i] for i in law.joints if i in run.positions})
            anchor = getattr(law, "anchor", None)
            if anchor is not None and self.state is not None:
                anchor.update({i: self.state.positions[i] for i in law.joints})
        if run.free:
            self.bus.set_torque(run.free, False)

    def home_status(self, now_ns: int | None = None) -> dict:
        """`moving` during the move and its settling; `holding` once the move is over
        and the springs wait for a release (`settle_s=None`); `releasing` while the
        springs fade out. A completed move reports `reached` or `short` with the
        differences until the next start or home."""
        run = self.home
        if run is None:
            return dict(self.home_result)
        now = time.monotonic_ns() if now_ns is None else now_ns
        progress = run.trajectory.progress((now - run.since_ns) / 1e9)
        # home_since_ns: when this move began, so a waiter tells it from an earlier one
        out: dict = {
            "home": run.name,
            "home_state": "moving",
            "home_since_ns": run.since_ns,
        }
        out["home_progress"] = round(progress, 2)
        if run.releasing is not None:
            out["home_state"] = "releasing"
        elif run.settle_s is None and progress >= 1.0:
            out["home_state"] = "holding"
        if run.skipped:
            out["home_skipped"] = run.skipped
        return out

    def _finish_home(self, now_ns: int) -> None:
        """The move and its settling are over: keep the result, back to the normal laws
        (gravity compensation, breakaway hold) while the operator waits to start; with
        `release_s` once the springs have faded out."""
        run = self.home
        assert run is not None and self.state is not None
        # Springs can stop short where static friction beats them; the start check
        # (alignment tolerance) decides whether that is close enough.
        far = {
            self.joint_names[i]: round(self.state.positions[i] - g)
            for i, g in zip(run.joints, run.trajectory.goal, strict=True)
            if abs(self.state.positions[i] - g) > run.tolerance
        }
        result: dict = {
            "home": run.name,
            "home_state": "short" if far else "reached",
            "home_since_ns": run.since_ns,
        }
        if far:
            result["home_far"] = far
        if run.skipped:
            result["home_skipped"] = run.skipped
        if run.release_s > 0 and run.springs:
            run.releasing = (now_ns, False, result)
            return
        self.end_home()
        self.home_result = result

    def _modes(self) -> list[int] | None:
        reader = getattr(self.bus, "read_register", None)
        return None if reader is None else reader("operating_mode")

    def _home_goals(
        self, now: int, positions: dict[int, float], currents: dict[int, float]
    ) -> None:
        run = self.home
        assert run is not None and self.state is not None
        reference = run.reference(now)
        speeds = run.reference_velocity(now)
        weight = run.release_weight(now)
        velocities = self.state.velocities or [0.0] * len(self.state.positions)
        for i, ref in reference.items():
            if i in run.springs:
                kp, cap, limit, kd = run.springs[i]
                push = kp * (ref - self.state.positions[i])
                if kd:
                    push += kd * (speeds[i] - velocities[i])
                pull = weight * max(-cap, min(cap, push))
                currents[i] = max(-limit, min(limit, currents.get(i, 0.0) + pull))
            else:
                positions[i] = ref

    def limp(self) -> None:
        """Zero current and torque off on current-mode joints; other joints keep their goals."""
        current = self._indices(lambda law: law.current_mode)
        self.home = None
        for term in self._feedback_terms():
            term.reset()
        if not current:
            return
        self.enabled = False
        try:
            self.bus.write_goal_currents(current, [0.0] * len(current))
        finally:
            self.bus.set_torque(current, False)

    def switch(self, group: str, law: ControlLaw) -> None:
        """Replace one group's law at runtime (leader use). Its joints go limp, change mode, re-enable."""
        index = next((k for k, x in enumerate(self.laws) if x.name == group), None)
        if index is None or sorted(self.laws[index].joints) != sorted(law.joints):
            raise ValueError(f"{self.name}: no group {group!r} with the same joints")
        old = self.laws[index]
        joints = sorted(old.joints)
        if old.current_mode:
            self.bus.write_goal_currents(joints, [0.0] * len(joints))
        self.bus.set_torque(joints, False)
        if law.mode is not None and law.mode != old.mode:
            self.bus.write_eeprom(
                "operating_mode", joints, [OPERATING_MODES[law.mode]] * len(joints)
            )
        if law.current_mode:
            self.bus.write_goal_currents(joints, [0.0] * len(joints))
        self.laws[index] = law
        law.reset(self.read_state())
        if law.mode is not None and self.enabled:
            self.command(self.target)
            self.bus.set_torque(joints, True)
