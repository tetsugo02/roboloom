"""What a hook asks of the session: a line for the operator (`notify`), the end of the
episode or a takeover by the leader (`request`), from a policy node or the `hooks` node."""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

import numpy as np
import pytest
import yaml
from conftest import add_tests_pythonpath, make_fake_session, run_session_node
from test_episode_hooks import with_hooks
from test_operator_backends import FakeSession, Notices, _signals, ready
from test_policy_hooks import Policy
from test_policy_interpolation import _state
from test_policy_observation import _controller
from test_policy_takeover import OPTIONS, _intent
from test_policy_takeover import _project as _teleop_project
from test_policy_takeover import _state as _teleop_state
from test_teleop_sync import tree as sync_tree

from roboloom.config import load_config, parse_config
from roboloom.core.protocol import Envelope, Publisher
from roboloom.errors import ConfigError
from roboloom.hooks import (
    EpisodeEnded,
    EpisodeSaved,
    EpisodeStarted,
    Hook,
    HookChain,
    HookLink,
    HookSpec,
    Requirements,
    StepContext,
)
from roboloom.hooks.config import (
    BoundHook,
    build_episode_hooks,
    build_hooks,
    parse_episode_hooks,
    parse_hooks,
)
from roboloom.hooks.link import HookOutbox
from roboloom.recording import episodes
from roboloom.runtime import node
from roboloom.runtime.flow import build_flow
from roboloom.runtime.session import Session
from roboloom.ui.backend import RecordingPlan, SessionBackend
from roboloom.ui.models import LogEvent, Signal, Snapshot

MS = 1_000_000


class Asks(Hook):
    """Says and asks for what `says` maps a step to, or in every one (key None)."""

    def __init__(self, says=None, requests=(), sources=("policy",), writes=()):
        self.says, self.wanted = says or {}, tuple(requests)
        self.sources, self.writes = tuple(sources), tuple(writes)
        self.events: list = []

    def requirements(self):
        return Requirements(
            requests=self.wanted, sources=self.sources, writes=self.writes
        )

    def step(self, action, ctx):
        for command, text in [*self.says.get(ctx.step, ()), *self.says.get(None, ())]:
            if command == "notify":
                ctx.notify(text)
            else:
                ctx.request(command, text)

    def on_event(self, event):
        self.events.append(event)


# -- the configuration ---------------------------------------------------------------------

NAMES = ("follower.a", "follower.b")
SPEC = HookSpec(NAMES, ("rad", "rad"), (), {}, 10, 10, 10, ("policy", "teleop"))


def _parse(entry, **settings):
    return parse_hooks([{"factory": "x:y", **entry}], NAMES, **settings)


def test_the_yaml_says_what_a_hook_may_ask_for():
    (entry,) = _parse({"requests": ["teleop", "stop"]}, teleop=True)
    assert entry.requests == ("teleop", "stop")
    assert _parse({})[0].requests == ()
    raw = [{"factory": "x:y", "requests": ["stop"]}, {"factory": "x:z"}]
    hooks = parse_episode_hooks(raw, "nodes/hooks.yaml")
    assert [hook["requests"] for hook in hooks] == [["stop"], []]


@pytest.mark.parametrize(
    ("entry", "settings", "problem"),
    [
        ({"requests": ["home"]}, {}, r"requests: names must be unique and from"),
        ({"requests": "stop"}, {}, "requests: expected a list"),
        ({"requests": ["stop", "stop"]}, {}, "requests: names must be unique"),
        ({"requests": ["teleop"]}, {}, r"requests: \[teleop\] requires teleop:"),
        (
            {"requests": ["teleop"]},
            {"teleop": True, "teleop_sync": True},
            r"requests: \[teleop\] is not available with teleop_sync",
        ),
    ],
)
def test_a_wrong_permission_is_refused(entry, settings, problem):
    with pytest.raises(ConfigError, match=problem):
        _parse(entry, **settings)


def test_a_policy_server_cannot_ask():
    entry = [{"from": "policy", "requests": ["stop"]}]
    assert parse_hooks(entry, NAMES)[0].requests == ("stop",)
    with pytest.raises(ConfigError, match="requests requires backend: process"):
        parse_hooks(entry, NAMES, backend="server")
    from roboloom.policy import PolicySpec
    from roboloom.policy.remote import _ServerHooks

    class Alarm(Hook):
        def requirements(self):
            return Requirements(requests=("stop",))

    served = _ServerHooks(Policy([Alarm()]))
    with pytest.raises(ConfigError, match="remote event hooks cannot ask for stop"):
        served.bind(PolicySpec({}, NAMES, 10, 10))


@pytest.mark.parametrize("where", ["policy", "hooks"])
def test_no_hook_starts_a_takeover_that_moves_the_leader(where):
    """With teleop_sync the leader's arms would move by their motors, and nobody has
    pressed anything."""
    tree = sync_tree()
    entry = {"factory": "x:y", "requests": ["teleop", "stop"]}
    if where == "policy":
        tree["controllers"]["policy"]["hooks"] = [entry]
    else:
        tree["hooks"] = {"hooks": [entry]}
    with pytest.raises(ConfigError, match="not available with teleop_sync"):
        parse_config(tree)
    entry["requests"] = ["stop"]
    assert parse_config(tree)
    entry["requests"], tree["controllers"]["policy"]["teleop_sync"] = ["teleop"], None
    del tree["controllers"]["policy"]["teleop_sync"]
    assert parse_config(tree)


