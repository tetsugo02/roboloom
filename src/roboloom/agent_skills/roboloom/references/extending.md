# Extending roboloom

Decide first whether the change belongs in the user's project (downstream) or in roboloom
itself (upstream).

| Goal | Where |
| --- | --- |
| Own policy, own checkpoint loader | Downstream: `module:callable` ([policy.md](policy.md)) |
| Own collection/eval script, task prompts, episode filtering | Downstream: `Session` ([python-api.md](python-api.md)) |
| Simulation, tests, a simple one-follower robot with your own bus or sensor functions | Downstream: `InProcessSession.from_components` ([in-process.md](in-process.md)) |
| Another camera/sensor of a supported `type`, another node layout | Downstream: own options and node YAML in `config.yaml` |
| New robot, leader, hand-held input, sensor, controller or estimator class | Downstream: `type: module:Class` in the node YAML (below); upstream when it should ship with roboloom |

## What a new type has to provide

- **Follower model**: joints, unit, safety traits, `open_bus` returning a `JointBus`
  (`read_positions`, `write_positions`, `enable_torque`, `close`; optional `read_state`,
  `read_health`). Optional: `PARTS` (joint groups several controllers may share, driven
  through `type: parts`) and `kinematics(part)` returning a `KinematicSpec` with the map
  from the follower's unit to the URDF's rad (`scale`, `offset`, `confirmed`).
- **Simulator**: another `JointBus` behind the same follower model; speak the real
  follower's unit so datasets and policies are shared. Controllers, IK, safety and
  recording do not change.
- **Pose device (VR, UMI-like)**: a `PoseInput` subclass; `pose_ik` works unchanged.
- **Joint leader**: a `JointInput`; with the follower's joint names and unit
  `type: joint` needs no table.
- `control:` laws (`roboloom.control`) assume a Dynamixel-like bus (counts, mA, operating
  modes); robots with their own position control (PiPER, Pika Gripper) refuse `control:`.

## A type of your own, downstream

A node YAML's `type` is a built-in name or a reference `module:Class` to a class of the
user's own code:

```yaml
# .roboloom/lab_arm/nodes/follower.yaml
type: my_arm:MyArm          # .roboloom/lab_arm/my_arm.py, or an installed my_lab.arm:MyArm
address: 10.0.0.2
control_hz: 50
limits: [...]
```

- The module is imported from the installed packages first, then from the robot's
  directory (`.roboloom/<robot>/`), in every node process.
- The class must subclass its role's base (`roboloom.robots.base.Follower`,
  `roboloom.inputs.base.JointInput` / `PoseInput`, `roboloom.core.source.Source`,
  `roboloom.controllers.base.Controller`, `roboloom.estimators.base.Estimator`); another
  object is refused on loading (`... is not a Follower subclass`).
- `keys = (*FOLLOWER_KEYS, "address")` on the class lists the YAML keys it reads; any
  other key is then refused on loading. A class without `keys` of its own is not checked.
- An input or sensor class sets `kind = "<text>"` unless its base does (`JointInput`,
  `PoseInput`, `ImageSensor`); without it loading is refused. Its `frame()` returns exactly
  the columns of `features()` with the declared dtype and shape, for `msg` None too;
  otherwise `start` is refused, because the episode could not be saved (with `msg` None:
  until the source has sent its first sample).
