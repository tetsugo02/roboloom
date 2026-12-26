"""`load_policy`: another policy for the running dataflow, between two episodes."""

from __future__ import annotations

import gc
import json
import math
import re
import threading
import time
import weakref
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pytest
import yaml
from conftest import make_fake_session, mock_project, run_session_node
from test_node_log import _run as run_with_log
from test_policy_observation import PERIOD_NS, Recorder, _controller
from test_policy_takeover import OPTIONS, _state
from test_policy_takeover import _project as _teleop_project

from roboloom import cli
from roboloom.config import load_config, parse_change
from roboloom.controllers import policy_swap
from roboloom.core.protocol import Envelope, Publisher
from roboloom.errors import ConfigError
from roboloom.hooks import Hook, HookChain, Requirements
from roboloom.runtime import node as runtime
from roboloom.runtime.policy_load import AwaitedLoad, parse_words
from roboloom.runtime.session import Session, SessionError
from roboloom.ui.backend import SessionBackend
from roboloom.ui.models import LogEvent
from roboloom.ui.render import RENDERERS, describe_report

MODEL = "test_policy_reload:model"
S = 1_000_000_000


class Trace(Hook):
    """An event hook of a policy; counts how often it is closed."""

    def __init__(self, fail: bool = False):
        self.fail, self.closed, self.events = fail, 0, []
        self.release = threading.Event()
        self.release.set()

    def requirements(self) -> Requirements:
        return Requirements()

    def bind(self, spec) -> None:
        if self.fail:
            raise ValueError("the hook does not fit")

    def on_event(self, event) -> None:
        self.release.wait(5)
        self.events.append(event.kind)

    def close(self) -> None:
        self.closed += 1


class Model(Recorder):
    """Records its arguments; `fail` names the step of the load that raises."""

    made: list[Model] = []  # noqa: RUF012 - emptied by each test

    def __init__(self, step=10.0, options=None, fail="", nested=None, wait=False):
        super().__init__(horizon=4, step=step)
        self.asked, self.fail, self.nested = options, fail, nested
        self.closed = 0
        self.trace = Trace(fail == "hook bind")
        Model.made.append(self)
        if wait:
            GO.wait(5)

    def options(self) -> dict:
        if self.fail == "options":
            return {"rate_hz": 5}
        return dict(self.asked or {})

    def bind(self, spec) -> None:
        self.spec = spec
        if self.fail == "bind":
            raise ValueError("trained on other sensors")

    def hooks(self):
        return "no hooks" if self.fail == "hooks" else [self.trace]

    def close(self) -> None:
        self.closed += 1


GO = threading.Event()  # lets a `wait` model finish loading


def model(fail="", **kwargs) -> Model:
    if fail == "factory":
        raise FileNotFoundError("no such checkpoint")
    made = Model(fail=fail, **kwargs)
    if kwargs.get("nested"):
        kwargs["nested"].clear()  # a factory may use up what it is given
        made.nested = "used"
    return made


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    chains = []

    def chain(*args, **kwargs):
        chains.append(HookChain(*args, **kwargs))
        return chains[-1]

    monkeypatch.setattr("roboloom.controllers.policy.HookChain", chain)
    Model.made = []
    GO.clear()
    yield
    GO.set()
    for one in chains:  # no hook thread outlives its test
        one.close()


def _finish(controller) -> dict:
    """Wait for the load, as the node's loop does; how it went."""
    deadline = time.monotonic() + 5
    while not controller.poll_load():
        assert time.monotonic() < deadline
        time.sleep(0.001)
    return controller.status()["policy_load"]


def _step(controller, k: int = 0) -> list[float]:
    t = S + k * PERIOD_NS
    pose = [2048.0] * len(controller.names)
    controller.observe("follower", _state(t, pose, pose))
    return list(controller.tick(t)["follower"].payload["positions"])


# -- the controller ----------------------------------------------------------------


def test_a_loaded_policy_replaces_the_one_before_with_its_hooks_and_options(tmp_path):
    _, controller = _controller(tmp_path, action_horizon=2)
    hold = [controller.names[0]]
    asked = {
        "hold": hold,
        "observation_history": 3,
        "action_horizon": 4,
        "timing": True,
    }
    controller.load(MODEL, {"options": asked})
    (old,) = Model.made
    controller.start("task")
    assert _step(controller)[0] == 2048.0  # held
    controller.stop()
    assert controller.status()["infer_ms"] >= 0

    controller.begin_load(MODEL, {"step": 25.0}, ident=7)
    assert controller.status()["state"] == "loading"
    assert controller.status()["policy_load"] == {
        "id": 7,
        "state": "loading",
        "error": "",
    }
    assert _finish(controller) == {"id": 7, "state": "loaded", "error": ""}
    new = Model.made[1]
    assert controller.policy is new and controller.status()["state"] == "ready"
    # what the first policy had asked for is gone: the YAML counts again
    assert (controller.history, controller.hold, controller.horizon) == (1, (), 2)
    assert controller.timing is False and new.spec.history == 1 and new.spec.hold == ()
    # no inference time of the old one in the next episode's record
    assert "infer_ms" not in controller.status()
    assert old.closed == 1 and old.trace.closed == 1
    assert old.trace.events == ["episode_started", "episode_ended"]
    controller.start("task")
    assert "policy_load" not in controller.status()
    assert _step(controller)[0] == 2073.0
    assert "timing" not in new.seen[0] and "history" not in new.seen[0]
    controller.shutdown()
    assert new.trace.events == ["episode_started", "episode_ended"]
    assert (old.trace.closed, new.trace.closed) == (1, 1)


def test_kwargs_are_laid_over_the_loaded_ones(tmp_path):
    _, controller = _controller(tmp_path)
    controller.cfg.update(factory=MODEL, kwargs={"nested": {"a": 1, "b": 2}})
    controller.load()

    def kwargs() -> object:
        policy = controller.status()["policy"]
        return policy["kwargs"], policy["source"]["factory"], policy["source"]["kwargs"]

    assert kwargs() == ({"nested": {"a": 1, "b": 2}}, "config", "config")
    controller.begin_load(kwargs={"nested": {"b": 3}, "step": 5.0})
    _finish(controller)
    changed = {"nested": {"a": 1, "b": 3}, "step": 5.0}
    assert kwargs() == (changed, "config", "override")
    controller.begin_load(kwargs={"fail": "bind"})
    assert _finish(controller)["state"] == "refused"
    controller.begin_load()  # the loaded one again, without the refused change
    _finish(controller)
    assert kwargs() == (changed, "config", "override")
    controller.begin_load(MODEL, {"step": 1.0})  # another factory: nothing is kept
    _finish(controller)
    assert kwargs() == ({"step": 1.0}, "override", "override")
    controller.begin_load(MODEL)
    _finish(controller)
    assert kwargs() == ({}, "override", "override")
    assert controller.cfg["kwargs"] == {"nested": {"a": 1, "b": 2}}


