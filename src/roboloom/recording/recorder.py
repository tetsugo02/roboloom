"""Causal frame alignment and LeRobotDataset writing.

Rows are finalized while the episode runs, so memory stays bounded:

- Row k covers [t_k, t_{k+1}) with t_k = t0 + k / dataset_fps.
- Observations for row k are those the recorder had received by t_k.
- `action[k]` joins, per follower, the first command it sent in [t_k, t_{k+1}). A
  follower that sent none fills its part with the target it held (its last state's
  `target`, else its position; zeros only without any state), so a policy does not
  learn a jump to zero; `action.meta.<follower>.valid`
  is 0 and `action.valid` (every follower sent one) is 0 for that row.
- A row is final once every follower's action stream has passed t_{k+1} (watermark),
  or `grace_ms` after t_{k+1} if a follower is silent.
- Without followers (a hand-held device, sensors only) the rows have no `action*`
  features, and a row is final once t_{k+1} has passed.

Samples no later row can select are dropped. The newest sample received before
`start` is kept as pre-roll so row 0 is not empty. A row without a fresh sample of a
source repeats that source's last valid one (`observation.meta.<source>.valid` is 0;
zeros only before its first sample), so a gap does not pull the statistics to zero.

Every saved episode is closed on disk at once (`recording.journal`): what `save`
reported is readable whatever happens to the process afterwards, and a save that fails
or is interrupted is undone instead of leaving half an episode.
"""

from __future__ import annotations

import contextlib
import json
import math
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from ..core.checks import whole
from ..core.protocol import Envelope
from ..errors import ConfigError
from . import episodes, journal, manifest, spool
from .first_row import check_first_row
from .hook_values import HookValues, hook_columns, hook_values_stream
from .metrics import summarize
from .schema import (
    FILTERED,
    INTERVENTION,
    META_FIELDS,
    features,
    observation_frame,
    records_filtered,
    records_intervention,
)
from .video import normalize_video_codec, video_encoder, video_keys

if TYPE_CHECKING:
    from ..config import RobotConfig

ACTION = "action"  # a follower node's output: the commands it actually sent


def action_stream(follower: str) -> str:
    """The recorder's input carrying `follower`'s ACTION output."""
    return f"{ACTION}_{follower}"


class SaveFailed(RuntimeError):
    """The episode could not be saved; the dataset is as before the save."""

    def __init__(self, *args: object, cause: str | None = None) -> None:
        super().__init__(*args)
        self.cause = cause


