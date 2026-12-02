"""Background saves exercise the real LeRobot writer and mock runtime messages."""

from __future__ import annotations

import json
import queue
import shutil
import subprocess
import tempfile
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pyarrow.parquet as pq
import pytest
from conftest import mock_project, run_session_node
from test_video_codec import (
    CAMERA,
    COLOURS,
    STILL,
    _cfg,
    _frame,
    _record,
    _stopped,
    _streams,
)

from roboloom import cli
from roboloom.config import load_config
from roboloom.core.protocol import Publisher
from roboloom.errors import Cancelled, ConfigError
from roboloom.recording import EpisodeRecorder, SaveFailed, episodes, journal, spool
from roboloom.recording.check import check_dataset
from roboloom.recording.saver import BackgroundSaver
from roboloom.runtime import node as runtime
from roboloom.runtime.session import Session, SessionError

S = 1_000_000_000
FAILURE_CAUSE = (
    "PermissionError: [Errno 13] Permission denied: 'meta/roboloom_saving.json.tmp'"
)
KEPT_PATH = "roboloom_spool/000001"
RETRY = "retried the next time the dataset is opened for recording"
FAILURE_ERROR = (
    f"the episode was not saved ({FAILURE_CAUSE}); it is kept in {KEPT_PATH} and "
    f"{RETRY}; the episodes saved before it are intact"
)


def _writer(tmp_path) -> EpisodeRecorder:
    cfg = _cfg(tmp_path)
    cfg.recorder["background_save"] = True
    writer = EpisodeRecorder(cfg, **cfg.recorder)
    writer.open_dataset()
    return writer


def _save(writer, *paths):
    reports = []
    saver = BackgroundSaver(writer, reports.append, close_writer=True)
    try:
        for ident, path in enumerate(paths):
            saver.submit(path, ident)
        assert saver.drain(20)
    finally:
        saver.stop()
    return reports


def test_spool_round_trip_matches_direct_parquet_rows_and_video(tmp_path):
    cfg = _cfg(tmp_path / "direct")
    direct = EpisodeRecorder(cfg, **cfg.recorder)
    _record(direct, S)
    direct.close()

    writer = _writer(tmp_path / "background")
    _stopped(writer, S)
    path = writer.enqueue()
    staged = list(spool.rows(path))
    for k, row in enumerate(staged):
        assert row["task"] == "colours"
        assert row["observation.meta.camera.seq"].dtype == np.int64
        assert row["observation.meta.camera.seq"].shape == (1,)
        for key, name in ((CAMERA, "camera"), (STILL, "still")):
            assert row[key].dtype == np.uint8
            np.testing.assert_array_equal(
                row[key], _frame(COLOURS[k], writer.cfg.sensors[name].shape)
            )

    (report,) = _save(writer, path)
    assert report["saved_frames"] == len(COLOURS)
    assert writer.root is not None
    assert (
        _streams(writer.root) == _streams(Path(cfg.output)) == [("h264", len(COLOURS))]
    )

    def parquet(root):
        file = next((root / "data").rglob("*.parquet"))
        keys = [k for k in pq.read_schema(file).names if k not in (CAMERA, STILL)]
        return pq.read_table(file, columns=keys)

    assert parquet(writer.root).equals(parquet(Path(cfg.output)))
    assert not path.exists()


def test_spool_preserves_non_rgb_image_arrays(tmp_path):
    episode = spool.EpisodeSpool(tmp_path, ("depth", "float_image"), threads=2)
    depth = np.array([[[0], [65535]], [[900], [1025]]], dtype=np.uint16)
    floats = np.array([[0.4, 0.1], [0.2, 1.0]], dtype=np.float32)
    episode.add({"task": "depth", "depth": depth, "float_image": floats})
    episode.close()
    path = episode.mark_ready({"task": "depth"})
    (row,) = spool.rows(path)
    for key, expected in [("depth", depth), ("float_image", floats)]:
        assert row[key].dtype == expected.dtype and row[key].shape == expected.shape
        np.testing.assert_array_equal(row[key], expected)


def test_queue_order_and_episode_records(tmp_path):
    writer = _writer(tmp_path)
    _stopped(writer, S, "first")
    metrics = writer.metrics()
    controllers = {"policy": {"state": "ready"}}
    first = writer.enqueue("success", "picked up", controllers)
    _stopped(writer, 2 * S, "second")
    second = writer.enqueue("failure")

    reports = _save(writer, first, second)
    assert [(r["save_id"], r["task"], r["index"]) for r in reports] == [
        (0, "first", 0),
        (1, "second", 1),
    ]
    records = episodes.read(Path(writer.cfg.output))
    assert records[0]["label"] == "success" and records[0]["note"] == "picked up"
    assert records[0]["controllers"] == controllers and records[0]["metrics"] == metrics
    assert records[1]["label"] == "failure"
    assert not first.exists() and not second.exists()


