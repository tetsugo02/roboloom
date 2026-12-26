# Rakuda2 (follower) + Rakuda-mini (leader)

Hardware-verified: teleoperation with the standard and the gravity-compensated leader,
RealSense RGB and DIGIT. Units are **raw Dynamixel position counts** and **mA**; never
convert them. `roboloom init rakuda2` copies the template (the only packaged one) to
`.roboloom/rakuda2/`; package updates never overwrite it.

## Template contents (`.roboloom/rakuda2/`)

| File | Node / `type` | Notes |
| --- | --- | --- |
| `config.yaml` | – | `repo_id: local/rakuda2`, `output: datasets/rakuda2`, `dataset_fps: 15` |
| `nodes/follower.yaml` | `follower` / `rakuda2_follower` | `port`, `motor_ids`, `control_hz: 120`, `torque: true`, `record_effort: true`, `bus_watchdog_ms: null`, `registers`, `health`, `limits` |
| `nodes/leader.yaml` | `leader` / `rakuda_mini` | `poll_hz: 120`; body and arms `law: free`, triggers `law: spring` (`rest: 2500`, `goal_current_mA: 30`) |
| `nodes/leader_gravity.yaml` | `leader` / `rakuda_mini` | arms `law: gravity_comp` (reads `calibration/gravity_<side>.yaml`, `travel_<side>.yaml`, `gravity_tuning_<side>.yaml`), `bus_watchdog_ms: 500` |
| `nodes/controller.yaml` | `controller` / `joint` | joints follow the leader joints of the same name (no `joints` table), `alignment_tolerance: 300`, `max_speed: 2048`, `couplings: []`, `home` commented out |
| `nodes/camera.yaml` | `camera` / `realsense_rgb` | 640×480, `fps: 30` |
| `nodes/digit_left.yaml`, `digit_right.yaml` | `digit` | QVGA, `height: 320`, `width: 240`, `fps: 30` |
| `nodes/policy.yaml` | `policy` / `policy` | `factory: roboloom.policy:hold`, `observe: [camera]`, `rate_hz: 15`, `action_horizon: 8`, `max_speed: {follower: 1024}` |
| `nodes/policy_teleop.yaml` | `policy` / `policy_teleop` | `policy.yaml` + `teleop: [controller.yaml]` (leader before/during an episode; dataset `-eval-teleop`) |
| `nodes/viewer.yaml` | `viewer` (optional service) | option `viewer` starts the Rerun web viewer server (`viz` extra, mock only). [Viewer settings](../configuration.md#live-viewer) |
| `nodes/controller_pika.yaml`, `nodes/pika_<side>.yaml`, `nodes/<side>_sense.yaml`, `nodes/lighthouse.yaml` | option `pika` | **in development, mock only**: `type: parts` controller with a `pose_ik` per arm on `follower.<side>_arm` + `follower.<side>_gripper`; the arm's joint map comes from `calibration/follower_<side>.yaml` (`kinematics:` in `nodes/follower.yaml`) and hardware refuses to start while it says `confirmed: false` |
| `nodes/recorder.yaml`, `session.yaml` | – | `max_age_ms` per recorded node; `type: terminal` |
| `calibration/leader_<side>.yaml` | – | port, joint→URDF map, `zero`, `direction`, `confirmed: false` |
| `calibration/gravity_tuning_<side>.yaml` | – | `gain`, `hold_mA` per joint (written by `tune-gravity`) |
| `*_bilateral.yaml`, `effort.yaml`, `calibration/follower_<side>.yaml` | – | paused feature; leave as is |

`SET_` placeholders: `SET_FOLLOWER_PORT`, `SET_LEADER_PORT` (node files and calibration
maps), `SET_REALSENSE_SERIAL`, `SET_DIGIT_LEFT_SERIAL`, `SET_DIGIT_RIGHT_SERIAL`. Never
fill them yourself; see "Bring-up" for where each value comes from.

## Launch options

| Option | Does | Requires / conflicts | Dataset (`repo_id`) |
| --- | --- | --- | --- |
| (none) | standard leader, `joint` controller, RealSense | – | `local/rakuda2` |
| `digit` | adds `sensors.digit_left`, `sensors.digit_right` | – | `local/rakuda2-digit` |
| `gravity` | `inputs.leader` → `nodes/leader_gravity.yaml` | – | unchanged (same features) |
| `policy` | removes leader and controller, adds `controllers.policy`; `roboloom infer` enables it | DIGIT optional, conflicts `gravity` | `local/rakuda2-eval` (`-digit-eval` with `digit`) |
| `viewer` | enables `nodes/viewer.yaml` live view in Rerun (needs `viz` extra; mock only) | – | unchanged |

`bilateral` also exists: force feedback, **not verified on hardware, paused – do not use
or set it up**. `gravity` loads only after the measurement files below exist.

## Joints, observation and action

Order (`spec.JOINTS`, motor IDs in brackets) – the same for `observation.state`,
`action`, `observation.effort` and `observation.leader`:

```text
torso_yaw[27] head_yaw[28] head_pitch[29]
r_arm_sh_pitch1[1] r_arm_sh_roll[3] r_arm_sh_pitch2[5] r_arm_el_yaw[7] r_arm_wr_roll[9] r_arm_wr_yaw[11] r_arm_grip[31]
l_arm_sh_pitch1[2] l_arm_sh_roll[4] l_arm_sh_pitch2[6] l_arm_el_yaw[8] l_arm_wr_roll[10] l_arm_wr_yaw[12] l_arm_grip[30]
```

`motor_ids` must be exactly this list in this order (startup refuses otherwise). With
`joints` it is the IDs of those joints, in this order (below).

| Feature | Shape | Unit |
| --- | --- | --- |
| `observation.state`, `action` (names `follower.<joint>`) | 17 | counts |
| `observation.effort` (`record_effort: true`) | 17 | mA |
| `observation.leader` (leader positions; not with `policy`) | 17 | counts |
| `observation.images.camera` | 480×640×3 | RGB |
| `observation.images.digit_left`, `…digit_right` (option `digit`) | 320×240×3 | RGB |

A policy's `infer` returns counts: `[17]` or a chunk `[H, 17]`. See
[../policy.md](../policy.md) and [../recording.md](../recording.md).

## Using only some of the joints (mock only)

To move one arm with the 17-entry dataset unchanged, use a `type: parts` controller. To
leave joints out of control and dataset, name the used ones in the follower's `joints`
(in the order above) and say what the others do. `unused` has no default: ask the user.

```yaml
# nodes/follower_right.yaml
extends: follower.yaml
without: [limits]                # else the 17 entries stay (merged by name)
joints: [r_arm_sh_pitch1, r_arm_sh_roll, r_arm_sh_pitch2, r_arm_el_yaw, r_arm_wr_roll, r_arm_wr_yaw, r_arm_grip]
unused: hold                     # or torque_off
motor_ids: [1, 3, 5, 7, 9, 11, 31]
health: {max_current_mA: [3500, 3500, 2000, 2000, 2000, 2000, 400]}
limits: [...]                    # one entry per used joint, copied from follower.yaml
```

- `unused: hold`: at the start the other joints take their measured position as goal and
  get torque; the goals never change. **`release` then frees all 17 joints: support both
  arms.** Hardware errors and temperature of all 17 motors are checked, the current of the
  held ones is not. Not with `control`.
- `unused: torque_off`: the start is refused while another joint has torque (e.g. after a
  session that ended with `hold`). roboloom never switches it off by itself: the user
  supports the arms and runs once with all joints + `release`, or cuts the power.
- `action`, `observation.state`, `observation.effort` and each step of a policy's `infer`
  have one entry per used joint (here `[7]` or `[H, 7]`).
- `motor_ids`, `limits`, `health.max_current_mA` and `control` cover the used joints;
  `registers` and `commission` still cover all 17 motors.
- Select the file with a launch option (`set: {followers.follower: nodes/follower_right.yaml}`)
  that has its own `dataset:`; an experiment cannot change a follower.
- The other joints' angles are not recorded (the torso and head set the camera view), and
  `home` does not move them. With `torque: false`, `hold` holds nothing.
- `nodes/controller.yaml` (or `policy.yaml`) is shared with the 17-joint configuration, and
  loading is refused when its `home.pose` holds other joints or its `couplings` name a
  left-out one. Override them in an experiment (`options: [<option>]`,
  `nodes: {controllers.controller: {couplings: [], home: null}}`), capture a pose under a new
  name (`capture-pose <name> --experiment <experiment>`), then set `home: {pose: ...}` there.
- The leader takes `joints` too (no `unused`: its other joints must be without torque). A
  leader with all 17 joints also drives such a follower.

## Bring-up order (the user runs every hardware step)

1. `uv run roboloom init rakuda2`; `ls /dev/serial/by-id/` for the two U2D2 ports.
2. `uv run roboloom probe <port>` per bus (read-only, bus must be free): EEPROM, non-zero
   `homing_offset` values for `registers`, and a rough `control_hz`/`poll_hz` limit. Sensor
   serials: [../sensors.md](../sensors.md). Narrow follower `limits` to the measured safe range.
3. `uv run roboloom validate` until no `SET_` remains (opens nothing).
4. `uv run roboloom commission follower`, `uv run roboloom commission leader` (writes EEPROM
   after confirmation, arms supported).
5. Set `torque: false` in `nodes/follower.yaml`; `uv run roboloom run`; check status,
   sensor rates, `start` → `stop` → `save` → `quit`.
6. Gravity leader (dataflow stopped, arms supported):
   - `uv run roboloom calibrate-joints .roboloom/rakuda2/calibration/leader_<side>.yaml`,
     user checks `zero`/`direction` and sets `confirmed: true`
   - `uv run roboloom measure-travel <calibration> --out .roboloom/rakuda2/calibration/travel_<side>.yaml`
   - `uv run roboloom identify-gravity <calibration> --out .roboloom/rakuda2/calibration/gravity_<side>.yaml --collect` (energizes)
   - `uv run roboloom validate --with gravity`, `uv run roboloom commission leader --with gravity`
   - `uv run roboloom tune-gravity leader right_arm --with gravity`, then `left_arm`
7. After limits, low-speed following, stop and torque-off are verified: `torque: true`,
   `uv run roboloom run --with gravity` (add `digit` for tactile), then `record`.

Details of each measurement: [../setup.md](../setup.md). Switching `gravity` on/off changes
the leader's Operating Mode; a hardware launch from a terminal shows the EEPROM diff and
writes it after confirmation.

## Mock only (not verified on hardware – say so)

- **Leader joint locking**: a `law: position` group in the active `leader*.yaml` `control`
  (every joint in exactly one group; motors must be in Operating Mode 3).
- **`couplings`** in `controller.yaml` (keys `joint`, `source`, `scale`, `reference`,
  optional `lead_ms`): adds a measured follower joint's displacement to a target.
- **`home` moves**: save multiple poses under `poses/follower/` with
  `roboloom capture-pose <name>`. Set the default with `home.pose` in `controller.yaml`
  or `policy.yaml`. Use `home.choices` to restrict the names. Switch poses in the
  Move home dialog, choose one in the launcher, or use `--home NAME` with `record`
  or `infer`. A gravity leader's arm groups need `homing:`.

## Pre-launch checks (tell the user)

- Ports are `/dev/serial/by-id/...`; IDs, models and `registers` match `probe`; FTDI
  latency timer 1 ms for 120 Hz (else lower `control_hz` and `poll_hz` together).
- Follower `limits` narrowed from the template's EEPROM bounds; `max_speed` above the
  controller's; `health.max_current_mA` reviewed.
- First run `torque: false`; it does not de-energize the leader triggers or gravity
  compensation. Support both arms at start and at `quit`.
- Align the leader to the follower until the controller is `following` (`aligning`
  refuses `start`). See [../safety.md](../safety.md).