@pytest.mark.parametrize(
    ("fail", "error"),
    [
        ("factory", "FileNotFoundError: no such checkpoint"),
        ("options", r"options\(\) must be a mapping"),
        ("bind", "ValueError: trained on other sensors"),
        ("hooks", r"policy hooks\(\) must return a sequence"),
        ("hook bind", "ValueError: the hook does not fit"),
    ],
)
def test_a_refused_load_leaves_the_policy_usable(tmp_path, fail, error, caplog):
    _, controller = _controller(tmp_path)
    controller.load(MODEL, {"options": {"observation_history": 2}})
    (old,) = Model.made
    chain, before = controller.hooks, controller.status()["policy"]
    asked = {"hold": [controller.names[0]], "observation_history": 1}
    controller.begin_load(kwargs={"fail": fail, "options": asked}, ident=3)
    report = _finish(controller)
    assert (report["id"], report["state"]) == (3, "refused")
    assert re.search(error, report["error"])
    assert "Traceback" in caplog.text  # in the node's log, with its file and line
    assert [m.closed for m in Model.made[1:]] == [1] * (fail != "factory")
    status = controller.status()
    assert status["state"] == "ready" and status["policy"] == before
    assert "error" not in status
    assert controller.policy is old and controller.hooks is chain and not chain.closed
    assert (controller.history, controller.hold) == (2, ())
    assert (old.closed, old.trace.closed) == (0, 0)
    controller.start("task")
    assert _step(controller)[0] == 2058.0 and "history" in old.seen[0]
    controller.shutdown()
    assert old.trace.events == ["episode_started", "episode_ended"]


def test_nothing_starts_while_a_policy_loads(tmp_path):
    cfg = load_config(_teleop_project(tmp_path), options=OPTIONS)
    controller = cfg.controllers["policy"]
    controller.load(MODEL, {})
    n = len(controller.names)
    controller.observe("follower", _state(S, [2048.0] * n, [2048.0] * n))
    controller.begin_load(kwargs={"wait": True}, ident=1)
    with pytest.raises(RuntimeError, match="being loaded"):
        controller.start("task")
    with pytest.raises(RuntimeError, match="being loaded"):
        controller.begin_teleop()
    with pytest.raises(RuntimeError, match="being loaded"):
        controller.begin_load(ident=2)
    for end in (controller.stop, controller.end_teleop, controller.reset):
        end()  # an operator may press Stop or ESTOP at any time
        assert controller.status()["state"] == "loading"
    assert controller.tick(S) == {} and controller.control == ""
    GO.set()
    assert _finish(controller) == {"id": 1, "state": "loaded", "error": ""}
    controller.begin_teleop()
    with pytest.raises(RuntimeError, match="stop the episode or the teleoperation"):
        controller.begin_load()
    controller.end_teleop()
    controller.start("task")
    with pytest.raises(RuntimeError, match="stop the episode or the teleoperation"):
        controller.begin_load()
    controller.refuse_load(5, "an episode runs")
    assert controller.running and controller.status()["state"] == "running"
    controller.shutdown()


def test_an_empty_factory_is_refused(tmp_path):
    # `factory=$UNSET`: not the YAML's factory with other kwargs
    _, controller = _controller(tmp_path, factory=MODEL, kwargs={"step": 3.0})
    controller.load()
    with pytest.raises(RuntimeError, match="factory is empty"):
        controller.begin_load("", {})
    assert controller.loading is None and controller.status()["state"] == "ready"


class Reading(Hook):
    def requirements(self) -> Requirements:
        return Requirements(observe=("observation.state",))


class Taking(Model):
    def bind(self, spec) -> None:
        spec.observation.clear()


def test_what_bind_does_to_its_spec_does_not_reach_the_hooks(tmp_path):
    hooks = [{"factory": "test_policy_reload:Reading"}]
    _, controller = _controller(tmp_path, hooks=hooks)
    controller.load("test_policy_reload:Taking", {})
    assert controller.hooks.observe == ("observation.state",)


def test_the_traceback_survives_the_logging_setup_of_a_policy(tmp_path):
    done = run_with_log(
        """
        import logging.config
        from roboloom.controllers.policy_swap import Load
        log.capture_logging()
        def build():
            logging.config.dictConfig({'version': 1, 'root': {'level': 'WARNING'}})
            raise KeyError("weights")
        load = Load(1, build)
        assert load.done.wait(10) and load.error == "KeyError: 'weights'"
        """,
        tmp_path,
    )
    assert done.returncode == 0, done.stderr
    text = (tmp_path / "policy.log").read_text()
    assert "loading another policy failed\nTraceback" in text


def test_a_load_can_follow_one_that_failed_at_the_launch(tmp_path):
    _, controller = _controller(tmp_path)
    with pytest.raises(FileNotFoundError):
        controller.load(MODEL, {"fail": "factory", "step": 20.0})
    assert controller.policy is None
    controller.state = "failed"  # the policy node says so
    controller.begin_load(kwargs={"fail": "bind"}, ident=1)
    assert _finish(controller)["state"] == "refused"
    status = controller.status()
    assert status["state"] == "failed" and "other sensors" in status["error"]
    controller.begin_load(kwargs={"fail": ""}, ident=2)
    _finish(controller)
    status = controller.status()
    assert status["state"] == "ready" and "error" not in status
    assert status["policy"]["kwargs"] == {"fail": "", "step": 20.0}


def test_teleoperation_keeps_the_joints_of_a_policy_that_did_not_load(tmp_path):
    cfg = load_config(_teleop_project(tmp_path, teleop_hold=True), options=OPTIONS)
    controller = cfg.controllers["policy"]
    hold = [controller.names[0]]
    with pytest.raises(ValueError, match="other sensors"):
        controller.load(MODEL, {"options": {"hold": hold}, "fail": "bind"})
    # as before `load_policy`: without a policy the leader can still drive the rest
    assert controller.policy is None and controller.hold == tuple(hold)


