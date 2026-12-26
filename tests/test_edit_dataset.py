"""`roboloom delete-episodes`: a dataset without some of its episodes keeps the verdicts,
notes, fields and policy records of the others, under their new numbers."""

from __future__ import annotations

import gc
import hashlib
import json
import shutil
import subprocess
from collections.abc import Iterable
from pathlib import Path

import av
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from test_background_save import _writer
from test_video_codec import CAMERA, COLOURS, FPS, STILL, _cfg, _frame, _stopped

from roboloom.cli import _with_config, main
from roboloom.core.protocol import Envelope
from roboloom.errors import ConfigError
from roboloom.recording import EpisodeRecorder, edit, episodes, journal, manifest, spool
from roboloom.recording.check import check_dataset

ROWS = (4, 7, 5, 3, 6, 8)  # of each episode of the dataset below
TASKS = ("pick", "place", "wipe", "pick", "wipe", "pour")
RENUMBERED = ("index", "episode_index", "task_index")


def _record(recorder: EpisodeRecorder, k: int, *extra) -> None:
    """Save an episode of ROWS[k] rows. Its first frame is the k-th of COLOURS, so a video
    tells whose it is."""
    period, start = int(1e9 / FPS), (1 + 10 * k) * 1_000_000_000
    recorder.start(TASKS[k], start)
    for row in range(ROWS[k]):
        t = start + row * period
        for name, sensor in recorder.cfg.sensors.items():
            image = _frame(COLOURS[(k + row) % len(COLOURS)], sensor.shape)
            recorder.ingest(
                name,
                Envelope(
                    "image", name, "boot", row, t, t, {"image": image}, t_receive_ns=t
                ),
            )
    recorder.stop(start + ROWS[k] * period)
    assert recorder.save(*extra) == ROWS[k]


def _dataset(tmp_path: Path) -> Path:
    """Six episodes from three runs (0-2, 3 and 4-5), with everything roboloom keeps."""
    cfg = _cfg(tmp_path)
    root = Path(cfg.output)
    for run in ((0, 1, 2), (3,), (4, 5)):
        recorder = EpisodeRecorder(cfg, **cfg.recorder)
        recorder.open_dataset()
        for k in run:
            status = {"policy": {"infer_max_ms": 40.0 + k}}
            fields = {"object": f"cup {k}"}
            _record(recorder, k, "success", f"note {k}", status, fields)
        recorder.close()
    episodes.label(root, 4, "failure", "seen again")
    episodes.label(root, 3, None, None, {"cause": "slip"})
    episodes.aborted(root, "estop", "pick", 3, reason="ESTOP")
    (root / manifest.CONFIGS).mkdir()
    (root / manifest.CONFIGS / "0a1b.json").write_text("{}")
    (root / "meta" / "roboloom_handheld.json").write_text('{"action": "delta"}')
    return root


@pytest.fixture(scope="module")
def dataset(tmp_path_factory) -> Path:
    return _dataset(tmp_path_factory.mktemp("recorded"))


def _hashes(root: Path) -> dict[str, str]:
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _table(root: Path, part: str) -> pa.Table:
    files = sorted((root / part).glob("*/*.parquet"))
    return pa.concat_tables([pq.read_table(path) for path in files])


def _first_colour(root: Path, episode: dict) -> np.ndarray:
    """The mean colour of the first frame the metadata gives for an episode."""
    chunk, file, start = (
        episode[f"videos/{CAMERA}/{part}"]
        for part in ("chunk_index", "file_index", "from_timestamp")
    )
    path = root / f"videos/{CAMERA}/chunk-{chunk:03d}/file-{file:03d}.mp4"
    with av.open(str(path)) as container:
        frames = [f.to_ndarray(format="rgb24") for f in container.decode(video=0)]
    return frames[round(start * FPS)].mean(axis=(0, 1))


