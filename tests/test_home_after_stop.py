"""`home` and `teleop` right after a stop: they wait for the followers to confirm it, and
nothing moves while one of them has latched, hangs or still follows."""

from __future__ import annotations

import json
import queue
import threading
import time
from collections import deque
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
import yaml
from conftest import (
    FakeClock,
    dual_mock,
    make_fake_session,
    mock_project,
    run_session_node,
)
from test_homing import home_tree, status, write_pose
from test_operator_backends import Notices

import roboloom.runtime.session as session_module
from roboloom.config import load_config, parse_config
from roboloom.controllers.teleop import TeleopMode
from roboloom.core.protocol import Envelope
from roboloom.errors import Cancelled
from roboloom.runtime.flow import STATUS_SUFFIX
from roboloom.runtime.node import home_warning
from roboloom.runtime.session import Session, SessionError
from roboloom.ui.backend import RecordingPlan, SessionBackend
from roboloom.ui.models import Snapshot
from roboloom.ui.record import record

S = 1_000_000_000
FOLLOWS = {"armed": True, "mode": "ACTIVE"}
HOLDS = {"armed": False, "mode": "HOLD"}


def _dual_with_homes(tmp_path: Path) -> Path:
    """Two followers, each with its leader and a home pose 60 counts from the start."""
    path = dual_mock(tmp_path)
    nodes = path.parent / "nodes"
    names = [
        limit["name"]
        for limit in yaml.safe_load((nodes / "follower.yaml").read_text())["limits"]
    ]
    pose = {**dict.fromkeys(names, 2048), "torso_yaw": 2108}
    for follower, controller in (
        ("follower", "controller"),
        ("left", "left_controller"),
    ):
        saved = path.parent / "poses" / follower / "ready.yaml"
        saved.parent.mkdir(parents=True)
        write_pose(saved, pose, follower=follower)
        data = yaml.safe_load((nodes / f"{controller}.yaml").read_text())
        data["home"] = {
            "pose": f"../poses/{follower}/ready.yaml",
            "max_speed": 200,
            "tolerance": 30,
            "timeout_s": 20,
        }
        (nodes / f"{controller}.yaml").write_text(yaml.safe_dump(data))
    return path


# -- the session node decides ----------------------------------------------------------


@pytest.mark.parametrize("ended", ["stop", "discard", "stop_teleop"])
@pytest.mark.parametrize(
    ("left", "home", "teleop"),
    [
        (HOLDS, None, None),
        (FOLLOWS, "left is following", "already teleoperating"),
        (
            {"armed": False, "mode": "FAULT", "reason": "bus: gone"},
            "left latched FAULT (bus: gone): restart required",
            "left latched FAULT (bus: gone): restart required",
        ),
        # it hangs: its last status, from before the stop, gets old
        (None, "left: no recent follower status", "already teleoperating"),
    ],
)
def test_every_follower_confirms_a_stop_before_home_and_teleop(
    tmp_path, monkeypatch, ended, left, home, teleop
):
    cfg = load_config(_dual_with_homes(tmp_path))
    ready = {"state": "following", "worst_diff": 0, "tolerance": 100}
    first = [("follower", FOLLOWS), ("left", FOLLOWS)]
    later = [
        ("follower", HOLDS),
        ("left", left),
        ("controller", ready),
        ("left_controller", ready),
    ]
    statuses = iter([*first, *later])

    def events(node, now):
        if (item := next(statuses, None)) is None:  # after `quit`
            payload = {"command": "quit"}
            return "report", Envelope("report", "recorder", "b", 1, now, now, payload)
        name, fields = item
        if fields is None:
            return None, None
        payload = {"node": name, "level": "ok", "fields": fields}
        msg = Envelope("status", name, "b", 1, now, now, payload)
        return f"{name}{STATUS_SUFFIX}", msg

    sent, reports, _, _, _ = run_session_node(
        tmp_path,
        monkeypatch,
        [
            b"",
            b"",
            f"{ended}\nhome\nteleop\n".encode(),  # the last status: they follow
            b"",
            b"",
            b"",
            b"home\nteleop\nquit\n",
        ],
        cfg=cfg,
        events=events,
    )
    refused = [r["warning"] for r in reports if "warning" in r]
    # `stop` alone tells nothing about the followers: a status has to
    assert "follower is following" in refused[0]
    assert "already teleoperating" in refused[1]
    moves = [m["command"] for m in sent]
    if home is None:
        assert moves == [ended, "home", "teleop", "quit"] and len(refused) == 2
    else:  # neither follower gets the command
        assert moves == [ended, "quit"]
        assert refused[2].startswith(home) and refused[3].startswith(teleop)