@pytest.mark.parametrize("ends_while_closing", [False, True])
def test_the_old_policy_is_closed_after_its_inference_and_the_events_of_its_hooks(
    tmp_path, ends_while_closing
):
    class Busy(Model):
        def infer(self, observation):
            inferring.set()
            GO.wait(5)
            return super().infer(observation)

    inferring = threading.Event()
    _, controller = _controller(tmp_path, inference="async", action_horizon=4)
    controller._install(controller._build(MODEL, {}))()
    old = Busy()
    controller.policy = old
    controller._bind_hooks()
    controller.start("task")
    pose = [2048.0] * len(controller.names)
    controller.observe("follower", _state(S, pose, pose))
    assert controller.tick(S) == {} and inferring.wait(5)
    controller.stop()
    controller.begin_load(MODEL, {})
    assert controller.loading.done.wait(5)
    for _ in range(3):  # the node does not wait here, and no episode starts either
        assert not controller.poll_load() and old.closed == 0
        assert controller.status()["state"] == "loading"
        assert controller.status()["policy_load"]["state"] == "loading"
        controller.stop()
    assert controller.policy is Model.made[-1] and controller.orphans == []
    with pytest.raises(RuntimeError, match="being loaded"):
        controller.start("task")
    if ends_while_closing:  # the node waits for the old one, and closes each once
        threading.Timer(0.05, GO.set).start()
        controller.shutdown()
    else:
        GO.set()
        assert _finish(controller)["state"] == "loaded"
        assert old.closed == 1
        controller.start("task")
        controller.shutdown()
    assert old.closed == 1 and old.trace.events[-1] == "episode_ended"
    assert [m.trace.closed for m in Model.made] == [1] * len(Model.made)


class Own(Model):
    """A policy that is its own hook."""

    def requirements(self) -> Requirements:
        return Requirements(observe=("nothing",) if self.fail == "observe" else ())

    def hooks(self):
        return [self]

    def on_event(self, event) -> None:
        pass


def test_a_policy_that_is_its_own_hook_is_closed_once(tmp_path):
    _, controller = _controller(tmp_path)
    controller.load("test_policy_reload:Own", {})
    controller.begin_load(kwargs={"fail": "observe"})
    assert "hook observe" in _finish(controller)["error"]
    controller.begin_load(MODEL, {})
    _finish(controller)
    assert [m.closed for m in Model.made] == [1, 1, 0]


class Cyclic(Recorder):
    """Refers to itself, as a policy that keeps one of its bound methods does."""

    alive: weakref.WeakSet[Cyclic] = weakref.WeakSet()

    def __init__(self, fail=False):
        super().__init__(horizon=4)
        self.fail, self.call = fail, self.infer
        Cyclic.alive.add(self)

    def bind(self, spec) -> None:
        if self.fail:
            raise ValueError("trained on other sensors")


def test_a_policy_that_refers_to_itself_is_freed_before_the_load_ends(
    tmp_path, monkeypatch
):
    """Else the next episodes run with two models in the GPU's memory."""
    # pytest keeps log records, and with a traceback the policy that failed
    monkeypatch.setattr(policy_swap.log, "disabled", True)
    _, controller = _controller(tmp_path)
    gc.collect()
    gc.disable()  # nothing else frees it by chance
    try:
        controller.load("test_policy_reload:Cyclic", {})
        for _ in range(2):
            controller.begin_load()
            assert _finish(controller)["state"] == "loaded"
            assert list(Cyclic.alive) == [controller.policy]
        controller.begin_load(kwargs={"fail": True})
        assert _finish(controller)["state"] == "refused"
        assert list(Cyclic.alive) == [controller.policy]
    finally:
        gc.enable()


def test_a_factory_that_returns_the_loaded_policy_is_refused(tmp_path, monkeypatch):
    _, controller = _controller(tmp_path)
    same = Model()
    monkeypatch.setattr("roboloom.policy.load_policy", lambda *a, **k: same)
    controller.load("unused:same", {})
    controller.begin_load()
    assert "must make a new one" in _finish(controller)["error"]
    assert controller.policy is same and same.closed == 0


def test_a_policy_built_when_the_node_ends_is_closed(tmp_path):
    _, controller = _controller(tmp_path)
    controller.load(MODEL, {})
    controller.begin_load()
    controller.loading.done.wait(5)
    controller.shutdown()
    assert [m.closed for m in Model.made] == [0, 1]
    assert [m.trace.closed for m in Model.made] == [1, 1]


def test_the_leader_sync_follows_the_joints_the_new_policy_holds():
    from test_teleop_sync import HELD, LOCKED, OTHER, takeover, tree

    from roboloom.config import parse_config

    controller, joint, _ = takeover(parse_config(tree()))
    controller.load(MODEL, {})
    assert set(controller.begin_teleop()["leader"].payload["joints"]) == {LOCKED, OTHER}
    controller.end_teleop()
    hold = [f"follower.{LOCKED}"]
    controller.begin_load(kwargs={"options": {"hold": hold}, "fail": "bind"})
    _finish(controller)
    planned = joint.sync_indices
    controller.begin_load(kwargs={"options": {"hold": hold}})
    _finish(controller)
    assert joint.sync_indices != planned
    assert set(controller.begin_teleop()["leader"].payload["joints"]) == {HELD, OTHER}


def test_the_status_names_the_policy_of_the_episode_until_it_is_saved(tmp_path):
    _, controller = _controller(tmp_path)
    controller.load(MODEL, {"step": 1.0})
    controller.start("task")
    controller.stop()
    # e.g. a policy server that came back with other weights
    controller._install(controller._build(MODEL, {"step": 2.0}))()
    assert controller.status()["policy"]["kwargs"] == {"step": 1.0}
    controller.episode_policy = {}  # the policy node, on `save` or `discard`
    assert controller.status()["policy"]["kwargs"] == {"step": 2.0}


# -- the policy node ---------------------------------------------------------------


