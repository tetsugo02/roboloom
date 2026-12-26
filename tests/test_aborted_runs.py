"""Runs that ended early (ESTOP, FAULT, a policy that raised, ...): their rows are dropped
as before, their outcome is kept in `meta/roboloom_aborted.jsonl`."""

from __future__ import annotations

import json
import math
import queue
import sys
import time
from collections import deque
from pathlib import Path
from unittest.mock import Mock

import pytest
from conftest import make_fake_session, run_session_node
from test_background_save import S, _node
from test_episode_records import _stopped
from test_operator_backends import FakeSession, Notices, ready
from test_policy_observation import Recorder, _controller, _run
from test_video_codec import _cfg

from roboloom.cli import main
from roboloom.errors import Cancelled
from roboloom.recording import EpisodeRecorder, episodes
from roboloom.recording.check import check_dataset
from roboloom.runtime.node import parse_command
from roboloom.runtime.session import EpisodeFailed, SessionError, _NodeFailed
from roboloom.ui.backend import RecordingPlan, SessionBackend
from roboloom.ui.models import LogEvent, Snapshot
from roboloom.ui.record import record

CAUSE = {"ended": "fault", "node": "follower", "reason": "follower is FAULT (jump)"}
FAULT = {"follower": {"fields": {"mode": "FAULT", "reason": "jump"}}}


# -- the file ---------------------------------------------------------------------------


def test_an_aborted_run_is_one_line_in_a_file_of_its_own(tmp_path):
    assert episodes.read_aborted(tmp_path) == []
    assert episodes.aborted_summary(tmp_path) is None
    status = {"policy": {"state": "failed", "infer_max_ms": 41.5}}
    written = episodes.aborted(
        tmp_path,
        "policy",
        "pick",
        132,
        node="policy",
        reason="out of memory",
        controllers=status,
        fields={"object": "cup", "gone": None},
    )
    assert list(written) == [
        "aborted",
        "ended",
        "node",
        "reason",
        "task",
        "frames",
        "controllers",
        "fields",
    ]
    assert written["frames"] == 132 and written["controllers"] == status
    assert written["fields"] == {"object": "cup"}
    plain = episodes.aborted(tmp_path, "estop", "pick", 0)
    assert "fields" not in plain and "controllers" not in plain
    with open(tmp_path / episodes.ABORTED, "a") as out:
        out.write('["not a run"]\n{"aborted": "2026-12-24T1')  # cut off by a crash
    assert episodes.read_aborted(tmp_path) == [written, plain]
    episodes.aborted(tmp_path, "estop", "pick", 3)  # not glued to the cut line
    assert len(episodes.read_aborted(tmp_path)) == 3
    assert episodes.aborted_summary(tmp_path) == (
        "aborted: 3 runs ended early and were not saved (2 estop, 1 policy)"
    )
    # readers of the episode records see nothing of it
    assert not (tmp_path / episodes.EPISODES).exists()
    assert not any("episode" in entry for entry in episodes.read_aborted(tmp_path))
    with pytest.raises(ValueError, match="ended must be one of estop, fault, .* not"):
        episodes.aborted(tmp_path, "tired", "pick", 3)


def test_check_dataset_counts_the_aborted_runs_only_when_there_are_some(
    tmp_path, capsys
):
    cfg = _cfg(tmp_path)
    recorder = EpisodeRecorder(cfg, **cfg.recorder)
    recorder.open_dataset()
    root = Path(cfg.output)
    line = "aborted: 1 run ended early and was not saved (1 fault)"
    episodes.aborted(root, "fault", "pick", 5)  # before any episode was saved
    checked = check_dataset(root)
    assert checked.ok and checked.summary[-1] == line
    (root / episodes.ABORTED).unlink()
    _stopped(recorder, S)
    recorder.save("success")
    recorder.close()
    before = check_dataset(root).describe()
    assert "aborted" not in before
    episodes.aborted(root, "fault", "pick", 5)
    main(["check-dataset", str(root)])
    out = capsys.readouterr().out
    assert out.replace(f"{line}\n", "") == before + "\n" and line in out


# -- through the session node and the recorder ------------------------------------------


def test_a_discard_passes_what_aborted_the_run():
    sent = {"id": 4, "command": "discard", "aborted": CAUSE, "fields": {"a": 1}}
    assert parse_command(json.dumps(sent)) == {**sent, "task": ""}
    for other in ("estop", ["estop"], None, {}):
        request = parse_command(json.dumps({**sent, "aborted": other}))
        assert "aborted" not in request
    assert parse_command("discard") == {"command": "discard", "task": ""}


