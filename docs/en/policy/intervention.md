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
- A gripper does not move until you squeeze the trigger to where the gripper is, so taking over never drops what it holds.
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

## What is recorded { #recording }

- The recording marks the rows a person drove with `action.intervention` (1). The feature exists only in configurations with `teleop:` ([Validity flags](../data/format.md#valid)). The leader is recorded as an input too, so the dataset name differs (Rakuda2: `-eval-teleop`).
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