def test_the_policy_node_goes_on_while_it_loads(tmp_path, monkeypatch):
    _, controller = _controller(tmp_path)
    controller.load(MODEL, {"step": 1.0})
    publisher = Publisher("session")
    statuses: list[dict] = []
    commands: list[str] = []

    def command(name, **extra):
        return "session", publisher.make("session", {"command": name, **extra})

    def feed():
        yield [command("start", id=1, task="one", episode_index=0)]
        yield [command("stop")]
        yield [command("load_policy", id=2, kwargs={"wait": True})]
        assert statuses[-1]["policy_load"]["state"] == "loading"  # at once
        # refused by this node too, should the session node let one through
        yield [command("save"), command("start", id=3, task="two", episode_index=1)]
        assert statuses[-1]["ended"] == "refused" and statuses[-1]["episode"] == 3
        assert "being loaded" in statuses[-1]["error"]
        yield [command("load_policy", id=4)]
        assert statuses[-1]["policy_load"]["id"] == 4
        assert statuses[-1]["policy_load"]["state"] == "refused"
        yield [command("estop")]
        count, end = len(statuses), time.monotonic() + 0.6
        while time.monotonic() < end:  # its status stays fresh meanwhile
            yield [("tick", None)]
        assert len(statuses) >= count + 2
        assert {s["state"] for s in statuses[count:]} == {"loading"}
        GO.set()
        end = time.monotonic() + 5
        while statuses[-1]["state"] == "loading":
            assert time.monotonic() < end
            yield [(None, None)]
        yield [command("quit")]

    batches = feed()
    monkeypatch.setattr(runtime, "_prepare", lambda *a, **kw: True)
    monkeypatch.setattr(runtime, "_events", lambda _: next(batches))

    def send(_, port, msg):
        if port != "status":
            commands.append(port)
            return
        statuses.append(dict(msg.payload["fields"]))

    monkeypatch.setattr(runtime, "_send", send)
    runtime._policy(object(), controller)
    last = statuses[-1]
    assert last["policy_load"] == {"id": 2, "state": "loaded", "error": ""}
    assert last["policy"]["kwargs"] == {"step": 1.0, "wait": True}
    assert last["state"] == "warming" and "error" not in last  # no follower state here
    assert commands == []


def test_a_refused_load_names_the_log(tmp_path, monkeypatch):
    _, controller = _controller(tmp_path)
    controller.load(MODEL, {})
    monkeypatch.setenv("ROBOLOOM_LOG_DIR", str(tmp_path))
    statuses = []
    message = Publisher("session").make(
        "session", {"command": "load_policy", "id": 1, "kwargs": {"fail": "bind"}}
    )

    def feed():
        yield [("session", message)]
        end = time.monotonic() + 5
        while statuses[-1]["state"] == "loading":
            assert time.monotonic() < end
            yield [(None, None)]
        yield [("session", Publisher("s").make("session", {"command": "quit"}))]

    batches = feed()
    monkeypatch.setattr(runtime, "_prepare", lambda *a, **kw: True)
    monkeypatch.setattr(runtime, "_events", lambda _: next(batches))
    monkeypatch.setattr(
        runtime, "_send", lambda _, port, msg: statuses.append(msg.payload["fields"])
    )
    runtime._policy(object(), controller)
    assert statuses[-1]["policy_load"]["state"] == "refused"
    assert statuses[-1]["log"] == str(tmp_path / "policy.log")


# -- the session node --------------------------------------------------------------


def _session_events(script):
    """Run `script(now)` items: (node, fields, status time relative to now)."""

    def events(node, now):
        try:
            item = next(script)
        except StopIteration:
            item = None
        if item is None:
            return None, None
        if item == "closed":
            return "report", Envelope(
                "report", "recorder", "b", 0, now, now, {"command": "quit"}
            )
        name, fields, made = item
        t = now + made
        payload = {"role": "x", "level": "ok", "fields": dict(fields)}
        return f"{name}_status", Envelope("status", name, "b", 0, t, t, payload)

    return events


def _policy_cfg(tmp_path):
    return load_config(mock_project(tmp_path / ".roboloom"), options=["policy"])


IDLE = {"state": "idle", "episodes": 0}
READY = {"state": "ready", "policy": {"factory": "m:f", "kwargs": {"a": 1}}}


def test_no_start_gets_through_until_the_policy_node_reports_the_load(
    tmp_path, monkeypatch
):
    def line(**request) -> bytes:
        return (json.dumps(request) + "\n").encode()

    reads = [
        b"",
        b"",
        line(id=5, command="load_policy", kwargs={"a": {"b": 2}}, factory="m:g"),
        line(id=6, command="start", task="early"),
        line(id=7, command="start", task="early"),
        line(id=8, command="load_policy"),
        line(id=9, command="start", task="now"),
        line(id=10, command="quit"),
        b"",
        b"",
    ]
    loading = {**READY, "state": "loading", "policy_load": {"id": 5}}
    loading["policy_load"]["state"] = "loading"
    loaded = {**READY, "policy_load": {"id": 5, "state": "loaded", "error": ""}}
    script = iter(
        [
            ("recorder", IDLE, 0),
            ("policy", READY, 0),
            ("policy", READY, 0),  # made after the command, before the node took it
            ("policy", READY, 0),
            ("policy", loading, 0),
            ("policy", loaded, 0),
            None,
            "closed",
            "closed",
        ]
    )
    # the recorder's status must stay recent: 8 reads of 0.05 s
    sent, reports, *_ = run_session_node(
        tmp_path,
        monkeypatch,
        reads,
        cfg=_policy_cfg(tmp_path),
        events=_session_events(script),
        step_ns=S // 20,
    )
    assert [(r["command"], r["id"]) for r in sent] == [
        ("load_policy", 5),
        ("start", 9),
        ("quit", 10),
    ]
    assert sent[0]["kwargs"] == {"a": {"b": 2}} and sent[0]["factory"] == "m:g"
    refused = {r["id"]: r["warning"] for r in reports if "warning" in r}
    assert set(refused) == {6, 7, 8}
    assert "controller is loading" in refused[6] and "loading" in refused[7]
    assert "already being loaded" in refused[8]
    assert any(r.get("id") == 5 and r.get("ok") for r in reports)
    assert not any("note" in r for r in reports)  # a Session waits for this one


@pytest.mark.parametrize(
    ("end", "note"),
    [
        ({"state": "loaded", "error": ""}, 'the policy is loaded: m:f {"a": 1}'),
        (
            {"state": "refused", "error": "ValueError: no"},
            "the policy was not loaded (ValueError: no); the previous policy stays",
        ),
    ],
)
def test_a_typed_load_gets_an_id_and_a_note_about_its_end(
    tmp_path, monkeypatch, end, note
):
    reads = [b"", b"", b"load_policy kwargs.a=1\n", b"", b"quit\n", b"", b""]
    script = iter(
        [
            ("recorder", IDLE, 0),
            ("policy", READY, 0),
            None,
            ("policy", {**READY, "policy_load": {"id": -1, **end}}, 0),
            "closed",
            "closed",
        ]
    )
    sent, reports, *_ = run_session_node(
        tmp_path,
        monkeypatch,
        reads,
        cfg=_policy_cfg(tmp_path),
        events=_session_events(script),
        step_ns=S // 20,
    )
    assert sent[0] == {
        "command": "load_policy",
        "task": "",
        "kwargs": {"a": 1},
        "id": -1,
    }
    assert [r["note"] for r in reports if "note" in r] == [note]


