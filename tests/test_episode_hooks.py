"""Episode hooks (`hooks:` of a configuration): their events, the check before a start and
what they add to an episode's record, with any controller."""

from __future__ import annotations

import json
import os
import textwrap
import threading
import time
from dataclasses import asdict
from pathlib import Path

import numpy as np
import pytest
import yaml
from conftest import make_fake_session, mock_project, run_session_node
from test_policy_observation import _controller

from roboloom.api import InProcessSession
from roboloom.config import load_config
from roboloom.core.protocol import Envelope, Publisher
from roboloom.errors import ConfigError
from roboloom.hooks import (
    EpisodeDiscarded,
    EpisodeEnded,
    EpisodeSaved,
    EpisodeSaveFailed,
    EpisodeStarted,
    EpisodeStarting,
    Hook,
    HookLink,
)
from roboloom.hooks.config import parse_episode_hooks
from roboloom.hooks.events import EVENTS, episode_event
from roboloom.hooks.link import HookOutbox
from roboloom.loaded import changed_settings
from roboloom.recording import episodes, manifest
from roboloom.runtime import episode_hooks, hook_requests, node
from roboloom.runtime.episode_events import EpisodeEvents
from roboloom.runtime.factory_check import check_factories
from roboloom.runtime.flow import build_flow
from roboloom.runtime.session import Session, SessionError
from roboloom.runtime.session_hooks import SessionHooks
from roboloom.ui.models import NodeSnapshot
from roboloom.ui.presenters import present

# A hook that writes down what it gets, as a module of the robot's directory
DIARY = '''
"""Writes every event to a file."""
import json
import time
from dataclasses import asdict
from pathlib import Path

from roboloom.errors import ConfigError
from roboloom.hooks import Hook


class Diary(Hook):
    def __init__(self, path, raises=(), slow_s=0.0, values=0):
        self.path, self.raises, self.slow_s = Path(path), raises, slow_s
        self.values = values  # recorded at once, each by itself

    def write(self, **entry):
        with self.path.open("a") as out:
            out.write(json.dumps(entry) + "\\n")

    def bind(self, spec):
        self.write(kind="bind", names=len(spec.names))

    def check_start(self, event):
        self.write(kind="check_start", task=event.task, nodes=sorted(event.status))
        self.link.record(light="on")
        return "the light is off" if event.task == "dark" else None

    def on_event(self, event):
        time.sleep(self.slow_s)
        self.write(**asdict(event))
        if event.kind in self.raises:
            raise RuntimeError(f"no {event.kind} today")
        super().on_event(event)

    def on_episode_started(self, event):
        for k in range(self.values):
            self.link.record(**{f"k{k}": k})

    def on_episode_ended(self, event):
        self.link.record(ended=event.reason)

    def on_episode_saved(self, event):
        self.link.record(rows=event.frames)
        self.link.notify(f"saved as {event.episode_index}")

    def close(self):
        self.write(kind="close")


class Gate(Diary):
    def step(self, action, ctx):
        return None


def broken():
    raise ValueError("no camera to check with")


def silent():
    raise ConfigError
'''


def with_hooks(project: Path, *hooks: dict) -> Path:
    """`project` (its directory) with these episode hooks; returns its config.yaml."""
    (project / "diary.py").write_text(DIARY)
    (project / "nodes" / "hooks.yaml").write_text(yaml.safe_dump({"hooks": [*hooks]}))
    config = project / "config.yaml"
    raw = yaml.safe_load(config.read_text())
    raw["hooks"] = "nodes/hooks.yaml"
    config.write_text(yaml.safe_dump(raw, sort_keys=False))
    return config


def diary(path: Path, **settings) -> dict:
    kwargs = {"path": str(path), **settings.pop("kwargs", {})}
    return {"factory": "diary:Diary", "name": "diary", "kwargs": kwargs, **settings}


def read_diary(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()]


@pytest.fixture
def project(tmp_path) -> Path:
    return mock_project(tmp_path / ".roboloom")


@pytest.fixture
def cfg(project, tmp_path):
    """Rakuda2 (mock) with one episode hook that is asked before a start."""
    hook = diary(tmp_path / "diary.jsonl", check_start=True, timeout_s=0.5)
    return load_config(with_hooks(project, hook), options=[])


# -- the configuration -----------------------------------------------------------------


def test_episode_hooks_are_read_with_their_defaults(project, tmp_path):
    entry = {"factory": "diary:Diary", "kwargs": {"path": "x"}}
    cfg = load_config(with_hooks(project, entry), options=[])
    assert cfg.hooks == [
        {
            **entry,
            "name": None,
            "check_start": False,
            "timeout_s": 5.0,
            "requests": [],
        }
    ]
    # what the configuration says of them is kept with the dataset
    assert manifest.snapshot(cfg)["hooks"]["hooks"] == [entry]
    assert changed_settings(cfg) == []
    cfg.hooks[0]["check_start"] = True
    assert changed_settings(cfg) == ["hooks"]


def test_an_empty_list_of_hooks_is_none(project):
    assert load_config(with_hooks(project), options=[]).hooks is None


def test_an_option_turns_the_hooks_on(project, tmp_path):
    config = with_hooks(project, diary(tmp_path / "diary.jsonl"))
    raw = yaml.safe_load(config.read_text())
    raw["options"]["diary"] = {"set": {"hooks": raw.pop("hooks")}}
    config.write_text(yaml.safe_dump(raw, sort_keys=False))
    assert load_config(config, options=[]).hooks is None
    assert load_config(config, options=["diary"]).hooks[0]["name"] == "diary"


@pytest.mark.parametrize(
    ("hooks", "problem"),
    [
        ({}, "expected a list"),
        (["diary:Diary"], r"hooks\[0\]: expected a mapping"),
        ([{"factory": "diary"}], r"hooks\[0\].factory: expected module:callable"),
        ([{"factory": "a:b", "check": True}], "unknown keys check"),
        ([{"factory": "a:b", "kwargs": [1]}], "kwargs: expected a mapping"),
        ([{"factory": "a:b", "name": ""}], "name: expected nonempty text"),
        ([{"factory": "a:b", "name": "x"}] * 2, "'x' is the name of another hook"),
        ([{"factory": "a:b", "check_start": "yes"}], "expected true or false"),
        ([{"factory": "a:b", "timeout_s": 3}], "timeout_s: needs check_start: true"),
        ([{"factory": "a:b", "check_start": True, "timeout_s": 0}], "positive"),
        # what belongs to a hook that steps
        ([{"factory": "a:b", "writes": []}], "writes: only for the hooks: of a policy"),
        ([{"from": "policy"}], "from: only for the hooks: of a policy"),
    ],
)
def test_what_an_episode_hook_does_not_take_is_refused(hooks, problem):
    with pytest.raises(ConfigError, match=problem):
        parse_episode_hooks(hooks, "nodes/hooks.yaml")


def test_another_controller_names_the_way_to_take_hooks(project):
    path = project / "nodes" / "controller.yaml"
    path.write_text(path.read_text() + "\nhooks: []\n")
    with pytest.raises(ConfigError, match="hooks: nodes/hooks.yaml"):
        load_config(project / "config.yaml", options=[])


def test_a_node_may_be_called_hooks_where_no_hooks_are_configured(project, tmp_path):
    config = project / "config.yaml"
    raw = yaml.safe_load(config.read_text())
    raw["sensors"]["hooks"] = raw["sensors"]["camera"]
    del raw["sensors"]["camera"]
    recorder = project / "nodes" / "recorder.yaml"
    recorder.write_text(recorder.read_text().replace("camera:", "hooks:"))
    config.write_text(yaml.safe_dump(raw, sort_keys=False))
    cfg = load_config(config, options=[])
    assert "hooks" in cfg.sensors and cfg.hooks is None
    with pytest.raises(ConfigError, match="invalid node name 'hooks'"):
        load_config(with_hooks(project, diary(tmp_path / "d")), options=[])


