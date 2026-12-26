"""A policy and its hooks on a recorded episode (`roboloom check-policy`), without a robot.

The rows of the episode go, in order, through the policy controller of the configuration
(`controllers.policy.PolicyController`): the observation history, the chunks, `hold`, the
hooks, the interpolation and the speed limit are those of a real run. No device is
opened and no dataflow is started; the policy and its hooks run in this process, in a
temporary working directory (a node has one too, so a relative path fails here as well).

It is open loop: the followers do what was recorded, whatever the policy says. The clock
is the recording's and stands still during an inference, so a slow policy is not late
here (its times are measured). What reads the computer's clock instead of `ctx.t_ns` or
`observation["timing"]` sees the check's own speed. Each action starts from the target
the followers held in the recording, which is also what `history["action"]` and a hook's
`held` and `previous` show. `FollowerSafety` (joint limits, jumps) belongs to the
follower and does not run. What a hook tells the operator or asks the session for is kept
and printed, and nothing else happens: the episode goes on under the policy.
"""

from __future__ import annotations

import contextlib
import json
import logging
import tempfile
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import numpy as np

from ..controllers.policy import PolicyController
from ..controllers.policy_swap import retire
from ..core.protocol import Envelope
from ..core.source import Features, Recordable
from ..errors import ConfigError
from ..hooks.link import COMMANDS
from ..recording.schema import (
    INTERVENTION,
    joined_parts,
    observation_features,
    state_names,
)

if TYPE_CHECKING:
    from ..config import RobotConfig
    from ..hooks import StepContext
    from ..robots.base import Follower

log = logging.getLogger(__name__)

OPEN_LOOP = "open loop: the policy's actions do not change the next observation"
STATE, ACTION = "observation.state", "action"
IMAGES = ("image", "video")  # one feature, stored in two ways
VECTORS = ("policy", "filtered", "command", "recorded")
ROWS_FILE = "rows.parquet"
MAX_RANGES = 12  # of changed rows, in the summary
MAX_REQUESTS = 12  # of what the hooks sent, in the summary


