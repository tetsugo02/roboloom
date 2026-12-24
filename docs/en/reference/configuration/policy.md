# The policy controller (policy)

| Scope | Description |
| --- | --- |
| `type: policy` | Drives every follower in configuration order; [common controller keys](controllers.md#common), [running policies](../../policy/index.md) |

## Loading the policy { #loading }

| Key | Type | Default | Unit | Description |
| --- | --- | --- | --- | --- |
| `factory` | text | `required` | — | module:callable returning a policy; installed packages, then robot directory |
| `kwargs` | mapping | `{}` | — | Factory arguments |

## Where it runs (backend) { #backend }

| Key | Type | Default | Unit | Description |
| --- | --- | --- | --- | --- |
| `backend` | text | `process` | — | process: load in the node; server: remote inference (mock only) |
| `server` | mapping | `{}` | — | Server connection settings below; [remote guide](../../policy/remote.md) |
| `server.address` | text | `127.0.0.1:18765` | — | Server host:port |
| `server.authkey_env` | text | `ROBOLOOM_POLICY_AUTHKEY` | — | Shared secret environment variable name |
| `server.timeout_s` | number | `30` | s | Call timeout |
| `server.connect_timeout_s` | number | `30` | s | Connection wait at launch |

| Policy status | Meaning |
| --- | --- |
| `state: disconnected` | The server has ended the connection. The node connects again between episodes, and `start` is refused meanwhile; `error` names the address. [Restarting the server](../../policy/remote.md#restart) <span class="status status--mock">Mock only</span> |
| `reconnected` | After that, until the next `start`: the served policy's `describe()`. <span class="status status--mock">Mock only</span> |

## Observation and action { #observation-and-action }

| Key | Type | Default | Unit | Description |
| --- | --- | --- | --- | --- |
| `observe` | list[text] | `[]` | — | Input/sensor sources; follower state is always included |
| `rate_hz` | number | `required` | Hz | Policy action rate; use training rate |
| `action_horizon` | integer | `1` | actions | Use this many actions from each chunk |
| `max_speed` | mapping | `required` | follower unit/s | One positive speed per follower |
| `observation_history` | integer | `1` | frames | N frames in infer observation[history], plus preceding sent actions |
| `hold` | list[text] | `[]` | — | Replace these follower.joint targets before hooks; claimed hooks may change them |
| `home` | mapping | `—` | — | Saved pose; [home](control.md#home) |

## Inference (inference) { #inference }

| Key | Type | Default | Unit | Description |
| --- | --- | --- | --- | --- |
| `inference` | text | `sync` | — | sync or async (mock only); [guide](../../policy/async.md#asynchronous-inference) |
| `replan_at` | auto or integer | `auto` | actions | Async replan queue threshold; auto: half horizon, capped at horizon - 1 |

| Policy status | Meaning |
| --- | --- |
| `slow_inference` | The latest synchronous inference took longer than the smallest `max_age_ms` among the observed inputs and sensors. Shows the duration and the limiting source. <span class="status status--mock">Mock only</span> |
| `stale_drops` | Chunks cut short by stale observations in the current episode, including unfinished interpolation. The controller warns while the episode is running after a drop. <span class="status status--mock">Mock only</span> |
| Sync freshness | Starting a new inference requires fresh samples. Queued actions from a sync inference discount its blocking interval until each source delivers a post-inference sample. A frozen source still expires at most `max_age_ms` after the block. [Fresh samples](../../policy/custom.md#hold) <span class="status status--mock">Mock only</span> |

## Interpolation { #interpolation }

| Key | Type | Default | Unit | Description |
| --- | --- | --- | --- | --- |
| `interpolation_multiplier` | auto or integer | `auto` | — | Commands at rate_hz × N, whole Hz and at most slowest follower control_hz; auto: largest valid N |
| `interpolation` | text | `linear` | — | linear or pchip; [guide](../../policy/async.md#interpolation) |

## teleop { #teleop }

| Key | Type | Default | Unit | Description |
| --- | --- | --- | --- | --- |
| `teleop` | list[path] | `—` | — | Joint-controller YAMLs relative to this file; cover all followers exactly once; no feedback; [intervention](../../policy/intervention.md#teleop) |
| `teleop_hold` | bool | `false` | — | Keep the policy’s `hold` joints at their follower targets when teleoperation begins. Enabling requires `teleop`. [Held joints](../../policy/intervention.md#teleop-hold) <span class="status status--mock">Mock only</span> |
| `teleop_sync` | mapping | omitted (disabled) | — | [Move the leader before pickup](../../policy/intervention.md#teleop-sync). Requires `teleop` with actuated joint leaders. <span class="status status--mock">Mock only</span> |
| `teleop_sync.max_speed` | positive number | required | leader unit/s | Maximum speed of the leader's sync trajectory. <span class="status status--mock">Mock only</span> |
| `teleop_sync.settle_tolerance` | positive number | required | follower unit | Maximum difference between a mapped leader value and the held follower target for settling. <span class="status status--mock">Mock only</span> |
| `teleop_sync.timeout_s` | positive number | required | s | Maximum wait for settling. An active hold continues while the joints stay within tolerance. <span class="status status--mock">Mock only</span> |
| `teleop_sync.settle_s` | finite number ≥ 0 | `0.3` | s | Time every synced joint must stay within tolerance. <span class="status status--mock">Mock only</span> |
| `teleop_sync.hold_s` | finite number ≥ 0 | `0` | s | Additional hold after settling. Leaving tolerance restarts settling and the hold. <span class="status status--mock">Mock only</span> |
| `teleop_sync.release_s` | finite number ≥ 0 | `0` | s | Time to fade out the current-law sync springs on normal release. <span class="status status--mock">Mock only</span> |
| `teleop_sync.leader` | mapping | `{}` | — | Options validated by the leader input. <span class="status status--mock">Mock only</span> |
| `teleop_sync.leader.kp_mA_per_count` | positive number | group's `homing` gain | mA/count | Override the current-law sync spring gain. Set with `leader.max_mA`. <span class="status status--mock">Mock only</span> |
| `teleop_sync.leader.max_mA` | positive number | group's `homing` cap | mA | Override the current-law sync spring cap. Set with `leader.kp_mA_per_count`. The group's `max_current_mA` caps the total. <span class="status status--mock">Mock only</span> |
| `teleop_sync.leader.kd_mA_per_count_s` | finite number ≥ 0 | `0` | mA/(count/s) | Current-law sync spring damping based on reference minus measured velocity. <span class="status status--mock">Mock only</span> |
| `teleop_sync.leader.triggers` | bool | `false` | — | Sync the rest of mapped return-spring joints and include them in the settle check. Each teleop joint controller needs at least one such joint outside `teleop_hold`. <span class="status status--mock">Mock only</span> |

## Hooks { #hooks }

| Key | Type | Default | Unit | Description |
| --- | --- | --- | --- | --- |
| `hooks` | list[mapping] | `[]` | — | Mock only. Policy controllers only; YAML order. [How-to](../../policy/hooks.md), [execution](../../explanation/hooks.md). Not the `hooks` of `config.yaml`, which are [episode hooks](hooks.md) |
| `hooks[].factory` | text | `—` | — | module:callable; exactly one of factory or from |
| `hooks[].from` | text | `—` | — | policy only, at most once; required for policy-contributed writes and requests |
| `hooks[].kwargs` | mapping | `{}` | — | Factory arguments; cannot be used with from |
| `hooks[].writes` | list[text] | `[]` | — | Unique valid follower.joint names; limit containing all declared writes; nonempty enables action.filtered |
| `hooks[].sources` | list[text] | `requirements.sources` | — | Subset of declared policy/teleop; may only narrow; teleop requires teleop: |
| `hooks[].on_error` | text | `requirements or fail/pass` | — | fail: fail episode; hold: writable entries use held; pass: unchanged. Writing defaults fail, observe-only defaults pass |
| `hooks[].budget_ms` | number | `requirements or 500 / rate_hz` | ms | Positive finite; a step is only measured, overruns warn/count; default during teleop: half the measured input period. At ControlChanged and PolicyRestarted the hook is waited for up to [10 times this](../../explanation/hooks.md#threading) |
| `hooks[].name` | text | `Class:index` | — | Nonempty log/stats name; required with record |
| `hooks[].record` <span class="status status--mock">Mock only</span> | mapping | `{}` | — | Note name → `float32` or `int64`, at most 16; each is a dataset column `hook.<name>.<note>`, plus `hook.<name>.valid` ([Record what a hook noted](../../policy/hooks.md#record)) |
| `hooks[].requests` <span class="status status--mock">Mock only</span> | list[text] | `[]` | — | What the hook may ask the session for: `teleop`, `stop` ([Hand over or end the episode](../../policy/hooks.md#requests)). `teleop` needs `teleop:` and is refused with `teleop_sync` |

## Load rules { #load-rules }

| Rule | Behavior |
| --- | --- |
| `options()` | Policy observation_history, hold and action_horizon override YAML; `timing` has no YAML key ([Times of the observation](../../policy/custom.md#timing)) |
| `--policy / --policy-kwargs` | Override factory/kwargs only with process backend |
| `stale observation` | No pop or step; hold followers until fresh, then reset and PolicyRestarted(stale_recovered) |
| `from: policy` | Writing hooks require the slot and writes limit; absent observe-only contributions go first |
| `backend: server` | from: policy + nonempty writes, record or requests is refused; step hooks stay local |
| `overlap` | Allowed, logged at load; later hook wins |
| `API` | HOOKS_API = 1; newer requirements refused |

## Example { #example }

| Example | Link |
| --- | --- |
| Policy factory and local release gate | [Hooks](../../policy/hooks.md#configure) |