- A follower also needs `safety_traits` and `open_bus(mock)` (a mock bus when `mock`).
- A `Controller` subclass can read sensors or run without an operator input (below).
- A value computed from several nodes and both recorded and observed: subclass
  `roboloom.sensors.derived.DerivedSensor` ([sensors.md](sensors.md#computed-from-other-nodes)).
- `Registry.register()` in a script does **not** work: every node is a new process that
  loads the configuration again. Name the class by reference. Do not monkeypatch
  registries or copy roboloom modules into the project.
- The class must not write into `self.cfg` (its YAML mapping): `Session.launch` would take
  that for a changed configuration and refuse the next launch of the same `RobotConfig`.
  Keep such values in attributes.

Working examples in a roboloom checkout: `examples/own_robot/` (`my_arm.py`, node YAML,
`mock.yaml`), `examples/own_sensor/` and `examples/own_controller/` (also a leader class); the
code of the last two is below.

```bash
uv run roboloom init lab_arm --template examples/own_robot   # or --template my_lab.robots.arm
uv run roboloom infer lab_arm --mock --seconds 5 --plain
```

`roboloom init <name> --template <package or directory>` copies a template roboloom does
not ship (`<package>/template/`, or a directory holding `config.yaml`); the class's module
can sit in the template so it lands next to `config.yaml`. `--update` finds the template
again through `.template.json`.

### What a sensor, input or controller class provides (mock only)

Every node process loads the configuration again and constructs every class; only a node's
own process opens its device (with `--mock` the follower's process calls a joint leader's
`open_bus(True)` too). The constructor, `features()` and `frame()` must not need the
opened device. Constructor: `(name, cfg)`; of a controller `(name, cfg, source, followers)`.

**Sensor**: subclass `roboloom.core.source.Source`.

| Member | Returns | Called | Required |
| --- | --- | --- | --- |
| `kind` | `str`, what its samples are published as | — | yes |
| `keys` | `tuple[str, ...]`: every key of its YAML, `type` and `fps` too: `(*Source.keys, "port")` | on loading | no |
| `device_ids()` | `tuple[str, ...]`: the ports or serials it owns | on loading | no |
| `open(mock, dataset_fps)` | a reader; with `mock` one that opens no device | once, in its own process | yes |
| `encode(sample)` | `dict` payload: plain values, lists, arrays only at the top level | per sample | yes |
| `features(dataset_fps)` | `{column: {"dtype", "shape", "names"}}`; one number has the shape `(1,)`; say the unit in `names` | often, in every process | yes |
| `frame(msg, dataset_fps)` | `{column: np.ndarray}` in exactly the dtype and shape of `features`; `msg` is `None` before the first sample | per dataset row (`dataset_fps`), and in a policy that observes it and the viewer | yes |

The reader (no base class): `read()` returns `Sample(value: np.ndarray, capture_ns)` with the
capture time in `time.monotonic_ns()`, or `None` when there is nothing new; it is called `fps`
times a second and has to return within one period. `close()` is called once at the end.
Optional `status() -> dict` (4 Hz) adds fields to the screen. Then add
`max_age_ms.<name>` (ms) to `nodes/recorder.yaml`; the class does not hold it. The new column
needs another dataset (`existing dataset schema differs`): a new `repo_id` and `output`, or an
option with `dataset`.

```python
# examples/own_sensor/my_force.py -> .roboloom/<robot>/my_force.py
import math
import time

import numpy as np

from roboloom.core.checks import identity
from roboloom.core.source import Sample, Source


class MockForce:  # the opened device; a real one has the same two methods
    def read(self):
        now = time.monotonic_ns()
        return Sample(np.array([2.0 + math.sin(now / 1e9)]), now)

    def close(self):
        pass


class ForceSensor(Source):
    kind = "force"
    keys = (*Source.keys, "port")

    def __init__(self, name, cfg):
        super().__init__(name, cfg)
        self.port = identity(cfg.get("port"), f"{name}.port")

    def device_ids(self):
        return (self.port,)

    def open(self, mock, dataset_fps):
        if mock:
            return MockForce()
        raise NotImplementedError(f"{self.name}: connect to {self.port} here")

    def encode(self, sample):
        return {"force": float(sample.value[0])}

    def features(self, dataset_fps):
        return {
            f"observation.{self.name}": {
                "dtype": "float32",
                "shape": (1,),
                "names": ["force_N"],
            }
        }

    def frame(self, msg, dataset_fps):
        force = msg.payload["force"] if msg is not None else 0.0
        return {f"observation.{self.name}": np.array([force], dtype=np.float32)}
```

```yaml
# nodes/force.yaml; in config.yaml: sensors: {force: nodes/force.yaml}
type: my_force:ForceSensor
port: SET_FORCE_PORT           # from the user; for --mock, `SET_FORCE_PORT: mock://force` in mock.yaml
fps: 50
```

**Input device**: `kind`, `encode`, `features` and `frame` come from the base; do not change
`kind`.

- `roboloom.inputs.base.JointInput` (for `type: joint` and its subclasses): declare
  `safety_traits` on the class (else the import raises `TypeError`), call
  `super().__init__(name, cfg, joint_names, unit)`, and return from `open_bus(mock)` an object
  with `read_positions() -> list[float]` (joint order, declared unit; `poll_hz` times a second,
  default the follower's `control_hz`) and `close()`. `keys = (*InputDevice.keys, "port")`.
  With `control:` laws the bus also needs `set_torque`, `read_register` and, depending on the
  law, `write_goal_positions` and `write_goal_currents`.
- `roboloom.inputs.base.PoseInput` (for `pose_ik`): `open` returns a reader whose value is
  `POSE_FIELDS`: x, y, z (m), qx, qy, qz, qw, gripper (rad, NaN without one), tracking (0/1),
  engaged (0/1). Set `world_frame`.

**Controller**: subclass `roboloom.controllers.joint.JointController` to map joints. It
aligns leader and follower before the first command, limits the speed, times the input out
and reports the `state`. **A direct subclass of `Controller` has none of these**: its commands
arrive right after `start`, however far the leader is from the follower. `Controller.keys` has
no `input` either: add it to `keys`.

| Member | Returns | Called | Required |
| --- | --- | --- | --- |
| `update(intent, views, now_ns=None)` | `{follower: self.command(follower, target, now_ns)}`, `target` a `list[float]` of all joints in the follower's unit; `{}` when nothing may move | per sample of the input (`poll_hz`), also outside an episode; not while a follower is silent or latched | yes |
| `reset()` | `None`; afterwards send nothing until it has aligned again | on each state of a latched follower (FAULT, ESTOP), once when one falls silent | yes |
| `status()` | `dict` with `state`; `following`, `ready` and `running` let an episode start, `aligning` with `worst_joint`, `worst_diff`, `tolerance` tells the operator what to move | 4 Hz | `state`: yes, with an input |

`intent.payload["positions"]` is in the input's unit. Each view has `positions`, `target` (what
the follower holds, or `None`: step from here), `velocities` (or `None`) and `mode`.

```python
# examples/own_controller/my_filter.py -> .roboloom/<robot>/my_filter.py
import time
from dataclasses import replace

from roboloom.controllers.joint import JointController
from roboloom.core.checks import positive


class FilteredJoint(JointController):
    keys = (*JointController.keys, "filter_s")

    def __init__(self, name, cfg, source, followers):
        super().__init__(name, cfg, source, followers)
        self.filter_s = positive(cfg.get("filter_s"), f"{name}.filter_s")
        self.filtered: list[float] = []
        self.filtered_ns = 0

    def update(self, intent, views, now_ns=None):
        leader = intent.payload["positions"]
        now = time.monotonic_ns() if now_ns is None else now_ns
        # The base class aligns before the first command, and again after a gap in the
        # samples: give it the leader itself then, and start the filter from there.
        if (
            self.state != "following"
            or self.last_intent_ns is None
            or now - self.last_intent_ns > self.cfg["input_timeout_ms"] * 1e6
        ):
            self.filtered = leader
        else:
            dt = (intent.t_capture_ns - self.filtered_ns) / 1e9
            weight = dt / (self.filter_s + dt)
            self.filtered = [
                old + weight * (new - old)
                for old, new in zip(self.filtered, leader, strict=True)
            ]
        self.filtered_ns = intent.t_capture_ns
        smooth = replace(intent, payload={**intent.payload, "positions": self.filtered})
        return super().update(smooth, views, now)
```

In the node file of the `joint` controller, write `type: my_filter:FilteredJoint` and
`filter_s: 0.1` (s); the other keys stay. Filter before `super().update()`: on the command it
returns, a filter would lower the top speed below `max_speed`, because every command starts
again from the target the follower holds.

Try either with mock devices before the hardware: `roboloom validate <robot> --mock`, then
`roboloom record <robot> --mock --plain --task try --seconds 5` and
`roboloom check-dataset <robot> --mock`.

### Controllers that read sensors, or run on a timer (mock only)

| Need | Define on the `Controller` subclass |
| --- | --- |
| Samples of other inputs or sensors | `observes() -> list[str]` (node names) and `observe(name, msg)`; `msg` is the newest `Envelope` (`msg.payload["image"]` for a camera or a DIGIT, `msg.t_capture_ns`) |
| Commands without an operator input | `uses_input = False`, `update_timed(views, now_ns=None) -> dict[str, Envelope]` and `rate_hz` in the node YAML (add it to `keys` if the class declares them) |

```python
import time

from roboloom.controllers.base import Controller


class Drift(Controller):
    uses_input = False
    keys = (*Controller.keys, "rate_hz")

    def update(self, intent, views, now_ns=None):
        return {}  # abstract in the base; there is no input here

    def update_timed(self, views, now_ns=None):
        now = time.monotonic_ns()
        out = {}
        for name, view in views.items():
            held = view.target or view.positions
            out[name] = self.command(name, [x + 0.001 for x in held], now)
        return out

    def reset(self):
        pass
```

- The node calls `update_timed` only while every follower has reported and none is silent
  or latched, also outside an episode (the followers ignore it until `start`). Step from
  `view.target` (`None` when the follower holds none): ticks missed in a stall are dropped. Keep `command_deadline_ms` longer
  than a period. Both methods run on the node's control thread, so keep them short.
- `status()` may give a `state`; an episode starts only in `following`, `ready` or
  `running`. A timed controller that gives none is `ready`, `waiting_follower` or
  `follower_fault`. `teleop` outside an episode is not available for it.
- Loading refuses what the node would ignore: `observes()` without `observe()`,
  `uses_input = False` without `update_timed()` or `intent_inputs()`, `update_timed()`
  without `rate_hz` or in a subclass of the policy controller, a controller with
  `update_timed()` inside `teleop:` or `parts:` (unless the outer class defines it too),
  and one that observes there (unless the outer controller observes the same nodes and
  defines `observe()` to pass them on).
- A policy keeps `observe:` and its own `rate_hz`; use a policy or a hook for learned
  behaviour, not `update_timed`.

## Downstream extension points that work

- **Types.** `type: module:Class` (above).
- **Policies.** `factory: "module:callable"` is imported inside the policy node: from
  installed packages first, then from `.roboloom/<robot>/` (e.g. `my_policy:load`). The
  same for `Session.launch(..., policy=..., policy_kwargs=...)` and `roboloom infer
  --policy`. Contract and examples: [policy.md](policy.md). `roboloom validate` imports
  the factories the YAML names (without calling them) and refuses a misspelled one.
- **`InProcessSession.from_components`.** Any bus with `read_positions`, `write_positions`,
  `enable_torque`, `close` (`roboloom.drivers.base.JointBus`) and sensor callables
  returning `Sample(value, capture_ns)` or `None`. One follower; the follower checks
  still apply; an external bus is treated as worst case (`torque_off: falls`). Not for
  production collection.
- **Scripting `Session`.** Launch, `wait_ready`, `record`/`start`/`stop`/`save`/`discard`,
  `home`, `estop`, status listeners; run it from the project's own modules.
- **Own options and node files.** Node YAML and options in `.roboloom/<robot>/` are the
  user's. An option can add, replace or remove node files that use existing types:

```yaml
options:
  wrist:
    help: second RealSense on the wrist
    set:
      sensors.wrist: nodes/wrist_camera.yaml   # type: realsense_rgb; serial stays SET_ until the user gives it
    dataset: wrist                              # it changes the recorded features
```

Check with `roboloom validate --with wrist`. Node names become dataset feature names.

Bilateral control (`feedback:`, effort estimators) exists but is unverified and paused;
do not use it or build on it.

## Adding hardware upstream

Contributions follow the repository's AGENTS.md and the contribution page
(<https://tetsugo02.github.io/roboloom/en/contribution/>). Design rules: a new robot,
leader or controller must not change the behaviour of the others; hardware-specific
features stay behind the model's own declarations (safety traits, `effort_signal`,
`kinematics()`, `expected_eeprom`) instead of generic code. To develop against the
user's project, use a checkout: `uv add --editable ../roboloom`.

Steps for a new robot (compare `robots/rakuda2`, `robots/piper`, `robots/pika`):

1. `src/roboloom/robots/<model>/`: `spec.py` (joints, IDs, models, shared by its inputs),
   `follower.py` with a `roboloom.robots.base.Follower` subclass. It must declare
   `safety_traits` (or `declared_traits()`), else import raises `TypeError`. Not
   established: `unattended="unknown"`; `torque_off` has no `unknown`, so declare the worse
   case (`falls`, a gripper `lets_go`). Implement `open_bus(mock)` (mock bus
   included), `device_ids()`, and `kinematics()` for `pose_ik` (URDF under `model/`).
2. Register it in `FOLLOWERS` (`src/roboloom/robots/__init__.py`). Leaders and hand-held
   devices go to `src/roboloom/inputs/<device>/` (`JointInput` or `PoseInput`) and
   `INPUTS`; new buses to `src/roboloom/drivers/`; sensors subclass their modality's
   base stream type (`ImageSensor`, `TactileImageSensor`, `PcmAudio`) and register in
   `SENSORS`; controllers subclass `roboloom.controllers.base.Controller`.
3. SDKs go into a new extra in `pyproject.toml` and are imported only when the type is
   chosen (the registry imports modules lazily).
4. Optional `template/` (`README.md`, `config.yaml`, `nodes/`, `calibration/`) with
   `SET_` placeholders for per-unit values, plus an entry in `TEMPLATES`
   (`src/roboloom/project.py`) so `roboloom init <model>` works.
5. Mock tests in `tests/`. Then `ruff check .`, `mypy src`, `pytest`.
6. Docs in both languages with the same paths: pages under `docs/{en,ja}/robots/<robot>/`
   (overview, controllers, sensors), a row in `get-started/support-matrix.md`, and a
   tutorial; label anything not verified on hardware with a status from
   `reference/status-labels.md`. Add pages to `nav` in `mkdocs.yml` and `mkdocs.en.yml`;
   build with `uv run --group docs python scripts/docs.py build`.
7. This skill: `references/robots/<robot>.md`, a row in SKILL.md's status and reference
   tables, the extra in [installation.md](installation.md); `tests/test_agent_skills.py`
   checks links, imports and CLI commands.

Report mock tests, real-data checks and hardware verification separately; never present
unverified hardware behaviour as supported.