@dataclass
class PolicyCheck:
    """What `check_policy` found.

    Attributes:
        policy: The policy that ran: its factory, or its server's address.
        dataset: The dataset directory.
        episode: The episode's index.
        task: The episode's recorded task, which the policy was given.
        frames: The rows of the episode.
        fps: The rows per second.
        rate_hz: The actions per second (`rate_hz` of the policy controller).
        names: The action's entries (`<follower>.<joint>`), the order of every vector.
        units: The unit of each entry.
        hold: The entries the policy leaves alone.
        rows: One mapping per action, with the columns of `rows.parquet`: `row`, `t_s`,
            `chunk`, `infer_ms` (None where the action came from the queue), `policy`,
            `filtered`, `command`, `recorded`, `changed` and `intervention`.
        hooks: One mapping per hook: `name`, `changed`, `errors`, `over`, `max_ms`,
            `last_error` and `notes`.
        requests: One mapping per message of a hook (`notify`, `request`), none of which
            did anything: `row` (where the recording was), `hook`, `command` ("notify",
            "teleop" or "stop"), `text` (what it said, or the reason), `level` and
            `allowed` (whether `requests:` in the YAML allows it). As in a run, a hook
            that goes on asking for the same counts once.
        waiting: Why no command was sent -> for how many seconds.
        notes: What to know about the dataset.
        error: What ended the check early, else "".
    """

    policy: str
    dataset: Path
    episode: int
    task: str
    frames: int
    fps: float
    rate_hz: float
    names: tuple[str, ...]
    units: tuple[str, ...]
    hold: tuple[str, ...] = ()
    rows: list[dict[str, Any]] = field(default_factory=list)
    hooks: list[dict[str, Any]] = field(default_factory=list)
    waiting: dict[str, float] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    error: str = ""
    requests: list[dict[str, Any]] = field(default_factory=list)

    def column(self, key: str) -> np.ndarray:
        """One column of `rows` as an array: `[N, n]` for the vectors, else `[N]` (None
        becomes NaN)."""
        values = [row[key] for row in self.rows]
        shape = (len(values), len(self.names)) if key in VECTORS else (len(values),)
        return np.array(values, dtype=float).reshape(shape)

    def write(self, directory: str | Path) -> Path:
        """Write `rows.parquet` (replacing an older one); returns its path. The file's
        metadata has `names` and `units`."""
        import pyarrow as pa
        import pyarrow.parquet as pq

        vector = pa.list_(pa.float64())
        schema = pa.schema(
            [
                ("row", pa.int64()),
                ("t_s", pa.float64()),
                ("chunk", pa.int64()),
                ("infer_ms", pa.float64()),
                *((key, vector) for key in VECTORS),
                ("changed", pa.bool_()),
                ("intervention", pa.bool_()),
            ],
            metadata={
                "names": json.dumps(self.names),
                "units": json.dumps(self.units),
            },
        )
        path = Path(directory) / ROWS_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        pq.write_table(pa.Table.from_pylist(self.rows, schema=schema), path)
        return path

    def describe(self) -> str:
        """The summary `roboloom check-policy` prints."""
        lines = [
            f"policy: {self.policy}",
            (
                f"episode {self.episode} of {self.dataset}: {self.frames} rows, "
                f"{self.fps:g} fps, task {self.task!r}"
            ),
            f"actions: {len(self.rows)} at {self.rate_hz:g} Hz",
            OPEN_LOOP,
        ]
        times = [r["infer_ms"] for r in self.rows if r["infer_ms"] is not None]
        if times:
            p50, p95, most = np.percentile(times, [50, 95, 100])
            lines.append(
                f"inference: {len(times)} calls, p50 {p50:.1f} ms, p95 {p95:.1f} ms, "
                f"max {most:.1f} ms (first {times[0]:.1f} ms; "
                f"one action lasts {1000 / self.rate_hz:.1f} ms)"
            )
        if self.hooks:
            changed = [r["row"] for r in self.rows if r["changed"]]
            lines.append(
                f"hooks changed {len(changed)} of {len(self.rows)} actions"
                + (f" (rows {_ranges(changed)})" if changed else "")
            )
        for hook in self.hooks:
            lines.append(
                f"  {hook['name']}: changed {hook['changed']}, {hook['errors']} errors, "
                f"max {hook['max_ms']:.1f} ms"
                + (f", last error: {hook['last_error']}" if hook["errors"] else "")
            )
        lines += self._requests()
        lines += [f"no command for {s:.2f} s: {why}" for why, s in self.waiting.items()]
        lines += [f"note: {note}" for note in self.notes]
        if self.rows:
            lines += self._errors()
        if self.error:
            lines.append(f"stopped early: {self.error}")
        return "\n".join(lines)

    def _requests(self) -> list[str]:
        if not self.requests:
            return []
        lines = ["what the hooks said and asked for (nothing was done):"]
        for asked in self.requests[:MAX_REQUESTS]:
            text, command = asked["text"], asked["command"]
            if command != "notify":
                text = f"asks for {command}" + (f" ({text})" if text else "")
                if not asked["allowed"]:
                    text += "; requests: in the YAML does not allow it"
            elif asked["level"] != "info":
                text = f"[{asked['level']}] {text}"
            lines.append(f"  row {asked['row']}, {asked['hook']}: {text}")
        if (more := len(self.requests) - MAX_REQUESTS) > 0:
            lines.append(f"  ... and {more} more")
        return lines

    def _errors(self) -> list[str]:
        """Per joint, how far the policy and the command are from the recorded action."""
        recorded = self.column("recorded")
        apart = {
            key: np.abs(self.column(key) - recorded) for key in ("policy", "command")
        }
        width = max(len("joint"), *(len(name) for name in self.names))
        lines = [
            "difference from the recorded action (mean, max):",
            f"  {'joint':<{width}}  {'policy':>19}  {'command':>19}  unit",
        ]
        for i, (name, unit) in enumerate(zip(self.names, self.units, strict=True)):
            cells = [
                "hold"
                if key == "policy" and name in self.hold
                else f"{values[:, i].mean():9.4g} {values[:, i].max():9.4g}"
                for key, values in apart.items()
            ]
            lines.append(f"  {name:<{width}}  {cells[0]:>19}  {cells[1]:>19}  {unit}")
        return lines


