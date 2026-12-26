"""A policy server that goes away: the run notices, connects again and goes on (#126)."""

from __future__ import annotations

import contextlib
import json
import os
import socket
import subprocess
import sys
import threading
import time
from multiprocessing import AuthenticationError
from multiprocessing.connection import Listener
from pathlib import Path

import numpy as np
import pytest
import yaml
from conftest import make_fake_session, mock_project
from test_policy_observation import PERIOD_NS, Recorder, _controller
from test_policy_reload import IDLE
from test_policy_remote import KEY, NODE, Echo, _free_address
from test_policy_takeover import OPTIONS, _state
from test_policy_takeover import _project as _teleop_project

from roboloom.config import load_config
from roboloom.core.protocol import Publisher
from roboloom.hooks import Hook
from roboloom.policy import remote as R
from roboloom.runtime import node as runtime
from roboloom.runtime.session import (
    EpisodeFailed,
    EpisodeResult,
    Session,
    SessionError,
)
from roboloom.ui.backend import RecordingPlan, SessionBackend
from roboloom.ui.models import Snapshot
from roboloom.ui.render import RENDERERS

S = 1_000_000_000
LOST = "policy server {}: the connection is lost"


class Served(Echo):
    """What the server holds; `asked` is its options()."""

    def __init__(self, events=False, step=False, refuse="", name="a", **asked):
        super().__init__()
        self.asked, self.refuse, self.name = asked, refuse, name
        self.seen_events: list[str] = []
        self.offered = [Offered(self, step)] if events or step else []

    def options(self) -> dict:
        return self.asked

    def bind(self, spec) -> None:
        super().bind(spec)
        if self.refuse:
            raise ValueError(self.refuse)

    def hooks(self):
        return self.offered

    def describe(self) -> dict:
        return {"checkpoint": self.name}


class Offered(Hook):
    def __init__(self, policy: Served, step: bool):
        self.policy = policy
        if step:
            self.step = lambda action, ctx: action

    def on_event(self, event) -> None:
        self.policy.seen_events.append(event.kind)


class Local(Hook):
    """A hook of the policy node itself: it has nothing to do with the server."""

    made: list[Local] = []  # noqa: RUF012 - emptied by each test

    def __init__(self):
        self.closed = 0
        Local.made.append(self)

    def on_event(self, event) -> None:
        pass

    def close(self) -> None:
        self.closed += 1


class Server:
    """A policy server on a thread. `kill` ends its connections as the death of its
    process does (closing them from another thread would not wake their readers)."""

    def __init__(self, address: str, policy, key: str = KEY):
        self.address, self.policy, self.gone = address, policy, False
        self.listener = Listener(R._address(address), authkey=key.encode())
        self.connections: list = []
        self.busy = threading.Lock()
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while not self.gone:
            try:
                connection = self.listener.accept()
            except (AuthenticationError, EOFError, OSError):
                continue
            self.connections.append(connection)
            threading.Thread(
                target=R._serve_connection,
                args=(self.policy, connection, self.busy),
                daemon=True,
            ).start()

    def kill(self) -> None:
        if self.gone:
            return
        self.gone = True
        for end in (*self.connections, self.listener._listener._socket):
            with (
                contextlib.suppress(OSError),
                socket.socket(fileno=os.dup(end.fileno())) as same,
            ):
                same.shutdown(socket.SHUT_RDWR)
        self.listener.close()


@pytest.fixture
def servers(monkeypatch):
    """`servers(policy)` starts a server on the test's address."""
    monkeypatch.setenv(R.AUTHKEY_ENV, KEY)
    monkeypatch.setattr("roboloom.controllers.policy_link.RETRY_S", 0.01, raising=False)
    Local.made = []
    address, started = _free_address(), []

    def start(policy, key: str = KEY) -> Server:
        started.append(Server(address, policy, key))
        return started[-1]

    start.address = address
    yield start
    for server in started:
        server.kill()


@pytest.fixture
def connected(servers, tmp_path):
    """`connected(policy, **yaml)`: a controller connected to a server of `policy`."""
    controllers = []

    def make(policy, factory="my_lab:load", **settings):
        server = servers(policy)
        _, controller = _controller(
            tmp_path,
            backend="server",
            server={"address": servers.address, "timeout_s": 5},
            factory=factory,
            **settings,
        )
        controller.load()
        controllers.append(controller)
        return server, controller

    yield make
    for controller in controllers:
        controller.shutdown()
        controller.policy.close()


