"""Final command check at the bus boundary and the follower mode state machine.

Modes: IDLE -> HOLD <-> ACTIVE, HOLD -> HOMING -> HOLD; FAULT, ESTOP and RELEASED are
latched. HOMING moves slowly to a saved pose (`home`), then holds it. With a tolerance,
the pose counts as reached only once the measured joints are within it (`home_state`
"settling", then "reached", or "short" when they stay out after HOME_SETTLE_S).
HOLD keeps writing one fixed target (the last sent command, or the pose at
stop/start), never the freshly measured pose, so a gravity-loaded joint does not
creep. Small overshoots are clamped to `max_speed`; NaN, stale, out-of-range or
`max_jump` commands are rejected.
"""

from __future__ import annotations

import time

from ..control.homing import Trajectory
from ..core.checks import positions
from ..core.protocol import Envelope, Publisher
from ..drivers.base import (
    HEALTH_FIELDS,
    Health,
    JointState,
    disable_torque,
    health_from,
    read_health,
    read_state,
)

MAX_CLAMP_DT_S = 0.1  # a stalled tick never widens the speed clamp beyond this
HOME_SETTLE_S = (
    2.0  # after a home move, how long the joints may take to get within tolerance
)


def make_command(
    publisher: Publisher,
    *,
    follower: str,
    unit: str,
    target: list[float],
    now_ns: int,
    deadline_ms: float,
    **extra: object,
) -> Envelope:
    """A follower command: target, unit and absolute deadline, addressed to one follower
    node by name and validated again by its FollowerSafety."""
    payload = {
        "follower": follower,
        "unit": unit,
        "positions": target,
        "deadline_ns": now_ns + int(deadline_ms * 1e6),
        **extra,
    }
    return publisher.make("command", payload, now_ns)