def _ranges(rows: Iterable[int]) -> str:
    """`3-11, 20, 31-40` of ascending row numbers (repeated ones count once)."""
    out: list[list[int]] = []
    for row in dict.fromkeys(rows):
        if out and row == out[-1][1] + 1:
            out[-1][1] = row
        else:
            out.append([row, row])
    shown = [f"{a}" if a == b else f"{a}-{b}" for a, b in out[:MAX_RANGES]]
    return ", ".join(shown) + (", ..." if len(out) > MAX_RANGES else "")


class _Episode:
    """The recorded values of one episode. Images are decoded when they are asked for."""

    def __init__(self, root: Path, episode: int, observed: Features):
        try:
            from lerobot.datasets import LeRobotDataset
        except ImportError as exc:
            raise ConfigError(
                f"reading a dataset needs lerobot ({exc}); install roboloom with the "
                "record extra"
            ) from exc
        try:
            self.dataset = LeRobotDataset(
                f"local/{root.name}", root=root, episodes=[episode]
            )
        except Exception as exc:
            raise ConfigError(
                f"{root}: episode {episode} cannot be read ({type(exc).__name__}: "
                f"{exc}); `roboloom check-dataset {root}` says what is wrong"
            ) from exc
        table = self.dataset.hf_dataset
        # without the images: a row that has them is decoded as a whole
        kinds = {k: f["dtype"] for k, f in self.dataset.meta.features.items()}
        keep = [k for k in table.column_names if kinds.get(k) not in IMAGES]
        columns = table.select_columns(keep).with_format("numpy")[:]
        self.order = np.argsort(columns["index"], kind="stable")
        self.columns = {key: values[self.order] for key, values in columns.items()}
        self.observed = observed
        self.item = lru_cache(maxsize=4)(self._item)
        self.frames = len(self.order)
        self.task = str(self.item(0)["task"])

    def _item(self, row: int) -> dict[str, Any]:
        return self.dataset[int(self.order[row])]

    def value(self, key: str, row: int) -> np.ndarray:
        """What `infer` got for `key` when this row was recorded."""
        feature = self.observed[key]
        if feature["dtype"] not in IMAGES:
            value = np.asarray(self.columns[key][row], dtype=feature["dtype"])
            return value.reshape(tuple(feature["shape"]))
        image = np.moveaxis(np.asarray(self.item(row)[key]), 0, -1)  # to [h, w, 3]
        if image.dtype != np.uint8:  # LeRobot returns 0..1
            image = np.rint(image * 255).astype(np.uint8)
        return image

    def scalar(self, key: str) -> np.ndarray | None:
        """A column with one value per row; None when the dataset has none."""
        values = self.columns.get(key)
        return None if values is None else np.asarray(values, dtype=float).ravel()


class _Recorded:
    """A follower or an observed source whose frames are the recorded ones: its message
    names the row (`payload["row"]`). Everything else is that of the source."""

    def __init__(self, source: Recordable):
        self._source = source
        self.episode: _Episode | None = None  # set once the policy is loaded
        self.parts: dict[str, slice] = {}  # its entries of the joined features

    def __getattr__(self, name: str) -> Any:
        return getattr(self._source, name)

    def _values(self, msg: Envelope | None, keys: Iterable[str]) -> dict[str, Any]:
        assert msg is not None and self.episode is not None
        return {key: self.episode.value(key, msg.payload["row"]) for key in keys}

    def frame(self, msg: Envelope | None, dataset_fps: float) -> dict[str, Any]:
        return self._values(msg, self._source.features(dataset_fps))

    def joined_frame(
        self, msg: Envelope | None, dataset_fps: float
    ) -> dict[str, np.ndarray]:
        return {k: v[self.parts[k]] for k, v in self._values(msg, self.parts).items()}