def test_home_is_refused_when_a_follower_has_gone_quiet(tmp_path):
    cfg = load_config(_dual_with_homes(tmp_path))
    now = time.monotonic_ns()
    latest = {"follower": status(now, **HOLDS)}
    assert home_warning(cfg, latest, now) is None  # `left` has not reported yet
    latest["left"] = status(now - S, **HOLDS)
    assert home_warning(cfg, latest, now) is None
    latest["left"] = status(now - S - 1, **HOLDS)
    assert home_warning(cfg, latest, now) == (
        "left: no recent follower status; wait and retry home"
    )


# -- the session waits for the confirmation --------------------------------------------


def _session(
    tmp_path, monkeypatch, *followers, answer=None, refused=("home", "teleop")
):
    """A Session on a fake clock whose follower reports `followers`, one per look (the
    last one from then on); returns it, its clock and the commands it sent. `answer`: why
    the session node refuses the commands `refused`."""
    session = make_fake_session(tmp_path, cfg=parse_config(home_tree(tmp_path)))
    clock = FakeClock()
    turns = iter(range(200))

    # a wait without an end has to fail, not to fill the memory
    def sleep(seconds):
        clock.sleep(seconds)
        assert clock.now < 110

    def monotonic_ns():
        next(turns)
        return int(clock.now * S)

    monkeypatch.setattr(
        "roboloom.runtime.session.time",
        SimpleNamespace(
            monotonic=clock,
            monotonic_ns=monotonic_ns,
            sleep=sleep,
        ),
    )
    looks, sent = list(followers), []

    def look():
        fields = dict(looks.pop(0) if len(looks) > 1 else looks[0])
        t_ns = fields.pop("t_ns", int(clock.now * S))
        return {"nodes": {"follower": status(t_ns, **fields)}}

    def send(line, attempts=30):
        request = json.loads(line)
        sent.append((request["command"], clock.now))
        reply = {"id": request["id"], "command": request["command"], "ok": True}
        if answer is not None and request["command"] in refused:
            reply["warning"] = answer
        session.client.new_reports.return_value = [reply]

    session.client.status.side_effect = look
    session.client.send.side_effect = send
    return session, clock, sent


def _go(session, command):
    return session.begin_home() if command == "home" else session.teleop()


@pytest.mark.parametrize("ended", ["stop", "discard", "stop_teleop"])
@pytest.mark.parametrize("command", ["home", "teleop"])
def test_they_wait_until_the_followers_confirm_the_stop(
    tmp_path, monkeypatch, command, ended
):
    session, clock, sent = _session(tmp_path, monkeypatch, *[FOLLOWS] * 4, HOLDS)
    session.send(ended)
    stopped = clock.now
    result = _go(session, command)
    assert [c for c, _ in sent] == [ended, command]
    assert sent[1][1] == pytest.approx(stopped + 0.2)  # four looks, 0.05 s apart
    if command == "home":  # a status from before the move must not count as arrival
        assert result[0] == int(sent[1][1] * S)


@pytest.mark.parametrize("command", ["home", "teleop"])
def test_a_status_from_before_the_stop_confirms_nothing(tmp_path, monkeypatch, command):
    """After an episode of a moment it can be from before the start, when they held."""
    before = {**HOLDS, "t_ns": 49 * S}
    session, clock, sent = _session(
        tmp_path, monkeypatch, before, before, FOLLOWS, HOLDS
    )
    session.send("start", "task")
    session.send("stop")
    stopped = clock.now
    _go(session, command)
    assert sent[-1] == (command, pytest.approx(stopped + 0.15))


