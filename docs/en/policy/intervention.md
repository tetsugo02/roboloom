# Teleoperation and interventions

With `teleop:` in the policy YAML, the leader can drive the followers: set the start pose before an episode, hand over to the policy with `start`, take over during the episode (an intervention), and hand back. The keys are listed in [Policy configuration](../reference/configuration/policy.md#teleop).

## Configuration and operations { #teleop }

```yaml
# nodes/policy_teleop.yaml (Rakuda2 option policy_teleop)
teleop: [controller.yaml]   # the controller the leader drives through (next to this file)
```

| Operator screen (`t` or click) | When | `session` / `CommandInput` commands |
| --- | --- | --- |
| `TELEOP: OFF ⇄ ON` | Outside an episode | `teleop` starts following the leader without recording. `stop_teleop` returns the followers to hold |
| `DRIVER: POLICY ⇄ LEADER` | During an episode | `teleop` hands over to the leader (an intervention). `policy` hands back to the policy |

The toggle shows the current state. Start (`start`) begins the episode with the policy, taking over from the current pose after teleop.

- In Python: `Session.teleop()`, `Session.policy()`, `Session.stop_teleop()` ([Session](../reference/python-api/session.md)).
- Only `type: joint` teleop controllers are supported. `pose_ik` (PiPER + Pika Sense and the like) is refused at load as not supporting takeover yet.

## Handing over { #behavior }

- **Joint by joint**: when switching to the leader every follower joint stops at its current target. Once the leader's joint comes within `alignment_tolerance` (of the teleop controller) of it, or crosses it, that joint follows the leader. The policy's row on the operator screen lists the joints not caught yet and their remaining difference (`pickup`).
- With a positive [`pickup_blend_s`](../reference/configuration/controllers.md#joint) on the teleop controller, a caught joint starts at the held value. It follows the leader's motion immediately while the gap at the catch fades out over the configured time. This works with any joint leader, including passive leaders. <span class="status status--mock">Mock only</span>
- A gripper holds its target until the trigger reaches the matching position. You can squeeze the trigger to that position or use [leader sync](#teleop-sync) to move it there automatically. <span class="status status--mock">Mock only</span> for leader sync.
- Switching back to the policy clears the policy's history (`policy.reset()`) and restarts the interpolation from the targets the followers hold.
- **`home` takes the leader along**: when the policy has `home:` ([home](run.md#home)), `home` moves the leader of the teleop controller to the same pose as the follower. A leader joint in a position group (`law: position`) goes to the `home` pose and is held there. Put the torso and head, which set the camera's direction, into such a group, and the camera angle stays while the leader moves only the arms.

  ```yaml
  # control of nodes/leader.yaml (the leader used for teleop)
  - group: camera
    law: position
    joints: [torso_yaw, head_yaw, head_pitch]
  ```

  The order is `home`, then switch teleop on to align the arms if needed, then `start`.
- An ESTOP or FAULT of a follower, or a follower going silent, also ends teleop. Switching to the leader again when available takes the joints over from there.

## A takeover a hook asks for { #hook-takeover }

<span class="status status--mock">Mock only</span>

A [hook of the policy](hooks.md#requests) with `requests: [teleop]` can start the takeover itself, for example when it sees the grasp fail. It is the same intervention as with `t`: the joints hold until the leader reaches them, the commands carry `action.intervention` 1, and `p` hands back. The screen says which hook asked and why, and rings twice with `bell: true`. Stay at the leader while such a hook runs: the robot holds until you bring it there. `t` switches between the two: pressed after the hook has taken over, it hands the robot back to the policy. Look at `DRIVER:` before you press it.

It is not available with `teleop_sync`, where a takeover moves the leader's arms: only you start one there.

## Sync the leader before pickup { #teleop-sync }

<span class="status status--mock">Mock only</span>

Add `teleop_sync` alongside `teleop` in the policy YAML. Each takeover moves the leader to the follower's held targets, or to its measured positions when no targets are available.

```yaml
teleop: [controller.yaml]
teleop_sync:
  max_speed: 400
  settle_tolerance: 100
  timeout_s: 5
  hold_s: 2
  release_s: 0.25
  leader:
    triggers: true
```

| Configuration | Supported leaders |
| --- | --- |
| `max_speed`, `settle_tolerance`, `timeout_s`, `settle_s`, `hold_s`, `release_s` | Actuated joint leaders with movable motors. The sync trajectory moves mapped position-law joints or current-law joints with `homing`. Free joints and joints kept by `teleop_hold` are excluded. |
| `leader.kp_mA_per_count`, `leader.max_mA`, `leader.kd_mA_per_count_s` | Driveable current-law groups only. Set the gain and cap together to override the `homing` spring for this move. `max_current_mA` still caps the total. Damping limits overshoot. |
| `leader.triggers` | Leaders with return-spring joints, such as Rakuda2's `rakuda_mini`. A return spring is a `spring` group or a `current_position` group with a fixed `target`. |
| Passive leader without `control:` (for example, a GELLO-style leader) | Use the joint controller's [`pickup_blend_s`](../reference/configuration/controllers.md#joint). `teleop_sync` requires an actuated leader. |

See [Policy configuration](../reference/configuration/policy.md#teleop) for defaults and units.

```mermaid
sequenceDiagram
    actor Operator
    participant Policy
    participant Leader
    Operator->>Policy: t (teleop)
    Policy->>Leader: sync to the held pose
    Note over Policy,Leader: syncing (all follower joints hold)
    Leader-->>Policy: Leader samples
    Note over Policy: Within settle_tolerance for settle_s, then hold_s (or timeout)
    opt hold_s > 0
        Policy->>Leader: Release the sync hold
    end
    Note over Policy: picking_up (joint by joint)
    Note over Policy: following (all joints caught)
```

- **Settle.** All synced joints must stay within `settle_tolerance` in follower units for `settle_s` (default 0.3 s). The leader's separate `takeover_sync` home status uses a tolerance of 1 leader unit.
- **Hold.** A positive `hold_s` keeps the leader at the synced pose after settling, so you can take a firm grip. The policy row shows the time left. If a synced joint leaves tolerance, settling and the hold restart.
- **Timeout.** If `timeout_s` elapses before settling, pickup can begin on a fresh sample. An active hold runs to completion while all synced joints remain within tolerance. The usual joint-by-joint pickup rules apply.
- **Release.** With `hold_s` set above zero, the policy releases the leader once all joint controllers sharing it finish syncing. If the message never arrives, the leader ends the hold after `timeout_s + settle_s + hold_s + 2` seconds. At zero hold, the leader ends the move after its own home settle or timeout. `release_s` fades out the current-law sync springs, and the leader's home status shows `releasing` during the fade.
- **Trigger rest.** With `leader.triggers: true`, each mapped return spring outside `teleop_hold` moves its rest to the held gripper pose using its own current cap. These joints join the settle check. Each teleop joint controller needs at least one eligible mapping. The override survives sync release, appears as `trigger_rest` in the leader status, and is replaced at the next sync.
- **Cancel.** `start`, `policy`, `stop_teleop`, `stop`, `discard`, `home`, `estop`, `release`, and `quit` end sync immediately and restore the configured trigger rests. A follower in FAULT or ESTOP, or a silent follower, resets the policy's teleop and cancels the sync the same way; the leader keeps torque on.

### For leader developers { #leader-developers }

Implement [`TakeoverSyncInput`](../reference/python-api/policy.md#leader-sync) with `takeover_sync_plan(options) -> SyncPlan` on the input and `on_sync` on its reader. The plan identifies drive and rest joints by leader name. The policy maps the held follower targets back to leader units and sends them in the `sync` message. Its optional `rest` mapping carries the new rests by leader joint name. `on_sync` also receives `{release: true}` (let the springs go, fading over `release_s`) and `{cancel: true}` (end the move at once and restore the rests, torque stays on).

## What is recorded { #recording }

- Recorded teleop commands from pickup onward carry `action.intervention` 1, including commands that still hold some joints. The automatic sync hold carries 0. The feature exists only in configurations with `teleop:` ([Validity flags](../data/format.md#valid)). The leader is also recorded as an input, so the dataset name differs (Rakuda2: `-eval-teleop`).
- Teleop outside an episode records nothing. The first one or two rows of an episode may still carry the person's command from just before `start` and then have `action.intervention` 1.

## Holding joints during teleoperation <span class="status status--mock">Mock only</span> { #teleop-hold }

To keep selected joints in place during setup and interventions, add these keys to the policy YAML. This example holds the wrist of the arm follower.

```yaml
teleop: [controller.yaml]
hold: [arm.wrist]
teleop_hold: true
```

Use `follower.joint` names. A policy’s `options()` can override the YAML `hold` list. A complete `type: joint` mapping supports inputs with different names, order and units.

Each takeover snapshots the follower target, falling back to measured position when the target is unavailable. Held joints skip pickup. Intervention hooks see the held values, and the controller restores them after hooks before speed limiting. With the default `false`, every joint follows the input after pickup.
