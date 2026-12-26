"""Thread ownership, cancellation, and saves tested with fake Session / MockBus."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml
from conftest import make_fake_session, mock_project
from test_control_laws import GRAVITY, FlatGravity, device
from test_homing import home_tree

from roboloom.config import load_config, parse_config
from roboloom.control.laws import GravityComp
from roboloom.control.tuning import TuningSave, TuningSession
from roboloom.errors import Cancelled
from roboloom.recording.episodes import check_label
from roboloom.runtime.session import EpisodeResult, Session, SessionError
from roboloom.ui.backend import RecordingPlan, SessionBackend
from roboloom.ui.client import SessionClient
from roboloom.ui.models import (
    NOT_SAVED,
    Closed,
    HomeOption,
    LogEvent,
    Notice,
    Signal,
    Snapshot,
)
from roboloom.ui.record import record
from roboloom.ui.tuning_backend import TuningBackend


class Notices:
    def __init__(self) -> None:
        self.items: list[Notice] = []
        self.condition = threading.Condition()

    def __call__(self, notice: Notice) -> None:
        with self.condition:
            self.items.append(notice)
            self.condition.notify_all()

    def wait(
        self, predicate: Callable[[Notice], bool], timeout: float = 5, *, since: int = 0
    ) -> Notice:
        end = time.monotonic() + timeout
        with self.condition:
            while True:
                found = next(
                    (item for item in reversed(self.items[since:]) if predicate(item)),
                    None,
                )
                if found is not None:
                    return found
                remaining = end - time.monotonic()
                assert remaining > 0, self.items[-4:]
                self.condition.wait(remaining)

    def wait_phase(self, phase: str, *enabled: str, since: int = 0) -> Snapshot:
        snapshot = self.wait(
            lambda n: (
                isinstance(n, Snapshot)
                and n.phase == phase
                and set(enabled) <= {o.command for o in n.operations if o.enabled}
            ),
            since=since,
        )
        assert isinstance(snapshot, Snapshot)
        return snapshot


class FakeClient(SessionClient):
    def __init__(self) -> None:
        self.sent: list[str] = []
        self.fail = False
        self.confirm = True
        self.stop_ns = 0

    def send(self, line: str, attempts: int = 30) -> None:
        if self.fail:
            raise OSError("disconnected")
        self.sent.append(line)
        self.stop_ns = time.monotonic_ns()

    def new_reports(self) -> list[dict]:
        raise AssertionError("UI must use Session.poll")


class FakeSession(Session):
    def __init__(self, tmp_path: Path, *, home: bool = False):
        self.cfg = (
            parse_config(home_tree(tmp_path))
            if home
            else load_config("examples/mock/config.yaml")
        )
        self.cfg.mode = "mock"
        self.client = FakeClient()
        self._cancel_local = threading.local()
        self._lock = threading.RLock()
        self._failed_log = None
        self.log_path = tmp_path / "dora.log"
        self.log_path.write_text("dora is alive\n")
        self._alive = True
        self.refuse = False
        self.closed: list[bool | None] = []
        self._episode_id = None
        self.started: list[str] = []
        self.stopped = 0
        self.stop_warnings: list[str] = []
        self.queued = False  # background saving: `save` returns before the write
        self.homed = 0
        self.home_poses: list[str | None] = []
        self.discarded = 0
        self.aborted: list[dict | None] = []
        self.saved = 0
        self.save_gate = threading.Event()
        self.save_gate.set()
        self.home_gate = threading.Event()
        self.home_gate.set()
        self.polls = 0

    @property
    def alive(self) -> bool:
        return self._alive

    def status(self) -> dict:
        now = time.monotonic_ns()
        status: dict = {}
        for role, owners in [
            ("follower", self.cfg.followers),
            ("input", self.cfg.inputs),
            ("controller", self.cfg.controllers),
        ]:
            for name in owners:
                fields: dict = {
                    "state": "following",
                    "home_state": "moving"
                    if not self.home_gate.is_set()
                    else "reached",
                }
                if role == "follower":
                    fields["mode"] = (
                        "ESTOP" if self.client.sent and self.client.confirm else "HOLD"
                    )
                status[name] = {"role": role, "fields": fields, "t_ns": now}
        return status

    def listen(self, listener: Callable[[dict], None]) -> None:
        self.listener = listener

    def poll(self) -> None:
        self.polls += 1
        self.listener({"note": "polled"})

    def wait_ready(
        self, timeout: float = 30, *, on_wait: Callable[[str], None] | None = None
    ) -> None:
        self._check_cancelled()

    def start(self, task: str) -> None:
        if self.refuse:
            self.refuse = False
            raise SessionError("leader is still moving home; retry")
        self.started.append(task)
        self._episode_id = len(self.started)

    def home(self, timeout: float | None = None, *, pose: str | None = None) -> None:
        while not self.home_gate.wait(0.01):
            self._check_cancelled()
        self.homed += 1
        self.home_poses.append(pose)

    def stop(self) -> EpisodeResult:
        self._check_cancelled()
        self.stopped += 1
        return EpisodeResult(self.started[-1], False, 10, warnings=self.stop_warnings)

    def save(
        self,
        timeout: float = 300,
        *,
        label: str | None = None,
        note: str | None = None,
        fields: dict | None = None,
    ) -> EpisodeResult:
        label = check_label(label)  # as Session.save: before anything is sent
        while not self.save_gate.wait(0.01):
            self._check_cancelled()
        self.saved += 1
        return EpisodeResult(
            self.started[-1],
            not self.queued,
            10,
            None if self.queued else self.saved - 1,
            warnings=self.stop_warnings,
            label=label,
            pending=self.queued,
        )

    def discard(self, *, aborted: dict | None = None) -> None:
        self._check_cancelled()
        self.discarded += 1
        self.aborted.append(aborted)

    def release(self, *, confirm: bool = False) -> None:
        assert confirm

    def close(self, timeout: float = 15, *, release: bool | None = None) -> None:
        self.closed.append(release)
        self._alive = False


def ready(notice: Notice) -> bool:
    return isinstance(notice, Snapshot) and any(
        o.command == "start" and o.enabled for o in notice.operations
    )


def test_snapshot_tracks_live_recorder_and_follower_state(tmp_path, monkeypatch):
    session = FakeSession(tmp_path)
    backend = SessionBackend(lambda: session)
    assert backend._snapshot().state == "launching"
    backend.session = session
    backend._busy = False
    report = session.status
    recorder = {}
    follower = {"armed": False}

    def status():
        live = report()
        live["recorder"] = {
            "role": "recorder",
            "fields": recorder.copy(),
            "t_ns": time.monotonic_ns(),
        }
        live["follower"]["fields"].update(follower)
        return live

    monkeypatch.setattr(session, "status", status)
    assert backend._snapshot().state == "hold"
    follower["armed"] = True
    snapshot = backend._snapshot()
    assert (snapshot.state, snapshot.control) == ("teleop", "leader")

    recorder.update(state="recording", elapsed_s=2.5, rows=25, task="move")
    snapshot = backend._snapshot()
    assert (snapshot.state, snapshot.control) == ("recording", "leader")
    assert (snapshot.elapsed_s, snapshot.rows, snapshot.task) == (2.5, 25, "move")
    assert snapshot.duration_s is None
    assert snapshot.warning == ""

    follower.update(armed=False, home_state="settling")
    assert backend._snapshot().state == "homing"
    follower.update(mode="FAULT", reason="joint limit")
    snapshot = backend._snapshot()
    assert snapshot.state == "fault"
    assert snapshot.warning == "follower latched FAULT (joint limit): restart required"
    follower.update(mode="ESTOP", reason="emergency stop")
    assert backend._snapshot().state == "estop"
    follower.update(mode="HOLD", home_state="reached")

    recorder.update(state="stopped", elapsed_s=None, rows=30)
    snapshot = backend._snapshot()
    assert (snapshot.state, snapshot.control, snapshot.task) == ("stopped", "", "move")
    assert (snapshot.elapsed_s, snapshot.rows) == (None, 30)
    recorder.update(state="idle", episodes=2, pending_saves=1)
    snapshot = backend._snapshot()
    assert (snapshot.state, snapshot.task, snapshot.episode) == ("hold", "", "saved 2")
    assert (snapshot.saved_episodes, snapshot.pending_saves) == (2, 1)


@pytest.mark.parametrize("mode", ["FAULT", "ESTOP", "RELEASED"])
def test_node_latch_disables_motion_without_ui_estop(tmp_path, monkeypatch, mode):
    session = FakeSession(tmp_path, home=True)
    report = session.status

    def status():
        live = report()
        live["follower"]["fields"].update(mode=mode, reason="joint limit")
        live["controller"]["fields"]["state"] = "follower_fault"
        return live

    monkeypatch.setattr(session, "status", status)
    backend = SessionBackend(lambda: session)
    backend.session = session
    backend._busy = False
    snapshot = backend._snapshot()
    assert snapshot.state == ("estop" if mode == "ESTOP" else "fault")
    expected = f"follower latched {mode} (joint limit): restart required"
    assert snapshot.warning == expected
    operations = {op.command: op for op in snapshot.operations}
    for name in ("home", "start", "teleop"):
        assert not operations[name].enabled and operations[name].reason == expected
    assert operations["estop"].enabled and operations["quit"].enabled


@pytest.mark.parametrize(
    ("home", "decision", "first_pose", "later_pose"),
    [
        (True, "skip_first_home", [], [None]),
        ("ready", "home ready", ["ready"], ["ready", "ready"]),
    ],
)
def test_first_home_requires_a_decision_but_later_home_does_not(
    tmp_path, home, decision, first_pose, later_pose
):
    session = FakeSession(tmp_path, home=True)
    backend = SessionBackend(
        lambda: session,
        mode="record",
        recording=RecordingPlan("task", 0.01, 2, home=home),
    )
    notices = Notices()
    backend.start(notices)
    try:
        pending = notices.wait_phase("confirm the first move home", "home")
        assert pending.home_prompt == ("ready" if home == "ready" else "")
        assert not ready(pending)
        assert session.home_poses == []
        backend.submit("start")
        assert not session.started

        backend.submit(decision)
        assert notices.wait_phase("ready: episode 1/2", "start").home_prompt is None
        assert session.home_poses == first_pose

        backend.submit("start")
        assert notices.wait_phase("ready: episode 2/2", "start").home_prompt is None
        assert session.home_poses == later_pose
    finally:
        backend.shutdown()


def test_first_home_warns_when_the_selected_move_becomes_disabled(
    tmp_path, monkeypatch
):
    session = FakeSession(tmp_path, home=True)
    report = session.status
    armed = threading.Event()

    def status():
        live = report()
        live["follower"]["fields"]["armed"] = armed.is_set()
        return live

    monkeypatch.setattr(session, "status", status)
    backend = SessionBackend(
        lambda: session,
        mode="record",
        recording=RecordingPlan("task", 1, home="ready"),
    )
    notices = Notices()
    backend.start(notices)
    try:
        assert notices.wait_phase(
            "confirm the first move home", "home"
        ).home_prompt == ("ready")
        armed.set()
        backend.submit("home ready")
        assert notices.wait_phase("ready: episode 1/1", "start").home_prompt is None
        assert session.home_poses == []
        assert (
            LogEvent(
                "first move home skipped: stop teleoperating first. "
                "Press h to move home when ready.",
                "warn",
            )
            in notices.items
        )
    finally:
        backend.shutdown()


def test_home_options_use_live_estimates_and_describe_moving_devices(
    tmp_path, monkeypatch
):
    session = FakeSession(tmp_path, home=True)
    follower = session.cfg.followers["follower"]
    controller = session.cfg.controllers["controller"]
    spec = controller.homes["follower"]
    spec.poses["alternate"] = spec.pose
    spec.invalid["bad"] = "joint limit"
    # Include two follower reports with different estimates for the same pose.
    session.cfg.followers["second"] = follower
    controller.homes["second"] = spec
    monkeypatch.setattr(type(controller.source), "actuated", True)
    report = session.status

    def status():
        live = report()
        live["follower"]["fields"]["home_estimates"] = {
            "ready": {
                "worst_joint": "head_yaw",
                "dist": 10.0,
                "eta_s": 0.2,
                "over_timeout": True,
            }
        }
        live["second"]["fields"]["home_estimates"] = {
            "ready": {
                "worst_joint": "torso_yaw",
                "dist": 70.0,
                "eta_s": 0.6,
                "over_timeout": False,
            }
        }
        return live

    monkeypatch.setattr(session, "status", status)
    backend = SessionBackend(lambda: session)
    backend.session = session
    snapshot = backend._snapshot()
    assert snapshot.home_options == (
        HomeOption(
            "ready",
            default=True,
            worst_joint="torso_yaw",
            dist=70,
            eta_s=0.6,
            over_timeout=True,
        ),
        HomeOption("alternate"),
        HomeOption("bad", valid=False, reason="follower: joint limit"),
    )
    assert snapshot.home_moves == "follower (17 joints) + second (17 joints) + leader"


def test_start_refusal_does_not_disable_retry_and_close_once(tmp_path):
    session = FakeSession(tmp_path)
    backend = SessionBackend(lambda: session)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        session.refuse = True
        backend.submit("start first")
        notices.wait(lambda n: isinstance(n, LogEvent) and "retry" in n.text)
        notices.wait(
            lambda n: (
                isinstance(n, Snapshot)
                and n.phase == "operation refused; retry when ready"
                and ready(n)
            )
        )
        backend.submit("start second")
        notices.wait(lambda n: isinstance(n, Snapshot) and n.phase == "recording")
        assert session.started == ["second"]
        backend.request_close("release")
    finally:
        backend.shutdown()
        backend.shutdown()
    assert session.closed == [True]


def test_a_typed_verdict_is_saved_with_the_episode(tmp_path):
    session = FakeSession(tmp_path)
    session.stop_warnings = ["too few frames"]
    backend = SessionBackend(lambda: session)
    notices = Notices()
    backend.start(notices)

    try:
        notices.wait(ready)
        backend.submit("start task")
        notices.wait(lambda n: isinstance(n, Snapshot) and n.phase == "recording")
        backend.submit("stop")
        stopped = notices.wait_phase("stopped: save or discard", "save", "discard")
        assert stopped.quality == ("too few frames",)
        assert LogEvent("stopped 'task' (10 rows)") in notices.items
        assert LogEvent("discarded 'task' (10 rows)") not in notices.items
        assert LogEvent("quality: too few frames", "warn") in notices.items
        backend.submit("save succes")  # mistyped: refused, the episode stays stopped
        notices.wait(lambda n: isinstance(n, LogEvent) and "label must be" in n.text)
        assert session.saved == 0
        notices.wait(
            lambda n: (
                isinstance(n, Snapshot)
                and any(o.command == "save" and o.enabled for o in n.operations)
            )
        )
        backend.submit("save failure")
        notices.wait(
            lambda n: (
                isinstance(n, LogEvent)
                and "saved dataset episode 0" in n.text
                and "labelled failure" in n.text
            )
        )
        assert session.saved == 1
        assert notices.wait_phase("saved", "start").quality == ()
    finally:
        backend.shutdown()


def test_manual_recording_stops_once_after_a_node_failure(tmp_path):
    session = FakeSession(tmp_path, home=True)
    backend = SessionBackend(lambda: session)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        backend.submit("start task")
        notices.wait_phase("recording", "stop")
        with session.log_path.open("a") as log:
            log.write("node exited with error: ExitCode(1) node_id=leader\n")
        stopped = notices.wait_phase("stopped: save or discard", "save", "discard")
        assert stopped.state == "stopped"
        reason = "leader failed: restart required"
        assert reason in stopped.warning
        ops = {o.command: o for o in stopped.operations}
        for name in ("start", "home", "teleop"):
            assert not ops[name].enabled and ops[name].reason == reason
        assert (
            LogEvent(
                "leader failed: the episode was stopped; save or discard it, then restart",
                "error",
            )
            in notices.items
        )
        for command in ("start redo", "home default", "teleop", "policy"):
            since = len(notices.items)
            backend.submit(command)
            notices.wait(lambda n: n == LogEvent(reason, "warn"), since=since)
        backend.submit("discard")
        notices.wait_phase("discarded")
        assert session.stopped == 1 and session.discarded == 1
    finally:
        backend.shutdown()


def test_plan_discards_and_names_the_node_failure(tmp_path):
    session = FakeSession(tmp_path)
    backend = SessionBackend(lambda: session, recording=RecordingPlan("task", 30))
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        backend.submit("start")
        notices.wait(lambda n: isinstance(n, Snapshot) and n.state == "recording")
        failure = "node exited with error: ExitCode(1) node_id=leader"
        diagnosis = "RunawayError: joint exceeded its limit"
        with session.log_path.open("a") as log:
            log.write(f"{failure}\n{diagnosis}\n")
        reason = "leader failed: restart required"
        failed = notices.wait_phase(reason)
        assert reason in failed.warning
        assert not any(
            o.enabled for o in failed.operations if o.command in ("save", "discard")
        )
        notices.wait(
            lambda n: (
                n
                == LogEvent(
                    f"{reason}; log {session.log_path}:\n  {failure}\n  {diagnosis}",
                    "error",
                )
            )
        )
        assert session.discarded == 1 and session.stopped == session.saved == 0
    finally:
        backend.shutdown()


def test_stop_dropped_clears_the_episode_and_recording_state(tmp_path):
    session = FakeSession(tmp_path)

    def stop() -> EpisodeResult:
        raise SessionError(
            "stop: could not write spool images",
            {
                "command": "stop",
                "error": "could not write spool images",
                "dropped": True,
            },
        )

    session.stop = stop  # type: ignore[method-assign]
    backend = SessionBackend(lambda: session)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        backend.submit("start task")
        notices.wait(lambda n: isinstance(n, Snapshot) and n.phase == "recording")
        backend.submit("stop")
        notices.wait(
            lambda n: (
                isinstance(n, LogEvent) and "could not write spool images" in n.text
            )
        )
        # the episode is gone: Start is available again, Save/Discard/Stop are not
        snapshot = notices.wait(
            lambda n: (
                isinstance(n, Snapshot)
                and n.phase == "operation refused; retry when ready"
                and any(o.command == "start" and o.enabled for o in n.operations)
            )
        )
        assert isinstance(snapshot, Snapshot)
        assert not any(
            o.enabled
            for o in snapshot.operations
            if o.command in ("stop", "save", "discard")
        )
    finally:
        backend.shutdown()


def test_home_ends_at_the_pose_and_leaves_alignment_to_start(tmp_path, monkeypatch):
    session = FakeSession(tmp_path, home=True)
    report = session.status
    apart: dict = {}

    def status():
        live = report()
        live["controller"]["fields"].update(apart)
        return live

    monkeypatch.setattr(session, "status", status)
    backend = SessionBackend(lambda: session)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        wait_ready = Mock()
        monkeypatch.setattr(session, "wait_ready", wait_ready)
        # the leader's spring stopped short of the pose: far from the homed follower
        apart.update(worst_joint="left_arm_1", worst_diff=400, tolerance=300)
        since = len(notices.items)
        backend.submit("home")
        snapshot = notices.wait(
            lambda n: (
                isinstance(n, Snapshot)
                and n.phase == "ready"
                and next(o for o in n.operations if o.command == "home").enabled
            ),
            since=since,
        )
        assert session.homed == 1
        wait_ready.assert_not_called()
        start = next(o for o in snapshot.operations if o.command == "start")
        assert not start.enabled
        assert "left_arm_1 differs by 400 (tolerance 300)" in start.reason
    finally:
        backend.shutdown()


@pytest.mark.parametrize("operation", ["save", "home"])
def test_monitor_and_emergency_bypass_blocked_operations(tmp_path, operation: str):
    session = FakeSession(tmp_path, home=True)
    backend = SessionBackend(lambda: session)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        if operation == "save":
            backend.submit("start task")
            notices.wait(lambda n: isinstance(n, Snapshot) and n.phase == "recording")
            backend.submit("stop")
            notices.wait(
                lambda n: isinstance(n, Snapshot) and n.phase.startswith("stopped")
            )
            session.save_gate.clear()
        else:
            session.home_gate.clear()
        backend.submit(operation)
        notices.wait(lambda n: isinstance(n, Snapshot) and n.phase == operation)
        before = session.polls
        notices.wait(lambda n: isinstance(n, Snapshot) and session.polls > before)
        assert session.polls > before
        backend.emergency()
        notices.wait(lambda n: isinstance(n, LogEvent) and "ESTOP sent" in n.text)
        notices.wait(lambda n: isinstance(n, LogEvent) and "ESTOP confirmed" in n.text)
        assert session.client.sent == ["estop"]
    finally:
        session.save_gate.set()
        session.home_gate.set()
        backend.shutdown()
    assert session.closed == [False]


def test_emergency_send_failure_is_not_reported_as_confirmed(tmp_path):
    session = FakeSession(tmp_path)
    session.client.fail = True
    backend = SessionBackend(lambda: session)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        backend.emergency()
        notices.wait(lambda n: isinstance(n, LogEvent) and "SEND FAILED" in n.text)
        assert not any(
            isinstance(n, LogEvent) and "confirmed" in n.text for n in notices.items
        )
    finally:
        backend.shutdown()


def test_emergency_then_hold_close_discards_without_waiting_for_confirmation(tmp_path):
    session = make_fake_session(tmp_path, _episode="stopped task")
    session.wait_report = Mock(return_value={})
    session.wait_ready = Mock()
    session.close = Mock(wraps=session.close)
    sent = []
    writing = threading.Event()
    finish_write = threading.Event()

    def write(line, attempts=30):
        if line == "estop":
            writing.set()
            assert finish_write.wait(5)
        sent.append(json.loads(line)["command"] if line.startswith("{") else line)

    session.client.send.side_effect = write
    backend = SessionBackend(lambda: session)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait_phase("ready")
        backend.emergency()
        assert writing.wait(5)
        backend.request_close("hold")
        finish_write.set()
        assert notices.wait(lambda n: isinstance(n, Closed)) == Closed()
    finally:
        finish_write.set()
        backend.shutdown()

    assert sent == ["estop", "discard", "quit"]
    assert session._episode is None
    session.close.assert_called_once_with(release=False)
    session.process.wait.assert_called_once()


def test_emergency_can_write_while_close_is_draining_saves(tmp_path):
    session = FakeSession(tmp_path)
    closing = threading.Event()
    finished = threading.Event()

    def close(*, release):
        closing.set()
        assert finished.wait(5)
        session.closed.append(release)

    session.close = close
    backend = SessionBackend(lambda: session)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        backend.request_close("hold")
        assert closing.wait(5)
        backend.emergency()
        notices.wait(lambda n: isinstance(n, LogEvent) and "ESTOP sent" in n.text)
        assert session.client.sent == ["estop"]
    finally:
        finished.set()
        backend.shutdown()
    assert session.closed == [False]


@pytest.mark.parametrize("save", [True, False])
def test_timed_recording_progress_and_policy_save_choice(tmp_path, save: bool):
    session = FakeSession(tmp_path)
    plan = RecordingPlan("task", 0.15, 2, save=save)
    backend = SessionBackend(lambda: session, mode="infer", recording=plan)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        backend.submit("start")
        notices.wait(
            lambda n: isinstance(n, Snapshot) and n.phase == "ready: episode 2/2"
        )
        backend.submit("start")
        notices.wait(lambda n: isinstance(n, Snapshot) and n.phase == "complete")
        assert session.saved == (2 if save else 0)
        assert session.discarded == (0 if save else 2)
        assert session.started == ["task", "task"]
        assert any(
            isinstance(n, Snapshot)
            and n.phase.startswith("episode 2/2  [")
            and n.state == "recording"
            and n.episode == "episode 2/2"
            and n.task == "task"
            and n.duration_s == 0.15
            and n.elapsed_s is not None
            and n.elapsed_s > 0
            for n in notices.items
        )
        # the plan is a goal, not a limit: Start is still there and runs another
        complete = notices.wait(
            lambda n: (
                isinstance(n, Snapshot)
                and n.phase == "complete"
                and any(o.command == "start" and o.enabled for o in n.operations)
            )
        )
        assert isinstance(complete, Snapshot)
        assert complete.state == "complete"
        assert complete.elapsed_s is complete.duration_s is None
        backend.submit("start")
        notices.wait(
            lambda n: (
                isinstance(n, Snapshot) and n.phase == "ready: episode 4 (2 planned)"
            )
        )
        assert session.started == ["task"] * 3
    finally:
        backend.shutdown()


@pytest.mark.parametrize(
    ("recording", "saves"),
    [
        (None, True),
        (RecordingPlan("task", 0.01), True),
        (RecordingPlan("inference", 0.01, save=False), False),
    ],
)
def test_a_run_that_saves_nothing_says_so_from_the_start(tmp_path, recording, saves):
    session = FakeSession(tmp_path)
    backend = SessionBackend(lambda: session, mode="infer", recording=recording)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        warnings = [n for n in notices.items if n == LogEvent(NOT_SAVED, "warn")]
        assert len(warnings) == (0 if saves else 1)
        shown = [n.saves for n in notices.items if isinstance(n, Snapshot)]
        assert set(shown) == {saves}  # from the first snapshot, before the launch
    finally:
        backend.shutdown()


def _recording(notices: Notices, backend: SessionBackend, command: str) -> Snapshot:
    """Submit a start and return the first snapshot of its episode."""
    since = len(notices.items)
    backend.submit(command)
    shown = notices.wait(
        lambda n: isinstance(n, Snapshot) and n.state == "recording", since=since
    )
    assert isinstance(shown, Snapshot)
    return shown


def _ended(notices: Notices, backend: SessionBackend, command: str) -> Snapshot:
    since = len(notices.items)
    backend.submit(command)
    shown = notices.wait(ready, since=since)
    assert isinstance(shown, Snapshot)
    return shown


def test_a_typed_task_is_that_of_one_episode_of_the_plan(tmp_path):
    session = FakeSession(tmp_path)
    plan = RecordingPlan("task", 30, 5)
    backend = SessionBackend(lambda: session, mode="record", recording=plan)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        # the task shows before the recorder has reported it, and only for its episode
        assert _recording(notices, backend, "start other").task == "other"
        assert _ended(notices, backend, "stop").task == "task"
        notices.wait(
            lambda n: isinstance(n, LogEvent) and "episode 0: 'other'" in n.text
        )
        assert _recording(notices, backend, "start").task == "task"
        assert _ended(notices, backend, "stop").task == "task"
        # an episode repeated after a discard has the plan's task again
        assert _recording(notices, backend, "start  third ").task == "third"
        assert _ended(notices, backend, "discard").task == "task"
        assert _recording(notices, backend, "start").task == "task"
        _ended(notices, backend, "stop")
        assert session.started == ["other", "task", "third", "task"]
        assert (session.saved, session.discarded) == (3, 1)

        session.refuse = True
        since = len(notices.items)
        backend.submit("start refused")
        refused = notices.wait_phase(
            "operation refused; retry when ready", "start", since=since
        )
        assert refused.task == "task" and session.started[-1] == "task"
    finally:
        backend.shutdown()


@pytest.mark.parametrize("decision", ["save", "discard"])
def test_a_typed_task_stays_until_its_episode_is_decided(tmp_path, decision):
    session = FakeSession(tmp_path)
    plan = RecordingPlan("task", 30, 2, confirm=True)
    backend = SessionBackend(lambda: session, mode="record", recording=plan)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        _recording(notices, backend, "start other")
        backend.submit("stop")
        stopped = notices.wait_phase("stopped: save or discard (episode 1/2)", decision)
        assert stopped.task == "other"
        assert _ended(notices, backend, decision).task == "task"
    finally:
        backend.shutdown()


def test_a_typed_task_does_not_make_inference_save(tmp_path):
    session = FakeSession(tmp_path)
    plan = RecordingPlan("inference", 30, 2, save=False)
    backend = SessionBackend(lambda: session, mode="infer", recording=plan)
    notices = Notices()
    backend.start(notices)

    def said() -> list[LogEvent]:
        return [
            n for n in notices.items if isinstance(n, LogEvent) and "'pick'" in n.text
        ]

    try:
        notices.wait(ready)
        assert not _recording(notices, backend, "start pick").saves
        assert said() == [
            LogEvent(f"{NOT_SAVED}; 'pick' goes to the policy only", "warn")
        ]
        _ended(notices, backend, "stop")
        _recording(notices, backend, "start")  # nothing was typed: nothing to say
        _ended(notices, backend, "stop")
        assert session.started == ["pick", "inference"]  # the policy gets it
        assert (session.saved, session.discarded) == (0, 2)
        assert len([n for n in said() if n.level == "warn"]) == 1
    finally:
        backend.shutdown()


MISSING = "digit_left: 6% of rows missing (limit 5%)"
STALLED = "follower: control tick stalled 140 ms (limit 100 ms)"


@pytest.mark.parametrize("queued", [False, True])
def test_the_quality_of_an_automatic_save_stays_until_the_next_one(tmp_path, queued):
    session = FakeSession(tmp_path)
    session.queued = queued
    plan = RecordingPlan("task", 30, 9)
    backend = SessionBackend(lambda: session, mode="record", recording=plan)
    notices = Notices()
    backend.start(notices)

    def episode(warnings: list[str], end: str = "stop") -> tuple[str, str]:
        """What the screen says of the last episode during one and after it."""
        session.stop_warnings = warnings
        during = _recording(notices, backend, "start")
        after = _ended(notices, backend, end)
        # never as that of a stopped episode, which waits for save or discard
        assert during.quality == after.quality == ()
        return during.last_quality, after.last_quality

    try:
        assert notices.wait_phase("ready: episode 1/9", "start").last_quality == ""
        first = f"last episode: {MISSING}"
        assert episode([MISSING]) == ("", first)
        # a discarded episode is not one of the dataset: it changes nothing
        assert episode([STALLED], "discard") == (first, first)
        second = f"last 2 episodes: {MISSING}; {STALLED}"
        assert episode([MISSING, STALLED]) == (first, second)
        assert episode([MISSING]) == (second, f"last 3 episodes: {MISSING}")
        assert episode([]) == (f"last 3 episodes: {MISSING}", "")
        assert episode([STALLED]) == ("", f"last episode: {STALLED}")
        assert session.saved == 5
    finally:
        backend.shutdown()


@pytest.mark.parametrize("plan", [None, RecordingPlan("task", 30, 3, confirm=True)])
def test_a_chosen_save_keeps_the_episodes_quality_on_the_screen(tmp_path, plan):
    session = FakeSession(tmp_path)
    session.stop_warnings = [MISSING]
    backend = SessionBackend(lambda: session, recording=plan)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        _recording(notices, backend, "start task")
        backend.submit("stop")
        stopped = notices.wait(
            lambda n: isinstance(n, Snapshot) and n.state == "stopped" and n.quality
        )
        assert isinstance(stopped, Snapshot)
        assert (stopped.quality, stopped.last_quality) == ((MISSING,), "")
        saved = _ended(notices, backend, "save")
        assert (saved.quality, saved.last_quality) == ((), f"last episode: {MISSING}")
        _recording(notices, backend, "start task")
        since = len(notices.items)
        backend.submit("stop")
        phase = stopped.phase.replace("1/3", "2/3")
        notices.wait_phase(phase, "discard", since=since)
        kept = _ended(notices, backend, "discard")
        assert kept.last_quality == f"last episode: {MISSING}"
    finally:
        backend.shutdown()


def test_an_episode_that_is_not_saved_leaves_no_quality(tmp_path):
    session = FakeSession(tmp_path)
    session.stop_warnings = [MISSING]
    plan = RecordingPlan("inference", 30, 3, save=False)
    backend = SessionBackend(lambda: session, mode="infer", recording=plan)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        _recording(notices, backend, "start")
        assert _ended(notices, backend, "stop").last_quality == ""
    finally:
        backend.shutdown()


def _labels(session: FakeSession, monkeypatch) -> list[str | None]:
    """The verdict of every save the session is asked for, in order."""
    labels: list[str | None] = []
    save = session.save

    def noted(*args, **kwargs):
        labels.append(kwargs.get("label"))
        return save(*args, **kwargs)

    monkeypatch.setattr(session, "save", noted)
    return labels


def _operation(snapshot: Snapshot, name: str):
    return next(o for o in snapshot.operations if o.command == name)


@pytest.mark.parametrize(
    "plan",
    [None, RecordingPlan("task", 30, 9), RecordingPlan("task", 30, 9, confirm=True)],
    ids=["run", "plan", "confirm"],
)
def test_finish_stops_and_saves_with_the_verdict(tmp_path, monkeypatch, plan):
    session = FakeSession(tmp_path)
    session.stop_warnings = [MISSING]
    labels = _labels(session, monkeypatch)
    backend = SessionBackend(lambda: session, recording=plan)
    notices = Notices()
    backend.start(notices)
    try:
        idle = notices.wait(ready)
        assert isinstance(idle, Snapshot)
        assert not _operation(idle, "finish").enabled
        for command in ("finish success", "finish failure", "finish"):
            assert _operation(
                _recording(notices, backend, "start task"), "finish"
            ).enabled
            since = len(notices.items)
            after = _ended(notices, backend, command)
            assert after.last_quality.endswith(MISSING) and not after.quality
            # what the review would have shown is in the log
            assert LogEvent(f"quality: {MISSING}", "warn") in notices.items[since:]
        assert labels == ["success", "failure", None]
        assert (session.stopped, session.discarded) == (3, 0)

        # what comes too late is refused, and is not the next episode's verdict
        since = len(notices.items)
        backend.submit("finish failure")
        notices.wait(lambda n: n == LogEvent("no recording", "warn"), since=since)
        _recording(notices, backend, "start task")
        backend.submit("stop")
        if plan is None or plan.confirm:
            notices.wait(
                lambda n: (
                    isinstance(n, Snapshot)
                    and n.state == "stopped"
                    and _operation(n, "save").enabled
                )
            )
            backend.submit("save")
        notices.wait(lambda _: len(labels) == 4)
        assert labels[3] is None
    finally:
        backend.shutdown()


@pytest.mark.parametrize("plan", [None, RecordingPlan("task", 30, 9)])
def test_a_mistyped_finish_does_not_end_the_episode(tmp_path, monkeypatch, plan):
    session = FakeSession(tmp_path)
    labels = _labels(session, monkeypatch)
    backend = SessionBackend(lambda: session, recording=plan)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        _recording(notices, backend, "start task")
        backend.submit("finish succes")
        notices.wait(lambda n: isinstance(n, LogEvent) and "label must be" in n.text)
        since = len(notices.items)
        notices.wait(
            lambda n: isinstance(n, Snapshot) and n.state == "recording", since=since
        )
        assert session.stopped == 0 and not labels
        _ended(notices, backend, "finish success")
        assert labels == ["success"]
    finally:
        backend.shutdown()


def test_finish_is_refused_when_the_run_saves_nothing(tmp_path):
    session = FakeSession(tmp_path)
    plan = RecordingPlan("inference", 30, 2, save=False)
    backend = SessionBackend(lambda: session, mode="infer", recording=plan)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        finish = _operation(_recording(notices, backend, "start"), "finish")
        assert not finish.enabled and finish.reason == NOT_SAVED
        since = len(notices.items)
        backend.submit("finish success")
        notices.wait(lambda n: n == LogEvent(NOT_SAVED, "warn"), since=since)
        _ended(notices, backend, "stop")  # it was still running
        assert (session.stopped, session.saved, session.discarded) == (1, 0, 1)
    finally:
        backend.shutdown()


@pytest.mark.parametrize("confirm", [False, True])
def test_a_failed_save_after_finish_keeps_the_episode(tmp_path, monkeypatch, confirm):
    session = FakeSession(tmp_path)
    save = Mock(
        side_effect=[
            SessionError("try saving again"),
            EpisodeResult("task", True, 10, 0, label="failure"),
        ]
    )
    monkeypatch.setattr(session, "save", save)
    plan = RecordingPlan("task", 30, 2, confirm=confirm)
    backend = SessionBackend(lambda: session, mode="record", recording=plan)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        _recording(notices, backend, "start")
        backend.submit("finish success")
        kept = notices.wait_phase("save failed; retry or discard", "save", "discard")
        assert kept.state == "stopped" and kept.episode == "episode 1/2"
        assert session.discarded == 0
        backend.submit("save failure")
        notices.wait_phase("ready: episode 2/2", "start")
        assert [call.kwargs for call in save.call_args_list] == [
            {"label": "success"},
            {"label": "failure"},
        ]
    finally:
        backend.shutdown()


@pytest.mark.parametrize("plan", [None, RecordingPlan("task", 30, 2)])
def test_estop_during_finish_leaves_the_episode_to_the_operator(tmp_path, plan):
    session = FakeSession(tmp_path)
    backend = SessionBackend(lambda: session, recording=plan)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        _recording(notices, backend, "start task")
        session.save_gate.clear()
        backend.submit("finish success")
        notices.wait(lambda n: isinstance(n, Snapshot) and n.phase == "save")
        backend.emergency()
        notices.wait_phase("cancelled", "save", "discard")
        assert (session.saved, session.discarded) == (0, 0)
        session.save_gate.set()
        backend.submit("save failure")
        notices.wait(lambda n: isinstance(n, LogEvent) and "labelled failure" in n.text)
        assert session.saved == 1
    finally:
        session.save_gate.set()
        backend.shutdown()


def test_finish_leaves_an_episode_with_a_failed_node_to_the_operator(tmp_path):
    session = FakeSession(tmp_path)
    backend = SessionBackend(lambda: session)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        _recording(notices, backend, "start task")
        stop = session.stop

        def failing() -> EpisodeResult:
            with session.log_path.open("a") as log:
                log.write("node exited with error: ExitCode(1) node_id=leader\n")
            return stop()

        session.stop = failing  # type: ignore[method-assign]
        backend.submit("finish success")
        notices.wait_phase("stopped: save or discard", "save", "discard")
        assert (session.stopped, session.saved) == (1, 0)
    finally:
        backend.shutdown()


def test_a_discard_asked_for_wins_over_finish(tmp_path, monkeypatch):
    session = FakeSession(tmp_path)
    labels = _labels(session, monkeypatch)
    plan = RecordingPlan("task", 30, 2)
    backend = SessionBackend(lambda: session, mode="record", recording=plan)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        _recording(notices, backend, "start")
        with backend._lock:  # both before the recording loop looks
            backend.submit("finish success")
            backend.submit("discard")
            since = len(notices.items)
        notices.wait_phase("ready: episode 1/2", "start", since=since)
        assert session.discarded == 1 and not labels
    finally:
        backend.shutdown()


def _signals(notices: Notices, since: int = 0) -> list[str]:
    return [n.kind for n in notices.items[since:] if isinstance(n, Signal)]


def _some_snapshots(notices: Notices) -> None:
    """Wait until the monitor has looked several times more."""
    for _ in range(4):
        since = len(notices.items)
        notices.wait(lambda n: isinstance(n, Snapshot), since=since)


@pytest.mark.parametrize(
    ("plan", "ends"),
    [
        (None, ["stop", "finish success"]),
        (RecordingPlan("task", 30, 9), ["stop", "finish success"]),
        (RecordingPlan("task", 30, 9, confirm=True), ["stop", "finish success"]),
        (RecordingPlan("task", 0.05, 9), [""]),  # its time is over
    ],
    ids=["run", "plan", "confirm", "timed"],
)
def test_an_episode_signals_its_start_and_its_end_once(tmp_path, plan, ends):
    session = FakeSession(tmp_path)
    backend = SessionBackend(lambda: session, recording=plan)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        assert _signals(notices) == []
        for warnings, kind in (([], "end"), ([MISSING, STALLED], "warning")):
            session.stop_warnings = warnings
            for end in ends:
                since, stopped = len(notices.items), session.stopped
                backend.submit("start task")
                notices.wait(lambda n: n == Signal("start"), since=since)
                if end:
                    _some_snapshots(notices)
                    assert _signals(notices, since) == ["start"]
                    backend.submit(end)
                notices.wait(lambda n: n == Signal(kind), since=since)  # noqa: B023
                if _operation(backend._snapshot(), "save").enabled:
                    backend.submit("save")
                notices.wait(
                    lambda n: ready(n) and session.saved == session.stopped,
                    since=since,
                )
                _some_snapshots(notices)
                assert _signals(notices, since) == ["start", kind], (end, warnings)
                assert session.stopped == stopped + 1
    finally:
        backend.shutdown()


def test_a_discarded_episode_does_not_signal_its_end(tmp_path):
    session = FakeSession(tmp_path)
    plan = RecordingPlan("task", 30, 9)
    backend = SessionBackend(lambda: session, mode="record", recording=plan)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        _recording(notices, backend, "start")
        _ended(notices, backend, "discard")
        assert _signals(notices) == ["start"]
    finally:
        backend.shutdown()


def test_a_run_that_saves_nothing_does_not_signal_its_quality(tmp_path):
    session = FakeSession(tmp_path)
    session.stop_warnings = [MISSING]  # not shown either
    plan = RecordingPlan("inference", 30, 9, save=False)
    backend = SessionBackend(lambda: session, mode="infer", recording=plan)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        _recording(notices, backend, "start")
        _ended(notices, backend, "stop")
        assert _signals(notices) == ["start", "end"]
    finally:
        backend.shutdown()


@pytest.mark.parametrize("plan", [None, RecordingPlan("task", 30, 9)])
def test_a_refused_start_signals_a_warning(tmp_path, plan):
    session = FakeSession(tmp_path)
    backend = SessionBackend(lambda: session, recording=plan)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        session.refuse = True  # by a node, after it was sent
        backend.submit("start task")
        notices.wait(lambda n: n == Signal("warning"))
        notices.wait_phase("operation refused; retry when ready", "start")
        assert _signals(notices) == ["warning"]
        _recording(notices, backend, "start task")
        since = len(notices.items)
        backend.submit("start again")  # by the screen itself
        notices.wait(lambda n: n == Signal("warning"), since=since)
        for command in ("save", "home", "teleop"):  # the operator looks at the screen
            backend.submit(command)
        assert _signals(notices, since) == ["warning"]
    finally:
        backend.shutdown()


@pytest.mark.parametrize(
    ("plan", "command", "reported"),
    [
        (None, "save", True),
        (None, "finish success", False),
        (RecordingPlan("task", 30, 9, confirm=True), "save", False),
        (RecordingPlan("task", 30, 9, confirm=True), "finish success", True),
        (RecordingPlan("task", 30, 9), "finish success", False),
        (RecordingPlan("task", 30, 9), "stop", False),
        (RecordingPlan("task", 30, 9), "stop", True),
    ],
)
def test_a_failed_save_signals_one_failure(
    tmp_path, monkeypatch, plan, command, reported
):
    session = FakeSession(tmp_path)
    report = {"command": "save", "error": "not saved", "cause": "OSError: disk full"}

    def save(**_):
        if reported:  # as Session.poll does before the answer reaches the caller
            session.listener(report)
        raise SessionError("save: not saved", report if reported else None)

    def discard(**_):  # an answer that takes longer than two failures are apart
        time.sleep(1.2)

    monkeypatch.setattr(session, "save", save)
    monkeypatch.setattr(session, "discard", discard)
    backend = SessionBackend(lambda: session, recording=plan)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        _recording(notices, backend, "start task")
        if command == "save":
            backend.submit("stop")
            notices.wait(
                lambda n: (
                    isinstance(n, Snapshot)
                    and n.state == "stopped"
                    and _operation(n, "save").enabled
                )
            )
        since = len(notices.items)
        backend.submit(command)
        notices.wait(
            lambda n: (
                isinstance(n, Snapshot)
                and n.phase.startswith(("save failed", "operation refused"))
            ),
            since=since,
        )
        _some_snapshots(notices)
        assert _signals(notices) == ["start", "end", "failure"]
    finally:
        backend.shutdown()


@pytest.mark.parametrize("confirm", [False, True])
def test_a_dropped_episode_signals_one_failure(tmp_path, monkeypatch, confirm):
    session = FakeSession(tmp_path)
    report = {"command": "save", "error": "disk full", "dropped": True}
    save = Mock(side_effect=SessionError("save: disk full", report))
    monkeypatch.setattr(session, "save", save)
    plan = RecordingPlan("task", 30, 9, confirm=confirm)
    backend = SessionBackend(lambda: session, recording=plan)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        _recording(notices, backend, "start")
        backend.submit("finish success")
        notices.wait_phase("operation refused; retry when ready", "start")
        _some_snapshots(notices)
        assert _signals(notices) == ["start", "end", "failure"]
    finally:
        backend.shutdown()


@pytest.mark.parametrize("command", ["stop", "finish success", "save", "discard"])
def test_a_failed_move_home_after_an_episode_is_no_failed_save(
    tmp_path, monkeypatch, command
):
    session = FakeSession(tmp_path, home=True)
    chosen = command in ("save", "discard")
    plan = RecordingPlan("task", 30, 9, home=True, confirm=chosen)
    backend = SessionBackend(lambda: session, recording=plan)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait_phase("confirm the first move home", "home")
        backend.submit("home")
        notices.wait(ready)
        home = Mock(side_effect=SessionError("home not reached: follower"))
        monkeypatch.setattr(session, "home", home)
        _recording(notices, backend, "start")
        if chosen:
            backend.submit("stop")
            notices.wait_phase("stopped: save or discard (episode 1/9)", "save")
        backend.submit(command)
        notices.wait_phase("operation refused; retry when ready", "start")
        _some_snapshots(notices)
        assert _signals(notices) == ["start", "end", "warning"]
        assert session.saved == (command != "discard")
    finally:
        backend.shutdown()


def test_a_mistyped_save_signals_nothing(tmp_path):
    session = FakeSession(tmp_path)
    backend = SessionBackend(lambda: session)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        _recording(notices, backend, "start task")
        backend.submit("stop")
        notices.wait_phase("stopped: save or discard", "save")
        backend.submit("save succes")
        notices.wait(lambda n: isinstance(n, LogEvent) and "label must be" in n.text)
        _some_snapshots(notices)
        assert _signals(notices) == ["start", "end"]
    finally:
        backend.shutdown()


def test_a_failed_background_save_signals_a_failure(tmp_path, monkeypatch):
    session = FakeSession(tmp_path)
    # the real poll: it gives its listeners the message, not the report
    session._listeners, session._reports, session._save_failures = [], [], []
    session._queued_saves, session._save_progress = {}, {}
    monkeypatch.setattr(session, "listen", lambda f: Session.listen(session, f))
    monkeypatch.setattr(session, "poll", lambda: Session.poll(session))
    reports: list[dict] = []

    def new_reports() -> list[dict]:
        new = reports.copy()
        reports.clear()
        return new

    monkeypatch.setattr(session.client, "new_reports", new_reports)
    backend = SessionBackend(lambda: session)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        reports.append({"command": "saved", "episodes": 1, "index": 0, "task": "pick"})
        _some_snapshots(notices)
        assert _signals(notices) == []
        reports.append(
            {"command": "saved", "save_id": 2, "task": "pick", "error": "disk full"}
        )
        notices.wait(lambda n: n == Signal("failure"))
        _some_snapshots(notices)
        assert _signals(notices) == ["failure"]
        assert any(
            isinstance(n, LogEvent) and "was not saved" in n.text for n in notices.items
        )
    finally:
        backend.shutdown()


@pytest.mark.parametrize(
    ("plan", "recording", "mode"),
    [
        (None, False, "button"),
        (None, True, "FAULT"),
        (RecordingPlan("task", 30, 9), False, "FAULT"),
        (RecordingPlan("task", 30, 9), True, "FAULT"),
        (RecordingPlan("task", 30, 9), True, "ESTOP"),
        (RecordingPlan("task", 30, 9), True, "button"),
    ],
)
def test_a_latched_follower_signals_one_failure(
    tmp_path, monkeypatch, plan, recording, mode
):
    session = FakeSession(tmp_path)
    usual = session.status
    latched = threading.Event()

    def status() -> dict:
        live = usual()
        if latched.is_set():
            live["follower"]["fields"].update(mode=mode)
        return live

    def discard(**_):
        time.sleep(1.2)

    monkeypatch.setattr(session, "status", status)
    monkeypatch.setattr(session, "discard", discard)
    backend = SessionBackend(lambda: session, recording=plan)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        if recording:
            _recording(notices, backend, "start task")
        since = len(notices.items)
        if mode == "button":
            backend.emergency()
        else:
            latched.set()
        notices.wait(lambda n: n == Signal("failure"), since=since)
        # held for many snapshots, and through the discard of the plan's episode
        time.sleep(1.5)
        assert _signals(notices, since) == ["failure"]
    finally:
        backend.shutdown()


def test_a_released_follower_is_no_failure(tmp_path, monkeypatch):
    session = FakeSession(tmp_path)
    usual = session.status

    def status() -> dict:
        live = usual()
        live["follower"]["fields"].update(mode="RELEASED")
        return live

    backend = SessionBackend(lambda: session)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        monkeypatch.setattr(session, "status", status)
        notices.wait(lambda n: isinstance(n, Snapshot) and n.state == "fault")
        _some_snapshots(notices)
        assert _signals(notices) == []
    finally:
        backend.shutdown()


@pytest.mark.parametrize("plan", [None, RecordingPlan("task", 30, 9)])
def test_a_failed_node_during_an_episode_signals_a_failure(tmp_path, plan):
    session = FakeSession(tmp_path)
    backend = SessionBackend(lambda: session, recording=plan)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        _recording(notices, backend, "start task")
        with session.log_path.open("a") as log:
            log.write("node exited with error: ExitCode(1) node_id=leader\n")
        notices.wait(lambda n: n == Signal("failure"))
        _some_snapshots(notices)
        assert _signals(notices) == ["start", "failure"]
    finally:
        backend.shutdown()


def test_unsaved_inference_cannot_require_confirmation():
    with pytest.raises(ValueError, match="confirm requires a plan that saves"):
        RecordingPlan("inference", 1, save=False, confirm=True)


def test_confirm_stops_for_a_decision_and_counts_only_saves(tmp_path, monkeypatch):
    session = FakeSession(tmp_path, home=True)
    session.stop_warnings = ["too few frames", "many missing frames"]
    controller = next(iter(session.cfg.controllers.values()))
    monkeypatch.setattr(controller, "teleop", [controller], raising=False)
    plan = RecordingPlan("task", 30, 2, home=True, confirm=True)
    backend = SessionBackend(lambda: session, mode="record", recording=plan)
    notices = Notices()
    backend.start(notices)

    def stop_episode(number: str) -> None:
        since = len(notices.items)
        backend.submit("start")
        notices.wait(
            lambda n: isinstance(n, Snapshot) and n.phase.startswith(number + "  ["),
            since=since,
        )
        backend.submit("stop")
        stopped = notices.wait_phase(
            f"stopped: save or discard ({number})", "save", "discard", since=since
        )
        assert stopped.quality == tuple(session.stop_warnings)
        for warning in stopped.quality:
            assert LogEvent(f"quality: {warning}", "warn") in notices.items[since:]
        ops = {o.command: o for o in stopped.operations}
        assert not ops["stop"].enabled
        assert not ops["start"].enabled
        assert ops["start"].reason == "episode already open"
        assert not ops["teleop"].enabled
        assert ops["teleop"].label == "TELEOP: OFF"
        assert ops["teleop"].reason == "stopped episode: save or discard first"

    try:
        notices.wait_phase("confirm the first move home", "home")
        backend.submit("home")
        notices.wait(ready)
        stop_episode("episode 1/2")
        assert session.stopped == session.homed == 1
        assert session.saved == session.discarded == 0
        since = len(notices.items)
        backend.submit("discard")
        assert (
            notices.wait_phase("ready: episode 1/2", "start", since=since).quality == ()
        )
        assert (session.saved, session.discarded, session.homed) == (0, 1, 2)

        stop_episode("episode 1/2")
        backend.submit("save failure")
        assert notices.wait_phase("ready: episode 2/2", "start").quality == ()
        assert session.saved == 1 and session.homed == 3
        notices.wait(lambda n: isinstance(n, LogEvent) and "labelled failure" in n.text)
        stop_episode("episode 2/2")
        backend.submit("save")
        notices.wait_phase("complete", "start")
        assert session.saved == 2
        stop_episode("episode 3 (2 planned)")
    finally:
        backend.shutdown()


def test_confirm_save_refusal_does_not_count_but_a_queued_retry_does(
    tmp_path, monkeypatch
):
    session = FakeSession(tmp_path)
    save = Mock(
        side_effect=[
            SessionError("try saving again"),
            EpisodeResult("task", False, 10, pending=True),
        ]
    )
    monkeypatch.setattr(session, "save", save)
    backend = SessionBackend(
        lambda: session,
        mode="record",
        recording=RecordingPlan("task", 0.01, confirm=True),
    )
    notices = Notices()
    backend.start(notices)

    try:
        notices.wait(ready)
        backend.submit("start")
        notices.wait_phase("stopped: save or discard (episode 1/1)", "save")
        backend.submit("save")
        notices.wait_phase("save failed; retry or discard", "save", "discard")
        assert not any(
            isinstance(n, Snapshot) and n.phase == "complete" for n in notices.items
        )
        backend.submit("save success")
        notices.wait_phase("complete")
        assert [call.kwargs for call in save.call_args_list] == [
            {"label": None},
            {"label": "success"},
        ]
    finally:
        backend.shutdown()


@pytest.mark.parametrize("decision", ["save", "discard"])
def test_confirm_decision_does_not_move_home_after_estop(tmp_path, decision):
    session = FakeSession(tmp_path, home=True)
    backend = SessionBackend(
        lambda: session,
        mode="record",
        recording=RecordingPlan("task", 0.01, 2, home=True, confirm=True),
    )
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait_phase("confirm the first move home", "home")
        backend.submit("home")
        notices.wait(ready)
        backend.submit("start")
        notices.wait_phase("stopped: save or discard (episode 1/2)", decision)
        backend.emergency()
        backend.submit(decision)
        notices.wait_phase("ESTOP: restart required")
        assert session.homed == 1
        assert session.saved + session.discarded == 1
    finally:
        backend.shutdown()


@pytest.mark.parametrize(
    ("mode", "save", "confirm"),
    [("record", True, False), ("infer", True, True), ("infer", False, False)],
)
def test_discard_during_a_plan_stops_and_repeats_the_episode(
    tmp_path, mode, save, confirm
):
    session = FakeSession(tmp_path)
    plan = RecordingPlan("task", 30, save=save, confirm=confirm)
    backend = SessionBackend(lambda: session, mode=mode, recording=plan)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        backend.submit("start")
        notices.wait(
            lambda n: (
                isinstance(n, Snapshot)
                and n.phase.startswith("episode 1/1  [")
                and any(
                    o.command == "discard" and o.enabled and o.confirmation == "discard"
                    for o in n.operations
                )
            )
        )
        since = len(notices.items)
        backend.submit("discard")
        notices.wait_phase("ready: episode 1/1", "start", since=since)
        assert (session.stopped, session.discarded, session.saved) == (1, 1, 0)
        notices.wait(lambda n: isinstance(n, LogEvent) and "discarded 'task'" in n.text)
        since = len(notices.items)
        backend.submit("start")
        notices.wait(
            lambda n: isinstance(n, Snapshot) and n.phase.startswith("episode 1/1  ["),
            since=since,
        )
        backend.submit("stop")
        if confirm:
            notices.wait_phase("stopped: save or discard (episode 1/1)", "save")
            backend.submit("save")
        notices.wait_phase("complete")
        assert (session.stopped, session.discarded, session.saved) == (
            2,
            1 if save else 2,
            int(save),
        )
    finally:
        backend.shutdown()


def test_plain_confirm_reprompts_and_counts_only_saves(tmp_path, monkeypatch, capsys):
    session = FakeSession(tmp_path)
    session.screen = None
    failure = EpisodeResult("task", True, 10, 0, label="failure")
    unlabelled = EpisodeResult("task", True, 10, 1)
    save = Mock(
        side_effect=[EpisodeResult("task", False, 10, pending=True), unlabelled]
    )
    wait_saves = Mock(return_value=[failure])
    monkeypatch.setattr(session, "save", save)
    monkeypatch.setattr(session, "wait_saves", wait_saves)
    answers = iter(["unknown", " D ", " SAVE failure ", "s"])
    prompts = []

    def answer(prompt):
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setattr("builtins.input", answer)
    discarded, first, second = record(session, "task", 0, 2, confirm=True)
    assert not discarded.saved and session.discarded == 1
    assert first is failure and second is unlabelled
    assert [call.kwargs["label"] for call in save.call_args_list] == ["failure", None]
    assert [p.split(":")[0] for p in prompts] == ["episode 1/2"] * 3 + ["episode 2/2"]
    assert capsys.readouterr().out.count("stopped 'task' (10 rows)") == 3
    wait_saves.assert_called_once_with()


@pytest.mark.parametrize(
    ("tty", "answer", "estimate_available", "poses"),
    [
        (True, "", True, ["ready", "ready"]),
        (True, "skip", True, ["ready"]),
        (True, "", False, ["ready", "ready"]),
        (False, "", True, ["ready", "ready"]),
    ],
)
def test_plain_home_prompts_only_before_first_move(
    tmp_path, monkeypatch, capsys, tty, answer, estimate_available, poses
):
    session = FakeSession(tmp_path, home=True)
    session.screen = None
    report = session.status
    wait_ready = Mock(wraps=session.wait_ready)

    def status():
        live = report()
        if wait_ready.called and estimate_available:
            live["follower"]["fields"]["home_estimates"] = {
                "ready": {"worst_joint": "head_yaw", "dist": 12, "eta_s": 0.8},
            }
        return live

    def choose(_prompt):
        assert session.home_poses == [] and session.started == []
        wait_ready.assert_called_once()
        assert wait_ready.call_args.kwargs["timeout"] == 120
        estimate = (
            "worst joint: head_yaw, distance: 12, ETA: 0.8 s"
            if estimate_available
            else "estimate unavailable"
        )
        assert capsys.readouterr().out.splitlines() == [
            "waiting until the controller is ready ...",
            f"Move home to ready ({estimate})",
        ]
        return answer

    prompt = Mock(side_effect=choose)
    monkeypatch.setattr(session, "wait_ready", wait_ready)
    monkeypatch.setattr(session, "status", status)
    monkeypatch.setattr(session, "wait_saves", Mock(return_value=[]))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: tty)
    monkeypatch.setattr("builtins.input", prompt)
    record(session, "task", 0, 2, home="ready")
    if tty:
        prompt.assert_called_once_with(
            "Enter moves home, 'skip' starts without moving: "
        )
    else:
        prompt.assert_not_called()
    assert session.started == ["task", "task"]
    assert session.home_poses == poses


@pytest.mark.parametrize("interrupt", [EOFError, KeyboardInterrupt])
def test_plain_first_home_interruption_ends_before_motion(
    tmp_path, monkeypatch, interrupt
):
    session = FakeSession(tmp_path, home=True)
    session.screen = None
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", Mock(side_effect=interrupt))
    with pytest.raises(Cancelled, match="stopped by the operator"):
        record(session, "task", 0, home=True)
    assert session.home_poses == [] and session.started == []


@pytest.mark.parametrize("interrupt", [EOFError, KeyboardInterrupt])
def test_plain_confirm_leaves_ctrl_c_cleanup_to_the_caller(
    tmp_path, monkeypatch, interrupt
):
    session = FakeSession(tmp_path)
    session.screen = None
    monkeypatch.setattr("builtins.input", Mock(side_effect=interrupt))
    with pytest.raises(Cancelled, match="stopped by the operator"):
        record(session, "task", 0, 2, confirm=True)
    assert (session.stopped, session.discarded, session.saved) == (
        1,
        int(interrupt is EOFError),
        0,
    )
    assert session.started == ["task"]


def test_confirmation_is_refused_in_the_legacy_key_screen(tmp_path, monkeypatch):
    session = FakeSession(tmp_path)
    session.screen = Mock()
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    with pytest.raises(ValueError, match="confirm is unavailable"):
        record(session, "task", 1, confirm=True)
    assert not session.started


def test_poll_listener_cannot_steal_operation_response(tmp_path):
    report = tmp_path / "report.jsonl"
    report.write_text("")
    process = Mock()
    process.poll.return_value = None
    with tempfile.TemporaryDirectory() as work:
        session = Session(
            load_config("examples/mock/config.yaml"),
            process,
            SessionClient(tmp_path / "fifo", report, tmp_path / "status.json"),
            tmp_path,
            tempfile.TemporaryDirectory(dir=work),
            tmp_path / "fifo",
        )
        heard: list[dict] = []
        session.listen(heard.append)
        report.write_text(
            json.dumps({"id": 7, "command": "save", "saved_frames": 42}) + "\n"
        )
        thread = threading.Thread(target=session.poll)
        thread.start()
        assert session.wait_report(7)["saved_frames"] == 42
        thread.join()
        assert len(heard) == 1
        cancelled = threading.Event()
        cancelled.set()
        with session._cancellable(cancelled), pytest.raises(Cancelled):
            session.wait_report(8)
        # Cancellation belongs to the worker's scope; cleanup remains available.
        report.write_text(report.read_text() + json.dumps({"id": 9}) + "\n")
        assert session.wait_report(9)["id"] == 9
        session._workdir.cleanup()


def tuning_factory(
    tmp_path: Path, sessions: list[TuningSession], ownership: list[str]
) -> Callable[[], TuningSession]:
    path = tmp_path / "tuning.yaml"
    path.write_text(
        "# preserve\njoints: {a: {gain: 1, hold_mA: 0}, b: {gain: 0, hold_mA: 0}}\n"
    )

    def open_session() -> TuningSession:
        ownership.append(threading.current_thread().name)
        dev, bus = device(
            [
                {**GRAVITY, "gravity_gain": [1.0, 0.0]},
                {"group": "c", "law": "free", "joints": ["c"]},
            ],
            [0, 0, 3],
            FlatGravity(),
        )
        law = dev.laws[0]
        assert isinstance(law, GravityComp)
        original = bus.set_torque

        def torque(indices: list[int], on: bool) -> None:
            ownership.append(threading.current_thread().name)
            original(indices, on)

        bus.set_torque = torque
        original_close = dev.close

        def close() -> None:
            ownership.append(threading.current_thread().name)
            original_close()

        dev.close = close
        session = TuningSession(dev, law, path, period_s=0.005)
        sessions.append(session)
        return session

    return open_session


def test_tuning_save_does_not_block_control_and_keeps_new_changes_dirty(
    tmp_path, monkeypatch
):
    sessions: list[TuningSession] = []
    ownership: list[str] = []
    started, finish = threading.Event(), threading.Event()
    original_write = TuningSave.write

    def blocked_write(saved: TuningSave) -> Path:
        started.set()
        assert finish.wait(5)
        return original_write(saved)

    monkeypatch.setattr(TuningSave, "write", blocked_write)
    backend = TuningBackend(tuning_factory(tmp_path, sessions, ownership), "tuning")
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(lambda n: isinstance(n, Snapshot) and n.phase == "running")
        backend.submit("gain +")
        notices.wait(lambda n: isinstance(n, Snapshot) and n.dirty)
        backend.submit("save")
        assert started.wait(5)
        backend.submit("gain +")
        notices.wait(
            lambda n: (
                isinstance(n, Snapshot)
                and bool(n.nodes)
                and n.nodes[0].fields["gain"] == 1.2
            )
        )
        backend.emergency()
        notices.wait(
            lambda n: isinstance(n, LogEvent) and "torque-off confirmed" in n.text
        )
        backend.submit("resume")
        notices.wait(
            lambda n: isinstance(n, LogEvent) and "resume is disabled" in n.text
        )
        finish.set()
        notices.wait(
            lambda n: (
                isinstance(n, LogEvent) and "newer changes remain unsaved" in n.text
            )
        )
        assert (
            yaml.safe_load((tmp_path / "tuning.yaml").read_text())["joints"]["a"][
                "gain"
            ]
            == 1.1
        )
        backend.request_close("discard")
        notices.wait(lambda n: isinstance(n, Closed))
    finally:
        finish.set()
        backend.shutdown()
    assert set(ownership) == {"gravity-control"}
    assert sessions[0].dirty and sessions[0].estopped


def test_tuning_failure_still_closes_device(tmp_path):
    sessions: list[TuningSession] = []
    ownership: list[str] = []
    factory = tuning_factory(tmp_path, sessions, ownership)

    def failing() -> TuningSession:
        session = factory()

        def step(now_ns: int | None = None) -> None:
            raise OSError("bus read failure")

        session.step = step
        return session

    backend = TuningBackend(failing, "tuning")
    notices = Notices()
    backend.start(notices)
    notices.wait(lambda n: isinstance(n, Closed))
    backend.shutdown()
    assert len(ownership) >= 3 and set(ownership) == {"gravity-control"}


def test_tuning_save_failure_preserves_dirty_values_and_allows_retry(
    tmp_path, monkeypatch
):
    sessions: list[TuningSession] = []
    ownership: list[str] = []
    original_write = TuningSave.write

    def failed_write(saved: TuningSave) -> Path:
        raise OSError("disk write refused")

    monkeypatch.setattr(TuningSave, "write", failed_write)
    backend = TuningBackend(tuning_factory(tmp_path, sessions, ownership), "tuning")
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(lambda n: isinstance(n, Snapshot) and n.phase == "running")
        backend.submit("hold +")
        notices.wait(lambda n: isinstance(n, Snapshot) and n.dirty)
        backend.request_close("save")
        notices.wait(
            lambda n: (
                isinstance(n, Snapshot) and n.phase == "save failed; retry or discard"
            )
        )
        assert sessions[0].dirty
        assert (
            yaml.safe_load((tmp_path / "tuning.yaml").read_text())["joints"]["a"][
                "hold_mA"
            ]
            == 0
        )
        monkeypatch.setattr(TuningSave, "write", original_write)
        backend.request_close("save")
        notices.wait(lambda n: isinstance(n, Closed) and n.outcome == "saved")
        assert (
            yaml.safe_load((tmp_path / "tuning.yaml").read_text())["joints"]["a"][
                "hold_mA"
            ]
            == 5
        )
    finally:
        backend.shutdown()


def test_no_home_or_follower_torque_is_a_capability_not_a_kind_check(tmp_path):
    session = FakeSession(tmp_path)
    for robot in session.cfg.followers.values():
        robot.torque = False
    backend = SessionBackend(lambda: session)
    notices = Notices()
    backend.start(notices)
    try:
        snapshot = notices.wait(ready)
        assert isinstance(snapshot, Snapshot)
        assert (
            not snapshot.capabilities.home
            and not snapshot.capabilities.hold
            and not snapshot.capabilities.gravity
        )
        assert not next(o for o in snapshot.operations if o.command == "home").enabled
        assert not next(
            o for o in snapshot.operations if o.command == "release"
        ).enabled
    finally:
        backend.shutdown()


def test_report_log_lines_keep_their_style():
    notices: list = []
    backend = SessionBackend(lambda: None)
    backend._publish = notices.append
    backend._report({"command": "home", "ok": True})
    assert notices[-1].style == "magenta"


def test_failed_synchronous_save_logs_one_message(tmp_path, monkeypatch):
    session = FakeSession(tmp_path)
    report = {
        "command": "save",
        "error": "the episode was not saved and is dropped (OSError: disk full)",
        "cause": "OSError: disk full",
        "dropped": True,
    }

    def save(**_):
        session.listener(report)
        raise SessionError(f"save: {report['error']}", report)

    monkeypatch.setattr(session, "save", save)
    backend = SessionBackend(lambda: session)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        backend.submit("start pick")
        notices.wait_phase("recording", "stop")
        backend.submit("stop")
        notices.wait_phase("stopped: save or discard", "save")
        backend.submit("save")
        warning = "the episode was not saved (OSError: disk full); dropped"
        notices.wait(lambda n: isinstance(n, Snapshot) and n.warning == warning)
        assert [
            n.text
            for n in notices.items
            if isinstance(n, LogEvent) and "was not saved" in n.text
        ] == [warning]
    finally:
        backend.shutdown()


@pytest.mark.parametrize("confirm", [False, True])
def test_an_episode_of_the_plan_ends_on_the_policys_steps(tmp_path, confirm):
    session = FakeSession(tmp_path)
    usual, since = session.status, [time.monotonic()]

    def status() -> dict:  # the policy executes 40 actions a second
        step = int((time.monotonic() - since[0]) * 40)
        return {
            **usual(),
            "policy": {"fields": {"episode": session.episode_id, "step": step}},
        }

    session.status = status  # type: ignore[method-assign]
    plan = RecordingPlan("task", 30.0, 1, steps=10, confirm=confirm)
    backend = SessionBackend(lambda: session, mode="infer", recording=plan)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        began = since[0] = time.monotonic()
        backend.submit("start")
        if confirm:
            notices.wait_phase("stopped: save or discard (episode 1/1)", "save")
            assert session.saved == 0
            backend.submit("save")
        notices.wait_phase("complete")
        assert time.monotonic() - began < 10
        assert any(
            isinstance(n, Snapshot) and "  step " in n.phase and "/10  [" in n.phase
            for n in notices.items
        )
        assert not any(
            isinstance(n, LogEvent) and "ended by time" in n.text for n in notices.items
        )
    finally:
        backend.shutdown()


def test_the_second_plan_episode_waits_for_its_own_steps(tmp_path, monkeypatch):
    session = FakeSession(tmp_path)
    usual = session.status
    second_step = threading.Event()

    def status():
        episode = session.episode_id
        if episode == 2 and not second_step.is_set():
            episode = 1
        return {**usual(), "policy": {"fields": {"episode": episode, "step": 300}}}

    monkeypatch.setattr(session, "status", status)
    plan = RecordingPlan("task", 10, 2, steps=300)
    backend = SessionBackend(lambda: session, mode="infer", recording=plan)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        backend.submit("start")
        notices.wait_phase("ready: episode 2/2", "start")
        backend.submit("start")
        notices.wait(
            lambda n: (
                isinstance(n, Snapshot)
                and n.phase.startswith("episode 2/2  step 0/300")
                and n.step == 0
            )
        )
        assert session.saved == session.stopped == 1
        second_step.set()
        notices.wait_phase("complete")
        assert session.saved == session.stopped == 2
        assert not any(
            isinstance(n, LogEvent) and "ended by time" in n.text for n in notices.items
        )
    finally:
        backend.shutdown()


def test_infer_plan_discards_a_stopped_policy_and_can_retry(tmp_path, monkeypatch):
    session = FakeSession(tmp_path)
    project = mock_project(tmp_path / ".roboloom")
    session.cfg = load_config(project / "config.yaml", options=["policy"])
    usual = session.status

    def status():
        nodes = usual()
        fields = nodes["policy"]["fields"]
        fields.update(episode=session.episode_id, step=5, state="ready")
        if session.episode_id == 1:
            fields.update(running=False, ended="interrupted", stopped_by="arm silent")
        return nodes

    monkeypatch.setattr(session, "status", status)
    backend = SessionBackend(
        lambda: session, mode="infer", recording=RecordingPlan("task", 5, steps=5)
    )
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        backend.submit("start")
        snapshot = notices.wait_phase("operation refused; retry when ready", "start")
        message = "policy stopped during the episode: arm silent"
        assert message in snapshot.warning
        assert snapshot.episode == "episode 1/1"
        assert any(isinstance(n, LogEvent) and n.text == message for n in notices.items)
        assert session.discarded == 1 and session.saved == session.stopped == 0
        assert _signals(notices) == ["start", "failure"]

        session.refuse = True  # what fails next is told too
        backend.submit("start")
        notices.wait(lambda n: n == Signal("warning"))
        notices.wait_phase("operation refused; retry when ready", "start")

        backend.submit("start")
        notices.wait_phase("complete")
        assert _signals(notices) == ["start", "failure", "warning", "start", "end"]
        assert session.saved == session.stopped == 1
    finally:
        backend.shutdown()


@pytest.mark.parametrize(
    ("fields", "signals"),
    [
        ({"running": False, "ended": "interrupted", "stopped_by": "arm silent"}, 1),
        ({"state": "failed", "error": "out of memory"}, 1),
        # the operator asked for it; the status can say so before the answer comes
        ({"running": False, "ended": "stopped"}, 0),
        ({"running": False, "ended": "discarded"}, 0),
        ({"running": False, "ended": "released"}, 0),
    ],
)
def test_a_policy_that_stops_in_a_run_signals_a_failure(
    tmp_path, monkeypatch, fields, signals
):
    session = FakeSession(tmp_path)
    project = mock_project(tmp_path / ".roboloom")
    session.cfg = load_config(project / "config.yaml", options=["policy"])
    usual = session.status
    ended: list[int] = []  # the episodes it stopped in

    def status():
        nodes = usual()
        episode = session.episode_id
        nodes["policy"]["fields"].update(episode=episode, state="running", running=True)
        if episode in ended and session.stopped < episode:
            nodes["policy"]["fields"].update(fields)
        return nodes

    monkeypatch.setattr(session, "status", status)
    backend = SessionBackend(lambda: session)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        for episode in (1, 2):
            since = len(notices.items)
            _recording(notices, backend, "start task")
            _some_snapshots(notices)
            assert _signals(notices, since) == ["start"]
            ended.append(episode)
            _some_snapshots(notices)  # once, however long it lasts
            assert _signals(notices, since) == ["start", *["failure"] * signals]
            time.sleep(1.1)  # until another failure is not taken for the same
            assert session.stopped == episode - 1  # the operator ends the episode
            backend.submit("stop")
            notices.wait_phase("stopped: save or discard", "save", since=since)
            _ended(notices, backend, "save")
            expected = ["start", *["failure"] * signals, "end"]
            assert _signals(notices, since) == expected
    finally:
        backend.shutdown()


def test_home_details_include_per_follower_default_when_defaults_differ(tmp_path):
    from types import SimpleNamespace

    from roboloom.control.homing import HomeSpec, Pose
    from roboloom.ui.home import home_details
    from roboloom.ui.models import HomeOption, NodeSnapshot

    left_pose = Pose("left_ready", {"j1": 0.0})
    right_pose = Pose("right_ready", {"j2": 0.0})
    left_spec = HomeSpec(left_pose, max_speed=1.0, tolerance=0.1, timeout_s=5.0)
    right_spec = HomeSpec(right_pose, max_speed=1.0, tolerance=0.1, timeout_s=5.0)
    cfg = SimpleNamespace(
        controllers={
            "ctrl_left": SimpleNamespace(
                homes={"left": left_spec},
                source=None,
                nested=list,
                follower=SimpleNamespace(name="left"),
            ),
            "ctrl_right": SimpleNamespace(
                homes={"right": right_spec},
                source=None,
                nested=list,
                follower=SimpleNamespace(name="right"),
            ),
        },
        followers={
            "left": SimpleNamespace(joint_names=("j1",)),
            "right": SimpleNamespace(joint_names=("j2",)),
        },
    )
    followers = [
        NodeSnapshot(
            "left",
            "follower",
            fields={
                "home_estimates": {
                    "left_ready": {
                        "worst_joint": "j1",
                        "dist": 10.0,
                        "eta_s": 1.2,
                        "over_timeout": False,
                    }
                }
            },
        ),
        NodeSnapshot(
            "right",
            "follower",
            fields={
                "home_estimates": {
                    "right_ready": {
                        "worst_joint": "j2",
                        "dist": 25.0,
                        "eta_s": 3.4,
                        "over_timeout": True,
                    }
                }
            },
        ),
    ]
    status = {follower.name: {"fields": follower.fields} for follower in followers}
    options, moves = home_details(cfg, status)  # type: ignore[arg-type]
    assert options[0] == HomeOption(
        "",
        default=True,
        valid=True,
        worst_joint="j2",
        dist=25.0,
        eta_s=3.4,
        over_timeout=True,
    )
    assert [o.name for o in options[1:]] == ["left_ready", "right_ready"]
    assert all(not o.valid for o in options[1:])
    assert "left (1 joints)" in moves and "right (1 joints)" in moves