@pytest.mark.parametrize("command", ["home", "teleop"])
def test_they_do_not_wait_when_no_follower_has_to_confirm(
    tmp_path, monkeypatch, command
):
    session, clock, sent = _session(tmp_path, monkeypatch, HOLDS)
    began = clock.now
    session.send("stop")
    _go(session, command)
    assert clock.now == began and sent[-1][0] == command
    # an episode runs, e.g. a policy's: an intervention goes out at once
    session, clock, sent = _session(tmp_path, monkeypatch, FOLLOWS)
    session.send("stop")
    session.send("start", "task")
    _go(session, command)
    assert clock.now == began
    # so it does in one that was started from another terminal after the last stop
    session, clock, sent = _session(tmp_path, monkeypatch, FOLLOWS)
    session.send("stop")
    clock.sleep(5)
    _go(session, command)
    assert clock.now == began + 5 and sent[-1][0] == command


@pytest.mark.parametrize("last", [FOLLOWS, HOLDS])
@pytest.mark.parametrize("command", ["home", "teleop"])
def test_a_follower_that_never_confirms_is_refused_by_the_node(
    tmp_path, monkeypatch, command, last
):
    silent = {**last, "t_ns": 49 * S}  # its last status, from before the stop
    session, clock, sent = _session(
        tmp_path, monkeypatch, silent, answer="left: no recent follower status"
    )
    session.send("stop")
    began = clock.now
    with pytest.raises(SessionError, match="no recent follower status"):
        _go(session, command)
    assert sent[-1][0] == command
    assert 1.0 <= clock.now - began <= 1.1


@pytest.mark.parametrize("command", ["home", "teleop"])
def test_the_wait_ends_with_a_cancel_or_the_dataflow(tmp_path, monkeypatch, command):
    session, _, sent = _session(tmp_path, monkeypatch, FOLLOWS)
    session.send("stop")
    cancelled = threading.Event()
    look = session.client.status.side_effect

    def pressed():  # ESTOP on the operator screen, during the wait
        cancelled.set()
        return look()

    session.client.status.side_effect = pressed
    with session._cancellable(cancelled), pytest.raises(Cancelled):
        _go(session, command)

    def ended():
        session.process.poll.return_value = 1
        return look()

    session.client.status.side_effect = ended
    with pytest.raises(SessionError, match="the dataflow exited"):
        _go(session, command)
    assert [c for c, _ in sent] == ["stop"]


@pytest.mark.parametrize("command", ["home", "teleop"])
def test_a_refused_start_does_not_end_the_wait(tmp_path, monkeypatch, command):
    """The session node sent it to nobody, so the followers still have to stop."""
    session, clock, sent = _session(
        tmp_path,
        monkeypatch,
        *[FOLLOWS] * 4,
        HOLDS,
        answer="the stopped episode is neither saved nor discarded",
        refused=("start",),
    )
    session.send("stop")
    stopped = clock.now
    with pytest.raises(SessionError, match="neither saved nor discarded"):
        session.start("next")
    _go(session, command)
    assert [c for c, _ in sent] == ["stop", "start", command]
    assert sent[-1][1] == pytest.approx(stopped + 0.2)


def test_an_intervention_does_not_wait_for_a_refused_stop_teleop(tmp_path, monkeypatch):
    """During an episode the session node sends it to nobody."""
    session, clock, sent = _session(
        tmp_path,
        monkeypatch,
        FOLLOWS,
        answer="during an episode use stop",
        refused=("stop_teleop",),
    )
    session.send("start", "task")
    began = clock.now
    with pytest.raises(SessionError, match="during an episode"):
        session.stop_teleop()
    session.teleop()
    assert clock.now == began and sent[-1][0] == "teleop"


@pytest.mark.parametrize("command", ["start", "stop_teleop"])
def test_a_stop_from_another_thread_outlasts_a_refused_command(
    tmp_path, monkeypatch, command
):
    session, clock, sent = _session(tmp_path, monkeypatch, *[FOLLOWS] * 4, HOLDS)
    session.send("start", "task")

    def refused(ident):
        clock.sleep(0.01)
        session.send("stop")  # by another thread, while this one waits for the answer
        raise SessionError("refused", {"warning": "refused"})

    with monkeypatch.context() as patch, pytest.raises(SessionError, match="refused"):
        patch.setattr(session, "wait_report", refused)
        session.start("again") if command == "start" else session.stop_teleop()
    stopped = clock.now
    session.begin_home()
    assert sent[-1] == ("home", pytest.approx(stopped + 0.2))