def test_validate_imports_the_episode_hooks(project, tmp_path):
    config = with_hooks(project, diary(tmp_path / "d"))
    check_factories(load_config(config, options=[]))
    assert not (tmp_path / "d").exists()  # only imported, not built
    config = with_hooks(project, {"factory": "diary:Dairy"})
    with pytest.raises(ConfigError, match=r"hooks\[0\]\.factory 'diary:Dairy'"):
        check_factories(load_config(config, options=[]))


def test_the_in_process_session_does_not_leave_hooks_out_in_silence(cfg):
    with pytest.raises(ConfigError, match="runs no episode hooks"):
        InProcessSession(cfg, bus=None)


# -- the dataflow ------------------------------------------------------------------------


def test_the_flow_has_no_trace_of_hooks_without_them(cfg):
    flow = build_flow(cfg)
    cfg.hooks = None
    before = build_flow(cfg)
    assert flow != before
    assert "hooks" not in [n["id"] for n in before["nodes"]]
    session = before["nodes"][-1]
    assert session["outputs"] == ["control"]
    assert {e for e in session["inputs"] if not e.endswith("_status")} == {"report"}
    # all the other nodes are the same with and without
    same = [n for n in flow["nodes"] if n["id"] not in ("hooks", "session")]
    assert same == before["nodes"][:-1]


def test_the_hooks_node_hears_only_the_session(cfg):
    nodes = {n["id"]: n for n in build_flow(cfg)["nodes"]}
    hooks, session = nodes["hooks"], nodes["session"]
    assert hooks["inputs"] == {"event": {"source": "session/events", "queue_size": 100}}
    assert hooks["outputs"] == ["hook_request", "status"]
    assert hooks["args"].split()[-2:] == ["hooks", cfg.path]
    assert session["outputs"] == ["control", "events"]
    request = {"source": "hooks/hook_request", "queue_size": 100}
    assert session["inputs"]["request_hooks"] == request
    assert session["inputs"]["hooks_status"]["source"] == "hooks/status"


def test_main_dispatches_the_hooks_node(cfg, monkeypatch):
    import dora

    seen = []
    monkeypatch.setattr(node, "config_from_env", lambda path, env: cfg)
    monkeypatch.setattr(dora, "Node", lambda: "the-node")
    monkeypatch.setattr(episode_hooks, "run", lambda node, cfg: seen.append(node))
    monkeypatch.setattr("sys.argv", ["node.py", "hooks", cfg.path])
    node.main()
    assert seen == ["the-node"]


# -- which events an episode has ---------------------------------------------------------


class Episode:
    """EpisodeEvents fed like the session node does it."""

    def __init__(self, cfg, status=None):
        self.events, self.status = EpisodeEvents(cfg), status or {}

    def send(self, command, ident=None, **fields):
        request = {"id": ident, "command": command, "task": "", **fields}
        return self.events.command(request, self.status)

    def get(self, command, **fields):
        return self.events.report({"command": command, **fields})

    def start(self, ident=1, task="pick", index=0):
        assert self.send("start", ident, task=task, episode_index=index) == []
        (started,) = self.get("start", id=ident, ok=True, task=task)
        return started

    def stop(self):
        assert self.send("stop", 90) == []
        (ended,) = self.get("stop", id=90, ok=True, metrics={"rows": 3})
        return ended


def saved(save_id, index=0, **fields):
    metrics = {"rows": 3, "action_valid_rate": 0.5}
    answer = {"saved_frames": 3, "episodes": index + 1, "index": index, "task": "pick"}
    return {"save_id": save_id, **answer, "metrics": metrics, "label": None, **fields}


def test_the_events_of_a_saved_episode(cfg):
    episode = Episode(cfg)
    started = episode.start(7, index=4)
    assert isinstance(started, EpisodeStarted)
    assert (started.task, started.episode_id, started.episode_index) == ("pick", 7, 4)
    assert started.dataset_root == cfg.output and started.started_at > 0
    ended = episode.stop()
    assert isinstance(ended, EpisodeEnded)
    assert (ended.reason, ended.episode_id, ended.episode_index) == ("stopped", 7, 4)
    assert ended.steps is None and ended.interventions is None  # a policy node's
    assert ended.duration_s >= 0 and ended.started_at == started.started_at
    assert episode.send("save", 9) == []
    assert episode.get("save", id=9, ok=True, queued=True) == []
    (event,) = episode.get("saved", **saved(9, 4, label="success"))
    assert isinstance(event, EpisodeSaved)
    assert (event.episode_id, event.episode_index, event.frames) == (7, 4, 3)
    assert (event.label, event.metrics["rows"]) == ("success", 3)
    assert event.warnings == ("only 50% of rows have a valid action (limit 90%)",)
    assert episode.events.close() == []


def test_a_save_can_end_after_the_next_episode_started(cfg):
    episode = Episode(cfg)
    episode.start(1)
    episode.stop()
    episode.send("save", 2)
    episode.get("save", id=2, ok=True, queued=True)
    assert episode.start(3).episode_id == 3
    (event,) = episode.get("saved", **saved(2))
    assert event.episode_id == 1
    assert episode.stop().episode_id == 3


def test_a_save_without_background_saving(cfg):
    episode = Episode(cfg)
    episode.start(1)
    episode.stop()
    episode.send("save", 2)
    (event,) = episode.get("save", id=2, saved_frames=3, episodes=5, metrics={})
    assert (event.kind, event.episode_id) == ("episode_saved", 1)
    assert (event.episode_index, event.task) == (4, "pick")


def test_a_refused_save_can_be_tried_again(cfg):
    episode = Episode(cfg)
    episode.start(1)
    episode.stop()
    episode.send("save", 2)
    assert episode.get("save", id=2, error="max_pending_saves reached; wait") == []
    episode.send("save", 3)
    assert episode.get("save", id=3, ok=True, queued=True) == []
    (event,) = episode.get("saved", **saved(3))
    assert event.episode_id == 1


@pytest.mark.parametrize(
    ("report", "kept"),
    [
        ({"command": "saved", "save_id": 2, "error": "disk full", "kept": "/s"}, "/s"),
        ({"command": "save", "id": 2, "error": "disk full", "dropped": True}, None),
    ],
)
def test_a_failed_save(cfg, report, kept):
    episode = Episode(cfg)
    episode.start(1)
    episode.stop()
    episode.send("save", 2)
    if kept:
        episode.get("save", id=2, ok=True, queued=True)
    (event,) = episode.events.report(report)
    root = cfg.output
    assert event == EpisodeSaveFailed("pick", 1, root, "disk full", kept)
    assert episode.events.close() == []


def test_rows_that_could_not_be_written_are_a_failed_save(cfg):
    episode = Episode(cfg)
    episode.start(1)
    episode.send("stop", 2)
    error = "could not write spool images"
    ended, failed = episode.get("stop", id=2, error=error, dropped=True)
    assert (ended.reason, ended.error) == ("failed", error)
    assert (failed.kind, failed.kept) == ("episode_save_failed", None)


def test_an_episode_left_by_an_earlier_run_has_no_id(cfg):
    (event,) = Episode(cfg).get("saved", **saved(None, 6))
    assert (event.episode_id, event.episode_index, event.task) == (None, 6, "pick")


def test_a_start_the_recorder_refused_is_no_episode(cfg):
    episode = Episode(cfg)
    episode.send("start", 1, task="pick")
    assert episode.get("start", id=1, error="only 1 GB free") == []
    episode.send("stop", 2)  # what a Session does then
    assert episode.get("stop", id=2, error="no active episode", dropped=True) == []
    assert episode.send("quit") == [] and episode.events.close() == []


def test_a_start_typed_into_the_fifo_gets_an_id_of_its_own(cfg):
    episode = Episode(cfg)
    assert episode.start(None).episode_id == -1
    episode.stop()
    episode.send("discard")
    (event,) = episode.get("discard", id=None, ok=True)
    assert event.episode_id == -1
    assert episode.start(None).episode_id == -2


FAULT = {"follower": {"fields": {"mode": "FAULT", "reason": "overload"}}}


