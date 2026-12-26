"""A learned policy as the robot's controller (`type: policy`).

The policy drives every follower of the robot (`followers:` lists them all, in
configuration order): its observation and action have the recorded layout, so
`observation.state` and the action join the followers in that order (`recording.schema`).
The policy node keeps the latest sample of every observed source and, on its own timer
(`rate_hz`), sends each follower its part of the next action. When no action is queued
it calls `policy.infer` and queues the first `action_horizon` steps of the returned chunk
(synchronous chunking: while `infer` runs no command is sent and the followers' command
deadlines turn into HOLD). Targets are speed-limited from what each follower holds, and
FollowerSafety checks them like any teleoperation command.

`rate_hz` is the policy's action rate (the rate it was trained at). With
`interpolation_multiplier: N` the node runs at `rate_hz * N`, takes a new action every N
ticks and sends the straight line to it in N steps (`control.interpolation`, LeRobot's
scheme): the actions keep their trained spacing and the followers get smooth targets.
Without it (or `auto`) N is the largest that keeps `rate_hz * N` whole Hz and at most
the slowest follower's `control_hz`; 1 sends each action as is.

    type: policy
    followers: [follower]               # every follower, in configuration order
    factory: my_lab.policies:load_act   # "module:callable" returning a Policy (also
                                        # found in the robot's directory)
    kwargs: {checkpoint: ...}
    backend: process                    # who loads the policy: this node (process, the
                                        # default) or a policy server (server) started
                                        # with `roboloom serve-policy --from <this file>`
    server: {address: "127.0.0.1:18765"}  # read with backend: server (policy.remote)
    observe: [camera, digit_left]      # inputs or sensors; follower states are always seen
    rate_hz: 15
    interpolation_multiplier: auto      # commands at rate_hz * N (auto: up to control_hz)
    interpolation: linear               # or pchip: a monotone cubic through the actions
    action_horizon: 8
    max_speed: {follower: 1024}         # per follower, in its unit/s
    command_deadline_ms: 200
    home:                               # optional: `home` moves here first
      pose: ../poses/follower/ready.yaml  # (roboloom capture-pose ready)
      max_speed: 200                    # <= max_speed; tolerance: measured, per joint
      tolerance: 30
    teleop_hold: false                  # keep hold targets during teleoperation
    teleop: [controller.yaml]           # optional: leader teleoperation before and
                                        # during an episode (paths next to this file)
    observation_history: 1              # N > 1: the policy also gets the last N frames
    hold: []                            # joints the policy does not drive (they stay)

`observation_history: N` samples the observation once per action (at `rate_hz`) and gives
`infer` `observation["history"]`: every observation stacked `[N, ...]`, oldest first and
the current frame last (the first frame fills the history), plus `"action"` `[N, n]`,
the action executed before each frame (the held targets at the start). `hold:` lists
`<follower>.<joint>` entries of the action the policy leaves alone: whatever it returns
there (NaN too) is replaced by the target the follower holds. A policy with `options()`
sets `observation_history`, `hold` and `action_horizon` itself (it wins over the YAML).

A policy whose `options()` has `"timing": True` also gets `observation["timing"]`, plain
numbers on this host's monotonic clock:

    {"now_ns": int,            # when this inference started
     "step": int,              # actions executed since the episode started
     "dropped": int,           # actions the last chunk lost (async; 0 after reset())
     "sources": {"<node>": {"capture_ns": int, "age_ms": float}}}  # each follower and
                               # observed node: when its sample was captured

`inference: async` runs `policy.infer` on a worker thread: the node keeps sending the
queued actions meanwhile and asks for the next chunk when `replan_at` actions (auto:
half of `action_horizon`) are left. The new chunk replaces the queue without its first
d actions, d being the actions executed since the observation it was computed from, so
the actions keep their place in time. If the queue runs out first the followers hold
(`late_inference`). Commands are still sent from the node's own thread.

    inference: async                    # default sync: no command while infer runs
    replan_at: auto                     # or an integer < action_horizon

An observed input or sensor whose latest sample is older than the recorder's
`max_age_ms.<node>` stops the policy (`stale_observation`: nothing is sent, the followers
hold); once it is fresh again the policy restarts with `reset()`. For an existing sync
chunk, sample age excludes time the node spent blocked in that inference until a
post-inference sample arrives. New inference always requires genuinely fresh samples.

With `teleop:` the operator can drive the followers with the leader before an episode
(session command `teleop`, nothing recorded; `stop_teleop` ends it), let the policy take over at `start`, take
over again during the episode (`teleop`: an intervention) and hand back (`policy`).
Each teleop controller takes over joint by joint from where the followers are held
(`Takeover`, `control.takeover`); every command carries `intervention` (True from the
teleop controllers), which the recorder stores as `action.intervention`.

Local `hooks:` extensions run after hold substitution and before interpolation and
speed limiting, once per action period. The same chain runs after pickup/alignment
on policy teleop (only during episodes). Hook event workers serialize their own
methods; see `roboloom.hooks` and docs/explanation/hooks.md (mock only).
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from typing import TYPE_CHECKING, Any, ClassVar, Literal, cast

import numpy as np

from ..control.homing import parse_home
from ..control.interpolation import (
    METHODS,
    ActionInterpolator,
    auto_multiplier,
    whole_hz,
)
from ..core.checks import finite, positive, unknown_keys
from ..core.protocol import Envelope
from ..errors import ConfigError
from ..hooks import (
    ChunkPosition,
    ControlChanged,
    EndReason,
    EpisodeEnded,
    EpisodeStarted,
    Event,
    HookChain,
    HookError,
    HookSpec,
    ObservationStale,
    PolicyRestarted,
    StepContext,
)
from ..hooks.config import build_hooks, parse_hooks
from ..hooks.link import HookOutbox
from ..inputs.base import TakeoverSyncInput
from ..robots.base import Follower
from .base import Controller, FollowerView, HeldTakeover, Takeover
from .joint import JointController
from .policy_swap import SETTLE_S, Candidate, Load, Needs, own, retire

if TYPE_CHECKING:
    from ..core.source import Recordable
    from ..inputs.base import InputDevice
    from ..policy import Policy, PolicySpec
    from ..policy.remote import RemotePolicy
    from .policy_link import Relink


class _Inference:
    """One `policy.infer` on a worker thread; the node's thread collects the result."""

    def __init__(self, policy: Policy, observation: dict[str, Any], issued: int):
        self.issued = issued  # actions executed when the observation was taken
        self.actions: Any = None
        self.error: BaseException | None = None
        self.ms = 0.0
        self.done = threading.Event()
        self.thread = threading.Thread(
            target=self._run, args=(policy, observation), daemon=True, name="infer"
        )
        self.thread.start()

    def _run(self, policy: Policy, observation: dict[str, Any]) -> None:
        t0 = time.perf_counter()
        try:
            self.actions = policy.infer(observation)
        except BaseException as exc:  # noqa: BLE001 - raised again in the node's thread
            self.error = exc
        self.ms = (time.perf_counter() - t0) * 1000
        self.done.set()


log = logging.getLogger(__name__)


@dataclass(frozen=True)
class TeleopSync:
    max_speed: float
    settle_tolerance: float
    timeout_s: float
    settle_s: float = 0.3
    hold_s: float = 0.0
    release_s: float = 0.0
    leader: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_config(cls, raw: object, where: str) -> TeleopSync:
        if not isinstance(raw, Mapping):
            raise ConfigError(f"{where}: expected a mapping")
        required = ("max_speed", "settle_tolerance", "timeout_s")
        durations = {"settle_s": 0.3, "hold_s": 0.0, "release_s": 0.0}
        unknown_keys(raw, (*required, *durations, "leader"), where)
        try:
            max_speed, tolerance, timeout = (
                positive(raw.get(key), f"{where}.{key}") for key in required
            )
            for key, default in durations.items():
                value = raw.get(key, default)
                if not finite(value) or value < 0:
                    raise ValueError(f"{where}.{key}: expected a finite number >= 0")
                durations[key] = float(value)
        except (ValueError, OverflowError) as exc:
            raise ConfigError(str(exc)) from exc
        leader = raw.get("leader", {})
        if not isinstance(leader, Mapping):
            raise ConfigError(f"{where}.leader: expected a mapping")
        return cls(max_speed, tolerance, timeout, **durations, leader=dict(leader))


