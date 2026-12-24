# Hooks

<span class="status status--mock">Mock only</span>

A hook is a local extension of a policy node: gate releases, correct residual actions, or observe lifecycle events without changing the policy implementation. Hooks are **mock only**; this example is not a validated tactile detector.

There are two kinds of hooks. Both are listed under a key named `hooks:`, but in different files:

| What you want | Kind of hook | Where to list it |
| --- | --- | --- |
| Check or change the commands of a policy in every action period, or keep a value in every row | A hook of the policy node with a `step` (this page) | `hooks:` in the policy controller's YAML |
| Act when any episode starts, ends, is saved or discarded, in collection too, or refuse a start | An [episode hook](../data/episode-hooks.md) | `hooks:` in `config.yaml`, with the path of a node file |

A hook of the policy node gets [events](../explanation/hooks.md#lifecycle) as well, but only those of the policy: the start and end of its episodes, takeover and handback, restarts, stale observations. It is not told whether an episode was saved.

## 1. Write a local hook { #write }

Save this file next to the robot configuration, or in an installed package. The example assumes gripper counts increase toward open. Replace its image-mean condition with a task-specific detector before hardware validation. `step` may return `None` for unchanged input.

```python
# .roboloom/<robot>/release_gate.py
from collections.abc import Sequence

import numpy as np

from roboloom.errors import ConfigError
from roboloom.hooks import Hook, HookSpec, Requirements, StepContext


class ReleaseGate(Hook):
    def __init__(self, joints: Sequence[str], max_image_mean: float = 80):
        self.joints = tuple(joints)
        self.max_image_mean = max_image_mean

    def requirements(self) -> Requirements:
        return Requirements(
            observe=(
                "observation.state",
                "observation.images.digit_left",
                "observation.images.digit_right",
            ),
            writes=self.joints,
            sources=("policy", "teleop"),
            on_error="hold",
        )

    def bind(self, spec: HookSpec) -> None:
        if any(
            spec.units[spec.names.index(j)] != "dynamixel_count" for j in self.joints
        ):
            raise ConfigError("this example assumes counts increasing toward open")

    def step(self, action: np.ndarray, ctx: StepContext) -> np.ndarray:
        observed_state = ctx.observation["observation.state"]
        left = ctx.observation["observation.images.digit_left"]
        right = ctx.observation["observation.images.digit_right"]
        # Mock demonstration only: replace with your validated tactile detector.
        allow = (
            bool(np.isfinite(observed_state).all())
            and max(float(left.mean()), float(right.mean())) < self.max_image_mean
        )
        for joint in self.joints:
            if joint not in ctx.names:
                continue
            i = ctx.index(joint)
            if not allow and action[i] > ctx.state[i]:
                action[i] = ctx.held[i]
        ctx.note(allow_release=allow)
        return action


def make(joints: Sequence[str], max_image_mean: float = 80) -> ReleaseGate:
    return ReleaseGate(joints, max_image_mean)
```

## 2. Claim writes in YAML { #configure }

Enable both DIGIT sensors in the robot configuration, then add the hook to the policy node. `observe` keys must come from followers or the node’s `observe:` sources. For policy-only operation, narrow `sources` to `[policy]` and omit `teleop:`.

```yaml
# Add to nodes/policy_teleop.yaml (its teleop: controllers stay configured).
observe: [camera, digit_left, digit_right]
hooks:
  - factory: release_gate:make
    kwargs:
      joints: [follower.r_arm_grip, follower.l_arm_grip]
      max_image_mean: 80
    writes: [follower.r_arm_grip, follower.l_arm_grip]
    sources: [policy, teleop]
    on_error: hold
    budget_ms: 3
    name: release_gate
```

## 3. Contribute a hook from a policy { #policy-hooks }

An optional `policy.hooks() -> Sequence[Hook]` is called after `policy.bind(spec)`. Return your hook instances there. A writing contribution requires the explicit YAML claim below; missing claims refuse loading and print these two entry lines. Contributions occupy that slot; without it, observe-only contributions go first.

```yaml
hooks:
  - from: policy
    writes: [follower.r_arm_grip, follower.l_arm_grip]
```

## 4. Record what a hook noted { #record }

<span class="status status--mock">Mock only</span>

`ctx.note(score=0.8)` keeps up to 16 small values (numbers, booleans, text). The last value of each is in the [status](../reference/operator-screen.md#hooks) and, with the counts of each hook, in the [episode's record](../data/recording.md#episode-records). Nothing has to be declared for that.

To have a value in every row of the dataset, declare its name and dtype (`float32` or `int64`) under `record`:

```yaml
hooks:
  - factory: release_gate:make
    # kwargs, writes and the rest as above
    name: release_gate
    record: {allow_release: int64}
```

| Column | Content |
| --- | --- |
| `hook.release_gate.allow_release` | What the hook noted in the step whose command the row records as `action` |
| `hook.release_gate.valid` | 1 when that step noted every declared value, else 0. A value it did not note repeats the last one of the episode (0 before the first) |

- Note every declared value in every step, also while nothing is wrong. During a takeover, only hooks with `teleop` in their `sources` step.
- `float32` takes numbers and booleans, `int64` whole numbers and booleans. Another value (text, for example) leaves the row not valid and counts in `hook_errors`; the action the hook chose is sent all the same.
- `name` is required, with letters, digits, `_` and `-`. Two hooks that record need different names.
- With `from: policy`, the policy must bring exactly one hook with a `step`. `backend: server` is refused.
- The columns belong to the dataset's layout. A dataset recorded without them cannot be continued: give the episodes another dataset (`dataset:` of the [experiment file](../reference/configuration/index.md#experiments) or of the option).
- A policy trained on the dataset does not get these columns as input.

## 5. Tell the operator, hand over or end the episode { #requests }

<span class="status status--mock">Mock only</span>

```python
# .roboloom/<robot>/slip_alarm.py
import numpy as np

from roboloom.hooks import Hook, Requirements, StepContext


class SlipAlarm(Hook):
    """Mock demonstration: the gripper closed further than the object allows."""

    def __init__(self, joint: str, closed: float):
        self.joint, self.closed = joint, closed

    def requirements(self) -> Requirements:
        return Requirements(requests=("teleop",))

    def step(self, action: np.ndarray, ctx: StepContext) -> None:
        if ctx.state[ctx.index(self.joint)] < self.closed:
            ctx.notify("the gripper is empty", "warn")
            ctx.request("teleop", "the object slipped")
```

```yaml
hooks:
  - factory: slip_alarm:SlipAlarm
    kwargs: {joint: follower.r_arm_grip, closed: 1700}
    name: slip_alarm
    requests: [teleop]    # and / or stop
```

| Call | What happens | Permission |
| --- | --- | --- |
| `ctx.notify(text, level="info")` | The operator reads `<hook>: <text>`, on the screen and with `--plain`. With [`bell: true`](../reference/operator-screen.md#bell) it rings: once for `info`, twice for `warn`, three times for `error` | None |
| `ctx.request("teleop", reason)` | The leader takes over, as when the operator presses `t` ([an intervention](intervention.md#hook-takeover)) | `requests: [teleop]` |
| `ctx.request("stop", reason)` | The episode ends as when its time is up, and is saved or left for you to decide as usual | `requests: [stop]` |

- `requests` in the YAML decides. A hook that names in `Requirements.requests` what its entry does not allow is refused at load; one that asks without permission is refused when it asks. For a hook the policy brings, write the `- from: policy` entry with `requests`.
- A request passes the same checks as the operator's command: `teleop` needs `teleop:` in the policy YAML, and is refused while a follower is in FAULT or ESTOP. What the operator does comes first. A request older than their last command, after ESTOP or after the end of its episode has no effect.
- The answer is shown, and kept under `requests` in the [episode's record](../data/recording.md#episode-records), also when it is no.
- You may call both in every step. A request counts once until the control changes (a takeover or a handback) or the next episode starts, so a hook that goes on asking takes over again after a handback. The same text is shown again after 5 s, and at most 5 texts of a level in 5 s.
- The action of the step is sent all the same. To keep the gripper closed until the leader has it, change the action as well (`writes`).
- `requests: [teleop]` is refused together with [`teleop_sync`](intervention.md#teleop-sync): the leader's arms would move by their motors although nobody pressed anything. Use `notify`, and press `t` yourself.
- Outside `step`, in an event handler or a thread of your own, use `self.link.notify(...)` and `self.link.request(...)`. This needs the base class `Hook`.
- `link` and `connect` are reserved names of `Hook`: roboloom calls `connect(link)` before `bind`, and that sets `self.link`. A hook that has a `link` of its own (set in `__init__`, on the class or as a property) keeps it. It is then not connected, and a warning in the log says so; `ctx.notify` and `ctx.request` work all the same. Give a method of your own another name than `connect`: roboloom would call it with the link.
- Hooks on a [policy server](remote.md#hooks) cannot reach the session: name them in `hooks:` of the policy node.

## 6. Check the mock run { #verify }

1. Validate the configuration with `roboloom validate <robot> --with policy_teleop,digit --mock`. The example needs `digit` for its two sensors; `policy_teleop` turns on `policy`, too.
2. Launch a mock policy episode with the same options and try takeover and handback. Steps run only during an episode of the policy, not in plain teleoperation or collection: `hooks:` of any other controller is refused at load.
3. Inspect `hook_ms`, `hook_max_ms`, `hook_errors`, `hook_error`, `hook_over`, `filtered` on the screen, and `hooks` (each hook's counts and notes) in the details of the policy node. For a saved episode, the same `hooks` are in its [record](../data/recording.md#episode-records), under `controllers.<policy>.hooks`. The policy's [log file](custom.md#output), `<policy>.log`, has each hook's episode-end line (`ms`, `max_ms`, `errors`, `last_error`, `over`, `changed`, `notes`) and the tracebacks of its errors, those of event handlers included. `<policy>` is the name of the controller.
4. Check `action.filtered` in the dataset. It is float32 `[1]`, OR over all commands/followers in a row, and exists only when YAML has nonempty hook `writes`. Check the columns of `record`, too.

To see in which rows a hook changes the action, give it a recorded episode with [`roboloom check-policy`](evaluation.md#check-policy). It needs no robot and no dataflow.

See [configuration tables](../reference/configuration/policy.md#hooks), [Python API](../reference/python-api/policy.md#hooks), and [where hooks run](../explanation/hooks.md).
