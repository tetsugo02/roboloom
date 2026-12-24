"""Serial Session operations, independent monitoring, and an emergency send path."""

from __future__ import annotations

import contextlib
import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal, cast

from ..config import CONFIG_FILE, RobotConfig
from ..controllers.teleop import teleop_mode
from ..core.node_log import with_log
from ..core.traits import ending_note
from ..errors import Cancelled
from ..recording.episodes import as_chosen, parse_save
from ..runtime.node import (
    follower_latch_warning,
    latched_follower_warning,
    next_episode_index,
    start_warning,
    teleop_warning,
)
from ..runtime.policy_load import load_warning, loaded, parse_words, policy_node
from ..runtime.session import (
    EpisodeFailed,
    EpisodeResult,
    Session,
    SessionError,
    _NodeFailed,
    _ui_launch,
    aborted_by,
    steps_done,
)
from .home import home_details
from .models import (
    NOT_ASKED,
    NOT_SAVED,
    Capabilities,
    Closed,
    FieldQuestion,
    LogEvent,
    NodeSnapshot,
    Operation,
    OperatorState,
    Publish,
    Signal,
    SignalKind,
    Snapshot,
    Value,
)
from .record import (
    dataset_index,
    describe,
    describe_stopped,
    episode_number,
    progress,
)
from .render import STALE_S, describe_report, is_save_failure, save_failure_message

_FIRST_HOME_PHASE = "confirm the first move home"
SAME_FAILURE_S = 1.0  # one failure is found in several places within this time
ESTOP_SENT = "ESTOP sent; follower stop is not yet confirmed"


class _ServerAway(Exception):
    """Ends the wait of `SessionBackend._wait_ready`."""


@dataclass(frozen=True)
class RecordingPlan:
    task: str
    seconds: float
    episodes: int = 1
    save: bool = True
    home: bool | str = False
    # end an episode after this many actions of the policy; `seconds` is then its limit
    steps: int | None = None
    confirm: bool = False

    def __post_init__(self) -> None:
        if not self.task.strip() or self.seconds <= 0 or self.episodes < 1:
            raise ValueError(
                "task, positive seconds and at least one episode are required"
            )
        if self.confirm and not self.save:
            raise ValueError("confirm requires a plan that saves episodes")


