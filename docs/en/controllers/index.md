# Controllers

A controller turns the values of an input (a leader, a hand-held device, a policy) into follower targets. The settings come in three parts.

| Setting | Role | Examples |
| --- | --- | --- |
| `inputs` | reads the device the operator moves | Rakuda-mini (`rakuda_mini`), Pika Sense (`pika_sense`) |
| `controllers` | turns the input into follower targets; holds the start condition (alignment), speed limits and the input deadline | `joint`, `pose_ik`, `policy`, `parts` |
| `control` | the control law applied to a device's motors (the leader's spring, gravity compensation, …), run by the follower or leader node itself | `spring`, `gravity_comp`, `position` |

```mermaid
flowchart LR
  I["input<br/>inputs"] --> C["controller<br/>controllers"]
  P["policy"] --> C
  C -- "targets" --> F["follower<br/>followers"]
  F -- "state" --> C
  L["control law<br/>control"] -.-> I
  L -.-> F
```

## Types { #types }

| Controller | `type` | Input | Status |
| --- | --- | --- | --- |
| [Leader](leader.md) | `joint` | a leader with the same joints | <span class="status status--verified">Hardware-verified</span> |
| [Policy](policy.md) | `policy` | a learned policy (and a `joint` leader for interventions) | <span class="status status--verified">Hardware-verified</span> |
| [Pika Sense and IK](pose-ik.md) | `pose_ik` (`parts` to split it per arm) | the pose of a hand-held device | <span class="status status--dev">In development</span> |
| [Your own class](../contribution/index.md#own-controllers) | `module:Class` | an operator's input, or none (a timer, `rate_hz`); it may also read sensors | <span class="status status--mock">Mock only</span> |

## Teleop outside an episode { #teleop }

<span class="status status--mock">Mock only</span>

| Item | Behavior |
| --- | --- |
| Availability | At least one controller is configured and every controller follows operator input. This includes `joint`, `pose_ik`, `parts` whose inner controllers all follow operator input, and custom controllers that meet the same rule. A policy with `teleop:` uses [teleoperation and interventions](../policy/intervention.md#teleop). |
| Readiness | `teleop` checks controller readiness and alignment as `start` does. |
| `t` / `TELEOP: OFF ⇄ ON` | Toggle between following the input without recording and holding. Resolve a stopped episode before toggling |
| `teleop` | Arm the followers to follow the input without recording |
| `stop_teleop` | Hold the followers. Accepted outside an episode even when the followers are already holding. During an episode use `stop`. |
| `start` | Begin recording from the current pose. The followers continue to follow the input. |
| `home [NAME]` | Toggle teleop off or send `stop_teleop` before moving home |

## By robot { #by-robot }

| Robot | Leader | Policy | Policy with interventions | Pika Sense and IK |
| --- | --- | --- | --- | --- |
| [Rakuda2](../robots/rakuda2/controllers.md) | <span class="status status--verified">Hardware-verified</span> | <span class="status status--verified">Hardware-verified</span> | <span class="status status--verified">Hardware-verified</span> | <span class="status status--dev">In development</span> |
| [PiPER + Pika Gripper](../robots/piper/controllers.md) | — | <span class="status status--dev">In development</span> | — | <span class="status status--dev">In development</span> |

The table that also covers sensors and kinds of policies is the [Support matrix](../get-started/support-matrix.md). The controller keys are listed in [Controllers configuration](../reference/configuration/controllers.md).