@pytest.mark.parametrize("where", ["import", "save"])
def test_failed_episode_is_kept_and_does_not_contaminate_the_next_save(
    tmp_path, monkeypatch, where
):
    writer = _writer(tmp_path)
    _stopped(writer, S, "already saved")
    (previous,) = _save(writer, writer.enqueue())
    assert previous["index"] == 0
    writer = _writer(tmp_path)
    _stopped(writer, 2 * S, "broken")
    first = writer.enqueue()
    _stopped(writer, 3 * S, "next")
    second = writer.enqueue()

    if where == "import":
        # Fail only after the first row was handed to LeRobot (including image writes).
        (first / CAMERA / "frame-000001.png").unlink()
    else:

        def fail_video(*args, **kwargs):
            raise OSError("encoder failure")

        monkeypatch.setattr(writer.dataset.writer, "_save_episode_video", fail_video)

    broken, saved = _save(writer, first, second)
    assert broken["task"] == "broken" and broken["kept"] == str(first)
    assert saved["task"] == "next" and saved["index"] == 1
    root = Path(writer.cfg.output)
    assert _streams(root) == [("h264", len(COLOURS))] * 2
    assert [entry["task"] for entry in episodes.read(root).values()] == [
        "already saved",
        "next",
    ]
    assert spool.ready(root) == spool.failed(root) == [first]
    (failure,) = spool.metadata(first)["failures"]
    assert broken["cause"] == failure["error"]
    assert broken["error"] == (
        f"the episode was not saved ({failure['error']}); it is kept in {first} and "
        f"{RETRY}; the episodes saved before it are intact"
    )
    assert datetime.fromisoformat(failure["at"]).tzinfo == UTC
    checked = check_dataset(root)
    assert checked.ok and checked.episodes == 2 and not second.exists()
    assert (
        f"1 episodes failed to save and are kept in roboloom_spool "
        f"(last error: {failure['error']}); recording into the dataset again retries "
        "them; delete roboloom_spool/<seq> to drop one"
    ) in checked.notes


def test_discard_and_label_validation(tmp_path):
    writer = _writer(tmp_path)
    try:
        _stopped(writer, S)
        assert writer.spool is not None
        path = writer.spool.path
        with pytest.raises(ValueError, match="label must be success or failure"):
            writer.enqueue("succes")
        assert writer.stopped and writer.episodes == 0
        assert not (path / spool.METADATA).exists()
        writer.discard()
        assert not path.exists()
        _stopped(writer, 2 * S)
        assert writer.spool is not None and writer.spool.seq > int(path.name)
    finally:
        writer.discard()
        writer.close()


def test_spool_surfaces_image_write_failure_at_close(tmp_path, monkeypatch):
    def fail(*_):
        raise OSError("disk full")

    monkeypatch.setattr(spool, "_write_image", fail)
    episode = spool.EpisodeSpool(tmp_path, ("image",), threads=2)
    episode.add({"task": "broken", "image": np.zeros((2, 2, 3), dtype=np.uint8)})
    with pytest.raises(RuntimeError, match="disk full"):
        episode.close()
    episode.discard()


@pytest.mark.parametrize(
    ("setting", "message"),
    [
        (
            "streaming_encoding: true",
            "set background_save or streaming_encoding to false",
        ),
        ("max_pending_saves: 0", "max_pending_saves must be an integer"),
        ("max_pending_saves: true", "max_pending_saves must be an integer"),
        ("max_pending_saves: 2.5", "max_pending_saves must be an integer"),
        ("min_free_gb: -1", "min_free_gb must be a finite number"),
        ("min_free_gb: true", "min_free_gb must be a finite number"),
        ("min_free_gb: .inf", "min_free_gb must be a finite number"),
        ("min_free_gb: '2'", "min_free_gb must be a finite number"),
        ("background_save: nope", "background_save must be a bool"),
    ],
)
def test_background_config(tmp_path, setting, message):
    project = mock_project(tmp_path)
    path = project / "nodes/recorder.yaml"
    settings = [
        line
        for line in path.read_text().splitlines()
        if not line.startswith(setting.split(":")[0] + ":")
    ]
    path.write_text("\n".join([*settings, setting, ""]))
    with pytest.raises(ConfigError, match=f"recorder.yaml.*{message}"):
        load_config(project / "config.yaml")