def _until(controller, state: str, error: str = "", seconds: float = 5.0) -> dict:
    """Let the controller watch its connection, as the node's loop does."""
    deadline = time.monotonic() + seconds
    while True:
        controller.poll_link()
        status = controller.status()
        if status["state"] == state and error in status.get("error", ""):
            return status
        assert time.monotonic() < deadline, status
        time.sleep(0.001)


def _step(controller, k: int = 0) -> list[float]:
    t = S + k * PERIOD_NS
    pose = [2048.0] * len(controller.names)
    controller.observe("follower", _state(t, pose, pose))
    return list(controller.tick(t)["follower"].payload["positions"])


# -- the connection ----------------------------------------------------------------


def test_a_lost_connection_is_noticed_without_a_call(servers):
    server = servers(Served())
    client = R.connect(servers.address)
    assert client.check() and not client.lost
    server.kill()
    deadline = time.monotonic() + 5
    while client.check():
        assert time.monotonic() < deadline
    assert client.lost == LOST.format(servers.address)
    for _ in range(2):  # the same every time, not EOFError and then BrokenPipeError
        with pytest.raises(ConnectionError, match="the connection is lost"):
            client.infer({"observation.state": np.zeros(2)})


@pytest.mark.parametrize("method", ["send_bytes", "poll", "recv_bytes"])
@pytest.mark.parametrize(
    "error",
    [
        EOFError(),
        BrokenPipeError(32, "Broken pipe"),
        ConnectionResetError(104, "Connection reset by peer"),
        OSError("got end of file during message"),  # a server that died while sending
        TimeoutError(110, "Connection timed out"),  # of the network, not of the call
    ],
)
def test_every_error_of_the_socket_means_that_the_connection_is_lost(
    servers, method, error
):
    servers(Served())
    client = R.connect(servers.address)

    class Broken:
        closed = False

        def __getattr__(self, name):
            def call(*_):
                if name == method:
                    raise error
                return name == "poll"

            return call

        def close(self):
            self.closed = True

    client.connection.close()
    client.connection = broken = Broken()
    with pytest.raises(ConnectionError, match="the connection is lost") as raised:
        client.reset()
    assert raised.value.__cause__ is error and broken.closed


def test_starting_the_server_as_a_module_does_not_warn():
    # it does when anything `import roboloom` loads has imported the module already
    command = [sys.executable, "-W", "error", "-m", "roboloom.policy.remote", "--help"]
    done = subprocess.run(command, capture_output=True, text=True, check=False)
    assert done.returncode == 0 and "Serve a policy" in done.stdout, done.stderr


def test_a_slow_answer_does_not_lose_the_connection(servers):
    go = threading.Event()

    class Slow(Served):
        def infer(self, observation):
            if observation["task"] == "slow":
                assert go.wait(5)
            return super().infer(observation)

    servers(Slow())
    client = R.connect(servers.address, timeout_s=0.05)
    with pytest.raises(TimeoutError, match="no answer to infer"):
        client.infer({"observation.state": np.zeros(2), "task": "slow"})
    assert client.check() and not client.lost
    client.timeout_s = 5.0
    go.set()
    deadline = time.monotonic() + 5
    while not client.connection.poll(0):
        assert time.monotonic() < deadline
    assert client.check()
    assert not client.connection.poll(0)  # the late answer is dropped
    answer = client.infer({"observation.state": np.ones(2), "task": ""})
    assert answer.tolist() == [2.0, 2.0]
    client.close()


def test_the_check_does_not_wait_for_a_call_of_another_thread(servers):
    client = R.connect(servers(Served()).address)
    with client.lock:  # an inference on its worker thread
        began = time.monotonic()
        assert client.check()
        assert time.monotonic() - began < 0.1
    client.close()


# -- the controller ----------------------------------------------------------------


