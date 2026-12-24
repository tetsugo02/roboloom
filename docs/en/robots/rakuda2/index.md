# Rakuda2

<span class="status status--verified">Hardware-verified</span>

Rakuda2 has **17 joints**: 3 torso/head joints, plus 6 arm joints and 1 gripper joint on each of the left and right sides. Joint values are raw Dynamixel position counts, and current is in mA.

The follower is `type: rakuda2_follower` and the operator input, in the `leader` role, is the Rakuda-mini arm (`type: rakuda_mini`). The leader and follower use separate Dynamixel buses, each owned exclusively by its node. Create the configuration with `roboloom init rakuda2`.

## Supported controllers { #controllers }

| Controller | Options | Status |
| --- | --- | --- |
| Leader (`joint`) | none | <span class="status status--verified">Hardware-verified</span> |
| Gravity-compensated leader | `gravity` | <span class="status status--verified">Hardware-verified</span> |
| Policy | `policy` | <span class="status status--verified">Hardware-verified</span> |
| Policy with interventions | `policy`, `policy_teleop` | <span class="status status--verified">Hardware-verified</span> |
| Pika Sense and IK | `pika` | <span class="status status--dev">In development</span> |

Configuration examples are in [Rakuda2 controllers](controllers.md).

## Supported sensors { #sensors }

| Sensor | Node name | How to enable | Status |
| --- | --- | --- | --- |
| [RealSense](../../sensors/realsense.md) | `camera` | on by default | <span class="status status--verified">Hardware-verified</span> |
| [DIGIT](../../sensors/digit.md) | `digit_left`, `digit_right` | option `digit` | <span class="status status--verified">Hardware-verified</span> |
| [Audio](../../sensors/audio.md) | `audio` | choose with `--sensors` | <span class="status status--dev">In development</span> |

Combinations and how to choose are in [Rakuda2 sensors](sensors.md).

## Observation and action { #observation-and-action }

The recorded dataset and the policy's inputs and outputs share the same order and units.