def _node(monkeypatch, cfg, run):
    """Run the recorder loop on scripted events and assert dora sends use its thread."""
    inputs: queue.Queue = queue.Queue()
    outputs: queue.Queue = queue.Queue()
    sender = Publisher("session")
    failure = []

    def event(_):
        try:
            return inputs.get(timeout=0.02)
        except queue.Empty:
            return None, None

    def prepare(_, open_dataset):
        open_dataset()
        return True

    def command(name, **fields):
        inputs.put(("session", sender.make("session", {"command": name, **fields})))

    def receive(output, **fields):
        deadline = time.monotonic() + 20
        while (left := deadline - time.monotonic()) > 0:
            name, report = outputs.get(timeout=left)
            values = report["fields"] if name == "status" else report
            if name == output and all(
                values.get(key) == value for key, value in fields.items()
            ):
                return report
        pytest.fail(f"no {output} with {fields}")

    class Node:
        def send_output(self, output, data):
            from roboloom.core.protocol import Envelope

            assert threading.current_thread() is thread
            outputs.put((output, Envelope.decode(data).payload))

    def loop():
        try:
            runtime._recorder(Node(), cfg)
        except BaseException as exc:  # noqa: BLE001 - re-raised by the test thread owner
            failure.append(exc)

    monkeypatch.setattr(runtime, "_event", event)
    monkeypatch.setattr(runtime, "_prepare", prepare)
    thread = threading.Thread(target=loop)
    thread.start()
    try:
        return run(command, receive)
    finally:
        command("quit")
        thread.join(25)
        assert not thread.is_alive()
        if failure:
            raise failure[0]


def test_recorder_recovers_prunes_and_drains_while_taking_events(tmp_path, monkeypatch):
    writer = _writer(tmp_path)
    _stopped(writer, S, "interrupted")
    ready = writer.enqueue("success")
    _stopped(writer, 2 * S, "never accepted")
    assert writer.spool is not None
    unfinished = writer.spool.path

    def fail_import(*_):
        raise OSError("temporary read failure")

    with monkeypatch.context() as patch:
        patch.setattr(spool, "rows", fail_import)
        for attempt in range(2):
            with pytest.raises(SaveFailed, match="temporary read failure"):
                writer.save_spooled(ready)
            assert len(spool.metadata(ready)["failures"]) == attempt + 1
    writer.close()  # process exit leaves both directories behind
    checked = check_dataset(Path(writer.cfg.output))
    assert checked.ok and any(
        "1 ready" in note and "1 unfinished" in note for note in checked.notes
    )

    saving, finish, processed = (threading.Event() for _ in range(3))
    save_closed = EpisodeRecorder._save_closed

    def delayed(recorder, *args, **kwargs):
        saving.set()
        assert finish.wait(15)
        return save_closed(recorder, *args, **kwargs)

    monkeypatch.setattr(EpisodeRecorder, "_save_closed", delayed)
    real_flush = runtime._send

    def send(node, output, msg):
        real_flush(node, output, msg)
        if msg.payload.get("command") == "quit":
            processed.set()

    monkeypatch.setattr(runtime, "_send", send)

    def run(command, receive):
        try:
            note = receive("report", level="warn")["note"]
            assert (
                note
                == "1 episodes left from an earlier run are being saved (1 failed before)"
            )
            assert saving.wait(10) and not unfinished.exists()
            command("start", task="during save", id=1)
            assert receive("report", command="start", id=1)["ok"]
            command("discard", id=2)  # operator-gone route
            assert receive("report", command="discard", id=2)["ok"]
            command("quit")
            assert not processed.wait(0.1)
        finally:
            finish.set()
        saved = receive("report", command="saved")
        assert saved["save_id"] is None and saved["index"] == 0
        assert saved["pending"] == 0
        receive("report", command="quit")

    _node(monkeypatch, writer.cfg, run)
    assert not ready.exists() and not journal.recover(Path(writer.cfg.output))
    assert spool.failed(Path(writer.cfg.output)) == []
    assert episodes.read(Path(writer.cfg.output))[0]["task"] == "interrupted"


def test_commit_receipt_prevents_reimport_if_cleanup_is_interrupted(
    tmp_path, monkeypatch
):
    writer = _writer(tmp_path)
    _stopped(writer, S)
    path = writer.enqueue()
    with monkeypatch.context() as patch:
        patch.setattr(spool, "remove", lambda path: None)
        (saved,) = _save(writer, path)
    assert saved["index"] == 0 and (path / spool.COMMITTED).exists()
    assert spool.ready(Path(writer.cfg.output)) == []
    spool.prune(Path(writer.cfg.output))
    assert not path.exists() and check_dataset(Path(writer.cfg.output)).episodes == 1


def test_error_after_commit_reports_saved_episode_and_removes_spool(
    tmp_path, monkeypatch
):
    writer = _writer(tmp_path)
    _stopped(writer, S)
    path = writer.enqueue()
    commit = journal.commit

    def commit_then_fail(root, receipt):
        commit(root, receipt)
        assert receipt.is_file()
        raise OSError("post-commit bookkeeping failed")

    monkeypatch.setattr(journal, "commit", commit_then_fail)
    (report,) = _save(writer, path)

    assert report["index"] == 0 and report["episodes"] == 1
    assert report["saved_frames"] == len(COLOURS)
    assert report["level"] == "warn"
    assert "episode 'colours' was saved" in report["note"]
    assert "OSError: post-commit bookkeeping failed" in report["note"]
    assert "error" not in report and "kept" not in report
    assert not path.exists()
    checked = check_dataset(writer.cfg.output)
    assert checked.ok and checked.episodes == 1