def _same_episodes(source: Path, made: Path, kept: Iterable[int]) -> None:
    """The rows, videos and statistics of `made` are those of `kept`, renumbered."""
    before, after = _table(source, "data"), _table(made, "data")
    old_meta = _table(source, "meta/episodes").to_pylist()
    new_meta = _table(made, "meta/episodes").to_pylist()
    tasks = {
        row["task_index"]: row["task"]
        for row in pq.read_table(made / "meta" / "tasks.parquet").to_pylist()
    }
    assert after["index"].to_pylist() == list(range(len(after)))
    assert len(new_meta) == len(list(kept))
    for new, old in enumerate(kept):
        was = before.filter(pa.compute.equal(before["episode_index"], old))
        now = after.filter(pa.compute.equal(after["episode_index"], new))
        assert len(now) == ROWS[old] and STILL in now.column_names
        for name in now.column_names:
            if name not in RENUMBERED:
                assert now[name].to_pylist() == was[name].to_pylist(), name
        assert {tasks[k] for k in now["task_index"].to_pylist()} == {TASKS[old]}
        assert np.allclose(
            _first_colour(made, new_meta[new]), COLOURS[old % len(COLOURS)], atol=12
        )
        for name in RENUMBERED:
            values = np.asarray(now[name], dtype=float)
            for kind in ("min", "max", "mean"):
                (found,) = new_meta[new][f"stats/{name}/{kind}"]
                assert found == pytest.approx(getattr(values, kind)()), (new, name)
            assert new_meta[new][f"stats/{name}/count"] == [len(values)]
        for name, value in new_meta[new].items():
            if name.startswith("stats/") and name.split("/")[1] not in RENUMBERED:
                assert value == old_meta[old][name], name
    whole = json.loads((made / "meta" / "stats.json").read_text())
    for name in RENUMBERED:
        values = np.asarray(after[name], dtype=float)
        for kind in ("min", "max", "mean", "std"):
            assert whole[name][kind] == [pytest.approx(getattr(values, kind)())]
        assert whole[name]["count"] == [len(values)]


# -- what the new dataset holds --------------------------------------------------------


def test_the_records_of_the_kept_episodes_go_with_them(dataset, tmp_path):
    before = _hashes(dataset)
    made = tmp_path / "made"
    report = edit.delete_episodes(dataset, [3, 1, 3], made, reason="dropped the cup")
    assert report.ok and (report.root, report.episodes) == (made, 4)
    assert report.frames == sum(ROWS[k] for k in (0, 2, 4, 5))
    assert _hashes(dataset) == before  # the source is only read
    assert [path.name for path in tmp_path.iterdir()] == ["made"]
    kept = (0, 2, 4, 5)
    _same_episodes(dataset, made, kept)

    old, new = episodes.read(dataset), episodes.read(made)
    assert list(new) == [0, 1, 2, 3]
    for k, was in enumerate(kept):
        assert new[k] == {**old[was], "episode": k}
    assert new[2]["label"] == "failure" and new[2]["note"] == "seen again"
    assert new[2]["fields"] == {"object": "cup 4"} and new[2]["frames"] == ROWS[4]
    assert new[3]["controllers"] == {"policy": {"infer_max_ms": 45.0}}
    assert episodes.read_aborted(made) == episodes.read_aborted(dataset) != []
    for name in ("roboloom_handheld.json", "roboloom_config/0a1b.json"):
        assert (made / "meta" / name).read_bytes() == (
            dataset / "meta" / name
        ).read_bytes()

    was, now = manifest.read(dataset), manifest.read(made)
    assert [run["first_episode"] for run in was["sessions"]] == [0, 3, 4]
    # the run that saved only episode 3 is gone
    assert now["sessions"] == [
        was["sessions"][0],
        {**was["sessions"][2], "first_episode": 2},
    ]
    (edited,) = now["edited"]
    assert edited.pop("date") and edited.pop("by").startswith(
        "roboloom delete-episodes "
    )
    assert edited == {
        "removed_episodes": [1, 3],
        "reason": "dropped the cup",
        "source": "data",
    }
    assert {k: v for k, v in now.items() if k not in ("sessions", "edited")} == {
        k: v for k, v in was.items() if k != "sessions"
    }


