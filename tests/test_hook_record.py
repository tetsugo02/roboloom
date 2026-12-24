"""What each hook did, in the status and the episode's record, and the notes a YAML file
declares as columns of the dataset (`hooks[].record`)."""

from __future__ import annotations

import json
import time

import numpy as np
import pytest
import yaml
from test_followers import policy_tree
from test_hooks import NAMES, Change, Events, chain, context, ended
from test_policy_hooks import Gate, Policy, setup, tick
from test_policy_observation import _controller
from test_policy_takeover import OPTIONS, _intent
from test_policy_takeover import _project as _teleop_project
from test_policy_takeover import _state as _teleop_state
from test_recording import FakeDataset, action

from roboloom.config import load_config, parse_config
from roboloom.core.protocol import Envelope, Publisher
from roboloom.errors import ConfigError
from roboloom.hooks import ControlChanged, Hook, Requirements
from roboloom.hooks.config import parse_hooks
from roboloom.recording import EpisodeRecorder, episodes, features
from roboloom.runtime import node as runtime
from roboloom.runtime.flow import build_flow
from roboloom.ui.render import RENDERERS

MS = 1_000_000
TOTALS = {
    "hook_ms",
    "hook_max_ms",
    "hook_errors",
    "hook_error",
    "hook_over",
    "filtered",
}


# -- per hook, in the status and the episode's record ------------------------------------


def test_the_status_says_what_each_hook_did(monkeypatch):
    def judge(action, ctx):
        ctx.note(score=0.25, why="slip")
        return action * [1, 2]

    def broken(action, ctx):
        raise RuntimeError("no model")

    factories = {
        "local:judge": lambda: Change(function=judge),
        "local:broken": lambda: Change(Requirements(), broken),
        "local:same": lambda: Change(Requirements(), lambda a, ctx: None),
    }
    monkeypatch.setattr(
        "roboloom.hooks.config.load_reference", lambda ref, *args: factories[ref]
    )
    c = chain(
        [],
        [
            {"factory": "local:judge", "name": "gate", "writes": ["b.grip"]},
            {"factory": "local:broken", "name": "guard", "on_error": "pass"},
            {"factory": "local:same", "name": "gate"},
        ],
    )
    for _ in range(3):
        c.run(np.ones(2), context())
    status = c.status()
    assert set(status) == TOTALS | {"hooks"}
    assert (status["hook_errors"], status["filtered"]) == (3, 3)
    assert list(status["hooks"]) == ["gate", "guard", "gate:2"]
    gate, guard = status["hooks"]["gate"], status["hooks"]["guard"]
    assert set(gate) == {"changed", "errors", "over", "max_ms", "last_error", "notes"}
    assert (gate["changed"], gate["errors"], gate["last_error"]) == (3, 0, "")
    assert gate["notes"] == {"score": 0.25, "why": "slip"}
    assert (guard["changed"], guard["errors"]) == (0, 3)
    assert guard["last_error"] == "RuntimeError: no model" and guard["notes"] == {}
    msg = Publisher("policy").make("status", {"fields": status})
    assert Envelope.decode(msg.encode()).payload["fields"] == status
    json.dumps(status)
    c.reset_stats()  # the next episode
    assert c.status()["hooks"]["gate"]["notes"] == {}
    assert c.status()["hooks"]["guard"]["errors"] == 0
    c.close()


def test_a_late_event_shows_at_the_hook_that_was_late():
    h = Events()
    h.requirements = lambda: Requirements(on_error="pass", budget_ms=0.001)
    c = chain([h], [])
    c.emit(ended())
    assert h.entered.wait(1)
    c.emit(ControlChanged("policy", "teleop", "takeover"))
    (stats,) = c.status()["hooks"].values()
    assert stats["errors"] == 1
    assert "control_changed barrier timed out" in stats["last_error"]
    h.block.set()
    c.close()