class FollowerSafety:
    """Checks every write at the bus boundary."""

    MODES = ("IDLE", "HOLD", "ACTIVE", "HOMING", "FAULT", "ESTOP", "RELEASED")
    LATCHED = ("FAULT", "ESTOP", "RELEASED")

    def __init__(self, cfg: dict, bus):
        if not cfg.get("unit"):
            raise ValueError("FollowerSafety needs the follower's unit (cfg['unit'])")
        self.cfg, self.bus = cfg, bus
        self.dim = len(cfg["limits"])
        self.names = [
            limit.get("name", str(i)) for i, limit in enumerate(cfg["limits"])
        ]
        self.last_reject = (
            ""  # why the latest command was refused, for the operator screen
        )
        self.health = cfg.get("health") or {}
        self.health_problem = ""
        self.period_s = 1 / cfg.get("control_hz", 30)
        self.publisher = Publisher(cfg.get("name", "follower"))
        self.mode = "IDLE"
        self.reason = ""
        self.pending: Envelope | None = None
        self.last_boot: str | None = None
        self.last_seq = -1
        self.state: JointState | None = None
        self.read_ns: int | None = None  # when `state` was read from the bus
        self.hold_target: list[float] | None = None
        self.last_sent: list[float] | None = None
        self.last_tick_ns: int | None = None
        self.ticks = 0
        self.over_current_since: list[int | None] = [None] * self.dim
        self.health_values: dict[str, list[int]] = {}  # last read of each HEALTH_FIELDS
        self.armed = False
        self.homing: Trajectory | None = None
        self.homing_since_ns = 0
        self.home_name = ""  # the saved pose last moved to (or being moved to)
        self.home_reached = False
        self.home_goal: list[float] | None = None
        self.home_tolerance: float | None = None
        self.home_settling_ns: int | None = None  # the move ended; joints not there yet
        self.home_short = False  # they stayed out of tolerance
        self.home_diff: tuple[str, float] | None = None  # farthest joint from the goal

    @property
    def current(self) -> list[float] | None:
        return self.state.positions if self.state else None

    def _read(self) -> JointState:
        state = read_state(self.bus)
        positions(state.positions, self.dim)
        self.state = state
        return state

    def _latch(self, mode: str, reason: str) -> None:
        self.mode, self.reason = mode, reason
        self.pending = None
        self.armed = False
        self.homing = None

    def _hold_on_health_fault(self, problem: str) -> None:
        try:
            self.hold_target = positions(self.bus.read_positions(), self.dim)
            self.bus.write_positions(self.hold_target)
        except Exception as exc:  # noqa: BLE001 - preserve the health fault if the bus fails
            problem = f"{problem}; bus: {exc}"
        self._latch("FAULT", problem)

    def start(self) -> None:
        state = self._read()
        if not self.cfg.get("torque", True):
            self._latch("RELEASED", "configured without torque")
            return
        self.hold_target = list(state.positions)
        self.bus.write_positions(self.hold_target)  # seed the goal before torque
        self.bus.enable_torque()
        self.mode = "HOLD"

    def accept(self, command: Envelope) -> None:
        if not self.armed or self.mode in self.LATCHED:
            return
        if (
            command.kind != "command"
            or command.payload.get("follower") != self.cfg.get("name", "follower")
            or command.payload.get("unit") != self.cfg["unit"]
        ):
            return
        if command.boot_id != self.last_boot:
            self.last_boot, self.last_seq = command.boot_id, -1
        if command.seq <= self.last_seq:
            return
        self.last_seq = command.seq
        self.pending = command  # latest only

    def stop(self, estop: bool = False) -> None:
        self.pending = None
        self.armed = False
        if self.mode in self.LATCHED:
            return
        if self.homing is not None:  # stay where the move got to
            self.homing = None
            self.mode = "ESTOP" if estop else "HOLD"
            return
        try:
            self.hold_target = list(self.last_sent or self._read().positions)
            self.bus.write_positions(self.hold_target)
        except Exception as exc:  # noqa: BLE001 - every bus failure must latch FAULT
            self._latch("FAULT", f"bus: {exc}")
            return
        self.mode = "ESTOP" if estop else "HOLD"

    def release(self) -> None:
        """Torque off. Only when not moving; the operator must support the arm."""
        if self.armed or self.mode in ("ACTIVE", "HOMING"):
            raise RuntimeError("stop the robot before release")
        disable_torque(self.bus)
        self._latch("RELEASED", "operator release")

    def arm(self) -> None:
        if self.mode not in self.LATCHED and self.homing is None:
            self.armed = True
            self._forget_home()

    def _forget_home(self) -> None:
        self.home_reached = self.home_short = False
        self.home_settling_ns = None
        self.home_goal = self.home_diff = None

    def home(
        self,
        target: list[float],
        max_speed: float,
        name: str,
        now_ns: int | None = None,
        tolerance: float | None = None,
    ) -> None:
        """Move slowly to `target` (a saved pose), then hold it. Only while stopped in HOLD;
        the move still passes the range and speed checks of every write. With `tolerance`,
        reached means the measured joints got within it of `target`."""
        if self.armed or self.mode != "HOLD":
            raise RuntimeError(
                f"home needs the robot stopped in HOLD (it is {self.mode}"
                f"{', following' if self.armed else ''})"
            )
        target = positions(target, self.dim)
        start = list(self.hold_target or self._read().positions)
        self.homing = Trajectory(start, target, max_speed)
        self.homing_since_ns = time.monotonic_ns() if now_ns is None else now_ns
        self._forget_home()
        self.home_name, self.home_goal, self.home_tolerance = name, target, tolerance
        self.mode = "HOMING"

    def _home_step(self, now: int, dt: float) -> None:
        assert self.homing is not None
        elapsed = (now - self.homing_since_ns) / 1e9
        reference = self.hold_target or self.current or self.homing.start
        out = []
        for x, ref, bound in zip(
            self.homing.at(elapsed), reference, self.cfg["limits"], strict=True
        ):
            inside = min(bound["max"], max(bound["min"], x))
            step = bound["max_speed"] * dt
            out.append(min(ref + step, max(ref - step, inside)))
        self.bus.write_positions(out)
        # later commands are checked (max_jump) against where the follower now is
        self.last_sent = self.hold_target = out
        if self.homing.progress(elapsed) >= 1 and out == self.homing.goal:
            self.homing = None
            self.mode = "HOLD"
            if self.home_tolerance is None:
                self.home_reached = True
            else:
                self.home_settling_ns = now

    def _check_home(self, now: int) -> None:
        """How far the measured joints are from the home goal; reached or short once the
        move has ended."""
        if self.home_goal is None or self.state is None:
            return
        diffs = [
            abs(p - g)
            for p, g in zip(self.state.positions, self.home_goal, strict=True)
        ]
        worst = max(range(len(diffs)), key=diffs.__getitem__)
        self.home_diff = (self.names[worst], diffs[worst])
        if self.home_settling_ns is None or self.home_tolerance is None:
            return
        if diffs[worst] <= self.home_tolerance:
            self.home_settling_ns, self.home_reached = None, True
        elif now - self.home_settling_ns > HOME_SETTLE_S * 1e9:
            self.home_settling_ns, self.home_short = None, True

    def _read_health(self) -> Health | None:
        """A bus that reads one health register at a time refreshes one per health tick, in
        turn (a full read costs 9 ms on 17 Dynamixels at 1 Mbps, more than a 120 Hz tick
        can spare); judged on the latest value of each."""
        field_reader = getattr(self.bus, "read_health_field", None)
        if field_reader is None:
            return read_health(self.bus)
        turn = self.ticks // self.health["every_ticks"] - 1
        name = HEALTH_FIELDS[turn % len(HEALTH_FIELDS)]
        self.health_values[name] = field_reader(name)
        return health_from(self.health_values)

    def _check_health(self, now: int, currents: list[float] | None) -> str | None:
        health = self._read_health()
        if health is not None:
            if health.watchdog_fired:
                return "bus watchdog fired"
            if health.faults:
                return "; ".join(health.faults)
            if any(health.hardware_error):
                return f"hardware error {health.hardware_error}"
            limit = self.health.get("max_temperature_c")
            if limit is not None and max(health.temperature_c, default=0) > limit:
                return f"temperature {max(health.temperature_c)} C > {limit} C"
        limits = self.health.get("max_current_mA")
        if limits and currents:
            for i, (current, limit) in enumerate(zip(currents, limits, strict=True)):
                if abs(current) <= limit:
                    self.over_current_since[i] = None
                    continue
                since = self.over_current_since[i] = self.over_current_since[i] or now
                if now - since > self.health["over_current_s"] * 1e9:
                    return f"{self.names[i]} current {current:.0f} mA > {limit} mA"
        return None

    def _checked(
        self, command: Envelope, now: int, dt: float
    ) -> tuple[list[float] | None, bool, str]:
        """Return (target, clamped, reject reason). Out-of-range joints are clipped to the range
        (as YAM does); NaN, stale commands and jumps beyond `max_jump` are rejected."""
        try:
            target = positions(command.payload["positions"], self.dim)
        except (KeyError, ValueError) as exc:
            return None, False, f"bad positions: {exc}"
        deadline = command.payload.get("deadline_ns", 0)
        if not command.t_ready_ns <= now <= deadline:
            return (
                None,
                False,
                f"stale command ({(now - command.t_ready_ns) / 1e6:.0f} ms old)",
            )
        reference = self.last_sent or self.hold_target or self.current or target
        clamped = False
        out = []
        for name, x, ref, bound in zip(
            self.names, target, reference, self.cfg["limits"], strict=True
        ):
            inside = min(bound["max"], max(bound["min"], x))
            if abs(inside - ref) > bound["max_jump"]:
                return (
                    None,
                    False,
                    f"{name} jumps {inside - ref:+.4g} > max_jump {bound['max_jump']}",
                )
            step = bound["max_speed"] * dt
            limited = min(ref + step, max(ref - step, inside))
            clamped = clamped or limited != x
            out.append(limited)
        return out, clamped, ""

    def tick(self, now_ns: int | None = None) -> tuple[Envelope, Envelope]:
        now = time.monotonic_ns() if now_ns is None else now_ns
        dt = min(
            MAX_CLAMP_DT_S,
            self.period_s
            if self.last_tick_ns is None
            else (now - self.last_tick_ns) / 1e9,
        )
        sent, clamped, sent_ns, seq = False, False, 0, -1
        command: Envelope | None = None
        currents = None
        read_error = ""
        self.ticks += 1
        try:
            currents = self._read().currents_mA
            self.read_ns = now
            self._check_home(now)  # the measured joints against the last home move
        except Exception as exc:  # noqa: BLE001 - every bus failure must latch FAULT
            read_error = f"bus: {exc}"
            if self.mode not in self.LATCHED:
                self._latch("FAULT", read_error)

        try:
            if self.health and self.ticks % self.health["every_ticks"] == 0:
                problem = self._check_health(now, currents)
                self.health_problem = problem or read_error
                if problem and self.mode not in self.LATCHED:
                    self._hold_on_health_fault(problem)
        except Exception as exc:  # noqa: BLE001 - health reads can fail while latched
            self.health_problem = f"bus: {exc}"
            if self.mode not in self.LATCHED:
                self._latch("FAULT", self.health_problem)

        try:
            command, self.pending = self.pending, None
            if self.mode == "HOMING" and self.homing is not None:
                command = None
                self._home_step(now, max(dt, 0.0))
            elif self.mode not in self.LATCHED and command is not None:
                target, clamped, why = self._checked(command, now, max(dt, 0.0))
                if target is None:
                    self.mode, self.last_reject = "HOLD", why
                else:
                    self.bus.write_positions(target)
                    sent, seq = True, command.seq
                    sent_ns = time.monotonic_ns() if now_ns is None else now
                    self.last_sent = self.hold_target = target
                    self.mode = "ACTIVE"
            if not sent and self.mode not in (*self.LATCHED, "HOMING"):
                if self.hold_target is None:
                    self.hold_target = list(self.current or [])
                self.bus.write_positions(self.hold_target)
                self.mode = "HOLD"
        except Exception as exc:  # noqa: BLE001 - every bus failure must latch FAULT
            self._latch("FAULT", f"bus: {exc}")
        interval = 0.0 if self.last_tick_ns is None else (now - self.last_tick_ns) / 1e6
        self.last_tick_ns = now
        state = self.state or JointState(self.hold_target or [0.0] * self.dim)
        state_msg = self.publisher.make(
            "follower_state",
            {
                "positions": state.positions,
                "velocities": state.velocities,
                "currents_mA": state.currents_mA,
                "efforts_Nm": state.efforts_Nm,
                "mode": self.mode,
                "reason": self.reason,
                "health": self.health_problem,
                "tick_interval_ms": interval,
                "target": self.hold_target,
                "rejected": bool(
                    command is not None and not sent and self.mode == "HOLD"
                ),
            },
            # When the bus could not be read this tick, the positions are the last ones
            # that were: say when they were read, so nothing takes them for fresh (the
            # recorder marks such rows invalid once they are older than max_age_ms).
            self.read_ns or now,
        )
        action = self.publisher.make(
            "action",
            {
                "positions": self.last_sent if sent else [0.0] * self.dim,
                "valid": sent,
                "clamped": clamped,
                "command_seq": seq,
                "t_sent_ns": sent_ns,
                "filtered": bool(
                    sent and command is not None and command.payload.get("filtered")
                ),
                # a person drove this command (a policy's teleop), for action.intervention
                "intervention": bool(
                    sent and command is not None and command.payload.get("intervention")
                ),
            },
            now,
        )
        return state_msg, action