class SessionBackend:
    def __init__(
        self,
        launch: Callable[[], Session],
        *,
        mode: str = "run",
        recording: RecordingPlan | None = None,
        reselect: bool = False,
        note: str = "",
    ):
        """`reselect`: the quit dialog also offers to close and choose the launch options
        again (the run then ends with the outcome "reselect"). `note`: said at the start."""
        self.launch, self.mode, self.recording = launch, mode, recording
        self._saves = recording is None or recording.save
        self.reselect = reselect
        self._note = note
        self._reselected = False
        self.session: Session | None = None
        self._publish: Publish = lambda _: None
        self._queue: queue.Queue[tuple[str, threading.Event]] = queue.Queue()
        self._emergencies: queue.Queue[
            tuple[Literal["estop", "cancel"], threading.Event] | None
        ] = queue.Queue()
        self._cancel = threading.Event()
        self._finish_recording = threading.Event()
        self._discard_requested = False
        self._finish_save: str | None = None  # the save asked for with `finish`
        self._question: FieldQuestion | None = None  # what the last save has to know
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._lock = threading.RLock()
        self._threads: list[threading.Thread] = []
        self._busy = True
        self._closing = False
        self._release = False
        self._phase = "launching"
        self._warning = ""
        self._quality: tuple[str, ...] = ()  # the stopped episode's
        # the last saved episode's, and how many in a row were saved with warnings
        self._last_quality = ""
        self._quality_streak = 0
        self._episode = False
        self._recording = False
        self._rec_started: float | None = None
        self._index = 0
        self._task = ""  # the open episode's; of no meaning without one (`_episode`)
        # the plan's open episode in the dataset, as it stood when the episode started
        self._dataset: int | None = None
        self._first_prepare = True
        self._home_prompt: str | None = None
        self._estop = False
        self._estop_ns = 0
        self._estop_confirmed = False
        self._log_offset = 0
        self._failure_signalled = float("-inf")
        self._lost = False  # the operation running lost its episode, and signalled it
        self.failure = ""
        # teleop / policy asked for while an episode of the recording plan runs
        self._handovers: queue.Queue[str] = queue.Queue()

    def start(self, publish: Publish) -> None:
        if self._threads:
            raise RuntimeError("backend already started")
        self._publish = publish
        publish(self._snapshot())
        if not self._saves:
            self._log(NOT_SAVED, "warn")
        if self._note:
            self._log(self._note)
        emergency = threading.Thread(target=self._emergency_loop, name="operator-estop")
        worker = threading.Thread(target=self._work, name="operator-session")
        self._threads = [worker, emergency]
        emergency.start()
        worker.start()

    def _log(self, text: str, level: str = "info", style: str = "") -> None:
        self._publish(LogEvent(text, level, style))

    def _signal(self, kind: SignalKind) -> None:
        if kind == "failure":
            with self._lock:
                now = time.monotonic()
                if now - self._failure_signalled < SAME_FAILURE_S:
                    return
                self._failure_signalled = now
        self._publish(Signal(kind))

    def _signal_end(self, result: EpisodeResult) -> None:
        # the quality of a run that saves nothing is not shown
        self._signal("warning" if result.warnings and self._saves else "end")

    def _signal_error(self, exc: Exception, name: str) -> None:
        """The operation `name` raised: a failure when it costs an episode or came from a
        node, a warning when the next one cannot start, else nothing: it was asked for at
        the screen, which says it."""
        if self._lost:
            return
        report = exc.report if isinstance(exc, SessionError) else None
        # still open or dropped: the episode was not saved
        unsaved = report is not None and (self._episode or report.get("dropped"))
        if isinstance(exc, _NodeFailed | EpisodeFailed) or (
            unsaved and name in ("start", "stop", "finish", "save")
        ):
            self._signal("failure")
        elif name == "start" or (
            # it was saved or discarded; the move home after it failed
            report is not None and not self._episode and name in ("save", "discard")
        ):
            self._signal("warning")

    def _report(self, report: dict) -> None:
        # Session.poll gives the failure of a queued save as an error note
        if is_save_failure(report) or report.get("level") == "error":
            self._signal("failure")
        elif "hook" in report and "hook_request" not in report:
            # (a hook that ends the episode is heard by its end)
            self._signal("warning" if report["level"] == "warn" else "notice")
        line = describe_report(report)
        self._log(line.plain, style=str(line.style))

    def _snapshot(self) -> Snapshot:
        with self._lock:
            session = self.session
            if session is None:
                return Snapshot(
                    "roboloom",
                    self.mode,
                    self._phase,
                    operations=(
                        Operation("estop", "Emergency stop"),
                        Operation("quit", "Quit", confirmation="quit"),
                    ),
                    state="launching",
                    saves=self._saves,
                )
            status = session.status()
            failed = session.failed_nodes()
            now = time.monotonic_ns()
            nodes: list[NodeSnapshot] = []
            owners = {
                **session.cfg.followers,
                **session.cfg.inputs,
                **session.cfg.controllers,
                **session.cfg.sensors,
            }
            for name, item in status.items():
                owner = owners.get(name)
                config = getattr(owner, "cfg", {})
                kind = str(config.get("type", ""))
                nodes.append(
                    NodeSnapshot(
                        name,
                        str(item.get("role", "unknown")),
                        kind,
                        str(item.get("level", "ok")),
                        max(0.0, (now - item.get("t_ns", 0)) / 1e9),
                        cast(dict[str, Value], item.get("fields", {})),
                        int(item.get("t_ns", 0)),
                    )
                )
            followers = [n for n in nodes if n.name in session.cfg.followers]
            controllers = [n for n in nodes if n.name in session.cfg.controllers]
            recorder = status.get("recorder", {}).get("fields", {})
            recording = self._recording or recorder.get("state") == "recording"
            stopped = self._episode or recorder.get("state") == "stopped"
            mode = teleop_mode(session.cfg.controllers)
            control = None
            if mode is not None and mode.policy is not None:
                control = status.get(mode.policy, {}).get("fields", {}).get("control")
            elif (
                mode is not None
                and not recording
                and any(n.fields.get("armed") for n in followers)
            ):
                control = "teleop"
            caps = Capabilities(
                home=any(c.homes for c in session.cfg.controllers.values()),
                teleop=mode is not None,
                handback=mode is not None and mode.handback,
                release=bool(session.torqued or session.actuated),
                hold=bool(session.held),
                torqued=bool(session.torqued),
                reselect=self.reselect,
                release_note=session.release_note(),
                quit_note=ending_note(session.limp_at_end),
            )
            estopped = any(n.fields.get("mode") == "ESTOP" for n in followers)
            latches = [
                warning
                for node in followers
                if (warning := follower_latch_warning(node.name, node.fields))
            ]
            homing = any(
                n.fields.get("mode") == "HOMING"
                or n.fields.get("home_state") in ("moving", "settling")
                for n in followers
            )
            state: OperatorState
            if self._estop or estopped:
                state = "estop"
            elif latches:
                state = "fault"
            elif homing:
                state = "homing"
            elif recording:
                state = "recording"
            elif stopped:
                state = "stopped"
            elif control == "teleop":
                state = "teleop"
            elif self._phase == "complete":
                state = "complete"
            else:
                state = "hold"

            control_owner = ""
            if caps.handback and control == "teleop":
                control_owner = "leader"
            elif mode is not None and mode.policy is not None and recording:
                control_owner = "policy"
            elif (
                caps.teleop and not caps.handback and (recording or control == "teleop")
            ):
                control_owner = "leader"

            alignment = ""
            failures = [self._failure_reason([node]) for node in failed]
            failures.extend(latches)
            problems = [
                f"{n.name}: no status for {n.age_s:.0f} s"
                for n in nodes
                if "t_ns" in status[n.name] and n.age_s > STALE_S
            ]
            for node in controllers:
                fields = node.fields
                if fields.get("state") == "failed":
                    why = fields.get("error") or "see its log"
                    problems.append(
                        with_log(f"{node.name}: controller failed: {why}", fields)
                    )
                if fields.get("state") == "disconnected":
                    problems.append(f"{node.name}: {fields.get('error')}")
                diff, tolerance = fields.get("worst_diff"), fields.get("tolerance")
                if not alignment and (
                    fields.get("state") == "aligning"
                    or (
                        isinstance(diff, int | float)
                        and isinstance(tolerance, int | float)
                        and diff > tolerance
                    )
                ):
                    alignment = (
                        f"{fields.get('worst_joint') or node.name} {diff}/{tolerance}"
                        if diff is not None and tolerance is not None
                        else f"{node.name}: aligning"
                    )

            plan = self.recording
            elapsed = recorder.get("elapsed_s")
            if self._rec_started is not None and recording:
                elapsed = max(0.0, now / 1e9 - self._rec_started)
            rows = recorder.get("rows")
            task = plan.task if plan is not None else ""
            if self._episode and self._task:
                task = self._task
            elif recording or stopped:
                task = str(recorder.get("task") or task)
            saved = int(recorder.get("episodes") or 0)
            dataset = self._dataset
            if not self._episode:  # the next one: goes on counting with the saves
                dataset = next_episode_index(recorder) if self._saves else None
            steps = plan.steps if plan is not None else None
            home_options, home_moves = home_details(session.cfg, status)

            readiness = start_warning(session.cfg, status, now) or ""
            busy_reason = self._busy_reason()
            start_reason = (
                busy_reason
                or ("ESTOP: restart required" if self._estop else "")
                or (_FIRST_HOME_PHASE if self._home_prompt is not None else "")
                or ("episode already open" if self._episode else "")
                or readiness
            )
            # the planned count is a goal, not a limit: Start runs another episode
            operations = (
                Operation(
                    "start", "Start episode", not bool(start_reason), start_reason
                ),
                Operation(
                    "stop",
                    "Stop recording",
                    self._recording,
                    busy_reason or "no recording",
                ),
                Operation(
                    "finish",
                    "Stop and save",
                    self._recording
                    and self._saves
                    and (not self._busy or plan is not None),
                    (busy_reason or "no recording") if self._saves else NOT_SAVED,
                ),
                Operation(
                    "save",
                    "Save episode",
                    not self._busy and self._episode and not self._recording,
                    busy_reason or "stop an episode first",
                ),
                Operation(
                    "discard",
                    "Discard episode",
                    self._episode
                    and (
                        not self._busy
                        or (self.recording is not None and self._recording)
                    ),
                    busy_reason or "no episode",
                    "discard",
                ),
                Operation(
                    "home",
                    "Move home",
                    caps.home
                    and not self._busy
                    and not self._episode
                    and not self._estop
                    and control != "teleop",
                    (
                        "no home pose"
                        if not caps.home
                        else "stop/discard the episode first"
                        if self._episode
                        else "ESTOP: restart required"
                        if self._estop
                        else "stop teleoperating first"
                        if control == "teleop"
                        else busy_reason
                    ),
                ),
                Operation(
                    "release",
                    "Release torque",
                    caps.release and not self._busy,
                    "no actuated input or follower"
                    if not caps.release
                    else busy_reason,
                    "release",
                ),
                *self._teleop_operations(
                    session.cfg, caps, control, busy_reason, status, now
                ),
                *self._load_operation(session.cfg, control, busy_reason, status, now),
                Operation("estop", "Emergency stop"),
                Operation("quit", "Quit", confirmation="quit"),
            )
            failure_reason = self._failure_reason(failed)
            motion_refusal = latches[0] if latches else failure_reason
            if motion_refusal:
                operations = tuple(
                    replace(op, enabled=False, reason=motion_refusal)
                    if op.command
                    in ("start", "home", "teleop", "policy", "load_policy")
                    else replace(op, enabled=False, reason=failure_reason)
                    if op.command == "stop_teleop" and failure_reason
                    else op
                    for op in operations
                )
            path = Path(session.cfg.path)
            return Snapshot(
                path.parent.name if path.name == CONFIG_FILE else path.stem,
                self.mode
                + (" / mock" if session.cfg.mock else " / hardware")
                + (
                    f" / {', '.join(session.cfg.options)}"
                    if session.cfg.options
                    else ""
                ),
                self._phase,
                tuple(nodes),
                operations,
                caps,
                "; ".join(failures + ([self._warning] if self._warning else problems)),
                state=state,
                control=control_owner,
                episode=(
                    episode_number(self._index, plan.episodes, dataset)
                    if plan is not None
                    else f"saved {saved}"
                    if saved
                    else ""
                ),
                task=task,
                elapsed_s=elapsed if isinstance(elapsed, int | float) else None,
                duration_s=plan.seconds if plan is not None and recording else None,
                rows=rows if isinstance(rows, int) else None,
                step=steps_done(status, episode=session.episode_id) if steps else None,
                steps=steps or None,
                saved_episodes=saved,
                pending_saves=int(recorder.get("pending_saves") or 0),
                alignment=alignment,
                home_options=home_options,
                home_moves=home_moves,
                quality=self._quality,
                home_prompt=self._home_prompt if not self._busy else None,
                saves=self._saves,
                last_quality=self._last_quality,
            )

    @staticmethod
    def _failure_reason(nodes: list[str]) -> str:
        return f"{', '.join(nodes)} failed: restart required" if nodes else ""

    def _busy_reason(self) -> str:
        if self._closing:
            return "closing"
        return "operation in progress" if self._busy else ""

    def _teleop_operations(
        self,
        cfg: RobotConfig,
        caps: Capabilities,
        control: object,
        busy_reason: str,
        status: dict[str, dict],
        now: int,
    ) -> tuple[Operation, ...]:
        if not caps.teleop:
            return ()
        if self._recording:
            if not caps.handback:
                return (
                    Operation(
                        "teleop",
                        "TELEOP: ON",
                        False,
                        "the input already drives the episode",
                    ),
                )
            if control == "teleop":
                name, label = "policy", "DRIVER: LEADER"
            else:
                name, label = "teleop", "DRIVER: POLICY"
            reason = teleop_warning(cfg, name, status, now) or ""
        elif control == "teleop":
            name, label = "stop_teleop", "TELEOP: ON"
            reason = busy_reason or teleop_warning(cfg, name, status, now) or ""
        else:
            name, label = "teleop", "TELEOP: OFF"
            reason = (
                ("ESTOP: restart required" if self._estop else "")
                or ("stopped episode: save or discard first" if self._episode else "")
                or busy_reason
                or teleop_warning(cfg, name, status, now)
                or ""
            )
        return (Operation(name, label, not reason, reason),)

    def _load_operation(
        self,
        cfg: RobotConfig,
        control: object,
        busy_reason: str,
        status: dict[str, dict],
        now: int,
    ) -> tuple[Operation, ...]:
        """`load_policy`, typed in the command input: only with a policy controller."""
        if policy_node(cfg) is None:
            return ()
        reason = (
            ("ESTOP: restart required" if self._estop else "")
            or ("save or discard the episode first" if self._episode else "")
            or busy_reason
            or ("stop teleoperating first" if control == "teleop" else "")
            or load_warning(cfg, status, now)
            or ""
        )
        return (Operation("load_policy", "Load another policy", not reason, reason),)

    def _explicit_teleop_reason(self, session: Session, name: str) -> str:
        status = session.status()
        if name != "stop_teleop" and (
            warning := latched_follower_warning(session.cfg, status)
        ):
            return warning
        if failure_reason := self._failure_reason(session.failed_nodes()):
            return failure_reason
        if self._estop:
            return "ESTOP: restart required"
        if self._episode and not self._recording and name == "teleop":
            return "stopped episode: save or discard first"
        if self._recording and name == "stop_teleop":
            return "during an episode: Stop"
        busy = self._busy_reason()
        if busy and (self._closing or not self._recording):
            return busy
        return teleop_warning(session.cfg, name, status, time.monotonic_ns()) or ""

    def submit(self, command: str) -> None:
        name = command.split(" ", 1)[0]
        if name == "estop":
            self.emergency()
            return
        with self._lock:
            if name == "stop" and self._busy and self._recording:
                self._finish_recording.set()
                return
            if name == "discard" and self.recording is not None and self._recording:
                self._discard_requested = True
                self._finish_recording.set()
                return
            if name == "finish":
                verdict = command.partition(" ")[2]
                try:
                    parse_save(verdict)
                except ValueError as exc:  # before it ends the episode
                    self._log(str(exc), "warn")
                    return
                if self.recording is not None and self._recording and self._saves:
                    self._finish_save = f"save {verdict}".rstrip()
                    self._finish_recording.set()
                    return
            snapshot = self._snapshot()
            operation = next(
                (o for o in snapshot.operations if o.command == name), None
            )
            pending_home = snapshot.home_prompt is not None and not self._closing
            if name == "skip_first_home":
                if not pending_home:
                    return
            elif operation is None:
                if self.session is None or name not in (
                    "teleop",
                    "stop_teleop",
                    "policy",
                ):
                    self._log(f"unknown command: {name}", "warn")
                    return
                reason = self._explicit_teleop_reason(self.session, name)
                if reason:
                    self._log(reason, "warn")
                    return
            elif not operation.enabled or name == "quit":
                if name != "home" or not pending_home:
                    self._log(operation.reason, "warn")
                    if name == "start":
                        self._signal("warning")
                    return
                self._log(
                    f"first move home skipped: {operation.reason}. "
                    "Press h to move home when ready.",
                    "warn",
                )
                command = "skip_first_home"
            if self._estop and name in ("teleop", "policy"):
                self._log("ESTOP: restart required", "warn")
                return
            if name in ("teleop", "policy") and self._busy and self._recording:
                self._handovers.put(name)  # the recording loop sends it
                return
            if (
                name == "start"
                and self.recording is None
                and not command.partition(" ")[2].strip()
            ):
                self._log("start <task>: task is required", "warn")
                return
            self._busy = True
            if pending_home and name in ("home", "skip_first_home"):
                self._home_prompt = None
            if command != "skip_first_home":
                # A pending ESTOP cancels the previous operation, not this new one.
                self._cancel = threading.Event()
            self._queue.put((command, self._cancel))

    def _prepare(self, session: Session, *, skip_home: bool = False) -> None:
        first, self._first_prepare = self._first_prepare, False
        if failure_reason := self._failure_reason(session.failed_nodes()):
            self._phase = failure_reason
            return
        plan = self.recording
        if plan is not None:
            if self._estop:
                self._phase = "ESTOP: restart required"
                return
            if warning := latched_follower_warning(session.cfg, session.status()):
                self._phase = warning
                return
            if plan.home and first:
                self._home_prompt = plan.home if isinstance(plan.home, str) else ""
                self._phase = _FIRST_HOME_PHASE
                return
            if plan.home and not skip_home:
                self._phase = "moving home"
                if isinstance(plan.home, str):
                    session.home(pose=plan.home)
                else:
                    session.home()
        self._phase = "waiting for readiness"
        self._wait_ready(session, 120)
        self._phase = self._ready_phase(session)

    def _wait_ready(self, session: Session, timeout: float) -> None:
        """Wait until an episode may start, but not for a policy server that went away.

        Only Start needs the server, and it is refused with the server's address until
        the run has connected again; waiting here would lock Home and Teleop too."""

        def check(_: str = "") -> None:
            status = session.status()
            for name in session.cfg.controllers:
                fields = status.get(name, {}).get("fields", {})
                if fields.get("state") == "disconnected":
                    raise _ServerAway

        with contextlib.suppress(_ServerAway):
            check()
            session.wait_ready(timeout, on_wait=check)  # it can also go meanwhile

    def _ready_phase(self, session: Session) -> str:
        plan = self.recording
        if plan is None:
            return "ready"
        dataset = dataset_index(session) if self._saves else None
        return f"ready: {episode_number(self._index, plan.episodes, dataset)}"

    def _advance(self, session: Session) -> None:
        plan = self.recording
        assert plan is not None
        self._index += 1
        if self._index == plan.episodes:
            # The app asks once whether to quit. Start can still run another episode.
            self._phase = "complete"
        elif self._index < plan.episodes:
            self._prepare(session)
        else:  # past the plan: the operator moves the robot (Home, Teleop)
            self._phase = self._ready_phase(session)

    def _stopped_phase(self) -> str:
        plan = self.recording
        if plan is None:
            return "stopped: save or discard"
        number = episode_number(self._index, plan.episodes, self._dataset)
        return f"stopped: save or discard ({number})"

    def _show_stopped(self, result: EpisodeResult) -> None:
        self._quality = tuple(result.warnings)
        self._log(describe_stopped(result))
        for warning in self._quality:
            self._log(f"quality: {warning}", "warn")

    def _saved_quality(self, result: EpisodeResult) -> None:
        """Keep a saved episode's quality warnings on the screen until the next save:
        an automatic save does not stop for the operator to read them."""
        with self._lock:
            self._quality_streak = self._quality_streak + 1 if result.warnings else 0
            self._last_quality = ""
            if result.warnings:
                n = self._quality_streak
                which = "last episode" if n == 1 else f"last {n} episodes"
                self._last_quality = f"{which}: {'; '.join(result.warnings)}"

    def _execute(self, session: Session, command: str) -> None:
        name, _, task = command.partition(" ")
        self._warning = ""
        self._lost = False
        self._phase = name
        if name == "start":
            self._quality = ()
            plan = self.recording
            if plan is None:
                # e.g. the last episode is still being saved
                self._wait_ready(session, 10)
                session.start(task)
                self._signal("start")
                self._task = task
                self._episode = self._recording = True
                self._phase = "recording"
            else:
                self._finish_recording.clear()
                self._discard_requested = False
                self._finish_save = None
                self._wait_ready(session, 120)
                dataset = dataset_index(session) if self._saves else None
                typed = task.strip()  # for this episode only
                task = typed or plan.task
                session.start(task)
                self._signal("start")
                if typed and not self._saves:
                    self._log(f"{NOT_SAVED}; {typed!r} goes to the policy only", "warn")
                began = time.monotonic()
                with self._lock:
                    self._task, self._dataset = task, dataset
                    self._episode = self._recording = True
                    self._rec_started = began
                running = True
                try:
                    end, done = began + plan.seconds, 0
                    asked = None  # what a hook asked to stop for
                    while (
                        time.monotonic() < end and not self._finish_recording.is_set()
                    ):
                        status = session._check_running()
                        self._hand_over(session)
                        if plan.steps:
                            done = steps_done(status, episode=session.episode_id)
                        self._phase = progress(
                            self._index,
                            plan.episodes,
                            time.monotonic() - began,
                            plan.seconds,
                            done,
                            plan.steps,
                            dataset,
                        )
                        if plan.steps and done >= plan.steps:
                            break
                        if (asked := session.stop_request) is not None:
                            break
                        self._finish_recording.wait(
                            min(0.1, max(0.0, end - time.monotonic()))
                        )
                    if (
                        plan.steps
                        and done < plan.steps
                        and asked is None
                        and not self._finish_recording.is_set()
                    ):
                        self._log(f"ended by time at {done}/{plan.steps} steps", "warn")
                    with self._lock:
                        self._phase = "stopping"
                        self._recording = False
                        self._rec_started = None
                        discarded = self._discard_requested
                        finish = None if discarded else self._finish_save
                        if discarded:
                            # A handover queued for this episode must end with it.
                            self._handovers = queue.Queue()
                    result = session.stop()
                    session._check_alive()  # the stop reply can arrive after a node exits
                    running = False
                    if not discarded:
                        self._signal_end(result)
                    if finish is not None:  # saved below, as from a stopped episode
                        self._show_stopped(result)
                    elif plan.confirm and not discarded:
                        self._show_stopped(result)
                        self._phase = self._stopped_phase()
                        return
                    elif plan.save and not discarded:
                        self._phase = "saving"
                        result = session.save()
                        self._saved_quality(result)
                        if result.pending:
                            self._phase = "queued for save"
                    else:
                        self._phase = "discarding"
                        session.discard()
                    if finish is None:
                        self._log(describe(result))
                except BaseException as exc:
                    with self._lock:
                        self._episode = self._recording = False
                        self._rec_started = None
                    if not isinstance(exc, Cancelled):
                        self._lost = True
                        self._signal("failure")  # now: the discard can take a while
                    if session.alive:
                        # not a run that had ended, or that the operator is repeating
                        counts = running and plan.save and not self._discard_requested
                        cause = aborted_by(exc, self._estop) if counts else None
                        with session._cancellable(None):
                            session.discard(
                                aborted=cause
                            ) if cause else session.discard()
                    raise
                # a save that fails, or asks for a field, keeps the episode
                if finish is not None:
                    self._execute(session, finish)
                    return
                self._episode = False
                if discarded:
                    self._prepare(session)
                else:
                    self._advance(session)
        elif name == "home":
            if pose := task.strip():
                session.home(pose=pose)
            else:
                session.home()
            # Done once the pose is reached. The leader-follower alignment matters only
            # for what drives the followers next, and Start and Teleop check it (their
            # disabled reasons show the joint); waiting here made a leader that stopped
            # short look like a failed home.
            self._phase = self._ready_phase(session)
        elif name == "skip_first_home":
            self._prepare(session, skip_home=True)
        elif name == "stop":
            try:
                result = session.stop()
            except SessionError as exc:
                if exc.report.get("dropped"):  # nothing left to save or discard
                    self._episode = self._recording = False
                raise
            self._recording = False
            self._show_stopped(result)
            self._phase = self._stopped_phase()
            if failed := session.failed_nodes():
                self._log(
                    f"{', '.join(failed)} failed: the episode was stopped; "
                    "save or discard it, then restart",
                    "error",
                )
                self._signal("failure")
            else:
                self._signal_end(result)
        elif name == "finish":  # without a plan, whose episode ends in `start` above
            self._execute(session, "stop")
            if not session.failed_nodes():  # else the operator decides, as after `stop`
                self._execute(session, f"save {task}".rstrip())
        elif name == "save":  # `save failure cause=slip`: with the verdict and fields
            label, given = parse_save(task)
            choices = session.cfg.field_choices
            open_ = next((field for field in choices if field not in given), None)
            if open_ is not None:  # the answer is this save again, with the field
                self._question = FieldQuestion(command, open_, tuple(choices[open_]))
                self._phase = self._stopped_phase()
                return
            fields = as_chosen(given, choices)
            extra: dict[str, Any] = {"fields": fields} if fields else {}
            try:
                result = session.save(label=label, **extra)
            except SessionError as exc:
                if exc.report.get("dropped"):
                    self._episode = False
                    self._quality = ()
                raise
            self._episode = False
            self._quality = ()
            self._saved_quality(result)
            self._log(describe(result))
            if self.recording is not None:
                self._advance(session)
            else:
                self._phase = "queued for save" if result.pending else "saved"
        elif name == "discard":
            session.discard()
            self._quality = ()
            self._episode = self._recording = False
            self._phase = "discarded"
            if self.recording is not None:
                self._prepare(session)
        elif name == "release":
            session.release(confirm=True)
            self._phase = "release sent; check node status"
        elif name == "teleop":
            session.teleop()
            mode = teleop_mode(session.cfg.controllers)
            self._phase = (
                "teleoperating: the followers follow the input (nothing recorded)"
                if mode is not None and not mode.handback
                else "teleoperating: joints follow once the leader reaches them"
            )
        elif name == "policy":
            session.policy()
            self._phase = "recording: the policy drives"
        elif name == "stop_teleop":
            session.stop_teleop()
            self._phase = "ready"
        elif name == "load_policy":  # refused: the present policy stays, Start works
            change = parse_words(task)
            self._phase = "loading the policy"
            session.load_policy(change.get("kwargs"), factory=change.get("factory"))
            self._phase = self._ready_phase(session)
            node = policy_node(session.cfg) or ""
            self._log(loaded(session.status().get(node, {}).get("fields", {})))

    def _hand_over(self, session: Session) -> None:
        """Send the teleop / policy asked for during the episode (refusals are logged;
        the episode goes on)."""
        while True:
            try:
                name = self._handovers.get_nowait()
            except queue.Empty:
                return
            try:
                session.teleop() if name == "teleop" else session.policy()
                self._log(
                    "intervention: the leader drives (joints follow once reached)"
                    if name == "teleop"
                    else "handed back to the policy"
                )
            except Exception as exc:  # noqa: BLE001 - refused: keep recording
                self._log(str(exc), "warn")

    def _work(self) -> None:
        monitor: threading.Thread | None = None
        outcome = "done"

        def opened(session: Session) -> None:
            nonlocal monitor
            self.session = session
            plan, asked = self.recording, session.cfg.field_choices
            if asked and plan is not None and plan.save and not plan.confirm:
                self._log(NOT_ASKED.format(", ".join(asked)), "warn")
            session.listen(self._report)
            self._ready.set()
            monitor = threading.Thread(target=self._monitor, name="operator-monitor")
            monitor.start()

        try:
            with _ui_launch(self._cancel, opened):
                session = self.launch()
            # Fake / alternative factories may not invoke Session.launch.
            if self.session is None:
                opened(session)
            with session._cancellable(self._cancel):
                try:
                    self._prepare(session)
                except Exception as exc:  # noqa: BLE001 - report failures while preserving lifecycle cleanup
                    if isinstance(exc, _NodeFailed):
                        self._phase = exc.reason
                    self._warning = str(exc)
                    self._log(str(exc), "warn")
                    self._signal_error(exc, "")
            self._busy = False
            while not self._closing:
                try:
                    command, cancelled = self._queue.get(timeout=0.1)
                except queue.Empty:
                    continue
                if self._closing:
                    break
                try:
                    with session._cancellable(cancelled):
                        self._execute(session, command)
                except Cancelled as exc:
                    self._phase = "cancelled"
                    self._log(str(exc), "warn")
                except Exception as exc:  # noqa: BLE001 - report failures while preserving lifecycle cleanup
                    if isinstance(exc, _NodeFailed):
                        self._phase = (
                            self._failure_reason(session.failed_nodes()) or exc.reason
                        )
                    elif (
                        self.recording is not None
                        # `start` leaves an episode only when the save of `finish` failed
                        and command.partition(" ")[0] in ("save", "start")
                        and self._episode
                    ):
                        self._phase = "save failed; retry or discard"
                    else:
                        self._phase = "operation refused; retry when ready"
                    self._signal_error(exc, command.partition(" ")[0])
                    if isinstance(exc, SessionError) and is_save_failure(exc.report):
                        # Session.poll already sent this failure to the log listener.
                        self._warning = save_failure_message(exc.report)
                    else:
                        self._warning = str(exc)
                        self._log(
                            self._warning,
                            "error" if isinstance(exc, _NodeFailed) else "warn",
                        )
                finally:
                    self._busy = False
                    # last: the answer is the next operation
                    question, self._question = self._question, None
                    if question is not None:
                        self._publish(question)
        except Exception as exc:  # noqa: BLE001 - report failures while preserving lifecycle cleanup
            if not (self._closing and isinstance(exc, Cancelled)):
                self.failure = str(exc)
                outcome = "failed"
                self._log(self.failure, "error")
        finally:
            self._stop.set()
            self._ready.set()
            if monitor is not None:
                monitor.join()
            # Finish any pending FIFO write before close discards or sends quit.
            self._emergencies.join()
            try:
                if self.session is not None:
                    self.session.close(release=self._release)
            except Exception as exc:  # noqa: BLE001 - surface cleanup failure without losing the final notification
                self.failure = str(exc)
                outcome = "failed"
                self._log(self.failure, "error")
            finally:
                self._emergencies.put(None)
                self._threads[1].join()
                if self._reselected and outcome == "done":
                    outcome = "reselect"
                self._publish(Closed(outcome))

    @staticmethod
    def _alarm(snapshot: Snapshot) -> str:
        """The state when it is an ESTOP or a FAULT. RELEASED followers latch too, but
        the operator asked for that."""
        if snapshot.state == "estop" or any(
            n.role == "follower" and n.fields.get("mode") == "FAULT"
            for n in snapshot.nodes
        ):
            return snapshot.state
        return ""

    def _drive_ended(self, session: Session) -> str:
        """What stopped the policy or a controller during an episode without a plan, whose
        loop ends the episode itself; "" while it drives, and when the operator released
        the torque."""
        if self.recording is not None or not self._recording:
            return ""
        try:
            session._check_running()
        except EpisodeFailed as exc:
            return "" if exc.ended == "interrupt" else exc.ended or "policy"
        except SessionError:  # a failed node: its episode is stopped, which signals it
            pass
        return ""

    def _monitor(self) -> None:
        stop_requested = False
        alarm = ""
        while not self._stop.is_set():
            try:
                session = self.session
                assert session is not None
                session.poll()
                with self._lock:
                    if self.recording is None and self._recording:
                        if (
                            not stop_requested
                            and not self._busy
                            and not self._closing
                            and (session.failed_nodes() or session._stop_request())
                        ):
                            self.submit("stop")
                            stop_requested = True
                    else:
                        stop_requested = False
                snapshot = self._snapshot()
                if self._estop_ns and not self._estop_confirmed:
                    robots = [n for n in snapshot.nodes if n.role == "follower"]
                    expected = set(session.cfg.followers)
                    if (
                        expected
                        and expected <= {n.name for n in robots}
                        and all(
                            n.fields.get("mode") == "ESTOP" and n.t_ns > self._estop_ns
                            for n in robots
                        )
                    ):
                        self._estop_confirmed = True
                        self._log("ESTOP confirmed by all followers", "error")
                self._publish(snapshot)
                previous = alarm
                alarm = self._alarm(snapshot) or self._drive_ended(session)
                if alarm and alarm != previous:
                    self._signal("failure")
                try:
                    with session.log_path.open("rb") as stream:
                        stream.seek(self._log_offset)
                        data = stream.read(65536)
                    # Leave partial lines for the next read.
                    end = data.rfind(b"\n") + 1
                    self._log_offset += end
                    for line in data[:end].decode(errors="replace").splitlines():
                        self._log(line)
                except OSError:
                    pass
                if not session.alive:
                    self.request_close("hold")
            except Exception as exc:  # noqa: BLE001 - report failures while preserving lifecycle cleanup
                self._log(str(exc), "error")
            self._stop.wait(0.1)

    def emergency(self) -> None:
        self._estop = True
        self._estop_ns = 0
        self._estop_confirmed = False
        self._emergencies.put(("estop", self._cancel))
        self._log("ESTOP requested; awaiting send and follower confirmation", "error")

    def _emergency_loop(self) -> None:
        while (pending := self._emergencies.get()) is not None:
            request, cancelled = pending
            self._ready.wait()
            try:
                # Bypass the operation queue and follower status confirmation.
                if request == "estop" and self.session is not None:
                    sent_ns = time.monotonic_ns()
                    self.session.client.send("estop", attempts=1)
                    self._estop_ns = sent_ns
                    self._log(ESTOP_SENT, "error")
            except Exception as exc:  # noqa: BLE001 - report failures while preserving lifecycle cleanup
                self._log(f"ESTOP SEND FAILED: {exc}", "error")
            finally:
                # Cancelling an operation may discard its episode.
                cancelled.set()
                self._emergencies.task_done()
        self._emergencies.task_done()

    def request_close(self, choice: str) -> None:
        with self._lock:
            if self._closing:
                return
            self._release = choice == "release"
            self._reselected = choice == "reselect"
            self._closing = True
            if self._estop:
                self._emergencies.put(("cancel", self._cancel))
            else:
                self._cancel.set()

    def shutdown(self) -> None:
        self.request_close("hold")
        for thread in self._threads:
            thread.join()
