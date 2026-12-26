# Configuration

## `config.yaml`

```yaml
repo_id: local/rakuda2
output: datasets/rakuda2        # relative to this file
dataset_fps: 15                 # a whole number; 12.5 is refused at load
# mode: hardware                # default; `mode: mock` also valid; --mock / mock= win
inputs:
  leader: nodes/leader.yaml
controllers:
  controller: nodes/controller.yaml
followers:
  follower: nodes/follower.yaml
sensors:
  camera: nodes/camera.yaml
# estimators: {}                # only for the paused bilateral feature
recorder: nodes/recorder.yaml
session: nodes/session.yaml
# viewer: nodes/viewer.yaml     # optional live view in Rerun (mock only; or option `viewer`)
# hooks: nodes/hooks.yaml       # optional episode hooks (mock only; see "Episode hooks")
options: {}                     # see below
```

- Only these top-level keys are accepted: `repo_id`, `output`, `dataset_fps`, `mode`,
  `trackers`, `inputs`, `controllers`, `followers`, `sensors`, `estimators`, `recorder`, `session`,
  `viewer`, `hooks`, `options`. Anything else is refused at load.
- **Node names** (keys under the roles) are dora IDs and dataset feature names: letters,
  digits, `-`, `_`. Reserved: `recorder`, `session`, `viewer`, `action`, `tick`, names starting with
  `action_`, names ending in `_status`, and `hooks` where episode hooks are configured.
- Each node YAML has a `type`:
  - followers: `rakuda2_follower`, `piper_follower`, `pika_gripper_follower`
  - inputs: `rakuda_mini`, `pika_sense`
  - controllers: `joint`, `pose_ik`, `policy`
  - sensors: `realsense_rgb`, `digit`, `opencv_rgb`, `v4l2_rgb`, `pcm_mono`, `mel_mono`
- Several followers are allowed; **each follower is driven by exactly one controller**.
  `followers: {}` records inputs and sensors only (no `action`, no controllers; inputs need
  `poll_hz`, sensors `fps`).