def test_the_session_node_adds_the_controllers_and_never_refuses(tmp_path, monkeypatch):
    def line(request: dict) -> bytes:
        return json.dumps(request).encode() + b"\n"

    sent, reports, _, _, _ = run_session_node(
        tmp_path,
        monkeypatch,
        [
            line({"id": 1, "command": "discard", "aborted": CAUSE}),
            # what cannot be recorded must still stop the robot
            line({"id": 2, "command": "discard", "aborted": {"ended": "x"}}),
            line({"command": "discard", "aborted": CAUSE, "fields": {"a": math.nan}}),
            line({"command": "discard", "aborted": CAUSE, "fields": {"a": [1]}}),
            line({"command": "discard", "aborted": {"ended": ["estop"]}}),
            b"discard\n",
            b"quit\n",
        ],
    )
    assert [m["command"] for m in sent] == [*["discard"] * 6, "quit"]
    assert sent[0]["aborted"] == CAUSE and sent[0]["controllers"] == {}
    assert not any("aborted" in m for m in sent[1:5])
    assert sent[5] == {"command": "discard", "task": ""}  # as before
    assert reports == []


@pytest.mark.parametrize("background", [True, False])
def test_the_recorder_keeps_the_outcome_and_drops_the_rows(
    tmp_path, monkeypatch, background
):
    cfg = _cfg(tmp_path)
    cfg.recorder["background_save"] = background
    root = Path(cfg.output)
    status = {"policy": {"state": "failed", "error": "out of memory"}}

    def run(command, receive):
        def discard(ident, **extra):
            command("discard", id=ident, **extra)
            assert receive("report", command="discard", id=ident)["ok"]

        discard(1, aborted=CAUSE)  # no episode is open: nothing ended early
        assert episodes.read_aborted(root) == []

        command("start", task="pick", id=2)
        assert receive("report", command="start", id=2)["ok"]
        rows = receive("status", state="recording")["fields"]["rows"]
        discard(3, aborted=CAUSE, controllers=status, fields={"object": "cup"})
        (entry,) = episodes.read_aborted(root)
        assert {k: entry[k] for k in CAUSE} == CAUSE and entry["task"] == "pick"
        assert entry["frames"] >= rows and entry["controllers"] == status
        assert entry["fields"] == {"object": "cup"}

        # stopped before it was dropped: its rows; then what is not an aborted run
        for ident, extra in ((4, {"aborted": CAUSE}), (5, {}), (6, None)):
            command("start", task="pick", id=ident)
            assert receive("report", command="start", id=ident)["ok"]
            receive("status", state="recording")
            command("stop", id=ident)
            stopped = receive("report", command="stop", id=ident)["metrics"]["rows"]
            if extra is None:  # what cannot be recorded is dropped all the same
                extra = {"aborted": {"ended": "tired"}}
            discard(ident, **extra)
            if ident == 4:
                assert episodes.read_aborted(root)[-1]["frames"] == stopped > 0

        # accepted for saving, then a cleanup that comes too late: not counted twice
        command("start", task="pick", id=7)
        assert receive("report", command="start", id=7)["ok"]
        receive("status", state="recording")
        command("stop", id=7)
        assert receive("report", command="stop", id=7)["ok"]
        command("save", id=7)
        assert receive("report", command="save", id=7)
        if background:
            command("discard", id=8, aborted=CAUSE)
            assert receive("report", command="discard", id=8)["ok"]

    _node(monkeypatch, cfg, run)
    assert len(episodes.read_aborted(root)) == 2
    assert list(episodes.read(root)) == [0]
    assert check_dataset(root).ok


# -- Session.discard --------------------------------------------------------------------


def _answering(tmp_path, monkeypatch, cfg=None, nodes=None):
    """A session whose nodes answer every command; returns it and the commands sent."""
    session = make_fake_session(tmp_path, cfg)
    monkeypatch.setattr(session, "wait_ready", lambda *a, **kw: None)
    session.client.status.return_value = {"nodes": nodes or {}}
    sent: list[dict] = []
    reports: deque[dict] = deque()

    def send(line, attempts=30):
        sent.append(json.loads(line))
        reports.append({**sent[-1], "ok": True, "episodes": 1})

    def new_reports():
        batch = list(reports)
        reports.clear()
        return batch

    session.client.send.side_effect = send
    session.client.new_reports.side_effect = new_reports
    return session, sent