def test_stop_spool_close_failure_drops_the_episode(tmp_path, monkeypatch):
    def fail_close(_):
        raise OSError("disk full")

    monkeypatch.setattr(spool.EpisodeSpool, "close", fail_close)

    def run(command, receive):
        command("start", task="broken", id=1)
        assert receive("report", command="start", id=1)["ok"]
        command("stop", id=2)
        report = receive("report", command="stop", id=2)
        assert "disk full" in report["error"] and report["dropped"]
        assert runtime.recorder_state_after(report) == "idle"
        assert runtime.recorder_state_after({"command": "stop", "error": "no"}) is None
        command("start", task="next", id=3)  # idle again: a new episode may start
        assert receive("report", command="start", id=3)["ok"]
        command("discard", id=4)
        assert receive("report", command="discard", id=4)["ok"]

    cfg = _cfg(tmp_path)
    cfg.recorder["background_save"] = True
    _node(monkeypatch, cfg, run)


def test_failed_save_is_not_masked_by_a_spool_metadata_write_failure(
    tmp_path, monkeypatch
):
    writer = _writer(tmp_path)
    try:
        _stopped(writer, S, "broken")
        path = writer.enqueue()
        (path / CAMERA / "frame-000001.png").unlink()  # the import fails mid-row

        metadata = (path / spool.METADATA).read_bytes()
        replace = journal.atomic_replace

        def fail_rewrite(target, data):
            if target == path / spool.METADATA:
                raise OSError("read-only file system")
            replace(target, data)

        monkeypatch.setattr(journal, "atomic_replace", fail_rewrite)
        monkeypatch.setattr(spool, "remove", Mock(side_effect=AssertionError))
        with pytest.raises(SaveFailed, match="FileNotFoundError.*it is kept in"):
            writer.save_spooled(path)
        assert (path / spool.METADATA).read_bytes() == metadata
        assert spool.ready(Path(writer.cfg.output)) == [path]
        assert spool.failed(Path(writer.cfg.output)) == []
    finally:
        writer.close()


def test_start_limit_and_queued_state(tmp_path):
    cfg = _cfg(tmp_path)
    state = {
        "recorder": {
            "t_ns": S,
            "fields": {"state": "idle", "pending_saves": 1, "max_pending_saves": 2},
        },
    }
    assert runtime.recorder_state_after({"command": "save", "queued": True}) == "idle"
    assert runtime.recorder_state_after({"command": "saved"}) is None
    assert runtime.start_warning(cfg, state, S) is None
    state["recorder"]["fields"]["pending_saves"] = 2
    assert runtime.start_warning(cfg, state, S) == (
        "2 episodes are waiting to be saved (max_pending_saves 2); wait, then retry start"
    )
    # lifecycle events (hooks) get the index the started episode will have if saved
    assert runtime.next_episode_index({"episodes": 3}) == 3
    assert runtime.next_episode_index({"episodes": 3, "pending_saves": 2}) == 5
    assert runtime.next_episode_index({"pending_saves": 1}) is None


@pytest.mark.parametrize("min_free_gb", [10, 0])
def test_recorder_checks_dataset_disk_before_start(tmp_path, monkeypatch, min_free_gb):
    cfg = _cfg(tmp_path)
    cfg.recorder["min_free_gb"] = min_free_gb
    real_usage = shutil.disk_usage

    def disk_usage(path):
        usage = real_usage(path)
        if path == Path(cfg.output):
            return usage._replace(free=9_980_000_000)
        return usage

    monkeypatch.setattr(shutil, "disk_usage", disk_usage)
    expected = (
        "only 9.9 GB free on the dataset's disk (min_free_gb 10); "
        "free space, then retry start"
    )

    def run(command, receive):
        status = receive("status", state="idle")
        assert status["fields"]["free_gb"] == 9.98
        assert status["fields"]["min_free_gb"] == min_free_gb
        warning = runtime.start_warning(cfg, {"recorder": {**status, "t_ns": S}}, S)
        assert warning == (expected if min_free_gb else None)
        command("start", task="next", id=1)
        report = receive("report", command="start", id=1)
        if min_free_gb:
            assert report["error"] == expected
            receive("status", state="idle")
        else:
            assert report["ok"]
            command("discard", id=2)
            assert receive("report", command="discard", id=2)["ok"]
        return status

    status = _node(monkeypatch, cfg, run)
    if min_free_gb:
        publisher = Publisher("recorder")
        script = iter(
            [
                ("recorder_status", "status", status),
                (None, None, None),
                ("report", "report", {"command": "quit"}),
            ]
        )

        def events(node, now):
            name, kind, payload = next(script)
            return name, publisher.make(kind, payload, now) if name else None

        sent, reports, _, _, _ = run_session_node(
            tmp_path,
            monkeypatch,
            [b"", b"start pick\n", b"quit\n"],
            cfg=cfg,
            events=events,
        )
        assert sent == [{"command": "quit", "task": ""}]
        assert reports == [{"command": "start", "task": "pick", "warning": expected}]