@pytest.mark.parametrize(
    ("load", "after"),
    [
        ('{"id": 5, "command": "load_policy"}', "load_policy"),
        ("load_policy", "start"),  # typed
    ],
)
def test_a_load_the_policy_node_never_reports_is_refused(
    tmp_path, monkeypatch, load, after
):
    """E.g. a lost command: without an end nothing could start before a new launch."""
    lines = {2: load, 15: "start early", 21: after, 26: "quit"}
    reads = [(lines[k] + "\n").encode() if k in lines else b"" for k in range(28)]
    turn = iter(range(28))
    shown = {}

    def events(node, now):  # 0.125 s per turn: a policy status every 0.25 s
        k = next(turn)
        if k in (20, 25):
            text = (tmp_path / "work" / "status.json").read_text()
            shown[k] = json.loads(text)["nodes"]["policy"]["fields"]
        if k > 26:
            return "report", Envelope(
                "report", "recorder", "b", 0, now, now, {"command": "quit"}
            )
        name, fields = ("recorder", IDLE) if k % 2 else ("policy", READY)
        payload = {"role": "x", "level": "ok", "fields": dict(fields)}
        return f"{name}_status", Envelope("status", name, "b", 0, now, now, payload)

    sent, reports, *_ = run_session_node(
        tmp_path,
        monkeypatch,
        reads,
        cfg=_policy_cfg(tmp_path),
        events=events,
        step_ns=S // 8,
    )
    assert [r["command"] for r in sent] == ["load_policy", after, "quit"]
    (early,) = (r for r in reports if "warning" in r)  # 1.6 s after the load
    assert early["task"] == "early" and "controller is loading" in early["warning"]
    # shown until the next attempt, so that a waiting Session cannot miss it
    ended = shown[20]["policy_load"]
    assert shown[20]["state"] == "ready"
    assert (ended["id"], ended["state"]) == (sent[0]["id"], "refused")
    assert "did not take the command" in ended["error"]
    notes = [r["note"] for r in reports if "note" in r]
    assert len(notes) == (load == "load_policy")  # once; a Session reads the status
    assert all("the previous policy stays" in note for note in notes)
    if after == "start":
        assert shown[25] == READY  # not in the episode's record
    else:
        assert shown[25]["state"] == "loading"  # the new one


def test_a_load_says_whether_the_episode_was_stopped(tmp_path, monkeypatch):
    """Without a `stop` before it the policy node refuses it: the recorder's status may be
    from before the `start`."""
    lines = ["start x", "load_policy", "stop", "load_policy", "quit"]
    reads = [b"", b"", *(f"{line}\n".encode() for line in lines), b"", b""]
    refused = {"id": -1, "state": "refused", "error": "stop the episode first"}
    script = iter(
        [
            ("recorder", IDLE, 0),
            ("policy", READY, 0),
            None,
            ("policy", {**READY, "policy_load": refused}, 0),
            None,
            None,
            "closed",
            "closed",
        ]
    )
    sent, *_ = run_session_node(
        tmp_path,
        monkeypatch,
        reads,
        cfg=_policy_cfg(tmp_path),
        events=_session_events(script),
        step_ns=S // 20,
    )
    assert [r["command"] for r in sent] == [line.split()[0] for line in lines]
    assert "stopped" not in sent[1] and sent[3]["stopped"] is True


@pytest.mark.parametrize(
    ("before", "stopped"),
    [
        ("teleop", False),
        ("teleop, stop_teleop", True),
        # an episode ends with `stop` or `discard`; the recorder's status still says idle
        ("start x, stop_teleop", False),
        ("start x, teleop, stop_teleop", False),
        ("start x, stop, discard, teleop, stop_teleop", True),
    ],
)
def test_a_load_says_whether_the_teleoperation_was_stopped(
    tmp_path, monkeypatch, before, stopped
):
    cfg = load_config(_teleop_project(tmp_path), options=OPTIONS)
    lines = [*before.split(", "), "load_policy", "quit"]
    script = [("recorder", IDLE, 0), ("policy", READY, 0), *[None] * len(lines)]
    sent, *_ = run_session_node(
        tmp_path,
        monkeypatch,
        [b"", b"", *(f"{line}\n".encode() for line in lines), b"", b"", b""],
        cfg=cfg,
        events=_session_events(iter([*script, "closed", "closed"])),
        step_ns=S // 20,
    )
    assert [r["command"] for r in sent] == [line.split()[0] for line in lines]
    assert sent[-2].get("stopped", False) is stopped


@pytest.mark.parametrize("lost", ["stop", "stop_teleop"])
def test_a_load_ends_what_the_policy_node_was_not_told_to_stop(
    tmp_path, monkeypatch, lost
):
    """dora drops a `stop` sent while an inference holds the policy node, which then runs
    the episode the operator has ended: it refused every load, however often sent."""
    _, controller = _controller(tmp_path)
    controller.load(MODEL)
    if lost == "stop_teleop":
        controller.control = "teleop"
    publisher = Publisher("session")
    start = [{"id": 1, "command": "start", "task": "x"}] if lost == "stop" else []
    commands = iter(
        [
            *start,
            {"id": 2, "command": "load_policy"},
            {"id": 3, "command": "load_policy", "stopped": True},
            None,  # the turn in which its end is reported
        ]
    )
    statuses, deadline = [], time.monotonic() + 5

    def events(node):
        if controller.loading is not None:
            assert time.monotonic() < deadline
            time.sleep(0.001)
        elif command := next(commands, {"command": "quit"}):
            return [("session", publisher.make("session", command))]
        return [(None, None)]

    monkeypatch.setattr(runtime, "_prepare", lambda *a, **kw: True)
    monkeypatch.setattr(runtime, "_events", events)
    monkeypatch.setattr(
        runtime, "_send", lambda _, port, msg: statuses.append(msg.payload["fields"])
    )
    runtime._policy(object(), controller)
    first, last = (
        next(f for f in reversed(statuses) if f.get("policy_load", {}).get("id") == i)
        for i in (2, 3)
    )
    assert first["policy_load"]["state"] == "refused"
    assert "stop the episode" in first["policy_load"]["error"]
    assert last["policy_load"] == {"id": 3, "state": "loaded", "error": ""}
    assert not last["running"] and not controller.control and Model.made[0].closed == 1
    if lost == "stop":
        assert first["running"] and last["ended"] == "stopped"
        assert Model.made[0].trace.events == ["episode_started", "episode_ended"]