@pytest.mark.parametrize(
    ("aborted", "status", "why", "ended"),
    [
        (None, {}, ("discarded", "", ""), "discarded"),
        # what `Session` says of a run that ended early (#132) ...
        (("fault", "follower", "x"), {}, ("fault", "follower", "x"), "failed"),
        (("policy", "policy", "x"), FAULT, ("policy", "policy", "x"), "failed"),
        (("node", "leader", "x"), {}, ("node", "leader", "x"), "failed"),
        (("estop", "", "x"), {}, ("estop", "", "x"), "estop"),
        (("interrupt", "", "x"), {}, ("interrupt", "", "x"), "interrupted"),
        # ... and what shows without it, e.g. for a run that is not saved
        (None, FAULT, ("fault", "follower", "overload"), "failed"),
        (
            None,
            {"follower": {"fields": {"mode": "ESTOP"}}},
            ("estop", "follower", ""),
            "estop",
        ),
        (
            None,
            {"controller": {"fields": {"state": "failed", "error": "no solution"}}},
            ("controller", "controller", "no solution"),
            "failed",
        ),
    ],
)
def test_why_an_episode_was_discarded(cfg, aborted, status, why, ended):
    episode = Episode(cfg, status)
    episode.start(1)
    given = (
        dict(zip(("ended", "node", "reason"), aborted, strict=True)) if aborted else {}
    )
    episode.send("discard", 2, **({"aborted": given} if given else {}))
    end, dropped = episode.get("discard", id=2, ok=True)
    assert isinstance(end, EpisodeEnded) and end.reason == ended
    assert isinstance(dropped, EpisodeDiscarded)
    assert (dropped.reason, dropped.node, dropped.error) == why
    assert (dropped.task, dropped.episode_id) == ("pick", 1)


def test_the_policy_that_refused_or_failed_is_named(tmp_path):
    cfg, _ = _controller(tmp_path)
    for fields in ({"ended": "refused", "episode": 1}, {"state": "failed"}):
        status = {"policy": {"fields": {"error": "not at the start pose", **fields}}}
        episode = Episode(cfg, status)
        episode.start(1)
        episode.send("discard", 2)
        _, dropped = episode.get("discard", id=2, ok=True)
        assert (dropped.reason, dropped.node) == ("policy", "policy")
        assert dropped.error == "not at the start pose"


def test_a_stopped_episode_is_discarded_by_the_operator_whatever_came_later(cfg):
    episode = Episode(cfg, FAULT)
    episode.start(1)
    episode.stop()
    episode.send("discard", 2)
    (event,) = episode.get("discard", id=2, ok=True)
    assert event.reason == "discarded"


def test_estop_ends_the_episode_it_was_sent_in(cfg):
    episode = Episode(cfg)
    episode.start(1)
    assert episode.send("estop", 2) == []  # it goes on being recorded
    assert episode.stop().reason == "estop"
    episode.send("discard", 3)
    (event,) = episode.get("discard", id=3, ok=True)
    assert event.reason == "discarded"  # it was complete, and the operator dropped it
    episode.start(4)
    episode.send("estop", 5)
    episode.send("discard", 6)
    end, dropped = episode.get("discard", id=6, ok=True)
    assert (end.reason, dropped.reason) == ("estop", "estop")


def test_a_discard_without_an_episode_says_nothing_of_the_next_one(cfg):
    episode = Episode(cfg)
    cause = {"ended": "fault", "node": "follower", "reason": "overload"}
    episode.send("discard", 1, aborted=cause)  # e.g. of a start that was refused
    assert episode.get("discard", id=1, ok=True) == []
    episode.start(2)
    end, dropped = episode.send("quit")
    assert (end.reason, dropped.reason, dropped.error) == ("shutdown", "shutdown", "")


def test_quit_ends_what_is_still_open(cfg):
    episode = Episode(cfg)
    episode.start(1)
    end, dropped = episode.send("quit")
    assert (end.reason, dropped.reason) == ("shutdown", "shutdown")
    # a stopped one that waits for its save goes on
    episode = Episode(cfg)
    episode.start(1)
    episode.stop()
    episode.send("save", 2)
    assert episode.send("quit") == []
    episode.get("save", id=2, ok=True, queued=True)
    (event,) = episode.get("saved", **saved(2))
    assert event.kind == "episode_saved"
    # ... unless the recorder refuses the save: it drops the episode when it ends
    episode = Episode(cfg)
    episode.start(1)
    episode.stop()
    episode.send("save", 2)
    episode.send("quit")
    (event,) = episode.get("save", id=2, error="max_pending_saves reached")
    assert (event.kind, event.reason) == ("episode_discarded", "shutdown")


def test_a_recorder_that_died_leaves_no_episode_without_an_end(cfg):
    episode = Episode(cfg)
    episode.start(1)
    episode.stop()
    episode.send("save", 2)
    episode.get("save", id=2, ok=True, queued=True)
    episode.start(3)
    end, dropped, failed = episode.events.close()
    assert (end.episode_id, dropped.episode_id) == (3, 3)
    assert (failed.kind, failed.episode_id) == ("episode_save_failed", 1)


def test_an_event_arrives_as_it_was_sent():
    event = EpisodeSaved("pick", 1, 0, "out", 3, None, {"rows": 3}, ("missing",))
    wire = Envelope.decode(
        Publisher("session").make("episode_event", asdict(event)).encode()
    )
    assert episode_event(wire.payload) == event


# -- the session node --------------------------------------------------------------------


def status(name, **fields):
    def make():
        return f"{name}_status", Publisher(name).make("status", {"fields": fields})

    return make


def recorder(command, **fields):
    def make():
        payload = {"command": command, **fields}
        return "report", Publisher("recorder").make("report", payload)

    return make


def from_hooks(kind, **payload):
    return lambda: ("request_hooks", Publisher("hooks").make(kind, payload))


def answer(ident, refused=""):
    return from_hooks("start_check", id=ident, refused=refused)


def recorded(ident, **fields):
    message = {"hook": "diary", "command": "record", "episode": ident}
    return from_hooks("hook_request", **message, fields=fields, text="", level="info")


NOTHING = lambda: (None, None)
ENDED = lambda: ("request_hooks_closed", None)
READY = [  # every node may start
    (b"", status("controller", state="following")),
    (b"", status("follower", mode="HOLD")),
    (b"", status("hooks", state="ready")),
]
QUIT = [(b"quit\n", NOTHING), (None, recorder("quit")), (None, ENDED)]


def command(name, ident, **fields):
    return (json.dumps({"id": ident, "command": name, **fields}) + "\n").encode()


def drive(tmp_path, monkeypatch, cfg, *steps, before=READY, end=QUIT):
    """Run the session node. A step is what its FIFO holds when it looks, and the event it
    gets then; after `quit` it only gets events. Returns what it sent to the nodes, its
    reports and the messages for the hooks."""
    steps = [*before, *steps, *end]
    events = iter([event for _, event in steps if event is not None])
    told: list[tuple[str, Envelope]] = []
    sent, reports, *_ = run_session_node(
        tmp_path,
        monkeypatch,
        [read for read, _ in steps if read is not None],
        cfg=cfg,
        events=lambda node, now: next(events)(),
        step_ns=1_000_000,
        others=told,
    )
    assert next(events, None) is None  # all were taken
    assert {output for output, _ in told} <= {"events"}
    assert told[-1][1].kind == "closing"
    return sent, reports, [m.payload for _, m in told if m.kind == "episode_event"]


def test_a_start_waits_for_the_hooks_and_goes_out_when_they_agree(
    tmp_path, monkeypatch, cfg
):
    sent, reports, events = drive(
        tmp_path,
        monkeypatch,
        cfg,
        (command("start", 5, task="pick"), NOTHING),
        (b"", recorder("note")),  # the loop goes on meanwhile
        (b"", answer(4)),  # of an earlier start
        (b"", answer(5)),
        (b"", recorder("start", id=5, ok=True)),
    )
    assert [m["command"] for m in sent] == ["start", "quit"]
    assert sent[0]["id"] == 5 and sent[0]["task"] == "pick"
    assert not any("warning" in r for r in reports)
    asked = episode_event(events[0])
    assert isinstance(asked, EpisodeStarting)
    assert (asked.task, asked.episode_id) == ("pick", 5)
    assert asked.status["follower"] == {"mode": "HOLD"}
    assert [e["kind"] for e in events] == [
        "episode_starting",
        "episode_started",
        "episode_ended",
        "episode_discarded",
    ]
    assert {e["episode_id"] for e in events} == {5}
    assert events[-1]["reason"] == "shutdown"