def test_a_hook_that_wants_more_than_the_yaml_allows_is_refused_at_load(monkeypatch):
    def load(entries, *offered):
        return build_hooks(parse_hooks(entries, NAMES, teleop=True), offered, SPEC)

    monkeypatch.setattr(
        "roboloom.hooks.config.load_reference",
        lambda *_: lambda: Asks(requests=("teleop", "stop")),
    )
    allowed = {"factory": "x:y", "name": "grip", "requests": ["stop"]}
    with pytest.raises(ConfigError, match=r"hook grip: it asks for teleop, which"):
        load([allowed])
    (bound,) = load([{**allowed, "requests": ["stop", "teleop"]}])
    assert bound.link.requests == ("stop", "teleop") and bound.hook.link is bound.link
    # one the policy brings needs its entry, as for `writes`
    asks = Asks(requests=("stop",))
    with pytest.raises(ConfigError, match=r"- from: policy\n  requests: \[stop\]"):
        load([], asks)
    asks.writes = ("follower.a",)
    lines = r"- from: policy\n  writes: \[follower.a\]\n  requests: \[stop\]"
    with pytest.raises(ConfigError, match=lines):
        load([], asks)
    entry = {"from": "policy", "writes": ["follower.a"], "requests": ["stop"]}
    assert load([entry], asks)[0].link.requests == ("stop",)
    wrong = Asks(requests=("home",))
    with pytest.raises(ConfigError, match="hook requests: names must be"):
        load([{"from": "policy"}], wrong)


def test_an_episode_hook_wants_no_more_than_the_yaml_allows(tmp_path):
    entry = {"factory": "x:y", "kwargs": {}, "name": "door", "check_start": False}

    class Door(Hook):
        def requirements(self):
            return Requirements(requests=("stop",))

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("roboloom.hooks.config.load_reference", lambda *_: Door)
        with pytest.raises(ConfigError, match="hook door: it asks for stop"):
            build_episode_hooks([{**entry, "requests": []}], SPEC, HookOutbox().link)
        entry["requests"] = ["stop"]
        (bound,) = build_episode_hooks([entry], SPEC, HookOutbox().link)
    assert bound.link.requests == ("stop",)


def test_a_connect_of_ones_own_is_not_called():
    """A class without the base of roboloom may have a method of that name."""

    class Duck:
        def connect(self):
            raise AssertionError

        def step(self, action, ctx):
            ctx.request("stop", "seen")

    outbox = HookOutbox()
    (bound,) = build_hooks([], [Duck()], SPEC, connect=outbox.link)
    chain = HookChain([bound])
    chain.emit(EpisodeStarted("pick", 0, None, 1.0, 7))  # it hears of no events, but
    ctx = StepContext("policy", 0, 0, 10, "pick", 0, NAMES)
    chain.run(np.zeros(2), ctx)
    (message,) = outbox.take()  # its request says the episode
    assert (message["command"], message["text"]) == ("stop", "seen")
    assert (message["episode"], message["allowed"]) == (7, False)
    chain.close()


def test_a_frozen_hook_gets_its_link_too():
    """A hook without a state of its own may be a frozen dataclass."""

    @dataclass(frozen=True)
    class Limit(Hook):
        most: float = 1.0

    hook = Limit()
    (bound,) = build_hooks([], [hook], SPEC, connect=HookOutbox().link)
    assert hook.link is bound.link


class Lamp(Hook):
    """Has used the name `link` since before hooks got one: for its device."""

    def __init__(self):
        self.link = {"port": "lamp"}


class ClassLamp(Hook):
    link: ClassVar = {"port": "lamp"}


class PropertyLamp(Hook):
    @property
    def link(self):
        return {"port": "lamp"}


class SlotLamp(Lamp):
    __slots__ = ("link",)


@pytest.mark.parametrize("kind", [Lamp, ClassLamp, PropertyLamp, SlotLamp])
@pytest.mark.parametrize("where", ["policy", "hooks"])
def test_a_hook_keeps_a_link_of_its_own(monkeypatch, caplog, kind, where):
    def step(self, action, ctx):
        ctx.notify(self.link["port"])

    outbox = HookOutbox()
    if where == "policy":
        monkeypatch.setattr(kind, "step", step, raising=False)
        (bound,) = build_hooks([], [kind()], SPEC, connect=outbox.link)
        chain = HookChain([bound])
        chain.run(np.zeros(2), StepContext("policy", 0, 0, 10, "pick", 0, NAMES))
        chain.close()
        assert [m["text"] for m in outbox.take()] == ["lamp"]  # `ctx` still has its own
        assert chain.entries[0].stats.errors == 0
    else:
        monkeypatch.setattr("roboloom.hooks.config.load_reference", lambda *_: kind)
        entries = parse_episode_hooks([{"factory": "x:y"}], "nodes/hooks.yaml")
        (bound,) = build_episode_hooks(entries, SPEC, outbox.link)
    assert bound.hook.link == {"port": "lamp"}
    assert f"hook {kind.__name__}:0: it has a `link` of its own" in caplog.text


def test_a_hook_that_is_built_again_gets_the_new_link(caplog):
    """A policy may bring the same hooks each time they are bound."""
    hook, outbox = Hook(), HookOutbox()
    for connect in (HookOutbox().link, outbox.link):
        build_hooks([], [hook], SPEC, connect=connect)
    hook.link.notify("hello")
    assert [m["text"] for m in outbox.take()] == ["hello"] and not caplog.records


# -- the link ------------------------------------------------------------------------------


@pytest.fixture
def outbox():
    box = HookOutbox()
    box.now = 0
    box.clock = lambda: box.now
    return box


def test_the_same_text_in_every_step_is_shown_now_and_then(outbox):
    link = outbox.link("grip")
    for _ in range(300):  # 10 s at 30 Hz
        link.notify("it slips")
        outbox.now += 1000 * MS // 30
    assert [m["text"] for m in outbox.take()] == ["it slips"] * 2
    link.episode = 2  # the next episode is another matter
    link.notify("it slips")
    link.notify("it slips", "warn")
    assert len(outbox.take()) == 2


def test_a_flood_of_notes_is_cut_and_said(outbox):
    link = outbox.link("grip")
    for k in range(300):
        link.notify(f"force {k}")
        outbox.now += 10 * MS
    link.notify("the cable is off", "error")  # another level is not lost in it
    texts = [m["text"] for m in outbox.take()]
    assert texts == [*(f"force {k}" for k in range(5)), "the cable is off"]
    outbox.now += 5000 * MS
    link.notify("x" * 300)
    (message,) = outbox.take()
    assert len(message["text"]) == 256
    assert message["text"].endswith(" (+295 not shown)")