| Name | Entries | Unit |
| --- | --- | --- |
| `observation.state`, `action` | 17 (`follower.torso_yaw`, `follower.head_yaw`, `follower.head_pitch`, the right arm `follower.r_arm_sh_pitch1` … `follower.r_arm_grip`, the left arm `follower.l_arm_sh_pitch1` … `follower.l_arm_grip`) | Dynamixel position counts |
| `observation.effort` | 17 (same order; `record_effort: true` in the template) | mA (current) |
| `observation.leader` | 17 (the leader's joint positions, same order; names without a prefix, `torso_yaw` … `l_arm_grip`; not recorded with option `policy`, which has no leader; recorded with `policy_teleop`) | Dynamixel position counts |
| `observation.images.camera` | 480×640×3 (RGB) | [storage](../../reference/configuration/sensors.md#image-storage) |
| `observation.images.digit_left`, `observation.images.digit_right` | 320×240×3 (RGB; option `digit`) | [storage](../../reference/configuration/sensors.md#image-storage) |
| `observation.meta.<node>.valid`, `capture_age_ms`, `ready_age_ms` | 1 each (float32), for every recorded node: `leader`, `follower`, `camera`, and with `digit` also `digit_left`, `digit_right` | `valid` 0/1, ages in ms |
| `observation.meta.<node>.seq`, `capture_ns`, `ready_ns`, `receive_ns` | 1 each (int64), same nodes | sequence number, monotonic-clock ns |
| `action.valid`, `action.clamped` | 1 each (float32) | 0/1 |
| `action.meta.follower.valid`, `clamped`, `seq`, `sent_ns` | 1 each (`valid`, `clamped` float32; `seq`, `sent_ns` int64) | 0/1, command number, monotonic-clock ns |
| `action.intervention` | 1 (float32; only with option `policy_teleop`) | 1 for teleop commands from pickup onward. [Recording](../../policy/intervention.md#recording) |
| `observation.audio.audio` | only when the sensor `audio` is selected; shape in [Audio](../../sensors/audio.md) | mel spectrogram |

- What `observation.leader`, `observation.meta.<node>.*`, `action.valid`, `action.clamped` and `action.meta.follower.*` mean, how missing samples are recorded, and what `action` holds in rows without a command are described in [Dataset format](../../data/format.md); they are the same for every robot.
- The policy (option `policy`) observes joint state and `camera` by default. Select sensors with `observe` in `nodes/policy.yaml` (`[]` for joint state only). `infer` returns targets for the 17 joints in counts: one step `[17]` or a chunk `[H, 17]`.
- `max_speed` is in counts/s (`{follower: 1024}` in the template).
- `storage: video` images are H.264 by default; `video_codec: av1` in `nodes/recorder.yaml` or `--video-codec av1` records AV1 ([Video codec](../../reference/configuration/recorder.md#video-codec)).
- The template's default policy `roboloom.policy:hold` keeps the arms in place. How to write a policy is in [Driving with a policy](../../policy/index.md).

## Launch options and combinations { #options }

There is one configuration, `.roboloom/rakuda2/config.yaml`. With no option enabled it uses the standard leader, the `joint` controller, and the RealSense. The template has the following launch options (all disabled by default). See [CLI](../../reference/cli.md) for choosing them and "Launch options" in [Configuration](../../reference/configuration/index.md) for the rules.

| Option | What it does | Requires / conflicts | Dataset name |
| --- | --- | --- | --- |
| `digit` | Records the left and right DIGIT | | Appends `-digit` |
| `gravity` | Gravity-compensates the leader's left and right arms (`nodes/leader_gravity.yaml`) | | Unchanged |
| `bilateral` | Force feedback (not verified on hardware); replaces the leader, controller, and robot and adds the estimator `effort` | Requires `gravity` | Appends `-bilateral` |
| `policy` | A learned policy drives the follower; removes the leader and controller and adds `controllers.policy`; `roboloom infer` enables it automatically | Conflicts with `gravity` | Appends `-eval` |
| `policy_teleop` | With `policy`, the leader can drive before and during an episode ([teleoperation and interventions](../../policy/intervention.md)); brings the leader back and uses `nodes/policy_teleop.yaml` | Requires `policy` | Appends `-teleop` |
| `pika` | A Pika Sense per arm through IK instead of the leader ([in development, mock only](pika-sense-ik.md)) | conflicts with `gravity`, `policy` | appends `-pika` |
| `viewer` | Opens the live view in Rerun (`nodes/viewer.yaml`; needs the `viz` extra) <span class="status status--mock">Mock only</span> | | Unchanged |

| Enabled options | Leader | Sensors | `repo_id` |
| --- | --- | --- | --- |
| none | Standard | RealSense | `local/rakuda2` |
| `digit` | Standard | RealSense + left/right DIGIT | `local/rakuda2-digit` |
| `gravity` | With gravity compensation | RealSense | `local/rakuda2` |
| `gravity`, `digit` | With gravity compensation | RealSense + left/right DIGIT | `local/rakuda2-digit` |
| `gravity`, `bilateral` | With gravity compensation + force feedback (not verified on hardware) | RealSense | `local/rakuda2-bilateral` |
| `policy` | None (policy) | RealSense | `local/rakuda2-eval` |
| `digit`, `policy` | None (policy) | RealSense + left/right DIGIT | `local/rakuda2-digit-eval` |
| `policy`, `policy_teleop` | Normal (before an episode and for interventions) | RealSense | `local/rakuda2-eval-teleop` |

Limitations:

- Use `gravity` only after the measurement steps of the [Rakuda2: gravity compensation](../../tutorials/rakuda2/gravity.md) (`calibrate-joints`, `measure-travel`, `identify-gravity`, `tune-gravity`). Loading is refused while measured values are still `SET_...`.
- Enabling or disabling `gravity` changes the leader's Operating Mode. On a hardware launch from a terminal, the CLI shows the EEPROM differences and writes them after confirmation.
- `policy` works without DIGIT. To pass DIGIT images to the policy, enable `digit` and change `observe` in `nodes/policy.yaml` to `[camera, digit_left, digit_right]`. Enabling `digit` alone does not change the policy inputs. Match the inputs used for training. Loading a LeRobot checkpoint that needs DIGIT without DIGIT is refused before starting.
- For a policy using joint state only, set `observe: []`. To avoid opening sensors, also remove their nodes from `sensors` in `config.yaml`.
- `nodes/policy_teleop.yaml` of `policy_teleop` is built on `nodes/policy.yaml` ([`extends`](../../reference/configuration/index.md#extends)) and adds `teleop: [controller.yaml]`. Change the policy's settings in `nodes/policy.yaml` only.
- `policy` does not use the leader, so it cannot be combined with `gravity`, nor with `bilateral`, which requires `gravity`.
- `gravity` does not change the dataset name because it records the same features as the standard leader; episodes with the standard and the gravity-compensated leader go into the same dataset.
- Because the image features change, `digit` separates the dataset; DIGIT episodes are not appended to an existing RealSense-only dataset.
- `viewer` does not change recorded features or the dataset name, and can be combined with any option; it needs the `viz` extra ([Viewer configuration](../../reference/configuration/viewer.md)).

## Using only some of the joints <span class="status status--mock">Mock only</span> { #joint-subset }

By default the follower and the leader always use all 17 joints. To move one arm and keep the dataset as it is, a `type: parts` controller is enough ([parts](../../reference/configuration/controllers.md#parts)): `action` and `observation.state` keep their 17 entries, and the joints it does not drive are held. To leave joints out of the control and out of the dataset, name the ones to use in `joints`.

The follower then also needs `unused`, which says what the other joints do. It has no default, because it decides whether an arm is stiff or hangs.

| `unused` | At the start | While it runs | `release` |
| --- | --- | --- | --- |
| `hold` | The measured positions of the other joints become their goals, then all 17 joints get torque. Refused when a motor without torque does not take its goal, because its joint (used or not) lies outside the motor's EEPROM position limits | The goals of the other joints are never changed, not by `home` either. A hardware error or an over-temperature of any of the 17 motors latches `FAULT` (`health`) | Torque goes off on **all 17 joints: support both arms** |
| `torque_off` | Refused while any of the other joints has torque | Nothing is written to the other joints. The arm must already hang; the torso can turn and the head can drop | Torque goes off on the used joints |

Write a follower file that builds on the template's one, and select it with a launch option. The option needs a `dataset` of its own, because the recorded features change. The `limits` and `max_current_mA` below are the template's: **copy the values of your own `nodes/follower.yaml`**.

```yaml
# nodes/follower_right.yaml: the right arm and its gripper
extends: follower.yaml
without: [limits]
joints: [r_arm_sh_pitch1, r_arm_sh_roll, r_arm_sh_pitch2, r_arm_el_yaw, r_arm_wr_roll, r_arm_wr_yaw, r_arm_grip]
unused: hold
motor_ids: [1, 3, 5, 7, 9, 11, 31]
health:
  max_current_mA: [3500, 3500, 2000, 2000, 2000, 2000, 400]
limits:
- {name: r_arm_sh_pitch1, min: 0, max: 4095, max_speed: 3072, max_jump: 300}
- {name: r_arm_sh_roll, min: 0, max: 4095, max_speed: 3072, max_jump: 300}
- {name: r_arm_sh_pitch2, min: 0, max: 4095, max_speed: 3072, max_jump: 300}
- {name: r_arm_el_yaw, min: 0, max: 4095, max_speed: 3072, max_jump: 300}
- {name: r_arm_wr_roll, min: 0, max: 4095, max_speed: 3072, max_jump: 300}
- {name: r_arm_wr_yaw, min: 0, max: 4095, max_speed: 3072, max_jump: 300}
- {name: r_arm_grip, min: 0, max: 2600, max_speed: 3072, max_jump: 300}
```

```yaml
# config.yaml
options:
  right_arm:
    help: only the right arm; the other joints are held
    conflicts: [bilateral, pika]
    set:
      followers.follower: nodes/follower_right.yaml
    dataset: right-arm
  right_leader:
    help: with right_arm, a leader of the right arm only
    requires: [right_arm]
    conflicts: [gravity, policy]
    set:
      inputs.leader: nodes/leader_right.yaml
    dataset: right-leader
```

- `action`, `observation.state` and `observation.effort` then have one entry per used joint, and so has each step a policy's `infer` returns (here `[7]`, or a chunk `[H, 7]`).
- `motor_ids`, `limits`, `health.max_current_mA` and `control` cover the used joints only, in the robot's order. `registers` still covers all 17 motors: their EEPROM is checked at every start, and `roboloom commission` includes them.
- roboloom never switches torque off by itself. After a session that ended with `hold`, `unused: torque_off` is therefore refused: support the arms, then start once with all 17 joints and `release`, or cut the motors' power.
- With `unused: hold` the current of the held joints is not checked, since `max_current_mA` has no value for them.
- With `unused: hold` every start takes the measured positions as the goals. A joint under load reads a little below its goal, so it may settle slightly lower from start to start.
- The angles of the other joints are not in the dataset. The torso and the head set the view of the camera: bring them to the same pose before each session, or keep them in `joints`.
- `control` cannot be combined with `unused: hold`.
- With `torque: false` no joint gets torque, so `unused: hold` holds nothing.
- Only parts whose joints are all used can be driven by a `parts` controller.

The controller file is shared with the configuration of all 17 joints. Loading is refused when its `home.pose` holds other joints than the follower uses, or when its `couplings` name a joint that is left out. Give the runs with some of the joints their own values in an [experiment](../../reference/configuration/index.md#experiments):

```yaml
# configs/roboloom/right_arm.yaml
robot: rakuda2
options: [right_arm]
nodes:
  controllers.controller:
    couplings: []
    home: null
```

A saved pose holds the joints it was captured with. Capture one under another name with `roboloom capture-pose right_ready --experiment right_arm`, then replace `home: null` with `home: {pose: ../poses/follower/right_ready.yaml}`; the other keys of `home` stay as in the controller file. `home` does not move the joints that are left out. For a policy, write `controllers.policy` in place of `controllers.controller`, without `couplings`.

A leader with all 17 joints also drives such a follower, and `observation.leader` keeps its 17 entries. The leader takes `joints` too, for recording those joints only. It has no `unused`: its other joints must be without torque at the start, and it never holds them.

```yaml
# nodes/leader_right.yaml
extends: leader.yaml
without: [control]
joints: [r_arm_sh_pitch1, r_arm_sh_roll, r_arm_sh_pitch2, r_arm_el_yaw, r_arm_wr_roll, r_arm_wr_yaw, r_arm_grip]
motor_ids: [1, 3, 5, 7, 9, 11, 31]
control:
- group: right_arm
  law: free
  joints: [r_arm_sh_pitch1, r_arm_sh_roll, r_arm_sh_pitch2, r_arm_el_yaw, r_arm_wr_roll, r_arm_wr_yaw]
- group: trigger
  law: spring
  joints: [r_arm_grip]
  rest: 2500
  goal_current_mA: 30
```

## Bilateral (not verified on hardware)

The option `bilateral` is the combination that returns the external force on the follower to the leader. It has not been verified on hardware; only the mock tests pass.

| Node | Configuration | Contents |
| --- | --- | --- |
| robot | `nodes/follower_bilateral.yaml` | Runs the arms in current-based position control (Operating Mode 5, `current_position`). `goal_current_mA` is the force limit on contact. Choose `SET_FOLLOWER_ARM_GOAL_CURRENT_mA` and write the Mode and Current Limit with `roboloom commission` |
| leader | `nodes/leader_bilateral.yaml` | The gravity-compensated leader with `feedback:` added to the arm groups |
| controller | `nodes/controller_bilateral.yaml` | `feedback:` names the estimator and the joints that receive feedback (initially the right elbow only, with a small gain) |
| estimator | `nodes/effort.yaml` | Estimator of the follower's external effort (`model_residual`). Uses gravity models identified on the follower, `calibration/effort_gravity_<side>.yaml`. The contact thresholds are provisional values, not measured |

Limitations:

- Start is refused unless `goal_current_mA` is at most the EEPROM `current_limit`.
- After the motors are rewritten to Mode 5, the standard `nodes/follower.yaml` (Mode 3) is refused by the startup check. To go back, write the values back with `commission follower`; on a hardware launch from a terminal, the CLI shows the differences before launching and writes them back after confirmation.
- Every command with `bilateral` enabled (such as `roboloom commission follower --with bilateral`) loads the whole configuration, so it stops while the follower gravity models (`calibration/effort_gravity_<side>.yaml`) are missing. Identification works before the Mode is changed (still Mode 3), so identify first, then `commission`.
- The configuration keys are under "Force feedback" in [Configuration](../../reference/configuration/index.md).

## Checks before launch

Verify ports, motor IDs, models, EEPROM, joint ranges, and speed/current limits on the hardware. The template has `torque` set to `true`, so if you want to check the pipeline the first time without moving the follower, **change `nodes/follower.yaml` to `torque: false` before launch**. Leader-side control is independent; the trigger and gravity compensation are energized.

The control rate is 120 Hz in the templates. For its conditions and how to lower it, see [Control rate](../../reference/configuration/followers.md#control-rate).

For the steps from setup to data collection, see [Rakuda2: configuration and read check](../../tutorials/rakuda2/setup.md); for the meaning of the control values, see [Gravity tuning](../../explanation/gravity-compensation.md).
