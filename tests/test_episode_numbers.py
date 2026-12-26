"""Which episode of the dataset the screens name, and `roboloom label last`: the number of
an episode in the plan starts at 1 in every run, its index in the dataset goes on."""

from __future__ import annotations

import json
import queue
import sys
import time
from pathlib import Path
from unittest.mock import Mock

import pytest
from conftest import make_fake_session, run_session_node
from test_background_save import _writer
from test_operator_backends import FakeSession, Notices
from test_video_codec import _cfg, _stopped

from roboloom.cli import _with_config, main
from roboloom.core.protocol import Publisher
from roboloom.recording import episodes, journal, manifest, spool
from roboloom.runtime.session import EpisodeResult
from roboloom.ui import record as record_ui
from roboloom.ui.backend import RecordingPlan, SessionBackend
from roboloom.ui.models import Snapshot
from roboloom.ui.record import describe, episode_number, progress, record
from roboloom.ui.render import describe_report

# -- the words -------------------------------------------------------------------------


def test_the_dataset_index_stands_next_to_the_number_in_the_plan():
    assert episode_number(2, 10) == "episode 3/10"
    assert episode_number(2, 10, 42) == "episode 3/10 (dataset episode 42)"
    assert episode_number(0, 1, 0) == "episode 1/1 (dataset episode 0)"
    assert episode_number(2, 2, 44) == "episode 3 (2 planned) (dataset episode 44)"
    line = progress(2, 10, 5.0, 20.0, dataset=42)
    assert line.startswith("episode 3/10 (dataset episode 42)  [")


def test_messages_say_that_the_number_is_the_datasets():
    result = EpisodeResult("pick", True, 9, 42)
    assert describe(result) == "saved dataset episode 42: 'pick', 9 frames"
    report = {"index": 42, "task": "pick", "saved_frames": 9, "episodes": 43}
    queued = describe_report({**report, "command": "saved"}).plain
    assert queued.startswith("saved dataset episode 42 'pick' (9 frames)")
    # a synchronous save reports the number of episodes the dataset holds after it
    direct = describe_report({"command": "save", "saved_frames": 9, "episodes": 43})
    assert direct.plain.startswith("saved 9 frames (dataset episode 42)")
    bare = describe_report({"command": "save", "saved_frames": 9})
    assert bare.plain.startswith("saved 9 frames  tick")


def test_a_quality_warning_names_the_dataset_episode(tmp_path):
    session = make_fake_session(tmp_path)
    notes: list[dict] = []
    session.listen(notes.append)
    session._quality_notes(EpisodeResult("pick", True, 9, 42, warnings=["few rows"]))
    assert notes == [{"note": "dataset episode 42 quality: few rows", "level": "warn"}]


# -- the operator screen ---------------------------------------------------------------


class Recorded(FakeSession):
    """A FakeSession whose recorder reports what the dataset holds."""

    def __init__(self, tmp_path: Path, **fields: int):
        super().__init__(tmp_path)
        self.recorder: dict[str, object] = {"state": "idle", **fields}

    def status(self) -> dict:
        now = time.monotonic_ns()
        item = {"role": "recorder", "fields": dict(self.recorder), "t_ns": now}
        return {**super().status(), "recorder": item}