def test_a_request_in_every_step_is_sent_now_and_then(outbox):
    link = outbox.link("grip", ["stop"])
    for _ in range(60):  # 1 s at 60 Hz
        link.request("stop", "  it\nslipped ")
        link.request("teleop")
        outbox.now += 1000 * MS // 60
    messages = outbox.take()
    assert 10 <= len(messages) <= 12
    assert (messages[0]["command"], messages[0]["text"]) == ("stop", "it slipped")
    assert messages[0]["allowed"] is True and messages[1]["allowed"] is False
    json.dumps(messages)
    link.request("stop")
    link.started(2)  # at once in another episode
    link.request("stop")
    assert [m["episode"] for m in outbox.take()][-1] == 2


def test_a_clock_that_was_set_back_silences_nobody(outbox):
    """`check-policy` goes over to the recording's time, which has passed already, after
    the hooks were loaded."""
    link = outbox.link("grip", ["stop"])
    outbox.now = 900_000 * MS
    for k in range(5):
        link.notify(f"loaded {k}")
    link.request("stop")
    outbox.now = 0
    link.notify("it slips")
    link.request("stop")
    assert [m["text"] for m in outbox.take()][-2:] == ["it slips", ""]


class Uploads(Hook):
    """Its handler of `kind` works until `go` is set, and then asks to stop."""

    def __init__(self, kind=""):
        self.kind, self.go = kind, threading.Event()

    def on_event(self, event):
        if event.kind == self.kind:
            assert self.go.wait(5)
            self.link.request("stop", "handler")


def _saved_event(ident):
    return EpisodeSaved("pick", ident, 0, "/data", 5, None, {}, ())


def _door(hook):
    link = (outbox := HookOutbox()).link("door", ["stop"])
    hook.connect(link)
    return outbox, HookChain([BoundHook(hook, "door", Requirements(), {}, link)])


@pytest.mark.parametrize("behind", [False, True])
def test_a_thread_of_a_hook_asks_about_the_running_episode(
    tmp_path, monkeypatch, behind
):
    """With background saves the events of the episode before come during this one: a
    watcher that asks to stop then means this one, also while the hook is still busy with
    them."""
    hook = Uploads("episode_saved" if behind else "")
    outbox, chain = _door(hook)
    chain.emit(EpisodeStarted("pick", 0, None, 1.0, 1))
    late = [_saved_event(1), EpisodeStarted("pick", 1, None, 2.0, 2)]
    for event in late if behind else reversed(late):
        chain.emit(event)
    if not behind:
        chain.close()  # all are handled
    hook.link.request("stop", "the door is open")
    (message,) = outbox.take()
    assert message["episode"] == 2
    hook.go.set()
    chain.close()

    project = _teleop_project(tmp_path).parent
    entry = {"factory": "x:y", "name": "door", "requests": ["stop"]}
    cfg = load_config(with_hooks(project, entry), options=[])
    sent, _ = _drive(
        tmp_path,
        monkeypatch,
        cfg,
        (b"", _status("controller", state="following")),
        (b"", _status("hooks", state="ready")),
        (_command("start", 2), _report("start", id=2, ok=True)),
        (b"", _asks(**{**message, "text": "", "node": "hooks"})),
        (b"", NOTHING),
        *END,
        (b"", lambda: ("request_hooks_closed", None)),
    )
    assert [(k["command"], k["accepted"]) for k in _saved(sent)] == [("stop", True)]


def test_a_handler_that_is_behind_does_not_end_the_next_episode():
    hook = Uploads("episode_ended")
    outbox, chain = _door(hook)
    chain.emit(EpisodeStarted("pick", 0, None, 1.0, 1))
    chain.emit(EpisodeEnded("pick", "stopped", "", 0, None, *[None] * 5, 1.0, 1.0, 1))
    chain.emit(EpisodeStarted("pick", 1, None, 2.0, 2))
    hook.go.set()
    chain.close()
    (message,) = outbox.take()
    assert (message["text"], message["episode"]) == ("handler", 1)


def test_a_request_the_session_does_not_know_is_refused(outbox):
    with pytest.raises(ValueError, match="expected teleop or stop, not 'home'"):
        outbox.link("grip").request("home")
    HookLink().request("stop")  # on a policy server, say: it goes nowhere


def test_a_message_has_the_time_the_hook_sent_it_at():
    outbox = HookOutbox()
    before = time.monotonic_ns()
    outbox.link("grip").notify("hello")
    after = time.monotonic_ns()
    ((sent, _),) = outbox.stamped()
    assert before <= sent <= after


# -- the dataflow --------------------------------------------------------------------------


@pytest.fixture
def cfg(tmp_path):
    """Rakuda2 (mock) with a policy, its teleoperation and a hook that may ask."""
    return load_config(_with_hook(tmp_path), options=OPTIONS)


def _with_hook(tmp_path, **entry) -> Path:
    path = _teleop_project(tmp_path)
    file = path.parent / "nodes/policy_teleop.yaml"
    node = yaml.safe_load(file.read_text())
    hook = {"factory": "policies:asks", "name": "grip", "requests": ["teleop", "stop"]}
    node["hooks"] = [{**hook, **entry}]
    file.write_text(yaml.safe_dump(node))
    return path


def test_a_policy_node_can_send_what_its_hooks_ask(cfg):
    nodes = {n["id"]: n for n in build_flow(cfg)["nodes"]}
    assert "hook_request" in nodes["policy"]["outputs"]
    source = {"source": "policy/hook_request", "queue_size": 100}
    assert nodes["session"]["inputs"]["request_policy"] == source
    assert nodes["session"]["outputs"] == ["control"]
    policy = cfg.controllers["policy"]
    policy.hook_entries = ()  # the policy may bring hooks of its own ...
    assert build_flow(cfg)["nodes"][-1]["inputs"]["request_policy"] == source
    policy.backend = "server"  # ... which a server's cannot send from here
    flow = {n["id"]: n for n in build_flow(cfg)["nodes"]}
    assert "request_policy" not in flow["session"]["inputs"]
    assert "hook_request" not in flow["policy"]["outputs"]