@pytest.mark.parametrize("factory", ["my_lab:load", "roboloom.policy.remote:connect"])
def test_the_next_episode_runs_on_the_server_that_is_back(
    servers, connected, tmp_path, factory
):
    first, second = Served(True, action_horizon=2), Served(True, action_horizon=2)
    second.name = "b"
    server, controller = connected(
        first, hooks=[{"factory": "test_policy_reconnect:Local", "name": "local"}]
    )
    if factory != "my_lab:load":  # the older form: the factory connects
        controller.shutdown()
        controller.policy.close()
        _, controller = _controller(
            tmp_path / "older",
            factory=factory,
            kwargs={"address": servers.address},
            hooks=[{"factory": "test_policy_reconnect:Local", "name": "local"}],
        )
        controller.load()
    policy, hooks = controller.policy, controller.hooks
    controller.start("one", episode_id=1)
    _step(controller)
    controller.stop()
    before = controller.status()
    deadline = time.monotonic() + 5
    while first.seen_events != ["episode_started", "episode_ended"]:
        assert time.monotonic() < deadline

    server.kill()
    status = _until(controller, "disconnected")
    assert status["error"] == LOST.format(servers.address) + "; connecting again"
    with pytest.raises(RuntimeError, match="the connection is lost"):
        controller.start("two", episode_id=2)
    assert not controller.running and controller.hooks.entries[0].stats.errors == 0

    servers(second)
    status = _until(controller, "ready")
    assert "error" not in status
    # what is saved now is the first episode: its numbers and its policy are still there
    assert controller.policy is policy and controller.hooks is hooks
    assert [hook.closed for hook in Local.made[-1:]] == [0]
    assert status["infer_ms"] == before["infer_ms"]
    assert status["policy"]["describe"] == {"checkpoint": "a"}
    assert "reconnected" not in status
    controller.episode_policy = {}  # the policy node, on `save` or `discard`
    status = controller.status()
    assert status["policy"]["describe"] == {"checkpoint": "b"}
    assert status["reconnected"] == {"checkpoint": "b"}
    assert status["policy"]["server"]["address"] == servers.address

    assert second.spec == first.spec and second.spec is not None
    controller.start("two", episode_id=2)
    assert "reconnected" not in controller.status()
    assert "infer_ms" not in controller.status()  # those were the first server's
    _step(controller)
    controller.stop()
    assert len(second.seen) == 1 and second.resets == 1
    controller.hooks.close()
    assert second.seen_events == ["episode_started", "episode_ended"]
    controller.policy.close()


def test_an_episode_fails_and_nothing_connects_before_it_is_ended(servers, connected):
    server, controller = connected(Served())
    controller.start("one", episode_id=1)
    _step(controller)
    server.kill()
    again = servers(Served())
    with pytest.raises(ConnectionError, match="the connection is lost") as raised:
        _step(controller, 1)
    assert controller.running and not controller.poll_link()
    controller.fail(f"ConnectionError: {raised.value}")  # the policy node
    for _ in range(20):
        assert not controller.poll_link()
        time.sleep(0.002)
    status = controller.status()
    assert status["state"] == "failed" and "connection is lost" in status["error"]
    assert again.connections == []
    controller.stop("discarded")
    _until(controller, "ready")
    controller.start("two", episode_id=2)
    _step(controller)


def test_the_error_of_an_episode_stays_beside_that_of_the_connection(
    servers, connected
):
    server, controller = connected(Served())
    controller.start("one", episode_id=1)
    controller.fail("ValueError: policy returned shape (3,)")
    controller.stop()
    server.kill()  # to correct the policy
    status = _until(controller, "disconnected")
    lost = LOST.format(servers.address)
    assert status["error"] == (
        f"{lost}; connecting again; before that: ValueError: policy returned shape (3,)"
    )
    servers(Served())
    assert _until(controller, "ready")["error"].startswith("ValueError")


HOLD = "follower.r_arm_grip"


@pytest.mark.parametrize(
    ("policy", "why"),
    [
        ({"action_horizon": 8}, "action_horizon 1 before, 8 now"),
        ({"observation_history": 3}, "observation_history 1 before, 3 now"),
        ({"hold": [HOLD]}, f"hold [] before, ['{HOLD}'] now"),
        ({"timing": True}, "timing False before, True now"),
        ({"events": True}, "hook events [] before, ['episode_started',"),
        ({"step": True}, "offers step_hooks"),
        ({"refuse": "trained on other sensors"}, "ValueError: trained on other"),
        ({"rate_hz": 5}, "options() must be a mapping with keys"),
    ],
)
def test_a_server_that_needs_something_else_is_refused(servers, connected, policy, why):
    server, controller = connected(Served())
    server.kill()
    _until(controller, "disconnected")
    other = servers(Served(**policy))
    status = _until(controller, "failed")
    head = f"policy server {servers.address} is back, but its policy does not fit"
    assert status["error"].startswith(head) and why in status["error"]
    assert "\n" not in status["error"]  # the server's traceback is for the log
    end = time.monotonic() + 0.1  # it tries on, and says the same meanwhile
    while time.monotonic() < end:
        controller.poll_link()
        assert controller.status() == status
        time.sleep(0.001)
    assert len(other.connections) > 1
    with pytest.raises(RuntimeError, match="is back, but its policy does not fit"):
        controller.start("two")
    controller.stop()
    assert controller.status()["state"] == "failed"  # a stop does not make it ready

    other.kill()
    _until(controller, "disconnected")
    servers(Served())
    _until(controller, "ready")
    controller.start("two")
    _step(controller)


