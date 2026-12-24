# Python API: `Session`

```python
from roboloom import Session, EpisodeInfo, EpisodeResult, SessionError
```

`Session` launches the robot's dora dataflow (one process per follower, leader, sensor,
recorder, policy) and sends events. It never runs a control loop itself.

## Launch

```python
@classmethod
def launch(  # Session.launch
    cls,
    config,  # robot name ("rakuda2"), path, or a loaded RobotConfig
    *,
    experiment=None,  # an experiment's name, file or mapping (see configuration.md)
    options=None,  # whole set of options to enable; None = defaults
    mock=None,  # True mock devices, False hardware, None = YAML mode (default hardware)
    sensors=None,  # recorded sensors to start; None = defaults, [] = none
    observe=None,  # policy inputs; None = YAML
    video_codec=None,  # "av1" / "h264" for storage: video images; None = recorder YAML
    policy=None,  # "module:callable" replacing the policy controller's factory
    policy_kwargs=None,  # dict of kwargs for it
    log_dir=None,
    timeout=60.0,  # wait until every node reports status
    screen="auto",  # Rich status table when stdout is a TTY; False disables
    operator="auto",  # ask to support arms on exit when stdin is a TTY; None skips
    latest=None,  # recorded nodes whose newest sample s.latest(name) reads (Mock only)
) -> Session: ...
```

- `options`, `mock`, `experiment`, `sensors`, `observe` and `video_codec` go with a name
  or path. With a loaded `RobotConfig` each of them is a `ConfigError`: choose them in
  `load_config(config, options=..., mock=...)`.
- Use it as a context manager. Leaving the block discards an in-progress episode, asks
  the operator (if any) to support the arms, stops the dataflow. The leader goes limp;
  the follower keeps torque unless release was chosen. From a script decide explicitly:
  `s.close(release=True)` or `s.close(release=False)`.
- `s.abort()` sends ESTOP directly to the FIFO, discards any open episode, sends
  `quit` with follower torque on, and waits for queued saves without an operator
  prompt. A `KeyboardInterrupt` escaping the `with` block calls `abort()` and
  propagates (Mock only).