def test_a_dataflow_without_a_policy_has_no_trace_of_requests(tmp_path):
    cfg = load_config(_teleop_project(tmp_path), options=[])
    assert "hook_request" not in json.dumps(build_flow(cfg))


# -- the session node ----------------------------------------------------------------------


def _command(name, ident, **fields):
    line = {"id": ident, "command": name, "task": "pick", **fields}
    return (json.dumps(line) + "\n").encode()


def _status(name, **fields):
    return lambda: (
        f"{name}_status",
        Publisher(name).make("status", {"fields": fields}),
    )


def _report(command, **fields):
    payload = {"command": command, **fields}
    return lambda: ("report", Publisher("recorder").make("report", payload))


def _asks(command, text="", *, ago_ms=0, node="policy", **fields):
    """A hook of `node` asked `ago_ms` before the session node takes it."""
    message = {
        "hook": "grip",
        "command": command,
        "episode": 1,
        "text": text,
        "level": "info",
        "fields": {},
        "allowed": True,
        **fields,
    }

    def make():
        asked = time.monotonic_ns() - ago_ms * MS
        return f"request_{node}", Publisher(node).make("hook_request", message, asked)

    return make


NOTHING = lambda: (None, None)
HOLDS = _status("follower", mode="HOLD")
READY = [(b"", _status("policy", state="ready", control="hold")), (b"", HOLDS)]
START = [
    (_command("start", 1), _report("start", id=1, ok=True)),
    (
        b"",
        _status("policy", state="running", control="policy", running=True, episode=1),
    ),
]


def _drive(tmp_path, monkeypatch, cfg, *steps, step_ms=10):
    """Run the session node: a step is what its FIFO holds, and the event it gets then."""
    steps = [*READY, *steps, (b"quit\n", _report("quit"))]
    events = iter([event for _, event in steps])
    told: list = []
    sent, reports, *_ = run_session_node(
        tmp_path,
        monkeypatch,
        [read for read, _ in steps] + [b""] * 3,
        cfg=cfg,
        events=lambda node, now: next(events, _report("quit"))(),
        step_ns=step_ms * MS,
        others=told,
    )
    assert next(events, None) is None  # all were taken
    return sent, reports


def _saved(sent) -> list[dict]:
    (save,) = [m for m in sent if m["command"] == "save"]
    return save.get("requests", [])


END = [
    (_command("stop", 8), _report("stop", id=8, ok=True)),
    (_command("save", 9), NOTHING),
]


def test_a_takeover_goes_out_like_the_operators(tmp_path, monkeypatch, cfg):
    sent, reports = _drive(
        tmp_path,
        monkeypatch,
        cfg,
        *START,
        (b"", _asks("teleop", "it slipped")),
        (b"", NOTHING),
        *END,
    )
    (teleop,) = [m for m in sent if m["command"] == "teleop"]
    assert teleop == {
        "command": "teleop",
        "task": "",
        "requested_by": "grip",
        "reason": "it slipped",
    }
    (note,) = [r for r in reports if "note" in r]
    text = "grip hands over to the leader (it slipped)"
    assert note == {"note": text, "level": "warn", "hook": "grip"}
    (kept,) = _saved(sent)
    assert kept.pop("t_s") == pytest.approx(0.02)
    assert kept == {
        "hook": "grip",
        "command": "teleop",
        "reason": "it slipped",
        "accepted": True,
        "refused": "",
    }


def test_a_stop_is_told_to_the_process_that_runs_the_episode(
    tmp_path, monkeypatch, cfg
):
    """Its loop would go on recording an episode stopped behind its back."""
    asked = (b"", _asks("stop", "placed"))
    sent, reports = _drive(
        tmp_path, monkeypatch, cfg, *START, asked, (b"", NOTHING), *END
    )
    assert [m["command"] for m in sent] == ["start", "stop", "save", "quit"]
    assert "requested_by" not in sent[1]  # the operator process's own
    (note,) = [r for r in reports if "note" in r]
    assert note == {
        "note": "grip asks to stop: placed",
        "level": "warn",
        "hook": "grip",
        "hook_request": {
            "command": "stop",
            "hook": "grip",
            "reason": "placed",
            "episode": 1,
        },
    }
    assert [(k["command"], k["accepted"]) for k in _saved(sent)] == [("stop", True)]


def test_an_episode_without_a_process_of_its_own_is_stopped_here(
    tmp_path, monkeypatch, cfg
):
    """`roboloom session start` from another terminal: no loop waits for its end."""
    sent, _ = _drive(
        tmp_path,
        monkeypatch,
        cfg,
        (b"start pick\n", _report("start", id=None, ok=True)),
        (b"", _asks("stop", episode=None)),
        (b"", NOTHING),
        (b"", _asks("teleop", episode=None)),  # over
        (b"", NOTHING),
    )
    assert [m["command"] for m in sent] == ["start", "stop", "quit"]


def test_asking_in_every_step_counts_once(tmp_path, monkeypatch, cfg):
    def drives(who):
        fields = {"state": "running", "running": True, "episode": 1}
        return (b"", _status("policy", control=who, **fields))

    every_step = [(b"", _asks("teleop")), (b"", _asks("stop"))] * 5
    sent, reports = _drive(
        tmp_path,
        monkeypatch,
        cfg,
        (b"", _status("recorder", state="idle")),
        *START,
        *every_step,
        drives("teleop"),
        (_command("policy", 5), NOTHING),  # after a handback they count again
        drives("policy"),
        *every_step,
        (b"", NOTHING),
        *END,
    )
    commands = [m["command"] for m in sent]
    assert commands == ["start", "teleop", "policy", "teleop", "stop", "save", "quit"]
    asked = [k["command"] for k in _saved(sent)]
    assert asked == ["teleop", "stop"] * 2
    assert len([r for r in reports if "note" in r]) == 4