def test_settings_the_yaml_gives_are_not_a_change(servers, connected):
    server, controller = connected(Served(), action_horizon=4, hold=[HOLD])
    server.kill()
    _until(controller, "disconnected")
    servers(Served(action_horizon=4, hold=[HOLD], observation_history=1))
    _until(controller, "ready")


def test_a_busy_server_and_a_wrong_key_are_waited_for(servers, connected):
    server, controller = connected(Served(events=True))
    server.kill()
    _until(controller, "disconnected")
    server = servers(Served(events=True), key="another")
    _until(controller, "disconnected", "AuthenticationError")
    server.kill()
    policy = Served(events=True)
    server = Server(servers.address, policy)
    server.busy.acquire()  # it serves another policy node
    status = _until(controller, "disconnected", "serving another policy node")
    assert status["error"].startswith(LOST.format(servers.address))
    server.busy.release()
    _until(controller, "ready")
    server.kill()


def test_the_leader_can_drive_without_the_server(servers, tmp_path, monkeypatch):
    server = servers(Served())
    path = _teleop_project(
        tmp_path, backend="server", server={"address": servers.address}
    )
    controller = load_config(path, options=OPTIONS).controllers["policy"]
    controller.load()
    server.kill()
    _until(controller, "disconnected")
    controller.observe("follower", _state(S, [2048.0] * 17))
    controller.begin_teleop()
    assert controller.status()["state"] == "disconnected"
    servers(Served())
    status = _until(controller, "ready")  # `start` can follow without leaving teleop
    assert status["control"] == "teleop"
    controller.start("task")
    controller.shutdown()
    controller.policy.close()


def test_the_connected_server_is_not_asked_for_another_policy(servers, tmp_path):
    """It serves one connection, which stays open until the new policy is built."""
    from test_policy_reload import _finish

    server = servers(Served())
    remote = "roboloom.policy.remote:connect"
    _, controller = _controller(
        tmp_path, factory=remote, kwargs={"address": server.address}
    )
    controller.load()
    for factory, kwargs in ((None, None), (remote, {"address": server.address})):
        with pytest.raises(RuntimeError, match="the policy server loads the policy"):
            controller.begin_load(factory, kwargs, 1)
    assert controller.status()["state"] == "ready"
    other = {"address": "127.0.0.1:1", "connect_timeout_s": 0.01}  # is asked
    controller.begin_load(None, other, 2)
    assert "no server at 127.0.0.1:1" in _finish(controller)["error"]
    controller.shutdown()
    controller.policy.close()


def test_another_policy_can_be_loaded_instead(servers, tmp_path):
    from test_policy_reload import _finish

    server = servers(Served())
    _, controller = _controller(
        tmp_path,
        factory="roboloom.policy.remote:connect",
        kwargs={"address": servers.address},
    )
    controller.load()
    server.kill()
    _until(controller, "disconnected")
    controller.begin_load("test_policy_reload:model", {"step": 3.0}, 1)
    assert controller.status()["state"] == "loading"
    assert _finish(controller)["state"] == "loaded"
    back = servers(Served())
    for _ in range(20):
        assert not controller.poll_link()
        time.sleep(0.002)
    assert back.connections == [] and controller.status()["state"] == "ready"
    controller.shutdown()


def test_a_run_that_ends_stops_connecting(servers, connected):
    server, controller = connected(Served())
    server.kill()
    _until(controller, "disconnected")
    controller.shutdown()
    time.sleep(0.05)
    back = servers(Served())
    time.sleep(0.05)
    assert back.connections == []


