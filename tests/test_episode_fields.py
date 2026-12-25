"""Named values of an episode (`fields`): given when it is saved or afterwards, from
Python, the typed `save` and `roboloom label`, and kept in `meta/roboloom_episodes.jsonl`."""

from __future__ import annotations

import json
import math
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pytest
from conftest import make_fake_session, run_session_node
from test_background_save import S, _node, _save, _writer
from test_episode_records import _stopped
from test_experiments import _project
from test_operator_backends import FakeSession, Notices, ready
from test_video_codec import _cfg

from roboloom.api import InProcessSession
from roboloom.cli import _plain_loop, main
from roboloom.config import load_config, load_experiment
from roboloom.drivers.mock import MockBus
from roboloom.recording import EpisodeRecorder, episodes, spool
from roboloom.runtime.node import parse_command
from roboloom.runtime.session import EpisodeResult
from roboloom.ui.backend import RecordingPlan, SessionBackend
from roboloom.ui.models import LogEvent
from roboloom.ui.record import describe, record
from roboloom.ui.render import describe_report

FIELDS = {"object": "cup", "cause": "slip", "distance_cm": 5, "wet": False}


def _lines(root: Path) -> list[dict]:
    return [json.loads(x) for x in (root / episodes.EPISODES).read_text().splitlines()]


def _dataset(root: Path, count: int = 1) -> Path:
    (root / "meta").mkdir(parents=True)
    (root / "meta" / "info.json").write_text(json.dumps({"total_episodes": count}))
    return root


# -- what a field may be --------------------------------------------------------------


def test_fields_are_names_with_text_numbers_or_truth_values():
    given = {**FIELDS, "ratio": 0.5, "huge": 10**400, "空": "値", "none": None}
    checked = episodes.check_fields(given)
    assert checked == {k: v for k, v in given.items() if v is not None}
    assert checked is not given and episodes.check_fields(None) == {}
    assert [episodes.field_text(v) for v in ("a b", 5, 0.5, True)] == [
        "a b",
        "5",
        "0.5",
        "true",
    ]


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"": "x"}, "field name ''"),
        ({" cause": "x"}, "field name ' cause'"),
        ({"a=b": "x"}, "field name 'a=b'"),
        ({"a\nb": "x"}, r"field name 'a\\nb'"),
        ({"n" * 65: "x"}, "at most 64 characters"),
        ({3: "x"}, "field name 3"),
        ({"a": math.nan}, "field a: .* not nan"),
        ({"a": math.inf}, "field a: .* not inf"),
        ({"a": ["x"]}, r"field a: .* not \['x'\]"),
        ({"a": {}}, "field a: .* not {}"),
        ({"a": "x" * 2048}, "at most 2048 bytes"),
        ({"a": "あ" * 400}, "at most 2048 bytes"),  # as it is sent, 6 bytes each
        ("cause=slip", "fields: expected names and values"),
    ],
)
def test_other_fields_are_refused(fields, message):
    with pytest.raises(ValueError, match=message):
        episodes.check_fields(fields)


def test_values_are_laid_over_the_fields_as_far_as_they_fit():
    fields, left_out = episodes.lay_over({}, [])
    assert (fields, left_out) == ({}, [])
    # {"a": "xx..."} takes 9 bytes more than the text, {"b": 1} has 8
    full = {"a": "x" * (2048 - 9 - 8), "b": 1}
    assert episodes.check_fields(full) == full  # exactly 2048
    assert episodes.lay_over({}, full.items()) == (full, [])
    added = [("b", 12), ("c", 1), ("b", None), ("c", 2), ("a", "short"), ("b", 12)]
    fields, left_out = episodes.lay_over(full, added)
    assert fields == {"a": "short", "b": 12, "c": 2} and left_out == ["b", "c"]
    assert episodes.lay_over(full, [("a", None), ("new", None)]) == (
        {"a": None, "b": 1, "new": None},
        [],
    )
    wide = [("a", "あ" * 300), ("b", "あ" * 100)]  # as it is stored, 6 bytes each
    assert episodes.lay_over({}, wide) == (dict(wide[:1]), ["b"])


# -- the record -----------------------------------------------------------------------