def test_discard_takes_what_aborted_the_run(tmp_path, monkeypatch):
    session, sent = _answering(tmp_path, monkeypatch)
    session.discard()
    assert set(sent[-1]) == {"id", "command", "task"}  # as before
    session.discard(aborted={"ended": "policy"})
    assert sent[-1]["aborted"] == {"ended": "policy", "node": "", "reason": ""}
    # one write into the FIFO is whole only up to 4096 bytes
    fields = {"object": "あ" * 300}
    session.discard(
        aborted={"ended": "node", "node": "n", "reason": "故障 " * 3000}, fields=fields
    )
    assert len(json.dumps(sent[-1])) < 4096
    assert sent[-1]["aborted"]["reason"].startswith("故障 故障")


@pytest.mark.parametrize(
    ("aborted", "fields", "error", "says"),
    [
        ({"ended": "tired"}, None, ValueError, "ended must be one of"),
        ({"ended": "policy"}, {"force": math.nan}, ValueError, "field force: "),
        ("fault", None, AttributeError, "get"),
    ],
)
def test_a_discard_that_cannot_be_recorded_still_stops_the_robot(
    tmp_path, monkeypatch, aborted, fields, error, says
):
    session, sent = _answering(tmp_path, monkeypatch)
    session.start("pick")
    with pytest.raises(error, match=says):
        session.discard(aborted=aborted, fields=fields)
    assert set(sent[-1]) == {"id", "command", "task"}
    assert sent[-1]["command"] == "discard" and session._episode is None


# -- Session.record ---------------------------------------------------------------------


def _policy(**fields):
    return {"policy": {"fields": {"episode": 1, "running": False, **fields}}}


@pytest.mark.parametrize(
    ("nodes", "ended", "node"),
    [
        (
            _policy(ended="failed", state="failed", error="boom", step=1),
            "policy",
            "policy",
        ),
        (_policy(ended="shutdown"), "policy", "policy"),
        # a policy also stops on ESTOP: at once, before the follower's status says so
        (_policy(ended="estop"), "estop", ""),
        (_policy(ended="released"), "interrupt", ""),
        (
            _policy(ended="interrupted", stopped_by="follower ESTOP"),
            "estop",
            "follower",
        ),
        (
            _policy(ended="interrupted", stopped_by="follower FAULT"),
            "fault",
            "follower",
        ),
        (
            _policy(ended="interrupted", stopped_by="follower silent"),
            "node",
            "follower",
        ),
        ({**_policy(ended="failed", error="boom"), **FAULT}, "fault", "follower"),
        # of the policy's own status only `state` is there
        ({"policy": {"fields": {"state": "failed"}}, **FAULT}, "fault", "follower"),
        # stopped before the policy's first action
        (_policy(ended="estop", step=0), "estop", ""),
        ({"follower": {"fields": {"mode": "ESTOP"}}}, "estop", "follower"),
        (FAULT, "fault", "follower"),
    ],
)
def test_record_says_what_aborted_the_run(tmp_path, monkeypatch, nodes, ended, node):
    cfg, _ = _controller(tmp_path)
    session, sent = _answering(tmp_path, monkeypatch, cfg, nodes)
    with pytest.raises(EpisodeFailed) as failed:
        session.record("pick", 2, tick_s=0, fields={"object": "cup"})
    assert (failed.value.ended, failed.value.node) == (ended, node)
    assert [m["command"] for m in sent] == ["start", "discard"]
    cause = {"ended": ended, "node": node, "reason": str(failed.value)}
    assert sent[-1]["aborted"] == cause and sent[-1]["fields"] == {"object": "cup"}


def test_a_failed_controller_that_is_no_policy_is_named(tmp_path, monkeypatch):
    nodes = {"controller": {"fields": {"state": "failed", "error": "no solution"}}}
    session, sent = _answering(tmp_path, monkeypatch, nodes=nodes)
    with pytest.raises(EpisodeFailed, match="no solution"):
        session.record("pick", 2, tick_s=0, fields=lambda ep: {"rows": ep.frames})
    assert sent[-1]["aborted"]["ended"] == "controller"
    assert "fields" not in sent[-1]  # its function needs a stopped episode