def test_a_load_reported_after_it_was_given_up_counts():
    """The policy node was held for longer than any status in between could tell."""
    latest = {"policy": {"t_ns": 0, "fields": dict(READY)}}
    awaited = AwaitedLoad("policy", 5, latest, S)
    # one second after the command, only then do the silent statuses count
    ends = [awaited.seen(dict(READY), S + k * S // 4) for k in range(9)]
    assert ends == [False] * 7 + [True, False] and awaited.lost
    loading = {"id": 5, "state": "loading", "error": ""}
    assert not awaited.seen({**READY, "policy_load": loading}, 4 * S)
    fields = {**READY, "policy_load": {**loading, "state": "loaded"}}
    assert awaited.seen(fields, 5 * S) and not awaited.lost
    assert fields["policy_load"]["state"] == "loaded"


@pytest.mark.parametrize(
    ("line", "recorder", "policy", "warning"),
    [
        ("load_policy", {"state": "recording"}, READY, "being recorded"),
        ("load_policy", {"state": "stopped"}, READY, "neither saved nor discarded"),
        ("load_policy", {"state": "saving"}, READY, "still being saved"),
        ("load_policy", IDLE, {"state": "loading"}, "already being loaded"),
        ("load_policy", None, READY, "recorder: no recent status"),
        ("load_policy", IDLE, None, "policy: no recent status"),
        ("load_policy step=1", IDLE, READY, "expected [factory="),
        ("load_policy kwargs.a", IDLE, READY, "expected <key>"),
        ('load_policy kwargs.a="', IDLE, READY, "No closing quotation"),
        (
            '{"id": 1, "command": "load_policy", "kwargs": [1]}',
            IDLE,
            READY,
            "kwargs: expected",
        ),
    ],
)
def test_the_session_node_refuses_a_load(
    tmp_path, monkeypatch, line, recorder, policy, warning
):
    reads = [b"", b"", line.encode() + b"\n", b"quit\n", b"", b""]
    script = iter(
        [
            ("recorder", recorder, 0) if recorder else None,
            ("policy", policy, 0) if policy else None,
            None,
            "closed",
            "closed",
        ]
    )
    sent, reports, *_ = run_session_node(
        tmp_path,
        monkeypatch,
        reads,
        cfg=_policy_cfg(tmp_path),
        events=_session_events(script),
        step_ns=S // 20,
    )
    assert [r["command"] for r in sent] == ["quit"]
    # a Session waits for its command's report. A typed line has nobody waiting, and
    # `infer --plain` prints notes alone
    kind = "warning" if '"id"' in line else "note"
    (refused,) = (r for r in reports if kind in r)
    assert warning in refused[kind] and "error" not in refused
    assert "load_policy not started" in describe_report(refused).plain


def test_a_policy_server_or_no_policy_is_named_as_the_reason(tmp_path):
    from roboloom.runtime.policy_load import load_warning

    cfg = load_config("examples/mock/config.yaml")
    assert "no `type: policy`" in load_warning(cfg, {}, S)
    project = mock_project(tmp_path / ".roboloom")
    path = project / "nodes" / "policy.yaml"
    path.write_text(path.read_text() + "backend: server\n")
    cfg = load_config(project / "config.yaml", options=["policy"])
    latest = {n: {"t_ns": S, "fields": f} for n, f in (("recorder", IDLE),)}
    assert "start the server with the other policy" in load_warning(cfg, latest, S)
    never = {"state": "failed", "error": "loading the policy: no server at ..."}
    latest["policy"] = {"t_ns": S, "fields": never}  # and nothing connects to it later
    assert "launch again" in load_warning(cfg, latest, S)
    never["policy"] = {"backend": "server"}  # it did, and lost it
    assert "connects to it again" in load_warning(cfg, latest, S)


def test_teleop_waits_for_the_policy_too(tmp_path):
    cfg = load_config(_teleop_project(tmp_path), options=OPTIONS)
    latest = {
        "recorder": {"t_ns": S, "fields": IDLE},
        "policy": {"t_ns": S, "fields": {"state": "loading", "control": "hold"}},
    }
    assert "being loaded" in runtime.teleop_warning(cfg, "teleop", latest, S)
    assert runtime.teleop_warning(cfg, "stop_teleop", latest, S) is None


# -- the words ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("5", 5),
        ("1e-4", 1e-4),
        ("true", True),
        ("null", None),
        ("/data/run=3/x.ckpt", "/data/run=3/x.ckpt"),
        ("a: b", "a: b"),
        ('"5"', "5"),
        ("[camera, digit_left]", ["camera", "digit_left"]),
        ("{a: 1}", {"a": 1}),
        ("", ""),
    ],
)
def test_a_change_is_a_path_and_a_value(text, value):
    assert parse_change(f"kwargs.x.y={text}") == ("kwargs.x.y", value)


@pytest.mark.parametrize("text", ["kwargs", "=1", "a..b=1", "a.=1", "a=[1"])
def test_a_change_that_cannot_be_read_is_refused(text):
    with pytest.raises(ConfigError):
        parse_change(text)


def test_the_words_of_a_load():
    assert parse_words("") == {}
    assert parse_words("factory=m:f kwargs.a.b=1 kwargs.a.c='x y' kwargs.d=2") == {
        "factory": "m:f",
        "kwargs": {"a": {"b": 1, "c": "x y"}, "d": 2},
    }
    assert parse_words(["kwargs.note=x y"]) == {"kwargs": {"note": "x y"}}


def test_the_command_line_sends_the_changes(monkeypatch, tmp_path, capsys):
    lines = []
    monkeypatch.setattr(cli, "send_session", lambda fifo, line: lines.append(line))
    config = str(mock_project(tmp_path / ".roboloom") / "config.yaml")
    cli.main(["session", config, "load_policy", "kwargs.a=/x y.ckpt", "kwargs.b=2"])
    assert json.loads(lines.pop()) == {
        "command": "load_policy",
        "kwargs": {"a": "/x y.ckpt", "b": 2},
    }
    cli.main(["session", config, "load_policy"])
    assert json.loads(lines.pop()) == {"command": "load_policy"}
    # the other operations send what they did
    cli.main(["session", config, "start", "pick the cup"])
    cli.main(["session", config, "stop"])
    assert lines == ["start pick the cup", "stop"]
    with pytest.raises(SystemExit) as refused:
        cli.main(["session", config, "start", "pick", "the", "cup"])
    assert refused.value.code == 2
    assert "unrecognized arguments: the cup" in capsys.readouterr().err
    with pytest.raises(SystemExit, match="expected <key>"):
        cli.main(["session", config, "load_policy", "checkpoint"])
    assert len(lines) == 2