def _controller(
    cfg: RobotConfig,
) -> tuple[PolicyController, dict[str, _Recorded]]:
    """A policy controller like the one of `cfg`, over the recorded sources."""
    from ..config import _bind_teleop

    made = [c for c in cfg.controllers.values() if isinstance(c, PolicyController)]
    if not made:
        raise ConfigError(f"{cfg.path} has no `type: policy` controller")
    (given,) = made
    if given.inference != "sync":
        raise ConfigError(
            f"controllers.{given.name}: check-policy cannot run inference: "
            f"{given.inference} (the recording does not go on while the policy "
            "computes); set inference: sync for the check"
        )
    followers = {name: _Recorded(f) for name, f in given.followers.items()}
    sources = {name: _Recorded(s) for name, s in given.sources.items()}
    controller = type(given)(
        given.name, given.cfg, None, cast("dict[str, Follower]", followers)
    )
    controller.bind(
        cast("dict[str, Recordable]", sources), cfg.dataset_fps, given.max_age_ms
    )
    if given.teleop:  # not used here, but hooks may ask for it
        _bind_teleop(given.name, controller, cfg.inputs, controller.followers)
    recorded = {**followers, **sources}
    for key, parts in joined_parts(
        cast("dict[str, Recordable]", recorded), cfg.dataset_fps
    ).items():
        start = 0
        for name, part in parts:
            recorded[name].parts[key] = slice(start, start + len(part.names))
            start += len(part.names)
    return controller, recorded


def _difference(recorded: Mapping[str, Any], configured: Mapping[str, Any]) -> str:
    """How a feature of the dataset differs from the configuration's; "" when it fits."""
    image = configured["dtype"] in IMAGES
    for what in ("dtype", "shape", "names"):
        old, new = recorded.get(what), configured[what]
        if what == "dtype":
            same = old == new or (image and old in IMAGES)
        elif what == "names" and (image or not old or not new):
            continue  # a dataset may leave them out; the shape is checked
        else:
            old, new = list(old or ()), list(new)
            same = old == new
        if not same:
            return f"recorded {what} {old}, the configuration has {new}"
    return ""


def _check_dataset(root: Path, episode: int, controller: PolicyController) -> dict:
    """The dataset's `info.json`; refused when it does not have the episode or records
    something else than the configuration observes and commands."""
    path = root / "meta" / "info.json"
    if not path.is_file():
        raise ConfigError(f"{root}: not a LeRobot dataset (no meta/info.json)")
    info = json.loads(path.read_text())
    total = int(info["total_episodes"])
    if not 0 <= episode < total:
        there = f"0 to {total - 1}" if total else "none"
        raise ConfigError(f"{root}: no episode {episode} (it has {there})")
    sources = {**controller.followers, **controller.sources}
    names = state_names(controller.followers)
    expected = observation_features(sources, controller.dataset_fps)
    expected[ACTION] = {"dtype": "float32", "shape": (len(names),), "names": names}
    problems = []
    for key, feature in expected.items():
        there = info["features"].get(key)
        problem = "it is not recorded" if there is None else _difference(there, feature)
        if problem:
            problems.append(f"{key}: {problem}")
    if not problems and not set(names) <= set(info["features"][STATE]["names"] or ()):
        problems.append(f"{STATE} does not name every joint of the followers")
    if problems:
        raise ConfigError(
            f"{root} does not fit what controllers.{controller.name} observes and "
            "commands:\n  " + "\n  ".join(problems)
        )
    return info