# -- the key screen of the Python API: it reads the keys in the thread that waits --------


def _press(tmp_path, monkeypatch, *typed, policy=True, confirms=None, answer=None):
    """A Session just after a stop and its key screen, on which each of `typed` (seconds
    after the stop, key) is pressed. Its follower confirms the stop after `confirms` s."""
    session, clock, sent = _session(tmp_path, monkeypatch, FOLLOWS, answer=answer)
    session.send("stop")
    began, sent[:] = clock.now, []
    typed = deque(typed)

    def look():
        held = confirms is not None and clock.now >= began + confirms
        fields = status(int(clock.now * S), **HOLDS) if held else None
        return {"nodes": {"follower": fields or status(int(began * S) - 1, **FOLLOWS)}}

    def get_nowait():
        if not typed or clock.now < began + typed[0][0]:
            raise queue.Empty
        return typed.popleft()[1]

    keys = MagicMock()
    keys.__enter__.return_value = keys
    keys.__exit__.return_value = None
    keys.keys.get_nowait.side_effect = get_nowait
    session.client.status.side_effect = look
    session.screen = MagicMock()
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("roboloom.ui.record.KeyReader", lambda: keys)
    monkeypatch.setattr("roboloom.ui.record.time", session_module.time)
    monkeypatch.setattr("roboloom.ui.record.start_warning", lambda *_: None)
    if policy:  # with `teleop:`; else every controller follows the operator
        mode = TeleopMode(policy="controller")
        monkeypatch.setattr("roboloom.ui.record.teleop_mode", lambda _: mode)
    # when each command went out, in seconds after the stop
    return session, lambda: [(c, pytest.approx(at - began, abs=0.06)) for c, at in sent]


@pytest.mark.parametrize("confirms", [0.3, None])
@pytest.mark.parametrize(("key", "sent"), [("e", [("estop", 0.2)]), ("q", [])])
@pytest.mark.parametrize("command", ["home", "teleop"])
def test_quit_and_estop_act_before_the_command_is_sent(
    tmp_path, monkeypatch, command, key, sent, confirms
):
    typed = [(0, "t")] if command == "teleop" else []
    session, commands = _press(
        tmp_path, monkeypatch, *typed, (0.1, "x"), (0.2, key), confirms=confirms
    )
    with pytest.raises(Cancelled):
        record(session, "pick", 1, home=command == "home")
    assert commands() == sent


@pytest.mark.parametrize("command", ["home", "teleop"])
def test_the_key_screen_waits_once_for_a_silent_follower(
    tmp_path, monkeypatch, command
):
    """It reads the keys for the whole time, so the wait of `begin_home` and `teleop`
    must not follow with another second without them."""
    refused = "no recent follower status"
    typed = [(0, "t")] if command == "teleop" else []
    session, commands = _press(
        tmp_path, monkeypatch, *typed, (1.2, "q"), answer=refused
    )
    with pytest.raises(SessionError if command == "home" else Cancelled):
        record(session, "pick", 1, home=command == "home")
    assert commands() == [(command, 1.0)]


def test_other_keys_act_after_the_wait(tmp_path, monkeypatch):
    session, commands = _press(
        tmp_path, monkeypatch, (0, "t"), (0.1, "\r"), confirms=0.3
    )
    started = Mock(side_effect=Cancelled)
    monkeypatch.setattr(session, "record", started)
    with pytest.raises(Cancelled):
        record(session, "pick", 1)
    assert commands() == [("teleop", 0.3)] and started.called


@pytest.mark.parametrize("confirms", [0.3, None])
def test_estop_during_the_stop_of_teleop_before_home(tmp_path, monkeypatch, confirms):
    """Without a policy the screen ends teleoperation itself, then moves home. A follower
    that hangs does not hold up the key."""
    session, commands = _press(
        tmp_path, monkeypatch, (0.1, "e"), policy=False, confirms=confirms
    )
    with pytest.raises(Cancelled):
        record(session, "pick", 1, home=True)
    assert commands() == [("stop_teleop", 0), ("estop", 0.1)]