# -- Session and the operator screen -----------------------------------------------


def _answering(cfg, tmp_path, monkeypatch, *loads, **fields):
    """A Session whose session node accepts the command, then the policy's statuses."""
    session = make_fake_session(tmp_path, cfg)
    answers = iter(loads)
    sent = []

    def send(line, attempts=30):
        request = json.loads(line)
        sent.append(request)
        session._reports.append({**request, "ok": True})

    def status():
        load = next(answers, loads[-1]) if sent else None
        policy = {**READY, **fields, **({"policy_load": load} if load else {})}
        now = time.monotonic_ns()
        nodes = {"policy": policy, "recorder": IDLE}
        return {"nodes": {n: {"t_ns": now, "fields": f} for n, f in nodes.items()}}

    session.client.send = send
    session.client.status = status
    naps = iter(range(100))  # an answer that is not understood has to fail, not to hang
    monkeypatch.setattr("roboloom.runtime.session.time.sleep", lambda _: next(naps))
    return session, sent


def test_session_load_policy_returns_once_it_is_loaded(tmp_path, monkeypatch):
    old = {"id": 0, "state": "refused", "error": "an earlier one"}
    session, sent = _answering(
        _policy_cfg(tmp_path),
        tmp_path,
        monkeypatch,
        None,
        old,
        {"id": 1, "state": "loading", "error": ""},
        {"id": 1, "state": "loaded", "error": ""},
    )
    session.load_policy({"checkpoint": "/x.ckpt"}, factory="m:f")
    assert sent == [
        {
            "id": 1,
            "command": "load_policy",
            "task": "",
            "factory": "m:f",
            "kwargs": {"checkpoint": "/x.ckpt"},
        }
    ]


def test_session_load_policy_says_why_it_was_refused(tmp_path, monkeypatch):
    refused = {"id": 1, "state": "refused", "error": "ValueError: other sensors"}
    cfg = _policy_cfg(tmp_path)
    session, sent = _answering(
        cfg, tmp_path, monkeypatch, refused, log="/logs/policy.log"
    )
    with pytest.raises(SessionError) as raised:
        session.load_policy()
    assert sent == [{"id": 1, "command": "load_policy", "task": ""}]
    assert str(raised.value) == (
        "the policy was not loaded (ValueError: other sensors); the previous policy "
        "stays; log /logs/policy.log"
    )
    loading = {"id": 1, "state": "loading", "error": ""}
    session, _ = _answering(cfg, tmp_path, monkeypatch, loading)
    with pytest.raises(SessionError, match=r"not ready within 0 s; it goes on loading"):
        session.load_policy(timeout=0)
    with pytest.raises(ConfigError, match="no `type: policy` controller"):
        make_fake_session(tmp_path).load_policy()


def test_session_load_policy_waits_for_an_inference_that_still_runs(
    tmp_path, monkeypatch
):
    """`record` returns while the last inference holds the policy node, which reports
    nothing meanwhile; the session node would refuse the load."""
    loaded = {"id": 1, "state": "loaded", "error": ""}
    session, sent = _answering(_policy_cfg(tmp_path), tmp_path, monkeypatch, loaded)
    fresh, alive = session.client.status, Mock()
    ages = [1.5, 1.4, 0.95]  # s; the last would be too old when the command arrives

    def status():
        nodes = fresh()
        if ages:
            assert not sent
            nodes["nodes"]["policy"]["t_ns"] -= int(ages.pop(0) * S)
        return nodes

    session.client.status = status
    monkeypatch.setattr(session, "_check_alive", alive)
    session.load_policy()
    assert [r["command"] for r in sent] == ["load_policy"] and not ages
    assert alive.call_count == 5  # three old ones, then the command and the load


@pytest.mark.parametrize(("timeout", "waited"), [(2.0, 2.0), (math.inf, 30.0)])
def test_session_load_policy_gives_up_on_a_silent_policy_node(
    timeout, waited, tmp_path, monkeypatch
):
    """The session node then says why. `infer --plain` gives no time limit, and takes no
    other line meanwhile."""
    session, _ = _answering(_policy_cfg(tmp_path), tmp_path, monkeypatch, {})
    fresh, now, sent = session.client.status, [0.0], []

    def status():
        nodes = fresh()
        nodes["nodes"]["policy"]["t_ns"] -= 2 * S
        return nodes

    def sleep(seconds):
        now[0] += seconds
        assert now[0] < 60

    session.client.status = status
    session.client.send = lambda line, attempts=30: sent.append(now[0])
    monkeypatch.setattr(session, "_check_alive", Mock())
    monkeypatch.setattr(
        session, "wait_report", Mock(side_effect=SessionError("no recent status"))
    )
    monkeypatch.setattr(time, "sleep", sleep)
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    with pytest.raises(SessionError, match="no recent status"):
        session.load_policy(timeout=timeout)
    assert sent == [pytest.approx(waited, abs=0.1)]


def test_the_operator_screen_loads_another_policy(tmp_path, monkeypatch):
    session = make_fake_session(tmp_path, _policy_cfg(tmp_path))
    fields = {**READY, "command_hz": 0}
    recorder = dict(IDLE)

    def status():
        now = time.monotonic_ns()
        nodes = {"policy": fields, "recorder": recorder}
        return {
            n: {"role": "controller", "t_ns": now, "fields": f}
            for n, f in nodes.items()
        }

    calls = []
    monkeypatch.setattr(session, "status", status)
    monkeypatch.setattr(
        session, "load_policy", lambda kwargs, factory: calls.append((kwargs, factory))
    )
    backend = SessionBackend(lambda: session, mode="run")
    backend.session = session
    backend._busy = False
    notices = []
    backend._publish = notices.append

    def operation():
        (op,) = (
            o for o in backend._snapshot().operations if o.command == "load_policy"
        )
        return op

    assert operation().enabled
    backend.submit("load_policy factory=m:g kwargs.a='x y'")
    command, _ = backend._queue.get_nowait()
    assert not operation().enabled  # while it loads
    backend._execute(session, command)
    backend._busy = False
    assert calls == [({"a": "x y"}, "m:g")] and backend._phase == "ready"
    assert notices[-1] == LogEvent('the policy is loaded: m:f {"a": 1}')
    with pytest.raises(ConfigError, match="expected <key>"):
        backend._execute(session, "load_policy checkpoint")
    recorder["state"] = "stopped"
    assert "neither saved nor discarded" in operation().reason
    backend.submit("load_policy")
    assert backend._queue.empty() and "neither saved" in notices[-1].text

    session.cfg = load_config("examples/mock/config.yaml")
    assert all(o.command != "load_policy" for o in backend._snapshot().operations)