def test_the_answer_to_an_earlier_start_does_not_release_a_later_one(
    tmp_path, monkeypatch, cfg
):
    sent, reports, _ = drive(
        tmp_path,
        monkeypatch,
        cfg,
        (command("start", 5, task="pick"), NOTHING),
        (command("start", 6, task="place"), answer(5)),
        (b"", NOTHING),
    )
    assert [m["command"] for m in sent] == ["quit"]
    assert [r["id"] for r in reports if "warning" in r] == [5, 6]


def test_a_hook_refuses_a_start_like_any_other_reason_not_to(
    tmp_path, monkeypatch, cfg
):
    sent, reports, events = drive(
        tmp_path,
        monkeypatch,
        cfg,
        (command("start", 5, task="pick"), answer(5, "diary: the light is off")),
    )
    assert [m["command"] for m in sent] == ["quit"]
    assert reports[0]["warning"] == "diary: the light is off" and reports[0]["id"] == 5
    assert [e["kind"] for e in events] == ["episode_starting"]


@pytest.mark.parametrize(
    "newer", ["stop", "discard", "estop", "release", "home", "teleop", "stop_teleop"]
)
def test_a_newer_command_cancels_a_start_that_waits(tmp_path, monkeypatch, cfg, newer):
    sent, reports, _ = drive(
        tmp_path,
        monkeypatch,
        cfg,
        (command("start", 5, task="pick"), answer(5)),  # they agree, but ...
        (command(newer, 6), answer(5)),
        (b"", NOTHING),
    )
    assert "start" not in [m["command"] for m in sent]
    assert newer in [m["command"] for m in sent] or newer in ("home", "teleop")
    assert reports[0]["id"] == 5
    assert f"not started: {newer} came before" in reports[0]["warning"]


def test_quit_cancels_a_start_that_waits(tmp_path, monkeypatch, cfg):
    sent, reports, _ = drive(
        tmp_path, monkeypatch, cfg, (command("start", 5, task="pick"), answer(5))
    )
    assert [m["command"] for m in sent] == ["quit"]
    assert "not started: quit came" in reports[0]["warning"]


def test_nothing_starts_once_the_operator_is_gone(tmp_path, monkeypatch, cfg):
    monkeypatch.setattr(node, "OPERATOR_GONE_NS", 1_000_000)
    monkeypatch.setattr(node, "QUIT_AFTER_NS", 4_000_000)
    held = BlockingIOError()
    sent, reports, _ = drive(
        tmp_path,
        monkeypatch,
        cfg,
        (b'{"command": "attach"}\n', NOTHING),
        (held, NOTHING),
        (command("start", 5, task="pick"), NOTHING),
        *[(b"", answer(5))] * 7,  # they agree while nobody holds the FIFO
        (b"", None),
        end=[(None, recorder("quit")), (None, ENDED)],
    )
    assert [m["command"] for m in sent] == ["discard", "quit"]
    assert any(
        "the operator's process came before" in r.get("warning", "") for r in reports
    )


def test_everything_must_still_be_ready_after_the_check(tmp_path, monkeypatch, cfg):
    sent, reports, _ = drive(
        tmp_path,
        monkeypatch,
        cfg,
        (command("start", 5, task="pick"), status("follower", mode="FAULT")),
        (b"", answer(5)),
        (b"", NOTHING),
    )
    assert [m["command"] for m in sent] == ["quit"]
    assert "follower latched FAULT" in reports[0]["warning"]


def test_a_start_goes_out_with_the_index_of_that_moment(tmp_path, monkeypatch, cfg):
    def saves(pending):
        fields = {"state": "idle", "episodes": 3, "pending_saves": pending}
        return status("recorder", **fields)

    sent, _, events = drive(
        tmp_path,
        monkeypatch,
        cfg,
        (command("start", 5, task="pick"), saves(0)),  # the save it counted has failed
        (b"", answer(5)),
        (b"", recorder("start", id=5, ok=True)),
        before=[*READY, (b"", saves(1))],
    )
    assert sent[0]["episode_index"] == 3
    assert [e["episode_index"] for e in events[:2]] == [4, 3]


def test_a_hooks_node_that_does_not_answer_or_ends_starts_nothing(
    tmp_path, monkeypatch, cfg
):
    monkeypatch.setattr("roboloom.runtime.session_hooks.MARGIN_S", -0.5)
    sent, reports, _ = drive(
        tmp_path,
        monkeypatch,
        cfg,
        (command("start", 5, task="pick"), NOTHING),  # its time is up at once
        (b"", ENDED),
        (command("start", 6, task="pick"), NOTHING),
        end=[(b"quit\n", NOTHING), (None, recorder("quit"))],
    )
    assert [m["command"] for m in sent] == ["quit"]
    assert [r["id"] for r in reports] == [5, 6]
    assert "no answer to the start" in reports[0]["warning"]
    assert "their node has ended" in reports[1]["warning"]


@pytest.mark.parametrize(
    ("fields", "warning"),
    [
        (None, "still loading"),
        ({"state": "loading"}, "still loading"),
        ({"state": "failed", "error": "no module"}, "hooks: no module"),
    ],
)
def test_hooks_that_are_not_there_refuse_a_start(
    tmp_path, monkeypatch, cfg, fields, warning
):
    before = READY[:2] + ([(b"", status("hooks", **fields))] if fields else [])
    sent, reports, events = drive(
        tmp_path,
        monkeypatch,
        cfg,
        (command("start", 5, task="pick"), NOTHING),
        before=before,
    )
    assert [m["command"] for m in sent] == ["quit"] and events == []
    assert warning in reports[0]["warning"]


def test_without_a_hook_that_checks_a_start_goes_out_at_once(
    tmp_path, monkeypatch, cfg
):
    cfg.hooks[0]["check_start"] = False
    sent, _, events = drive(
        tmp_path, monkeypatch, cfg, (command("start", 5, task="pick"), NOTHING)
    )
    assert [m["command"] for m in sent] == ["start", "quit"] and events == []


def _dataset(cfg, records=1) -> Path:
    """A dataset with the records of `records` saved episodes, as the recorder leaves it."""
    root = Path(cfg.output)
    (root / "meta").mkdir(parents=True)
    (root / "meta" / "info.json").write_text(json.dumps({"total_episodes": records}))
    return root


def test_what_hooks_record_goes_into_the_episodes_record(tmp_path, monkeypatch, cfg):
    root = _dataset(cfg)

    def saved_now():  # the recorder writes its line, then reports
        episodes.saved(root, 0, "pick", 3, {}, "failure", None, None, {"cause": "slip"})
        return recorder("saved", **saved(8))()

    sent, reports, _ = drive(
        tmp_path,
        monkeypatch,
        cfg,
        (command("start", 5, task="pick"), recorded(5, light="on", cause="?", x=1)),
        (b"", answer(5)),
        (b"", recorder("start", id=5, ok=True)),
        (b"", recorded(5, x=None, grip=0.5)),  # takes x back
        (b"", recorded(99, light="off")),  # no such episode
        (command("stop", 6), recorder("stop", id=6, ok=True)),
        (command("save", 8, fields={"cause": "slip"}), recorded(5, late=True)),
        (b"", recorder("save", id=8, ok=True, queued=True)),
        end=[
            (b"quit\n", NOTHING),
            (None, saved_now),  # after `quit`
            (None, recorded(5, rows=3, cause="drop")),
            (None, recorder("quit")),
            (None, recorded(5, very_late=1)),
            (None, ENDED),
        ],
    )
    save = next(m for m in sent if m["command"] == "save")
    assert save["fields"] == {"light": "on", "grip": 0.5, "cause": "slip"}
    record = episodes.read(root)[0]
    # added in lines of their own; the operator's value and verdict stay
    assert record["fields"] == {
        "cause": "slip",
        "late": True,
        "rows": 3,
        "very_late": 1,
    }
    assert record["label"] == "failure" and record["task"] == "pick"
    late = [line for line in episodes.lines(root) if "saved" not in line]
    assert late and late[-1]["fields"] == record["fields"]
    # nobody has labelled it: the verdict is the one of the save
    assert all(line["label"] == "failure" for line in late)
    assert not any("labelled" in line for line in late)
    assert not any("note" in r for r in reports)