def test_failed_startup_imports_do_not_block_start(tmp_path, monkeypatch):
    writer = _writer(tmp_path)
    paths = []
    for i, task in enumerate(("first", "second"), 1):
        _stopped(writer, i * S, task)
        path = writer.enqueue()
        (path / CAMERA / "frame-000001.png").unlink()
        paths.append(path)
    writer.close()

    def run(command, receive):
        for task, path in zip(("first", "second"), paths, strict=True):
            report = receive("report", command="saved", task=task)
            assert report["save_id"] is None and report["kept"] == str(path)
            assert "FileNotFoundError" in report["error"]
        status = receive("status", state="idle", pending_saves=0)
        assert status["fields"]["failed_saves"] == 0
        assert status["fields"]["last_save_error"] == ""
        assert (
            runtime.start_warning(writer.cfg, {"recorder": {**status, "t_ns": S}}, S)
            is None
        )
        command("start", task="new", id=1)
        assert receive("report", command="start", id=1)["ok"]

    _node(monkeypatch, writer.cfg, run)
    assert spool.failed(Path(writer.cfg.output)) == paths
    checked = check_dataset(writer.cfg.output)
    assert checked.ok and any(
        "2 episodes failed to save" in note for note in checked.notes
    )


def test_background_save_failures_block_start_until_a_queued_save_succeeds(
    tmp_path, monkeypatch
):
    cfg = _cfg(tmp_path)
    cfg.recorder["background_save"] = True
    fail_second = threading.Event()
    finish = threading.Event()
    rows = spool.rows

    def fail_or_wait(path, entry):
        if entry["task"] == "second":
            assert fail_second.wait(15)
        if entry["task"] != "good":
            raise OSError(f"cannot read {entry['task']}")
        assert finish.wait(15)
        return rows(path, entry)

    monkeypatch.setattr(spool, "rows", fail_or_wait)

    def run(command, receive):
        def submit(task, ident):
            command("start", task=task, id=ident)
            assert receive("report", command="start", id=ident)["ok"]
            command("stop", id=ident)
            assert receive("report", command="stop", id=ident)["ok"]
            command("save", id=ident)
            assert receive("report", command="save", id=ident)["queued"]

        try:
            submit("first", 1)
            assert receive("report", command="saved", task="first")["save_id"] == 1
            submit("second", 2)
            submit("good", 3)
            fail_second.set()
            second = receive("report", command="saved", task="second")
            status = receive("status", failed_saves=2)
            assert status["fields"]["last_save_error"] == second["cause"]
            expected = (
                f"the last 2 saves failed ({second['cause']}); the episodes are kept "
                "in the spool: fix the cause (e.g. disk space) and restart to retry them"
            )
            assert (
                runtime.start_warning(cfg, {"recorder": {**status, "t_ns": S}}, S)
                == expected
            )
            command("start", task="blocked", id=4)
            assert receive("report", command="start", id=4)["error"] == expected
        finally:
            fail_second.set()
            finish.set()
        assert receive("report", command="saved", task="good")["index"] == 0
        status = receive("status", failed_saves=0, episodes=1)
        assert status["fields"]["last_save_error"] == ""
        assert (
            runtime.start_warning(cfg, {"recorder": {**status, "t_ns": S}}, S) is None
        )
        command("start", task="next", id=5)
        assert receive("report", command="start", id=5)["ok"]

    _node(monkeypatch, cfg, run)


def test_synchronous_save_failures_also_block_start(tmp_path, monkeypatch):
    error = (
        f"the episode was not saved and is dropped ({FAILURE_CAUSE}); "
        "the episodes saved before it are intact"
    )

    def save(writer, *_):
        writer.discard()
        raise SaveFailed(error, cause=FAILURE_CAUSE)

    monkeypatch.setattr(EpisodeRecorder, "save", save)

    def run(command, receive):
        for streak in (1, 2):
            command("start", task="broken", id=streak)
            assert receive("report", command="start", id=streak)["ok"]
            command("stop")
            assert receive("report", command="stop")["ok"]
            command("save")
            report = receive("report", command="save")
            assert report["dropped"] and report["error"] == error
            assert report["cause"] == FAILURE_CAUSE
            status = receive("status", failed_saves=streak, state="idle")
        warning = runtime.start_warning(cfg, {"recorder": {**status, "t_ns": S}}, S)
        assert warning == (
            f"the last 2 saves failed ({FAILURE_CAUSE}); "
            "fix the cause (e.g. disk space) and restart recording"
        )
        command("start", task="blocked", id=3)
        assert receive("report", command="start", id=3)["error"] == warning

    cfg = _cfg(tmp_path)
    _node(monkeypatch, cfg, run)