def test_recording_goes_on_in_the_new_dataset_and_it_can_be_edited_again(
    dataset, tmp_path
):
    from lerobot.datasets.lerobot_dataset import LeRobotDataset

    made = tmp_path / "data"
    edit.delete_episodes(
        dataset, [0, 5], made
    )  # the first run now starts at its second
    assert [r["first_episode"] for r in manifest.read(made)["sessions"]] == [0, 2, 3]
    cfg = _cfg(tmp_path)
    assert Path(cfg.output) == made
    recorder = EpisodeRecorder(cfg, **cfg.recorder)
    _record(recorder, 5, "failure")
    recorder.close()
    assert check_dataset(made).ok and episodes.read(made)[4]["label"] == "failure"
    assert manifest.read(made)["sessions"][-1]["first_episode"] == 4
    _same_episodes(dataset, made, (1, 2, 3, 4, 5))
    loaded = LeRobotDataset("local/data", root=made, video_backend="pyav")
    assert len(loaded) == sum(ROWS[1:])
    assert loaded[len(loaded) - 1]["task"] == "pour"

    again = tmp_path / "again"
    edit.delete_episodes(made, [4], again, reason="twice")
    assert [e["removed_episodes"] for e in manifest.read(again)["edited"]] == [
        [0, 5],
        [4],
    ]


def test_episodes_that_share_a_video_and_a_dataset_without_records(
    tmp_path, monkeypatch
):
    """As LeRobot writes them: one file for many episodes, cut and encoded again."""
    cfg = _cfg(tmp_path)
    monkeypatch.setattr(journal, "checkpoint", lambda dataset: True)
    recorder = EpisodeRecorder(cfg, **cfg.recorder)
    for k in range(4):
        _record(recorder, k)
    recorder.close()
    root = Path(cfg.output)
    assert len(list((root / "videos").rglob("*.mp4"))) == 1
    (root / episodes.EPISODES).unlink()
    (root / manifest.MANIFEST).unlink()
    made = tmp_path / "made"
    edit.delete_episodes(root, [1], made)
    _same_episodes(root, made, (0, 2, 3))
    assert not (made / episodes.EPISODES).exists()
    assert list(manifest.read(made)) == ["edited"]


def test_lines_that_name_no_kept_episode_are_left_out(dataset, tmp_path, monkeypatch):
    lines = [
        *(
            '{"episode": 0, "saved": "a", "label": null}',
            '{"episode": 9, "saved": "b"}',
        ),
        *('{"episode": 2, "label": "failure"}', '{"episode": 2, "saved": "c"}'),
        *('{"episode": 1, "saved": "d"}', '{"episode": 5, "lab'),
    ]
    text = "\n".join(lines)
    real = Path.read_text
    monkeypatch.setattr(
        Path,
        "read_text",
        lambda path, *a, **kw: (
            text if path == dataset / episodes.EPISODES else real(path, *a, **kw)
        ),
    )
    edit.delete_episodes(dataset, [1], tmp_path / "made")
    # in their order: a line with `saved` replaces what the index held before
    assert (tmp_path / "made" / episodes.EPISODES).read_text().splitlines() == [
        '{"episode": 0, "saved": "a", "label": null}',
        '{"episode": 1, "label": "failure"}',
        '{"episode": 1, "saved": "c"}',
    ]


def test_runs_whose_first_episode_is_not_known_stay(tmp_path):
    source, target = tmp_path / "source", tmp_path / "target"
    for root in (source, target):
        (root / "meta").mkdir(parents=True)
    runs = [{"first_episode": 0}, {"opened": "?"}, {"first_episode": 2}]
    (source / manifest.MANIFEST).write_text(json.dumps({"sessions": runs}))
    manifest.note_edit(source, target, {"by": "x"}, edit.renumber(3, [0, 1]), 3)
    assert manifest.read(target) == {
        "sessions": [{"opened": "?"}, {"first_episode": 0}],
        "edited": [{"by": "x"}],
    }


def test_the_new_numbers():
    kept = edit.renumber(9, [1, 3])
    assert kept == {0: 0, 2: 1, 4: 2, 5: 3, 6: 4, 7: 5, 8: 6}
    assert edit.describe_renumbering(kept) == "0 -> 0, 2 -> 1, 4..8 -> 2..6"