def test_a_directly_saved_episode_keeps_its_fields(tmp_path):
    cfg = _cfg(tmp_path)
    recorder = EpisodeRecorder(cfg, **cfg.recorder)
    _stopped(recorder, S)
    with pytest.raises(ValueError, match="field a: "):
        recorder.save("failure", None, None, {"a": math.nan})
    assert recorder.stopped and recorder.episodes == 0  # still there to save
    recorder.save("failure", "late", None, FIELDS)
    _stopped(recorder, 11 * S)
    recorder.save("success")
    recorder.close()
    first, second = _lines(Path(cfg.output))
    assert first["fields"] == FIELDS and first["label"] == "failure"
    assert "fields" not in second  # as before the fields existed


def test_a_queued_episode_keeps_its_fields_also_over_a_restart(tmp_path):
    writer = _writer(tmp_path)
    _stopped(writer, S, "now")
    with pytest.raises(ValueError, match="field a: "):
        writer.enqueue("failure", None, None, {"a": math.nan})
    assert writer.stopped
    (report,) = _save(writer, writer.enqueue("failure", None, None, FIELDS))
    assert report["fields"] == FIELDS

    writer = _writer(tmp_path)
    for task, fields in (("left", {"cause": "drop"}), ("old", None)):
        _stopped(writer, 2 * S, task)
        writer.enqueue(None, None, None, fields)
    writer.close()  # the process ends with both in the spool
    left, old = spool.ready(Path(writer.cfg.output))
    assert spool.metadata(left)["fields"] == {"cause": "drop"}
    assert "fields" not in spool.metadata(old)  # what an earlier version leaves
    reports = _save(_writer(tmp_path), left, old)
    assert [r.get("fields") for r in reports] == [{"cause": "drop"}, None]
    assert [(e["task"], e.get("fields")) for e in _lines(Path(writer.cfg.output))] == [
        ("now", FIELDS),
        ("left", {"cause": "drop"}),
        ("old", None),
    ]


def test_annotations_hold_the_complete_verdict_note_and_fields(tmp_path):
    root = _dataset(tmp_path, 2)
    episodes.saved(root, 0, "pick", 9, {}, "failure", "late", None, {"object": "cup"})
    episodes.saved(root, 1, "pick", 9, {})

    # one field more: the line says all of it, so a reader may take the last line only
    record = episodes.label(root, 0, fields={"cause": "slip"})
    line = _lines(root)[-1]
    assert set(line) == {"episode", "label", "labelled", "note", "fields"}
    assert (line["label"], line["note"]) == ("failure", "late")
    assert line["fields"] == {"object": "cup", "cause": "slip"} == record["fields"]
    assert record["task"] == "pick" and record["saved"]

    episodes.label(root, 0, "success")  # a changed verdict keeps the rest
    line = _lines(root)[-1]
    assert line["label"] == "success" and line["note"] == "late"
    assert line["fields"] == {"object": "cup", "cause": "slip"}

    episodes.label(root, 0, fields={"cause": None, "object": "mug"})
    assert _lines(root)[-1]["fields"] == {"object": "mug"}
    assert episodes.label(root, 0, fields={"object": None})["fields"] == {}
    assert _lines(root)[-1]["fields"] == {}

    # an episode without a verdict, note or fields
    episodes.label(root, 1, fields={"object": "cup"})
    line = _lines(root)[-1]
    assert line["label"] is None and line["labelled"] and "note" not in line
    episodes.label(root, 1, note="seen again")
    assert _lines(root)[-1]["label"] is None

    before = _lines(root)
    with pytest.raises(ValueError, match="give a verdict .*, a note or fields"):
        episodes.label(root, 1)
    with pytest.raises(ValueError, match="field a: "):
        episodes.label(root, 1, "success", fields={"a": math.inf})
    assert _lines(root) == before


def test_records_without_fields_read_and_label_as_before(tmp_path):
    root = _dataset(tmp_path)
    episodes.saved(root, 0, "pick", 9, {}, "failure")
    episodes.label(root, 0, "success", "seen again")
    assert "fields" not in _lines(root)[0]
    assert set(_lines(root)[1]) == {"episode", "label", "labelled", "note"}
    assert "fields" not in episodes.read(root)[0]