@pytest.mark.parametrize("command", ["stop", "discard", "estop", "release"])
def test_the_policy_node_reports_the_end_of_an_episode_at_once(
    tmp_path, monkeypatch, command
):
    """`save` copies the last status: the counts of the whole episode have to be there."""
    _, c = setup(tmp_path, Gate())
    session = Publisher("session")
    batches = iter(
        [
            [(None, None)],  # one status, then none is due for 250 ms
            [("session", session.make("session", {"command": command}))],
            [("session", session.make("session", {"command": "quit"}))],
        ]
    )
    statuses = []
    monkeypatch.setattr(runtime, "_prepare", lambda *a, **kw: True)

    def events(_):
        if statuses and c.running:
            tick(c)  # what the hook does after the last status
        return next(batches)

    monkeypatch.setattr(runtime, "_events", events)
    monkeypatch.setattr(
        runtime, "_send", lambda _, port, msg: statuses.append(msg.payload["fields"])
    )
    runtime._policy(object(), c)
    assert [s["running"] for s in statuses] == [True, False]
    assert [s["hooks"]["Gate:0"]["changed"] for s in statuses] == [0, 1]
    c.shutdown()


def test_the_status_line_keeps_the_totals_only(tmp_path):
    _, c = setup(tmp_path, Gate())
    tick(c)
    _, detail = RENDERERS["controller"](c.status())
    assert "filtered=1" in detail.plain and "Gate:0" not in detail.plain
    c.shutdown()


# -- columns ------------------------------------------------------------------------------

ENTRY = {"factory": "nonexistent:do_not_import", "name": "gate"}
SCORE = {"score": "float32", "open": "int64"}


def _hooked(tmp_path, *entries, **settings):
    return _controller(tmp_path, hooks=list(entries), **settings)[0]


def test_the_columns_come_from_the_yaml_alone(tmp_path):
    plain = features(_hooked(tmp_path / "plain", ENTRY))
    assert not [key for key in plain if key.startswith("hook.")]
    cfg = _hooked(tmp_path / "declared", {**ENTRY, "record": SCORE})
    declared = features(cfg)
    one = {"shape": (1,), "names": None}
    assert {k: v for k, v in declared.items() if k not in plain} == {
        "hook.gate.score": {"dtype": "float32", **one},
        "hook.gate.open": {"dtype": "int64", **one},
        "hook.gate.valid": {"dtype": "float32", **one},
    }
    assert plain == {k: v for k, v in declared.items() if k in plain}


def test_the_flow_has_the_notes_only_when_a_hook_records_them(tmp_path):
    def nodes(cfg):
        return {n["id"]: n for n in build_flow(cfg)["nodes"]}

    plain = nodes(_hooked(tmp_path / "plain", ENTRY))
    assert "hook_values" not in json.dumps(list(plain.values()))
    declared = nodes(_hooked(tmp_path / "declared", {**ENTRY, "record": SCORE}))
    assert "hook_values" in declared["policy"]["outputs"]
    stream = declared["recorder"]["inputs"]["hook_values_policy"]
    assert stream["source"] == "policy/hook_values" and stream["queue_size"] >= 2
    entry = {**ENTRY, "record": SCORE, "sources": ["teleop"]}
    path = _teleop_project(tmp_path / "teleop", hooks=[entry])
    teleop = nodes(load_config(path, options=OPTIONS))
    assert "hook_values_policy" in teleop["recorder"]["inputs"]


@pytest.mark.parametrize(
    "change,match",
    [
        ({"record": ["score"]}, "record: expected a mapping"),
        ({"record": {"score": "float64"}}, "score: expected float32 or int64"),
        ({"record": {"score": ["float32"]}}, "score: expected float32 or int64"),
        ({"record": {"a/b": "float32"}}, "'a/b'"),
        ({"record": {"a.b": "float32"}}, "'a.b'"),
        ({"record": {"valid": "float32"}}, "'valid'"),
        ({"record": {3: "float32"}}, "record: 3"),
        ({"record": {f"n{i}": "float32" for i in range(17)}}, "at most 16"),
        ({"record": SCORE, "name": None}, "record needs a name"),
        ({"record": SCORE, "name": "left/gate"}, "record needs a name"),
        ({"record": SCORE, "name": "left.gate"}, "record needs a name"),
    ],
)
def test_a_declaration_that_makes_no_column_is_refused(change, match):
    entry = {k: v for k, v in {**ENTRY, **change}.items() if v is not None}
    with pytest.raises(ConfigError, match=match):
        parse_hooks([entry], NAMES)