def test_a_policy_of_the_node_itself_is_not_watched(tmp_path):
    _, controller = _controller(tmp_path)
    controller.policy = policy = Recorder()
    policy.check = policy.lost = None  # a policy may use these names for itself
    controller.stop()
    before = controller.status()
    assert not controller.poll_link() and controller.status() == before
    assert before["state"] == "ready" and "reconnected" not in before


# -- the policy node, the session node and the screen --------------------------------


def command(name, **extra):
    return "session", Publisher("session").make("session", {"command": name, **extra})


def _run_node(controller, monkeypatch, feed) -> list[tuple[str, dict]]:
    """The policy node on the batches of events that `feed(statuses)` yields; the level
    and fields of every status it sent."""
    statuses: list[tuple[str, dict]] = []
    batches = feed(statuses)

    def send(_, port, msg):
        assert port == "status"
        statuses.append((msg.payload["level"], dict(msg.payload["fields"])))

    monkeypatch.setattr(runtime, "_prepare", lambda *a, **kw: True)
    monkeypatch.setattr(runtime, "_events", lambda _: next(batches))
    monkeypatch.setattr(runtime, "_send", send)
    runtime._policy(object(), controller)
    return statuses


def test_the_policy_node_reports_the_server(servers, connected, monkeypatch, tmp_path):
    server, controller = connected(Served())
    monkeypatch.setenv("ROBOLOOM_LOG_DIR", str(tmp_path))

    def until(statuses, state):
        deadline = time.monotonic() + 5
        while not statuses or statuses[-1][1]["state"] != state:
            assert time.monotonic() < deadline, statuses[-1]
            yield [(None, None)]

    def feed(statuses):
        yield [(None, None)]
        server.kill()
        yield from until(statuses, "disconnected")
        yield [command("start", id=3, task="two", episode_index=1)]
        yield [(None, None)]
        servers(Served())
        yield from until(statuses, "warming")  # there is no follower state here
        yield [command("quit")]

    statuses = _run_node(controller, monkeypatch, feed)
    level, fields = next(x for x in statuses if x[1]["state"] == "disconnected")
    assert level == "warn" and servers.address in fields["error"]
    assert fields["log"] == str(tmp_path / "policy.log")
    refused = next(f for _, f in statuses if f.get("ended") == "refused")
    assert refused["episode"] == 3 and not refused["running"]
    assert refused["state"] == "disconnected"
    assert refused["error"] == LOST.format(servers.address) + "; connecting again"
    assert statuses[-1][1]["reconnected"] == {"checkpoint": "a"}


def test_ending_the_failed_episode_does_not_report_ready_first(
    servers, connected, monkeypatch
):
    # a `start` on that status would reach the robot and the recorder
    server, controller = connected(Served())
    controller.start("one", episode_id=1)
    server.kill()
    with pytest.raises(ConnectionError) as raised:
        _step(controller)
    controller.fail(str(raised.value))
    monkeypatch.setattr(runtime.StatusReporter, "due", lambda *_: True)

    def feed(_):
        yield [(None, None)]
        yield [command("discard")]
        yield [(None, None)]
        yield [command("quit")]

    statuses = _run_node(controller, monkeypatch, feed)
    states = [fields["state"] for _, fields in statuses]
    assert states == ["failed", "disconnected", "disconnected"]


def test_a_refused_load_does_not_report_ready_first(servers, tmp_path, monkeypatch):
    server = servers(Served())
    _, controller = _controller(
        tmp_path,
        factory="roboloom.policy.remote:connect",
        kwargs={"address": servers.address},
    )
    controller.load()
    server.kill()
    _until(controller, "disconnected")

    def feed(statuses):
        yield [command("load_policy", id=4, kwargs={"connect_timeout_s": 0.05})]
        deadline = time.monotonic() + 5
        while statuses[-1][1]["policy_load"]["state"] != "refused":
            assert time.monotonic() < deadline, statuses[-1]
            yield [(None, None)]
        yield [command("quit")]

    monkeypatch.setattr(runtime.StatusReporter, "due", lambda *_: True)
    statuses = _run_node(controller, monkeypatch, feed)
    assert {fields["state"] for _, fields in statuses} == {"loading", "disconnected"}
    controller.shutdown()