class _Client:
    def __init__(self):
        self.reports = []
        self.auto_complete = False
        self.after_quit = None

    def status(self):
        return {
            "nodes": {
                "recorder": {
                    "t_ns": 1,
                    "fields": {"episodes": 3, "pending_saves": 0, "state": "stopped"},
                }
            }
        }

    def send(self, line, attempts=30):
        if line == "quit":
            if self.after_quit is not None:
                self.after_quit()
            return
        request = json.loads(line)
        if request["command"] == "estop":
            return
        ident = request["id"]
        self.reports.append(
            {
                "command": "save",
                "id": ident,
                "queued": True,
                "pending": ident,
                "total_episodes": 3,
                "recorder_t_ns": 1 + ident,
                "metrics": {"rows": 5},
            }
        )
        if self.auto_complete:
            self.complete(ident, "new", 3)

    def new_reports(self):
        result, self.reports = self.reports, []
        return result

    def complete(self, ident, task, index=None, *, pending=0):
        report = {
            "command": "saved",
            "save_id": ident,
            "task": task,
            "pending": pending,
            "recorder_t_ns": 20 + ident,
        }
        if index is None:
            report.update(
                error=FAILURE_ERROR,
                cause=FAILURE_CAUSE,
                kept=KEPT_PATH,
                total_episodes=3,
            )
        else:
            report.update(
                index=index,
                saved_frames=5,
                episodes=index + 1,
                total_episodes=index + 1,
            )
        self.reports.append(report)


@pytest.fixture
def fake_session(tmp_path):
    cfg = _cfg(tmp_path)
    cfg.recorder["background_save"] = True
    process = Mock(spec=subprocess.Popen)
    process.poll.return_value = None
    work = tempfile.TemporaryDirectory(dir=tmp_path)
    client = _Client()
    session = Session(cfg, process, client, tmp_path, work, tmp_path / "fifo")
    yield session, client
    work.cleanup()


def test_session_queue_wait_and_next_index(fake_session):
    session, client = fake_session
    assert session.next_info().index == 3
    for i, task in enumerate(("one", "two"), 1):
        session._episode = task
        result = session.save(wait=False)
        assert result.task == task and result.pending and not result.saved
        assert result.index is None and result.frames == 5
        assert session.pending_saves == i and session.next_info().index == 3 + i
    with pytest.raises(SessionError, match="timed out"):
        session.wait_saves(timeout=0)
    client.complete(1, "one", 3, pending=1)
    client.complete(2, "two", 4)
    assert [(r.task, r.index, r.saved) for r in session.wait_saves()] == [
        ("one", 3, True),
        ("two", 4, True),
    ]
    assert session.wait_saves() == [] and session.pending_saves == 0
    assert session.next_info().previous == ["one", "two"]


def test_wait_true_handles_completion_in_same_poll(fake_session):
    session, client = fake_session
    client.auto_complete = True
    session._episode = "new"
    result = session.save(wait=True)
    assert result.saved and result.index == 3 and not result.pending
    assert session.wait_saves() == []


def test_wait_saves_aggregates_failures_after_the_other_saves(fake_session):
    session, client = fake_session
    notes = []
    session.listen(notes.append)
    for task in ("bad", "good"):
        session._episode = task
        assert session.save().pending
    client.complete(1, "bad", pending=1)
    with pytest.raises(SessionError, match="timed out"):
        session.wait_saves(timeout=0)
    client.complete(2, "good", 3)
    with pytest.raises(SessionError) as error:
        session.wait_saves()
    assert error.value.report["results"][0].task == "good"
    failure = error.value.report["failures"][0]
    assert failure["error"] == FAILURE_ERROR and failure["kept"] == KEPT_PATH
    assert str(error.value) == f"queued saves failed: 'bad': {FAILURE_ERROR}"
    message = f"episode #1 'bad' was not saved ({FAILURE_CAUSE}); kept in {KEPT_PATH}, {RETRY}"
    assert {"note": message, "level": "error"} in notes
    failures = session.save_failures
    assert failures == [message]
    failures.clear()
    assert session.save_failures == [message]
    assert session.wait_saves() == []


def test_legacy_save_failure_keeps_the_original_details_once(fake_session):
    session, client = fake_session
    listener = Mock()
    session.listen(listener)
    session._episode = "pick"
    session.save()
    listener.reset_mock()
    client.complete(1, "pick")
    del client.reports[-1]["cause"]

    session.poll()

    message = "episode #1 'pick'" + FAILURE_ERROR.removeprefix("the episode")
    listener.assert_called_once_with({"note": message, "level": "error"})
    assert session.save_failures == [message]


