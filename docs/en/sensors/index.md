# Sensors

A sensor is a node that captures observations such as camera or tactile images. The recorder aligns them to the dataset rows, and a policy gets those chosen with `observe`. Images are handled as HWC, 3-channel RGB. An image sensor's `fps` sets the camera's requested rate and the node's publication rate; the configuration's `dataset_fps` is the recording rate.

| Sensor | `type` | Output | Status |
| --- | --- | --- | --- |
| [RealSense](realsense.md) | `realsense_rgb` | RGB camera image | <span class="status status--verified">Hardware-verified</span> |
| [DIGIT](digit.md) | `digit` | Tactile RGB image | <span class="status status--verified">Hardware-verified</span> |
| [Audio](audio.md) | `mel_mono`, `pcm_mono` | Mel spectrogram, PCM | <span class="status status--dev">In development</span> |
| [Pika wrist cameras](pika-cameras.md) | `v4l2_rgb`, `realsense_rgb` | Fisheye and D405 RGB images | <span class="status status--dev">In development</span> |
| [Web camera](webcam.md) | `opencv_rgb` | RGB camera image | <span class="status status--dev">In development</span> |
| [Computed from other nodes](#derived) | `module:Class` | what your class computes | <span class="status status--mock">Mock only</span> |
| [A sensor of your own](../contribution/own-classes.md#sensor) | `module:Class` | what your class reads | <span class="status status--mock">Mock only</span> |

## By robot { #by-robot }

| Robot | RealSense | DIGIT | Audio | Pika wrist cameras | Web camera |
| --- | --- | --- | --- | --- | --- |
| [Rakuda2](../robots/rakuda2/sensors.md) | <span class="status status--verified">Hardware-verified</span> | <span class="status status--verified">Hardware-verified</span> | <span class="status status--dev">In development</span> | — | <span class="status status--dev">In development</span> |
| [PiPER + Pika Gripper](../robots/piper/index.md) | <span class="status status--dev">In development</span> | — | <span class="status status--dev">In development</span> | <span class="status status--dev">In development</span> | <span class="status status--dev">In development</span> |
| [Pika Sense in the hand](../tutorials/pika-handheld.md) | — | — | — | <span class="status status--dev">In development</span> | — |

Audio and the web camera can be added to any robot's configuration. The table that also covers the kinds of policies is the [Support matrix](../get-started/support-matrix.md).

## Latest-frame delivery <span class="status status--mock">Mock only</span> { #latest-frame }

DIGIT and OpenCV USB cameras use a dedicated thread to read as fast as each camera delivers frames. The thread checks RGB shape and dtype and keeps one valid frame. At each `fps` tick, the node publishes the newest frame if it has an update. Set [`latest_frame: false`](../reference/configuration/sensors.md#latest-frame) to read synchronously.

`Envelope.t_capture_ns` records the monotonic time just after the SDK returns a frame. The interval since physical exposure includes any wait before the SDK returned it. The recorder and policy use this timestamp for `max_age_ms`.

| Status field | Meaning |
| --- | --- |
| `capture_rate_hz` | Valid frames captured in the last second |
| `rate_hz` | Actual node publication rate |
| `overwritten_frames` | Total frames replaced before publication. Normal frame skipping also increases this count |
| `latest_frame_age_ms` | Time since the SDK returned the latest frame |

Capture errors propagate to the node on its next read. The capture thread releases the camera when it exits. Shutdown raises `TimeoutError` if the SDK call keeps the thread from exiting within two seconds.

## A sensor computed from other nodes <span class="status status--mock">Mock only</span> { #derived }

A value that needs several nodes (the position of the hand from the joints, the difference of two touch sensors) is written once, as a sensor that opens no device. The dataset, a policy that lists it in `observe` and the viewer get the same value under the same name.

```mermaid
flowchart LR
  F["follower"] --> G["grip_touch<br/>compute"]
  L["digit_left"] --> G
  R["digit_right"] --> G
  G --> D["recorder"]
  G -. observe .-> P["policy"]
  G --> V["viewer"]
```

Write a subclass of `roboloom.sensors.derived.DerivedSensor`, for example in `.roboloom/<robot>/my_sensors.py` ([where a class of your own is found](../contribution/index.md#own-types)).

```python
import numpy as np

from roboloom.sensors.derived import DerivedSensor


class GripTouch(DerivedSensor):
    """The gripper's position and how much the two touch images differ."""

    def compute(self, inputs):  # the newest message of each input, by node name
        grip = self.sources["follower"].joint_names.index("r_arm_grip")
        position = inputs["follower"].payload["positions"][grip]
        left = inputs["digit_left"].payload["image"].astype(np.float32)
        right = inputs["digit_right"].payload["image"].astype(np.float32)
        return np.array([position, np.abs(left - right).mean()], np.float32)

    def encode(self, sample):  # what the node sends
        return {"value": sample.value}

    def features(self, dataset_fps):  # the columns of the dataset
        return {
            f"observation.{self.name}": {
                "dtype": "float32",
                "shape": (2,),
                "names": ["grip", "touch_difference"],
            }
        }

    def frame(self, msg, dataset_fps):  # one row; msg is None before the first sample
        value = msg.payload["value"] if msg else np.zeros(2, np.float32)
        return {f"observation.{self.name}": value}
```

```yaml
# nodes/grip_touch.yaml
type: my_sensors:GripTouch
fps: 30
inputs: [follower, digit_left, digit_right]
```

```yaml
# config.yaml: a new column needs a dataset of its own
options:
  touch:
    help: record the gripper's position and the touch difference
    requires: [digit]
    set:
      sensors.grip_touch: nodes/grip_touch.yaml
    dataset: touch
```

```yaml
# nodes/recorder.yaml
max_age_ms:
  grip_touch: 250
```

| In `compute` | What it holds |
| --- | --- |
| `inputs[<name>].payload` | What the node sent. A follower or a joint input: `positions`, in its unit (a follower also `velocities`, `target` and `mode`). A pose input: `position`, `quaternion`, `gripper` and `tracking` (false while the tracker is lost: the pose is then the last one seen, although its capture time is new, so return `None`). A camera or touch sensor: `image` (HWC uint8 RGB) |
| `self.sources[<name>]` | The configured node: `joint_names`, `unit`, a follower's `kinematics()`. It can be used in `features` too |

- `compute` runs at most `fps` times a second, once every input has sent something and only when one of them is new. `None` sends no sample. An exception stops the node, like a failed device read.
- The sample's capture time is that of its **oldest** input. A value computed from an input that stopped is therefore recorded as missing after `max_age_ms`, and a policy that observes it stops sending commands, however recently it was computed. Set `max_age_ms` to the longest one of the inputs plus one period of this sensor or more.
- In the node's status `age_ms` is the age of that oldest input, and `waiting_for` names the inputs that have sent nothing yet.
- `inputs` takes operator inputs, followers and sensors that read a device. Loading refuses the sensor itself, another sensor of this kind, and a node that is not in use, such as a sensor left out with `--sensors`.
- What one model needs (normalization, resizing or cropping images) belongs to the policy ([From a recording to your own model](../policy/custom.md#from-recording-to-model)).
- It runs in the dataflow, with mock devices too. `InProcessSession.from_yaml` refuses it unless you pass a reader for it in `sensors`.

## Recorder entry { #recorder }

Every sensor needs an entry under `max_age_ms` in `nodes/recorder.yaml`, keyed by its node name. It is the oldest a sample may be, in ms, to be used for a dataset row; an older one is recorded as missing (`valid` 0; the value repeats the last valid sample, zeros only before the first one). Inputs and followers need one too. Without it, loading the configuration fails with `max_age_ms.<name>: expected positive finite number` (for example `max_age_ms.digit_left: expected positive finite number`) and names the file to correct.

```yaml
max_age_ms:
  leader: 200
  follower: 200
  camera: 200
  digit_left: 200
  digit_right: 200
```

The Rakuda2 template already has the entries for `camera`, `digit_left` and `digit_right`. When you add a sensor or rename its node, add or rename its entry as well. Entries for nodes that are not in the configuration are ignored, so the template keeps the entries of every option (such as `digit_left` without the `digit` option); a misspelled name is ignored in the same way, and loading then reports the correctly named node's entry as missing.

The codec of `storage: video` images (AV1 or H.264) is chosen with `video_codec` in the same `nodes/recorder.yaml` ([Video codec](../reference/configuration/recorder.md#video-codec)).