@pytest.mark.parametrize(
    ("before", "ask", "refused", "level"),
    [
        ([(_command("estop", 5), NOTHING)], {}, "ESTOP was sent", "info"),
        ([(_command("release", 5), NOTHING)], {}, "release was sent", "info"),
        (  # pressed after the hook had asked
            [(_command("teleop", 5), NOTHING)],
            {"ago_ms": 25},
            "the operator's teleop came first",
            "info",
        ),
        (
            [(_command("teleop", 5), NOTHING), (b"", NOTHING)],
            {},
            "the leader drives already",
            "info",
        ),
        (
            [(b"", _status("follower", mode="FAULT", reason="overload"))],
            {},
            "follower latched FAULT (overload): restart required",
            "warn",
        ),
        (
            [(b"", _status("follower", mode="HOLD", home_state="moving"))],
            {},
            "follower is moving home",
            "warn",
        ),
        (
            [(b"", _status("policy", state="failed", running=False, episode=1))],
            {},
            "the policy has stopped",
            "warn",
        ),
        ([], {"allowed": False}, "requests: in its YAML entry", "warn"),
    ],
    ids=["estop", "release", "operator", "teleop", "fault", "home", "failed", "yaml"],
)
def test_a_takeover_that_may_not_happen_is_refused_and_kept(
    tmp_path, monkeypatch, cfg, before, ask, refused, level
):
    sent, reports = _drive(
        tmp_path,
        monkeypatch,
        cfg,
        *START,
        *before,
        (b"", _asks("teleop", "it slipped", **ask)),
        (b"", NOTHING),
        *END,
    )
    assert not any("requested_by" in m for m in sent)
    (kept,) = _saved(sent)
    assert kept["accepted"] is False and refused in kept["refused"]
    (note,) = [r for r in reports if "note" in r]
    assert note["level"] == level and refused in note["note"]
    assert note["note"].startswith("grip asks for teleop (it slipped): refused, ")


def test_the_yaml_is_asked_again_in_the_session_node(tmp_path, monkeypatch):
    path = _with_hook(tmp_path, requests=["stop"])
    cfg = load_config(path, options=OPTIONS)
    sent, _ = _drive(
        tmp_path, monkeypatch, cfg, *START, (b"", _asks("teleop")), (b"", NOTHING), *END
    )
    (kept,) = _saved(sent)
    assert "requests: in its YAML entry does not allow it" in kept["refused"]


def test_a_command_still_in_the_fifo_comes_before_a_request(tmp_path, monkeypatch, cfg):
    """The request was taken first, but the operator pressed Stop before the session node
    could look."""
    sent, reports = _drive(
        tmp_path,
        monkeypatch,
        cfg,
        *START,
        (b"", _asks("teleop")),
        (_command("stop", 8)[:9], NOTHING),  # not all of the line is there yet
        (_command("stop", 8)[9:], _report("stop", id=8, ok=True)),
        (_command("save", 9), NOTHING),
    )
    assert [m["command"] for m in sent] == ["start", "stop", "save", "quit"]
    (note,) = [r for r in reports if "note" in r]
    assert note["note"] == "grip asks for teleop: ignored, its episode is not running"
    assert note["level"] == "info"
    assert "requests" not in sent[2]


@pytest.mark.parametrize("case", ["before", "after", "earlier", "other"])
def test_a_request_of_another_episode_is_dropped(tmp_path, monkeypatch, cfg, case):
    late = {
        "before": [(b"", _asks("stop")), (b"", NOTHING), *START],
        "after": [*START, *END[:1], (b"", _asks("stop")), (b"", NOTHING)],
        "earlier": [*START, (b"", _asks("stop", ago_ms=500)), (b"", NOTHING)],
        "other": [*START, (b"", _asks("stop", episode=0)), (b"", NOTHING)],
    }[case]
    late += [late[0], (b"", NOTHING)] if case == "before" else []
    _, reports = _drive(tmp_path, monkeypatch, cfg, *late)
    notes = [r for r in reports if "note" in r]
    if case == "before":  # and the same one counts once its episode runs
        assert "hook_request" in notes.pop()
    (note,) = notes
    assert "ignored, its episode is not running" in note["note"]
    assert "hook" not in note  # no bell


def test_a_start_the_recorder_refused_is_no_episode(tmp_path, monkeypatch, cfg):
    _, reports = _drive(
        tmp_path,
        monkeypatch,
        cfg,
        (_command("start", 1), _report("start", id=1, error="no space")),
        (b"", _asks("teleop")),
        (b"", NOTHING),
    )
    (note,) = [r for r in reports if "note" in r]
    assert "ignored" in note["note"]


def test_nobody_hands_over_once_the_operator_is_gone(tmp_path, monkeypatch, cfg):
    monkeypatch.setattr(node, "OPERATOR_GONE_NS", 30 * MS)
    monkeypatch.setattr(node, "QUIT_AFTER_NS", 1000 * MS)
    held = BlockingIOError()
    sent, _ = _drive(
        tmp_path,
        monkeypatch,
        cfg,
        (b'{"command": "attach"}\n', NOTHING),
        (_command("start", 1), _report("start", id=1, ok=True)),
        (held, _asks("teleop")),
        *[(b"", _asks("teleop"))] * 8,  # no writer has the FIFO open
    )
    commands = [m["command"] for m in sent]
    assert "teleop" not in commands and commands[:2] == ["start", "discard"]


def test_what_a_hook_says_is_shown_at_any_time(tmp_path, monkeypatch, cfg):
    _, reports = _drive(
        tmp_path,
        monkeypatch,
        cfg,
        (b"", _asks("notify", "grip worn", level="warn", episode=None)),
        (b"", lambda: ("request_policy", Publisher("policy").make("else", {}))),
        (b"", lambda: ("request_policy_closed", None)),
    )
    assert reports == [{"note": "grip: grip worn", "level": "warn", "hook": "grip"}]