class PolicyController(Controller):
    uses_input: ClassVar[bool] = False
    accepts_hooks: ClassVar[bool] = True
    drives_all_followers: ClassVar[bool] = True
    command_hz: float  # always on a timer
    keys = (
        *Controller.keys,
        "factory",
        "kwargs",
        "backend",
        "server",
        "observe",
        "rate_hz",
        "interpolation_multiplier",
        "interpolation",
        "observation_history",
        "hold",
        "action_horizon",
        "max_speed",
        "inference",
        "replan_at",
        "home",
        "teleop",
        "teleop_hold",
        "teleop_sync",
        "hooks",
    )

    def __init__(
        self,
        name: str,
        cfg: dict,
        source: InputDevice | None,
        followers: Mapping[str, Follower],
    ):
        super().__init__(name, cfg, source, followers)
        factory = cfg.get("factory")
        if not isinstance(factory, str) or ":" not in factory:
            raise ValueError(f"{name}.factory must be 'module:callable'")
        if not isinstance(cfg.get("kwargs", {}), dict):
            raise TypeError(f"{name}.kwargs must be a mapping")
        from ..policy.remote import BACKENDS, server_settings

        self.backend = cfg.get("backend", "process")
        if self.backend not in BACKENDS:
            raise ValueError(
                f"{name}.backend must be one of {', '.join(BACKENDS)}, not "
                f"{self.backend!r}"
            )
        self.server = server_settings(cfg.get("server"), f"{name}.server")
        observe = cfg.get("observe", [])
        if not isinstance(observe, list) or not all(
            isinstance(x, str) for x in observe
        ):
            raise ValueError(f"{name}.observe must be a list of input or sensor names")
        self.rate_hz = positive(cfg.get("rate_hz"), f"{name}.rate_hz")
        slowest = min(f.control_hz for f in self.followers.values())
        multiplier = cfg.get("interpolation_multiplier", "auto")
        if multiplier in (None, "auto"):  # as often as the followers take commands
            multiplier = auto_multiplier(self.rate_hz, slowest)
        elif (
            isinstance(multiplier, bool)
            or not isinstance(multiplier, int)
            or multiplier < 1
        ):
            raise ValueError(
                f"{name}.interpolation_multiplier must be auto or an integer >= 1, "
                f"not {multiplier!r}"
            )
        self.multiplier = multiplier
        self.interpolation = cfg.get("interpolation", "linear")
        if self.interpolation not in METHODS:
            raise ValueError(
                f"{name}.interpolation must be one of {', '.join(METHODS)}, not "
                f"{self.interpolation!r}"
            )
        self.interpolator = ActionInterpolator(multiplier, self.interpolation)
        self.command_hz = self.rate_hz * multiplier  # the node's timer
        if multiplier > 1:
            if not whole_hz(self.command_hz):
                raise ValueError(
                    f"{name}: rate_hz * interpolation_multiplier = {self.command_hz:g} "
                    "Hz; the node's timer needs whole Hz"
                )
            if self.command_hz > slowest:
                raise ValueError(
                    f"{name}: rate_hz * interpolation_multiplier = {self.command_hz:g} "
                    f"Hz exceeds the follower control_hz {slowest:g}; lower "
                    "interpolation_multiplier"
                )
        self.names = [
            f"{n}.{j}" for n, f in self.followers.items() for j in f.joint_names
        ]
        self.teleop_hold = cfg.get("teleop_hold", False)
        if not isinstance(self.teleop_hold, bool):
            raise ConfigError(f"{name}.teleop_hold must be true or false")
        if self.teleop_hold and not cfg.get("teleop"):
            raise ConfigError(f"{name}.teleop_hold needs teleop:")
        self.teleop: dict[str, Controller] = {}  # set by bind_teleop
        self.teleop_sync: TeleopSync | None = None
        if "teleop_sync" in cfg:
            if not cfg.get("teleop"):
                raise ConfigError(f"{name}.teleop_sync needs teleop:")
            self.teleop_sync = TeleopSync.from_config(
                cfg["teleop_sync"], f"{name}.teleop_sync"
            )
        self.hook_entries = parse_hooks(
            cfg.get("hooks", []),
            self.names,
            teleop=bool(cfg.get("teleop")),
            backend=self.backend,
            teleop_sync=self.teleop_sync is not None,
        )
        self.outbox = HookOutbox()  # what the hooks send; the node's loop passes it on
        self.hooks = HookChain()
        self.hook_steps = 0
        self.episode: dict[str, Any] | None = None
        self._period_observation: Mapping[str, Any] | None = None
        self._filtered = np.zeros(len(self.names), dtype=bool)
        self._chunk_id = 0
        self._chunk_position = 0
        self._chunk_length = 0
        self.history = 1
        self.hold: tuple[str, ...] = ()
        self.hold_index: list[int] = []
        self.horizon = 1
        self.frames: deque[dict[str, Any]] = deque(maxlen=1)  # the last frames
        self.timing = False  # the policy asked for observation["timing"]
        self.configure(
            cfg.get("observation_history", 1),
            cfg.get("hold", []),
            cfg.get("action_horizon", 1),
        )
        if "max_speed_counts_per_s" in cfg:
            raise ConfigError(
                f"{name}.max_speed_counts_per_s was renamed: use max_speed, one value "
                "per follower in its unit/s: {follower: ...}"
            )
        speeds = cfg.get("max_speed")
        if not isinstance(speeds, dict) or set(speeds) != set(self.followers):
            raise ValueError(
                f"{name}.max_speed: one value per follower, in that follower's unit/s "
                f"({', '.join(f'{n}: <{f.unit}/s>' for n, f in self.followers.items())})"
            )
        # followers differ in unit (rad, m, counts): never one speed for all of them
        self.max_speed = {
            n: positive(v, f"{name}.max_speed.{n}") for n, v in speeds.items()
        }
        self.inference = cfg.get("inference", "sync")
        if self.inference not in ("sync", "async"):
            raise ValueError(f"{name}.inference must be sync or async")
        replan = cfg.get("replan_at", "auto")
        if replan != "auto" and (
            isinstance(replan, bool) or not isinstance(replan, int) or replan < 0
        ):
            raise ValueError(f"{name}.replan_at must be auto or an integer >= 0")
        self.replan = replan
        self.job: _Inference | None = None  # the inference running (async)
        self.orphans: list[_Inference] = []  # running, their results no longer wanted
        self.popped = 0  # actions executed since the episode started
        self.sampled = False  # this action period's frame is already in the history
        self.dropped = 0  # actions of the last chunk that came too late
        self.stale_drops = 0  # chunks cut short by a stale observation this episode
        self._sync_blocks: dict[str, tuple[int, int]] = {}
        self._parse_homes(cfg.get("home"))
        self.policy: Policy | None = None
        self.provenance: dict[str, object] = {}
        # the `factory` and `kwargs` it was loaded with (None: the YAML's)
        self.arguments: tuple[str | None, dict | None] = (None, None)
        self.sources: dict[str, Recordable] = {}  # set by `bind`
        self.dataset_fps = 30.0  # set by `bind`
        self.max_age_ms: dict[str, float] = {}  # per observed source, set by `bind`
        self.last_commands: dict[str, list[float]] = {}
        self.executed: np.ndarray | None = None  # the action of the previous period
        self.stale = False  # an observed source went stale: restart with reset()
        self.latest: dict[str, Envelope] = {}
        self.queue: deque[np.ndarray] = deque()
        self.task = ""
        self.episode_index: int | None = None
        self.episode_id: int | None = None
        self.ended: EndReason | Literal["refused"] | None = None
        self.dataset_root: str | None = None
        self.running = False
        self.state = "loading"
        self.error = ""
        self.loading: Load | None = None  # the build of `begin_load`, while it runs
        self.load_report: dict[str, object] = {}  # how the last `begin_load` went
        # the provenance of the policy that ran the episode not yet saved or discarded
        self.episode_policy: dict[str, object] = {}
        self.relink: Relink | None = None  # while the policy server is gone
        # the description of the policy of a server that came back, until the next start
        self.reconnected: object = None
        self.infer_ms: deque[float] = deque(maxlen=20)
        self.last_ns = 0
        self.control = ""  # who commands the followers: "", "policy" or "teleop"
        # teleop_sync: leader inputs sent a sync since the last cancel, and the inputs
        # whose cancel is due (a reset: follower FAULT/ESTOP or silent), see
        # take_sync_cancels
        self._synced_inputs: set[str] = set()
        self._sync_cancels: set[str] = set()
        self.received: dict[str, int] = {}  # when each follower's state arrived

    def configure(self, history: object, hold: object, horizon: object) -> None:
        """`observation_history`, `hold` and `action_horizon`, from the YAML or from the
        policy's `options()`."""
        self._apply(self._check_needs(history, hold, horizon))

    def _check_needs(
        self, history: object, hold: object, horizon: object, timing: bool = False
    ) -> Needs:
        """Check these settings without using them yet."""
        name = self.name
        if isinstance(history, bool) or not isinstance(history, int) or history < 1:
            raise ValueError(
                f"{name}.observation_history must be an integer >= 1, not {history!r}"
            )
        if not isinstance(hold, (list, tuple)) or not all(
            isinstance(x, str) for x in hold
        ):
            raise ValueError(f"{name}.hold must be a list of <follower>.<joint> names")
        unknown = [x for x in hold if x not in self.names]
        if unknown or len(set(hold)) != len(hold):
            raise ValueError(
                f"{name}.hold: {unknown or 'repeated names'}; the action's entries are "
                f"{', '.join(self.names)}"
            )
        sync = self._plan_teleop_sync(self.teleop, hold)
        return Needs(
            history,
            tuple(hold),
            int(positive(horizon, f"{name}.action_horizon")),
            timing,
            sync,
        )

    def _apply(self, needs: Needs) -> None:
        self._configure_teleop_sync(needs.sync)
        self.history = needs.history
        self.hold = needs.hold
        self.hold_index = [self.names.index(x) for x in self.hold]
        self.horizon = needs.horizon
        self.frames = deque(maxlen=needs.history)
        self.timing = needs.timing

    def _clear(self) -> None:
        """Forget queued actions, the interpolation and the observation history."""
        self.queue.clear()
        self._sync_blocks.clear()
        self.interpolator.reset()
        self.frames.clear()
        self.executed = None
        self._filtered[:] = False
        self._period_observation = None
        if self.job is not None:  # its result belongs to what was forgotten
            self.orphans.append(self.job)
            self.job = None
        self.sampled = False

    @property
    def replan_at(self) -> int:
        """Queued actions left when the next inference starts (async)."""
        auto = max(1, self.horizon // 2)
        return min(self.horizon - 1, auto if self.replan == "auto" else self.replan)

    def _settle(self) -> None:
        """Wait for a running inference, so `policy.reset` never overlaps `infer`."""
        self._clear()
        self.dropped = 0  # the policy starts over: there is no last chunk
        deadline = time.monotonic() + SETTLE_S
        for job in self.orphans:
            if not job.done.wait(max(0.0, deadline - time.monotonic())):
                raise RuntimeError(
                    f"{self.name}: an inference is still running after {SETTLE_S:g} s"
                )
        self.orphans = []

    def bind_teleop(self, controllers: Mapping[str, Controller]) -> None:
        """The teleoperation controllers of `teleop:`; together they drive every
        follower exactly once, and each takes over from where its followers are held."""
        owners: dict[str, str] = {}
        for name, c in controllers.items():
            if not isinstance(c, Takeover):
                raise ConfigError(
                    f"{self.name}.teleop: {name} ({c.cfg.get('type')}) cannot take over "
                    "from a policy yet; only type: joint controllers can"
                )
            if self.teleop_hold and not isinstance(c, HeldTakeover):
                raise ConfigError(
                    f"{self.name}.teleop_hold: {name} cannot hold joints during takeover"
                )
            if c.feedback is not None:
                raise ConfigError(f"{self.name}.teleop: {name} must not send feedback")
            for follower in c.followers:
                if follower not in self.followers:
                    raise ConfigError(
                        f"{self.name}.teleop: {name} drives {follower!r}, which the "
                        "policy does not"
                    )
                if follower in owners:
                    raise ConfigError(
                        f"{self.name}.teleop: {follower!r} is driven by both "
                        f"{owners[follower]} and {name}"
                    )
                owners[follower] = name
        missing = [f for f in self.followers if f not in owners]
        if missing:
            raise ConfigError(
                f"{self.name}.teleop: no teleop controller drives {', '.join(missing)}"
            )
        self._configure_teleop_sync(self._plan_teleop_sync(controllers, self.hold))
        for c in controllers.values():
            c.publisher = self.publisher  # one command sequence per follower
            c.command_extra = {"intervention": True}
            c.step_hooks = self.hooks
            c.step_context = self._teleop_context
        self.command_extra = {"intervention": False}
        self.teleop = dict(controllers)

    def teleop_inputs(self) -> list[str]:
        """The inputs the teleop controllers follow (not observed by the policy)."""
        return [c.source.name for c in self.teleop.values() if c.source is not None]

    def _plan_teleop_sync(
        self, controllers: Mapping[str, Controller], hold: Sequence[str]
    ) -> dict[JointController, tuple[tuple[int, ...], tuple[int, ...]]]:
        """The joints each controller syncs and those it rests, refused if it cannot."""
        sync = self.teleop_sync
        if sync is None:
            return {}
        where = f"{self.name}.teleop_sync"
        joints: dict[JointController, tuple[tuple[int, ...], tuple[int, ...]]] = {}
        for name, controller in controllers.items():
            source = controller.source
            if not isinstance(controller, JointController) or not isinstance(
                source, TakeoverSyncInput
            ):
                raise ConfigError(
                    f"{where}: teleop.{name} needs a joint controller whose input "
                    "can be moved (an actuated joint leader)"
                )
            try:
                plan = source.takeover_sync_plan(sync.leader)
            except (ValueError, OverflowError) as exc:
                raise ConfigError(f"{where}: {exc}") from exc
            follower = controller.follower
            drive, rest = set(plan.drive), set(plan.rest)
            indices: list[int] = []
            rest_indices: list[int] = []
            for i, entry in enumerate(controller.mapping):
                if (
                    self.teleop_hold
                    and f"{follower.name}.{follower.joint_names[i]}" in hold
                ):
                    continue
                leader_joint = entry["leader"]
                if leader_joint in plan.unavailable:
                    raise ConfigError(
                        f"{where}: leader {source.name}.{leader_joint}: "
                        f"{plan.unavailable[leader_joint]}"
                    )
                if leader_joint in drive:
                    indices.append(i)
                if leader_joint in rest:
                    rest_indices.append(i)
            if rest and not rest_indices:
                raise ConfigError(
                    f"{where}: leader {source.name} has no mapped rest joint "
                    f"outside teleop_hold for {follower.name}"
                )
            joints[controller] = tuple(indices), tuple(rest_indices)
        return joints

    def _configure_teleop_sync(
        self,
        joints: Mapping[JointController, tuple[tuple[int, ...], tuple[int, ...]]],
    ) -> None:
        sync = self.teleop_sync
        if sync is None:
            return
        for controller, (drive_joints, rest_joints) in joints.items():
            controller.configure_sync(
                drive_joints,
                sync.settle_tolerance,
                sync.timeout_s,
                sync.settle_s,
                sync.hold_s,
                rest_indices=rest_joints,
            )

    def sync_outputs(self) -> dict[str, str]:
        """One latest-value sync output per leader input."""
        if self.teleop_sync is None:
            return {}
        return {
            name: "sync" if i == 0 else f"sync_{name}"
            for i, name in enumerate(dict.fromkeys(self.teleop_inputs()))
        }

    def nested(self) -> list[Controller]:
        return list(self.teleop.values())

    def intent_inputs(self) -> list[str]:
        return self.teleop_inputs()

    def _views(self) -> dict[str, FollowerView]:
        return {
            name: FollowerView.of(msg, self.received.get(name, 0))
            for name, msg in self.latest.items()
            if name in self.followers
        }

    def begin_teleop(self, capture_ns: int | None = None) -> dict[str, Envelope] | None:
        """Hand off from the held targets and return any sync requests by input name."""
        self._check_not_loading()
        if not self.teleop:
            raise RuntimeError(f"{self.name} has no teleop controllers (teleop:)")
        views = self._views()
        missing = [f for f in self.followers if f not in views]
        if missing:
            raise RuntimeError(f"no state yet from {', '.join(missing)}")
        requests = self._sync_requests(views, capture_ns)
        if requests is not None:
            self._synced_inputs.update(requests)
        for c in self.teleop.values():
            # options() can override the YAML hold list after controllers bind.
            if requests is not None:
                assert isinstance(c, JointController)
                hold = self.hold if self.teleop_hold else ()
                c.begin_takeover_with_hold(views, hold, sync=True)
            elif self.teleop_hold:
                assert isinstance(c, HeldTakeover)
                c.begin_takeover_with_hold(views, self.hold)
            else:
                assert isinstance(c, Takeover)
                c.begin_takeover(views)
        self._clear()
        previous = self.control
        self.control = "teleop"
        if self.running and previous != "teleop":
            if self.episode is not None:
                self.episode["interventions"] += 1
                self.episode["teleop_since"] = time.monotonic()
            self._event(ControlChanged(previous, "teleop", "takeover"))

        return requests

    def _sync_requests(
        self, views: Mapping[str, FollowerView], capture_ns: int | None
    ) -> dict[str, Envelope] | None:
        sync = self.teleop_sync
        if sync is None:
            return None
        goals: dict[str, dict[str, float]] = {}
        rests: dict[str, dict[str, float]] = {}
        for c in self.teleop.values():
            assert isinstance(c, JointController) and c.source is not None
            goal = goals.setdefault(c.source.name, {})
            rest = rests.setdefault(c.source.name, {})
            view = views[c.follower.name]
            pose = c.leader_pose(view.target or view.positions)
            for indices, targets, kind in (
                (c.sync_indices, goal, "goals"),
                (c.sync_rest_indices, rest, "rest goals"),
            ):
                for i in indices:
                    joint = c.mapping[i]["leader"]
                    if joint in targets and targets[joint] != pose[joint]:
                        raise RuntimeError(
                            f"{c.source.name}.{joint}: conflicting sync {kind}"
                        )
                    targets[joint] = pose[joint]

        options: dict[str, Any] = {
            "max_speed": sync.max_speed,
            "timeout_s": sync.timeout_s,
        }
        if sync.leader:
            options["leader"] = dict(sync.leader)
        if sync.release_s > 0:
            options["release_s"] = sync.release_s
        if sync.hold_s > 0:
            options.update(hold=True, settle_s=sync.settle_s, hold_s=sync.hold_s)
        return {
            name: self.publisher.make(
                "sync",
                {
                    "joints": list(goal),
                    "goal": list(goal.values()),
                    **({"rest": rests[name]} if rests[name] else {}),
                    **options,
                },
                capture_ns,
            )
            for name, goal in goals.items()
        }

    def take_sync_releases(self) -> dict[str, Envelope]:
        """Release a leader once every controller sharing it has finished syncing."""
        sync = self.teleop_sync
        if sync is None or sync.hold_s <= 0:
            return {}
        by_input: dict[str, list[JointController]] = {}
        for c in self.teleop.values():
            assert isinstance(c, JointController) and c.source is not None
            by_input.setdefault(c.source.name, []).append(c)
        out: dict[str, Envelope] = {}
        for name, controllers in by_input.items():
            if any(c.sync_active for c in controllers):
                continue
            for c in controllers:
                if c.take_sync_release() and name not in out:
                    out[name] = self.publisher.make("sync", {"release": True})
        return out

    def take_sync_cancels(self) -> dict[str, Envelope]:
        """One cancel per leader input synced since the last cancel, once `reset` has
        dropped the teleop state (a follower FAULT/ESTOP or a silent follower): the
        leader ends the move or hold at once and restores its spring rests. A cancel
        reaching a leader with nothing to cancel does nothing."""
        cancels, self._sync_cancels = self._sync_cancels, set()
        return {
            name: self.publisher.make("sync", {"cancel": True})
            for name in sorted(cancels)
        }

    def resume_policy(self) -> None:
        """Hand back to the policy during an episode; it restarts from the held targets
        with a fresh history (`policy.reset`)."""
        if not self.running or self.policy is None:
            raise RuntimeError(
                "no episode running: start one (the policy starts with it)"
            )
        self._settle()
        self.policy.reset()
        self._clear()
        self.stale = False
        self.last_ns = 0
        self._handed_back()
        previous = self.control
        self.control = "policy"
        self._event(ControlChanged(previous, "policy", "handback"))
        self._event(PolicyRestarted("handback"))

    def _handed_back(self) -> None:
        since = self.episode.pop("teleop_since", None) if self.episode else None
        if self.episode is not None and since is not None:
            self.episode["intervention_s"] += time.monotonic() - since

    def end_teleop(self) -> None:
        """End teleoperation outside an episode; the followers hold."""
        if not self.running:
            self.control = ""

    def teleop_update(self, input_name: str, intent: Envelope) -> dict[str, Envelope]:
        """Commands from the teleop controllers following `input_name`, while they drive."""
        if self.control != "teleop":
            return {}
        views = self._views()
        if any(v.mode in ("FAULT", "ESTOP") for v in views.values()):
            return {}
        self._period_observation = None
        self.hooks.recorded.clear()
        out: dict[str, Envelope] = {}
        for c in self.teleop.values():
            if c.source is None or c.source.name != input_name:
                continue
            if all(f in views for f in c.followers):
                try:
                    sent = c.update(intent, {f: views[f] for f in c.followers})
                except HookError as exc:
                    log.exception("a hook stopped the episode")
                    self.fail(str(exc))
                    return {}
                out.update(sent)
                if sent and self.episode is not None:
                    self.hook_steps += 1
        if out and self.episode is not None:
            self.episode["commands"] += 1
        self.last_commands.update(
            {n: list(msg.payload["positions"]) for n, msg in out.items()}
        )
        if out and self.running:
            parts = []
            for name in self.followers:
                parts.append(
                    np.asarray(
                        self.last_commands.get(
                            name, views[name].target or views[name].positions
                        ),
                        dtype=float,
                    )
                )
            self.executed = np.concatenate(parts)
        return out

    @property
    def may_ask(self) -> bool:
        """Whether a hook here can send the session something: one of the YAML, or one
        the policy brings, which is known only once the policy is loaded."""
        return self.backend == "process" or bool(self.hook_entries)

    @property
    def records_notes(self) -> bool:
        """Whether the YAML declares notes of a hook as dataset columns."""
        return any(entry.record for entry in self.hook_entries)

    def hook_values(self, sent: Mapping[str, Envelope]) -> dict[str, Any] | None:
        """For the recorder: the notes the commands `sent` were made with, or None."""
        if not sent or not self.hooks.recorded:
            return None
        return {
            "command_seqs": [msg.seq for msg in sent.values()],
            "values": dict(self.hooks.recorded),
        }

    def _teleop_context(self, ctx: StepContext) -> StepContext | None:
        if not self.running:
            return None
        previous = self.last_commands.get(ctx.names[0].split(".", 1)[0])
        return replace(
            ctx,
            _previous=(lambda: np.asarray(previous, dtype=float))
            if previous is not None
            else ctx._previous,
            step=self.hook_steps,
            task=self.task,
            episode_index=self.episode_index,
            _hold=self.hold,
            _observation=self._hook_observation,
        )

    def _parse_homes(self, raw: object) -> None:
        """`home:` the saved pose(s) `home` moves the followers to before an episode: one
        spec with a single follower, else {follower: spec} (followers left out stay)."""
        if raw is None:
            return
        if len(self.followers) == 1 and isinstance(raw, dict) and "pose" in raw:
            raw = {self.follower.name: raw}
        if not isinstance(raw, dict) or not set(raw) <= set(self.followers):
            raise ConfigError(
                f"{self.name}.home: {{pose, max_speed, tolerance}}"
                + (
                    ""
                    if len(self.followers) == 1
                    else f" per follower ({', '.join(self.followers)})"
                )
            )
        for follower, spec in raw.items():
            home = parse_home(
                spec,
                f"{self.name}.home.{follower}"
                if len(self.followers) > 1
                else self.name,
                self.cfg.get("__dir__"),
                self.followers[follower],
                self.max_speed[follower],
            )
            if home is not None:
                self.homes[follower] = home

    def observes(self) -> list[str]:
        return list(self.cfg.get("observe", []))

    def bind(
        self,
        sources: dict[str, Recordable],
        dataset_fps: float,
        max_age_ms: Mapping[str, object] | None = None,
    ) -> None:
        """The specs of the observed sources and the dataset rate, so observations have
        exactly the keys and shapes of the recorded rows (`recording.schema`), and the
        recorder's `max_age_ms` of each: a sample older than that is not inferred on."""
        self.sources = {name: sources[name] for name in self.observes()}
        self.dataset_fps = dataset_fps
        self.max_age_ms = {
            name: positive(age, f"max_age_ms.{name}")
            for name, age in (max_age_ms or {}).items()
            if name in self.sources
        }

    # -- lifecycle (the policy node calls these) --------------------------------

    def load(self, factory: str | None = None, kwargs: dict | None = None) -> None:
        """Import and build the policy; `factory`/`kwargs` override the configuration."""
        if self.policy is None:  # what `begin_load` changes, also after a failure here
            self.arguments = factory, own(kwargs)
        # there is no policy to protect: `hold` counts for teleoperation from here on, also
        # when `bind` or a hook refuses the policy and only teleoperation is left
        self._install(self._build(factory, kwargs, self._apply))()

    def _build(
        self,
        factory: str | None = None,
        kwargs: dict | None = None,
        needed: Callable[[Needs], None] | None = None,
    ) -> Candidate:
        """Import, build and check a policy and its hooks. The controller stays as it is
        and can go on with its present policy (`begin_load` does this on a thread); what
        was built is closed again when a check refuses it. `needed` is told what the
        policy needs before `bind`."""
        from ..policy import load_policy
        from ..policy.provenance import (
            describe_policy,
            local_policy,
            snapshot_arguments,
        )
        from ..policy.remote import SERVER_KEYS, RemotePolicy, connect

        if self.backend == "server" and (factory or kwargs is not None):
            raise ConfigError(
                f"{self.name}: with backend: server the policy server loads the "
                "policy; --policy and --policy-kwargs have nothing to replace here"
            )
        local = None
        if self.backend == "server":
            policy: Policy = connect(**self.server)
            server = self.server
        else:
            reference = factory or self.cfg["factory"]
            # the factory's own copy: these are the base of the next `begin_load`
            arguments = (
                own(self.cfg.get("kwargs", {}) if kwargs is None else kwargs) or {}
            )
            robot_dir = str(self.cfg.get("__robot_dir__") or "")
            local = (
                reference,
                snapshot_arguments(arguments),
                {
                    "factory": "override" if factory else "config",
                    "kwargs": "override" if kwargs is not None else "config",
                },
                robot_dir,
            )
            policy = load_policy(reference, arguments, search=[robot_dir])
            server = {key: arguments[key] for key in SERVER_KEYS if key in arguments}
        if policy is self.policy:
            raise ConfigError(
                f"{self.name}: the factory returned the policy that is loaded already; "
                "it must make a new one on every call"
            )
        hooks = None
        offered: Sequence[object] = ()
        try:
            needs = self._needs_of(policy)
            if needed is not None:
                needed(needs)
            spec = partial(self._spec, needs.history, needs.hold)
            bind = getattr(policy, "bind", None)
            if callable(bind):  # the policy checks it gets what it was trained on
                bind(spec())
            offered = self._offered_hooks(policy)
            # a spec of their own: `bind` may have changed the mapping it was given
            hooks, hook_sources = self._build_hooks(offered, spec())
            if isinstance(policy, RemotePolicy):
                provenance: dict[str, object] = {
                    "backend": "server",
                    "server": {**server, "address": policy.address},
                }
                description = policy.describe_metadata()
            else:
                assert local is not None
                provenance = local_policy(*local)
                description = describe_policy(policy)
        except BaseException:
            # hooks that were refused are closed already; the policy may be one of them
            if hooks is not None or all(hook is not policy for hook in offered):
                retire(policy, hooks)
            raise
        return Candidate(
            policy,
            hooks,
            hook_sources,
            needs,
            provenance | description,
            (factory, own(kwargs)),
        )

    def begin_load(
        self,
        factory: str | None = None,
        kwargs: dict | None = None,
        ident: int | None = None,
    ) -> None:
        """Load another policy on a thread, outside an episode; `poll_load` uses it once
        it is built and keeps the present one when it is refused. `kwargs` are laid over
        those the present policy was loaded with (`config.overlay`); with `factory` they
        start empty. `status()["policy_load"]` tells how the load `ident` goes. What the
        policy observes, its rate, the hooks and their write limits stay the YAML's."""
        from ..config import overlay

        self._check_not_loading()
        if self.running or self.control:
            raise RuntimeError("stop the episode or the teleoperation first")
        if factory is None:
            factory, loaded = self.arguments
            if kwargs is None:
                kwargs = loaded
            else:
                base = self.cfg.get("kwargs") if loaded is None else loaded
                kwargs = cast(dict, overlay(base or {}, kwargs))
        elif not factory:  # e.g. `factory=$UNSET`: never the YAML's with other kwargs
            raise RuntimeError("factory is empty; expected <module:callable>")
        elif kwargs is None:
            kwargs = {}
        self._check_other_server(factory, kwargs)
        self._stop_relink()  # one connection at a time; the new policy may need it
        self.loading = Load(ident, partial(self._build, factory, kwargs))
        self.load_report = {"id": ident, "state": "loading", "error": ""}
        self.state, self.error = "loading", ""

    def poll_load(self) -> bool:
        """Finish a load whose policy is built or refused; True when that happened now.
        A built one is used at once, and is loaded when the one before is closed: its
        hooks are done with their last episode before the next one can start. That
        happens on a thread, because the node has to go on reading its events."""
        load = self.loading
        if load is None or not load.done.is_set():
            return False
        if load.candidate is not None and not load.installed:
            load.close_with(self._install(load.candidate))
            self.state = "loading"
        if load.closing:
            return False
        self.loading = None
        if load.candidate is None:
            self.refuse_load(load.ident, load.error)
            return True
        self.load_report = {"id": load.ident, "state": "loaded", "error": ""}
        self.state, self.error = "ready", ""
        return True

    def refuse_load(self, ident: int | None, error: str) -> None:
        """Report a load that did not happen; the present policy, if any, stays."""
        self.load_report = {"id": ident, "state": "refused", "error": error}
        if self.loading is not None or self.running or self.control:
            return
        if self.policy is None:
            self.state, self.error = "failed", f"loading the policy: {error}"
        else:
            self.state, self.error = "ready", ""

    def _check_not_loading(self) -> None:
        if self.loading is not None:
            raise RuntimeError("a policy is being loaded; wait until it is ready")

    def poll_link(self) -> bool:
        """Watch the connection to a policy server while no episode runs, and use the one
        a thread has made again (`Relink`); True when either happened now. The controller,
        its hooks and their statistics stay: the last episode may not be saved yet. A
        policy this node loaded itself has no connection."""
        policy = self._remote()
        if (
            policy is None
            or self.running
            or self.loading is not None
            or self.state == "failed"  # the episode is not ended yet
        ):
            return False
        if self.relink is None:
            if policy.check():
                return False
            from .policy_link import Relink

            self.reconnected = None
            self.relink = Relink(policy, partial(self._ask_again, policy))
            return True
        if not self.relink.done.is_set():
            return False
        description = self.relink.finish()
        self.relink = None
        self.provenance = {
            key: self.provenance[key]
            for key in ("backend", "server")
            if key in self.provenance
        } | description
        self.reconnected = description.get("describe", {})
        if not self.episode_policy and self._names_server(policy, self.error):
            self.error = ""  # a refused start; a failed episode keeps its reason
        return True

    def _remote(self) -> RemotePolicy | None:
        from ..policy.remote import RemotePolicy

        return self.policy if isinstance(self.policy, RemotePolicy) else None

    def _check_other_server(self, factory: str | None, kwargs: dict | None) -> None:
        """Refuse to load from the server this run is connected to: it serves one
        connection, and the present one stays open until the new policy is built."""
        from ..policy.remote import ADDRESS

        remote = self._remote()
        kwargs = self.cfg.get("kwargs") if kwargs is None else kwargs
        if (
            remote is not None
            and not remote.lost
            and (factory or self.cfg.get("factory")) == "roboloom.policy.remote:connect"
            and (kwargs or {}).get("address", ADDRESS) == remote.address
        ):
            raise RuntimeError(
                "the policy server loads the policy: restart it with the other policy, "
                "and this run connects to it again"
            )

    @staticmethod
    def _names_server(policy: RemotePolicy, error: str) -> bool:
        return f"policy server {policy.address}" in error

    def _stop_relink(self) -> None:
        relink, self.relink, self.reconnected = self.relink, None, None
        if relink is not None:
            relink.end()

    def _ask_again(self, known: RemotePolicy, new: RemotePolicy) -> dict[str, object]:
        """Bind the policy of a server that is back, in the order of the first load, and
        describe it; refused when it needs what this run was not started with."""
        needs = self._needs_of(new)
        pairs = {
            "observation_history": (self.history, needs.history),
            "hold": (list(self.hold), list(needs.hold)),
            "action_horizon": (self.horizon, needs.horizon),
            "timing": (self.timing, needs.timing),
            "hook events": (list(known.events), list(new.events)),
        }
        changed = [
            f"{key} {before} before, {now} now"
            for key, (before, now) in pairs.items()
            if before != now
        ]
        if changed:
            raise ConfigError("; ".join(changed))
        new.bind(self.spec())
        return new.describe_metadata()

    def _needs_of(self, policy: Policy) -> Needs:
        """What the model needs, stated by the policy itself (`options()`), else the
        YAML's: never what the policy loaded before it had asked for."""
        from ..policy import OPTIONS

        options = getattr(policy, "options", None)
        wanted = options() if callable(options) else {}
        if not isinstance(wanted, Mapping) or not set(wanted) <= set(OPTIONS):
            raise ValueError(
                f"{self.name}: the policy's options() must be a mapping with keys "
                f"from {sorted(OPTIONS)}"
            )
        timing = wanted.get("timing", False)
        if not isinstance(timing, bool):
            raise ConfigError(
                f"{self.name}: the policy's options(): timing must be true or "
                f"false, not {timing!r}"
            )
        return self._check_needs(
            wanted.get("observation_history", self.cfg.get("observation_history", 1)),
            wanted.get("hold", self.cfg.get("hold", [])),
            wanted.get("action_horizon", self.cfg.get("action_horizon", 1)),
            timing,
        )

    def _install(self, new: Candidate) -> Callable[[], None]:
        """Use a built policy from now on; returns what closes the one it replaces. That
        may wait for a running inference and for the last events of its hooks."""
        old, hooks, running = self.policy, self.hooks, self.orphans
        self._apply(new.needs)
        self._use_hooks(new.hooks, new.hook_sources)
        self.policy, self.provenance = new.policy, new.provenance
        self.arguments = new.arguments
        self.orphans = []
        self.infer_ms.clear()  # the times of the old policy
        self.state = "ready"
        return partial(retire, old, hooks, running)

    @staticmethod
    def _offered_hooks(policy: Policy | None) -> Sequence[object]:
        """The policy's own `hooks()`, asked for after `bind`."""
        offered = getattr(policy, "hooks", None)
        contributed = offered() if callable(offered) else ()
        if not isinstance(contributed, Sequence) or isinstance(
            contributed, (str, bytes)
        ):
            raise ConfigError("policy hooks() must return a sequence of Hook objects")
        return contributed

    def _build_hooks(
        self, contributed: Sequence[object], spec: PolicySpec
    ) -> tuple[HookChain, dict[str, tuple[str, ...]]]:
        """Called after policy.bind: factories and policy contributions share validation."""
        hook_spec = HookSpec(
            names=tuple(self.names),
            units=spec.units,
            hold=spec.hold,
            observation=spec.observation,
            rate_hz=self.rate_hz,
            command_hz=self.command_hz,
            dataset_fps=self.dataset_fps,
            sources=("policy", "teleop") if self.teleop else ("policy",),
        )
        chain = HookChain(
            build_hooks(
                [replace(e, kwargs=own(e.kwargs)) for e in self.hook_entries],
                contributed,
                hook_spec,
                search=[str(self.cfg.get("__robot_dir__") or "")],
                connect=self.outbox.link,
            )
        )
        # Map observation keys to their producers once, without decoding any samples.
        from ..recording.schema import joined_parts

        sources = {**self.followers, **self.sources}
        producers: dict[str, tuple[str, ...]] = {
            key: (name,)
            for name, source in sources.items()
            for key in source.features(self.dataset_fps)
        }
        producers.update(
            {
                key: tuple(name for name, _ in parts)
                for key, parts in joined_parts(sources, self.dataset_fps).items()
            }
        )
        return chain, producers

    def _use_hooks(
        self, chain: HookChain, producers: dict[str, tuple[str, ...]]
    ) -> None:
        self.hooks, self._hook_sources = chain, producers
        for controller in self.teleop.values():
            controller.step_hooks = chain
            controller.step_context = self._teleop_context

    def _bind_hooks(self) -> None:
        """Build the hooks of the present policy again."""
        self.hooks.close()
        offered = self._offered_hooks(self.policy)
        self._use_hooks(*self._build_hooks(offered, self.spec()))

    def _event(self, event: Event) -> None:
        began = time.monotonic_ns()
        try:
            self.hooks.emit(event, rate_hz=self.rate_hz)
        except HookError as exc:
            self.fail(str(exc))
            raise
        # As during a sync inference, newer samples wait in the queue meanwhile. Taken
        # for stale, the old ones would start the policy over, which waits here again.
        ended = time.monotonic_ns()
        for name in self.max_age_ms:  # one block for the events of one handover
            first, _ = self._sync_blocks.get(name, (began, ended))
            self._sync_blocks[name] = (first, ended)

    def spec(self) -> PolicySpec:
        """The observation's features and the action's names this policy is given."""
        return self._spec(self.history, self.hold)

    def _spec(self, history: int, hold: tuple[str, ...]) -> PolicySpec:
        from ..policy import PolicySpec
        from ..recording.schema import observation_features, state_names

        return PolicySpec(
            observation=observation_features(
                {**self.followers, **self.sources}, self.dataset_fps
            ),
            action=tuple(state_names(self.followers)),
            rate_hz=self.rate_hz,
            dataset_fps=self.dataset_fps,
            history=history,
            hold=hold,
            units=tuple(f.unit for f in self.followers.values() for _ in f.joint_names),
            inference=self.inference,
        )

    def start(
        self,
        task: str,
        episode_index: int | None = None,
        episode_id: int | None = None,
    ) -> None:
        """Start after the previous end event; refuse a blocked start after 60 s."""
        self._check_not_loading()
        if self.policy is None:
            raise RuntimeError("policy not loaded")
        if self.running:
            raise RuntimeError("an episode is already running")
        remote = self._remote()
        if remote is not None and not remote.check():
            raise RuntimeError(self.relink.report[1] if self.relink else remote.lost)
        self.episode_id, self.ended = episode_id, None
        self.popped = self.hook_steps = 0
        self.stale_drops = 0
        self._settle()
        started_at, t0 = time.time(), time.monotonic()
        self.hooks.reset_stats()  # before the event: its errors count for this episode
        # The barrier queues behind the preceding EpisodeEnded on each step hook.
        self.hooks.emit(
            EpisodeStarted(
                task, episode_index, self.dataset_root, started_at, episode_id
            ),
            rate_hz=self.rate_hz,
        )
        self.policy.reset()
        self.task, self.episode_index, self.running = task, episode_index, True
        self._clear()
        self.stale, self.error, self.load_report = False, "", {}
        if self.reconnected is not None:
            self.reconnected = None
            self.infer_ms.clear()  # the times of the policy served before
        self.last_ns = 0
        self.state, self.control = "running", "policy"
        self.episode_policy = dict(self.provenance)
        self.episode = {
            "task": task,
            "episode_index": episode_index,
            "dataset_root": self.dataset_root,
            "episode_id": episode_id,
            "started_at": started_at,
            "t0": t0,
            "commands": 0,
            "interventions": 0,
            "intervention_s": 0.0,
        }

    def stop(self, reason: EndReason = "stopped", error: str = "") -> None:
        """End once, without blocking the control thread on event handlers."""
        if self.running or (self.episode_id is not None and self.ended is None):
            self.ended = reason
        self.running = False
        self.control = ""
        self._clear()
        if self.loading is None and self.policy is not None:
            self.state = "ready"
        if self.episode is None:
            return
        self._handed_back()
        episode, self.episode = self.episode, None
        jobs = list(self.orphans)

        def settle() -> None:
            deadline = time.monotonic() + SETTLE_S
            for job in jobs:
                if not job.done.wait(max(0.0, deadline - time.monotonic())):
                    log.warning("inference still running before hook episode_ended")

        event = EpisodeEnded(
            task=episode["task"],
            reason=reason,
            error=error,
            episode_index=episode["episode_index"],
            dataset_root=episode["dataset_root"],
            steps=self.hook_steps,
            commands=episode["commands"],
            interventions=episode["interventions"],
            intervention_s=round(episode["intervention_s"], 3),
            filtered_steps=self.hooks.filtered,
            started_at=episode["started_at"],
            duration_s=round(time.monotonic() - episode["t0"], 3),
            episode_id=episode["episode_id"],
        )
        self.hooks.log_stats()
        self.hooks.emit(event, settle=settle)

    def refuse_start(self, episode_id: int | None, error: str) -> None:
        """Report the refused start to the session and leave commands stopped."""
        if self.running or self.control:
            self.stop("interrupted", error)
        self.episode_id, self.ended, self.error = episode_id, "refused", error
        self.popped = self.stale_drops = 0

    def fail(self, error: str) -> None:
        """Fail the episode; commands stop and the followers hold."""
        self.stop("failed", error)
        self.state, self.error = "failed", error

    def reset(self, why: str = "") -> None:
        """Stop and drop the teleop state. A leader still syncing (or with a synced
        spring rest) gets a cancel through `take_sync_cancels`."""
        self.stop("interrupted", why)
        for c in self.teleop.values():
            c.reset()
        self._sync_cancels |= self._synced_inputs
        self._synced_inputs.clear()

    def shutdown(self) -> None:
        """End a running episode, drain events (60 s cap), then close hooks."""
        self.stop("shutdown")
        self._stop_relink()
        self.hooks.close()
        load, self.loading = self.loading, None
        if load is not None:
            load.end()

    def observe(self, name: str, msg: Envelope) -> None:
        self.latest[name] = msg
        block = self._sync_blocks.get(name)
        if block is not None and msg.t_capture_ns >= block[1]:
            del self._sync_blocks[name]
        if name in self.followers:
            self.received[name] = time.monotonic_ns()

    # -- stepping ---------------------------------------------------------------

    def observation(self) -> dict[str, Any] | None:
        """Dataset-keyed observation, or None until every observed source has a sample."""
        from ..recording.schema import observation_frame

        sources = {**self.followers, **self.sources}
        if any(n not in self.latest for n in sources):
            return None
        out = observation_frame(sources, self.latest, self.dataset_fps)
        out["task"] = self.task
        return out

    def _hook_observation(self) -> Mapping[str, Any]:
        if self._period_observation is None:
            from ..recording.schema import observation_frame

            sources = {**self.followers, **self.sources}
            producers = {
                n for key in self.hooks.observe for n in self._hook_sources[key]
            }
            self._period_observation = observation_frame(
                {n: s for n, s in sources.items() if n in producers},
                self.latest,
                self.dataset_fps,
                keys=self.hooks.observe,
                lazy=True,
            )
        return self._period_observation

    def _context(
        self,
        source: Literal["policy", "teleop"],
        now: int,
        held: np.ndarray,
        chunk: ChunkPosition | None = None,
    ) -> StepContext:
        snapshots = dict(self.last_commands)

        def previous() -> np.ndarray:
            parts = []
            start = 0
            for name, follower in self.followers.items():
                stop = start + len(follower.joint_names)
                parts.append(
                    np.asarray(snapshots.get(name, held[start:stop]), dtype=float)
                )
                start = stop
            return np.concatenate(parts)

        return StepContext(
            source=source,
            step=self.hook_steps,
            t_ns=now,
            rate_hz=self.rate_hz,
            task=self.task,
            episode_index=self.episode_index,
            names=tuple(self.names),
            chunk=chunk,
            _held=lambda: held,
            _previous=previous,
            _state=lambda: np.concatenate(
                [
                    np.asarray(self.latest[n].payload["positions"], dtype=float)
                    for n in self.followers
                ]
            ),
            _observation=self._hook_observation,
            _hold=self.hold,
        )

    def _stale_sources(self, now: int, *, queued: bool = False) -> list[str]:
        """Observed inputs and sensors whose latest sample is older than `max_age_ms`."""
        old = []
        for name, max_age in self.max_age_ms.items():
            sample = self.latest.get(name)
            if sample is None:
                continue
            capture = sample.t_capture_ns
            age_ns = now - capture
            if queued and (block := self._sync_blocks.get(name)) is not None:
                began, ended = block
                # A queued chunk can outlast the backlog caused by its own inference.
                # Count time before and after that block, so a frozen input still ages.
                age_ns -= max(0, min(now, ended) - max(began, capture))
            if age_ns > max_age * 1e6:
                old.append(name)
        return old

    def _hold_stale(self, sources: list[str]) -> None:
        if self.queue or not self.interpolator.needs_new_action():
            self.stale_drops += 1
        self._clear()
        if not self.stale:
            self._event(ObservationStale(tuple(sources)))
        self.stale = True
        self.state, self.error = "stale_observation", f"{sources[0]} is stale"

    def _remember(self, observation: dict[str, Any], held: np.ndarray) -> None:
        """Add this action period's frame to the history (the first one fills it)."""
        frame = {k: v for k, v in observation.items() if isinstance(v, np.ndarray)}
        frame["action"] = np.asarray(
            held if self.executed is None else self.executed, dtype=np.float32
        )
        for _ in range(1 if self.frames else self.history):
            self.frames.append(frame)

    def _with_history(self, observation: dict[str, Any]) -> dict[str, Any]:
        if self.history == 1:
            return observation
        frames = list(self.frames)
        history = {key: np.stack([f[key] for f in frames]) for key in frames[0]}
        return {**observation, "history": history}

    def _timing(self, now: int) -> dict[str, Any]:
        """`observation["timing"]` of an inference that starts at `now`."""
        captured = {
            name: self.latest[name].t_capture_ns
            for name in (*self.followers, *self.sources)
        }
        return {
            "now_ns": now,
            "step": self.popped,
            "dropped": self.dropped,
            "sources": {
                name: {"capture_ns": t, "age_ms": (now - t) / 1e6}
                for name, t in captured.items()
            },
        }

    def tick(self, now_ns: int | None = None) -> dict[str, Envelope]:
        """The next command per follower while an episode runs: a new action every
        `interpolation_multiplier` ticks (inferring when none is queued) and the steps
        toward it in between. Nothing while a follower has no state yet or latched
        FAULT/ESTOP."""
        now = time.monotonic_ns() if now_ns is None else now_ns
        if not self.running or self.policy is None or self.control != "policy":
            return {}
        states = {name: self.latest.get(name) for name in self.followers}
        if any(
            s is None or s.payload.get("mode") in ("FAULT", "ESTOP")
            for s in states.values()
        ):
            return {}
        # Check on every command, including the interpolation between actions.
        if old := self._stale_sources(now, queued=True):
            self._hold_stale(old)
            return {}
        if self.interpolator.needs_new_action():
            if self.stale:  # fresh again: the policy starts over
                self._settle()
                self.policy.reset()
                self.stale, self.error = False, ""
                self._event(PolicyRestarted("stale_recovered"))
            self._period_observation = None
            held = np.concatenate(
                [
                    np.asarray(
                        s.payload.get("target") or s.payload["positions"],  # type: ignore[union-attr]
                        dtype=np.float64,
                    )
                    for s in states.values()
                ]
            )
            if self.inference == "async":
                self._collect()
                wanted = self.job is None and len(self.queue) <= self.replan_at
            else:
                wanted = not self.queue
            if (self.history > 1 and not self.sampled) or wanted:
                observation = self.observation()
                self._period_observation = observation
                if observation is None:
                    self.state = "waiting_observation"
                    return {}
                if wanted and (self.inference == "sync" or self._sync_blocks):
                    checked_at = time.monotonic_ns() if now_ns is None else now
                    if self._stale_sources(checked_at):
                        # Never extend the allowance by starting a new inference on
                        # an old sample, even if the last chunk has just run out.
                        if old := self._stale_sources(checked_at, queued=True):
                            self._hold_stale(old)
                        else:
                            self.state = "waiting_observation"
                        return {}
                if self.history > 1 and not self.sampled:
                    self._remember(observation, held)
                    self.sampled = True
                if wanted:
                    observation = self._with_history(observation)
                    began = time.monotonic_ns() if now_ns is None else now
                    if self.timing:  # in a copy: hooks may read this frame
                        observation = {**observation, "timing": self._timing(began)}
                if wanted and self.inference == "async":
                    self.job = _Inference(self.policy, observation, self.popped)
                elif wanted:
                    t0 = time.perf_counter_ns()
                    actions = self.policy.infer(observation)
                    elapsed = time.perf_counter_ns() - t0
                    ended = time.monotonic_ns() if now_ns is None else began + elapsed
                    self._sync_blocks = dict.fromkeys(self.max_age_ms, (began, ended))
                    self._queue(actions, elapsed / 1e6)
                    if now_ns is None:  # infer took time
                        now = time.monotonic_ns()
            if not self.queue:  # async: the chunk is not there yet; the followers hold
                self.state = "late_inference" if self.popped else "waiting_inference"
                return {}
            chosen = self.queue.popleft().copy()
            chosen[self.hold_index] = held[self.hold_index]
            self.hooks.recorded.clear()  # until the next action
            try:
                filtered = self.hooks.run(
                    chosen,
                    self._context(
                        "policy",
                        now,
                        held,
                        ChunkPosition(
                            self._chunk_id, self._chunk_position, self._chunk_length
                        ),
                    ),
                )
            except HookError as exc:
                log.exception("a hook stopped the episode")
                self.fail(str(exc))
                return {}
            if now_ns is None:
                now = time.monotonic_ns()
            self._filtered = filtered != chosen
            self.popped += 1
            self.hook_steps += 1
            self._chunk_position += 1
            self.sampled = False
            # after a reset the line starts from what the followers hold
            following = self.queue[0].copy() if self.queue else None
            if following is not None:
                following[self.hold_index] = held[self.hold_index]
                following[self._filtered] = filtered[self._filtered]
            self.interpolator.add(filtered, previous=held, next=following)
        action = self.interpolator.get()
        assert action is not None  # an action was just added if the steps ran out
        period = 1 / self.command_hz
        dt = max((now - self.last_ns) / 1e9, 1e-6) if self.last_ns else period
        span = min(dt, 2 * period)
        out: dict[str, Envelope] = {}
        sent: list[float] = []
        start = 0
        for name, follower in self.followers.items():
            part = action[start : start + len(follower.joint_names)]
            part_filtered = bool(
                self._filtered[start : start + len(follower.joint_names)].any()
            )
            start += len(follower.joint_names)
            payload = states[name].payload  # type: ignore[union-attr]  # checked above
            # step from what the follower holds, as the joint controller does
            previous = list(payload.get("target") or payload["positions"])
            step = self.max_speed[name] * span
            limited = [
                max(p - step, min(p + step, float(x)))
                for p, x in zip(previous, part, strict=True)
            ]
            out[name] = self.command(name, limited, now, filtered=part_filtered)
            self.last_commands[name] = limited
            sent += limited
        # the history's action is the command that went out (what the recorder writes
        # as `action`), not the policy's target before the speed limit
        self.executed = np.asarray(sent, dtype=np.float64)
        self.last_ns = now
        if self.episode is not None:
            self.episode["commands"] += 1
        return out

    def _collect(self) -> None:
        """Take over a finished inference (async): its chunk replaces the queue, without
        the actions whose time has passed while it was computed."""
        job = self.job
        if job is None or not job.done.is_set():
            return
        self.job = None
        if job.error is not None:
            raise job.error
        self.dropped = self.popped - job.issued
        self.queue.clear()
        self._queue(job.actions, job.ms, skip=self.dropped)

    def _queue(self, output: Any, ms: float, skip: int = 0) -> None:
        """Queue the first `action_horizon` steps of the policy's output (from `skip`)."""
        actions = np.asarray(output, dtype=np.float64)
        self.infer_ms.append(ms)
        n = sum(len(f.joint_names) for f in self.followers.values())
        if actions.ndim == 1:
            actions = actions[None, :]
        if actions.ndim != 2 or actions.shape[1] != n:
            raise ValueError(
                f"policy returned shape {actions.shape}; expected [{n}] or [H, {n}]"
            )
        driven = np.delete(actions, self.hold_index, axis=1)
        if not np.isfinite(driven).all():  # `hold` entries may be anything
            raise ValueError(
                f"policy returned non-finite targets (shape {actions.shape})"
            )
        self._chunk_id += 1
        self._chunk_position = skip
        self._chunk_length = min(len(actions), self.horizon)
        self.queue.extend(actions[skip : self.horizon])
        self.state = "running"

    def update(
        self,
        intent: Envelope,
        views: Mapping[str, FollowerView],
        now_ns: int | None = None,
    ) -> dict[str, Envelope]:
        raise TypeError(f"{self.name}: a policy controller is stepped by `tick`")

    def status(self) -> dict:
        out: dict = {
            "state": self.state,
            "queued": len(self.queue),
            "interpolation": self.multiplier,
            "step": self.popped,  # actions executed since the episode started
            "episode": self.episode_id,
            "running": self.running,
            "stale_drops": self.stale_drops,
        }
        if self.ended is not None:
            out["ended"] = self.ended
        if self.episode_policy:
            out["policy"] = self.episode_policy
        elif self.policy is not None and self.provenance:
            out["policy"] = self.provenance
        if self.load_report:
            out["policy_load"] = self.load_report
        if self.inference == "async":
            out["inference"] = "async"
            out["dropped"] = self.dropped
        if self.infer_ms:
            out["infer_ms"] = round(self.infer_ms[-1], 1)
            out["infer_max_ms"] = round(max(self.infer_ms), 1)
            if self.inference == "sync" and self.max_age_ms:
                name = min(self.max_age_ms, key=self.max_age_ms.__getitem__)
                age = self.max_age_ms[name]
                if self.infer_ms[-1] > age:
                    out["slow_inference"] = (
                        f"{self.infer_ms[-1]:.1f} ms > max_age_ms.{name} {age:g} ms"
                    )
        if self.hooks.entries:
            out.update(self.hooks.status())
        if self.teleop:
            out["control"] = self.control or "hold"
            if self.control == "teleop":
                pickup: dict[str, float] = {}
                syncing: dict[str, float] = {}
                sync_in_progress = False
                for c in self.teleop.values():
                    status = c.status()
                    pickup.update(status.get("pickup", {}))
                    out["teleop_state"] = status.get("state")
                    if "syncing" in status:
                        syncing.update(status["syncing"])
                        sync_in_progress |= status["state"] == "syncing"
                    if "sync_hold_s" in status:
                        out["sync_hold_s"] = status["sync_hold_s"]
                    if status.get("sync_timeout"):
                        out["sync_timeout"] = True
                if sync_in_progress:
                    out["teleop_state"] = "syncing"
                    out["syncing"] = syncing
                if pickup:
                    out["pickup"] = pickup
        # an episode not saved yet is recorded with this status: it had the old server
        if self.reconnected is not None and not self.episode_policy:
            out["reconnected"] = self.reconnected
        error, remote = self.error, self._remote()
        if self.relink is not None and remote is not None and self.state != "failed":
            out["state"], lost = self.relink.report
            own = error and not self._names_server(remote, error)
            error = f"{lost}; before that: {error}" if own else lost
        if error:
            out["error"] = error
        return out