@pytest.mark.parametrize(
    ("save_id", "message"),
    [
        (
            None,
            "an episode left from an earlier run ('pick') was not saved: write failed",
        ),
        (-1, "episode 'pick' was not saved: write failed"),
    ],
)
def test_save_failure_without_a_ticket(fake_session, save_id, message):
    session, client = fake_session
    listener = Mock()
    session.listen(listener)
    client.reports.append(
        {
            "command": "saved",
            "save_id": save_id,
            "task": "pick",
            "error": "write failed",
        }
    )

    session.poll()
    session.poll()

    listener.assert_called_once_with({"note": message, "level": "error"})
    assert session.save_failures == [message]


@pytest.mark.parametrize("interrupted", [False, True])
def test_plain_record_reports_queued_save_failure(
    fake_session, tmp_path, monkeypatch, capsys, interrupted
):
    session, client = fake_session
    config = mock_project(tmp_path) / "config.yaml"
    monkeypatch.setattr(Session, "launch", Mock(return_value=session))
    monkeypatch.setattr(session, "wait_ready", Mock())
    session.process.returncode = 0
    client.reports.append({"level": "warn", "note": "recorder recovery note"})

    def record(task, *args, **kwargs):
        if client.after_quit is not None:
            raise KeyboardInterrupt
        session._episode = task
        result = session.save()
        if interrupted:
            client.after_quit = lambda: client.complete(1, task)
        else:
            client.complete(1, task)
        return result

    monkeypatch.setattr(session, "record", record)
    send = Mock(wraps=client.send)
    monkeypatch.setattr(client, "send", send)
    with pytest.raises(SystemExit) as error:
        cli.main(
            [
                "record",
                str(config),
                "--plain",
                "--task",
                "pick",
                "--seconds",
                "1",
                "--episodes",
                "2" if interrupted else "1",
            ]
        )

    message = f"episode #1 'pick' was not saved ({FAILURE_CAUSE}); kept in {KEPT_PATH}, {RETRY}"
    stderr = capsys.readouterr().err
    assert "[warn] recorder recovery note\n" in stderr
    assert stderr.count(f"[error] {message}\n") == 1
    if interrupted:
        assert error.value.code == 130
        assert f"1 episodes were not saved:\n  {message}" in stderr
        assert (
            stderr.count("interrupted: followers hold (ESTOP); restart to continue\n")
            == 1
        )
        estop, quit_command = send.call_args_list[-2:]
        assert json.loads(estop.args[0])["command"] == "estop"
        assert quit_command.args == ("quit",)
    else:
        assert error.value.code == f"error: 1 episodes were not saved:\n  {message}"


def test_plain_run_waits_for_release_confirmation_and_tracks_its_saves(
    fake_session, tmp_path, monkeypatch, capsys
):
    session, client = fake_session
    config = mock_project(tmp_path) / "config.yaml"
    session.cfg = load_config(config)
    session.process.returncode = 0
    events = []

    def prompt(message):
        assert "Enter ends with the torque off" in message
        events.append("confirm release")
        return ""

    def send(line):
        if line == "release" or line == "quit":
            events.append(line)
            if line == "quit":
                client.complete(1, "pick")
        else:
            original_send(line)

    original_send = client.send
    session.operator = Mock()
    session.operator.prompt.side_effect = prompt
    monkeypatch.setattr(client, "send", send)
    monkeypatch.setattr(Session, "launch", Mock(return_value=session))
    monkeypatch.setattr("builtins.input", Mock(side_effect=["save success", "quit"]))

    with pytest.raises(SystemExit, match="1 episodes were not saved"):
        cli.main(["run", str(config), "--plain"])

    assert events == ["confirm release", "release", "quit"]
    stderr = capsys.readouterr().err
    assert (
        f"[error] episode #1 'pick' was not saved ({FAILURE_CAUSE}); kept in {KEPT_PATH}, {RETRY}\n"
        in stderr
    )
    assert "earlier run" not in stderr


def test_plain_record_formats_a_synchronous_write_failure(
    fake_session, tmp_path, monkeypatch
):
    session, _ = fake_session
    config = mock_project(tmp_path) / "config.yaml"
    session.process.returncode = 0
    monkeypatch.setattr(Session, "launch", Mock(return_value=session))
    monkeypatch.setattr(session, "wait_ready", Mock())
    report = {
        "command": "save",
        "error": "the episode was not saved and is dropped (OSError: disk full)",
        "cause": "OSError: disk full",
        "dropped": True,
    }
    failure = SessionError(f"save: {report['error']}", report)
    monkeypatch.setattr(session, "record", Mock(side_effect=failure))

    with pytest.raises(SystemExit) as error:
        cli.main(["record", str(config), "--plain", "--task", "pick", "--seconds", "1"])

    assert (
        error.value.code
        == "error: the episode was not saved (OSError: disk full); dropped"
    )