# -- refusals --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("removed", "message"),
    [
        ([], "name at least one episode"),
        ([0, 6, 9], r"holds episodes 0\.\.5: 6, 9"),
        ([-1], r"holds episodes 0\.\.5: -1"),
        (range(6), "all 6 episodes are named"),
    ],
)
def test_other_episodes_are_refused(dataset, tmp_path, removed, message):
    with pytest.raises(ValueError, match=message):
        edit.delete_episodes(dataset, removed, tmp_path / "made")
    assert list(tmp_path.iterdir()) == []


def test_an_output_that_exists_or_lies_in_the_source_is_refused(dataset, tmp_path):
    before = _hashes(dataset)
    with pytest.raises(ValueError, match="exists; give a new directory"):
        edit.delete_episodes(dataset, [0], tmp_path)
    with pytest.raises(ValueError, match="exists; give a new directory"):
        edit.delete_episodes(dataset, [0], dataset)
    with pytest.raises(ValueError, match="is inside the dataset"):
        edit.delete_episodes(dataset, [0], dataset / "made")
    with pytest.raises(ValueError, match="not a LeRobot dataset"):
        edit.delete_episodes(tmp_path / "none", [0], tmp_path / "made")
    assert _hashes(dataset) == before and list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("state", ["recording", "waiting", "failed", "saving"])
def test_a_dataset_with_an_episode_on_its_way_is_refused(tmp_path, state):
    root = _dataset(tmp_path)
    if state == "saving":
        (root / journal.JOURNAL).write_text("{}")
        message = "is running or was interrupted"
    else:
        staged = root / spool.DIRECTORY / "000000"
        staged.mkdir(parents=True)
        if state != "recording":
            failures = [{"error": "wrong dtype"}] if state == "failed" else []
            metadata = {"ready": True, "failures": failures}
            (staged / spool.METADATA).write_text(json.dumps(metadata))
        message = "1 episodes in roboloom_spool"
        if state == "failed":  # it may never be saved: how to get rid of it
            message += ".* roboloom_spool/000000 failed before .* delete that directory"
    with pytest.raises(ValueError, match=message):
        edit.delete_episodes(root, [0], tmp_path / "made")
    assert [path.name for path in tmp_path.iterdir()] == ["data"]


@pytest.mark.parametrize("killed", ["alone", "one more waiting", "after the record"])
def test_an_episode_whose_record_was_not_written_is_not_copied_without_it(
    tmp_path, monkeypatch, killed
):
    """The recorder was killed after the commit of a queued save: before the record was
    written, or only before the spool directory was removed."""
    lost = killed != "after the record"
    writer = _writer(tmp_path)
    root, made = Path(writer.cfg.output), tmp_path / "made"
    _stopped(writer, 1_000_000_000)
    writer.save_spooled(writer.enqueue("success"))
    _stopped(writer, 11_000_000_000)
    writer.discard()  # the spool counts it: its next directory is not the index
    _stopped(writer, 21_000_000_000)
    kept = writer.enqueue("success", "clean", None, {"object": "cup"})
    with monkeypatch.context() as patch:
        patch.setattr(spool, "remove", lambda path: None)
        if lost:
            patch.setattr(episodes, "saved", lambda *_: None)
        writer.save_spooled(kept)
    if killed == "one more waiting":
        _stopped(writer, 31_000_000_000)
        waiting = writer.enqueue("failure")
    writer.close()
    assert (
        check_dataset(root).ok and episodes.total(root) == 2 and kept.name != "000001"
    )
    if lost:
        assert list(episodes.read(root)) == [0]
        with pytest.raises(
            ValueError, match="episode 1 of .* has no record"
        ) as refused:
            edit.delete_episodes(root, [0], made)
        message = str(refused.value)
        assert str(kept / spool.METADATA) in message
        assert f"`roboloom label {root} 1 " in message
        # that would delete the only copy of the verdict
        assert "open the dataset for recording" not in message
        assert (kept / spool.METADATA).exists() and not made.exists()
        episodes.label(root, 1, "success", "clean", {"object": "cup"})
    if killed == "one more waiting":  # now it may be opened
        with pytest.raises(ValueError, match="open the dataset for recording"):
            edit.delete_episodes(root, [0], made)
        writer = _writer(tmp_path)
        spool.prune(root)
        writer.save_spooled(waiting)
        writer.close()
    assert edit.delete_episodes(root, [0], made).ok
    record = episodes.read(made)[0]
    assert (record["label"], record["note"]) == ("success", "clean")
    assert record["fields"] == {"object": "cup"}