- A mock leader stays still, so `--mock` recordings hold constant values. For motion, give
  a `rakuda_mini` input `mock_motion: {amplitude: 60, period_s: 8}` (counts, s; optional
  `joints: [...]`; best in an experiment's `nodes.inputs.leader`). Mock only: it does
  nothing on hardware. Keep twice the amplitude below `alignment_tolerance`, and on
  current-mode joints `amplitude * 2π / period_s` below `max_velocity` (else the node stops
  as on a runaway). Joints held by `law: position`, or `current_position` without `target`,
  stay still, and naming one is refused.
- `rakuda2_follower` and `rakuda_mini` use all 17 joints unless `joints: [...]` names some;
  the follower then needs `unused: hold | torque_off` for the others (mock only):
  [robots/rakuda2.md](robots/rakuda2.md#using-only-some-of-the-joints-mock-only).
- `validate` checks configuration and dataflow consistency without opening devices. It
  does not check EEPROM against hardware, image capture or stopping behaviour.

## Controllers and followers

| Controller | Drives | Notes |
| --- | --- | --- |
| `joint` | exactly one follower | follower joints follow the input joints of the same name (optional `joints` table of `{leader, follower, sign, offset}` for other names/signs/offsets, plus `scale` on every joint for a leader of another gear ratio or unit: target = sign × scale × leader + offset; an entry may set its own `alignment_tolerance`, e.g. a gripper holding an object; optional `unit`, the follower's); `alignment_tolerance`, `pickup_blend_s` (0 s, Mock only, fades the catch gap during takeover), `max_speed`, `command_deadline_ms`, `input_timeout_ms`, `follower_timeout_ms` (150), optional `couplings`, `home` |
| `pose_ik` | one arm + optional gripper | hand-held pose → IK (in development) |
| `parts` | exactly one, split into parts (mock-verified only) | `parts: [a.yaml, b.yaml]` (inner controller files); each inner controller has `followers: [<follower>.<part>, ...]` and its own `input`; parts come from the follower model (Rakuda2: `body`, `right_arm`, `right_gripper`, `left_arm`, `left_gripper`) or the follower YAML's `parts: {name: [joints]}`; a joint has at most one inner controller, undriven joints hold, and a part whose controller stopped commanding (input lost, released, or past its `command_deadline_ms`) gets the follower's held target, not its old one; no inner `home`/`feedback` |
| `policy` | every follower, in configuration order | `factory`, `kwargs`, `observe`, `rate_hz`, `interpolation_multiplier`, `action_horizon`, `max_speed` per follower, `command_deadline_ms`, optional `observation_history` (1), `hold` ([]), `inference` (sync\|async), `replan_at` (auto), `interpolation` (linear\|pchip) |

Teleop outside an episode is available when every controller follows operator input
(Mock only). This covers `joint`, `pose_ik`, `parts` with operator-driven inner
controllers, and custom controllers with `follows_operator()` returning true.
A policy with `teleop:` supports taking over and handing back to the policy.
Its optional [`teleop_sync`](policy.md#leader-sync) mapping (Mock only) requires
`teleop` with actuated joint leaders. The generic keys are `max_speed`,
`settle_tolerance`, `timeout_s`, `settle_s`, `hold_s`, and `release_s`.
Nest `kp_mA_per_count`, `max_mA`, and `kd_mA_per_count_s` under `leader:` for
driveable current-law groups. `leader.triggers: true` requires mapped return-spring
joints outside `teleop_hold`. With a passive joint leader, use `pickup_blend_s`.

A multi-follower controller sends nothing until every follower reported state, and stops
commanding all of them when one latches `FAULT`/`ESTOP` or goes stale; it waits to
re-align before commanding again.

`home.pose` sets the default pose file. Candidates are discovered alongside it,
typically in `poses/<follower>/*.yaml`. Set `home.choices` to a non-empty list of
pose names (file stems) to filter the candidates. Include the default name. A
named move requires the same name on every homing follower.

## Units

Every follower and input declares its joint unit (no default). Rakuda2:
`dynamixel_count`; PiPER and Pika Gripper: `rad`. A controller's `unit` must equal its
input's and follower's; a follower refuses commands in another unit.

Speed limits use the follower's unit per second. The leader sync trajectory
uses the leader's unit per second.

| Where | Limits |
| --- | --- |
| follower `limits[].max_speed` (per joint) | safety clamp, last line of defence – keep it above the controller's |
| `joint` controller `max_speed` | teleoperation target change per period |
| `policy` controller `max_speed: {follower: value}` | policy target change per period |
| controller `home.max_speed` | move to a saved pose (≤ controller `max_speed`); `home.tolerance` required |
| policy `teleop_sync.max_speed` | leader's sync trajectory, in leader units/s (Mock only) |

## Node files built on another (`extends`)

A node file may start from another one in the same directory and say only what differs:

```yaml
# nodes/leader_gravity.yaml
extends: leader.yaml
without: [registers.operating_mode]   # optional: dotted keys of the base to drop
registers: {current_limit: {r_arm_sh_pitch1: 150}}
control:
- group: right_arm        # same-named group of the base; its joints stay as written there
  law: gravity_comp
```

Mappings merge key by key; lists of mappings named by `group` or `name` (`control`,
`limits`) merge entry by entry, new names last; everything else is replaced. Chains are
allowed, circles and bases in another directory refused. To remove or reorder base
entries: `without: [control]` and write the list again. Prefer this over copying a node
file: keep ports, motor ids and registers in the base only. The Rakuda2 template's
`leader_gravity.yaml` and `policy_teleop.yaml` are built this way.

## Launch options

```yaml
options:
  digit:
    help: record the left/right DIGIT tactile sensors
    set:
      sensors.digit_left: nodes/digit_left.yaml
      sensors.digit_right: nodes/digit_right.yaml
    dataset: digit
  gravity:
    help: gravity-compensated leader arms (after the measurement steps of README.md)
    set:
      inputs.leader: nodes/leader_gravity.yaml
  policy:
    help: a learned policy drives the follower (`roboloom infer` turns this on)
    conflicts: [gravity]
    set:
      inputs.leader: null          # null removes the node
      controllers.controller: null
      controllers.policy: nodes/policy.yaml
    dataset: eval
```

| Key | Meaning |
| --- | --- |
| `help` | shown in the launcher |
| `default` | `true` = on when nothing is chosen (default `false`) |
| `requires` / `conflicts` | enabled together / disabled together |
| `set` | `<role>.<node>` → node file, or `null` to remove; bare keys `viewer` and `hooks` → that service's node file or `null` |
| `dataset` | appended (`-name`, declaration order) to `repo_id` and `output` |

Rules: unknown names are errors; two options setting one node differently is an error
unless one requires the other (the dependent wins); disabling an option disables those
that require it; an option that changes recorded features **must** have a `dataset`.

### Experiment files

Keep `.roboloom/<robot>/` for the robot's own settings (ports, measured values, limits,
poses). What an experiment changes goes into `configs/roboloom/<name>.yaml` of the
project; run it with `roboloom infer --experiment <name>` (also `record`, `validate`,
`check-dataset`, `delete-episodes`, `label`, `results`; a word with `/` or ending `.yaml`
is a path).

```yaml
help: evaluation of the drawer policy
robot: rakuda2                      # .roboloom/rakuda2; a robot on the command line wins
options: [policy_teleop, digit]     # launch options; `policy` alone has no inputs.leader
dataset: {root: data/roboloom/drawer, repo_id: local/rakuda2-drawer}  # optional
nodes:
  controllers.policy:               # mapping: laid over the node's settings (as extends)
    factory: my_lab.policies:load
    kwargs: {checkpoint: /path/to/project/outputs/drawer/last.ckpt}  # absolute
    rate_hz: 10
    action_horizon: 8
  inputs.leader: nodes/leader_fixed_head.yaml   # text: another node file of the robot
task: open the drawer               # --task
steps: 200                          # --steps (infer; or seconds: 40)
episodes: 10                        # --episodes
home: true                          # --home; needs `home:` in the policy's settings; a name for --home NAME
confirm: true                       # --confirm (mock only)
fields: {object: cup}               # in the record of every episode (mock only)
field_choices: {cause: [slip, drop]}  # asked for at each save (mock only)
```

`dataset.root` is relative to the directory the command runs in; with `dataset` the
options' names are not appended. `dataset.fps` (whole Hz; needs `root` and `repo_id`)
replaces the robot's `dataset_fps`, and `nodes.recorder: {video_codec, quality,
min_free_gb, ...}` is laid over the recorder's settings (both mock only). `nodes` may
otherwise name only nodes present after the options, never `followers.*` (their limits
guard every command) nor `recorder.max_age_ms`. Unknown keys are refused;
command-line values win; `seconds` or `steps` must be in one of the two.
`home: true | false | <name>` uses the default poses, skips homing (default), or
selects a saved pose before each episode. `confirm` is a boolean, off by default. `confirm: true` asks whether to save or
discard after each episode of `record` or `infer`. Inference needs a task, and
plain mode needs a TTY on stdin. `fields` (text, numbers, booleans) go into the record of
every episode and of every run that ended early; what a save gives wins, and `object=`
leaves one out. `field_choices` makes the operator screen open a list per field at each
save by the operator (also after `finish`): use it with `confirm`, because `record` and
`infer` otherwise save without asking. Not asked: `roboloom session save`, Python, and
`--plain`, whose `--confirm` prompt prints the values to type. Python:
`Session.launch(experiment=<name|path|mapping>)` (pass what Hydra composed as a
mapping; roboloom does not depend on Hydra). A `backend: server` policy is served from
the same file: `roboloom serve-policy --experiment <file>`. In the operator screen the
episode count is a goal: after it, use Move home or the teleop toggle as needed and Start to run further
episodes. The status banner shows episode progress.

**Do not copy an experiment file to change one value**: extend it (mock only).

```yaml
# configs/roboloom/drawer_20000.yaml
extends: drawer.yaml                          # an experiment file in the same directory
without: [controllers.policy.action_horizon]  # optional: keys of the base to drop
nodes:
  controllers.policy: {kwargs: {checkpoint: /path/to/project/outputs/drawer/step_20000.ckpt}}
```

`nodes` and `dataset` merge key by key (plain lists as a whole, a node file's name replaces
the base's entry), `fields` and `field_choices` by the field's name (`null` takes one away),
`seconds` / `steps` replace the base's length in either unit, the other
keys are replaced. The episodes go into `dataset.root`: without a `root` of its own, even
with another `repo_id`, the file records into the base's directory (`validate`, the start of
`run`, `record` and `infer`, and the launcher say `note: dataset ... comes from
drawer.yaml`). Ask whether the episodes should mix; if not, give both keys.
`without` takes `<role>.<node>[.<key>]`, `recorder.<key>`, `dataset.<key>`,
`fields.<name>` or a top-level key. A mapping over a node to which the base gives a node file is refused: use a
node file that extends that one. Python mappings cannot have `extends`. For one run, `--set
controllers.policy.rate_hz=5` changes a value without a file ([cli.md](cli.md)); in Python,
`with_changes(load_experiment("drawer"), [("controllers.policy.rate_hz", 5)])` from
`roboloom.config`. An older roboloom refuses these keys.

Choosing options: CLI `--with a,b` / `--without a,b` (added to / removed from the
defaults); Python `options=[...]` is the **whole set** (not added to defaults), `None`
means defaults. `roboloom validate --with ...` prints the enabled options and dataset
name. Options never change while a dataflow runs.

## Safety traits (behaviour without torque / when left alone)

Each follower and actuated input model declares:

| Trait | Values |
| --- | --- |
| `torque_off` | `falls` (support it), `lets_go` (gripper drops objects), `stays` |
| `unattended` | `holds` (keeps last target), `torque_off` (goes limp), `unknown` (treated as limp) |

Rakuda2 follower: `falls`; `holds`, except `torque_off` when a group runs a current-mode
law. Rakuda-mini leader: `falls` / `torque_off`. PiPER: `falls` / `unknown`. Pika Gripper:
`lets_go` / `unknown`. Only an `unknown` `unattended` may be overridden in follower YAML,
with a measured value from `roboloom check-hold`.

## Control laws (`control:` in Dynamixel node YAML)

Groups of joints, each with one law; every joint exactly once.

| Law | Mode | Use |
| --- | --- | --- |
| `free` | torque off | joints moved by hand |
| `position` | position | follower default; on a leader, locks the pose at torque-on |
| `current_position` | current-limited position | grippers |
| `spring` | current | leader trigger spring |
| `gravity_comp` | current | leader gravity compensation |
| `impedance` | current | not verified on hardware; refused without `allow_unvalidated: true` |

Current-mode laws on hardware need `bus_watchdog_ms` and an EEPROM Current Limit
(`registers.current_limit`) ≤ `max_current_mA`. Dynamixel nodes declare expected EEPROM in
`registers`; startup refuses a mismatch (fix with `roboloom commission`).

## Control rate

`control_hz` (follower) and `poll_hz` (leader) are bus rates; templates use 120 Hz
(needs FTDI latency 1 ms and Fast Sync Read). Use `roboloom probe <port>` for a rough
limit; on the `run` screen keep max `work` ≤ ~70 % of the period; otherwise lower to 60.

## Logs

`logs/<dataset>-<time>/` next to `config.yaml`: `dora.log`, `<leader>_trace.npz`,
`<follower>_trace.npz`, `digit.log` with DIGITs. `Session.log_dir` gives the path.

`<node>.log` (Mock only): what each node printed and logged (`logging` from INFO) and its
tracebacks, e.g. `policy.log` for a policy's own `print`. It moves to `<node>.log.1` at 10 MB.
A silent node has no file. `logging.basicConfig()` in node code has no effect; set the level of
your own logger for DEBUG lines. A policy that must set up logging itself (`force=True`,
`dictConfig`) does it while loading: the node adds its file again after the load, not after
`reset` or `infer`. A node named `dora`, `digit` or `rerun-server` writes `<node>-node.log`.

### Image storage

Set `storage: video | image` in each image sensor's node YAML (RealSense, DIGIT, V4L2 including Pika wrist cameras). The default is `video`: the existing lossy MP4 encoding. `image` embeds lossless PNG frames in Parquet; use it for DIGIT/background pixel differences. Formats can be mixed in one dataset. Invalid values are refused at configuration load, including `validate`.

PNG generally needs more disk space and PNG compression/write work; actual size and throughput depend on image content and hardware. As an uncompressed RGB reference, 320×240×3 at 30 dataset fps is 6.9 MB/s per sensor (640×480: 27.6 MB/s); these are not measured PNG rates. LeRobot uses PNG compression level 6 for `image`. Changing storage changes the feature dtype: choose a separate dataset `output`; resume into the previous schema is refused.

Live observations remain HWC uint8 RGB, and LeRobot dataset reads return CHW float32 in [0, 1] for either format by default. Checkpoint inputs remain `VISUAL`. Storage was tested with mock/synthetic frames only, without hardware.

### Video codec

`min_free_gb` in `nodes/recorder.yaml` is a finite number ≥ 0 (default `10`, GB of 10⁹ bytes). The dora recorder checks free space on the dataset's filesystem at `start`. `0` disables the limit. **Mock only.** See [recording.md](recording.md#background-saving) for the save and start checks.

`video_codec` in `nodes/recorder.yaml` chooses the MP4 codec of `storage: video` images for every robot: `h264` (the default; plays almost everywhere) or `av1` (alias `libsvtav1`, LeRobot's own default, smaller files). Not set: H.264 for a new dataset; when appending, the codec and settings of the saved videos. Per launch: `load_config(..., video_codec=...)`, `Session.launch(..., video_codec=...)` (a loaded `RobotConfig` plus `video_codec` is an error, as with `sensors`/`observe`), `--video-codec av1` on the CLI, or the launcher's "Video codec" choice (saved with the last launch). None keeps the YAML's choice. The dora nodes reload the same choice.

roboloom passes LeRobot's `RGBEncoderConfig(vcodec=...)` to `LeRobotDataset.create/resume`; CRF, GOP and preset stay at LeRobot's defaults and are not settings. An encoder missing from the local FFmpeg/PyAV is refused at launch and `validate` (no silent fallback). An explicit codec that differs from the saved videos is refused before writing with `video_codec: 'av1' (saved videos) -> 'h264' (requested)`: set another `repo_id` and `output`; nothing is converted or moved. `storage: image`, audio and joints are unaffected.

AV1 generally gives smaller files at the same quality; H.264 plays in almost every player and browser (AV1 may not, e.g. in some editor/browser video previews). With LeRobot's defaults both encoded a synthetic 640×480 × 90-frame episode in about 0.9 s. Whether H.264 fixes black videos in the VS Code LeRobot Viewer is unverified; the codec choice is tested with synthetic frames and the mock dataflow only.

## Operator screen keys

`nodes/session.yaml` has `type: terminal` and, optionally, `keys` and `bell` (Mock only):

```yaml
type: terminal
keys:                     # operation: a key or a list; replaces its default keys, [] = none
  primary: f13            # start / stop; Space always does it too
  success: [y, f14]       # another pedal saves a stopped episode as a success
  finish_failure: f15     # stop and save as a failure at once
bell: true                # default false; see cli.md, "Operator screen"
```

Operations and defaults: `primary` (none), `success` `y`, `failure` `n`, `finish_success` and
`finish_failure` (none; they end and save an episode with one press, so bind them only when
asked to), `save` `s`, `discard` `d`, `home` `h`, `teleop` `t`, `policy` `p`, `release` `r`,
`quit` `q`. Keys: one character, `f1`, `f3`-`f5`, `f7`-`f11`, `f13`-`f24`, `pageup`, `pagedown`.
`ConfigError`: an unknown operation, a fixed key (`e`, Space, Enter, Esc, Tab, arrows, F2, F6, F12,
Ctrl/Shift combinations: ESTOP cannot be moved), or one key for two operations that apply in the
same state. `primary` applies in hold, teleop, complete and recording; `finish_*` while recording;
`success`, `failure` and `save` while stopped; the others always. `primary` and `success` may share
a key, but then a double tap, or a Stop pressed just as the time or the steps of a run with
`--confirm` end, saves a success nobody judged: give such runs separate keys. An older roboloom refuses `keys` and `bell`.

## Hooks (mock only)

Only policy controllers accept `hooks:` (list, default []). See
[policy](policy.md#local-hooks-mock-only) for code and write claims. Entries have exactly
one of factory/module:callable or from/policy, plus kwargs (factories only), writes
(unique follower.joint limit), sources (may narrow policy/teleop), on_error
(fail/hold/pass), budget_ms (positive finite, ms), name, record (note -> float32/int64, at
most 16, needs name; adds dataset columns), requests (`teleop`, `stop`: what the hook may ask
the session for; `teleop` needs `teleop:` and is refused with `teleop_sync`). Policy slots occur at most once.
Factory/policy-declared writes must fit the YAML claim. Writing policy hooks without a
slot refuse load with the exact two YAML lines to add. sources: [teleop] requires teleop:.
from: policy with writes, record or requests + backend: server is refused before connecting.

## Episode hooks (mock only)

Top-level `hooks: nodes/hooks.yaml` (or an option with `set: {hooks: nodes/hooks.yaml}`;
an experiment file turns them on through such an option) runs a `hooks` node that gives the
events of every episode to user classes, with any controller. Not the `hooks:` of a policy
controller. Without the key the dataflow has no such node.

```yaml
# nodes/hooks.yaml
hooks:
  - factory: bench:Bench      # module:callable, from packages or .roboloom/<robot>/
    kwargs: {notice: /tmp/bench_blocked.txt}
    name: bench               # default Class:index; unique
    check_start: true         # default false: ask before each start and wait
    timeout_s: 5              # default 5; only with check_start
    requests: [stop]          # default []: may end the episode (link.request)
```

- Policy-hook keys (`from`, `writes`, `sources`, `on_error`, `budget_ms`, `record`) and hooks
  with a `step` are refused. Code and events: [recording.md](recording.md#episode-hooks-mock-only).
- A hook that does not load refuses every start (`hooks: ...`, traceback in `hooks.log`).

## Live viewer

Mock only. Optional `viewer` service node (`nodes/viewer.yaml`) that streams live
observations, follower actions, capture ages, and session events to Rerun. Needs the
`viz` extra (`rerun-sdk` checked with `find_spec("rerun")` at config load when enabled;
off needs no Rerun).

- Enable via `options.viewer` (`set: {viewer: nodes/viewer.yaml}`, shipped in `rakuda2` and
  `piper-pika` templates) or top-level `viewer: nodes/viewer.yaml` (`set: {viewer: null}`
  turns it off). No `dataset:` suffix; `repo_id` and `output` stay unchanged.
- Keys of `nodes/viewer.yaml` (`VIEWER_KEYS`):

| Key | Type | Default | Notes |
| --- | --- | --- | --- |
| `rate_hz` | number | `10` | Positive finite Hz; whole Hz or whole ms per tick (e.g. `12.5` = 80 ms) |
| `compress_images` | bool | `true` | JPEG-compress color images before logging |
| `serve` | bool | `true` | With `ip: null`, start or reuse a local Rerun web server |
| `ip` | str or `null` | `null` | External Rerun gRPC host. Requires `port` |
| `port` | int (1–65535) or `null` | `null` | External or local gRPC port. The local server uses `9876` when null. With `serve: false`, setting `port` requires `ip` |
| `web_port` | int (1–65535) | `9090` | Local web viewer HTTP port |
| `bind` | str | `"0.0.0.0"` | Listen address for a new server. Must accept the node's connection via `127.0.0.1` |
| `public_host` | str or `null` | `null` | Hostname or IP in both parts of the shareable URL. Null uses the robot PC's hostname. `bind` controls the listener |
| `cors_allow_origins` | list of non-empty strings | `[]` | Extra CORS origin patterns for a new local server, such as `https://*.example.org`. The shareable URL's origin is allowed automatically |
| `server_memory_limit` | str | `"25%"` | Live buffer budget passed as `--server-memory-limit` |
| `open_browser` | bool | `false` | Open the local server's web viewer on the robot PC |
| `save` | path or `null` | `null` | `.rrd` path (relative to viewer YAML dir) |
| `memory_limit` | str | `"10%"` | Memory budget for the native viewer window |

- The node checks modes in order. With `ip` and `port` set, it streams to that external
  server (`target: "<ip>:<port>"`). With `ip: null` and `serve: true`, it uses the local
  server (`target: "127.0.0.1:<port>"`). Both streaming modes also write a `.rrd` when
  `save` is set. With `ip: null` and `serve: false`, it saves headlessly if `save` is set
  (`target: "<save path>"`) or opens a native window (`target: "spawn"`).
- The separate dora node has `latest` inputs (`queue_size: 1`, `drop_oldest`) and its own
  timer. The detached server can keep serving recent data after the node exits. A reused
  server keeps its original CORS settings. Stop it before applying new settings.
- Status every ~0.5 s includes `state` (`viewing` or `failed`), `streams`, `drawn`,
  `errors`, `target`, `url` (shareable URL), and `local_url` (both addresses use
  localhost). Both URLs are null outside local serving or on startup failure. Optional fields are
  `error` (startup or logging error) and `browser_error` (browser launch warning). See
  [recording.md](recording.md#live-view-rerun).