def test_a_policys_hook_keeps_values_with_its_notes(tmp_path, monkeypatch, cfg):
    more = [{"hook": hook, "command": "record"} for hook in ("grip", "gate")]
    asks = _asks("record", fields={"score": 1}, more=more)  # several at once
    _, reports = _drive(tmp_path, monkeypatch, cfg, *START, *[(b"", asks)] * 3)
    notes = [r["note"] for r in reports if "note" in r]
    assert [note.split(":")[0] for note in notes] == ["grip", "gate"]
    assert all("uses ctx.note" in note for note in notes)


def test_a_message_nobody_can_read_does_not_end_the_node(tmp_path, monkeypatch, cfg):
    sent, _ = _drive(
        tmp_path,
        monkeypatch,
        cfg,
        *START,
        (b"", lambda: ("request_policy", Publisher("policy").make("hook_request", {}))),
        (b"", _asks("teleop", episode=[1])),
        (_command("estop", 5), NOTHING),
    )
    assert [m["command"] for m in sent] == ["start", "estop", "quit"]


def test_a_run_that_ended_early_keeps_what_was_asked(tmp_path, monkeypatch, cfg):
    cause = {"ended": "fault", "node": "follower", "reason": "overload"}
    sent, _ = _drive(
        tmp_path,
        monkeypatch,
        cfg,
        *START,
        (b"", _asks("stop", "force")),
        (b"", NOTHING),
        (_command("discard", 5, aborted=cause), NOTHING),
        (_command("start", 6), _report("start", id=6, ok=True)),
        *END,
    )
    (discard,) = [m for m in sent if m["command"] == "discard"]
    assert discard["requests"][0]["reason"] == "force"
    assert _saved(sent) == []  # the next episode starts without them


def test_an_episode_hook_asks_in_the_same_way(tmp_path, monkeypatch):
    """Collection: the leader drives already, but the episode can be stopped."""
    project = _teleop_project(tmp_path).parent
    entry = {"factory": "x:y", "name": "door", "requests": ["stop", "teleop"]}
    cfg = load_config(with_hooks(project, entry), options=[])

    def asks(command, episode=1):
        return _asks(command, node="hooks", hook="door", episode=episode)

    ends = lambda: ("request_hooks_closed", None)
    sent, reports = _drive(
        tmp_path,
        monkeypatch,
        cfg,
        (b"", _status("controller", state="following")),
        (b"", _status("hooks", state="ready")),
        (_command("start", 1), _report("start", id=1, ok=True)),
        (b"", _status("recorder", state="recording")),
        (b"", asks("teleop")),
        (b"", asks("stop")),
        (b"", NOTHING),
        *END[:1],
        # typed: the hooks node knows the episode by an id of the session's
        (b"discard\n", _report("discard", ok=True)),
        (b"", _status("recorder", state="idle")),
        (b"start place\n", _report("start", id=None, ok=True)),
        (b"", asks("stop", episode=-1)),
        (b"", ends),
    )
    kept = [r for r in reports if r.get("hook") == "door"]
    assert "the input already drives" in kept[0]["note"]
    assert kept[1]["hook_request"]["episode"] == 1
    assert kept[2]["hook_request"]["episode"] is None
    stops = [m for m in sent if m["command"] == "stop"]
    assert [m.get("requested_by") for m in stops] == [None, "door"]


# -- the policy node -----------------------------------------------------------------------


def _policy_node(monkeypatch, controller, *batches) -> list[tuple[str, Envelope]]:
    """Run the policy node's loop over these batches; returns what it sent."""
    publisher = Publisher("session")
    sent: list[tuple[str, Envelope]] = []
    pose = [2048.0] * len(controller.names)

    def events(batch):
        out = []
        for item in batch:
            if isinstance(item, dict):
                out.append(("session", publisher.make("session", item)))
            elif item == "state":
                state = _teleop_state(time.monotonic_ns(), pose)
                out.append(("state_follower", state))
            else:
                out.append((item, None))
        return out

    script = iter([*batches, [{"command": "quit"}]])
    monkeypatch.setattr(node, "_prepare", lambda *a, **kw: True)
    monkeypatch.setattr(node, "_events", lambda _: events(next(script)))
    monkeypatch.setattr(
        node, "_send", lambda _, output, msg: sent.append((output, msg))
    )
    node._policy(object(), controller)
    return sent


def _wired(cfg, *hooks, **entry):
    c = cfg.controllers["policy"]
    c.policy = Policy(hooks)
    entries = [{"from": "policy", "requests": ["teleop", "stop"], **entry}]
    c.hook_entries = parse_hooks(entries, c.names, teleop=True)
    c._bind_hooks()
    return c


START_1 = {"command": "start", "id": 1, "task": "task"}


def test_the_policy_node_sends_what_a_step_asked_after_its_command(cfg, monkeypatch):
    hook = Asks({0: [("notify", "closed"), ("teleop", "it slipped")]})
    c = _wired(cfg, hook)
    sent = _policy_node(
        monkeypatch, c, ["state"], [START_1, "state", "tick"], ["state", "tick"]
    )
    outputs = [output for output, _ in sent if output != "status"]
    asked = [m for output, m in sent if output == "hook_request"]
    assert [m.payload["command"] for m in asked] == ["notify", "teleop"]
    assert {m.payload["episode"] for m in asked} == {1}
    assert asked[1].payload["allowed"] and asked[1].t_capture_ns <= asked[1].t_ready_ns
    # (the first command goes out before the episode: dora sets the connection up)
    assert outputs[:4] == ["command_follower"] * 2 + ["hook_request"] * 2
    c.shutdown()


