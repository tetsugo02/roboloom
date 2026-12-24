# Episode hooks

<span class="status status--mock">Mock only</span>

An episode hook is a Python class of yours that is told when an episode starts, ends, is saved, is discarded or could not be saved. The same class works in collection and in inference, because the session tells it, not the controller. Use it to give a signal, send a notification, keep the conditions of an episode, or check something before the robot moves.

To change the commands of a policy, use a [hook of the policy node](../policy/hooks.md) instead: an episode hook gets no observations and no commands.

## 1. Write the hook { #write }

Save the file next to the robot's configuration, or in an installed package. Define only the methods you need. `link` and `connect` are [reserved names](../policy/hooks.md#requests) of `Hook`: give attributes and methods of your own other names.

```python
# .roboloom/<robot>/bench.py
import getpass
from pathlib import Path

from roboloom.hooks import EpisodeSaved, EpisodeStarting, Hook


class Bench(Hook):
    def __init__(self, notice: str):
        self.notice = Path(notice)

    def check_start(self, event: EpisodeStarting) -> str | None:
        if self.notice.exists():
            return f"the bench is blocked: {self.notice.read_text().strip()}"
        self.link.record(operator=getpass.getuser())
        return None

    def on_episode_saved(self, event: EpisodeSaved) -> None:
        for warning in event.warnings:
            self.link.notify(f"episode {event.episode_index}: {warning}", "warn")
```

## 2. Name it in the configuration { #configure }

```yaml
# .roboloom/<robot>/nodes/hooks.yaml
hooks:
  - factory: bench:Bench
    kwargs: {notice: /tmp/bench_blocked.txt}
    name: bench
    check_start: true
    timeout_s: 5
```

```yaml
# .roboloom/<robot>/config.yaml
hooks: nodes/hooks.yaml
```

To choose the hooks at launch, name the file in a [launch option](../reference/configuration/index.md#launch-options) instead: `set: {hooks: nodes/hooks.yaml}`. An experiment file turns them on through such an option. All keys are in the [configuration table](../reference/configuration/hooks.md).

The [configuration kept with the dataset](recording.md#metadata) includes this file. Do not write a token or a webhook URL in `kwargs`: let the hook read it from an environment variable.

## 3. Know which events come { #events }

```mermaid
flowchart LR
    C["check_start<br/>(only with check_start: true)"] --> S[episode_started]
    S --> E[episode_ended]
    E --> V[episode_saved]
    E --> F[episode_save_failed]
    E --> D[episode_discarded]
```

- `Hook` calls `on_<event>`, such as `on_episode_saved`. The fields of each event are in the [Python API](../reference/python-api/policy.md#hooks).
- Every `episode_started` is followed by one `episode_ended` and then by exactly one of the last three.
- With background saving, `episode_saved` can come after the next `episode_started`. Compare `episode_id` to tell the episodes apart.
- `episode_discarded` has a `reason`. For a [run that ended early](recording.md#aborted-runs) it is that run's `ended` (`estop`, `fault`, `policy`, `controller`, `node`, `interrupt`), with the `node` and the `error`. Otherwise it is `discarded` (you or your script dropped it, or closed the session with it open) or `shutdown` (`quit` was sent to the dataflow, or the operator's process was gone, with it open).
- An episode that an earlier run left unsaved gives only `episode_saved` or `episode_save_failed`, with `episode_id` None.

A hook works on a thread of its own, in a process of its own. A slow handler, or one that raises, never stops an episode: the error is counted and shown, and the traceback is in `hooks.log`. After the last episode, the hooks have 10 s to finish.

## 4. Refuse a start { #check-start }

With `check_start: true`, the session asks the hook after its own checks and before anything is sent to the robot.

| What `check_start` does | What happens |
| --- | --- |
| Returns `None` | The episode starts, if every node is still ready |
| Returns text | The start is refused, with the text as the reason |
| Raises, or takes longer than `timeout_s` | The start is refused |

- The start reaches neither the robot nor the policy while the session waits: the robot holds, or goes on following a teleoperation you had already started. Any newer command except `save` cancels the waiting start; on the operator screen those are Emergency stop and Quit.
- `event.status` has the latest [status](../reference/operator-screen.md) of every node: rates, modes, free disk space. It has no images.
- An event that is still being handled delays the check of the same hook, and that counts towards `timeout_s`. Hand slow work to a thread of your own.

## 5. Add values to the record { #record }

`self.link.record(name=value, ...)` adds named values to the `fields` of the [episode's record](recording.md#episode-records): text, finite numbers or booleans.

- They belong to the episode of the event being handled. From a thread of your own, pass its id: `record(episode_id, name=value)`.
- A value given when the episode is saved wins over the hook's value of the same name.
- What a handler records after the save is added in a line of its own, which leaves the verdict and the time it was given as they are. A value that `roboloom label` has changed since the save stays as the operator set it.
- A discarded episode has no record. For a run that ended early, the values recorded before the discard are kept.
- A handler may call `record` many times in a row, but a loop that never pauses can lose values without a note. All values of an episode, with the experiment's `fields` and those given at the save, take at most 2048 bytes as JSON; a single call with more raises `ValueError`. They are kept one by one, in the order they were recorded. A note names those that do not fit, and `session.log` has the names of all; the episode is saved all the same. `name=None` takes a value back and makes room.
- If the values given at the save do not fit beside those of the hooks, only the given ones are kept, with a note.

## 6. Tell the operator or end the episode { #requests }

`self.link.notify(text, level)` shows a line to the operator, and rings with [`bell: true`](../reference/operator-screen.md#bell).

<span class="status status--mock">Mock only</span> With `requests: [stop]` in its YAML entry, a hook can end the running episode: `self.link.request("stop", "the door is open")`, for example from a thread that watches a sensor of its own. That is the episode running when the thread asks, also while the hook still works on events of the one before. The episode is then saved, or left for you to decide, as when its time is up. `requests: [teleop]` with `self.link.request("teleop", reason)` hands a policy's episode to the leader; in collection the leader drives already, so it is refused there. The rules are those of [a policy's hook](../policy/hooks.md#requests).

## 7. Try it without the robot { #verify }

1. `roboloom validate <robot> --mock` checks the file and imports the hooks.
2. `roboloom record <robot> --mock --task "test" --seconds 3 --episodes 2 --plain` runs them.
3. Look at the `fields` in `meta/roboloom_episodes.jsonl` of the dataset.

## If a hook does not load { #load-failure }

`Start` is refused with the reason, and the traceback is in `hooks.log`. Recording does not go on without the hook, because its checks and values would be missing unnoticed. `InProcessSession` refuses a configuration with `hooks:` for the same reason.
