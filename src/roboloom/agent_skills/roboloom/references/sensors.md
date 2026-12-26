# Sensors

A sensor is a node under `sensors:` in `config.yaml`; its YAML `type` picks the driver.
The node name becomes the dataset feature name. RealSense uses the `hardware` extra; audio uses `audio` (also retained in `hardware` for PCM)
(`pyrealsense2`, `sounddevice`); DIGIT uses the `digit` extra (`digit-interface`,
from a fork that depends on opencv-python-headless; see [installation.md](installation.md)):

```bash
uv add git+https://github.com/tetsugo02/roboloom.git --tag v0.3.0 --extra record --extra hardware --extra digit
```

OpenCV (`opencv-python-headless`) is a core dependency for `opencv_rgb` and `v4l2_rgb`.
Camera access alone needs no extra and does not use pysurvive. D405 RGB still needs `hardware` for pyrealsense2.

| `type` | Device | Status | Feature |
| --- | --- | --- | --- |
| `realsense_rgb` | Intel RealSense, colour only | Hardware-verified (Rakuda2) | `observation.images.<name>` (video by default; H×W×3 RGB) |
| `digit` | DIGIT tactile sensor | Hardware-verified (Rakuda2) | `observation.images.<name>` (video by default; H×W×3 RGB) |
| `opencv_rgb` | USB / built-in webcam, Linux/macOS/Windows driver | Mock only; hardware unverified | `observation.images.<name>` |
| `v4l2_rgb` | UVC camera via V4L2/OpenCV (Pika wrist fisheye) | In development, mock only | `observation.images.<name>` |
| `pcm_mono` | Microphone via `sounddevice` | In development, mock only | `observation.audio.<name>` (int16) |
| `mel_mono` | The same as a mel spectrogram (`librosa`: `audio` extra only) | In development, mock only | `observation.audio.<name>` (float32, `[n_mels, n_frames]`) |
| `module:Class` | None: [computed from other nodes](#computed-from-other-nodes) | Mock only | the class's `features()` |

Common rules:

- `fps` sets the camera's requested and node publication rates. `dataset_fps` sets the recording rate.
- Every sensor needs an entry in `nodes/recorder.yaml` `max_age_ms` (`<name>: <ms>`), or
  loading fails.
- Serials and device paths must be explicit and unique across the configuration
  (`SET_...` values and duplicates are refused). `roboloom probe` does **not** read
  sensors; it is for Dynamixel, PiPER and Pika buses.
- `--mock` / `mock=True` gives black frames (zeros) of the configured shape; a real frame
  of another shape or dtype stops the node.
- Adding a sensor that changes recorded features needs its own option `dataset:` name
  ([configuration.md](configuration.md)).

## RealSense RGB (`realsense_rgb`)

```yaml
type: realsense_rgb
serial: SET_REALSENSE_SERIAL   # required
width: 640                     # required
height: 480                    # required
fps: 30                        # required
```

- Opens the colour stream as `rgb8` with this size and rate; choose a combination the
  device supports. No depth, point clouds or intrinsics are recorded.
- Serial: `rs-enumerate-devices` (librealsense tool).
- Warns when the camera is not on USB 3 (frames may drop).
- The Pika D405 is expected to work with this type but is unverified on hardware.

## DIGIT (`digit`)

```yaml
type: digit
serial: SET_DIGIT_LEFT_SERIAL  # required; left and right differ
name: left                     # optional label passed to digit-interface (sdk only)
backend: v4l2                  # v4l2 (default on Linux) or sdk (digit-interface, digit extra; default elsewhere)
resolution: QVGA               # QVGA (default) or VGA
height: 320                    # must match resolution
width: 240
fps: 60                        # the real stream rate with v4l2
seam_check: true               # drop seamed frames, reopen a rolled stream (default true)
recover_after: 3               # consecutive seamed frames before a reopen (default 3)
warmup_frames: 10              # frames discarded after each open (default 10)
```

| `resolution` | `height` | `width` | `fps` (both backends) |
| --- | --- | --- | --- |
| `QVGA` | 320 | 240 | 30, 60 |
| `VGA` | 640 | 480 | 15, 30 |

- `height`/`width` are transposed on purpose (`get_frame()` transposes); do not "fix"
  them. A mismatch is refused at load; an unsupported `fps` is refused on connect
  (`sdk`) or at load (`v4l2`).
- `backend: sdk` (default outside Linux): digit-interface opens the device through OpenCV without a
  backend; OpenCV 4.13 picks FFmpeg and every setting fails in silence, so the stream runs
  at QVGA 60 fps whatever `fps` says. Existing recordings were made this way.
- `backend: v4l2` (default on Linux; Hardware-verified on Rakuda2 at QVGA 60 and 30 fps, VGA
  unverified): OpenCV's V4L2 backend on the
  `/dev/videoN` whose USB parent has this `serial` (`/sys/class/video4linux`, `index` 0);
  sets YUYV, the stream size and `fps`, reads them back and refuses a mismatch. Buffer
  count and LED stay at the device defaults; does not import digit-interface. Keep
  `latest_frame: true` (4 driver buffers read once per tick build up delay). `fps` is
  the real stream rate (`sdk` recordings ran at 60 fps whatever `fps` said; `fps: 60` keeps it).
- Frames are converted BGR → RGB.
- Serial: the label on the sensor, or
  `uv run python -c "from digit_interface import DigitHandler; print(DigitHandler.list_digits())"`.
- On Rakuda2 the nodes are `digit_left`/`digit_right`, enabled by option `digit`
  ([robots/rakuda2.md](robots/rakuda2.md)).
- Row-seam recovery (Mock only): a frame with one row where most columns jump at once
  (a rolled stream, or a pasted band of rows) is dropped — the node sends no sample, so the
  recorded row repeats the last valid image with `observation.meta.<name>.valid` 0. After
  `recover_after` consecutive seamed frames the stream is closed and reopened, discarding
  `warmup_frames` frames (also at the first open); a reopen that keeps failing for 5 s stops
  the node. `seam_check: false` keeps the previous behaviour. Thresholds were chosen on
  36,524 recorded Rakuda2 DIGIT frames; the reopen path is tested with a fake device only.
- Band drop (Hardware-verified on Rakuda2 at QVGA, VGA unverified): with `seam_check`, a frame
  whose native rows repeat the rows 50/100/150/200 further on (circularly) in the same frame
  (`roboloom.sensors.tactile.seam.find_band`, also compared with the last accepted frame) is
  dropped too. It lasts one frame, so it does not count towards `recover_after`; status key
  `bands`.
- The sensor status shows `seams N  recoveries M` once either is non-zero and `bands N` once a
  band was dropped. Lines go to `digit.log` in the run's log directory (all DIGITs together)
  and to stderr, so also to `<name>.log`: each reopen logs
  `<name>: row seam at <row>, reopening the DIGIT stream (recovery <n>)`; the first band and
  then at most one line per 10 s log `<name>: dropped a frame with pasted rows: ...` with the
  running totals; the node end logs the totals. The cause is
  unknown; reported upstream without a fix:
  [digit-interface#10](https://github.com/facebookresearch/digit-interface/issues/10),
  [digit-design#39](https://github.com/facebookresearch/digit-design/issues/39).

## V4L2 fisheye (`v4l2_rgb`) – in development, mock only

```yaml
type: v4l2_rgb
device: /dev/v4l/by-path/...-video-index0   # required; or /dev/v4l/by-id/...
format: MJPG                                 # MJPG (default) or YUYV
width: 640
height: 480
fps: 30
```

- Use a stable `/dev/v4l/by-path/` or `by-id/` path, not `/dev/video<n>`. A by-path and
  by-id name of the same camera count as one device.
- Opening sets format, size and rate and refuses a camera that delivers anything else
  (OpenCV would silently fall back). The capture thread drains incoming frames by default. A failed read after 1 s without a frame
  stops the node ("cable or camera lost").
- Find paths and modes: `ls -l /dev/v4l/by-path/`,
  `v4l2-ctl -d <device> --list-formats-ext` (package v4l-utils; ask an administrator).
- Tested only with a fake OpenCV and mock devices. Unverified on hardware: delivered
  modes, which `video-index` gives frames, USB bandwidth with several cameras, MJPG
  decode latency. Tell the user before relying on it. See
  [robots/piper-pika.md](robots/piper-pika.md) and [robots/handheld.md](robots/handheld.md).

## Microphone (`pcm_mono`, `mel_mono`) – hardware unverified

```yaml
type: pcm_mono
device: mock-microphone  # required string; on hardware a sounddevice device name
sample_rate: 16000     # required
channels: 1            # required, must be 1
```

- Records one int16 chunk of `sample_rate / dataset_fps` samples per frame (no `fps`
  key; the rate is `dataset_fps`). Missing samples are zero-padded.
- Documented PCM/mel capture is verified with synthetic and mock data; physical microphones remain unverified.

## Computed from other nodes

`DerivedSensor` (Mock only) opens no device: it computes a value from the newest samples of
the nodes in `inputs`, so the dataset, the policy (`observe`) and the viewer share one
definition. Use it instead of repeating the computation in a policy and in a script that
converts the recording. A change to one source alone needs only a subclass of its sensor
(override `features()` and `frame()`).

```yaml
# nodes/grip_touch.yaml; in config.yaml `sensors:` or an option's `set:` (with `dataset:`)
type: my_sensors:GripTouch     # .roboloom/<robot>/my_sensors.py, or an installed module
fps: 30                        # required; computes at most this often
inputs: [follower, digit_left, digit_right]   # required
```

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

- `inputs[name]` is the `Envelope` the node published: `payload["positions"]` (follower, joint
  leader), `position`/`quaternion`/`gripper`/`tracking` (pose input; while `tracking` is
  false the pose is the last one seen with a new capture time: return `None`), `image` (HWC
  uint8 RGB).
  `self.sources[name]` is the configured node (`joint_names`, `unit`, `kinematics()`), also
  usable in `features`.
- `compute` is called once every input has sent something and one of them is new; `None`
  sends nothing; an exception stops the node.
- `t_capture_ns` is that of the oldest input, so a value computed from an input that stopped
  turns `valid` 0 and `stale_observation` after `max_age_ms.<name>`. Set that to the longest
  one of the inputs plus one period of this sensor or more.
- Status: `age_ms` is the age of the oldest input, `waiting_for` the inputs still silent.
- Refused at load: `inputs` naming the sensor itself, another derived sensor, a controller,
  or a node not in use (left out by `--sensors`, removed by an option).
- Extra YAML keys: `keys = (*DerivedSensor.keys, "joint")`.
- Model-specific normalization and resizing stay in the policy.

New sensor types: [extending.md](extending.md); in-process readers:
[in-process.md](in-process.md).

## Latest-frame delivery

`digit`, `opencv_rgb` and `v4l2_rgb` accept the boolean `latest_frame` (default `true`, Mock only).
Each real device has a capture thread that keeps one shape-checked RGB frame. On each publication
tick, the node sends the latest frame if it has advanced. Set `latest_frame: false` for a synchronous
read on each tick. RealSense and mock devices use synchronous reads.

`fps` sets the camera's requested rate and node publication rate. `dataset_fps` and policy timing
are independent. The sample carries the SDK reception time, taken before RGB conversion, through to
`Envelope.t_capture_ns` and the recorder/policy age checks. SDK reception can lag physical exposure.

Status reports `capture_rate_hz` over the last second, actual publication `rate_hz`,
`overwritten_frames` from normal frame skipping, and `latest_frame_age_ms`. DIGIT also reports
`seams`, `recoveries` and `bands` with seam checking enabled. A reopen removes any unread frame from the
old stream. The capture thread owns device cleanup, and a stalled SDK call can cause
`close()` to time out after two seconds.

### Image storage

Set `storage: video | image` in each image sensor's node YAML (RealSense, DIGIT, V4L2 including Pika wrist cameras). The default is `video`: the existing lossy MP4 encoding. `image` embeds lossless PNG frames in Parquet; use it for DIGIT/background pixel differences. Formats can be mixed in one dataset. Invalid values are refused at configuration load, including `validate`.

PNG generally needs more disk space and PNG compression/write work; actual size and throughput depend on image content and hardware. As an uncompressed RGB reference, 320×240×3 at 30 dataset fps is 6.9 MB/s per sensor (640×480: 27.6 MB/s); these are not measured PNG rates. LeRobot uses PNG compression level 6 for `image`. Changing storage changes the feature dtype: choose a separate dataset `output`; resume into the previous schema is refused.

Live observations remain HWC uint8 RGB, and LeRobot dataset reads return CHW float32 in [0, 1] for either format by default. Checkpoint inputs remain `VISUAL`. Storage was tested with mock/synthetic frames only, without hardware.

The MP4 codec of `video` (H.264 by default, or AV1) is `video_codec` in the recorder YAML: see [configuration](configuration.md#video-codec).

## Web camera (`opencv_rgb`)

Install `uv add git+https://github.com/tetsugo02/roboloom.git --tag v0.3.0`; OpenCV is a core dependency. Required: `device` (non-negative integer;
Linux also accepts `/dev/` paths), positive integer `width`, `height`, and positive `fps`.
Optional `backend: auto` selects Linux V4L2, macOS AVFoundation, Windows MSMF;
Windows also allows `dshow`. No fallback. Optional `format: MJPG | YUYV` defaults to
backend choice. A backend that does not match the OS, or a `/dev/` path outside Linux,
passes config loading/mock and raises `ValueError` only when the real camera opens; use
`backend: auto` for configs shared across OSes. Unavailable/mismatched fps or format warns (format
warnings name the reported FOURCC); actual frame dimensions
and uint8 RGB contract are strict. `storage: video | image` defaults to video.

Use `roboloom.sensors.vision.opencv.OpenCVRGB(name, cfg).open(mock=False, dataset_fps=10)`
as a Reader and always close it in `finally`. Mock needs no OpenCV. Use
[`latest_frame`](#latest-frame) for background capture. A failed SDK read more than one
second after the last valid frame raises `ConnectionError`. Reconnection is manual,
and camera timestamps use each stream's SDK reception times. Indices may change. Use stable
Linux paths. Set Recorder `max_age_ms` for the node. Changing size/storage requires
separate dataset output. Hardware is unverified on all three OSes; full Windows Session
support is excluded (Unix FIFO/process APIs). Docs: `docs/*/sensors/webcam.md` (in development).
Never open a camera without user authorization.

mel_mono uses float32[n_mels, n_frames], ascending frequency, with defaults 44100 Hz, 1 second, 64 bins, n_fft=2048, hop_length=690, fmax=15000. Install the audio extra. Select independently through sensors/observe.