def _warn_hooks(hooks: Sequence[str]) -> None:
    if hooks:
        log.warning(
            "hooks run as on the robot and may write their own logs and files; give "
            "them other paths for a check if those matter: %s",
            ", ".join(hooks),
        )


def _offered(controller: PolicyController) -> list[str]:
    """The names of the hooks the policy brought (`Policy.hooks()`)."""
    entries, chain = controller.hook_entries, controller.hooks.entries
    slot = next((i for i, e in enumerate(entries) if e.factory is None), 0)
    count = len(chain) - sum(e.factory is not None for e in entries)
    return [e.bound.name for e in chain[slot : slot + count]]


class _Trace:
    """What the controller does with each action, read from its queue and its hooks."""

    def __init__(self, controller: PolicyController):
        self.taken: dict[str, Any] | None = None  # the action of this tick
        self.chunk: list[np.ndarray] = []
        self.infer_ms: float | None = None
        self._queue, self._run = controller._queue, controller.hooks.run
        self.queue = controller.queue
        controller._queue = self._queued  # type: ignore[method-assign]
        controller.hooks.run = self._hooked  # type: ignore[method-assign]

    def _queued(self, output: Any, ms: float, skip: int = 0) -> None:
        self._queue(output, ms, skip)
        self.chunk, self.infer_ms = list(self.queue), ms

    def _hooked(self, action: np.ndarray, ctx: StepContext) -> np.ndarray:
        assert ctx.chunk is not None
        filtered = self._run(action, ctx)
        self.taken = {
            "chunk": ctx.chunk.id,
            "infer_ms": self.infer_ms,
            # as the policy returned it; `action` has the held targets in it
            "policy": self.chunk[ctx.chunk.position].tolist(),
            "filtered": filtered.tolist(),
            "changed": bool(np.any(filtered != action)),
        }
        self.infer_ms = None
        return filtered


def check_policy(
    cfg: RobotConfig,
    dataset: str | Path,
    episode: int,
    policy: str | None = None,
    policy_kwargs: dict | None = None,
) -> PolicyCheck:
    """Give a recorded episode to the policy of `cfg` and its hooks, in the order and
    with the processing of a real run, and compare what they command with what was
    recorded. No device is opened and no dataflow is started.

    `policy` and `policy_kwargs` replace the configured `factory` and `kwargs`, as in
    `Session.launch`. The dataset must record what the policy controller observes and
    commands, with the same shapes and names; `inference: async` is refused
    (`ConfigError`). An exception of the policy while the episode runs ends the check
    and is in the result's `error`; one while it is loaded is raised.

    The hooks run for real: a hook that writes files writes them. Their episode events
    have the recorded episode's index, and a temporary directory as `dataset_root`. The
    process works in that directory until the check returns."""
    if policy_kwargs is not None and not isinstance(policy_kwargs, dict):
        raise ConfigError(
            f"policy_kwargs: expected a mapping (a JSON object), not {policy_kwargs!r}"
        )
    root = Path(dataset).expanduser().resolve()
    controller, recorded = _controller(cfg)
    info = _check_dataset(root, episode, controller)
    factories = [e for e in controller.hook_entries if e.factory is not None]
    _warn_hooks(
        [f"{e.name} ({e.factory})" if e.name else str(e.factory) for e in factories]
    )
    with (
        tempfile.TemporaryDirectory(prefix="roboloom-check-") as directory,
        contextlib.chdir(directory),
    ):
        controller.dataset_root = directory
        try:
            # before LeRobot is imported: a policy may have to patch it first
            controller.load(policy, policy_kwargs)
            _warn_hooks(_offered(controller))
            observed = observation_features(
                {**controller.followers, **controller.sources}, controller.dataset_fps
            )
            rows = _Episode(root, episode, observed)
            for source in recorded.values():
                source.episode = rows
            server = controller.provenance.get("server")
            result = PolicyCheck(
                policy=str(
                    f"server {cast(dict, server)['address']}"
                    if server
                    else controller.provenance["factory"]
                ),
                dataset=root,
                episode=episode,
                task=rows.task,
                frames=rows.frames,
                fps=float(info["fps"]),
                rate_hz=controller.rate_hz,
                names=tuple(controller.names),
                units=controller.spec().units,
                hold=controller.hold,
            )
            if result.fps != cfg.dataset_fps:
                result.notes.append(
                    f"the dataset has {result.fps:g} fps; the policy is told the "
                    f"configuration's dataset_fps, {cfg.dataset_fps:g}"
                )
            _run(controller, rows, result)
        finally:
            controller.stop("interrupted")  # nothing when the episode has ended
            retire(controller.policy, controller.hooks)
    # after `retire`: a hook handles its last events on a thread of its own
    _keep_requests(controller, result, result.rows[-1]["row"] if result.rows else 0)
    for name, stats in controller.hooks.summaries().items():
        result.hooks.append({"name": name, **stats})
    return result