def test_the_in_process_session_saves_fields(tmp_path):
    limit = {"min": 0, "max": 4095, "max_speed": 3000, "max_jump": 400}
    with InProcessSession.from_components(
        robot="my-mock",
        bus=MockBus(dimension=1),
        joint_names=["j1"],
        unit="count",
        limits=[{"name": "j1", **limit}],
        controller=lambda obs: [2048],
        output=str(tmp_path / "data"),
    ) as session:
        session.start_episode("handover")
        session.run(0.2)
        session.stop_episode()
        session.save_episode("failure", fields=FIELDS)
    (line,) = _lines(tmp_path / "data")
    assert line["fields"] == FIELDS and line["label"] == "failure"


# -- the command ----------------------------------------------------------------------


def test_the_typed_save_takes_a_verdict_and_fields():
    assert episodes.parse_save("") == (None, {})
    assert episodes.parse_save("success") == ("success", {})
    assert episodes.parse_save('failure cause=slip object="red cup" n=3 gone=') == (
        "failure",
        {"cause": "slip", "object": "red cup", "n": "3", "gone": None},
    )
    assert parse_command("save cause=slip failure") == {
        "command": "save",
        "task": "",
        "label": "failure",
        "fields": {"cause": "slip"},
    }
    for text, message in (
        ("succes", "label must be success or failure, not 'succes'"),
        ("failure too late", "not 'failure too late'"),
        ('failure cause="slip', "No closing quotation"),
        ("failure =slip", "field name ''"),
    ):
        with pytest.raises(ValueError, match=message):
            episodes.parse_save(text)
        refused = parse_command(f"save {text}")  # it must not end the session node
        assert message in refused["error"] and refused["command"] == "save"
        assert "label" not in refused and "fields" not in refused


def test_a_sent_save_passes_a_mapping_only():
    sent = {"id": 4, "command": "save", "fields": FIELDS}
    assert parse_command(json.dumps(sent)) == {**sent, "task": ""}
    for other in ("cause=slip", ["cause"], None, {}):
        request = parse_command(json.dumps({**sent, "fields": other}))
        assert "fields" not in request


def test_the_session_node_refuses_fields_it_cannot_store(tmp_path, monkeypatch):
    sent, reports, _, _, _ = run_session_node(
        tmp_path,
        monkeypatch,
        [
            b'save failure cause="slip\n',
            b'{"id": 5, "command": "save", "fields": {"a": NaN}}\n',
            b"save failure cause=slip object=\n",
            b'{"id": 6, "command": "save", "fields": {"a": null}}\n',
            b'{"id": 7, "command": "save", "fields": {"a": 1%s}}\n' % (b"0" * 400),
            b"quit\n",
        ],
    )
    assert "No closing quotation" in reports[0]["error"]
    assert reports[1]["id"] == 5 and "field a: " in reports[1]["error"]
    first, second, huge, last = sent
    assert first["label"] == "failure" and first["fields"] == {"cause": "slip"}
    assert "fields" not in second and last["command"] == "quit"
    assert huge["fields"] == {"a": 10**400}  # nor ends the node


@pytest.mark.parametrize("background", [True, False])
def test_the_recorder_node_reports_and_stores_fields(tmp_path, monkeypatch, background):
    cfg = _cfg(tmp_path)
    cfg.recorder["background_save"] = background

    def run(command, receive):
        for ident, fields in ((1, FIELDS), (2, None)):
            command("start", task="pick", id=ident)
            assert receive("report", command="start", id=ident)["ok"]
            command("stop")
            assert receive("report", command="stop")["ok"]
            given = {"fields": fields} if fields else {}
            command("save", id=ident, label="failure", **given)
            assert receive("report", command="save", id=ident).get("fields") == fields
            if background:
                report = receive("report", command="saved", save_id=ident)
                assert report.get("fields") == fields

    _node(monkeypatch, cfg, run)
    assert [e.get("fields") for e in _lines(Path(cfg.output))] == [FIELDS, None]


# -- from Python ----------------------------------------------------------------------


