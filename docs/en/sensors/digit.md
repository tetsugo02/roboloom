# DIGIT

!!! note "Status: hardware-verified"
    <span class="status status--verified">Hardware-verified</span> Collection with the left and right DIGIT is checked on Rakuda2.

`DigitSensor` captures tactile images. On Linux it reads the device through V4L2 (`backend: v4l2`, the default there); `backend: sdk` uses `digit-interface` and requires the `digit` extra ([Installation](../get-started/installation.md)). Set different serial numbers for the left and right sensors.

```yaml
type: digit
serial: SET_DIGIT_LEFT_SERIAL
name: left
resolution: QVGA
height: 320
width: 240
fps: 60
latest_frame: true
```

| `resolution` | `height` | `width` |
| --- | --- | --- |
| `QVGA` | 320 | 240 |
| `VGA` | 640 | 480 |

Because frames are transposed (as `digit-interface.get_frame()` returns them), the configured height and width are in this order. Do not swap them back to the usual QVGA/VGA width/height notation. Choose `fps` from the values the SDK supports for that resolution (QVGA: 60 or 30, VGA: 30 or 15); with `backend: sdk` unsupported values are rejected on connection, with `backend: v4l2` at configuration load. With `backend: sdk` the requested `fps` does not take effect ([Backend](#backend)).

### Backend (`backend`) <span class="status status--verified">Hardware-verified</span> { #backend }

`backend` chooses how the stream is opened. Both deliver the same image orientation and go through the same seam check.

| `backend` | Opens with | Settings |
| --- | --- | --- |
| `sdk` (default outside Linux) | `digit-interface` (`digit` extra) | Requested but not checked. OpenCV 4.13 opens the device with FFmpeg, whose settings fail in silence: the stream runs at QVGA 60 fps whatever `fps` says, and resolution, buffer and LED requests have no effect |
| `v4l2` (default on Linux) | OpenCV's V4L2 backend, the device found by `serial` in `/sys/class/video4linux` | YUYV, the stream size of `resolution` and `fps` are set and read back; a device that reports other values is refused when it opens |

```yaml
type: digit
serial: SET_DIGIT_LEFT_SERIAL
backend: v4l2
resolution: QVGA
height: 320
width: 240
fps: 60          # QVGA: 60 or 30, VGA: 30 or 15
latest_frame: true
```

- With `v4l2` the configured `fps` is the real stream rate. Recordings made with `sdk` ran at 60 fps whatever `fps` said, so a configuration that says `fps: 30` now streams at 30 fps: one frame takes about 30 ms to transfer instead of 15 ms. Set `fps: 60` to keep the earlier rate.
- Use `v4l2` with `latest_frame: true` (the default). The driver keeps 4 buffers; reading them only once per publication tick lets the delay build up.
- `v4l2` leaves the buffer count and the LED brightness at the device defaults, as the `sdk` path does in practice.
- `name` is used by `sdk` only. `v4l2` does not import `digit-interface`.
- Checked on Rakuda2 (two DIGITs, QVGA, Linux, OpenCV 4.13): `v4l2` at 60 fps for 355 s and at 30 fps for 308 s delivered the configured rate with no failed read and no reopen, and the same orientation and brightness as `sdk`. VGA is unverified. In these single runs `sdk` delivered 24 frames with a [band](#band) in 428 s (and none in an earlier 170 s run), `v4l2` one in 663 s; that is too few runs to say `v4l2` has fewer.

Captured images are converted from BGR to RGB. When the node names are `digit_left` / `digit_right`, they are recorded in `observation.images.digit_left` / `observation.images.digit_right`.

Each DIGIT node also needs a `max_age_ms` entry in `nodes/recorder.yaml`; see "Recorder entry" in [Sensors](index.md).

The supported Rakuda2 configurations and how to combine DIGIT with gravity compensation are on the [robot page](../robots/rakuda2/index.md).

### Frames with a row seam <span class="status status--mock">Mock only</span> { #row-seam }

A DIGIT stream sometimes delivers frames that start in the middle of the sensor's rows: the image is rolled along the rows, with one seam row where most columns jump at once. It stays so until the stream is reopened. A transient form pastes a band of rows from elsewhere into a single frame. The cause is unknown; the same symptom is reported upstream without a fix ([digit-interface#10](https://github.com/facebookresearch/digit-interface/issues/10), [digit-design#39](https://github.com/facebookresearch/digit-design/issues/39)).

With `seam_check` (default `true`), each frame is checked for one row where most columns jump at once (`find_seam`), then for a band of pasted rows (`find_band`, [below](#band)):

```mermaid
flowchart LR
  A["read a frame"] --> B{"row seam?"}
  B -- no --> G{"band?"}
  G -- no --> C["send the sample<br/>keep it as the previous frame"]
  G -- yes --> H["drop the frame<br/>count bands"]
  H --> A
  B -- yes --> D["drop the frame<br/>count consecutive seams"]
  D --> E{"recover_after consecutive?"}
  E -- no --> A
  E -- yes --> F["close and reopen the stream<br/>discard warmup_frames frames"]
  F --> A
```

- A seamed frame is dropped: the node sends no sample. In the recorded dataset that row repeats the last valid DIGIT image with `observation.meta.<sensor>.valid` 0 ([Recorder entry](index.md#recorder)).
- After `recover_after` consecutive seamed frames the stream is closed and reopened, and `warmup_frames` frames are discarded (also at the first open). A clean frame resets the consecutive count; a band frame neither adds to it nor resets it.
- With [latest-frame delivery](index.md#latest-frame), starting a reopen discards any pending frame from the previous stream.
- A reopen that keeps failing for 5 s stops the node with an error.
- `seam_check: false` keeps the previous behaviour: every frame is sent and seams are not counted.

| Key | Default | Meaning |
| --- | --- | --- |
| `seam_check` | `true` | Check every frame; `false` keeps the previous behaviour |
| `recover_after` | `3` | Consecutive seamed frames that trigger a reopen (integer ≥ 1) |
| `warmup_frames` | `10` | Frames discarded after each open (integer ≥ 0) |

The keys are listed in [Configuration](../reference/configuration/sensors.md#digit).

On the operator screen's Status tab, the sensor row shows `seams N  recoveries M` (highlighted) once either count is non-zero, and `bands N` once a band was dropped. The sensor status carries `seams`, `recoveries`, `seam_row` (native row of the last seam), `bands` and `read_errors`.

A frame read that fails (the `sdk` backend raises when FFmpeg rejects a frame) is dropped like a seamed frame and counted in `read_errors`; `recover_after` failed reads in a row reopen the stream. Before this, one failed read ended the node. This path is tested with a fake device only.

These lines go to the node's stderr and to `digit.log` in the run's log directory (next to `dora.log`):

| When | Line |
| --- | --- |
| each reopen | `<name>: row seam at <row>, reopening the DIGIT stream (recovery <n>)` |
| the first dropped band, then at most one per 10 s | `<name>: dropped a frame with pasted rows: <n> native rows from <row> repeat the rows <shift> further on (bands <b>, seams <s>, recoveries <r>)` |
| the first of consecutive failed reads | `<name>: frame read failed: <error> (read errors <n>)` |
| node end, if anything was dropped | `<name>: closing; bands <b>, seams <s>, read errors <e>, recoveries <r>` |

`dora.log` holds a running node's stderr only when the node fails: dora keeps it in the run's temporary dataflow directory, which is removed at the end. `digit.log` keeps these lines, together for all DIGITs of the run; each sensor's own `<name>.log` has them too.

Validation so far: the thresholds were chosen on 36,524 recorded Rakuda2 DIGIT frames — they flag every rolled frame and the band tears, and no clean frame. The reopen path is tested with a fake device only; until it is checked on the robot, this feature stays Mock only.

#### Bands of pasted rows <span class="status status--verified">Hardware-verified</span> { #band }

In the transient form, some native rows of one frame (a few to more than 100, sometimes several bands; the edges can fall mid-row) carry the rows 50, 100, 150 or 200 further on, circularly (row r shows row (r + 50k) mod 240). The next frame is clean. In uncompressed QVGA recordings the pasted rows are byte copies of those rows, so they repeat elsewhere in the same frame. A small band can stay under `find_seam`'s thresholds, and several bands spread its seam row.

`find_band` compares each native row with the rows 50k further on (every second column, mean absolute difference over the 3 channels):

| Rows count as copies when | Threshold |
| --- | --- |
| the frame alone | mean difference ≤ 4 grey levels |
| against the last accepted frame (the reader passes it) | ≤ 8, and the same two rows of the previous frame differed by ≥ 10 more |

- Two or more consecutive copied rows make a band. Rows that are mostly saturated (0–1 or 254–255) are no evidence, and a shift where more than 75 % of the rows match (uniform rows, such as a covered sensor) is ignored.
- A band frame is dropped like a seamed one, but it lasts one frame: it does not count towards `recover_after`, so contact cannot trigger reopens through it. A reopen clears the previous frame.
- It takes about 0.2 ms per clean QVGA frame and up to 0.5 ms when the previous frame is compared (measured on the development desktop CPU; `find_seam` takes about 1.2 ms), numpy only.
- The shift is computed from 32,000 bytes (50 QVGA rows of YUYV). VGA gets 25-row steps; that is unverified, and a wrong step only misses bands.
- Not found: bands of about one row, and a band whose source rows are themselves overwritten by another band (no copy is left in the frame).

Checked on Rakuda2 (QVGA, two DIGITs, raw frames saved before the check, 60 fps): in a 428 s `sdk` run 24 frames carried a band (22 of them 6 rows or wider) and all were dropped, 11 by `find_seam` and 13 only by `find_band`; over that run and two `v4l2` runs (663 s) no clean frame was dropped and no band reached the recorded dataset.

Checked offline:

| Data | Result |
| --- | --- |
| Uncompressed QVGA recordings (robopy HDF5), 103,744 frames, much contact | the 2 known band frames found (one through `find_seam`), no other frame flagged |
| 2,016 of those frames per case with 1–4 synthetic bands (byte copies, mid-row edges) | 4–100 rows: 99.4–100 % from the frame alone, 99.8–100 % with the previous frame (`find_seam`: 0–44 %); 2 rows: 43–87 % / 62–97 % |
| 12 known band frames in roboloom MP4 recordings (lossy), also with σ 1.6 noise added | 12 of 12 with the previous frame, 11 of 12 from the frame alone |
| 7,390 normal MP4 frames, with and without added noise | none flagged |

### Image storage

Set `storage: video | image` in each image sensor's node YAML (RealSense, DIGIT, V4L2 including Pika wrist cameras). The default is `video`: the existing lossy MP4 encoding. `image` embeds lossless PNG frames in Parquet; use it for DIGIT/background pixel differences. Formats can be mixed in one dataset. Invalid values are refused at configuration load, including `validate`.

PNG generally needs more disk space and PNG compression/write work; actual size and throughput depend on image content and hardware. As an uncompressed RGB reference, 320×240×3 at 30 dataset fps is 6.9 MB/s per sensor (640×480: 27.6 MB/s); these are not measured PNG rates. LeRobot uses PNG compression level 6 for `image`. Changing storage changes the feature dtype: choose a separate dataset `output`; resume into the previous schema is refused.

Live observations remain HWC uint8 RGB, and LeRobot dataset reads return CHW float32 in [0, 1] for either format by default. Checkpoint inputs remain `VISUAL`. Storage was tested with mock/synthetic frames only, without hardware.

The codec of `video` MP4s (H.264 by default, or AV1) is chosen with the recorder's [`video_codec`](../reference/configuration/recorder.md#video-codec).

[Configuration](../reference/configuration/sensors.md#image-storage)