def test_session_close_waits_for_the_recorder_to_finish(fake_session):
    session, client = fake_session
    session._episode = "last"
    session.save()
    # Failure of a controller must not truncate saves already in the recorder.
    session.log_path.write_text("node exited with error: ExitCode(1) node_id=policy\n")
    notes = []
    session.listen(notes.append)

    def wait(timeout):
        assert session.episodes == 4 and session.pending_saves == 0, (
            "process wait began before saves finished"
        )

    session.process.wait.side_effect = wait
    timer = threading.Timer(0.02, lambda: client.complete(1, "last", 3))
    client.after_quit = timer.start
    try:
        session.close(release=False)
    finally:
        timer.cancel()
        timer.join()
    assert any("saving 1 queued episodes" in item.get("note", "") for item in notes)


def test_coordinator_assigns_ids_to_external_saves(tmp_path, monkeypatch):
    sent, _, _, _, _ = run_session_node(
        tmp_path,
        monkeypatch,
        [
            b"save success\n",
            b'{"id":7,"command":"save"}\n',
            b"save failure\n",
            b"quit\n",
        ],
    )

    assert [request["id"] for request in sent if request["command"] == "save"] == [
        -1,
        7,
        -2,
    ]


def test_coordinator_uses_save_reports_before_next_recorder_status(
    tmp_path, monkeypatch
):
    cfg = _cfg(tmp_path)
    publisher = Publisher("recorder")
    script = iter(
        [
            (
                "recorder_status",
                "status",
                {"fields": {"state": "stopped", "episodes": 0}},
            ),
            (
                "report",
                "report",
                {
                    "command": "save",
                    "queued": True,
                    "pending": 2,
                    "total_episodes": 0,
                },
            ),
            (
                "report",
                "report",
                {
                    "command": "saved",
                    "pending": 1,
                    "total_episodes": 1,
                },
            ),
            (None, None, None),
            ("report", "report", {"command": "quit"}),
        ]
    )

    def events(node, now):
        name, kind, payload = next(script)
        if name is None:
            return None, None
        return name, publisher.make(kind, payload, now)

    sent, reports, _, _, _ = run_session_node(
        tmp_path,
        monkeypatch,
        [b"", b"", b"start blocked\n", b"start allowed\n", b"quit\n"],
        cfg=cfg,
        events=events,
    )
    assert [(m["command"], m["task"]) for m in sent] == [
        ("start", "allowed"),
        ("quit", ""),
    ]
    assert (
        reports[1]["task"] == "blocked"
        and "max_pending_saves 2" in reports[1]["warning"]
    )


def test_synchronous_save_ignores_wait_false(fake_session, monkeypatch):
    session, client = fake_session
    session.cfg.recorder["background_save"] = False

    def send(line):
        ident = json.loads(line)["id"]
        client.reports.append(
            {"command": "save", "id": ident, "episodes": 4, "saved_frames": 5}
        )

    monkeypatch.setattr(client, "send", send)
    session._episode = "synchronous"
    result = session.save(wait=False)
    assert result.saved and not result.pending and result.index == 3
    assert session.wait_saves() == []


@pytest.mark.parametrize("dropped", [True, False])
def test_stop_failure_clears_the_episode_only_when_dropped(
    fake_session, monkeypatch, dropped
):
    session, client = fake_session
    session._episode = "broken"

    def send(line):
        ident = json.loads(line)["id"]
        report = {"command": "stop", "id": ident, "error": "could not close the spool"}
        if dropped:
            report["dropped"] = True
        client.reports.append(report)

    monkeypatch.setattr(client, "send", send)
    with pytest.raises(SessionError, match="stop: could not close the spool"):
        session.stop()
    if dropped:
        assert session._episode is None
    else:
        assert session._episode == "broken"


@pytest.mark.parametrize("outcome", ["timeout", "cancelled", "dropped"])
def test_save_failure_cleans_up_ticket(fake_session, monkeypatch, outcome):
    session, client = fake_session
    session._episode = "ep"
    if outcome == "timeout":
        monkeypatch.setattr(client, "send", lambda line: None)
        with pytest.raises(SessionError, match="no answer"):
            session.save(timeout=0.05)
        assert session._episode == "ep"  # not dropped: the operator may retry
    elif outcome == "cancelled":
        cancelled = threading.Event()
        monkeypatch.setattr(client, "send", lambda line: cancelled.set())
        with session._cancellable(cancelled), pytest.raises(Cancelled):
            session.save()
    else:

        def send(line):
            ident = json.loads(line)["id"]
            client.reports.append(
                {
                    "command": "save",
                    "id": ident,
                    "error": "the episode was not saved and is dropped",
                    "dropped": True,
                }
            )

        monkeypatch.setattr(client, "send", send)
        with pytest.raises(SessionError, match="save:"):
            session.save()
        assert session._episode is None
    assert session._queued_saves == {}
