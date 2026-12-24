# Session

The collection and inference API at the top of the `roboloom` package. Usage examples come first, followed by the descriptions generated from the docstrings.

## Structure { #architecture }

The robot learning systems we examined (franka_ros2, DROID, deoxys, diffusion_policy, OpenPI, etc.) all separated the following three parts:

- A fast loop that drives the motors
- Teleoperation and recording
- The policy

roboloom takes the same structure.

- **dora dataflow**: each of the following runs in its own process.
  - The follower nodes and the leader node (control loops)
  - Sensors
  - The recorder
  - The policy node
- **`Session`**: launches the dataflow and sends events. Events are start, stop, save, task name, and so on. It does not run the control loop.
  - Therefore, even if the user's script does heavy processing or stalls, the control period is not disturbed.

The settings of one experiment (the policy, the options, the dataset) are passed with `Session.launch(experiment=...)`: a name (`configs/roboloom/<name>.yaml`), a file path or a mapping with the same keys ([experiment files](../configuration/index.md#experiments)).

## Loading a configuration { #loading-a-configuration }

A configuration can be specified either by file path or by its robot name under `.roboloom/` (`rakuda2` is `.roboloom/rakuda2/config.yaml`).

Launch options are chosen with `options=`: the listed options and the options they require are enabled. With `None` (the default), the options with `default: true` are enabled. Unlike the CLI's `--with` / `--without`, `options=` is the whole set to enable (it is not added to the default options). `mock=True` runs mock devices and `mock=False` real ones; `None` follows the YAML's `mode` (default `hardware`).

```python
from roboloom import load_config

cfg = load_config("rakuda2", options=["gravity", "digit"])
print(cfg.options, cfg.repo_id)  # ('digit', 'gravity') local/rakuda2-digit
```

`load_config(..., video_codec="av1")` and `Session.launch(..., video_codec="av1")` record `storage: video` images as AV1 (`"h264"` for H.264, `None` for the recorder YAML's choice, else H.264). With a loaded `RobotConfig`, choose it in `load_config`. For appending with a codec that differs from the existing dataset, see [Video codec](../configuration/recorder.md#video-codec).

### Changing a value { #changing-a-value }

Give the values when loading. Do not change a loaded `RobotConfig` (nor copy it with `dataclasses.replace`): the nodes load the files again in processes of their own, so most of what is set on the object does not reach them. `Session.launch(cfg)` raises a `ConfigError` that names what was changed (`output`, `controllers.controller.max_speed`) and how to give it instead.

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

| To change | Where |
| --- | --- |
| Where the episodes go (`output`, `repo_id`) | `experiment={"dataset": {"root": ..., "repo_id": ...}}` |
| `dataset_fps` | `experiment={"dataset": {"root": ..., "repo_id": ..., "fps": ...}}` |
| A setting of a node (except followers) | `experiment={"nodes": {"<role>.<node>": {...}}}` |
| A setting of the recorder (except `max_age_ms`) | `experiment={"nodes": {"recorder": {...}}}` |
| Options, mock or hardware, sensors, observations, video codec | `options`, `mock`, `sensors`, `observe`, `video_codec` |
| `max_age_ms`; the settings of the viewer, the episode hooks, the followers and the controllers inside another one (`teleop:`, `parts:`) | The YAML files |

- `load_config` checks an `experiment` mapping like an [experiment file](../configuration/index.md#experiments), as `Session.launch` does: an unknown key is refused, and a relative `dataset.root` is taken from the directory where the command runs. Its `robot` and `options` are not applied: name the robot as the first argument and pass `options=`.
- Compared are the fields of `RobotConfig`, the YAML of each node, and the attributes of a built-in node class named like its keys. Not compared are the attributes a node works out from its keys (e.g. `deadline_ms`), the `hold` of a policy controller (the policy's `options()` replace it), and the attributes of a node class of your own. Such a class keeps the values it works out in attributes and does not write into `self.cfg`: written after loading, they count as a change, and the next `launch` of the same `RobotConfig` is refused.

## Recording episodes { #recording-episodes }

```python
from roboloom import Session

with Session.launch("rakuda2", options=["gravity"]) as s:
    s.wait_ready()
    result = s.record("pick up the cup", seconds=30)
    if result.pending:
        (result,) = s.wait_saves()
    print(result.index, result.frames, result.warnings)
```

- `launch` waits until every node has started reporting its status.
- Every `start` is checked: the follower must be within `alignment_tolerance` of the leader, not only at the first alignment. `record` waits for this (`ready_timeout`, default 60 s) before each episode; `start` raises `SessionError` when the arms differ.
- Real hardware is the default. Pass `mock=True` to run mock devices.
- `options` and `mock` go with a path or a robot name. When passing a loaded `RobotConfig`, choose them with `load_config(..., options=..., mock=...)` first: `Session.launch(cfg, mock=True)` is a `ConfigError`, as with `experiment`, `sensors`, `observe` and `video_codec`.
- Each node process receives the enabled options in `ROBOLOOM_OPTIONS` and the mode in `ROBOLOOM_MODE`.
- Leaving the `with` block normally calls `close()`.
  - Discards any in-progress episode.
  - If an `operator` is configured, asks you to support the arms. Enter releases the follower too; typing `hold` keeps the follower holding.
  - Waits for queued saves, then stops the dataflow.
  - The leader goes limp. The follower's torque goes off only when you chose to release it; otherwise it keeps its torque and last target. A follower that does not hold when left alone (`unattended` other than `holds`) does not keep holding; see [Behaviour without torque and when left alone](../configuration/followers.md#torque-off-and-unattended).
  - To decide from a script, call `s.close(release=True)` (release) or `s.close(release=False)` (hold).
- A `KeyboardInterrupt` leaving the `with` block calls `abort()` and propagates the interrupt. `launch()` also aborts if interrupted while starting the dataflow. <span class="status status--mock">Mock only</span>
- Logs are kept in `logs/<dataset name>-<time>/` next to the configuration file (for example `logs/rakuda2-digit-20261102-101500/`).
  - `dora.log`: dora's messages, with the output of a node that died
  - `<node>.log`: what each node printed and logged, with [tracebacks](../../policy/custom.md#output) (10 MB, then `<node>.log.1`). A node that printed nothing has none. A node named `dora`, `digit` or `rerun-server` writes `<node>-node.log`. <span class="status status--mock">Mock only</span>
  - The leader trace
  - The location is available as `s.log_dir`.

| Call | Readiness wait |
| --- | --- |
| `wait_ready(timeout=30.0, *, on_wait=None)` | Waits until an episode can start. After 1 second of waiting, `on_wait(warning)` receives the current reason. It then receives the latest changed reason at most once every 5 seconds. Reaching the [consecutive save failure limit](../../data/recording.md#recorder-start-checks) raises `SessionError` immediately. Low disk space can clear during the wait. <span class="status status--mock">Mock only</span> |
| `record(..., ready_timeout=60.0, on_wait=None)` | Passes the timeout and callback to `wait_ready` before each episode. <span class="status status--mock">Mock only</span> |

| Call | Interrupt behavior |
| --- | --- |
| `abort()` | Sends ESTOP directly to the FIFO while the dataflow is alive, discards any recording or stopped episode, sends `quit` with follower torque on, and waits for queued saves. Skips the operator prompt. Safe to call repeatedly. <span class="status status--mock">Mock only</span> |
| `record(...)` | Ctrl-C during an episode sends ESTOP before discarding, then raises `KeyboardInterrupt`. When the interrupt leaves a `with` block, `abort()` finishes shutdown. <span class="status status--mock">Mock only</span> |

## Status screen and exit confirmation { #status-screen }

- `Session.launch(..., screen="auto")` is the default. When stdout is a terminal, a background thread updates the Rich node-status table and messages panel at 10 Hz. Interactive CLI commands instead use the [Textual operator screen](../operator-screen.md).
  - Set `screen=False` to disable the display. It is hidden by default when stdout is not a terminal, such as in a pipe.
  - Your script's `print()` output appears above the screen. The screen reads no keys, so you can use `input()` and API calls to operate the session. It does not add the keyboard controls of CLI `record`.
  - Save results and quality warnings also appear in the messages panel.
- `operator="auto"` is the default. When stdin is a terminal, the session asks you to support the leader and follower arms before exiting.
  - Support the arms and press Enter to end with the follower torque off as well.
  - Type `hold` to end with the follower still holding.
  - When the follower has `torque: false`, only the leader confirmation is shown.
  - The confirmation is built from the devices' traits: it names what to support (`falls`) and what to empty (`lets_go`), and when no follower holds, `hold` means quitting without releasing (those followers may not hold). `s.release_note()` returns what to do before `release` as a string; `release(confirm=False)` raises `HardwareError` with it.
  - With `operator=None`, or when stdin is not a terminal, this confirmation is skipped and the follower keeps holding. Setting only `screen=False` does not disable it.
  - If the follower is left holding, support its arms or lower them to a safe pose before switching off its power.

## Automatic task naming { #task-names }

For `task`, you can pass either a string or a function that takes an `EpisodeInfo` and returns a string.

| `EpisodeInfo` field | Contents |
| --- | --- |
| `index` | Next dataset index if all pending saves succeed (`next_info()` adds saved and pending counts) |
| `number` | Number saved by this Session plus its accepted saves still awaiting a result |
| `dataset` | The dataset's name (the part of `repo_id` after `/`, with the enabled options' names; e.g. `rakuda2-digit`) |
| `previous` | List of tasks saved in this Session |

```python
import itertools

objects = itertools.cycle(["cup", "bottle", "sponge"])

with Session.launch("rakuda2") as s:
    s.wait_ready()
    for _ in range(9):
        s.record(lambda info: f"pick up the {next(objects)}", seconds=20)
```

```python
# numbered, ask the operator each time, etc.
s.record(lambda info: f"trial {info.index:03d}", seconds=20)
s.record(lambda info: input(f"task for episode {info.index}: "), seconds=20)
```

- The resolved task string is saved in `task` of each frame of the LeRobotDataset.
- It can be used directly as the language instruction during training.

## Fine-grained control { #step-by-step }

- You can call `start(task)`, `stop()`, `save()`, `discard()`, `estop()`, and `release(confirm=True)` one at a time.
- <span class="status status--mock">Mock only</span> [Background saving](../../data/recording.md#background-saving) adds the following save results and controls.

| Call or field | Behavior |
| --- | --- |
| `save(timeout=300, *, label=None, note=None, wait=None, fields=None)` | `label`, `note` and `fields` go into the [episode record](../../policy/evaluation.md#labels-python). `fields` wins over the `fields` of the [experiment](../configuration/index.md#experiments), and `None` as a value takes that field away. `wait=None` follows `background_save`. Use `wait=True` for this episode's final result. With `background_save: false`, `save` always waits for the write. |
| `EpisodeResult.pending` | In background mode, `save()` by default and `record()` for kept episodes return `pending=True`, `saved=False`, and `index=None`. Use a final result for the saved index. |
| `discard(*, aborted=None, fields=None)` | Drops the episode in progress. `aborted={"ended": "fault", "node": "...", "reason": "..."}` says that the run ended early: its outcome is kept, with `fields`, in the [aborted runs](../../data/recording.md#aborted-runs). `record` passes it by itself. When they cannot be stored, the episode is dropped without a record and `ValueError` is raised. <span class="status status--mock">Mock only</span> |
| `wait_saves(timeout=None) -> list[EpisodeResult]` | Collects this Session's queued results in submission order, including completed results that have yet to be collected. After those saves finish, raises `SessionError` if any failed, with successes in `report["results"]` and failures in `report["failures"]`. A failed background save report includes the full `error`, the exception type and message in `cause`, and the retained spool path in `kept`. A timeout raises `SessionError` and the results can be collected later. |
| `pending_saves` | Latest recorder count of queued and in-progress saves. |
| `save_failures` | Copy of the failure messages read so far by the Session, including failures when retrying episodes from an earlier run. Messages remain available after `wait_saves()` and `close()`. <span class="status status--mock">Mock only</span> |

- Inspecting state:
  - `status()`: latest status of each node.
  - `latest(name)`: the newest joint values or image of a node named at launch ([Reading the robot from a script](#latest)). <span class="status status--mock">Mock only</span>
  - `episode_id: int | None`: read-only command ID of the last successful `start()`. It is `None` before the first start and remains available after `stop()`, `save()`, or `discard()`. <span class="status status--mock">Mock only</span>
  - `roboloom.runtime.session.steps_done(status, episode=None) -> int`: largest reported `step` in the status snapshot. Pass `episode=s.episode_id` during an episode to count only matching node reports. The result is zero while those reports are missing. Omitting `episode` counts all reports. <span class="status status--mock">Mock only</span>
  - `stop_request -> dict | None`: a [hook asked to stop](../../policy/hooks.md#requests) the episode started last, with `hook` and `reason`. `record` ends the episode by itself then, and `label` or `keep` can read the reason here. A loop of your own between `start` and `stop` has to look at it and call `stop`: nothing else ends the episode. It stays until the next `start`. <span class="status status--mock">Mock only</span>
  - `reports()`: unread reports, such as robot mode changes.
  - `failed_nodes() -> list[str]` returns unique node IDs from complete lines in `dora.log`, in first failure order. It reads appended bytes and starts over if the log shrinks or is replaced. <span class="status status--mock">Mock only</span>
- When a command is rejected (e.g. the leader is not aligned), a `SessionError` is raised.
  - `start` is rejected while recording, while an episode awaits `save` or `discard`, during a synchronous save, or when a [recorder start check](../../data/recording.md#recorder-start-checks) fails. If the followers and policy received a `start` the recorder could not take, they are stopped too.
- `record` discards the episode and raises `EpisodeFailed` (a `SessionError`) when a controller fails, a follower latches FAULT or ESTOP, or the current policy episode stops unexpectedly. The policy check also detects a refused start after the recorder accepts it. A teleop intervention keeps the episode running. `EpisodeFailed.ended` and `.node` say what ended it, as in the [aborted runs](../../data/recording.md#aborted-runs). <span class="status status--mock">Mock only</span>
- While the dataflow is alive after a node failure, `send()` accepts `stop`, `discard`, `save`, `release`, and `quit`. `stop`, `discard`, and `save` require a live recorder. Other commands sent through `send()` raise `SessionError` with the failed node names, log path, and recent error lines. Pass the ID returned by `send()` directly to `wait_report()` to apply the same failure rules while waiting. `estop()` uses the FIFO directly. <span class="status status--mock">Mock only</span>
- When a node exits during `record()`, the method discards the episode if the recorder is alive and raises `SessionError`. `close()` can still discard an open episode and send release and quit as requested. <span class="status status--mock">Mock only</span>
- When the process that called `Session.launch` ends, however it ends (killed, an exception, its terminal closed), the dataflow discards the episode in progress, lets the followers hold and ends. A robot never keeps following a policy after its script is gone, with or without `close()`. Child processes made with `multiprocessing` and the like count as the process still being there.
- `home(timeout=None, *, pose=None)`: move to each configured default or pass a pose name to select it. Wait for arrival using `timeout` in seconds or the configured timeout. Raises `SessionError` on refusal or failure to arrive. Right after a stop it first waits, at most 1 s, until every follower's status confirms the stop. A follower that has latched, still follows or has reported nothing for 1 s refuses the move, and nothing moves. <span class="status status--mock">Mock only</span>
- `begin_home(pose=None) -> tuple[int, float]`: send the move and return the monotonic send time in ns and the largest configured timeout in s. It waits and refuses like `home`. Use `home_waiting(sent_ns)` to check for nodes still moving.
- `record(..., home: bool | str = False)`: skip the move with `False`, use the configured defaults with `True`, or pass a pose name to move before the episode.
- `load_policy(kwargs=None, *, factory=None, timeout=120)`: between episodes, load another policy and return once it is ready. `kwargs` are laid over those the present policy was loaded with; with `factory` they start empty. An inference that still runs is waited for first, for at most 30 s. Raises `SessionError` with the reason when it is refused (the present policy stays usable), or after `timeout` seconds (it goes on loading). [Loading another policy](../../policy/run.md#load-policy) <span class="status status--mock">Mock only</span>
- `teleop()`, `policy()`, `stop_teleop()`: with `teleop:` in the policy, hand the followers to the leader (before an episode, or during one as an intervention), hand back to the policy, and end teleoperation outside an episode. Right after a stop `teleop()` waits as `home` does; during an episode it never waits. See [teleoperation and interventions](../../policy/intervention.md#teleop).
- When every controller follows operator input, `teleop()` uses the readiness and alignment checks of `start` and arms the followers without recording. `stop_teleop()` returns once every follower holds. Call it before `home()` if teleop is active. See [teleop outside an episode](../../controllers/index.md#teleop). <span class="status status--mock">Mock only</span>

```python
s.start("wipe the table")
while not task_done():
    print(s.status()["follower"]["fields"]["mode"])
    time.sleep(0.5)
stopped = s.stop()
s.save(wait=True) if stopped.ok else s.discard()
```

## Reading the robot from a script { #latest }

<span class="status status--mock">Mock only</span> `status()` has no joint values and no images. Name the streams at launch, then read the newest sample of each with `latest`; `on_tick` ends the episode when it returns `True`.

```python
import numpy as np

from roboloom import Session

with Session.launch("rakuda2", latest=["follower", "camera"]) as s:
    s.wait_ready()
    joint = s.cfg.followers["follower"].joint_names.index("r_arm_sh_pitch1")

    def raised(status) -> bool:
        now = s.latest("follower")
        return now is not None and now.values["observation.state"][joint] > 2600

    def verdict(stopped) -> str:
        image = s.latest("camera").values["observation.images.camera"]
        return "success" if np.mean(image[..., 0]) > 100 else "failure"

    s.record("pick up the cup", seconds=30, on_tick=raised, label=verdict)
```

| Call or argument | Behavior |
| --- | --- |
| `Session.launch(..., latest=[...])` | Names of recorded followers, inputs, sensors or estimators (`None`: none). Another name is a `ConfigError` before anything starts. Adds one node, `latest`, to the dataflow, so no other node may have that name. Without it the dataflow is unchanged |
| `latest(name) -> Latest \| None` | The newest sample, `None` until the first one has arrived. Works in `on_tick`, `keep` and `label`, and between episodes. A name not given at launch is a `ConfigError`; after the dataflow has ended it raises `SessionError` |
| `Latest.values` | What the dataset records of that node, by [feature name](../dataset-features.md#observation). `observation.state` holds the joints of that follower only |
| `Latest.payload` | The sample as the node published it, e.g. a follower's `positions`, `target` and `mode` |
| `Latest.capture_ns`, `Latest.age_ms` | When it was captured (`time.monotonic_ns()`) and how long ago that is. A source that has stopped sending keeps its last sample, so check the age |
| `record(..., on_tick=...)` | Called with `status()` every `tick_s` (0.2 s by default). `True` ends the episode, which is then kept, labelled and saved as when its time is up. Any other value (`None`, a count) goes on recording |

- The `latest` node takes the newest sample only and a script reads a copy, so a slow script holds back neither the control loops nor the recorder.
- Do not use `on_tick` as a safety limit: it runs a few times per second and only ends the episode. The limits of the [followers](../configuration/followers.md) guard every command.

## Policies, evaluation and choosing episodes { #guides }

- Running a policy: [Running a policy](../../policy/run.md)
- Recording an evaluation's verdicts: [Evaluation verdicts](../../policy/evaluation.md#labels)
- Choosing which episodes to keep (`keep`): [Choosing episodes](../../data/recording.md#choosing-episodes)

## Sensor selection { #sensor-selection }

`load_config(..., sensors=[...], observe=[...])` and `Session.launch(..., sensors=[...], observe=[...])` select the sensors to start and record independently from the policy's observations. `None` keeps the configuration's defaults; `[]` selects none. Follower state is always observed. When passing a `RobotConfig`, select in `load_config` (`Session.launch` rejects additional selection arguments).

```python
with Session.launch(
    "rakuda2",
    options=["policy"],
    sensors=["camera", "audio"],
    observe=["camera"],
    policy="my_lab.policies:load",
) as session:
    session.wait_ready()
    session.record("pick", seconds=20)
```

- Unselected sensor YAML files are not loaded. Observing a sensor that is not started fails.
- Sensors introduced by options can also be selected individually, including either DIGIT. Options apply first.
- An optional sensor uses `{file: nodes/audio.yaml, default: false}`; string paths remain enabled by default.
- Recording includes every started sensor, even those omitted from `observe`.

The CLI selection is in [Sensor selection in the CLI](../cli.md#sensor-selection) and the rules in [Sensor selection](../configuration/sensors.md#sensor-selection). See also [Audio](../../sensors/audio.md).

## Running in one process: InProcessSession { #inprocesssession }

- `InProcessSession` performs robot bus access, sensor reads, and controller calls all on the caller's thread.
- Use cases:
  - Tests
  - Simulation
  - Simple robots with few sensors
- It drives one follower. Run configurations with several followers with `Session`.
- `save_episode(label=None, note=None, fields=None)` always saves synchronously, including when the recorder YAML enables background saving for the dataflow. It returns the number of rows saved, not the episode's index.
- A policy can be passed directly to `step(policy=...)`.
  - However, if the policy or sensors are slow, the control period is delayed too.
- Run the real Rakuda-2 with `Session`.
  - `from_yaml` rejects configurations that use a motor-controlling leader (trigger spring, gravity compensation).
  - `from_yaml` also rejects configurations that use a policy controller, or [a controller of your own](../../contribution/index.md#own-controllers) that runs on a timer or observes sensors.
  - It rejects [a sensor computed from other nodes](../../sensors/index.md#derived) too, unless `sensors` holds a reader for it.
- In `InProcessSession.from_yaml(path, *, options=None, mock=None, sensors=None, dataset=None)`, `options` and `mock` mean the same as in `load_config`.

This mock example uses no devices or sample files from the repository. The `record` extra is required. Do not reuse its joint ranges or speeds on hardware.

```python
from roboloom import InProcessSession
from roboloom.drivers.mock import MockBus

with InProcessSession.from_components(
    robot="my-mock",
    bus=MockBus(dimension=2),
    joint_names=["j1", "j2"],
    unit="count",
    limits=[
        {"name": "j1", "min": 0, "max": 4095, "max_speed": 3000, "max_jump": 400},
        {"name": "j2", "min": 0, "max": 4095, "max_speed": 3000, "max_jump": 400},
    ],
    controller=lambda obs: [2048, 2048],
    output="datasets/my-mock",
    repo_id="local/my-mock",
) as session:
    session.start_episode("handover")
    session.run(3.0)
    session.stop_episode()
    session.save_episode()
```

For the data collection procedure on real hardware, see [Rakuda2: teleoperated collection](../../tutorials/rakuda2/collect.md).

## API { #api }

::: roboloom.Session
    options:
      heading_level: 3

::: roboloom.EpisodeInfo
    options:
      heading_level: 3

::: roboloom.EpisodeResult
    options:
      heading_level: 3

::: roboloom.Latest
    options:
      heading_level: 3

::: roboloom.EpisodeFailed
    options:
      heading_level: 3

::: roboloom.SessionError
    options:
      heading_level: 3

::: roboloom.InProcessSession
    options:
      heading_level: 3

::: roboloom.load_config
    options:
      heading_level: 3

::: roboloom.resolve_config
    options:
      heading_level: 3

::: roboloom.init_project
    options:
      heading_level: 3

::: roboloom.Sample
    options:
      heading_level: 3

## Exceptions { #errors }

::: roboloom.RoboloomError
    options:
      heading_level: 3

::: roboloom.ConfigError
    options:
      heading_level: 3

::: roboloom.HardwareError
    options:
      heading_level: 3

::: roboloom.SetupError
    options:
      heading_level: 3

::: roboloom.errors.Cancelled
    options:
      heading_level: 3