def test_the_screen_shows_the_index_the_episode_gets(tmp_path):
    session = Recorded(tmp_path, episodes=42, pending_saves=1)
    plan = RecordingPlan("task", 30, 2, confirm=True)
    backend = SessionBackend(lambda: session, mode="record", recording=plan)
    notices = Notices()
    backend.start(notices)
    try:
        first = notices.wait_phase("ready: episode 1/2 (dataset episode 43)", "start")
        assert first.episode == "episode 1/2 (dataset episode 43)"
        backend.submit("start")
        notices.wait(lambda n: isinstance(n, Snapshot) and n.state == "recording")
        # the queued save fails: this episode keeps the number it was started with
        session.recorder.update(pending_saves=0)
        since = len(notices.items)
        running = notices.wait(
            lambda n: isinstance(n, Snapshot) and n.pending_saves == 0, since=since
        )
        assert isinstance(running, Snapshot)
        assert running.episode == "episode 1/2 (dataset episode 43)"
        assert running.phase.startswith("episode 1/2 (dataset episode 43)  [")
        backend.submit("stop")
        shown = "stopped: save or discard (episode 1/2 (dataset episode 43))"
        assert notices.wait_phase(shown, "save").episode == running.episode
        session.recorder.update(episodes=43)
        backend.submit("save success")
        second = notices.wait_phase("ready: episode 2/2 (dataset episode 43)", "start")
        assert second.episode == "episode 2/2 (dataset episode 43)"
        # what else was saved in between counts for the next one
        session.recorder.update(episodes=44)
        notices.wait(
            lambda n: (
                isinstance(n, Snapshot)
                and n.episode == "episode 2/2 (dataset episode 44)"
            )
        )
    finally:
        backend.shutdown()


@pytest.mark.parametrize(
    ("save", "fields"), [(False, {"episodes": 42}), (True, {})], ids=["unsaved", "new"]
)
def test_no_number_without_a_save_or_a_recorder_status(tmp_path, save, fields):
    session = Recorded(tmp_path, **fields)
    plan = RecordingPlan("task", 0.01, 1, save=save)
    backend = SessionBackend(lambda: session, mode="infer", recording=plan)
    notices = Notices()
    backend.start(notices)
    try:
        assert notices.wait_phase("ready: episode 1/1", "start").episode == (
            "episode 1/1"
        )
        backend.submit("start")
        notices.wait_phase("complete")
        shown = [n for n in notices.items if isinstance(n, Snapshot)]
        assert not any("dataset" in n.episode + n.phase for n in shown)
    finally:
        backend.shutdown()


# -- --plain and the Session's key screen ----------------------------------------------


@pytest.mark.parametrize("saves", [True, False])
def test_plain_output_shows_the_index(tmp_path, monkeypatch, capsys, saves):
    session = Recorded(tmp_path, episodes=42, pending_saves=0)
    session.screen = None
    monkeypatch.setattr(record_ui, "PLAIN_PROGRESS_S", 0)
    monkeypatch.setattr(session, "wait_saves", Mock(return_value=[]))
    left = iter(range(2))

    def run(task, seconds, *, on_tick, **_):
        next(left)  # a third one fails
        on_tick({})
        count = session.recorder["episodes"]
        assert isinstance(count, int)
        session.recorder["episodes"] = count + saves
        return EpisodeResult(task, saves, 9, count if saves else None)

    monkeypatch.setattr(session, "record", run)
    record(session, "pick", 5, 2, saves=saves)
    lines = capsys.readouterr().out.splitlines()
    for k in range(2):
        number = f"episode {k + 1}/2"
        if saves:
            number += f" (dataset episode {42 + k})"
            assert f"saved dataset episode {42 + k}: 'pick', 9 frames" in lines
        assert f"{number}: recording 5 s" in lines
        assert any(line.startswith(f"{number}  [") for line in lines)


def test_the_plain_prompt_names_the_episode_it_asks_about(tmp_path, monkeypatch):
    session = Recorded(tmp_path, episodes=42, pending_saves=1)
    session.screen = None
    monkeypatch.setattr(session, "wait_saves", Mock(return_value=[]))
    prompts: list[str] = []

    def answer(prompt: str) -> str:
        prompts.append(prompt)
        assert len(prompts) <= 2
        session.recorder.update(pending_saves=0)  # the save queued before it failed
        return "discard" if len(prompts) == 1 else "save"

    monkeypatch.setattr("builtins.input", answer)
    record(session, "pick", 0, 1, confirm=True)
    assert [p.partition(": save")[0] for p in prompts] == [
        "episode 1/1 (dataset episode 43)",
        "episode 1/1 (dataset episode 42)",
    ]