- `screen` reads no keys: `print()` and `input()` work in your script.
- `policy` and `policy_kwargs` override the factory and its entire kwargs mapping
  independently. Pass `policy_kwargs={}` to clear the configured arguments. Saved
  episodes include the loaded policy metadata. A policy can add checkpoint or training
  information with optional `describe() -> dict`, called once after setup including
  `bind` (Mock only). See [recording.md](recording.md#what-a-completed-save-guarantees).

## Record

```python
with Session.launch("rakuda2", options=["gravity"]) as s:
    s.wait_ready()  # leader aligned / policy loaded (timeout=30.0)
    r = s.record("pick up the cup", seconds=30)
    if r.pending:
        (r,) = s.wait_saves()
    print(r.index, r.frames, r.warnings, r.ok)
```

`wait_ready(timeout=30.0, *, on_wait=None)` waits until start is allowed. After 1 second
of waiting, the optional callback gets the current reason. It then gets the latest
changed text at most once every 5 seconds. Reaching the consecutive save failure limit
ends the wait immediately with `SessionError`. Low disk space can clear while waiting.

`record(task, seconds, *, keep=None, on_tick=None, tick_s=0.2, ready_timeout=60.0, on_wait=None, home: bool | str = False, label=None, note=None, steps=None, fields=None, saves=True) -> EpisodeResult`

- Passes `ready_timeout` and `on_wait` to `wait_ready` before each episode. It then
  starts, records, stops, and saves unless
  `keep(result)` returns `False`. A kept episode returns a pending result by default
  with [background saving](recording.md#background-saving) (mock only).
  A recording error discards the episode. Ctrl-C during an episode sends ESTOP
  before discarding and raises `KeyboardInterrupt` (Mock only).
- Raises `EpisodeFailed` (a `SessionError`) and discards the episode when a controller
  fails, the policy stops unexpectedly or refuses a start after the recorder accepts
  it, or a follower latches FAULT/ESTOP. Teleop interventions keep the episode running.
  Unexpected policy stop detection is Mock only. `EpisodeFailed.ended` / `.node` say what
  ended it. The outcome of a run that ended early is kept in the dataset's
  `meta/roboloom_aborted.jsonl` ([recording.md](recording.md)), unless `saves=False`
  (Mock only).
- When the launching process ends in any way (killed too), the dataflow discards the
  running episode, the followers hold and it ends; `close()` is not what keeps a robot
  from running on.
- `task`: a string or `Callable[[EpisodeInfo], str]`.
  `EpisodeInfo(index, number, dataset, previous)`: next dataset index assuming queued
  saves succeed (`next_info()` adds saved and pending counts), number in this session,
  dataset name (e.g. `rakuda2-digit`), tasks saved in this session.
- `home=True` moves to the configured default poses before recording. A string selects
  a named pose. `home=False` skips the move.
- `steps` stops recording after that many policy actions in the current episode, up
  to the `seconds` limit. In a progress callback, use
  `roboloom.runtime.session.steps_done(status, episode=s.episode_id)` to count only
  that episode's actions. `Session.episode_id` is the last successful start command
  ID and stays available after save or discard. Without `episode`, `steps_done`
  uses the largest step across all reported nodes (Mock only for episode filtering).
- `on_tick(status)` runs every `tick_s`; returning `True` (only `True`) ends the episode
  early, then `keep`, `label` and the save follow as usual (Mock only). Not a safety
  limit: the follower's `limits` are.
- `label`: an evaluation verdict, `"success"` / `"failure"`, or a function of the
  stopped `EpisodeResult` returning one (None: none); `note`: free text; `fields`:
  a mapping of names to text, numbers or booleans, or a function of the stopped
  `EpisodeResult` returning one (Mock only). They go to the dataset's
  `meta/roboloom_episodes.jsonl` ([recording.md](recording.md)).
- `EpisodeResult(task, saved, frames, index, metrics, warnings, label, pending, fields)`.
  `.ok` means there are no quality warnings. A queued result has `pending=True`,
  `saved=False` and `index=None`.

```python
import itertools

objects = itertools.cycle(["cup", "bottle", "sponge"])
s.record(lambda info: f"pick up the {next(objects)}", seconds=20, keep=lambda ep: ep.ok)
```

## Fine-grained control

| Call | Effect |
| --- | --- |
| `start(task)` | start following and recording. Raises `SessionError` if start is refused, including when the save queue is full |
| `stop() -> EpisodeResult` | stop; not saved yet (inspect metrics/warnings) |
| `save(timeout=300, *, label=None, note=None, wait=None, fields=None) -> EpisodeResult` | `wait=None` follows `background_save`. `wait=True` waits for this episode's final result and raises `SessionError` on a failed write. Synchronous mode always waits. `label`, `note` and `fields` work as in `record` (`fields` takes a mapping only) |
| `wait_saves(timeout=None) -> list[EpisodeResult]` | Collect this Session's uncollected queued results in submission order. After all finish, raise `SessionError` on failures. `report["results"]` holds successes and `report["failures"]` holds the failure reports |
| `discard(*, aborted=None, fields=None)` | drop the episode in progress. `aborted={"ended": "fault", "node": "...", "reason": "..."}` keeps the outcome of a run that ended early (`record` passes it by itself, Mock only) |
| `home(timeout=None, *, pose=None)` | Move slowly to the default poses or the named `pose`, and wait for arrival. Right after a stop it first waits, at most 1 s, until every follower's status confirms the stop (so does `teleop()`, but never during an episode). Refused, and nothing moves, while recording or when a follower has latched, still follows or has reported nothing for 1 s |
| `begin_home(pose=None)` | Send the move and return the monotonic send time in ns and the largest configured timeout in s. Waits and refuses like `home`. Check progress with `home_waiting(sent_ns)` |
| `load_policy(kwargs=None, *, factory=None, timeout=120)` | Between episodes, replace the policy without a restart; a refused one keeps the old (Mock only; [policy.md](policy.md#running)) |
| `estop()` | emergency stop (latched); goes out even after a node failed |
| `release(confirm=False)` | torque off; with `confirm=False` raises `HardwareError` carrying `release_note()` |
| `status() -> dict` | latest status per node `{name: {"role", "level", "fields", "t_ns"}}`, e.g. `s.status()["follower"]["fields"]["mode"]` |
| `latest(name) -> Latest \| None` | newest sample of a node named in `launch(latest=[...])`: `.values` (by dataset feature name), `.payload`, `.capture_ns`, `.age_ms`; `None` before the first (Mock only, below) |
| `reports() -> list[dict]` | unread reports (mode changes, ...) |
| `stop_request` (property) | `{"hook", "reason", ...}` when a hook asked to stop the episode started last, else `None`. `record` ends the episode by itself; a loop of your own must check it and call `stop()` (Mock only) |
| `episodes` (property) | episodes in the dataset |
| `pending_saves` (property) | recorder's latest count of queued and in-progress saves |
| `close()` | discard unfinished recording, wait for queued saves, and close the dataflow |
| `log_dir` | log directory of this run |
| `note(text, level="info")` | message on the status screen |

```python
s.start("wipe the table")
while not task_done():
    time.sleep(0.5)
stopped = s.stop()
s.save(wait=True) if stopped.ok else s.discard()
```

`status()` holds no joint values or images. To decide from them, name the nodes at launch
(followers, inputs, sensors, recorded estimators; another name is a `ConfigError`):

```python
with Session.launch("rakuda2", latest=["follower", "camera"]) as s:
    s.wait_ready()

    def raised(status) -> bool:
        now = s.latest("follower")  # None before the first sample
        return now is not None and now.values["observation.state"][3] > 2600

    def verdict(stopped) -> str:  # the last image, after the episode has stopped
        image = s.latest("camera").values["observation.images.camera"]
        return "success" if image.mean() > 100 else "failure"

    s.record("pick up the cup", seconds=30, on_tick=raised, label=verdict)
```

`InProcessSession` is not needed for this and refuses an actuated leader. A source that
stopped sending keeps its last sample: check `age_ms`. With several followers,
`observation.state` in `values` holds the named follower's joints only.

Each node process gets `ROBOLOOM_OPTIONS` and `ROBOLOOM_MODE` in its environment.

## Policies

`Session.launch("rakuda2", options=["policy"], policy="pkg.mod:load", policy_kwargs={...})`;
then `record(...)` saves evaluation episodes to the `-eval` dataset. See
[policy.md](policy.md).

## Loading configuration

```python
from roboloom import load_config, resolve_config

cfg = load_config("rakuda2", options=["digit"], mock=True)  # validates; opens nothing
cfg.options, cfg.repo_id, cfg.mock
```

Never change a loaded `RobotConfig` (or copy it with `dataclasses.replace`): the nodes
load the files again, so `Session.launch(cfg)` raises a `ConfigError` that names what was
changed. Give the values when loading:

```python
cfg = load_config(
    "rakuda2",
    mock=True,
    experiment={
        "dataset": {"root": "data/trial", "repo_id": "local/trial"},
        "nodes": {"controllers.controller": {"max_speed": 500}},
    },
)
```

`load_config` checks the mapping like an experiment file (an unknown key is refused; a
relative `dataset.root` is taken from where the command runs) but does not apply its
`robot` and `options`: name the robot and pass `options=`. `dataset_fps` is
`experiment={"dataset": {"root": ..., "repo_id": ..., "fps": 10}}`, a recorder setting
`experiment={"nodes": {"recorder": {...}}}` (mock only). The recorder's `max_age_ms` and the
settings of the viewer, the episode hooks and the followers are changed in the YAML files
only.

## Errors

`RoboloomError` ⊃ `ConfigError` (bad configuration), `SetupError` (measurement
preconditions/accuracy), `HardwareError` (device state mismatch), `SessionError` (dataflow
refused a command or stopped); `roboloom.errors.Cancelled` = an operator declined, nothing
written.

Other modules: setup steps in [setup.md](setup.md); one-process sessions in
[in-process.md](in-process.md).

## Hooks (mock only)

```python
from roboloom.hooks import (
    HOOKS_API,
    EpisodeDiscarded,
    EpisodeEnded,
    EpisodeSaved,
    EpisodeSaveFailed,
    EpisodeStarted,
    EpisodeStarting,
    Hook,
    HookLink,
    Requirements,
    HookSpec,
    StepContext,
    ChunkPosition,
    EpisodeStarted,
    EpisodeEnded,
    ControlChanged,
    PolicyRestarted,
    ObservationStale,
)
```

`Requirements(observe=(), writes=(), sources=("policy",), on_error=None,
budget_ms=None, api=HOOKS_API, requests=())` and `HookSpec(names, units, hold, observation,
rate_hz, command_hz, dataset_fps, sources, api=HOOKS_API)` are frozen.
All Hook methods are optional: requirements(), bind(spec), step(action, ctx) -> array
or None, on_event(event) (routes to on_<kind>), close(). Optional Policy.hooks() returns
a sequence after bind. See [policy](policy.md#local-hooks-mock-only).
Episode hooks (`hooks:` of the configuration) have on_event/on_<kind>, `check_start(event)
-> str | None` and `self.link: HookLink` with `record(episode_id=None, **values)`,
`notify(text, level="info")` and `request("teleop" | "stop", reason="")`; see
[recording](recording.md#episode-hooks-mock-only). A policy's hook has `self.link`, too, without
`record` (use `ctx.note`). `link` and `connect` are reserved names of `Hook`.

StepContext has source, step, t_ns, rate_hz, task, episode_index, names, index(name),
held, previous (last command sent), state, hold_mask, writable_mask, chunk (None during
teleop), observation, note(**small_scalar_fields) (kept per hook in the status and the
episode's record; per row only when the YAML declares it, see
[policy](policy.md#local-hooks-mock-only)), notify(text, level="info") and
request("teleop" | "stop", reason=""). Context arrays are read-only.