def test_hooks_that_record_need_names_of_their_own():
    twice = [{**ENTRY, "record": {"a": "int64"}}, {**ENTRY, "record": {"b": "int64"}}]
    with pytest.raises(ConfigError, match=r"hooks\[1\].*'gate'.*hooks\[0\]"):
        parse_hooks(twice, NAMES)
    parse_hooks([twice[0], ENTRY, {**ENTRY, "record": {}}], NAMES)


def test_only_a_hook_that_steps_can_record():
    class EventOnly(Hook):
        def on_episode_started(self, event):
            pass

    slot = {"from": "policy", "name": "gate", "record": SCORE}
    for hooks, count in ([], 0), ([EventOnly()], 0), ([Change(), Change()], 2):
        entry = {**slot, "writes": list(NAMES)}
        with pytest.raises(ConfigError, match=f"one hook with a step, not {count}"):
            chain(hooks, [entry])
    # the policy may bring event hooks next to the one that steps
    noting = Change(Requirements(), lambda a, ctx: ctx.note(score=1, open=0))
    c = chain([EventOnly(), noting], [slot])
    c.run(np.ones(2), context())
    assert c.recorded == {"hook.gate.score": 1.0, "hook.gate.open": 0}
    c.close()
    with pytest.raises(ConfigError, match="requires backend: process"):
        parse_hooks([slot], NAMES, backend="server")


@pytest.mark.parametrize(
    "notes,kept,wrong",
    [
        ({"score": 0.5, "open": 1}, {"score": 0.5, "open": 1}, ""),
        ({"score": True, "open": False, "why": "x"}, {"score": 1.0, "open": 0}, ""),
        ({"score": None, "open": 2}, {"open": 2}, ""),
        ({"open": 2}, {"open": 2}, ""),
        (
            {"score": "high", "open": 1},
            {"open": 1},
            "record.score: expected float32, not 'high'",
        ),
        ({"score": 1e300, "open": 1}, {"open": 1}, "record.score: expected float32"),
        ({"score": 10**400, "open": 1}, {"open": 1}, "record.score: expected float32"),
        (
            {"score": 1, "open": 0.5},
            {"score": 1.0},
            "record.open: expected int64, not 0.5",
        ),
        ({"score": 1, "open": 2**63}, {"score": 1.0}, "record.open: expected int64"),
    ],
)
def test_a_note_that_does_not_fit_its_column_never_changes_the_action(
    notes, kept, wrong
):
    def judge(action, ctx):
        ctx.note(**notes)
        return action * [1, 5]

    entry = {"from": "policy", "name": "gate", "writes": ["b.grip"], "record": SCORE}
    c = chain([Change(function=judge)], [entry])  # on_error: fail
    for _ in range(2):
        assert c.run(np.ones(2), context()).tolist() == [1.0, 5.0]
    assert c.recorded == {f"hook.gate.{key}": value for key, value in kept.items()}
    stats = c.status()["hooks"]["gate"]
    assert stats["errors"] == (2 if wrong else 0) and wrong in stats["last_error"]
    assert stats["notes"] == notes
    c.close()


class Noting(Gate):
    """Notes the step it is in, and says so in the action."""

    def __init__(self, base=1000.0, every=1, **kwargs):
        super().__init__(value=base, **kwargs)
        self.base, self.every = base, every

    def step(self, action, ctx):
        self.value = self.base + ctx.step
        if ctx.step % self.every == 0:
            ctx.note(score=float(ctx.step), open=ctx.step % 2)
        return super().step(action, ctx)


def _noting(tmp_path, gate, **settings):
    cfg, c = _controller(tmp_path, action_horizon=4, **settings)
    cfg.dataset_fps = 10  # rows of 100 ms
    return cfg, _wire(c, gate)


def _wire(c, gate, **entry):
    gate.writes = (c.names[0],)
    entry = {
        "from": "policy",
        "name": "gate",
        "writes": [c.names[0]],
        "record": SCORE,
        **entry,
    }
    c.cfg["hooks"] = [entry]
    c.hook_entries = parse_hooks([entry], c.names, teleop=bool(c.teleop))
    c.policy = Policy([gate])
    c._bind_hooks()
    c.start("task", 7)
    return c


def _notes(noted: dict) -> Envelope:
    return Publisher("policy").make("hook_values", noted)


def _column(rows, name):
    return [row[f"hook.gate.{name}"].item() for row in rows]