def test_start_waits_for_the_server_and_teleop_does_not(tmp_path):
    cfg = load_config(_teleop_project(tmp_path), options=OPTIONS)
    text = LOST.format("127.0.0.1:1") + "; connecting again"
    fields = {"state": "disconnected", "control": "hold", "error": text}
    latest = {
        "recorder": {"t_ns": S, "fields": IDLE},
        "policy": {"t_ns": S, "fields": fields},
    }
    assert runtime.start_warning(cfg, latest, S) == f"policy: {text}"
    assert runtime.teleop_warning(cfg, "teleop", latest, S) is None


def test_the_operator_screen_says_it_before_the_next_start(tmp_path, monkeypatch):
    cfg = load_config(_teleop_project(tmp_path), options=OPTIONS)
    session = make_fake_session(tmp_path, cfg)
    text = LOST.format("127.0.0.1:1") + "; connecting again"
    fields = {"state": "disconnected", "control": "hold", "error": text}

    def status():
        nodes = {"policy": fields, "recorder": IDLE}
        now = time.monotonic_ns()
        return {
            n: {"role": "controller", "t_ns": now, "fields": f}
            for n, f in nodes.items()
        }

    monkeypatch.setattr(session, "status", status)
    backend = SessionBackend(lambda: session, mode="run")
    backend.session, backend._busy = session, False
    snapshot = backend._snapshot()
    assert f"policy: {text}" in snapshot.warning
    reasons = {o.command: o.reason for o in snapshot.operations if not o.enabled}
    assert reasons["start"] == f"policy: {text}" and "teleop" not in reasons
    fields.update(state="ready", error="")
    assert "policy server" not in backend._snapshot().warning


def _episode_screen(tmp_path, monkeypatch, nodes):
    """The operator screen of a run with a plan; `nodes()` gives its nodes' fields. An
    operation that still waits after 4 s is cancelled."""
    cfg = load_config(_teleop_project(tmp_path), options=OPTIONS)
    session = make_fake_session(tmp_path, cfg)

    def status():
        now = time.monotonic_ns()
        return {
            n: {"role": "controller", "t_ns": now, "fields": f}
            for n, f in nodes().items()
        }

    calls: list[str] = []
    monkeypatch.setattr(session, "status", status)
    for name in ("save", "discard"):

        def call(*args, name=name, **kwargs):
            calls.append(name)
            return EpisodeResult("pick", True, 9, 0)

        monkeypatch.setattr(session, name, call)
    plan = RecordingPlan("pick", 30.0, 3, confirm=True)
    backend = SessionBackend(lambda: session, mode="infer", recording=plan)
    backend.session, backend._busy, backend._first_prepare = session, False, False

    def execute(command: str) -> Snapshot:
        given_up = threading.Event()
        timer = threading.Timer(4.0, given_up.set)
        timer.start()
        try:
            with session._cancellable(given_up):
                backend._execute(session, command)
        finally:
            timer.cancel()
        return backend._snapshot()

    return backend, execute, calls


@pytest.mark.parametrize("command", ["save success", "discard"])
def test_a_decided_episode_does_not_wait_for_the_server(tmp_path, monkeypatch, command):
    text = LOST.format("127.0.0.1:1") + "; connecting again"
    fields = {"state": "disconnected", "control": "hold", "error": text}
    nodes = {"policy": fields, "recorder": IDLE}
    backend, execute, calls = _episode_screen(tmp_path, monkeypatch, lambda: nodes)
    backend._episode = True
    snapshot = execute(command)
    assert calls == [command.split()[0]] and snapshot.phase.startswith("ready: ")
    assert snapshot.warning == f"policy: {text}"
    enabled = {o.command: o.enabled for o in snapshot.operations}
    assert enabled["teleop"] and enabled["release"] and not enabled["start"]
    # the server is back: nothing of it stays on the screen
    fields.update(state="ready", error="")
    snapshot = backend._snapshot()
    assert not snapshot.warning
    assert next(o for o in snapshot.operations if o.command == "start").enabled


def test_a_wait_ends_when_the_server_goes_away_meanwhile(tmp_path, monkeypatch):
    text = LOST.format("127.0.0.1:1") + "; connecting again"
    saving: list[float] = []  # when the wait saw the recorder busy

    def nodes():
        saving.append(time.monotonic())
        if saving[-1] - saving[0] < 0.3:
            return {"policy": {"state": "ready"}, "recorder": {"state": "saving"}}
        fields = {"state": "disconnected", "control": "hold", "error": text}
        return {"policy": fields, "recorder": IDLE}

    backend, execute, _ = _episode_screen(tmp_path, monkeypatch, nodes)
    backend._episode = True
    assert execute("save").phase.startswith("ready: ")