@pytest.mark.parametrize(("confirms", "homed"), [(1.4, 1.4), (None, 2.0)])
def test_the_key_screen_waits_two_seconds_for_the_end_of_teleop(
    tmp_path, monkeypatch, confirms, homed
):
    """As long as `stop_teleop()`: a follower that stalls for a moment ends no run."""
    session, commands = _press(tmp_path, monkeypatch, policy=False, confirms=confirms)
    monkeypatch.setattr(session, "home_waiting", Mock(side_effect=Cancelled))
    with pytest.raises(Cancelled):
        record(session, "pick", 1, home=True)
    assert commands() == [("stop_teleop", 0), ("home", homed)]


@pytest.mark.parametrize(("key", "sent"), [("e", ["home", "estop"]), ("q", ["home"])])
def test_quit_and_estop_do_not_wait_behind_a_key_held_down(
    tmp_path, monkeypatch, key, sent
):
    """While the arms move, one key acts per pass of 0.1 s."""
    held = [(0.5, "x")] * 30
    session, commands = _press(tmp_path, monkeypatch, *held, (0.5, key), confirms=0.3)
    clock = session_module.time.monotonic
    monkeypatch.setattr(session, "home_waiting", lambda _: ["follower"])
    began = clock()
    with pytest.raises(Cancelled, match="operator|emergency"):
        record(session, "pick", 1, home=True)
    assert [c for c, _ in commands()] == sent and clock() - began <= 0.7


# -- the dataflow ----------------------------------------------------------------------

BREAKABLE = '''
import time
from pathlib import Path

from roboloom.robots.rakuda2.follower import RakudaFollower


class Breakable(RakudaFollower):
    """Its bus does not answer while the file `hang` exists. Once `fault` exists, a read
    takes 0.4 s and raises, as when a device is gone; later ones raise at once."""

    declared_traits = RakudaFollower.declared_traits

    def open_bus(self, mock):
        bus = super().open_bus(mock)
        here, read, broken = Path(__file__).parent, bus.read_state, False

        def read_state():
            nonlocal broken
            while (here / "hang").exists():
                time.sleep(0.02)
            if (here / "fault").exists():
                if not broken:
                    broken = True
                    time.sleep(0.4)
                raise ConnectionError("no answer")
            return read()

        bus.read_state = read_state
        return bus
'''


def _break(path: Path, follower: str) -> None:
    (path.parent / "own_arm.py").write_text(BREAKABLE)
    node = path.parent / "nodes" / f"{follower}.yaml"
    data = yaml.safe_load(node.read_text())
    data["type"] = "own_arm:Breakable"
    node.write_text(yaml.safe_dump(data))


def _nothing_moves(session: Session, *names: str, seconds: float = 1.0) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        nodes = session.status()
        for name in names:
            fields = nodes[name]["fields"]
            assert not fields.get("armed") and "home_state" not in fields, fields
            assert fields.get("mode", "HOLD") == "HOLD", fields
        time.sleep(0.05)


@pytest.mark.e2e
@pytest.mark.parametrize(
    ("followers", "command"), [(2, "home"), (2, "teleop"), (1, "home")]
)
def test_nothing_moves_when_a_follower_faults_at_the_stop(tmp_path, followers, command):
    if followers == 2:
        path, broken, others = _dual_with_homes(tmp_path), "left", ("follower",)
    else:  # its leader has motors: it would drive home alone
        path = mock_project(tmp_path / ".roboloom") / "config.yaml"
        tree = home_tree(tmp_path)
        controller = path.parent / "nodes" / "controller.yaml"
        home = {"home": tree["controllers"]["controller"]["home"]}
        controller.write_text(controller.read_text() + yaml.safe_dump(home))
        broken, others = "follower", ("leader",)
    _break(path, broken)
    with Session.launch(path, mock=True, log_dir=tmp_path / "logs", screen=False) as s:
        s.wait_ready(30)
        s.start("pick")
        time.sleep(0.6)
        assert s.status()[broken]["fields"]["armed"]
        (path.parent / "fault").touch()
        s.stop()
        with pytest.raises(SessionError, match="latched FAULT|following|already tele"):
            _go(s, command)
        _nothing_moves(s, *others)
        assert s.status()[broken]["fields"]["mode"] == "FAULT"


