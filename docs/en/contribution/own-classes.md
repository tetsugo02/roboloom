# What a class of your own needs

<span class="status status--mock">Mock only</span>

The attributes and methods to write for a sensor, an input device and a controller. Where the class goes and how a node names it is in [From your own package](index.md#own-types); a follower is in [Adding your own robot](../tutorials/own-robot.md).

```mermaid
flowchart LR
  D["device"] -- "read" --> S["sensor, input device<br/>encode"]
  S -- "sample" --> R["recorder<br/>features, frame"]
  S -- "an input's sample" --> C["controller<br/>update"]
  C -- "command" --> F["follower"]
  F -- "state" --> C
```

## All roles { #common }

Every node runs as a process of its own. Each process loads the configuration again and creates an object of every class. Only a node's own process opens its device.

| Attribute or method | Type or return value | What to write | When it is used | Required |
| --- | --- | --- | --- | --- |
| `keys` | `tuple[str, ...]` | Every key the YAML may have, `type` and the keys of the base class included: `(*Source.keys, "port")`, for an input device `(*InputDevice.keys, "port")`. The YAML of a class without `keys` is not checked | On loading | No |
| `__init__(name, cfg)` | — | Call the base class's `__init__` and check the values of the YAML (`cfg`). Do not open the device. A controller's arguments are `(name, cfg, source, followers)` | On loading, in `validate` and in every node's process | To read keys of your own |
| `device_ids()` | `tuple[str, ...]` | The ports or serials it owns. Two nodes that name the same one are refused on loading. Sensors and input devices only | On loading | No (default `()`) |

## Sensor { #sensor }

The base class is `roboloom.core.source.Source`. For RGB images subclass `roboloom.sensors.vision.base.ImageSensor` (only `open_device` is left to write), for a value computed from other nodes [`DerivedSensor`](../sensors/index.md#derived).

| Attribute or method | Type or return value | Contents and unit | How often it is called | Required |
| --- | --- | --- | --- | --- |
| `kind` | `str` | What its samples are published as (`"force"`) | — | Yes |
| `open(mock, dataset_fps)` | a [Reader](#reader) | The opened device. With `mock` true, a stand-in that opens none | Once, when the node starts, in that node's process only | Yes |
| `encode(sample)` | `dict` | What the node sends (the payload): numbers, texts and lists. An `np.ndarray` only as a top-level value | For every sample | Yes |
| `features(dataset_fps)` | `dict[str, dict]` | The columns of the dataset: name → `{"dtype", "shape", "names"}`. One number has the `shape` `(1,)`. Say the unit in `names` (`force_N`) | Many times, also in processes that never call `open`: let it depend on the YAML only | Yes |
| `frame(msg, dataset_fps)` | `dict[str, np.ndarray]` | The values of one row, in the columns, dtypes and shapes of `features`. `msg.payload` is what `encode` returned. `msg` is `None` until the first sample has come | For every recorded row (`dataset_fps` times a second), and in a policy that observes it and the viewer | Yes |
| `rate_hz(dataset_fps)` | `float` or `None` | How often it is read (Hz). Default: `fps` of the YAML. `None`: the `control_hz` of the fastest follower | At start-up | No |

The oldest a sample may be (ms) is not in the class but in `nodes/recorder.yaml`, as [`max_age_ms.<name>`](../sensors/index.md#recorder). The same goes for an input device.

### Reader { #reader }

The object `open` returns. It has no base class.

| Method | Return value | Contents and unit | How often it is called | Required |
| --- | --- | --- | --- | --- |
| `read()` | `Sample(value, capture_ns)` or `None` | `value` is an `np.ndarray`, `capture_ns` when it was taken (`time.monotonic_ns()`, ns). `None` when there is no new value. An exception stops the node | `fps` times a second (`poll_hz` for an input device). Return within one period | Yes |
| `close()` | — | Closes the device | Once at the end, also after an exception | Yes |
| `status()` | `dict` | Fields to add to the operator screen | 4 times a second | No |

## Input device { #input }

`kind`, `encode`, `features` and `frame` are in the base class. Leave `kind` as it is: controllers check it.

| Base class | Controllers that take it | What to write |
| --- | --- | --- |
| `roboloom.inputs.base.JointInput` | `joint` and its subclasses | The joint names and unit, `safety_traits`, `open_bus` |
| `roboloom.inputs.base.PoseInput` | `pose_ik` | `open` (returns a [Reader](#reader)), `world_frame` (the name of the tracker's coordinate frame) |

`JointInput`:

| Attribute or method | Type or return value | Contents and unit | How often it is called | Required |
| --- | --- | --- | --- | --- |
| `safety_traits` | `SafetyTraits` | What the joints do when torque goes off (`torque_off`: `falls`, `stays`, `lets_go`) and when nothing commands them any more (`unattended`: `holds`, `torque_off`, `unknown`) | — (without it the import raises `TypeError`) | Yes |
| `__init__(name, cfg)` | — | Call `super().__init__(name, cfg, joint_names, unit)`. The unit is a text such as `"rad"` | On loading | Unless the YAML has `joints` and `unit` |
| `open_bus(mock)` | a bus | An object with `read_positions()` and `close()`. With `mock` true, a `MockBus` | Once, when the node starts. With mock devices also once in the follower's process, which starts where the leader is | Yes |
| `read_positions()` of the bus | `list[float]` | The position of every joint, in the order of the joint names and in the declared unit. The base class adds the time | `poll_hz` times a second; without `poll_hz`, the `control_hz` of the follower it drives | Yes |
| `close()` of the bus | — | Closes the device | Once at the end | Yes |

A leader whose motors run `control:` laws needs a Dynamixel-like bus, which also has `set_torque`, `read_register` and, depending on the law, `write_goal_positions` and `write_goal_currents`. Without them its node stops when it starts, and the error (`cannot run these control laws`) names the missing ones.

`Sample.value` from the Reader of a `PoseInput` holds these ten numbers (`roboloom.inputs.base.POSE_FIELDS`).

| Position | Value | Unit |
| --- | --- | --- |
| 0–2 | `x`, `y`, `z` | m (in `world_frame`) |
| 3–6 | `qx`, `qy`, `qz`, `qw` | quaternion |
| 7 | `gripper`; NaN without one | rad |
| 8 | `tracking`: whether the pose is tracked now | 1 or 0 |
| 9 | `engaged`: whether the operator has engaged teleoperation (the clutch) | 1 or 0 |

## Controller { #controller }

!!! warning "A direct subclass of `Controller` does not align anything"
    Its commands arrive right after `start`, however far the leader is from the follower. Only the follower's `limits` are left (it refuses a command beyond `max_jump` and moves to a nearer one at `max_speed`). To map joints, subclass `JointController`.

| Base class | What it gives you |
| --- | --- |
| `roboloom.controllers.joint.JointController` | The alignment before the first command (`alignment_tolerance`), the speed limit (`max_speed`), the time limit of the input (`input_timeout_ms`), the `state` of `status()`, `reset()` |
| `roboloom.controllers.base.Controller` | Only `command()`, which makes a command. Write the five above yourself, and add `input` to `keys`: `Controller.keys` does not have it |

| Attribute or method | Type or return value | Contents and unit | How often it is called | Required |
| --- | --- | --- | --- | --- |
| `update(intent, views, now_ns=None)` | `dict[str, Envelope]` | Follower name → `self.command(name, target, now_ns)`. `target` is a `list[float]` of all joints in the follower's unit. `{}` when nothing may move | For every sample of the input (`poll_hz` times a second), also outside an episode. Not while a follower has not reported yet, is silent or is latched | Yes |
| `reset()` | `None` | Send no command until it has aligned again | While a follower is latched (FAULT, ESTOP), on each of its states. Once when a follower falls silent | Yes |
| `status()` | `dict` | Fields for the operator screen, and the [`state`](#state) | 4 times a second | `state` is, for a controller that follows an input |
| `max_followers` | `int` or `None` | How many followers one controller may drive (default `None`: any number) | — | No |
| `observes()`, `observe(name, msg)` | `list[str]`, — | [Read other inputs or sensors](index.md#own-controllers) | For the newest sample of each | No |
| `uses_input`, `update_timed(views)` | `bool`, `dict[str, Envelope]` | [Command without an input](index.md#own-controllers) | `rate_hz` times a second | No |

The arguments of `update`:

| Argument | Contents |
| --- | --- |
| `intent.payload` | The input's values; `positions` (in the input's unit) of a `JointInput` |
| `intent.t_capture_ns` | When they were taken (ns) |
| `views[<follower>].positions` | The measured positions (in the follower's unit) |
| `views[<follower>].target` | The target the follower holds. Decide the next one from here. `None` when it holds none |
| `views[<follower>].velocities` | The measured velocities (unit/s). `None` for a robot that measures none |
| `views[<follower>].mode` | `HOLD`, `ACTIVE`, `HOMING`, ... |

### `state` of `status()` { #state }

| `state` | `start` |
| --- | --- |
| `following`, `ready`, `running` | Allowed. If `worst_diff` is given too, only while it is within `tolerance` |
| `aligning` | Refused. With `worst_joint`, `worst_diff` and `tolerance` the message says which joint is how far away |
| none | Refused (`controller is None; wait until ready`). Waiting does not help. A controller [without an input](index.md#own-controllers) that gives none is `ready` |
| `waiting_input`, `input_stale` | Refused. The node sets these itself when no input has come, or none for longer than `input_timeout_ms` (default 150) |

## Working examples { #examples }

They are in `examples/` of the repository. Both record with mock devices.

| Directory | Contents |
| --- | --- |
| `examples/own_sensor/` | A sensor that reads one number, `ForceSensor` (`my_force.py`) |
| `examples/own_controller/` | A controller with a low-pass filter on the command, `FilteredJoint` (`my_filter.py`), and the classes of a leader and a follower (`my_devices.py`) |

### A sensor that reads one number { #example-sensor }

```bash
uv run roboloom init lab_force --template examples/own_sensor
uv run roboloom record lab_force --mock --plain --task press --seconds 5
uv run roboloom check-dataset lab_force --mock
```

```python
# examples/own_sensor/my_force.py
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
# nodes/force.yaml
type: my_force:ForceSensor
port: SET_FORCE_PORT
fps: 50
```

```yaml
# nodes/recorder.yaml
max_age_ms:
  force: 200
```

To add it to a robot of yours:

1. Copy `my_force.py` next to its `config.yaml` and `force.yaml` into its `nodes/`.
2. Add `force: nodes/force.yaml` under `sensors` in `config.yaml`, and `force: 200` under `max_age_ms` in `nodes/recorder.yaml`.
3. Replace `SET_FORCE_PORT` in `nodes/force.yaml` with the real port. To try it with `--mock` first, add the `SET_FORCE_PORT` line of the example's `mock.yaml` to the robot's own `mock.yaml`.

It adds a column, and a dataset recorded without it is refused (`existing dataset schema differs`). Change `repo_id` and `output` in `config.yaml`, or add the sensor in an [option](../sensors/index.md#derived) with a `dataset` of its own.

### A controller that filters the command { #example-controller }

```bash
uv run roboloom init lab_teleop --template examples/own_controller
uv run roboloom record lab_teleop --mock --plain --task wave --seconds 5
uv run roboloom check-dataset lab_teleop --mock
```

```python
# examples/own_controller/my_filter.py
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

```yaml
# nodes/controller.yaml
type: my_filter:FilteredJoint
filter_s: 0.1
input: leader
followers: [arm]
alignment_tolerance: 0.3
max_speed: 1.5
command_deadline_ms: 100
input_timeout_ms: 150
```

- The filter runs **before** the base class. The alignment, the speed limit and the `state` stay those of `JointController`.
- Applied to the command the base class returns, it would lower the top speed below `max_speed`: every command starts again from the target the follower holds, so the filter would shorten each step.
- On a robot that has a `joint` controller, copy `my_filter.py` next to `config.yaml`, change `type` in the controller's YAML and add `filter_s` (s).

## Errors and where to correct them { #errors }

| Error | Where to correct it |
| --- | --- |
| `Can't instantiate abstract class ... abstract methods 'encode', 'features', ...` | Write the methods it lists in the class |
| `unknown keys type, fps; it reads port` | `keys` of the class: every key of the YAML (`(*Source.keys, "port")`) |
| `<class> does not set` `` `kind` `` | `kind` of the class |
| `max_age_ms.<name>: expected positive finite number` | A line for `<name>` under `max_age_ms` in `nodes/recorder.yaml` |
| `the episode could not be saved, so it was not recorded: ... is float64 (1,), features() says float32 (1,)` | `frame()` of the class: the columns, dtypes and shapes of `features()` |
| `<controller>: controller is None; wait until ready` | `status()` of the class: return a `state` |