class EpisodeRecorder:
    def __init__(
        self,
        cfg: RobotConfig,
        dataset=None,
        grace_ms: float = 500,
        image_writer_threads: int = 4,
        streaming_encoding: bool = False,
        queue_s: float = 0.5,
        video_codec: str | None = None,
        background_save: bool = True,
        max_pending_saves: int = 2,
        min_free_gb: float = 10,
    ):  # queue_s: dora input queues, see runtime.flow; video_codec: recording.video
        if background_save and streaming_encoding:
            raise ConfigError("set background_save or streaming_encoding to false")
        self.cfg = cfg
        self.background_save = background_save
        self.max_pending_saves = max_pending_saves
        self.min_free_gb = min_free_gb
        self.spool: spool.EpisodeSpool | None = None
        self._spool_seq = 0
        self._spool_threads = image_writer_threads
        self.sources = cfg.sources
        self.followers = cfg.followers
        self.streams = {action_stream(name): name for name in self.followers}
        self.hook_values = {
            hook_values_stream(name): HookValues(
                columns, cfg.controllers[name].followers
            )
            for name, columns in hook_columns(cfg).items()
        }
        self.dataset: Any = dataset  # LeRobotDataset has no py.typed marker.
        # where `open_dataset` opened it; None for a dataset the caller passed in
        self.root: Path | None = None
        # episodes in the dataset; kept here because a failed save replaces `dataset`
        self.episodes = int(getattr(dataset, "num_episodes", 0) or 0)
        self.recovered = False  # opening it undid a save an earlier process left
        self.noted = False  # this run is listed in the dataset's manifest
        self.grace_ns = int(grace_ms * 1e6)
        self.writer_options = {
            "image_writer_threads": image_writer_threads,
            "streaming_encoding": streaming_encoding,
        }
        self.video_codec = normalize_video_codec(video_codec)
        self.period_ns = int(1e9 / cfg.dataset_fps)
        self.active = False
        self.stopped = False
        self.samples: dict[str, list[Envelope]] = self._empty()
        self.preroll: dict[str, Envelope] = {}
        # each source's last valid sample: what a row without a fresh one repeats
        self.last: dict[str, Envelope] = {}
        self.first: dict[str, Envelope] = {}  # `last` when the episode started
        self.t0_ns = 0
        self.end_ns = 0
        self.task = ""
        self.next_row = 0
        self.watermarks = {name: 0 for name in self.followers}
        self.write = True
        self._reset_stats()

    def _empty(self) -> dict[str, list[Envelope]]:
        return {s: [] for s in (*self.sources, *self.streams)}

    def _reset_stats(self) -> None:
        self.written = 0
        self.stats: dict[str, list[float]] = {"latency_ms": [], "queue_ms": []}
        self.intervals: dict[str, list[float]] = {name: [] for name in self.followers}
        self.missing = {key: 0 for key in self.sources}
        # rows where a follower sent no command (per follower), and where all did
        self.action_missing = {name: 0 for name in self.followers}
        self.action_rows = self.clamped = 0

    # -- episode lifecycle -------------------------------------------------

    def open_dataset(self) -> None:
        if self.dataset is not None:
            return
        LeRobotDataset = import_module(
            "lerobot.datasets.lerobot_dataset"
        ).LeRobotDataset

        cfg = self.cfg
        fps = whole(cfg.dataset_fps, "dataset_fps")  # a cfg built without parse_config
        root = Path(cfg.output).resolve()
        expected = features(cfg)
        new = not (root / "meta" / "info.json").exists()
        if not new:
            info = json.loads((root / "meta" / "info.json").read_text())
            defaults = import_module("lerobot.utils.constants").DEFAULT_FEATURES
            actual = {k: v for k, v in info["features"].items() if k not in defaults}
            differences = []
            for key in sorted(actual.keys() - expected.keys()):
                differences.append(f"removed feature: {key}")
            for key in sorted(expected.keys() - actual.keys()):
                differences.append(f"added feature: {key}")
            for name in sorted(expected.keys() & actual.keys()):
                for key, value in expected[name].items():
                    old = actual[name].get(key)
                    if key == "shape":
                        old, value = list(old), list(value)
                    if old != value:
                        differences.append(f"{name}.{key}: {old!r} -> {value!r}")
            for key, value in (("fps", fps), ("robot_type", cfg.robot)):
                if info.get(key) != value:
                    differences.append(f"{key}: {info.get(key)!r} -> {value!r}")
            signature = self._audio_signature()
            previous = manifest.read(root).get("audio")
            if signature and previous != signature:
                differences.append(
                    "audio processing settings differ or old metadata is missing"
                )
            if differences:
                raise ValueError(
                    f"existing dataset schema differs: {root}\n"
                    + "\n".join(differences)
                    + "\nSet another repo_id and output; existing data was not changed."
                )
            if isinstance(info["fps"], float) and video_keys(cfg):
                # equal to `fps` above, but no video can be written at a float rate
                raise ValueError(
                    f"the dataset's fps is written as a decimal, and its videos cannot "
                    f'be saved: change "fps": {info["fps"]} to "fps": {fps} in '
                    f"{root / 'meta' / 'info.json'}, then record again"
                )
            # a save an earlier process did not finish, and frames it left staged
            self.recovered = journal.recover(root) or self.recovered
            journal.clean(root)
            self.dataset = LeRobotDataset.resume(
                repo_id=cfg.repo_id,
                root=root,
                rgb_encoder=video_encoder(cfg, self.video_codec),
                **self.writer_options,
            )
        else:
            self.dataset = LeRobotDataset.create(
                repo_id=cfg.repo_id,
                fps=fps,
                features=expected,
                root=root,
                robot_type=cfg.robot,
                # LeRobot 0.6.1+ / 0.7.x preserves each feature dtype; this permits video
                # keys alongside image keys (and also accepts image-only schemas).
                use_videos=True,
                rgb_encoder=video_encoder(cfg, self.video_codec),
                **self.writer_options,
            )
        if self.root is None:
            self._spool_seq = spool.next_sequence(root)
        self.root = root
        self.episodes = int(self.dataset.num_episodes)
        manifest.create(root, cfg, self._audio_signature(), new)

    def _audio_signature(self) -> dict:
        return {
            name: source.signature(self.cfg.dataset_fps)
            for name, source in self.cfg.sensors.items()
            if hasattr(source, "signature")
        }

    def start(self, task: str, now_ns: int | None = None, write: bool = True) -> None:
        """Begin an episode. `write=False` keeps rows for `frames()` without a dataset (tests)."""
        if self.active or self.stopped:
            raise RuntimeError("finish or discard the previous episode first")
        if not task.strip():
            raise ValueError("task is required")
        if write:  # before anything is written: row 0 as it stands now
            check_first_row(self.cfg, self.preroll, spooled=self.background_save)
        if write and self.background_save:
            if self.root is None:
                raise RuntimeError("open the dataset before recording to a spool")
            image_keys = tuple(
                key
                for key, feature in features(self.cfg).items()
                if feature["dtype"] in ("video", "image")
            )
            self.spool = spool.EpisodeSpool(
                self.root, image_keys, self._spool_threads, start_at=self._spool_seq
            )
            self._spool_seq = self.spool.seq + 1
        elif write:
            self.open_dataset()
        self.write = write
        self.samples = self._empty()
        for source, msg in self.preroll.items():
            self.samples[source].append(msg)
        self.first = dict(self.preroll)
        self.last = dict(self.first)
        for values in self.hook_values.values():
            values.begin()
        self.task = task
        self.t0_ns = time.monotonic_ns() if now_ns is None else now_ns
        self.next_row = 0
        self._reset_stats()
        self.active = True

    def ingest(self, source: str, msg: Envelope) -> None:
        if source in self.hook_values:
            self.hook_values[source].ingest(msg)
            return
        if source not in self.samples:
            return
        if not msg.t_receive_ns:
            msg.t_receive_ns = time.monotonic_ns()
        follower = self.streams.get(source)
        if follower is not None:
            self.watermarks[follower] = max(self.watermarks[follower], msg.t_ready_ns)
        if not self.active:
            if follower is None:
                self.preroll[source] = msg
            return
        self.samples[source].append(msg)
        self.stats["latency_ms"].append((msg.t_receive_ns - msg.t_capture_ns) / 1e6)
        self.stats["queue_ms"].append((msg.t_receive_ns - msg.t_ready_ns) / 1e6)
        if source in self.intervals and msg.payload.get("tick_interval_ms", 0) > 0:
            self.intervals[source].append(msg.payload["tick_interval_ms"])

    def poll(self, now_ns: int | None = None) -> int:
        """Finalize every row whose interval has closed; return how many were written."""
        if not (self.active and self.write):
            return 0
        now = time.monotonic_ns() if now_ns is None else now_ns
        count = 0
        while True:
            end = self.t0_ns + (self.next_row + 1) * self.period_ns
            if not self.followers:
                if now < end:
                    return count
            elif min(self.watermarks.values()) < end and now < end + self.grace_ns:
                return count
            self._emit(self.next_row)
            count += 1

    def stop(self, now_ns: int | None = None) -> None:
        if not self.active:
            raise RuntimeError("no active episode")
        self.end_ns = time.monotonic_ns() if now_ns is None else now_ns
        if self.write:
            for k in range(self.next_row, self._row_count()):
                self._emit(k)
        self.active, self.stopped = False, True
        if self.spool is not None:
            try:
                self.spool.close()
            except (OSError, RuntimeError, ValueError):
                self.discard()
                raise

    def discard(self) -> None:
        if self.spool is not None:
            self.spool.discard()
            self.spool = None
        if (
            not self.background_save
            and self.dataset is not None
            and self.dataset.has_pending_frames()
        ):
            self.dataset.clear_episode_buffer()
        self.active = self.stopped = False
        self.samples = self._empty()
        for values in self.hook_values.values():
            values.clear()

    def enqueue(
        self,
        label: str | None = None,
        note: str | None = None,
        controllers: dict | None = None,
        fields: Mapping[str, episodes.Field | None] | None = None,
        requests: list[dict] | None = None,
    ) -> Path:
        """Accept a stopped episode for saving and release the recording state."""
        if not self.stopped:
            raise RuntimeError("stop the episode first")
        if not self.written:
            raise ValueError("empty episode")
        label = episodes.check_label(label)
        named = episodes.check_fields(fields)
        if self.spool is None:
            raise RuntimeError("background saving requires a spool")
        path = self.spool.mark_ready(
            {
                "task": self.task,
                "metrics": self.metrics(),
                "label": label,
                "note": note,
                "controllers": controllers,
                **({"fields": named} if named else {}),
                **({"requests": requests} if requests else {}),
            }
        )
        self.spool = None
        self.discard()
        self._reset_stats()
        return path

    def save_spooled(self, path: Path) -> dict:
        """Import one accepted episode on the saver thread."""
        root = self.root
        assert root is not None
        receipt = path / spool.COMMITTED
        try:
            entry = spool.metadata(path)
            if entry.get("ready") is not True:
                raise ValueError("the spooled episode is not ready")
            task, frames, metrics = entry["task"], entry["frames"], entry["metrics"]
            label = episodes.check_label(entry.get("label"))
            named = entry.get("fields")  # none in the spool of an earlier version
            self.open_dataset()
            for row in spool.rows(path, entry):
                self.dataset.add_frame(row)
            next_count = self.episodes + 1
            warning = {}
            try:
                self._save_closed(root, receipt=receipt)
            except Exception as exc:
                if not receipt.exists():
                    raise
                self.episodes = next_count
                warning = {
                    "note": f"episode {task!r} was saved, but a post-commit step failed "
                    f"({type(exc).__name__}: {exc})",
                    "level": "warn",
                }
            index = self.episodes - 1
            with contextlib.suppress(Exception):  # a note; the episode is saved
                episodes.saved(
                    root,
                    index,
                    task,
                    frames,
                    metrics,
                    label,
                    entry.get("note"),
                    entry.get("controllers"),
                    named,
                    entry.get("requests"),
                )
            return {
                "saved_frames": frames,
                "episodes": self.episodes,
                "index": index,
                "metrics": metrics,
                "label": label,
                "task": task,
                **({"fields": named} if named else {}),
                **warning,
            }
        except Exception as exc:
            if not receipt.exists() and self.dataset is not None:
                # An import can fail partway through a row, before has_pending_frames().
                # Abandon joins LeRobot's image writer before reopening cleans staging.
                with contextlib.suppress(Exception):
                    self.dataset.clear_episode_buffer(delete_images=False)
                self._drop(root, reset_recording=False)
            error = f"{type(exc).__name__}: {exc}"
            if not receipt.exists():
                with contextlib.suppress(Exception):  # leave the ready spool retryable
                    entry = spool.metadata(path)
                    entry.setdefault("failures", []).append(
                        {"error": error, "at": datetime.now(UTC).isoformat()}
                    )
                    journal.atomic_replace(
                        path / spool.METADATA, json.dumps(entry).encode()
                    )
            raise SaveFailed(
                f"the episode was not saved ({error}); it is kept in {path} and retried "
                "the next time the dataset is opened for recording; "
                "the episodes saved before it are intact",
                cause=error,
            ) from exc
        finally:
            if receipt.exists():
                with contextlib.suppress(OSError):  # a later startup can prune it
                    spool.remove(path)

    def save(
        self,
        label: str | None = None,
        note: str | None = None,
        controllers: dict | None = None,
        fields: Mapping[str, episodes.Field | None] | None = None,
        requests: list[dict] | None = None,
    ) -> int:
        """Write the stopped episode; returns its rows. Raises SaveFailed when it could
        not be written: the episode is dropped and the recorder is idle again.

        `label` ("success" / "failure"), `note`, `controllers` (what each controller
        reported when the episode ended), `fields` (`episodes.check_fields`) and
        `requests` (what hooks asked for, `runtime.hook_requests`) go into the episode's
        record (`recording.episodes`), next to its task and metrics."""
        if not self.stopped:
            raise RuntimeError("stop the episode first")
        if not self.written:
            raise ValueError("empty episode")
        label = episodes.check_label(label)  # before anything is written
        named = episodes.check_fields(fields)
        if self.background_save:
            raise RuntimeError("use enqueue to save an episode in background mode")
        if self.root is None:  # a dataset the caller passed in saves as it likes
            self.dataset.save_episode()
            self.episodes = int(
                getattr(self.dataset, "num_episodes", self.episodes + 1)
            )
        else:
            self._save_closed(self.root)
            with contextlib.suppress(Exception):  # a note; the episode is saved
                episodes.saved(
                    self.root,
                    self.episodes - 1,
                    self.task,
                    self.written,
                    self.metrics(),
                    label,
                    note,
                    controllers,
                    named,
                    requests,
                )
        count = self.written
        self.discard()
        return count

    def _save_closed(self, root: Path, *, receipt: Path | None = None) -> None:
        """Save the episode and close its files (`recording.journal`), or undo it."""
        journal.begin(root)
        try:
            self.dataset.save_episode()
            wrong = journal.video_mismatches(self.dataset)
            if wrong:
                raise ValueError("; ".join(wrong))
            closed = journal.checkpoint(self.dataset)
            if not closed:  # another LeRobot: its own way to close the files
                self.dataset.finalize()
        except BaseException as exc:
            if receipt is not None and isinstance(exc, Exception):
                raise  # save_spooled rolls back failures in both import and save
            self._drop(root, reset_recording=receipt is None)
            if not isinstance(exc, Exception):  # Ctrl-C, exit: as they are
                raise
            cause = f"{type(exc).__name__}: {exc}"
            raise SaveFailed(
                f"the episode was not saved and is dropped ({cause}); "
                "the episodes saved before it are intact",
                cause=cause,
            ) from exc
        if receipt is None:
            journal.commit(root)
        else:
            journal.commit(root, receipt)
        self.episodes = int(self.dataset.num_episodes)
        if not self.noted:  # only runs that saved something are listed
            with contextlib.suppress(Exception):  # a note; the episode is saved
                manifest.note_session(root, self.cfg, self.episodes - 1)
            self.noted = True
        if not closed:
            self.dataset = None
            if receipt is None:
                self.open_dataset()

    def _drop(self, root: Path, *, reset_recording: bool = True) -> None:
        """After a failed save: the dataset as it was before it, opened again."""
        failed, self.dataset = self.dataset, None
        if reset_recording:
            self.active = self.stopped = False
            self.samples = self._empty()
        journal.abandon(failed)
        # still failing (e.g. the disk is full): the next `start` opens and recovers it
        with contextlib.suppress(Exception):
            journal.recover(root)
            self.open_dataset()

    def close(self) -> None:
        if self.dataset is not None:
            with contextlib.suppress(Exception):  # an unsaved episode is dropped
                if self.dataset.has_pending_frames():
                    self.dataset.clear_episode_buffer()
            self.dataset.finalize()

    # -- rows ---------------------------------------------------------------

    def _row_count(self) -> int:
        return max(0, math.ceil((self.end_ns - self.t0_ns) / self.period_ns))

    def _emit(self, k: int) -> None:
        t_ns = self.t0_ns + k * self.period_ns
        row = self._frame(t_ns, t_ns + self.period_ns)
        for key in self.sources:
            # int(): numpy bools would make the counters numpy ints, which JSON rejects
            self.missing[key] += int(row[f"observation.meta.{key}.valid"][0] == 0)
        if self.followers:
            self.action_rows += int(row["action.valid"][0] == 1)
            self.clamped += int(row["action.clamped"][0] == 1)
        for name in self.followers:
            self.action_missing[name] += int(row[f"action.meta.{name}.valid"][0] == 0)
        if self.write:
            if self.spool is not None:
                self.spool.add(row)
            else:
                self.dataset.add_frame(row)
        self.written += 1
        self.next_row = k + 1
        self._prune(t_ns + self.period_ns)

    def _prune(self, next_ns: int) -> None:
        """Drop samples no row at or after `next_ns` can select."""
        for values in self.hook_values.values():
            values.prune()
        for source, items in self.samples.items():
            if source in self.streams:
                self.samples[source] = [
                    x
                    for x in items
                    if x.payload.get("valid")
                    and x.payload.get("t_sent_ns", 0) >= next_ns
                ]
                continue
            keep = 0
            for i, s in enumerate(items):
                if s.t_ready_ns <= next_ns and s.t_receive_ns <= next_ns:
                    keep = i
            del items[:keep]

    def _selected(self, source: str, t_ns: int) -> Envelope | None:
        age_limit = self.cfg.max_age_ms[source] * 1e6
        eligible = [
            s
            for s in self.samples[source]
            if s.t_ready_ns <= t_ns
            and s.t_receive_ns <= t_ns
            and 0 <= t_ns - s.t_capture_ns <= age_limit
        ]
        return max(eligible, key=lambda s: (s.t_ready_ns, s.seq)) if eligible else None

    def _frame(self, t_ns: int, next_ns: int) -> dict:
        frame: dict[str, Any] = {"task": self.task}
        selected = {name: self._selected(name, t_ns) for name in self.sources}
        for name, msg in selected.items():
            values = {
                "valid": float(msg is not None),
                "capture_age_ms": (t_ns - msg.t_capture_ns) / 1e6 if msg else 0.0,
                "ready_age_ms": (t_ns - msg.t_ready_ns) / 1e6 if msg else 0.0,
                "seq": msg.seq if msg else -1,
                "capture_ns": msg.t_capture_ns if msg else 0,
                "ready_ns": msg.t_ready_ns if msg else 0,
                "receive_ns": msg.t_receive_ns if msg else 0,
            }
            for key, dtype in META_FIELDS:
                frame[f"observation.meta.{name}.{key}"] = np.asarray(
                    [values[key]], dtype=dtype
                )
        # a source without a fresh sample repeats its last valid one (valid stays 0)
        self.last.update({n: m for n, m in selected.items() if m is not None})
        shown = {name: msg or self.last.get(name) for name, msg in selected.items()}
        frame.update(observation_frame(self.sources, shown, self.cfg.dataset_fps))
        if not self.followers:
            return frame
        parts, all_valid, any_clamped = [], True, False
        intervened = False
        filtered = False
        commands: dict[str, int] = {}  # by follower, the one this row records
        for name, follower in self.followers.items():
            actions = [
                x
                for x in self.samples[action_stream(name)]
                if x.payload.get("valid")
                and t_ns <= x.payload.get("t_sent_ns", 0) < next_ns
            ]
            action = (
                min(actions, key=lambda x: x.payload["t_sent_ns"]) if actions else None
            )
            if action is not None:
                parts.append(action.payload["positions"])
                commands[name] = action.payload["command_seq"]
            else:  # the target it held (else where it was): what it actually did
                state = shown.get(name)
                held = (
                    state.payload.get("target") or state.payload.get("positions")
                    if state is not None
                    else None
                )
                parts.append(held or [0.0] * len(follower.joint_names))
            filtered |= any(bool(x.payload.get("filtered")) for x in actions)
            clamped = bool(action and action.payload.get("clamped"))
            intervened |= bool(action and action.payload.get("intervention"))
            all_valid &= action is not None
            any_clamped |= clamped
            meta = {
                "valid": float(action is not None),
                "clamped": float(clamped),
                "seq": action.payload["command_seq"] if action else -1,
                "sent_ns": action.payload["t_sent_ns"] if action else 0,
            }
            for key, value in meta.items():
                kind = np.float32 if key in ("valid", "clamped") else np.int64
                frame[f"action.meta.{name}.{key}"] = np.asarray([value], dtype=kind)
        frame["action"] = np.asarray(
            [x for part in parts for x in part], dtype=np.float32
        )
        frame["action.valid"] = np.asarray([float(all_valid)], dtype=np.float32)
        frame["action.clamped"] = np.asarray([float(any_clamped)], dtype=np.float32)
        if records_intervention(self.cfg):
            frame[INTERVENTION] = np.asarray([float(intervened)], dtype=np.float32)
        if records_filtered(self.cfg):
            frame[FILTERED] = np.asarray([float(filtered)], dtype=np.float32)
        for notes in self.hook_values.values():
            frame.update(notes.row(commands))
        return frame

    def frames(self) -> list[dict]:
        """All rows of a stopped episode recorded with `write=False` (no pruning has happened)."""
        if not self.stopped:
            raise RuntimeError("stop the episode first")
        self.last = dict(self.first)
        for values in self.hook_values.values():
            values.begin()
        return [
            self._frame(
                self.t0_ns + i * self.period_ns, self.t0_ns + (i + 1) * self.period_ns
            )
            for i in range(self._row_count())
        ]

    def metrics(self) -> dict:
        rows = max(self.written, 1)
        out = {
            "rows": self.written,
            "control_interval_ms": {
                name: summarize(values) for name, values in self.intervals.items()
            },
            "latency_ms": summarize(self.stats["latency_ms"]),
            "queue_ms": summarize(self.stats["queue_ms"]),
            "missing_rate": {key: value / rows for key, value in self.missing.items()},
            "action_valid_rate": self.action_rows / rows,
            "action_missing_rate": {
                name: value / rows for name, value in self.action_missing.items()
            },
            "clamped_rate": self.clamped / rows,
        }
        if not self.followers:  # no action recorded: nothing to rate
            for key in ("action_valid_rate", "action_missing_rate", "clamped_rate"):
                del out[key]
        return out