@pytest.mark.parametrize(
    "status",
    [
        {"ended": "refused", "step": 0},
        # it refuses where it first sees the robot: in its first `infer`
        {"ended": "failed", "state": "failed", "step": 0},
    ],
)
def test_a_start_the_policy_refused_was_no_run(tmp_path, monkeypatch, status):
    cfg, _ = _controller(tmp_path)
    nodes = _policy(**status, error="not at the start pose")
    session, sent = _answering(tmp_path, monkeypatch, cfg, nodes)
    with pytest.raises(EpisodeFailed, match="not at the start pose") as failed:
        session.record("pick", 2, tick_s=0)
    assert (failed.value.ended, failed.value.node) == ("", "policy")
    assert sent[-1]["command"] == "discard" and "aborted" not in sent[-1]


def test_a_policy_says_that_it_failed_before_its_first_action(tmp_path):
    # the status `Session` tells a refused start by, from the controller itself
    _, controller = _controller(tmp_path)
    controller.policy = Recorder()
    controller.start("pick", episode_id=1)
    controller.fail("RuntimeError: not at the start pose")
    status = controller.status()
    assert (status["ended"], status["step"]) == ("failed", 0)
    controller.start("pick", episode_id=2)
    _run(controller, 1)
    controller.fail("RuntimeError: out of memory")
    assert controller.status()["step"] > 0


def test_record_counts_a_failed_node_estop_and_ctrl_c(tmp_path, monkeypatch):
    session, sent = _answering(tmp_path, monkeypatch)

    def tick(action):
        def run(_status):
            action()

        return run

    def stop_and_leave():
        session.estop()
        raise Cancelled("emergency stop")

    # the UI thread's key (ui.record) sends ESTOP and leaves
    with pytest.raises(Cancelled):
        session.record("pick", 2, on_tick=tick(stop_and_leave))
    assert [m["command"] for m in sent] == ["start", "estop", "discard"]
    assert sent[-1]["aborted"]["ended"] == "estop"

    session, sent = _answering(tmp_path, monkeypatch)
    with pytest.raises(KeyboardInterrupt):
        session.record("pick", 2, on_tick=Mock(side_effect=KeyboardInterrupt))
    assert [m["command"] for m in sent] == ["start", "estop", "discard"]
    assert sent[-1]["aborted"]["ended"] == "interrupt"

    session, sent = _answering(tmp_path, monkeypatch)
    lines = "node exited with error: node_id=leader\nBusError: no answer\n"
    with pytest.raises(SessionError, match="leader failed"):
        session.record(
            "pick", 2, tick_s=0, on_tick=lambda _: session.log_path.write_text(lines)
        )
    aborted = sent[-1]["aborted"]
    assert (aborted["ended"], aborted["node"]) == ("node", "leader")
    assert "BusError: no answer" in aborted["reason"]
    assert str(session.log_path) not in aborted["reason"]  # a path of this machine


def test_what_the_caller_ends_is_no_aborted_run(tmp_path, monkeypatch):
    session, sent = _answering(tmp_path, monkeypatch)

    def discarded(error=None, **kwargs) -> bool:
        sent.clear()
        if error is None:
            session.record("pick", 0, **kwargs)
        else:
            with pytest.raises(error):
                session.record("pick", 1, **{"tick_s": 0, **kwargs})
        assert sent[-1]["command"] == "discard"
        return "aborted" not in sent[-1]

    assert discarded(keep=lambda ep: False)
    assert discarded(Cancelled, on_tick=Mock(side_effect=Cancelled("quit")))
    assert discarded(RuntimeError, on_tick=Mock(side_effect=RuntimeError("bug")))
    # raised by the script itself
    assert discarded(EpisodeFailed, on_tick=Mock(side_effect=EpisodeFailed("no")))
    # the run had ended: only its verdict was missing
    late = Mock(side_effect=KeyboardInterrupt)
    sent.clear()
    with pytest.raises(KeyboardInterrupt):
        session.record("pick", 0, label=late)
    assert sent[-1]["command"] == "discard" and "aborted" not in sent[-1]


def test_a_run_nobody_saves_is_not_counted(tmp_path, monkeypatch, capsys):
    session, sent = _answering(tmp_path, monkeypatch, nodes=FAULT)
    with pytest.raises(EpisodeFailed):
        session.record("pick", 2, tick_s=0, saves=False)
    assert "aborted" not in sent[-1]
    # `infer --plain` without a task, and with one
    for saves in (False, True):
        with pytest.raises(EpisodeFailed):
            record(session, "pick", 2, keep=lambda _, saves=saves: saves, saves=saves)
        assert sent[-1]["command"] == "discard" and ("aborted" in sent[-1]) == saves