def test_what_the_operator_labelled_since_the_save_stays(tmp_path, monkeypatch, cfg):
    root = _dataset(cfg)
    times = (f"{n} o'clock" for n in range(1, 13))
    monkeypatch.setattr(episodes, "_now", lambda: next(times))

    def labelled():  # `roboloom label`, while the hook still looks at the episode
        fields = {"grip": 9, "light": None}
        episodes.saved(root, 0, "pick", 3, {}, None, None, None, {"grip": 1, "x": 1})
        episodes.label(root, 0, "failure", "dropped it", fields)
        return recorder("saved", **saved(8))()

    drive(
        tmp_path,
        monkeypatch,
        cfg,
        (command("start", 5, task="pick"), recorded(5, grip=1, x=1)),
        (b"", answer(5)),
        (b"", recorder("start", id=5, ok=True)),
        (command("stop", 6), recorder("stop", id=6, ok=True)),
        (command("save", 8), NOTHING),
        (b"", recorder("save", id=8, ok=True, queued=True)),
        end=[
            (b"quit\n", NOTHING),
            (None, labelled),
            (None, recorded(5, grip=3, x=2, score=0.5)),
            (None, recorder("quit")),
            (None, ENDED),
        ],
    )
    record = episodes.read(root)[0]
    assert record["fields"] == {"grip": 9, "x": 2, "score": 0.5}
    # a reader may take the last line only: it has all the operator said, and when
    assert episodes.lines(root)[-1] == {
        "episode": 0,
        "label": "failure",
        "labelled": "2 o'clock",
        "note": "dropped it",
        "fields": record["fields"],
    }


def test_a_counted_run_that_ended_early_has_the_fields_of_its_hooks(
    tmp_path, monkeypatch, cfg
):
    cause = {"ended": "fault", "node": "follower", "reason": "overload"}
    sent, _, events = drive(
        tmp_path,
        monkeypatch,
        cfg,
        (command("start", 5, task="pick"), recorded(5, light="on")),
        (b"", answer(5)),
        (b"", recorder("start", id=5, ok=True)),
        (command("discard", 6, aborted=cause), recorder("discard", id=6, ok=True)),
        (b"", recorded(5, late=True)),  # nothing to add it to
    )
    discard = next(m for m in sent if m["command"] == "discard")
    assert discard["aborted"] == cause and discard["fields"] == {"light": "on"}
    assert (events[-1]["reason"], events[-1]["node"]) == ("fault", "follower")


def test_hooks_win_over_the_experiment_and_the_save_over_both(
    tmp_path, monkeypatch, cfg
):
    constants = {"object": "cup", "light": "off", "cause": "?", "x": 1}
    cfg.experiment = {**(cfg.experiment or {}), "fields": constants}
    cause = {"ended": "fault", "node": "follower", "reason": "overload"}
    begin = (
        (command("start", 5, task="pick"), recorded(5, light="on", cause="drop")),
        (b"", answer(5)),
        (b"", recorder("start", id=5, ok=True)),
        (b"", recorded(5, x=None)),  # takes the experiment's away
    )
    ends = {
        "save": (
            (command("stop", 6), recorder("stop", id=6, ok=True)),
            (command("save", 8, fields={"cause": "slip"}), NOTHING),
        ),
        "discard": (
            (command("discard", 8, aborted=cause, fields={"cause": "slip"}), NOTHING),
        ),
    }
    for name, end in ends.items():
        (tmp_path / name).mkdir()
        sent, _, _ = drive(tmp_path / name, monkeypatch, cfg, *begin, *end)
        (message,) = (m for m in sent if m["command"] == name)
        assert message["fields"] == {"object": "cup", "light": "on", "cause": "slip"}


@pytest.mark.parametrize("end", ["save", "discard"])
def test_what_hooks_record_is_kept_as_far_as_the_experiment_leaves_room(
    tmp_path, monkeypatch, cfg, end
):
    """All of it fits alone, but not beside the experiment's fields."""
    constants = {"object": "x" * 600}
    cfg.experiment = {**(cfg.experiment or {}), "fields": constants}
    ends = {
        "save": (
            (command("stop", 6), recorder("stop", id=6, ok=True)),
            (command("save", 8), NOTHING),
        ),
        "discard": ((command("discard", 8, aborted={"ended": "fault"}), NOTHING),),
    }
    values = many("k", 140)
    sent, reports, _ = drive(
        tmp_path,
        monkeypatch,
        cfg,
        (command("start", 5, task="pick"), answer(5)),
        (b"", recorder("start", id=5, ok=True)),
        (b"", burst(*values)),
        *ends[end],
    )
    (message,) = (m for m in sent if m["command"] == end)
    kept = len(message["fields"]) - 1
    assert 100 < kept < 140
    assert message["fields"] == {**constants, **merged(values[:kept])}
    (note,) = (r["note"] for r in reports if "note" in r)
    assert note.startswith("diary: not recorded") and f"k{kept}, " in note


def test_hooks_cannot_make_a_save_fail(tmp_path, monkeypatch, cfg):
    long = "x" * 1500
    sent, reports, _ = drive(
        tmp_path,
        monkeypatch,
        cfg,
        (command("start", 5, task="pick"), answer(5)),
        (b"", recorder("start", id=5, ok=True)),
        (b"", recorded(5, a=long)),
        (b"", recorded(5, b=long)),  # each fits, both do not
        (command("stop", 6), recorder("stop", id=6, ok=True)),
        (command("save", 8, fields={"mine": long}), NOTHING),
    )
    save = next(m for m in sent if m["command"] == "save")
    assert save["fields"] == {"mine": long}
    notes = [r["note"] for r in reports if "note" in r]
    assert len(notes) == 2 and "diary: not recorded" in notes[0]
    assert "what the hooks recorded is left out" in notes[1]


def burst(*records):
    """What the hooks node sends for `record` calls made at once, each as (hook, values),
    about episode 5."""
    outbox = HookOutbox()
    for hook, fields in records:
        outbox.link(hook).record(5, **fields)
    (message,) = hook_requests.messages(Publisher("hooks"), outbox)
    return lambda: ("request_hooks", Envelope.decode(message.encode()))


def many(prefix, count):
    return [("diary", {f"{prefix}{k}": k}) for k in range(count)]


def merged(records) -> dict:
    return {name: value for _, fields in records for name, value in fields.items()}


def _saved_with(tmp_path, monkeypatch, cfg, *before, given=None, late=()):
    """The `save`, the notes and the dataset of an episode with these messages of its
    hooks before and after it was saved with `given`."""
    root, sent = _dataset(cfg), []
    forward = SessionHooks.fields

    def fields(self, given):
        sent.append(forward(self, given))
        return sent[-1]

    monkeypatch.setattr(SessionHooks, "fields", fields)

    def saved_now():
        episodes.saved(root, 0, "pick", 3, {}, "success", "ok", None, sent[-1])
        return recorder("saved", **saved(8))()

    _, reports, _ = drive(
        tmp_path,
        monkeypatch,
        cfg,
        (command("start", 5, task="pick"), answer(5)),
        (b"", recorder("start", id=5, ok=True)),
        *((b"", message) for message in before),
        (command("stop", 6), recorder("stop", id=6, ok=True)),
        (command("save", 8, fields=given or {}), NOTHING),
        (b"", recorder("save", id=8, ok=True, queued=True)),
        end=[
            (b"quit\n", NOTHING),
            (None, saved_now),
            *((None, message) for message in late),
            (None, recorder("quit")),
            (None, ENDED),
        ],
    )
    return sent[-1], [r["note"] for r in reports if "note" in r], root