def test_a_hooks_takeover_does_not_come_after_the_episode(cfg, monkeypatch):
    """The policy failed while the request was on its way: the leader must not get a
    robot that nobody is recording."""
    c = _wired(cfg, Asks())
    c.policy.bad = 0  # its action has a NaN
    by_hook = {"command": "teleop", "requested_by": "grip", "reason": ""}
    _policy_node(monkeypatch, c, ["state"], [START_1, "state", "tick"], [by_hook])
    assert (c.control, c.state) == ("", "failed")
    assert "non-finite" in c.error  # what the run ended for stays
    _policy_node(
        monkeypatch, c, ["state"], [{"command": "teleop"}]
    )  # the operator's own still works
    assert c.control == "teleop"
    c.shutdown()


def test_a_takeover_of_a_hook_is_an_intervention(cfg, monkeypatch):
    hook = Asks(sources=("policy", "teleop"))
    c = _wired(cfg, hook, sources=["policy", "teleop"])
    by_hook = {"command": "teleop", "requested_by": "grip", "reason": "it slipped"}
    _policy_node(monkeypatch, c, ["state"], [START_1, "state", "tick"], [by_hook])
    assert c.control == "teleop" and c.episode["interventions"] == 1
    lead = [2048.0] * len(cfg.inputs["leader"].joint_names)
    sent = c.teleop_update("leader", _intent(1, None, lead))
    assert sent["follower"].payload["intervention"]
    c.shutdown()
    changed = [e for e in hook.events if e.kind == "control_changed"]
    assert [(e.current, e.reason) for e in changed] == [("teleop", "takeover")]


def test_a_reloaded_policys_hooks_are_connected_too(tmp_path):
    _, c = _controller(tmp_path)
    first, second = Asks(), Asks({0: [("notify", "again")]})
    for hook in (first, second):
        c.policy = Policy([hook])
        c._bind_hooks()
    c.start("task", 0, 4)
    c.observe("follower", _state(time.monotonic_ns(), [2048.0] * 17, [2048.0] * 17))
    c.tick()
    (message,) = c.outbox.take()
    assert (message["text"], message["episode"]) == ("again", 4)
    c.shutdown()


# -- the episode's record --------------------------------------------------------------------

ASKED = [
    {
        "t_s": 1.2,
        "hook": "grip",
        "command": "stop",
        "reason": "placed",
        "accepted": True,
        "refused": "",
    }
]


def test_a_queued_save_keeps_what_was_asked(tmp_path):
    from test_background_save import S, _save, _writer
    from test_video_codec import _stopped

    writer = _writer(tmp_path)
    paths = []
    for k, asked in enumerate((ASKED, [])):
        _stopped(writer, (k + 1) * S)
        paths.append(writer.enqueue(requests=asked))
    _save(writer, *paths)
    first, second = episodes.read(writer.root).values()
    assert first["requests"] == ASKED and "requests" not in second


def test_a_save_that_is_waited_for_keeps_it_too(tmp_path):
    from test_background_save import S
    from test_video_codec import _cfg, _stopped

    from roboloom.recording import EpisodeRecorder

    cfg = _cfg(tmp_path)
    writer = EpisodeRecorder(cfg, **cfg.recorder)
    _stopped(writer, S)
    writer.save(requests=ASKED)
    assert episodes.read(writer.root)[0]["requests"] == ASKED
    writer.close()


def test_a_line_without_requests_is_as_before(tmp_path):
    line = episodes.saved(tmp_path, 0, "pick", 3, {}, requests=[])
    assert "requests" not in line
    line = episodes.aborted(tmp_path, "fault", "pick", 3, requests=ASKED)
    assert episodes.read_aborted(tmp_path) == [line] and line["requests"] == ASKED


# -- the session -----------------------------------------------------------------------------


def _stop_report(episode, reason="placed"):
    request = {"command": "stop", "hook": "grip", "reason": reason, "episode": episode}
    note = f"grip asks to stop: {reason}"
    return {"note": note, "level": "warn", "hook": "grip", "hook_request": request}


def test_a_session_knows_which_episode_a_hook_asked_to_stop(tmp_path):
    session = make_fake_session(tmp_path)
    heard: list = []
    session.listen(heard.append)
    assert session.stop_request is None
    session.client.new_reports.return_value = [_stop_report(None)]
    assert session.stop_request is None  # not one of this process
    session._episode_id = 4
    session.client.new_reports.return_value = [_stop_report(4)]
    assert session.stop_request["reason"] == "placed"
    session.client.new_reports.return_value = []
    assert session.stop_request["hook"] == "grip"  # until the next start
    session._episode_id = 9
    assert session.stop_request is None
    assert len(heard) == 2  # the operator reads them, too


def test_record_ends_and_saves_when_a_hook_asks_to_stop(tmp_path, monkeypatch):
    session = make_fake_session(tmp_path)
    calls: list[str] = []

    def start(task):
        session._episode, session._episode_id = task, 3
        session.client.new_reports.return_value = [_stop_report(3)]

    from roboloom.runtime.session import EpisodeResult

    monkeypatch.setattr(session, "wait_ready", lambda *a, **kw: None)
    monkeypatch.setattr(session, "start", start)
    monkeypatch.setattr(session, "stop", lambda: EpisodeResult("pick", False, 5))
    monkeypatch.setattr(
        session,
        "save",
        lambda **kw: calls.append(kw["label"]) or EpisodeResult("pick", True, 5),
    )
    began = time.monotonic()
    ticks: list = []
    result = session.record(
        "pick",
        30,
        tick_s=0.01,
        on_tick=ticks.append,
        label=lambda _: "failure" if session.stop_request else "success",
    )
    assert result.saved and calls == ["failure"] and len(ticks) == 1
    assert time.monotonic() - began < 5


def test_plain_record_does_not_call_it_the_end_of_the_time(
    tmp_path, monkeypatch, capsys
):
    from roboloom.ui import record as ui

    session = make_fake_session(tmp_path)
    session._episode_id = 3
    monkeypatch.setattr(session, "wait_ready", lambda *a, **kw: None)
    monkeypatch.setattr(session, "wait_saves", lambda *a: [])

    def record(*_, on_tick, **__):
        from roboloom.runtime.session import EpisodeResult

        on_tick({"policy": {"fields": {"episode": 3, "step": 4}}})
        return EpisodeResult("pick", True, 5, 0)

    monkeypatch.setattr(session, "record", record)
    ui.record(session, "pick", 30, steps=10)
    assert "ended by time at 4/10 steps" in capsys.readouterr().out
    session.client.new_reports.return_value = [_stop_report(3)]
    ui.record(session, "pick", 30, steps=10)
    assert "ended by time" not in capsys.readouterr().out