def _keep_requests(controller: PolicyController, result: PolicyCheck, row: int) -> None:
    """Keep what the hooks have sent by `row`. The session would answer a request once
    until the control changes, which it never does here."""
    asked = {(kept["hook"], kept["command"]) for kept in result.requests}
    for message in controller.outbox.take():
        key = message["hook"], message["command"]
        if message["command"] == "record":  # a run keeps only an episode hook's
            continue
        if message["command"] in COMMANDS and key in asked:
            continue
        asked.add(key)
        result.requests.append(
            {
                "row": row,
                **{k: message[k] for k in ("hook", "command", "text", "level")},
                "allowed": message.get("allowed", True),
            }
        )


def _run(controller: PolicyController, rows: _Episode, result: PolicyCheck) -> None:
    """Tick the controller over the episode, on the recording's clock."""
    feed = _Feed(controller, rows, result)
    trace = _Trace(controller)
    waiting: Counter[str] = Counter()
    per_tick = result.fps / controller.command_hz  # rows
    tick = row = 0
    # how often a hook says the same counts in the recording's time, too
    controller.outbox.clock = lambda: feed.now(tick / controller.command_hz)
    place = "start"
    try:
        controller.start(result.task, result.episode)
        while True:
            at = tick * per_tick
            new = controller.interpolator.needs_new_action()
            if new and at > rows.frames - 1e-6:
                break  # the last action's interpolation ends after the last row
            row = min(int(at + 1e-6), rows.frames - 1)
            place = f"row {row}"
            t_s = tick / controller.command_hz
            if new:
                # the last target recorded before now: a row's action is sent in the row
                feed.follow(row if at - row > 1e-6 else row - 1)
            feed.observe(row, t_s)
            if new:
                feed.decode(row)
            trace.taken = None
            sent = controller.tick(feed.now(t_s))
            _keep_requests(controller, result, row)
            if not controller.running:  # a hook with `on_error: fail`
                break
            # the recording waits for `infer`: no sample got old meanwhile
            controller._sync_blocks.clear()
            if trace.taken is not None:
                result.rows.append(
                    {
                        "row": row,
                        "t_s": t_s,
                        **trace.taken,
                        "command": [],
                        "recorded": feed.actions[row].tolist(),
                        "intervention": feed.intervention(row),
                    }
                )
            if sent:
                feed.sent(sent)
                result.rows[-1]["command"] = [
                    x for name in controller.followers for x in feed.targets[name]
                ]
            else:
                why = f": {controller.error}" if controller.error else ""
                waiting[f"{controller.state}{why}"] += 1
            tick += 1
    except Exception as exc:  # as in the node: a bad policy output stops the episode
        log.exception("the policy stopped the episode")
        controller.fail(f"{type(exc).__name__}: {exc}")
    _keep_requests(controller, result, row)
    if controller.running:
        controller.stop("stopped")
    else:
        result.error = f"{place}: {controller.error}"
    result.waiting = {
        why: count / controller.command_hz for why, count in waiting.items()
    }
    if not result.rows and not result.error:
        result.error = f"no action ({', '.join(waiting)})"