def test_the_key_screen_shows_the_index(tmp_path, monkeypatch):
    session = Recorded(tmp_path, episodes=42, pending_saves=1)
    screen = session.screen = Mock()
    prompts: list[str] = []
    type(screen).prompt = property(
        lambda _: None, lambda _, text: prompts.append(text.plain)
    )
    monkeypatch.setattr(type(session), "pending_saves", 0)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(record_ui, "start_warning", lambda *_: None)
    monkeypatch.setattr(session, "note", Mock(), raising=False)
    monkeypatch.setattr(session, "wait_saves", Mock(return_value=[]))
    keys = Mock()
    keys.__enter__ = lambda _: keys
    keys.__exit__ = lambda *_: None
    keys.keys.get_nowait.side_effect = ["\r", *[queue.Empty] * 20]
    monkeypatch.setattr(record_ui, "KeyReader", lambda: keys)

    def run(task, seconds, *, on_tick, **_):
        session.recorder.update(pending_saves=0)
        on_tick({})
        return EpisodeResult(task, True, 9, 42)

    monkeypatch.setattr(session, "record", run)
    record(session, "pick", 5)
    number = "episode 1/1 (dataset episode 43)"
    assert prompts[0] == f"{number}: press Enter to record 5 s"
    assert [p.startswith(f"{number}  [") for p in prompts[1:-1]] == [True, True]


# -- right after a synchronous save ----------------------------------------------------


def test_a_synchronous_save_tells_the_session_what_the_dataset_holds(
    tmp_path, monkeypatch
):
    """The status file follows later and still counts the save as pending."""
    publisher = Publisher("recorder")
    answer = {"command": "save", "id": 1, "saved_frames": 9, "episodes": 43}
    script = iter([answer, {"command": "quit"}])

    def events(node, now):
        return "report", publisher.make("report", next(script), 2_000)

    _, reports, _, _, _ = run_session_node(
        tmp_path, monkeypatch, [b"", b"quit\n"], cfg=_cfg(tmp_path), events=events
    )
    report = next(r for r in reports if r.get("command") == "save")
    assert report.items() >= answer.items()

    session = make_fake_session(tmp_path)
    late = {"state": "saving", "episodes": 42, "pending_saves": 1}
    nodes = {"recorder": {"fields": late, "t_ns": 1_000}}
    session.client.status.side_effect = lambda: json.loads(json.dumps({"nodes": nodes}))
    session.client.new_reports.side_effect = [[report], []]
    session.poll()
    session._saved = 43  # as `save` leaves it
    assert session.next_info().index == 43
    assert record_ui.dataset_index(session) == 43


# -- roboloom label last ---------------------------------------------------------------


def _dataset(root: Path, count: int) -> Path:
    (root / "meta").mkdir(parents=True)
    (root / "meta" / "info.json").write_text(json.dumps({"total_episodes": count}))
    return root


def test_label_last_names_the_newest_episode(tmp_path, capsys):
    root = _dataset(tmp_path / "data", 43)
    saved = episodes.saved(root, 42, "pick", 9, {})["saved"]
    main(["label", str(root), "last", "failure", "--note", "slipped"])
    out = capsys.readouterr().out.splitlines()
    assert out[0] == f"last: dataset episode 42, 'pick', saved {saved}"
    assert out[1] == f"episode 42 of {root}: failure (slipped)"
    record = episodes.read(root)[42]
    assert record["label"] == "failure" and record["note"] == "slipped"
    # the verdict may stand after an option here too
    main(["label", str(root), "last", "--field", "cause=slip", "success"])
    assert episodes.read(root)[42]["fields"] == {"cause": "slip"}
    assert episodes.read(root)[42]["label"] == "success"

    old = _dataset(tmp_path / "old", 3)  # recorded before there were episode records
    capsys.readouterr()
    main(["label", str(old), "last", "success"])
    assert capsys.readouterr().out.startswith("last: dataset episode 2 (no record)\n")
    assert list(episodes.read(old)) == [2]