def _session(tmp_path, monkeypatch, **report):
    """A session whose recorder answers at once; returns it and the commands sent."""
    session = make_fake_session(tmp_path)
    sent: list[dict] = []

    def send(line, attempts=30):
        sent.append(json.loads(line))
        extra = report if sent[-1]["command"] == "save" else {"metrics": {"rows": 7}}
        fields = {k: v for k, v in sent[-1].get("fields", {}).items() if v is not None}
        answer = {"id": sent[-1]["id"], "command": sent[-1]["command"], **extra}
        session._reports.append(answer | ({"fields": fields} if fields else {}))

    session.client.send = send
    monkeypatch.setattr(session, "wait_ready", Mock())
    monkeypatch.setattr(session, "_check_running", Mock(return_value={}))
    return session, sent


@pytest.mark.parametrize("report", [{"queued": True}, {"episodes": 1}])
def test_the_session_sends_fields_and_returns_them(tmp_path, monkeypatch, report):
    session, sent = _session(tmp_path, monkeypatch, **report)
    result = session.save(label="failure", fields={**FIELDS, "gone": None})
    assert sent[-1]["fields"] == {**FIELDS, "gone": None}  # None removes a field
    assert result.fields == FIELDS and result.pending == ("queued" in report)
    assert session.save().fields == {} and "fields" not in sent[-1]
    count = len(sent)
    with pytest.raises(ValueError, match="field a: "):
        session.save(fields={"a": [1]})
    assert len(sent) == count  # refused before anything is sent


def test_record_takes_fields_or_a_function_of_the_stopped_episode(
    tmp_path, monkeypatch
):
    session, sent = _session(tmp_path, monkeypatch, episodes=1)
    assert session.record("pick", 0, fields=FIELDS).fields == FIELDS
    assert session.record("pick", 0, fields=lambda ep: {"rows": ep.frames}).fields == {
        "rows": 7
    }
    session.record("pick", 0, fields=lambda ep: None)
    assert "fields" not in sent[-1]

    count = len(sent)
    with pytest.raises(ValueError, match="field a: "):
        session.record("pick", 0, fields={"a": math.nan})
    assert len(sent) == count  # refused before the robot moves
    with pytest.raises(ValueError, match="field a: "):
        session.record("pick", 0, fields=lambda ep: {"a": math.nan})
    assert [m["command"] for m in sent[count:]] == ["start", "stop", "discard"]


@pytest.mark.parametrize("report", [{"queued": True}, {"episodes": 1}])
def test_a_joint_value_read_from_python_can_be_a_field(tmp_path, monkeypatch, report):
    """`Session.latest` gives numpy's scalars; an error here would lose the episode."""
    session, sent = _session(tmp_path, monkeypatch, **report)
    read = {"grip": np.float32(2048), "n": np.int64(3), "held": np.bool_(True)}
    result = session.record("pick", 0, fields=lambda ep: {**read, "gone": None})
    assert result.fields == {"grip": 2048.0, "n": 3, "held": True}
    json.dumps(sent[-1])  # what `send` writes into the FIFO
    assert sent[-1]["fields"] == {**result.fields, "gone": None}
    session.discard(aborted={"ended": "estop"}, fields=read)
    assert json.loads(json.dumps(sent[-1]))["fields"] == result.fields
    with pytest.raises(ValueError, match="field a: expected text"):
        episodes.check_fields({"a": np.zeros(1)})


# -- on the screens -------------------------------------------------------------------


def test_results_and_reports_show_the_fields():
    fields = {"object": "red cup", "distance_cm": 5}
    result = EpisodeResult("pick", True, 9, 3, label="failure", fields=fields)
    shown = "labelled failure, object=red cup, distance_cm=5"
    assert describe(result) == f"saved dataset episode 3: 'pick', 9 frames, {shown}"
    report = {"command": "saved", "index": 3, "task": "pick", "saved_frames": 9}
    line = describe_report({**report, "fields": fields}).plain
    assert line.endswith("  object=red cup, distance_cm=5")


def test_the_operator_screen_saves_typed_fields(tmp_path, monkeypatch):
    session = FakeSession(tmp_path)
    save = Mock(return_value=EpisodeResult("task", True, 10, 0))
    monkeypatch.setattr(session, "save", save)
    plan = RecordingPlan("task", 0.01, confirm=True)
    backend = SessionBackend(lambda: session, mode="record", recording=plan)
    notices = Notices()
    backend.start(notices)
    try:
        notices.wait(ready)
        backend.submit("start")
        notices.wait_phase("stopped: save or discard (episode 1/1)", "save")
        backend.submit('save failure cause="slip')
        notices.wait_phase("save failed; retry or discard", "save", "discard")
        notices.wait(lambda n: isinstance(n, LogEvent) and "No closing" in n.text)
        save.assert_not_called()
        backend.submit('save failure cause="Slipped off"')
        notices.wait_phase("complete")
        save.assert_called_once_with(label="failure", fields={"cause": "Slipped off"})
    finally:
        backend.shutdown()