@pytest.mark.parametrize(("key", "ended"), [("e", "estop"), ("q", None)])
def test_the_keys_of_the_session_screen(tmp_path, monkeypatch, key, ended):
    session, sent = _answering(tmp_path, monkeypatch)
    session.screen = Mock()
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("roboloom.ui.record.start_warning", lambda *_: None)
    keys = Mock()
    keys.__enter__ = lambda _: keys
    keys.__exit__ = lambda *_: None
    keys.keys.get_nowait.side_effect = ["\r", queue.Empty, key]
    monkeypatch.setattr("roboloom.ui.record.KeyReader", lambda: keys)
    with pytest.raises(Cancelled):
        record(session, "pick", 2)
    assert sent[-1]["command"] == "discard"
    assert sent[-1].get("aborted", {}).get("ended") == ended


# -- the operator screen ----------------------------------------------------------------


def _screen(tmp_path, *, save=True):
    session = FakeSession(tmp_path)
    plan = RecordingPlan("task", 30, save=save)
    backend = SessionBackend(lambda: session, mode="infer", recording=plan)
    notices = Notices()
    backend.start(notices)
    notices.wait(ready)
    backend.submit("start")
    notices.wait(lambda n: isinstance(n, Snapshot) and n.state == "recording")
    return session, backend, notices


@pytest.mark.parametrize("save", [True, False])
def test_the_screen_counts_a_follower_that_latched(tmp_path, monkeypatch, save):
    session, backend, notices = _screen(tmp_path, save=save)
    usual = session.status

    def status():
        nodes = usual()
        nodes["follower"]["fields"].update(mode="FAULT", reason="jump")
        return nodes

    try:
        monkeypatch.setattr(session, "status", status)
        notices.wait(lambda n: isinstance(n, LogEvent) and "is FAULT" in n.text)
        assert session.aborted == [CAUSE if save else None]
    finally:
        backend.shutdown()


@pytest.mark.parametrize(
    ("end", "ended"),
    [
        (SessionBackend.emergency, "estop"),
        (lambda backend: backend.request_close("hold"), None),
        (lambda backend: backend.submit("discard"), None),
    ],
)
def test_the_screen_counts_estop_but_not_quit_or_discard(tmp_path, end, ended):
    session, backend, _ = _screen(tmp_path)
    session.client.confirm = False  # the follower's status does not say ESTOP yet
    try:
        end(backend)
        deadline = time.monotonic() + 5
        while not session.aborted and time.monotonic() < deadline:
            time.sleep(0.01)
        (aborted,) = session.aborted
        assert (aborted or {}).get("ended") == ended
        assert session.saved == 0
    finally:
        backend.shutdown()


@pytest.mark.parametrize("discard", [False, True])
def test_a_node_that_fails_while_the_run_is_stopped(tmp_path, monkeypatch, discard):
    session, backend, notices = _screen(tmp_path)

    def stop():
        raise _NodeFailed("camera failed", session.log_path, [], "camera")

    monkeypatch.setattr(session, "stop", stop)
    try:
        # Stop: the run was cut short. Discard: the operator was repeating it anyway
        backend.submit("discard" if discard else "stop")
        notices.wait(lambda n: isinstance(n, LogEvent) and "camera failed" in n.text)
        cause = {"ended": "node", "node": "camera", "reason": "camera failed"}
        assert session.aborted == [None if discard else cause]
    finally:
        backend.shutdown()


def test_an_estop_while_saving_does_not_count_a_run_that_had_ended(tmp_path):
    session = FakeSession(tmp_path)
    session.save_gate.clear()
    plan = RecordingPlan("task", 0.01)
    backend = SessionBackend(lambda: session, mode="infer", recording=plan)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        backend.submit("start")
        notices.wait(lambda n: isinstance(n, Snapshot) and n.phase == "saving")
        backend.emergency()
        notices.wait(lambda n: isinstance(n, Snapshot) and n.phase == "cancelled")
        assert session.aborted == [None] and session.saved == 0
    finally:
        session.save_gate.set()
        backend.shutdown()


def test_an_estop_after_the_run_does_not_count_it(tmp_path):
    session = FakeSession(tmp_path)
    plan = RecordingPlan("task", 0.01, confirm=True)
    backend = SessionBackend(lambda: session, mode="infer", recording=plan)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        backend.submit("start")
        notices.wait_phase("stopped: save or discard (episode 1/1)", "discard")
        backend.emergency()
        notices.wait(lambda n: isinstance(n, LogEvent) and "ESTOP sent" in n.text)
        backend.submit("discard")
        notices.wait_phase("ESTOP: restart required")
        assert session.aborted == [None]
    finally:
        backend.shutdown()