def test_label_last_is_refused_when_the_newest_is_not_in_the_dataset(tmp_path):
    writer = _writer(tmp_path)
    root = Path(writer.cfg.output)
    with pytest.raises(ValueError, match="holds no episodes"):
        episodes.last(root)
    _stopped(writer, 1_000_000_000)
    first = writer.enqueue()
    with pytest.raises(ValueError, match="still to be saved .*1 in roboloom_spool"):
        episodes.last(root)
    with pytest.raises(SystemExit, match="still to be saved"):
        main(["label", str(root), "last", "success"])
    assert episodes.read(root) == {}
    metadata = json.loads((first / spool.METADATA).read_text())  # it may never be saved
    failed = {**metadata, "failures": [{"error": "wrong dtype"}]}
    (first / spool.METADATA).write_text(json.dumps(failed))
    with pytest.raises(
        ValueError, match="save of roboloom_spool/.* delete that direct"
    ):
        episodes.last(root)
    writer.save_spooled(first)
    assert episodes.last(root) == 0
    # one that is stopped, and neither saved nor discarded yet, is not counted: the
    # newest saved one is meant
    _stopped(writer, 11_000_000_000)
    assert writer.spool is not None and episodes.last(root) == 0
    writer.discard()
    # a synchronous save in progress, or one that was interrupted
    (root / journal.JOURNAL).write_text("{}")
    with pytest.raises(ValueError, match="a save is unfinished"):
        episodes.last(root)
    (root / journal.JOURNAL).unlink()
    writer.close()


def test_label_last_counts_a_save_that_ends_while_it_looks(tmp_path, monkeypatch):
    root = _dataset(tmp_path / "data", 42)
    path = root / spool.DIRECTORY / "000000"
    path.mkdir(parents=True)
    (path / spool.METADATA).write_text('{"ready": true}')
    look = spool.counts

    def ends(where: Path) -> tuple[int, int]:
        (root / "meta" / "info.json").write_text('{"total_episodes": 43}')
        spool.remove(path)
        return look(where)

    monkeypatch.setattr(spool, "counts", ends)
    assert episodes.last(root) == 42


def test_label_last_waits_for_the_record_of_a_queued_save(tmp_path, monkeypatch):
    """Between the commit and the record: the record would replace the verdict."""
    writer = _writer(tmp_path)
    root = Path(writer.cfg.output)
    refused: list[str] = []

    def label_now(*_) -> None:
        assert episodes.total(root) == 1 and episodes.read(root) == {}
        with pytest.raises(SystemExit) as error:
            main(["label", str(root), "last", "failure"])
        refused.append(str(error.value))

    monkeypatch.setattr(manifest, "note_session", label_now)
    _stopped(writer, 1_000_000_000)
    writer.save_spooled(writer.enqueue())
    assert len(refused) == 1 and "a save is unfinished" in refused[0]
    main(["label", str(root), "last", "failure"])
    assert episodes.read(root)[0]["label"] == "failure"
    writer.close()


def test_the_command_line_takes_last_with_and_without_the_robot(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    assert _with_config(["label", "last", "failure"]) == ["label", "last", "failure"]
    assert _with_config(["label", "last"]) == ["label", "last"]
    named = ["label", "--config", "rakuda2", "last", "failure"]
    assert _with_config(["label", "rakuda2", "last", "failure"]) == named
    # a robot or a dataset directory of that name still comes first
    assert _with_config(["label", "last", "3"]) == ["label", "--config", "last", "3"]
    assert _with_config(["label", "last", "last"]) == [
        *("label", "--config", "last", "last")
    ]
    with pytest.raises(SystemExit) as refused:
        main(["label", "rakuda2", "first", "failure"])
    assert refused.value.code == 2