def test_a_start_the_server_just_missed_is_refused_at_once(tmp_path, monkeypatch):
    """The screen saw it `ready`; the robot must not start by itself once it is back."""
    text = LOST.format("127.0.0.1:1") + "; connecting again"
    fields = {"state": "disconnected", "control": "hold", "error": text}
    nodes = {"policy": fields, "recorder": IDLE}
    backend, execute, _ = _episode_screen(tmp_path, monkeypatch, lambda: nodes)

    def refuse(task):  # as the session node does (`start_warning`)
        raise SessionError(f"start: policy: {text}")

    monkeypatch.setattr(backend.session, "start", refuse)
    with pytest.raises(SessionError, match="the connection is lost"):
        execute("start")
    assert not backend._episode and not backend._recording


def test_the_policy_row_names_the_server():
    text = LOST.format("127.0.0.1:1") + "; connecting again"
    fields = {"state": "disconnected", "error": text, "log": "/logs/policy.log"}
    state, detail = RENDERERS["controller"](fields)
    assert state == "disconnected"
    assert detail.plain == f"{text}  log: /logs/policy.log"
    _, detail = RENDERERS["controller"]({**fields, "pickup": {"r_arm_grip": 3.0}})
    assert "move the leader" in detail.plain and text in detail.plain
    fields = {"state": "ready", "reconnected": {"checkpoint": "b"}}
    _, detail = RENDERERS["controller"](fields)
    assert detail.plain == 'policy server connected again: {"checkpoint": "b"}'
    _, detail = RENDERERS["controller"]({"state": "ready", "reconnected": {}})
    assert detail.plain == "policy server connected again"


# -- the mock dataflow -------------------------------------------------------------


@pytest.mark.e2e
def test_the_run_goes_on_after_the_server_was_started_again(tmp_path, monkeypatch):
    monkeypatch.setenv(R.AUTHKEY_ENV, KEY)
    project = mock_project(tmp_path / ".roboloom")
    node = project / "nodes" / "policy.yaml"
    address = _free_address()
    node.write_text(NODE.replace("ADDRESS", address))
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parent)}
    servers = []

    def serve(path) -> None:
        command = [sys.executable, "-m", "roboloom.policy.remote", "--from", str(path)]
        servers.append(subprocess.Popen(command, env=env, cwd=tmp_path))

    def kill(*_) -> None:
        servers[-1].kill()
        servers[-1].wait(10)

    def fields() -> dict:
        return s.status()["policy"]["fields"]

    def until(state: str) -> dict:
        deadline = time.monotonic() + 20
        while fields()["state"] != state:
            assert time.monotonic() < deadline, fields()
            time.sleep(0.05)
        return fields()

    lost = LOST.format(address)
    serve(node)
    try:
        with Session.launch(project / "config.yaml", options=["policy"]) as s:
            s.wait_ready(30)
            s.record("creep", 1.0)
            kill()
            assert until("disconnected")["error"] == f"{lost}; connecting again"
            with pytest.raises(SessionError, match=f"policy: {lost}"):
                s.start("creep")
            serve(node)
            s.wait_ready(30)  # nothing else to do
            s.record("creep", 1.0)

            def kill_once(status) -> None:
                if fields()["step"] > 3:
                    kill()

            with pytest.raises(EpisodeFailed, match=lost):
                s.record("creep", 20.0, on_tick=kill_once)
            other = tmp_path / "other.yaml"
            policy = yaml.safe_load(node.read_text())
            other.write_text(yaml.safe_dump({**policy, "factory": "policies:wide"}))
            serve(other)
            until("failed")
            with pytest.raises(SessionError, match=r"action_horizon 1 before, 3 now"):
                s.wait_ready(30)
            kill()
            serve(node)
            until("ready")
            s.record("creep", 1.0)
            assert all(r.saved for r in s.wait_saves())
            root = Path(s.cfg.output)
    finally:
        for server in servers:
            server.kill()
            server.wait(10)
    lines = (root / "meta" / "roboloom_episodes.jsonl").read_text().splitlines()
    records = [json.loads(line) for line in lines]
    assert [r["episode"] for r in records] == [0, 1, 2]
    for record in records:
        assert record["metrics"]["action_valid_rate"] > 0.5
        assert record["controllers"]["policy"]["policy"]["server"]["address"] == address
