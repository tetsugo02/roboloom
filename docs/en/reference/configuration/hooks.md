# Episode hooks (hooks)

<span class="status status--mock">Mock only</span>

| Detail | Description |
| --- | --- |
| Scope | Optional `hooks` service node that gives the events of every episode to your own classes, with any controller ([Status labels](../status-labels.md)) |
| Usage and background | [Episode hooks](../../data/episode-hooks.md), [Where episode hooks run](../../explanation/hooks.md#episode-hooks) |
| Not the same | `hooks:` of a [policy controller](policy.md#hooks), which can change commands |

## Enabling and node file { #enabling }

| Item | Value | Notes |
| --- | --- | --- |
| Top-level key | `hooks: nodes/hooks.yaml` | In `config.yaml`. An option with `set: {hooks: null}` turns it off |
| Launch option | `options.<name>.set: {hooks: nodes/hooks.yaml}` | Needs no `dataset` name: the recorded features do not change |
| Inheritance and mock values | `extends`, `without`, `mock.yaml` | As in other node files |
| Reserved node name | `hooks` | Only in a configuration that has the service |
| Without the key, or with an empty list | — | No such node; the dataflow is as if the key did not exist |

## Node keys { #keys }

| Key | Type | Default | Unit | Notes |
| --- | --- | --- | --- | --- |
| `hooks` | list[mapping] | required | — | The hooks, each with a thread of its own |
| `hooks[].factory` | text | required | — | `module:callable`, imported from the installed packages or the robot's directory |
| `hooks[].kwargs` | mapping | `{}` | — | Arguments of the factory |
| `hooks[].name` | text | `Class:index` | — | Shown on the screen and in refusals; unique |
| `hooks[].check_start` | boolean | `false` | — | Ask the hook's `check_start` before each start and wait for the answer. A hook without that method is refused |
| `hooks[].timeout_s` | number | `5` | s | The longest a start waits for this hook. Needs `check_start: true` |
| `hooks[].requests` <span class="status status--mock">Mock only</span> | list[text] | `[]` | — | What the hook may ask the session for: `stop`, `teleop` ([End the episode](../../data/episode-hooks.md#requests)). `teleop` is refused where a policy has `teleop_sync` |

`from`, `writes`, `sources`, `on_error`, `budget_ms` and `record` belong to a policy's hooks and are refused here. So is a hook with a `step`, because nothing would call it.

## Methods { #methods }

| Method | When | Notes |
| --- | --- | --- |
| `connect(link)` | At load | `Hook` keeps the [`HookLink`](../python-api/policy.md#hooks) as `self.link` |
| `bind(spec)` | At load, after `connect` | `names` and `units` of the recorded action, `dataset_fps`. No observation, no sources |
| `check_start(event)` | Before a start, with `check_start: true` | Returns None or the reason not to start |
| `on_event(event)` | At each event | `Hook` calls `on_<event>` |
| `close()` | After the last event | At most 10 s after the recorder has ended |

## Status fields { #status }

| Field | Values | Meaning |
| --- | --- | --- |
| `state` | `loading`, `ready`, `failed` | A start is refused unless `ready` |
| `error` | text | Why the hooks did not load |
| `hooks.<name>.errors`, `.last_error` | count, text | Exceptions of the hook since the launch |
| `hooks.<name>.queued` | count | Events not handled yet |
| `log` | path | `hooks.log`, with the tracebacks. Present after an error |