def test_the_plain_input_says_how_a_load_ended(tmp_path, monkeypatch, capsys):
    """Before it takes the next line: else that episode could run the old policy."""
    session = make_fake_session(tmp_path, _policy_cfg(tmp_path))
    done: list[str] = []
    load = Mock(side_effect=[SessionError("it was not loaded (no such file)"), None])
    monkeypatch.setattr(session, "load_policy", load)
    monkeypatch.setattr(session, "start", done.append)
    monkeypatch.setattr(session, "status", lambda: {"policy": {"fields": READY}})
    lines = iter(
        [
            "load_policy kwargs.a='x y'",
            "load_policy checkpoint",
            "load_policy factory=m:f",
            "start b",
            "quit",
        ]
    )
    shown = []

    def read(prompt):
        shown.append(capsys.readouterr().out.splitlines())
        return next(lines)

    monkeypatch.setattr("builtins.input", read)
    cli._plain_loop(session)
    loading = "loading the policy; Ctrl-C sends ESTOP"
    assert shown[1] == [loading, "error: it was not loaded (no such file)"]
    assert shown[2] == ["error: 'checkpoint': expected <key>[.<key>...]=<value>"]
    assert shown[3] == [loading, 'the policy is loaded: m:f {"a": 1}']
    assert [c.args for c in load.call_args_list] == [({"a": "x y"},), (None,)]
    assert [c.kwargs["factory"] for c in load.call_args_list] == [None, "m:f"]
    assert done == ["b"]
    session.client.send.assert_not_called()


def test_the_policy_row_shows_a_refused_load():
    load = {"id": 1, "state": "refused", "error": "ValueError: other sensors"}
    _, detail = RENDERERS["controller"]({"state": "ready", "policy_load": load})
    assert detail.plain == "policy not loaded: ValueError: other sensors"
    load |= {"state": "loaded", "error": ""}
    _, detail = RENDERERS["controller"]({"state": "ready", "policy_load": load})
    assert detail.plain == ""


# -- the mock dataflow -------------------------------------------------------------


@pytest.mark.e2e
def test_two_episodes_with_two_checkpoints_in_one_run(tmp_path, tests_pythonpath):
    project = mock_project(tmp_path / ".roboloom")
    path = project / "nodes" / "policy.yaml"
    node = yaml.safe_load(path.read_text())
    node["hooks"] = [{"factory": "policies:closing_events", "name": "events"}]
    path.write_text(yaml.safe_dump(node))
    logs = tmp_path / "logs"
    with Session.launch(
        project / "config.yaml",
        options=["policy"],
        sensors=["camera"],
        policy="policies:creep",
        policy_kwargs={"step": 5.0, "horizon": 2},
        log_dir=logs,
    ) as s:
        s.wait_ready(60)
        s.record("creep", 1.0)

        ages = []
        seen = threading.Event()

        def watch() -> None:  # the node's status while the model loads for 2 s
            while not seen.is_set():
                item = s.status()["policy"]
                if item["fields"]["state"] == "loading":
                    ages.append((time.monotonic_ns() - item["t_ns"]) / S)
                time.sleep(0.05)

        watcher = threading.Thread(target=watch)
        watcher.start()
        try:
            s.load_policy({"step": 9.0, "load_s": 2.0})
        finally:
            seen.set()
            watcher.join()
        assert len(ages) > 10 and max(ages) < 1.0, ages
        s.record("creep", 1.0)  # at once: the status says ready

        with pytest.raises(SessionError, match="the previous policy stays; log "):
            s.load_policy(factory="policies:broken")
        s.record("creep", 1.0)
        s.wait_saves()
        root = Path(s.cfg.output)
        s.start("creep")
        with pytest.raises(SessionError, match="being recorded"):
            s.load_policy()
        s.discard()
    lines = (root / "meta" / "roboloom_episodes.jsonl").read_text().splitlines()
    used = [json.loads(line)["controllers"]["policy"]["policy"] for line in lines]
    slow = {"step": 9.0, "horizon": 2, "load_s": 2.0}
    assert [p["kwargs"] for p in used] == [{"step": 5.0, "horizon": 2}, slow, slow]
    assert {p["factory"] for p in used} == {"policies:creep"}
    log = (logs / "policy.log").read_text()
    assert "must return an object with reset() and infer()" in log
    assert log.count("closing the events") == 2  # one per loaded policy
    from lerobot.datasets import LeRobotDataset

    rows = LeRobotDataset(s.cfg.repo_id, root=root).hf_dataset
    action = np.asarray(rows["action"], dtype=float)[:, 0]
    index = np.asarray(rows["episode_index"])
    moved = [np.ptp(action[index == k]) for k in range(3)]
    assert moved[1] > 1.3 * moved[0], moved  # the second one steps further


@pytest.mark.e2e
def test_no_load_blocks_for_good_while_inferences_hold_the_policy_node(
    tmp_path, tests_pythonpath
):
    """dora drops what is sent in the middle of a synchronous inference: here the `stop`,
    the `discard` and the first `load_policy`. Sent again, the load succeeds."""
    project = mock_project(tmp_path / ".roboloom")
    with Session.launch(
        project / "config.yaml",
        options=["policy"],
        sensors=["camera"],
        policy="policies:creep",
        policy_kwargs={"horizon": 8, "infer_s": 1.0},
        log_dir=tmp_path / "logs",
        screen=False,
    ) as s:
        s.wait_ready(60)
        s.start("creep")
        time.sleep(0.25)
        s.stop()
        s.discard()
        refused = []
        for _ in range(10):  # each may be lost again while the episode goes on
            try:
                s.load_policy({"infer_s": 0.0}, timeout=15)
                break
            except SessionError as exc:
                refused.append(str(exc))
        else:
            pytest.fail("\n".join(refused))
        s.record("creep", 0.5)
        (result,) = s.wait_saves()
    assert result.saved, result