def test_a_burst_of_values_is_kept_in_its_order(tmp_path, monkeypatch, cfg):
    records = [
        *many("k", 150),
        ("diary", {"a": 1, "gone": 1}),
        ("other", {"a": 2, "b": 1}),
        ("diary", {"a": 3, "gone": None}),
        ("other", {"b": 2}),
    ]
    kept, notes, _ = _saved_with(tmp_path, monkeypatch, cfg, burst(*records))
    assert kept == {**merged(many("k", 150)), "a": 3, "b": 2}
    assert notes == []


def test_of_a_burst_that_is_too_long_the_values_that_fit_are_kept(
    tmp_path, monkeypatch, cfg
):
    records = [
        ("other", {"text": "x" * 502}),
        *many("k", 200),
        ("other", {"text": "y" * 2000}),  # the one before stays
        ("diary", {"z": 1}),  # short enough
        ("other", {"text": None}),  # makes room
        ("diary", {"last": 1}),
    ]
    kept, (diary, other), _ = _saved_with(tmp_path, monkeypatch, cfg, burst(*records))
    names = [name for name in merged(many("k", 200)) if name not in kept]
    assert names and names == [f"k{k}" for k in range(200 - len(names), 200)]
    assert kept == {**merged(many("k", 200 - len(names))), "z": 1, "last": 1}
    full = {**merged(many("k", 200 - len(names) + 1)), "text": "x" * 502}
    assert len(json.dumps(full)) > episodes.FIELDS_BYTES  # there was no room for more
    assert diary.startswith("diary: not recorded") and "2048 bytes" in diary
    assert f": {', '.join(names[:10])} and {len(names) - 10} more" in diary
    assert other.startswith("other: not recorded") and other.endswith(": text")


def test_a_burst_after_the_save_is_added_as_far_as_it_fits(tmp_path, monkeypatch, cfg):
    given = {"mine": "x" * 1200}
    late = [
        burst(*many("k", 150), ("diary", {"big": "y" * 900}), ("diary", {"z": 1})),
        burst(("diary", {"k0": None, "big": 1})),  # smaller now
    ]
    _, notes, root = _saved_with(tmp_path, monkeypatch, cfg, given=given, late=late)
    first, last = episodes.lines(root)[1:]  # a line for each, not for each value
    left_out = [name for name in merged(many("k", 150)) if name not in first["fields"]]
    kept = 150 - len(left_out)
    assert 0 < kept < 150
    assert first["fields"] == {**given, **merged(many("k", kept)), "z": 1}
    rest = {name: k for name, k in first["fields"].items() if name != "k0"}
    assert last == {
        "episode": 0,
        "label": "success",
        "note": "ok",
        "fields": {**rest, "big": 1},
    }
    (note,) = notes
    assert note.startswith("diary: not recorded") and "2048 bytes" in note
    assert f": {', '.join(left_out[:10])} and {len(left_out) - 9} more" in note


def test_what_does_not_fit_beside_the_operators_new_values_is_said(
    tmp_path, monkeypatch, cfg
):
    """`roboloom label` ran in another process since the save."""
    mine = {"mine": "x" * 1200}

    def labelled():
        episodes.label(Path(cfg.output), 0, fields=mine)
        return burst(*many("k", 150))()

    _, (note,), root = _saved_with(tmp_path, monkeypatch, cfg, late=[labelled])
    fields = episodes.read(root)[0]["fields"]
    left_out = [f"k{k}" for k in range(150) if f"k{k}" not in fields]
    assert left_out and fields == {**mine, **merged(many("k", 150 - len(left_out)))}
    assert note.startswith("episode 0: not recorded")
    assert f": {', '.join(left_out[:10])} and {len(left_out) - 10} more" in note


def test_a_value_the_save_had_is_kept_for_a_save_without_it(tmp_path, monkeypatch, cfg):
    sent, *_ = drive(
        tmp_path,
        monkeypatch,
        cfg,
        (command("start", 5, task="pick"), answer(5)),
        (b"", recorder("start", id=5, ok=True)),
        (command("stop", 6), recorder("stop", id=6, ok=True)),
        (command("save", 7, fields={"cause": "slip"}), NOTHING),
        (b"", recorder("save", id=7, error="max_pending_saves reached; wait")),
        (b"", burst(("diary", {"cause": "drop", "x": 1}))),
        (command("save", 8), NOTHING),
    )
    saves = [m["fields"] for m in sent if m["command"] == "save"]
    assert saves == [{"cause": "slip"}, {"cause": "drop", "x": 1}]


def test_a_message_nobody_can_read_does_not_end_the_session_node(
    tmp_path, monkeypatch, cfg
):
    """It forwards ESTOP."""
    sent, *_ = drive(
        tmp_path,
        monkeypatch,
        cfg,
        (b"", recorded({"cup": "red"})),
        (command("estop", 5), NOTHING),
    )
    assert [m["command"] for m in sent] == ["estop", "quit"]


def test_a_hook_tells_the_operator(tmp_path, monkeypatch, cfg):
    message = {"hook": "diary", "command": "notify", "episode": None, "fields": {}}
    _, reports, _ = drive(
        tmp_path,
        monkeypatch,
        cfg,
        (b"", from_hooks("hook_request", **message, text="grip worn", level="warn")),
    )
    said = {"note": "diary: grip worn", "level": "warn", "hook": "diary"}
    assert reports == [said]


# -- what a hook sends -------------------------------------------------------------------


def test_the_link_queues_what_a_hook_sends():
    outbox = HookOutbox()
    link = outbox.link("diary")
    link.notify("  two\nlines ", "warn")
    link.episode = 3
    link.record(grip=np.float32(0.5), seen=np.bool_(True))
    link.record(4, cause=None)
    first, second, third = outbox.take()
    assert outbox.take() == []
    assert (first["hook"], first["command"]) == ("diary", "notify")
    assert (first["text"], first["level"]) == ("two lines", "warn")
    assert (second["episode"], second["fields"]) == (3, {"grip": 0.5, "seen": True})
    assert (third["episode"], third["fields"]) == (4, {"cause": None})
    json.dumps([first, second, third])
    link.notify("x" * 999)
    assert len(outbox.take()[0]["text"]) == 256


def test_a_run_of_records_is_one_message_in_its_place():
    """The session's input takes 100 messages; dora drops the others."""
    outbox = HookOutbox()
    one, two = outbox.link("one"), outbox.link("two", ["stop"])
    for k in range(150):
        one.record(1, **{f"k{k}": k})
        two.record(2, **{f"k{k}": k})
    one.notify("half way")
    one.record(1, k0="again")
    two.request("stop")
    two.record(2, end=1)
    messages = hook_requests.messages(Publisher("hooks"), outbox)
    payloads = [Envelope.decode(m.encode()).payload for m in messages]
    said = ["record", "notify", "record", "stop", "record"]
    assert [m["command"] for m in payloads] == said
    records = list(hook_requests.recorded(payloads[0]))
    assert len(records) == 300 and not list(hook_requests.recorded(payloads[1]))[1:]
    assert [(m["hook"], m["episode"], m["fields"]) for m in records[-2:]] == [
        ("one", 1, {"k149": 149}),
        ("two", 2, {"k149": 149}),
    ]
    assert hook_requests.messages(Publisher("hooks"), outbox) == []


def test_a_message_has_no_more_than_500_records():
    """The session node reads it in one piece, and it forwards ESTOP."""
    outbox = HookOutbox()
    one, two = outbox.link("one"), outbox.link("two")
    for k in range(600):
        one.record(1, k=k)
        two.record(2, k=k)
    one.notify("half way")
    for k in range(500):
        one.record(3, k=k)
    messages = hook_requests.messages(Publisher("hooks"), outbox)
    payloads = [Envelope.decode(m.encode()).payload for m in messages]
    said = ["record"] * 3 + ["notify", "record"]
    assert [m["command"] for m in payloads] == said
    records = [list(hook_requests.recorded(m)) for m in payloads]
    assert [len(each) for each in records] == [500, 500, 200, 1, 500]
    kept = [(m["hook"], m["fields"]["k"]) for each in records[:3] for m in each]
    assert kept == [(hook, k) for k in range(600) for hook in ("one", "two")]
    assert [m["fields"]["k"] for m in records[4]] == list(range(500))