@pytest.mark.e2e
def test_nothing_moves_while_a_follower_hangs_at_the_stop(tmp_path):
    path = _dual_with_homes(tmp_path)
    _break(path, "left")
    hang = path.parent / "hang"
    with Session.launch(path, mock=True, log_dir=tmp_path / "logs", screen=False) as s:
        s.wait_ready(30)
        s.start("pick")
        time.sleep(0.6)
        try:
            hang.touch()
            s.stop()
            for command, why in (("teleop", "already tele"), ("home", "left")):
                began = time.monotonic()
                with pytest.raises(SessionError, match=why):
                    _go(s, command)
                assert time.monotonic() - began < 2
                _nothing_moves(s, "follower", seconds=0.5)
        finally:
            hang.unlink()
        deadline = time.monotonic() + 10
        while s.status()["left"]["fields"]["armed"]:  # it takes the stop only now
            assert time.monotonic() < deadline
            time.sleep(0.05)
        s.home()
        for name in ("follower", "left"):
            assert s.status()[name]["fields"]["home_state"] == "reached"
        s.discard()


@pytest.mark.e2e
def test_home_after_an_episode_of_a_moment(tmp_path):
    """Start pressed by mistake: a follower tells the session node that it follows just
    before the stop, while the newest status here is still the one before the start."""
    path = _dual_with_homes(tmp_path)
    with Session.launch(path, mock=True, log_dir=tmp_path / "logs", screen=False) as s:
        for k in range(8):
            length = (0.0, 0.1, 0.2, 0.3)[k // 2]
            s.wait_ready(30)
            last = s.status()[("follower", "left")[k % 2]]["t_ns"] / S
            time.sleep((last - time.monotonic() - 0.04 - length) % 0.25)
            s.start("pick")
            time.sleep(length)
            s.stop()
            s.home()
            s.discard()


@pytest.mark.e2e
def test_the_operator_screen_moves_home_after_each_episode(tmp_path):
    """Automatically after a save, then with `h` and `t` outside an episode."""
    path = _dual_with_homes(tmp_path)
    backend = SessionBackend(
        lambda: Session.launch(
            path, mock=True, log_dir=tmp_path / "logs", screen=False
        ),
        mode="record",
        recording=RecordingPlan("pick", 0.5, 3, home=True),
    )
    notices = Notices()

    def shown(phase: str, *enabled: str, since: int = 0) -> None:
        notices.wait(
            lambda n: (
                isinstance(n, Snapshot)
                and n.phase == phase
                and set(enabled) <= {o.command for o in n.operations if o.enabled}
            ),
            timeout=40,
            since=since,
        )

    def moved(after: int) -> int:
        """When both followers' last move home began, once it began after `after`."""
        assert backend.session is not None
        nodes = backend.session.status()
        fields = [nodes[name]["fields"] for name in ("follower", "left")]
        assert all(f["home_state"] == "reached" for f in fields), fields
        began = min(f["home_since_ns"] for f in fields)
        assert began > after
        return began

    backend.start(notices)
    try:
        shown("confirm the first move home", "home")
        backend.submit("home")
        since, last = 0, 0
        for k in range(1, 4):
            shown(f"ready: episode {k}/3 (dataset episode {k - 1})", "start")
            last = moved(last)
            since = len(notices.items)
            backend.submit("start")
        shown("complete", "home", since=since)
        since = len(notices.items)
        backend.submit("home")
        shown("ready: episode 4 (3 planned) (dataset episode 3)", "teleop", since=since)
        last = moved(last)
        since = len(notices.items)
        backend.submit("teleop")
        shown(
            "teleoperating: the followers follow the input (nothing recorded)",
            "stop_teleop",
            since=since,
        )
        since = len(notices.items)
        backend.submit("stop_teleop")
        shown("ready", "home", since=since)
        since = len(notices.items)
        backend.submit("home")
        shown("ready: episode 4 (3 planned) (dataset episode 3)", "start", since=since)
        moved(last)
    finally:
        backend.shutdown()
    assert not backend.failure
