# Evaluation and replay

How to keep whether each policy run succeeded, how to check a policy and its hooks on a recorded episode, and how to replay recorded actions through the policy path.

## Recording an evaluation's verdicts { #labels }

Runs saved with `roboloom infer --task <text>` (`record` in Python) go into the evaluation dataset. Whether each run succeeded can be kept in the episode records (`meta/roboloom_episodes.jsonl` in the dataset).

```bash
uv run roboloom infer --seconds 30 --episodes 10 --confirm --task "pick up the cup"
uv run roboloom label --with policy 3 failure --note "missed the grasp"   # afterwards, for episode 3
uv run roboloom label --with policy last success                           # the newest saved episode
uv run roboloom check-dataset --with policy                                # labels: 7 success, 3 failure, ...
```

- With `--confirm`, press `y` (success) or `n` (failure) on the operator screen once the episode has stopped, or type `save success` or `save failure` in its input or at the `--plain` prompt. Use `save` to keep an episode without a verdict or `discard` to repeat its episode number. <span class="status status--mock">Mock only</span>
- For episodes collected with `roboloom run`, type the same save commands in the operator screen or send `roboloom session save success` from another terminal. In Python, use `record(..., label=...)` or `save(label=...)`.
- To set or change a verdict afterwards, use `roboloom label [robot] <episode> success|failure` ([CLI](../reference/cli.md#label)). `<episode>` is the index in the dataset: the screens and the log give it as `dataset episode 42`, next to the number in this run (`episode 3/10`). `last` is the newest saved episode <span class="status status--mock">Mock only</span>. `roboloom check-dataset` counts the verdicts of the whole dataset ([CLI](../reference/cli.md#check-dataset)), `roboloom results` those of each task, policy and condition ([Counting the results](#results)).
- The record also holds what the policy reported for the run (inference time `infer_max_ms`, the steps asynchronous inference dropped as late `dropped`, its error) and the recorder's metrics. The keys are listed in [Episode records](../data/recording.md#episode-records).
- Each saved policy episode includes its loaded factory and kwargs or server settings under `controllers.<controller>.policy`. <span class="status status--mock">Mock only</span> [Recorded policy metadata](run.md#policy-metadata)
- A run that ended early (ESTOP, FAULT, a failed policy) is not saved. Its outcome goes into another file, `meta/roboloom_aborted.jsonl`, and `roboloom check-dataset` prints their number on a line of its own: without them, a policy that often has to be stopped looks better than it is. <span class="status status--mock">Mock only</span> [Runs that ended early](../data/recording.md#aborted-runs)
- LeRobot does not read this file; training is unaffected.

### Conditions and causes { #fields }

<span class="status status--mock">Mock only</span> Named values, such as the object, its start position or the kind of failure, can be kept with each episode as `fields`.

```bash
uv run roboloom label --with policy 3 failure --field object=cup --field cause=slip
uv run roboloom label --with policy 3 --field cause=drop    # changes one field; the verdict stays
uv run roboloom label --with policy 3 --field cause=        # removes it
```

| Where | How |
| --- | --- |
| Operator screen, `--plain`, `--confirm` prompt | `save failure cause=slip object="red cup"` |
| Another terminal | `roboloom session save 'failure cause=slip'` |
| Python | `record(..., fields=...)`, `save(fields=...)` ([From Python](#labels-python)) |
| Every episode of an experiment | `fields` in the [experiment file](../reference/configuration/index.md#experiments) |
| Chosen from a list at each save | `field_choices` in the experiment file |
| Afterwards | `roboloom label ... --field name=value` ([CLI](../reference/cli.md#label)) |

```yaml
# configs/roboloom/drawer.yaml
fields: {object: cup, distance_cm: 5}           # in the record of every episode
field_choices: {cause: [slip, drop, timeout]}   # the operator screen asks for it at each save
```

- What a save gives wins over the experiment's `fields`: `object=mug` replaces the value for that episode, and `object=` leaves it out. [Runs that ended early](../data/recording.md#aborted-runs) have the experiment's `fields` too.
- With `field_choices`, the operator screen opens a list before it saves ([Fields asked for when saving](../reference/operator-screen.md#field-choices)). `record` and `infer` need `--confirm` to ask after every episode; without it they save by themselves. A chosen value keeps its type: `5` stays a number. So does a value of the list typed on the operator screen or at the `--confirm` prompt.
- A name has at most 64 characters and no `=`. A value is text, a finite number or `true` / `false`. Typed values are text. All fields of an episode together take at most 2048 bytes as JSON.
- Anything else is refused before the episode is saved, and the episode stays there to save again.

### Counting the results { #results }

<span class="status status--mock">Mock only</span> `roboloom results` lists every run and counts the successes by task, policy and field ([CLI](../reference/cli.md#results)). It reads the dataset's metadata only.

```bash
uv run roboloom results --with policy                       # by task, policy and every field
uv run roboloom results --with policy --by policy object    # by these only
uv run roboloom results --with policy --csv results.csv     # also one line per run
```

```text
dataset: .roboloom/rakuda2/datasets/rakuda2-eval
episode  result      frames  policy  task             fields      note
      0  success        571  A       pick up the cup  object=cup
      1  failure        448  A       pick up the cup  object=mug  missed the grasp
      2  success        393  B       pick up the cup  object=cup
      3  unlabelled     451  B       pick up the cup  object=mug
      -  aborted        132  B       pick up the cup  object=mug  estop: follower is ESTOP

policies:
  A  my_lab.policies:load  checkpoint=/data/act/050000
  B  my_lab.policies:load  checkpoint=/data/act/100000

all runs: success 2/3 (67%), 2/4 (50%) counting 1 aborted, 1 unlabelled

by policy:
  A  success 1/2 (50%)
  B  success 1/1 (100%), 1/2 (50%) counting 1 aborted, 1 unlabelled

by object:
  cup  success 2/2 (100%)
  mug  success 0/1 (0%), 0/2 (0%) counting 1 aborted, 1 unlabelled
```

- A rate always stands next to its number of runs. When runs [ended early](../data/recording.md#aborted-runs), it is given twice: among the labelled episodes, and with the aborted runs counted as not successful. Unlabelled episodes are in neither.
- Policies are told apart by their factory and `kwargs`, and named A, B, ... below the table with the arguments that differ. A policy server is told by its address and what its policy's `describe()` returns. A checkpoint overwritten under the same path counts as the same policy.
- `unknown` is a policy whose [metadata](run.md#policy-metadata) was not recorded (by an earlier version, for example). Episodes recorded by teleoperation have no policy.
- A field's value is compared as text: `3` from Python and `3` typed are one group. A group `not given` holds the runs without the field.

### From Python { #labels-python }

- `record(..., label="success")` and `save(label="failure", note="...")` save the episode with a verdict (`success` or `failure`) and a note.
  - `record` also takes a function as `label`: it receives the stopped episode (`result`) and returns the verdict. Returning `None` saves without one.
    It can look at the last image or joint values with [`latest`](../reference/python-api/session.md#latest). <span class="status status--mock">Mock only</span>
  - Any other string raises `ValueError` before anything is saved.
- `fields` takes a mapping of names to values in `record` and `save`, for example `fields={"object": "cup", "distance_cm": 5}`. In `record` it may also be a function of the stopped episode that returns one. The values are checked before the robot moves; those of a function after the stop, and a wrong one discards the episode. <span class="status status--mock">Mock only</span>
- The recorder writes the [episode record](../data/recording.md#episode-records) with or without a verdict after the dataset write. With [background saving](../data/recording.md#background-saving) <span class="status status--mock">Mock only</span>, call `wait_saves()` before reading the records, or use `save(wait=True)` for one episode.
- To set or change a verdict or fields afterwards, `roboloom.recording.episodes.label(...)` works too ([Python API: recording](../reference/python-api/recording.md)).

```python
from roboloom.recording import episodes

for k in range(10):
    s.record(
        "pick up the cup",
        seconds=30,
        label=lambda ep: "success" if cup_lifted() else "failure",
    )
s.wait_saves()
records = episodes.read(s.cfg.output)
print(episodes.summary(s.cfg.output, s.episodes))
# labels: 7 success, 3 failure, 0 not labelled (70% of the labelled)
```

`roboloom.recording.results` holds the functions behind `roboloom results` ([Python API: recording](../reference/python-api/recording.md#results)).

```python
from roboloom.recording import results

rows = results.table(".roboloom/rakuda2/datasets/rakuda2-eval")
for group in results.tally(rows, "policy"):
    print(group.policy_kwargs, group.describe())
results.write_csv(rows, "results.csv")
```

## Checking a policy on a recording <span class="status status--mock">Mock only</span> { #check-policy }

`roboloom check-policy` gives the rows of a recorded episode to a policy and its hooks, through the same policy controller as `roboloom infer`, and compares their commands with the recorded actions. It shows, before the robot moves, whether the observation names, shapes and units fit, how long an inference takes, and in which rows a hook changes the action. It opens no device and starts no dataflow.

```bash
uv run roboloom check-policy --experiment cup \
    --dataset .roboloom/rakuda2/datasets/rakuda2 --episode 3 --out outputs/check
```

```mermaid
flowchart LR
  row["recorded row<br/>(state, images, inputs)"] --> infer["policy.infer()<br/>history, chunk"]
  infer --> hold["hold"] --> hooks["hooks"] --> speed["interpolation,<br/>max_speed"]
  speed --> compare["compare with the<br/>recorded action"]
  row -. "next row, whatever the policy did" .-> row
```

The summary it prints looks like this:

```text
policy: my_lab.policies:load_act
episode 3 of /home/me/lab/.roboloom/rakuda2/datasets/rakuda2: 356 rows, 15 fps, task 'pick up the cup'
actions: 356 at 15 Hz
open loop: the policy's actions do not change the next observation
inference: 45 calls, p50 21.4 ms, p95 24.0 ms, max 310.2 ms (first 310.2 ms; one action lasts 66.7 ms)
hooks changed 15 of 356 actions (rows 120-134)
  release_gate: changed 15, 0 errors, max 0.4 ms
what the hooks said and asked for (nothing was done):
  row 121, release_gate: asks for teleop (the object slipped)
difference from the recorded action (mean, max):
  joint                                  policy              command  unit
  follower.torso_yaw                       hold          0         0  dynamixel_count
  follower.r_arm_grip            11.2      80.6      14.9       310  dynamixel_count
  ...
rows: outputs/check/rows.parquet
```

- **Open loop.** The followers do what was recorded, whatever the policy says. Each action starts from the recorded target; `history["action"]` and a hook's `ctx.held` and `ctx.previous` are the recorded actions too. A small difference from the recording does not show that the policy succeeds on the robot, where its own actions decide what it sees next.
- **The clock is the recording's** and stands still during an inference. Inference times are measured, but a slow policy is not late here. A source whose recorded samples stopped does become `stale_observation`, as in a run. The rows follow each other as fast as they are computed, and a hook or policy that reads the computer's clock (`time.time()`) sees that speed; `ctx.t_ns` and `observation["timing"]` have the recording's clock.
- **The recorded action is the first command sent in the row.** Where a policy drove the recording with interpolation, that command is still close to the action before, so the same policy differs from its own recording by about one action.
- **Hooks run for real.** A hook that writes logs writes them, possibly into the same directory as its logs of robot runs. The command names the hooks before it starts; give them another path in their `kwargs` if that matters. Their episode events have the recorded episode's index, and a temporary directory as `dataset_root`.
- **What a hook asks for is only printed.** [`notify` and `request`](hooks.md#requests) are listed with the row they came in and, for a request, whether the YAML allows it. The episode goes on under the policy. As in a run, a hook that goes on asking counts once.
- **Not run**: `FollowerSafety` (joint limits and jumps), teleoperation, and the recorder.
- **Refused**: `inference: async`, and a dataset that does not record what the controller observes and commands with the same shapes and names. The error names each feature.
- The policy is given the recorded task. Images come from the dataset; those stored as video differ slightly from what the camera gave.
- As in a run, the working directory is a temporary one: give paths in `kwargs` as absolute paths.
- The policy uses the same GPU as in a run. Do not check a policy while the robot is running.

An exception of the policy, or a hook with `on_error: fail`, ends the check there; the rows until then are kept, the traceback is printed and the exit code is 1. The options and the columns of `rows.parquet` are in the [CLI](../reference/cli.md#check-policy).

### From Python { #check-policy-python }

```python
from roboloom.config import load_config
from roboloom.policy.offline import check_policy

cfg = load_config("rakuda2", options=["policy"], mock=True)
result = check_policy(cfg, ".roboloom/rakuda2/datasets/rakuda2", episode=3)
print(result.describe())
changed = [row["row"] for row in result.rows if row["changed"]]
error = abs(result.column("policy") - result.column("recorded"))  # [actions, joints]
```

The result is a `PolicyCheck` ([Python API: policy](../reference/python-api/policy.md#offline)). The process works in the temporary directory until `check_policy` returns.

## Replaying a recording <span class="status status--mock">Mock only</span> { #replaying-a-recording }

`roboloom.policy.replay:load` sends the recorded `action` rows of one episode to the followers, whatever is observed. It runs the same path as a learned policy (controller, speed limit, interpolation, safety checks), so it checks that path without a model, and the replay's recorded `observation.state` can be compared with the original episode.

```bash
uv run roboloom infer rakuda2 --seconds 20 --home --task replay \
    --policy roboloom.policy.replay:load \
    --policy-kwargs "{\"path\": \"$PWD/.roboloom/rakuda2/datasets/rakuda2\", \"episode\": 0}"
```

- `path` is a recorded dataset or a `.npy` file `[T, n]` of actions (to check the joint order and units of data from another tool). Give it as an absolute path ([Configuration](run.md#configuration)). `stride: k` takes every k-th row (`rate_hz` must be `dataset_fps / k`); `horizon` is the chunk length.
- The dataset's action names and rate are checked against the configuration at load.
- It cannot be combined with `inference: async` (refused at load): a replay returns its rows in order whatever is observed, so replacing the queued actions would skip recorded rows.
- Move the robot to the episode's first pose before starting ([home](run.md#home); `--home` needs `home:` in `nodes/policy.yaml`), and keep `max_speed` low on the first try. After the last action the followers stay there.