def test_plain_run_stops_the_episode_while_it_waits_for_a_line(tmp_path, capsys):
    from roboloom.cli import _hear_hooks

    session = make_fake_session(tmp_path)
    session._episode_id = 3
    session.client.new_reports.return_value = [_stop_report(3)]
    thread = threading.Thread(target=_hear_hooks, args=(session,), daemon=True)
    thread.start()
    time.sleep(0.5)
    session.process.poll.return_value = 0  # the session has ended
    thread.join(5)
    assert not thread.is_alive()
    assert [c.args for c in session.client.send.call_args_list] == [("stop",)]
    assert "stopped for the hook" in capsys.readouterr().out


# -- the operator screen ----------------------------------------------------------------------


class Asked(FakeSession):
    """A session in which a hook can ask to stop."""

    def asked(self) -> None:
        self._asked_to_stop = _stop_report(self._episode_id)["hook_request"]


@pytest.mark.parametrize("confirm", [False, True])
def test_a_planned_episode_ends_when_a_hook_asks(tmp_path, confirm):
    session = Asked(tmp_path)
    plan = RecordingPlan("task", 30, 9, confirm=confirm, steps=100)
    backend = SessionBackend(lambda: session, mode="infer", recording=plan)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        for k in (1, 2):  # the request of the first does not end the second
            since = len(notices.items)
            backend.submit("start")
            notices.wait(
                lambda n: isinstance(n, Snapshot) and n.state == "recording",
                since=since,
            )
            time.sleep(0.3)
            assert session.stopped == k - 1
            session.asked()
            if confirm:
                notices.wait(
                    lambda n: isinstance(n, Snapshot) and n.phase.startswith("stopped"),
                    since=since,
                )
                assert session.saved == k - 1  # the operator decides
                backend.submit("save")
            notices.wait(ready, since=since)
            assert (session.stopped, session.saved) == (k, k)
        texts = [n.text for n in notices.items if isinstance(n, LogEvent)]
        assert not any("ended by time" in text for text in texts)
    finally:
        backend.shutdown()


def test_an_episode_without_a_plan_ends_stopped(tmp_path):
    session = Asked(tmp_path)
    backend = SessionBackend(lambda: session)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        backend.submit("start pick")
        notices.wait(lambda n: isinstance(n, Snapshot) and n.state == "recording")
        session.asked()
        notices.wait_phase("stopped: save or discard", "save", "discard")
        time.sleep(0.3)
        assert (session.stopped, session.saved) == (1, 0)  # once, and nothing saved
    finally:
        backend.shutdown()


def test_what_a_hook_says_rings_by_its_level(tmp_path):
    session = FakeSession(tmp_path)
    backend = SessionBackend(lambda: session)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)

        def heard(**report):
            since = len(notices.items)
            session.listener({"note": "grip: worn", **report})
            text = lambda n: isinstance(n, LogEvent) and n.text == "grip: worn"
            notices.wait(text, since=since)
            return _signals(notices, since)

        assert heard(level="info", hook="grip") == ["notice"]
        assert heard(level="warn", hook="grip") == ["warning"]
        assert heard(level="error", hook="grip") == ["failure"]
        assert heard(level="warn") == []  # a note of the recorder, as before
        # the end of the episode is heard then
        assert heard(level="warn", hook="grip", hook_request={}) == []
    finally:
        backend.shutdown()


def test_the_bell_knows_every_signal():
    from typing import get_args

    from roboloom.ui.app import _BELLS
    from roboloom.ui.models import SignalKind

    assert set(_BELLS) == set(get_args(SignalKind))
    assert _BELLS["notice"] == 1 and Signal("notice")


# -- through the dataflow ----------------------------------------------------------------------


@pytest.mark.e2e
def test_a_hook_hands_over_and_ends_the_episode(tmp_path, monkeypatch):
    import pandas as pd

    add_tests_pythonpath(monkeypatch)
    path = _with_hook(
        tmp_path,
        sources=["policy", "teleop"],
        kwargs={"teleop_at": 20, "stop_at": 45},
    )
    notes: list[dict] = []
    with Session.launch(
        path, options=OPTIONS, log_dir=tmp_path / "logs", screen=False
    ) as session:
        session.listen(notes.append)
        session.wait_ready(60)
        began = time.monotonic()
        result = session.record("pick", 60)
        assert time.monotonic() - began < 30
        assert session.stop_request["reason"] == "step 45"
        session.record("pick", 0.3)  # ends by its time, before the hook asks
        assert session.stop_request is None
        root = Path(session.cfg.output)
        session.wait_saves()
    assert result.pending
    texts = [n["note"] for n in notes if "hook" in n]
    assert texts == [
        "grip: ready",
        "grip hands over to the leader (step 20)",
        "grip asks to stop: step 45",
        "grip: ready",
    ]
    records = episodes.read(root)
    asked = [(r["command"], r["accepted"]) for r in records[0]["requests"]]
    assert asked == [("teleop", True), ("stop", True)]
    assert "requests" not in records[1]
    frames = pd.concat(
        pd.read_parquet(p) for p in root.rglob("*.parquet") if "data" in p.parts
    )
    frames = frames[frames["episode_index"] == 0]
    flags = np.asarray(frames["action.intervention"].tolist()).reshape(-1).astype(int)
    changes = [int(v) for k, v in enumerate(flags) if k == 0 or v != flags[k - 1]]
    # the policy, then the leader as with `t` (the last row may come after the stop)
    assert changes[:2] == [0, 1] and sum(flags) >= 2, flags