def test_the_link_refuses_what_cannot_be_kept():
    link = HookOutbox().link("diary")
    with pytest.raises(ValueError, match="which episode"):
        link.record(grip=1)
    link.episode = 1
    with pytest.raises(ValueError, match="finite number"):
        link.record(grip=float("nan"))
    with pytest.raises(ValueError, match="finite number"):
        link.record(grip=[1, 2])
    with pytest.raises(ValueError, match="give the values by name"):
        link.record({"cup": "red"})
    with pytest.raises(ValueError, match="level"):
        link.notify("x", "loud")
    # without a session, e.g. on a policy server, it goes nowhere
    Hook().link.record(grip=1)
    HookLink().notify("hello")


# -- the hooks node ----------------------------------------------------------------------


class HooksNode:
    """A dora node whose session side the test plays."""

    def __init__(self, cfg):
        self.publisher = Publisher("session")
        self.incoming: list = []
        self.sent: list[tuple[str, Envelope]] = []
        self.thread = threading.Thread(
            target=episode_hooks.run, args=(self, cfg), daemon=True
        )
        self.thread.start()

    def next(self, timeout=None):
        end = time.monotonic() + (timeout or 0)
        while not self.incoming and time.monotonic() < end:
            time.sleep(0.001)
        return self.incoming.pop(0) if self.incoming else None

    def drain(self):
        return []

    def send_output(self, output, value):
        self.sent.append((output, Envelope.decode(value)))

    def tell(self, event, kind="episode_event"):
        payload = event if isinstance(event, dict) else asdict(event)
        value = self.publisher.make(kind, payload).encode()
        self.incoming.append({"type": "INPUT", "id": "event", "value": value})

    def status(self) -> dict:
        found = [m.payload["fields"] for o, m in self.sent if o == "status"]
        return found[-1] if found else {}

    def messages(self, kind="hook_request") -> list[dict]:
        return [
            each
            for o, m in self.sent
            if o == "hook_request" and m.kind == kind
            for each in hook_requests.recorded(m.payload)
        ]

    def wait(self, condition, timeout=5.0):
        end = time.monotonic() + timeout
        while not condition():
            assert time.monotonic() < end, (self.status(), self.messages())
            time.sleep(0.005)

    def ready(self):
        self.wait(lambda: self.status().get("state") == "ready")
        return self

    def ask(self, ident, task="pick"):
        """The answer to a start of episode `ident`."""
        self.tell(EpisodeStarting(task, ident, 0, "out", {}))
        done = len(self.messages("start_check"))
        self.wait(lambda: len(self.messages("start_check")) > done)
        return self.messages("start_check")[-1]

    def end(self):
        self.tell({}, "closing")
        self.thread.join(15)
        assert not self.thread.is_alive()


@pytest.fixture
def hooks_node(project, monkeypatch):
    """Starts the hooks node in this process with the given hooks."""
    monkeypatch.syspath_prepend(str(project))
    monkeypatch.delitem(__import__("sys").modules, "diary", raising=False)
    started = []

    def start(*hooks) -> HooksNode:
        cfg = load_config(with_hooks(project, *hooks), options=[])
        started.append(HooksNode(cfg))
        return started[-1]

    yield start
    for each in started:
        if each.thread.is_alive():
            each.end()


def _ended(ident=1):
    return EpisodeEnded(
        "pick", "stopped", "", 0, "out", None, None, None, None, None, 1.0, 2.0, ident
    )


def _saved(ident=1, index=0):
    return EpisodeSaved("pick", ident, index, "out", 3, None, {"rows": 3}, ())


def test_a_hook_gets_the_events_in_order_and_answers_them(hooks_node, tmp_path):
    path = tmp_path / "diary.jsonl"
    running = hooks_node(diary(path, check_start=True)).ready()
    assert running.ask(1) == {"id": 1, "refused": ""}
    assert running.ask(2, "dark") == {"id": 2, "refused": "diary: the light is off"}
    running.tell(EpisodeStarted("pick", 0, "out", 1.0, 1))
    running.tell(_ended())
    running.tell(EpisodeStarted("pick", 1, "out", 2.0, 3))  # the next one, already
    running.tell(_saved())
    running.end()
    kinds = [entry["kind"] for entry in read_diary(path)]
    assert kinds == [
        "bind",
        "check_start",
        "check_start",
        "episode_started",
        "episode_ended",
        "episode_started",
        "episode_saved",
        "close",
    ]
    # what it records is about the episode of the event it handles
    records = [m for m in running.messages() if m["command"] == "record"]
    assert [(m["episode"], m["fields"]) for m in records] == [
        (1, {"light": "on"}),
        (2, {"light": "on"}),
        (1, {"ended": "stopped"}),
        (1, {"rows": 3}),
    ]
    (note,) = [m for m in running.messages() if m["command"] == "notify"]
    assert (note["hook"], note["text"]) == ("diary", "saved as 0")
    # a check's own messages are there before its answer
    kinds = [m.kind for output, m in running.sent if output == "hook_request"]
    assert kinds.index("hook_request") < kinds.index("start_check")


def test_a_hook_that_raises_or_is_slow_holds_nothing_back(hooks_node, tmp_path):
    slow, other = tmp_path / "slow", tmp_path / "other"
    running = hooks_node(
        diary(slow, name="slow", kwargs={"slow_s": 0.4}),
        diary(other, name="other", kwargs={"raises": ["episode_started"]}),
    ).ready()
    running.tell(EpisodeStarted("pick", 0, "out", 1.0, 1))
    running.tell(_ended())
    running.wait(lambda: len(read_diary(other)) == 3)
    assert len(read_diary(slow)) < 3  # still at work
    running.wait(lambda: running.status()["hooks"]["other"]["errors"] == 1)
    fields = running.status()["hooks"]
    assert fields["other"]["last_error"] == "RuntimeError: no episode_started today"
    assert fields["slow"]["queued"] > 0 and fields["slow"]["errors"] == 0
    levels = [m.payload["level"] for o, m in running.sent if o == "status"]
    assert levels[0] == "ok" and levels[-1] == "warn"
    running.end()  # what was still queued is handled first
    assert [e["kind"] for e in read_diary(slow)][-2:] == ["episode_ended", "close"]


def test_a_check_that_takes_too_long_or_raises_refuses(hooks_node, project, tmp_path):
    (project / "checks.py").write_text(
        textwrap.dedent(
            """
            import asyncio, sys, time

            class Slow:
                def check_start(self, event):
                    time.sleep(0.5)

            class Raises:
                def check_start(self, event):
                    raise OSError("no camera")

            class Leaves:
                def check_start(self, event):
                    sys.exit("done")

            class Cancelled:
                def check_start(self, event):
                    raise asyncio.CancelledError("no answer")

            class Says:
                def check_start(self, event):
                    return False
            """
        )
    )

    def asked(factory):
        entry = {"factory": f"checks:{factory}", "check_start": True, "timeout_s": 0.1}
        running = hooks_node(entry).ready()
        first = running.ask(1)["refused"]
        second = running.ask(2)["refused"]  # the hook can be asked again
        running.end()
        return first, second

    for why in asked("Slow"):
        assert "Slow:0: no answer to the start within 0.1 s" in why
    assert asked("Raises") == ("Raises:0: OSError: no camera",) * 2
    assert asked("Leaves") == ("Leaves:0: SystemExit: done",) * 2
    assert asked("Cancelled") == ("Cancelled:0: CancelledError: no answer",) * 2
    for why in asked("Says"):
        assert "check_start must return None" in why


def test_an_event_from_before_the_hooks_were_loaded_is_kept(hooks_node, tmp_path):
    path = tmp_path / "diary.jsonl"
    running = hooks_node(diary(path))
    running.tell(_saved(None, 6))  # left by an earlier run
    running.wait(lambda: running.messages() == [] and path.exists())
    running.wait(
        lambda: running.status().get("hooks", {}).get("diary", {}).get("errors")
    )
    assert read_diary(path)[-1]["episode_index"] == 6
    assert "which episode" in running.status()["hooks"]["diary"]["last_error"]