class _Feed:
    """The recorded episode as the messages the controller gets on its clock."""

    def __init__(
        self, controller: PolicyController, rows: _Episode, result: PolicyCheck
    ):
        self.controller, self.rows, self.fps = controller, rows, result.fps
        joints = list(rows.dataset.meta.features[STATE]["names"])
        self.states = {
            name: rows.columns[STATE][
                :, [joints.index(f"{name}.{j}") for j in f.joint_names]
            ]
            for name, f in controller.followers.items()
        }
        self.actions = np.asarray(rows.columns[ACTION], dtype=float)
        self.targets: dict[str, list[float]] = {}
        marks = rows.scalar(INTERVENTION)
        self.intervention: Callable[[int], bool | None] = (
            (lambda row: None) if marks is None else (lambda row: bool(marks[row]))
        )
        # per source, how old its sample was in each row and the last row with a new one
        self.ages: dict[str, np.ndarray] = {}
        self.fresh: dict[str, np.ndarray] = {}
        for name in (*controller.followers, *controller.sources):
            age = rows.scalar(f"observation.meta.{name}.capture_age_ms")
            valid = rows.scalar(f"observation.meta.{name}.valid")
            if age is None or valid is None:
                result.notes.append(
                    f"the dataset has no observation.meta.{name}.*: its samples count "
                    "as fresh"
                )
                age, valid = np.zeros(rows.frames), np.ones(rows.frames)
            self.ages[name] = age
            index = np.where(valid > 0, np.arange(rows.frames), -1)
            self.fresh[name] = np.maximum.accumulate(index)
        # commands are stamped with this clock and checked against the real one: it must
        # stay in the past, also at the end of the last action
        length_s = rows.frames / result.fps + 1 / controller.rate_hz
        self.start_ns = time.monotonic_ns() - int((length_s + 1) * 1e9)

    def now(self, t_s: float) -> int:
        return self.start_ns + round(t_s * 1e9)

    def follow(self, row: int) -> None:
        """The followers hold the action recorded in `row` (before the first one: where
        they are), and so does what the controller remembers of its last command."""
        self.controller.executed = None
        self.controller.last_commands = {}
        start = 0
        for name, states in self.states.items():
            stop = start + states.shape[1]
            values = states[0] if row < 0 else self.actions[row, start:stop]
            self.targets[name] = values.tolist()
            start = stop

    def sent(self, commands: Mapping[str, Envelope]) -> None:
        """Until the next action the followers hold what the controller sent."""
        for name, command in commands.items():
            self.targets[name] = list(command.payload["positions"])

    def observe(self, row: int, t_s: float) -> None:
        """The newest sample of every source. In a row that got a new one it is as old
        as in the recording; without one it is the last, which gets older."""
        now = self.now(t_s)
        for name, fresh in self.fresh.items():
            last = int(fresh[row])
            if last < 0:  # nothing had arrived yet
                continue
            taken = now if last == row else self.now(last / self.fps)
            payload: dict[str, Any] = {"row": last}
            if name in self.states:
                payload |= {
                    "positions": self.states[name][last].tolist(),
                    "target": self.targets[name],
                    "mode": "ACTIVE",
                }
            capture = taken - round(self.ages[name][last] * 1e6)
            self.controller.observe(
                name, Envelope("recorded", name, "", row, capture, now, payload)
            )

    def decode(self, row: int) -> None:
        """Read the images a hook may ask for now: in a run they are there already, so
        the time this takes is not the hook's."""
        for key in self.controller.hooks.observe:
            if self.rows.observed[key]["dtype"] in IMAGES:
                for name in self.controller._hook_sources[key]:
                    if (last := int(self.fresh[name][row])) >= 0:
                        self.rows.item(last)