def test_the_plain_prompt_saves_typed_fields(tmp_path, monkeypatch, capsys):
    session = FakeSession(tmp_path)
    session.screen = None
    save = Mock(return_value=EpisodeResult("task", True, 10, 0))
    monkeypatch.setattr(session, "save", save)
    monkeypatch.setattr(session, "wait_saves", Mock(return_value=[]))
    answers = iter(["save late", "SAVE Failure cause=Slip", "s object=cup"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    record(session, "task", 0, 2, confirm=True)
    assert [call.kwargs["label"] for call in save.call_args_list] == ["failure", None]
    assert [call.kwargs["fields"] for call in save.call_args_list] == [
        {"cause": "Slip"},
        {"object": "cup"},
    ]
    assert "label must be success or failure, not 'late'" in capsys.readouterr().out


def test_the_plain_line_input_saves_typed_fields(tmp_path, monkeypatch, capsys):
    session, sent = _session(tmp_path, monkeypatch, episodes=1, saved_frames=3)
    lines = iter(["save succes", "save failure cause=slip", "quit"])
    monkeypatch.setattr("builtins.input", lambda _: next(lines))
    _plain_loop(session)
    (request,) = sent
    assert request["label"] == "failure" and request["fields"] == {"cause": "slip"}
    refused = "save failed: label must be success or failure, not 'succes'"
    assert refused in capsys.readouterr().out


# -- roboloom label -------------------------------------------------------------------


def test_the_label_command_sets_and_removes_fields(tmp_path, capsys):
    root = _dataset(tmp_path / "data", 3)
    episodes.saved(root, 2, "pick", 9, {}, "failure", "late")

    def label(*args: str) -> dict:
        main(["label", str(root), "2", *args])
        return _lines(root)[-1]

    line = label("--field", "object=red cup", "--field", "cause=a=b")
    assert line["label"] == "failure" and line["note"] == "late"
    assert line["fields"] == {"object": "red cup", "cause": "a=b"}
    out = capsys.readouterr().out
    assert "failure (late), object=red cup, cause=a=b" in out
    assert "labels: 0 success, 1 failure, 2 not labelled" in out
    line = label("success", "--field", "cause=")
    assert line["label"] == "success" and line["fields"] == {"object": "red cup"}
    # the verdict may also stand after an option, as when it was required
    line = label("--note", "seen again", "failure")
    assert (line["label"], line["note"]) == ("failure", "seen again")

    main(["label", str(root), "0", "--field", "object=cup"])
    assert f"episode 0 of {root}: not labelled, object=cup" in capsys.readouterr().out

    before = _lines(root)
    for args, message in (
        ((), "give a verdict"),
        (("--field", "cause"), "give a field as name=value, not 'cause'"),
        (("--field", "=x"), "field name ''"),
    ):
        with pytest.raises(SystemExit, match=message):
            main(["label", str(root), "2", *args])
    for args in (("ok",), ("--note", "x", "failure", "again")):
        with pytest.raises(SystemExit) as refused:
            main(["label", str(root), "2", *args])
        assert refused.value.code == 2  # argparse says what it did not understand
    assert _lines(root) == before


def test_the_label_command_finds_an_experiments_dataset(tmp_path, monkeypatch):
    file = str(_project(tmp_path, monkeypatch))
    run = load_experiment(file)
    cfg = load_config(run.robot, options=run.options, experiment=run)
    root = _dataset(Path(cfg.output), 3)
    main(["label", "--experiment", file, "2", "failure", "--note", "slipped"])
    main(["label", "--experiment", file, "2", "--field", "cause=slip"])
    line = _lines(root)[-1]
    assert (line["episode"], line["label"], line["note"]) == (2, "failure", "slipped")
    assert line["fields"] == {"cause": "slip"}