@pytest.mark.parametrize(
    ("hook", "problem"),
    [
        ({"factory": "nowhere:Hook"}, "No module named 'nowhere'"),
        ({"factory": "diary:broken"}, "ValueError: no camera to check with"),
        ({"factory": "diary:silent"}, "ConfigError"),  # an error without a text
        ({"factory": "diary:Diary"}, "TypeError"),  # path is missing
        ({"factory": "diary:Gate", "kwargs": {"path": os.devnull}}, "it has a step"),
        ({"factory": "roboloom.hooks:Hook", "check_start": True}, "but it has none"),
    ],
)
def test_a_hook_that_does_not_load_is_said_in_the_status(hooks_node, hook, problem):
    running = hooks_node(hook)
    running.wait(lambda: running.status().get("state") == "failed")
    assert problem in running.status()["error"]
    running.tell(_ended())  # nobody is there for it
    running.end()


def test_the_node_ends_when_the_session_node_does(hooks_node, tmp_path):
    running = hooks_node(diary(tmp_path / "d")).ready()
    running.incoming.append({"type": "INPUT_CLOSED", "id": "event"})
    running.thread.join(5)
    assert not running.thread.is_alive()
    assert read_diary(tmp_path / "d")[-1]["kind"] == "close"


def test_the_node_does_not_wait_for_ever_at_the_end(hooks_node, tmp_path, monkeypatch):
    monkeypatch.setattr(episode_hooks, "DRAIN_S", 0.2)
    running = hooks_node(diary(tmp_path / "d", kwargs={"slow_s": 1.0})).ready()
    running.tell(EpisodeStarted("pick", 0, "out", 1.0, 1))
    began = time.monotonic()
    running.end()
    assert time.monotonic() - began < 0.9
    (note,) = running.messages()
    assert note["level"] == "warn" and "1 events not handled" in note["text"]


# -- a policy node's hooks ---------------------------------------------------------------


def test_policy_hooks_know_the_episode_and_get_no_new_kinds(tmp_path):
    from test_policy_hooks import Gate, Policy

    _, c = _controller(tmp_path)
    gate = Gate()
    c.policy = Policy([gate])
    c._bind_hooks()
    c.start("task", 3, 41)
    c.stop()
    c.shutdown()
    started, ended = gate.events
    assert (started.episode_id, ended.episode_id) == (41, 41)
    assert (ended.steps, ended.interventions) == (0, 0)  # still counted here
    assert list(EVENTS) == [
        "episode_started",
        "episode_ended",
        "control_changed",
        "policy_restarted",
        "observation_stale",
    ]


def test_a_policy_server_gets_the_events_it_knew():
    from roboloom.policy.remote import RemoteEvents

    calls: list = []

    class Remote:
        events = ("episode_started",)

        def _call(self, method, payload):
            calls.append(payload)

    RemoteEvents(Remote()).on_event(EpisodeStarted("pick", 0, "out", 1.0, 41))
    assert "episode_id" not in calls[0] and calls[0]["task"] == "pick"


# -- the session -------------------------------------------------------------------------


def test_a_session_waits_for_the_answer_of_the_slowest_check(tmp_path, cfg):
    cfg.hooks[0]["timeout_s"] = 30.0
    session = make_fake_session(tmp_path, cfg)
    waits = []
    session.wait_report = lambda ident, timeout=10.0: waits.append(timeout) or {}
    session.start("pick")
    cfg.hooks = None
    session.start("pick")
    assert waits == [40.0, 10.0]


def test_the_end_of_a_session_leaves_the_hooks_time_to_finish(tmp_path, cfg):
    waits = []
    for hooks in (cfg.hooks, None):
        cfg.hooks = hooks
        session = make_fake_session(tmp_path, cfg)
        session.process.wait.side_effect = lambda timeout: waits.append(timeout)
        session.close(release=False)
    assert waits == [25.0, 15.0]


def test_waiting_does_not_help_when_a_hook_did_not_load(tmp_path, cfg):
    session = make_fake_session(tmp_path, cfg)
    nodes = {"hooks": {"fields": {"state": "failed", "error": "no module"}}}
    session.client.status.return_value = {"nodes": nodes}
    began = time.monotonic()
    with pytest.raises(SessionError, match="hooks: no module"):
        session.wait_ready(20)
    assert time.monotonic() - began < 5


def test_the_screen_says_what_the_hooks_do():
    def shown(**fields):
        return present(NodeSnapshot("hooks", "hooks", "", "ok", 0.0, fields))

    failed = shown(state="failed", error="no module", hooks={})
    assert failed.state == "failed" and "no module" in str(failed.explanation)
    hook = {"errors": 2, "last_error": "OSError: no camera", "queued": 1}
    text = str(shown(state="ready", error="", hooks={"diary": hook}).explanation)
    assert "diary" in text and "1 events waiting" in text
    assert "2 errors, last: OSError: no camera" in text


# -- through the dataflow ----------------------------------------------------------------


@pytest.mark.e2e
@pytest.mark.parametrize("options", [[], ["policy"]], ids=["collection", "inference"])
def test_the_same_hook_in_collection_and_inference(project, tmp_path, options):
    path = tmp_path / "diary.jsonl"
    kwargs = {"raises": ["episode_discarded"], "values": 150}
    config = with_hooks(project, diary(path, check_start=True, kwargs=kwargs))
    policy = {"policy": "roboloom.policy:hold"} if options else {}
    notes: list[dict] = []
    with Session.launch(
        config, options=options, log_dir=tmp_path / "logs", screen=False, **policy
    ) as session:
        session.listen(notes.append)
        session.wait_ready(60)
        session.record("pick", 0.6, fields={"object": "cup"})
        with pytest.raises(SessionError, match="diary: the light is off"):
            session.record("dark", 0.6)
        session.record("pick", 0.4, keep=lambda episode: False)
        # the last one is saved after `quit`, and the hook hears of it all the same
        session.record("pick", 0.6, label="failure", fields={"rows": "mine"})
        root = Path(session.cfg.output)
        began = time.monotonic()
    assert time.monotonic() - began < 10
    assert session.process.returncode == 0  # ended by itself, not by a signal
    entries = read_diary(path)
    asked = [e["task"] for e in entries if e["kind"] == "check_start"]
    assert asked == ["pick", "dark", "pick", "pick"]
    driver = "policy" if options else "controller"
    assert {driver, "follower", "recorder"} <= set(entries[1]["nodes"])
    by_episode: dict = {}
    for entry in entries:
        if "episode_id" in entry:
            by_episode.setdefault(entry["episode_id"], []).append(entry)
    ends = [[e["kind"] for e in each] for each in by_episode.values()]
    start = ["episode_started", "episode_ended"]
    assert ends == [
        [*start, "episode_saved"],
        [*start, "episode_discarded"],
        [*start, "episode_saved"],
    ]
    first, _, last = by_episode.values()
    assert first[-1]["episode_index"] == 0 and last[-1]["episode_index"] == 1
    assert last[-1]["label"] == "failure" and last[-1]["frames"] > 0
    assert entries[-1]["kind"] == "close"
    records = episodes.read(root)
    assert sorted(records) == [0, 1]
    base = {"light": "on", "ended": "stopped", **{f"k{k}": k for k in range(150)}}
    assert records[0]["fields"] == {
        **base,
        "object": "cup",
        "rows": first[-1]["frames"],
    }
    assert records[1]["fields"] == {**base, "rows": "mine"}
    assert records[1]["label"] == "failure"
    assert "diary: saved as 1" in [n.get("note") for n in notes]
    assert "no episode_discarded today" in (tmp_path / "logs/hooks.log").read_text()


@pytest.mark.e2e
def test_hooks_that_do_not_load_refuse_the_start(project, tmp_path):
    config = with_hooks(project, {"factory": "nowhere:Hook"})
    with Session.launch(
        config, options=[], log_dir=tmp_path / "logs", screen=False
    ) as session:
        with pytest.raises(SessionError, match="No module named 'nowhere'"):
            session.record("pick", 0.5)
        root = Path(session.cfg.output)
    assert not (root / episodes.EPISODES).exists()
    assert os.path.exists(tmp_path / "logs" / "hooks.log")
