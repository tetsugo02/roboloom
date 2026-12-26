"""The fields that an experiment file gives every episode (`fields`), and those it has the
operator choose when an episode is saved (`field_choices`)."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml
from conftest import make_fake_session, mock_project, run_session_node
from test_experiments import EXPERIMENT, _project
from test_operator_backends import FakeSession, Notices, _ended, _recording, ready
from test_textual_ui import FakeBackend, _operations_of_a_session

from roboloom import Session
from roboloom.api import InProcessSession
from roboloom.config import load_config, load_experiment, with_changes
from roboloom.drivers.mock import MockBus
from roboloom.errors import ConfigError
from roboloom.policy.remote import served_by_experiment
from roboloom.recording import episodes
from roboloom.recording.manifest import snapshot
from roboloom.runtime.node import config_from_env
from roboloom.runtime.session import EpisodeResult, config_env
from roboloom.ui.app import FieldDialog, OperatorApp
from roboloom.ui.backend import RecordingPlan, SessionBackend
from roboloom.ui.keys import parse_keys
from roboloom.ui.models import FieldQuestion, LogEvent, Notice, Snapshot
from roboloom.ui.record import record

FIELDS = {"object": "cup", "distance_cm": 5}
CHOICES = {"cause": ["slip", "red cup's rim"], "tries": [1, 2]}


# -- the experiment file ----------------------------------------------------------------


def test_the_nodes_get_the_fields_of_the_experiment(tmp_path, monkeypatch):
    file = _project(tmp_path, monkeypatch, fields=FIELDS, field_choices=CHOICES)
    run = load_experiment("drawer")
    assert run.fields == FIELDS and run.field_choices == CHOICES
    cfg = load_config("rakuda2", options=run.options, experiment=run)
    assert cfg.episode_fields == FIELDS and cfg.field_choices == CHOICES
    child = config_from_env(cfg.path, config_env(cfg))
    assert child.episode_fields == FIELDS and child.field_choices == CHOICES
    # what a loaded one gives loads again, also with a value of `--set` over it
    again = load_experiment(run.settings())
    assert again.fields == FIELDS and again.field_choices == CHOICES
    changed = with_changes(run, [("controllers.policy.rate_hz", 3)])
    assert changed.fields == FIELDS and changed.field_choices == CHOICES
    assert served_by_experiment(str(file))[0] == "policies:creep"
    # each episode's record has them; the configuration of the dataset is the same
    plain = load_experiment({**EXPERIMENT, "name": "drawer"})
    plain_cfg = load_config("rakuda2", options=run.options, experiment=plain)
    assert snapshot(cfg) == snapshot(plain_cfg)
    assert plain_cfg.episode_fields == {} and plain_cfg.field_choices == {}
    assert load_config("rakuda2").field_choices == {}  # nor without an experiment


def test_a_dollar_sign_is_escaped_on_the_way_to_the_nodes(tmp_path, monkeypatch):
    """dora refuses a dataflow with a `$` in a value of its environment."""
    price = {"price": "$5", "text $": '${HOME} \\$ \\u0024 \\\\ "$"'}
    _project(tmp_path, monkeypatch, fields=price, field_choices={"c": ["$1", "\\$2"]})
    run = load_experiment("drawer")
    step = "controllers.policy.kwargs.step"
    run = with_changes(run, [(step, "$HOME")])  # `--set`
    cfg = load_config("rakuda2", options=run.options, experiment=run)
    env = config_env(cfg)
    assert "$" not in env["ROBOLOOM_EXPERIMENT"]
    child = config_from_env(cfg.path, env)
    assert child.experiment == cfg.experiment and child.episode_fields == price
    assert child.controllers["policy"].cfg["kwargs"] == {"step": "$HOME"}


@pytest.mark.parametrize(
    ("keys", "problem"),
    [
        ({"fields": ["cup"]}, "fields: expected a mapping"),
        ({"fields": {"object": ["cup"]}}, r"field object: .* not \['cup'\]"),
        ({"fields": {"a=b": "x"}}, "field name 'a=b'"),
        ({"fields": {"a": "x" * 2048}}, "at most 2048 bytes"),
        ({"field_choices": ["cause"]}, "field_choices: expected a mapping"),
        ({"field_choices": {"cause": "slip"}}, "field_choices.cause: expected a list"),
        ({"field_choices": {"cause": []}}, "field_choices.cause: expected a list"),
        ({"field_choices": {"cause": ["slip", None]}}, "cause: .* no value is always"),
        ({"field_choices": {"cause": ["slip", ""]}}, "cause: .* no value is always"),
        ({"field_choices": {"cause": [{"a": 1}]}}, "field cause: expected text"),
        ({"field_choices": {"a=b": ["x"]}}, "field name 'a=b'"),
        ({"field_choices": {"tries": [1, "1"]}}, "field_choices.tries: '1' is there t"),
        ({"field": {"object": "cup"}}, r"unknown keys field \(did you mean fields"),
    ],
)
def test_other_fields_of_an_experiment_are_refused(
    tmp_path, monkeypatch, keys, problem
):
    file = _project(tmp_path, monkeypatch, **keys)
    with pytest.raises(ConfigError, match=problem) as refused:
        load_experiment("drawer")
    assert str(file) in str(refused.value).replace("configs/", f"{tmp_path}/configs/")
    with pytest.raises(ConfigError, match=problem):
        load_experiment({**EXPERIMENT, **keys})


def test_a_child_lays_its_fields_over_the_bases(tmp_path, monkeypatch):
    directory = _project(
        tmp_path, monkeypatch, fields=FIELDS, field_choices=CHOICES
    ).parent

    def child(**keys):
        text = yaml.safe_dump({"extends": "drawer.yaml", **keys})
        (directory / "child.yaml").write_text(text)
        return load_experiment("child")

    run = child(
        fields={"object": "mug", "light": "dim"}, field_choices={"cause": ["drop"]}
    )
    assert run.fields == {"object": "mug", "distance_cm": 5, "light": "dim"}
    assert run.field_choices == {"cause": ["drop"], "tries": [1, 2]}
    for keys in ({}, {"fields": None, "field_choices": None}):
        run = child(**keys)
        assert run.fields == FIELDS and run.field_choices == CHOICES
    run = child(fields={"object": None}, field_choices={"tries": None})
    assert run.fields == {"distance_cm": 5} and list(run.field_choices) == ["cause"]
    run = child(without=["fields", "field_choices.cause"])
    assert run.fields == {} and list(run.field_choices) == ["tries"]


# -- into the record of an episode ------------------------------------------------------


def _with(cfg, fields=None, choices=None):
    """`cfg` as loaded with an experiment that has these."""
    given = {"fields": fields, "field_choices": choices}
    cfg.experiment = {
        "name": "drawer",
        "nodes": {},
        "dataset": {},
        **{key: value for key, value in given.items() if value},
    }
    return cfg


def test_the_later_fields_win():
    merged = episodes.merge_fields(FIELDS, None, {"object": "mug", "distance_cm": None})
    assert merged == {"object": "mug"} and FIELDS["object"] == "cup"
    assert episodes.merge_fields(None, {}) == {}
    with pytest.raises(ValueError, match="fields: expected names and values"):
        episodes.merge_fields(FIELDS, "cause=slip")
    with pytest.raises(ValueError, match="at most 2048 bytes"):
        episodes.merge_fields({"a": "x" * 1500}, {"b": "x" * 1500})


def test_the_session_node_lays_the_save_over_the_experiment(tmp_path, monkeypatch):
    cause = {"ended": "estop", "node": "follower", "reason": "pressed"}

    def line(**request) -> bytes:
        return json.dumps(request).encode() + b"\n"

    sent, reports, _, _, _ = run_session_node(
        tmp_path,
        monkeypatch,
        [
            b"save failure cause=slip object=mug\n",
            b"save\n",
            b"save object= distance_cm=\n",
            line(id=4, command="save", fields={"b": "x" * 2020}),
            line(id=5, command="discard", aborted=cause, fields={"object": "mug"}),
            line(id=6, command="discard", aborted=cause),
            line(id=7, command="discard"),
            b"quit\n",
        ],
        cfg=_with(load_config("examples/mock/config.yaml"), FIELDS),
    )
    saved, plain, without, run, untouched, repeated, _ = sent
    assert saved["fields"] == {"object": "mug", "distance_cm": 5, "cause": "slip"}
    assert plain["fields"] == FIELDS and "fields" not in without
    assert run["aborted"] == untouched["aborted"] == cause
    assert run["fields"] == {"object": "mug", "distance_cm": 5}
    assert untouched["fields"] == FIELDS
    assert "fields" not in repeated and "aborted" not in repeated  # not a run
    (refused,) = reports  # and the episode is there to save again
    assert refused["id"] == 4 and "at most 2048 bytes" in refused["error"]


def test_a_session_refuses_too_many_fields_before_the_robot_moves(tmp_path):
    session = make_fake_session(
        tmp_path, _with(load_config("examples/mock/config.yaml"), {"a": "x" * 1500})
    )
    with pytest.raises(ValueError, match="at most 2048 bytes"):
        session.record("pick", 0, fields={"b": "x" * 1500})
    with pytest.raises(ValueError, match="at most 2048 bytes"):
        session.save(fields={"b": "x" * 1500})
    session.client.send.assert_not_called()


def test_the_in_process_session_saves_the_fields_of_the_experiment(tmp_path):
    limit = {"min": 0, "max": 4095, "max_speed": 3000, "max_jump": 400}
    with InProcessSession.from_components(
        robot="my-mock",
        bus=MockBus(dimension=1),
        joint_names=["j1"],
        unit="count",
        limits=[{"name": "j1", **limit}],
        controller=lambda obs: [2048],
        output=tmp_path / "data",
    ) as session:
        _with(session.cfg, FIELDS)
        for given in (None, {"object": None, "cause": "slip"}):
            session.start_episode("pick")
            session.run(0.3)
            session.stop_episode()
            session.save_episode("failure", fields=given)
    records = episodes.read(tmp_path / "data")
    assert [records[k]["fields"] for k in (0, 1)] == [
        FIELDS,
        {"distance_cm": 5, "cause": "slip"},
    ]


# -- the question before a save -----------------------------------------------------------


def _question(notice: Notice) -> bool:
    return isinstance(notice, FieldQuestion)


def test_the_answer_is_the_save_with_the_field():
    question = FieldQuestion("save failure", "cause of it", ("red cup's rim", 2, True))
    for value in question.values:
        label, fields = episodes.parse_save(question.answer(value).partition(" ")[2])
        assert label == "failure"
        assert fields == {"cause of it": episodes.field_text(value)}
    assert episodes.parse_save(question.answer(None).partition(" ")[2])[1] == {
        "cause of it": None
    }


CONFIRM = RecordingPlan("task", 30, 9, confirm=True)
PLANS = [None, RecordingPlan("task", 30, 9), CONFIRM]


@pytest.fixture(params=PLANS, ids=["run", "plan", "confirm"])
def asking(request, tmp_path, monkeypatch):
    """A backend whose experiment has `field_choices`, and the saves it asks for."""
    session = FakeSession(tmp_path)
    _with(session.cfg, None, CHOICES)
    save = Mock(wraps=session.save)
    monkeypatch.setattr(session, "save", save)
    backend = SessionBackend(lambda: session, recording=request.param)
    notices = Notices()
    backend.start(notices)
    notices.wait(ready)
    yield session, backend, notices, save
    backend.shutdown()


def _asks(notices: Notices, backend: SessionBackend, command: str) -> FieldQuestion:
    since = len(notices.items)
    backend.submit(command)
    question = notices.wait(_question, since=since)
    assert isinstance(question, FieldQuestion)
    return question


def _stopped(notices: Notices, since: int = 0) -> Snapshot:
    shown = notices.wait(
        lambda n: (
            isinstance(n, Snapshot)
            and n.state == "stopped"
            and any(o.command == "save" and o.enabled for o in n.operations)
        ),
        since=since,
    )
    assert isinstance(shown, Snapshot)
    return shown


def test_finish_stops_and_asks_before_it_saves(asking):
    session, backend, notices, save = asking
    _recording(notices, backend, "start task")
    first = _asks(notices, backend, "finish failure")
    assert (first.command, first.name) == ("save failure", "cause")
    assert first.values == ("slip", "red cup's rim")
    assert session.stopped == 1  # the robot does not go on while the dialog is open
    assert _stopped(notices).phase.startswith("stopped: save or discard")
    second = _asks(notices, backend, first.answer("red cup's rim"))
    assert (second.name, second.values) == ("tries", (1, 2))
    save.assert_not_called()
    _ended(notices, backend, second.answer(2))
    # the value as the experiment has it, not the text it was sent as
    save.assert_called_once_with(
        label="failure", fields={"cause": "red cup's rim", "tries": 2}
    )
    assert (session.stopped, session.discarded) == (1, 0)


def test_a_question_left_open_keeps_the_episode(asking):
    session, backend, notices, save = asking
    _recording(notices, backend, "start task")
    _asks(notices, backend, "finish success")
    since = len(notices.items)
    assert _stopped(notices, since).state == "stopped"
    # cancelled: another verdict, which asks again; no value is an answer, too
    question = _asks(notices, backend, "save failure")
    question = _asks(notices, backend, question.answer(None))
    _ended(notices, backend, question.answer(None))
    save.assert_called_once_with(label="failure", fields={"cause": None, "tries": None})
    # or it is discarded
    _recording(notices, backend, "start task")
    _asks(notices, backend, "finish")
    _ended(notices, backend, "discard")
    assert save.call_count == session.discarded == 1


def test_only_what_the_save_does_not_give_is_asked_for(asking):
    _, backend, notices, save = asking
    _recording(notices, backend, "start task")
    since = len(notices.items)
    _ended(notices, backend, "finish failure cause=other tries=1")
    assert not any(map(_question, notices.items[since:]))
    # a value of its own is text, as any typed one
    save.assert_called_once_with(label="failure", fields={"cause": "other", "tries": 1})


def test_a_save_that_cannot_be_read_is_refused_before_the_question(asking):
    _, backend, notices, save = asking
    _recording(notices, backend, "start task")
    _asks(notices, backend, "finish")
    since = len(notices.items)
    backend.submit("save succes")
    notices.wait(
        lambda n: isinstance(n, LogEvent) and "label must be" in n.text, since=since
    )
    _stopped(notices, since)
    assert not any(map(_question, notices.items[since:]))
    save.assert_not_called()


def test_estop_goes_out_while_the_question_is_open(asking):
    session, backend, notices, save = asking
    _recording(notices, backend, "start task")
    question = _asks(notices, backend, "finish failure cause=slip")
    backend.emergency()
    notices.wait(lambda n: isinstance(n, Snapshot) and n.state == "estop")
    assert session.client.sent == ["estop"] and session.discarded == 0
    backend.submit(question.answer(1))  # the episode can be saved all the same
    notices.wait(lambda n: isinstance(n, LogEvent) and "labelled failure" in n.text)
    save.assert_called_once_with(label="failure", fields={"cause": "slip", "tries": 1})


@pytest.mark.parametrize(
    ("plan", "choices", "said"),
    [
        (RecordingPlan("task", 0.01), CHOICES, True),
        (RecordingPlan("task", 0.01), None, False),
        (RecordingPlan("task", 0.01, confirm=True), CHOICES, False),
        (RecordingPlan("task", 0.01, save=False), CHOICES, False),
        (None, CHOICES, False),
    ],
)
def test_a_run_that_does_not_ask_says_so(tmp_path, plan, choices, said, capsys):
    session = FakeSession(tmp_path)
    _with(session.cfg, None, choices)
    backend = SessionBackend(lambda: session, recording=plan)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        logs = [n for n in notices.items if isinstance(n, LogEvent)]
        assert any("cause, tries" in n.text and n.level == "warn" for n in logs) == said
        if said:  # its time is up: saved without a question
            _ended(notices, backend, "start")
            assert session.saved == 1 and not any(map(_question, notices.items))
    finally:
        backend.shutdown()
    if plan is not None:
        session = FakeSession(tmp_path)
        _with(session.cfg, None, choices)
        session.screen = None
        session.record = Mock(side_effect=[EpisodeResult("task", True, 1, 0)])
        session.wait_saves = Mock(return_value=[])
        record(session, "task", 0, confirm=plan.confirm, saves=plan.save)
        assert ("cause, tries" in capsys.readouterr().out) == said


def test_the_plain_prompt_names_the_choices(tmp_path, monkeypatch, capsys):
    session = FakeSession(tmp_path)
    _with(session.cfg, None, CHOICES)
    session.screen = None
    save = Mock(return_value=EpisodeResult("task", True, 10, 0))
    monkeypatch.setattr(session, "save", save)
    monkeypatch.setattr(session, "wait_saves", Mock(return_value=[]))
    typed = iter(["save failure cause=slip tries=2"])
    monkeypatch.setattr("builtins.input", lambda _: next(typed))
    record(session, "task", 0, confirm=True)
    out = capsys.readouterr().out
    assert "  cause: slip, red cup's rim\n  tries: 1, 2\n" in out
    assert save.call_args.kwargs["fields"] == {"cause": "slip", "tries": 2}


def test_the_plain_prompt_asks_again_when_the_fields_are_too_long(
    tmp_path, monkeypatch, capsys
):
    session = FakeSession(tmp_path)
    _with(session.cfg, {"a": "x" * 1500})
    session.screen = None
    save = Mock(return_value=EpisodeResult("task", True, 10, 0))
    monkeypatch.setattr(session, "save", save)
    monkeypatch.setattr(session, "wait_saves", Mock(return_value=[]))
    typed = iter([f"save b={'x' * 1500}", "save b=x"])
    monkeypatch.setattr("builtins.input", lambda _: next(typed))
    record(session, "task", 0, confirm=True)
    assert "at most 2048 bytes" in capsys.readouterr().out
    assert save.call_args.kwargs["fields"] == {"b": "x"} and session.discarded == 0


# -- the dialog ---------------------------------------------------------------------------


QUESTION = FieldQuestion("save failure", "cause", ("slip", "red cup's rim", 3))


def _dialog(app: OperatorApp) -> FieldDialog:
    assert isinstance(app.screen, FieldDialog), app.screen
    return app.screen


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("keys", "value"),
    [
        (["down", "enter"], None),
        (["down", "down", "enter"], "slip"),
        (["end", "up", "enter"], "red cup's rim"),
        (["end", "enter"], 3),
        (["enter"], ...),  # Cancel comes first: a key held down saves nothing
        (["escape"], ...),
    ],
)
async def test_the_dialog_sends_the_save_with_the_answer(keys, value):
    backend = FakeBackend()
    _operations_of_a_session(backend, state="stopped")
    app = OperatorApp(backend, keys=parse_keys({"success": ["y", "f13"]}, "s"))
    async with app.run_test(size=(80, 24)) as pilot:
        backend.publish(QUESTION)
        await pilot.pause()
        assert "save failure" in _dialog(app).prompt and "cause" in _dialog(app).prompt
        await pilot.press("y", "n", "s", "f13", "space")  # the keys are the dialog's
        assert not backend.commands and _dialog(app)
        await pilot.press(*keys)
        await pilot.pause()
        assert len(app.screen_stack) == 1
        assert backend.commands == ([] if value is ... else [QUESTION.answer(value)])


@pytest.mark.asyncio
async def test_emergency_stop_and_ctrl_c_work_in_the_dialog():
    backend = FakeBackend()
    _operations_of_a_session(backend, state="stopped")
    app = OperatorApp(backend)
    async with app.run_test(size=(80, 24)) as pilot:
        backend.publish(QUESTION)
        await pilot.pause()
        await pilot.press("e", "ctrl+g", "f12")
        assert backend.stops == 3
        # it can still be answered: the episode is not lost with the ESTOP
        assert _dialog(app) and not backend.commands
        await pilot.press("ctrl+c")
        assert backend.stops == 4 and backend.choices == ["hold"]
        assert not backend.commands


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["stopped", "estop", "hold"])
async def test_the_question_waits_for_another_dialog(state):
    backend = FakeBackend()
    _operations_of_a_session(backend, state="stopped")
    app = OperatorApp(backend)
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.press("q")
        backend.publish(QUESTION)
        await pilot.pause()
        assert not isinstance(app.screen, FieldDialog) and len(app.screen_stack) == 2
        await pilot.press("escape")
        backend.publish(replace(backend.snapshot, state=state))
        await pilot.pause()
        if state == "hold":  # that dialog discarded the episode
            assert len(app.screen_stack) == 1
            backend.publish(backend.snapshot)  # the next one
            await pilot.pause()
            assert len(app.screen_stack) == 1
            return
        assert _dialog(app)
        await pilot.press("escape")
        backend.publish(backend.snapshot)
        await pilot.pause()
        assert len(app.screen_stack) == 1  # asked once


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("first", "keys", "commands"),
    [
        ("question", ["end", "enter"], [QUESTION.answer(3)]),  # a save key hit twice
        ("question", ["escape"], []),
        ("d", ["down", "enter"], ["discard"]),
    ],
)
async def test_a_question_that_waited_is_over_with_the_decision(first, keys, commands):
    backend = FakeBackend()
    _operations_of_a_session(backend, state="stopped")
    app = OperatorApp(backend)
    async with app.run_test(size=(80, 24)) as pilot:
        if first == "d":
            await pilot.press("d")
        else:
            backend.publish(QUESTION)
        backend.publish(QUESTION)
        await pilot.pause()
        assert len(app.screen_stack) == 2
        await pilot.press(*keys)
        assert backend.commands == commands
        backend.publish(backend.snapshot)  # still stopped: the command is carried out
        await pilot.pause()
        assert len(app.screen_stack) == 1


async def _until(done: Callable[[], object], timeout: float = 5) -> None:
    deadline = time.monotonic() + timeout
    while not done():
        assert time.monotonic() < deadline
        await asyncio.sleep(0.02)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("press", "label", "plan"),
    [
        ("y", "success", CONFIRM),
        ("y", "success", None),
        ("n", "failure", CONFIRM),
        ("s", None, None),
        ("enter", None, CONFIRM),  # the focused Save button
        ("f13", "success", CONFIRM),
        ("typed", "failure", CONFIRM),
        *(("f14", "failure", plan) for plan in PLANS),  # stop and save
    ],
)
async def test_every_way_to_save_opens_the_dialog(tmp_path, press, label, plan):
    session = FakeSession(tmp_path)
    _with(session.cfg, None, {"cause": ["slip"], "tries": [1, 2]})
    session.save = Mock(wraps=session.save)
    backend = SessionBackend(lambda: session, recording=plan)
    keys = parse_keys({"success": ["y", "f13"], "finish_failure": "f14"}, "s")
    app = OperatorApp(backend, keys=keys)
    async with app.run_test(size=(80, 24)) as pilot:
        await _until(lambda: ready(app.snapshot))
        backend.submit("start task")
        await _until(lambda: app.snapshot.state == "recording")
        if press == "f14":
            await pilot.press("f14")
        else:
            backend.submit("stop")
            await _until(
                lambda: (
                    app.snapshot.state == "stopped"
                    and any(
                        o.command == "save" and o.enabled
                        for o in app.snapshot.operations
                    )
                )
            )
            typed = ("ctrl+l", *"save", "space", *"failure", "enter")
            await pilot.press(*(typed if press == "typed" else (press,)))
        await _until(lambda: isinstance(app.screen, FieldDialog))
        session.save.assert_not_called()
        first = _dialog(app)
        await pilot.press("end", "enter")
        await _until(
            lambda: app.screen is not first and isinstance(app.screen, FieldDialog)
        )
        assert "cause=slip: which tries?" in _dialog(app).prompt
        session.save.assert_not_called()
        await pilot.press("end", "enter")
        await _until(lambda: session.save.called)
        fields = {"cause": "slip", "tries": 2}
        session.save.assert_called_once_with(label=label, fields=fields)
        await _until(lambda: len(app.screen_stack) == 1)


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_a_mock_experiment_records_its_fields_and_the_answer(tmp_path: Path):
    project = mock_project(tmp_path / ".roboloom")
    cfg = load_config(
        project / "config.yaml",
        experiment={"fields": FIELDS, "field_choices": {"tries": [1, 2]}},
    )
    backend = SessionBackend(
        lambda: Session.launch(cfg, screen=False, operator=None),
        mode="record",
        recording=RecordingPlan("pick", 30, 2),
    )
    app = OperatorApp(backend, keys=parse_keys({"finish_failure": "f14"}, "s"))

    async def record(k: int) -> None:
        await _until(lambda: ready(app.snapshot), 40)
        assert app.snapshot.episode.startswith(f"episode {k}/2")
        await pilot.press("space")
        await _until(lambda: app.snapshot.state == "recording", 40)
        await asyncio.sleep(0.5)

    async with app.run_test(size=(80, 24)) as pilot:
        await record(1)
        await pilot.press("f14")
        await _until(lambda: isinstance(app.screen, FieldDialog), 40)
        await pilot.press("end", "enter")
        await record(2)
        await pilot.press("e")
        await _until(lambda: episodes.read_aborted(cfg.output), 40)
        await pilot.press("ctrl+c")
        await _until(lambda: not (backend.session and backend.session.alive), 40)
    (entry,) = episodes.read(cfg.output).values()
    assert entry["label"] == "failure" and entry["fields"] == {**FIELDS, "tries": 2}
    (run,) = episodes.read_aborted(cfg.output)
    assert run["ended"] == "estop" and run["fields"] == FIELDS


@pytest.mark.e2e
def test_a_dollar_sign_reaches_the_policy_and_the_record(tmp_path, monkeypatch):
    fields, kwargs = {"price": "$5"}, {"text": '${HOME} \\$5 \\u0024 "$"'}
    _project(tmp_path, monkeypatch, fields=fields)
    (tmp_path / ".roboloom" / "rakuda2" / "told.py").write_text(
        "from policies import creep\n\n\ndef load(text):\n    return creep()\n"
    )
    with Session.launch(
        experiment="drawer", mock=True, policy="told:load", policy_kwargs=kwargs
    ) as s:
        s.wait_ready(30)
        policy = s.status()["policy"]["fields"]["policy"]
        s.record("creep", 0.5)
        (result,) = s.wait_saves()
    assert result.saved and policy["kwargs"] == kwargs
    (entry,) = episodes.read(tmp_path / "data" / "drawer").values()
    assert entry["fields"] == fields
    assert entry["controllers"]["policy"]["policy"]["kwargs"] == kwargs