def test_a_dataset_that_is_not_whole_is_refused(tmp_path, monkeypatch):
    """Not looked up on the Hub, as LeRobot does with one whose files are missing."""
    root = _dataset(tmp_path)
    monkeypatch.setattr(edit, "_copy", lambda *_: pytest.fail("LeRobot was called"))
    next((root / "videos").rglob("file-004.mp4")).unlink()
    for removed in (0, 4):
        with pytest.raises(ValueError, match="is not whole:\n  episode 4: .* missing"):
            edit.delete_episodes(root, [removed], tmp_path / "made")
    assert [path.name for path in tmp_path.iterdir()] == ["data"]


def test_an_episode_whose_video_is_too_long_can_be_deleted(tmp_path):
    root = _dataset(tmp_path)
    path = sorted((root / "meta" / "episodes").glob("*/*.parquet"))[1]
    table, name = pq.read_table(path), f"videos/{CAMERA}/to_timestamp"
    at = table.column_names.index(name)
    longer = pa.array([table[name][0].as_py() + 1.0], table.schema.field(name).type)
    pq.write_table(table.set_column(at, table.schema.field(name), longer), path)
    assert not check_dataset(root).ok
    with pytest.raises(ValueError, match="episode 1: .* 17 video frames for 7 rows"):
        edit.delete_episodes(root, [0], tmp_path / "made")
    assert edit.delete_episodes(root, [1], tmp_path / "made").ok


@pytest.mark.parametrize("error", [OSError, KeyboardInterrupt])
def test_nothing_is_left_when_it_fails_halfway(dataset, tmp_path, monkeypatch, error):
    import lerobot.datasets.dataset_tools as tools

    load, loaded = tools._load_episode_with_stats, []

    def fail_at_the_third(*args):
        loaded.append(args[1])
        if len(loaded) == 3:
            raise error("disk full")
        return load(*args)

    monkeypatch.setattr(tools, "_load_episode_with_stats", fail_at_the_third)
    (tmp_path / ".made.staging").mkdir()  # left by a run that was killed
    with pytest.raises(error):
        edit.delete_episodes(dataset, [0], tmp_path / "made")
    # LeRobot's writer still held two episodes to write when it failed
    gc.collect()
    assert list(tmp_path.iterdir()) == []


def test_one_row_episodes_that_lerobot_cannot_write_are_named(
    tmp_path, monkeypatch, capsys
):
    """It writes the statistics of ten episodes at a time, and those of a batch of one-row
    episodes have other types."""
    monkeypatch.setitem(globals(), "ROWS", (4,) * 11 + (1,))
    monkeypatch.setitem(globals(), "TASKS", ("pick",) * 12)
    cfg = _cfg(tmp_path)
    root, made = Path(cfg.output), tmp_path / "made"
    recorder = EpisodeRecorder(cfg, **cfg.recorder)
    for k in range(12):
        _record(recorder, k)
    recorder.close()
    assert check_dataset(root).ok
    before = _hashes(root)
    with pytest.raises(SystemExit) as refused:
        main(["delete-episodes", str(root), "0", "--output", str(made)])
    message = str(refused.value)
    assert "episodes with one row (11)" in message and len(message) < 300
    gc.collect()
    assert [path.name for path in tmp_path.iterdir()] == ["data"]
    assert _hashes(root) == before
    capsys.readouterr()
    main(["delete-episodes", str(root), "0", "11", "--output", str(made)])  # as it says
    assert "episodes: 10, frames: 40" in capsys.readouterr().out

    import lerobot.datasets.dataset_tools as tools

    def fail(*_, **__):
        raise ValueError("disk full")

    monkeypatch.setattr(tools, "delete_episodes", fail)
    with pytest.raises(ValueError, match="^disk full$"):
        edit.delete_episodes(root, [0], tmp_path / "again")