@pytest.mark.parametrize("first_ms", [30, -20])
def test_a_row_has_the_notes_of_the_command_it_records(tmp_path, first_ms):
    """10 actions, 20 commands and 10 rows a second: the first command of a row is the
    first or the second of its action."""
    cfg, c = _noting(tmp_path, Noting(), interpolation_multiplier=2)
    recorder = EpisodeRecorder(cfg)
    t = time.monotonic_ns()
    recorder.start("task", t, write=False)
    for k in range(12):
        sent = tick(c, k)["follower"]
        noted = c.hook_values({"follower": sent})
        assert noted["command_seqs"] == [sent.seq]
        recorder.ingest("hook_values_policy", _notes(noted))
        msg = action(sent.seq, t + (first_ms + 50 * k) * MS)
        msg.payload["positions"] = sent.payload["positions"]
        recorder.ingest("action_follower", msg)
    recorder.stop(t + 600 * MS)
    for _ in range(2):  # `frames` starts over each time
        rows = recorder.frames()
        assert _column(rows, "score") == [0, 1, 2, 3, 4, 5]
        assert _column(rows, "open") == [0, 1, 0, 1, 0, 1]
        assert _column(rows, "valid") == [1] * 6
    declared = features(cfg)
    assert set(rows[0]) == set(declared) | {"task"}
    for key in ("score", "open", "valid"):
        value = rows[0][f"hook.gate.{key}"]
        assert (
            value.shape == (1,) and value.dtype == declared[f"hook.gate.{key}"]["dtype"]
        )
    c.shutdown()


def test_a_row_without_a_note_repeats_the_last_one_and_is_not_valid(tmp_path):
    cfg, c = _noting(tmp_path, Noting(every=2))
    recorder = EpisodeRecorder(cfg)
    t = time.monotonic_ns()
    recorder.start("task", t, write=False)
    for k in range(1, 7):  # nothing is sent in the first row
        sent = tick(c, k)["follower"]
        noted = c.hook_values({"follower": sent})
        if noted is not None and k != 5:  # the notes of step 4 are lost
            recorder.ingest("hook_values_policy", _notes(noted))
        recorder.ingest("action_follower", action(sent.seq, t + (10 + 100 * k) * MS))
    recorder.stop(t + 800 * MS)
    rows = recorder.frames()
    assert _column(rows, "score") == [0, 0, 0, 2, 2, 2, 2, 2]
    assert _column(rows, "valid") == [0, 1, 0, 1, 0, 0, 0, 0]
    c.shutdown()
    # the next episode does not begin with what the last one ended with
    recorder.discard()
    recorder.start("next", t, write=False)
    recorder.stop(t + 100 * MS)
    assert _column(recorder.frames(), "score") == [0]


def test_streamed_rows_keep_the_notes_until_their_command_was_sent(tmp_path):
    cfg, c = _noting(tmp_path, Noting())
    dataset = FakeDataset()
    recorder = EpisodeRecorder(cfg, background_save=False, dataset=dataset)
    t = time.monotonic_ns()
    recorder.start("task", t)
    for k in range(50):
        sent = tick(c, k)["follower"]
        noted = _notes(c.hook_values({"follower": sent}))
        recorder.ingest("hook_values_policy", noted)
        recorder.ingest("action_follower", action(sent.seq, t + (10 + 100 * k) * MS))
        recorder.poll(t + (11 + 100 * k) * MS)
    assert _column(dataset.frames, "score") == list(range(49))
    assert set(_column(dataset.frames, "valid")) == {1}
    (values,) = recorder.hook_values.values()
    assert len(values.by_command) <= 2  # nothing piles up during an episode
    # what the recorder measures does not count these messages
    assert len(recorder.stats["latency_ms"]) == 50
    c.shutdown()


def test_only_the_followers_of_the_policy_have_its_notes(tmp_path):
    """Another controller counts its own commands: the same numbers mean nothing here."""
    from roboloom.recording.hook_values import HookValues

    values = HookValues({"gate": {"hook.gate.score": "float32"}}, ["right"])
    seqs = {"command_seqs": [4, 5], "values": {"hook.gate.score": 0.5}}
    values.ingest(_notes(seqs))
    assert values.row({"left": 4})["hook.gate.valid"] == [0]
    assert values.row({"left": 9, "right": 5})["hook.gate.valid"] == [1]