def test_the_schema_error_of_other_episodes_is_not_explained(
    dataset, tmp_path, monkeypatch
):
    import lerobot.datasets.dataset_tools as tools

    text = "Table schema does not match schema used to create file: \ntable:\n..."

    def fail(*_, **__):
        raise ValueError(text)

    monkeypatch.setattr(tools, "delete_episodes", fail)
    with pytest.raises(ValueError) as refused:
        edit.delete_episodes(dataset, [0], tmp_path / "made")
    assert str(refused.value) == text


@pytest.mark.parametrize("change", ["an episode", "a problem"])
def test_the_copy_is_dropped_when_it_is_not_the_whole_dataset(
    tmp_path, monkeypatch, change
):
    root = _dataset(tmp_path)
    copy = edit._copy

    def disturbed(source, removed, target):
        copy(source, removed, target)
        if change == "an episode":  # recorded into the source meanwhile
            info = json.loads((root / "meta/info.json").read_text())
            info["total_episodes"] += 1
            (root / "meta/info.json").write_text(json.dumps(info))
        else:
            next((target / "videos").rglob("file-004.mp4")).unlink()

    monkeypatch.setattr(edit, "_copy", disturbed)
    message = "changed while" if change == "an episode" else "is not whole and was"
    with pytest.raises(ValueError, match=message):
        edit.delete_episodes(root, [0], tmp_path / "made")
    assert [path.name for path in tmp_path.iterdir()] == ["data"]


# -- the command -----------------------------------------------------------------------


def test_the_command_writes_the_dataset_and_says_the_new_numbers(
    dataset, tmp_path, capsys
):
    made = tmp_path / "made"
    words = ["delete-episodes", str(dataset), "1", "3", "--output", str(made)]
    main([*words, "--reason", "dropped"])
    out = capsys.readouterr().out
    assert f"dataset: {made}\nepisodes: 4, frames: 23" in out
    assert "problems: none" in out
    assert "labels: 3 success, 1 failure, 0 not labelled" in out
    assert "renumbered: 0 -> 0, 2 -> 1, 4..5 -> 2..3" in out
    assert f"{dataset} is unchanged" in out
    assert manifest.read(made)["edited"][0]["reason"] == "dropped"
    with pytest.raises(SystemExit, match="error: .*made exists; give a new directory"):
        main(words)
    with pytest.raises(SystemExit) as refused:
        main(words[:4])  # the output is always named
    assert refused.value.code == 2 and "--output" in capsys.readouterr().err


def test_the_printed_swap_keeps_every_earlier_dataset(dataset, tmp_path, capsys):
    root = shutil.copytree(dataset, tmp_path / "my data")
    for _ in range(2):  # the second one finds the directory the first one kept
        capsys.readouterr()
        main(["delete-episodes", str(root), "0", "--output", str(tmp_path / "made")])
        swap = capsys.readouterr().out.splitlines()[-1]
        subprocess.run(swap, shell=True, check=True)
    held = {path.name: episodes.total(path) for path in tmp_path.iterdir()}
    assert held == {"my data": 4, "my data.before": 6, "my data.before2": 5}
    assert _hashes(tmp_path / "my data.before") == _hashes(dataset)


def test_the_command_line_takes_the_robot_before_the_episodes(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    rest = ["2", "5", "--output", "x"]
    assert _with_config(["delete-episodes", *rest]) == ["delete-episodes", *rest]
    assert _with_config(["delete-episodes", "rakuda2", *rest]) == [
        *("delete-episodes", "--config", "rakuda2", *rest)
    ]
    assert issubclass(ConfigError, ValueError)
    with pytest.raises(SystemExit, match="error: "):  # no robot and no dataset here
        main(["delete-episodes", *rest])