def test_a_command_for_two_followers_has_one_note(tmp_path):
    tree = policy_tree(tmp_path)
    policy = tree["controllers"]["policy"]
    policy.update(observe=[], max_speed={"follower": 1e6, "left": 1e6})
    cfg = parse_config(tree)
    c = _wire(cfg.controllers["policy"], Noting())
    for name in ("follower", "left"):
        c.observe(name, _teleop_state(time.monotonic_ns(), [2048.0] * 17))
    sent = c.tick()
    noted = c.hook_values(sent)
    assert noted["command_seqs"] == [sent["follower"].seq, sent["left"].seq]
    assert noted["values"] == {"hook.gate.score": 0.0, "hook.gate.open": 0}
    c.shutdown()


def test_notes_follow_who_drives(tmp_path):
    cfg = load_config(_teleop_project(tmp_path), options=OPTIONS)
    gate = Noting(base=2048.0, sources=("policy", "teleop"))
    c = _wire(cfg.controllers["policy"], gate, sources=["teleop"])
    lead = [2048.0] * len(cfg.inputs["leader"].joint_names)
    c.observe("follower", _teleop_state(time.monotonic_ns(), [2048.0] * len(c.names)))
    sent = c.tick()
    assert (
        sent and c.hook_values(sent) is None
    )  # the hook sits out the policy's actions
    c.begin_teleop()
    sent = c.teleop_update("leader", _intent(1, None, lead))
    first = c.hook_values(sent)
    assert first["command_seqs"] == [sent["follower"].seq]
    assert first["values"]["hook.gate.score"] == 1.0
    assert c.hook_values({}) is None  # nothing was sent
    c.resume_policy()
    sent = c.tick()
    assert sent and c.hook_values(sent) is None  # and not teleoperation's last ones
    c.shutdown()


@pytest.mark.e2e
def test_a_saved_episode_has_the_notes_and_what_each_hook_did(
    tmp_path, tests_pythonpath
):
    import pyarrow.parquet as pq

    from roboloom.recording.check import check_dataset
    from roboloom.runtime.session import Session

    _, c = _controller(tmp_path)
    path = next(tmp_path.rglob("nodes/policy.yaml"))
    node = yaml.safe_load(path.read_text())
    node.update(
        factory="roboloom.policy:hold",
        rate_hz=20,
        hooks=[
            {
                "factory": "policies:noting_gate",
                "kwargs": {"joint": c.names[1]},
                "writes": [c.names[1]],
                "name": "gate",
                "record": {"target": "float32", "step": "int64"},
            }
        ],
    )
    path.write_text(yaml.safe_dump(node))
    config = path.parent.parent / "config.yaml"
    with Session.launch(
        config, options=["policy"], log_dir=tmp_path / "logs", screen=False
    ) as session:
        session.wait_ready(30)
        for _ in range(2):
            session.start("hooks")
            time.sleep(1.5)
            session.stop()
            assert session.save(wait=True).saved
        root = tmp_path / session.cfg.output
    for record in episodes.read(root).values():
        fields = record["controllers"]["policy"]
        assert fields["running"] is False  # the status after the end of the episode
        gate = fields["hooks"]["gate"]
        assert (gate["errors"], gate["last_error"]) == (0, "")
        assert gate["changed"] == fields["filtered"] > 0
        assert gate["notes"]["step"] == fields["step"] - 1
        assert gate["notes"]["phase"] == "closing"
    files = [p for p in root.rglob("*.parquet") if "data" in p.parts]
    rows = [row for p in sorted(files) for row in pq.read_table(p).to_pylist()]

    def scalar(row, key):
        return np.ravel(row[key]).item()

    valid = [row for row in rows if scalar(row, "hook.gate.valid")]
    sent = [row for row in rows if scalar(row, "action.valid")]
    assert len(valid) == len(sent) > 15
    for row in valid:  # the hook's target is the action of the same row
        assert row["action"][1] == pytest.approx(scalar(row, "hook.gate.target"))
    for index in (0, 1):
        steps = [
            scalar(r, "hook.gate.step") for r in valid if r["episode_index"] == index
        ]
        assert steps == sorted(steps) and steps[0] <= 3
    report = check_dataset(root)
    assert not report.problems, report.problems
