# CLI

The `roboloom` commands. In a uv environment, prefix them with `uv run`. `roboloom --version` (`-V`) prints the version, and `roboloom <command> --help` lists each command's arguments. The CLI is a thin layer that calls the [Python API](python-api/index.md) and prints the result.

## Choosing the configuration and devices { #choosing-the-configuration }

Each robot has one configuration (`.roboloom/<robot>/config.yaml`). `[robot]` in a synopsis is optional: when `.roboloom/` holds a single robot, that one is used. A robot name (`rakuda2`) or a YAML file path also works. For commands that take other positional words, the first word is the configuration only when it names one (`roboloom commission follower` and `roboloom commission rakuda2 follower`, `roboloom session home` and `roboloom session rakuda2 home` are all valid).

### Common options { #common-options }

Real hardware is the default. Most commands that read the configuration accept these (the commands whose table lists "Common options"):

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `--with A,B` | list of names | — | Enable launch options (what they `requires` is enabled too; what `conflicts` is disabled) |
| `--without A,B` | list of names | — | Disable launch options (also ones with `default: true`; options requiring them are disabled too) |
| `--mock` | flag | off | Use mock devices instead of the hardware |
| `--video-codec CODEC` | `av1`, `libsvtav1`, `h264` | the recorder YAML | Codec of `storage: video` images (omitted: the recorder YAML; when appending, the saved videos' codec; H.264 when neither says; [Video codec](configuration/recorder.md#video-codec)) |
| `--experiment NAME` | name or path | — | An experiment file (`configs/roboloom/<NAME>.yaml` of the project, or a file path). It gives the robot, the options, what the nodes are given (the policy) and the dataset, and for `launch`, `record` and `infer` the task, length, episodes, home, and save confirmation. Values on the command line win ([experiment files](configuration/index.md#experiments)) |
| `--sensors A,B` | list of names | the configuration's defaults | Sensors to start and record (`""` selects none; [sensor selection](#sensor-selection)) |
| `--observe A,B` | list of names | the policy YAML's `observe` | Sensors the policy observes (`""` selects none) |

`--hardware` has been removed; passing it is an error that suggests `--mock`. For how launch options are defined and the rules they follow, see [Launch options](configuration/index.md#launch-options).

### Changing one value (--set) <span class="status status--mock">Mock only</span> { #set }

`validate`, `launch`, `run`, `record` and `infer` take `--set PATH=VALUE`. It changes one value of a node without a file, as `nodes` of an [experiment file](configuration/index.md#experiments) would, and may be repeated.

```bash
uv run roboloom infer --experiment drawer \
  --set controllers.policy.rate_hz=5 \
  --set controllers.policy.kwargs.checkpoint=$PWD/outputs/drawer/step_20000.ckpt
```

| Part | Meaning |
| --- | --- |
| `PATH` | `<role>.<node>.<key>`, with more keys for a nested value, or `recorder.<key>` |
| `VALUE` | JSON if it reads as JSON (`5`, `1e-4`, `true`, `null`), YAML if it starts with `[` or `{`, else text. `True` and `False` are booleans, too |

- **What wins**: `--set`, then the experiment, then the robot's configuration. Of two `--set` of one value, the later one. `--observe` and `--video-codec` win over a `--set` of the same value.
- The other values stay. A mapping merges by the rules of [`extends`](configuration/index.md#extends), and a list is given as a whole (`--set 'controllers.policy.observe=[camera]'`; one of mappings with a `name` or `group` merges entry by entry): a path does not go into one.
- The checks are those of an experiment file: an unknown node or key, `followers.*` and `recorder.max_age_ms` are refused. A misspelled key under `kwargs` is found only by the policy's `factory`.
- Refused as well:
    - a node to which the experiment gives a node file
    - `kwargs` together with `--policy-kwargs`, and `factory` together with `--policy`
    - `kwargs` and `factory` with [`backend: server`](../policy/remote.md), because the server loads the policy
- `meta/roboloom_config/` of a saved dataset keeps the resulting values and what was given (`set`).

## Launcher { #launcher }

Running `roboloom` in a terminal (or `roboloom launch`) first opens the robot list: the robots with a `.roboloom/<robot>/config.yaml`, each with its dataset name and default options. In a terminal, `run`, `record`, and `infer` also open the launcher first unless `--with`, `--without`, `--experiment`, or `--plain` is given; the command's arguments become its initial values. `roboloom` and `roboloom launch` always open it: what they are given only sets the [initial values](#launch). For the screens and keys, see [the launcher](operator-screen.md#launcher) on the operator screen page.

Before a hardware launch from a terminal, the CLI compares each Dynamixel node's EEPROM (Operating Mode, Current Limit) with the chosen options. If they differ, it prints the differences and writes them after the operator confirms (the same procedure as [`roboloom commission`](#commission)). For example, turning `gravity` on or off changes the leader's Operating Mode.

## run operations { #run-operations }

A running `run` takes these operations from the operator screen or from [`roboloom session`](#session).

| Input | Action |
| --- | --- |
| `start <task>` | Check readiness and start following and recording |
| `stop` | Stop following and recording (saving is a separate operation) |
| `save` | Save the stopped episode. By default, acknowledge when queued. [Background saving](../data/recording.md#background-saving) <span class="status status--mock">Mock only</span> |
| `discard` | Discard the episode |
| `teleop` | Drive the followers with operator input. See [teleop outside an episode](../controllers/index.md#teleop) (<span class="status status--mock">Mock only</span>) and [teleoperation and interventions](../policy/intervention.md#teleop) for availability. |
| `policy` | During an episode, hand back from the leader to the policy. Only for a policy with `teleop:`. See [teleoperation and interventions](../policy/intervention.md#teleop). |
| `stop_teleop` | End teleop and hold the followers outside an episode. See [teleop outside an episode](../controllers/index.md#teleop) (<span class="status status--mock">Mock only</span>) and [teleoperation and interventions](../policy/intervention.md#teleop). |
| `load_policy [factory=<module:callable>] [kwargs.<key>=<value> ...]` | Between episodes, load another policy into the running dataflow. [Loading another policy](../policy/run.md#load-policy) <span class="status status--mock">Mock only</span> |
| `release` | Stop following and release actuated inputs and followers after confirming support |
| `home [NAME]` | Move slowly to the configured default poses or the named pose. An actuated leader moves with its follower and returns to its normal laws after arrival. Refused while a follower follows or has reported nothing for 1 s. A follower reports four times a second, so a `home` typed in `run --plain` or sent with `roboloom session` right after `stop` can be refused: send it again |
| `estop` | Emergency stop |
| `quit` | Open the exit confirmation: Cancel, follower hold, choose options again, or supported release |

The operator screen also takes `finish [success|failure]`, which stops and saves at once, and can give operations [other keys](operator-screen.md#key-map). <span class="status status--mock">Mock only</span>

Textual shows state-specific action buttons and explains refusals. Ctrl-L opens the editable command input. Ctrl-G requests emergency stop. Ctrl-Q opens the exit dialog with Cancel selected. Ctrl-C sends ESTOP and quits with the followers holding. <span class="status status--mock">Mock only</span> See [Operator screen](operator-screen.md#exit-confirmation) for exit behavior, including `tune-gravity`.

`run --plain` retains line input; `record --plain` and `infer --plain` start episodes automatically. Non-TTY invocation follows the same path. The `--confirm` prompt requires a TTY on stdin. `tune-gravity` requires a TTY before device open. Python API Rich displays and prompts retain their existing behavior.

When readiness takes at least 1 second, plain `record` and `infer` print `waiting: <reason>` to stdout. They then show the latest changed reason at most once every 5 seconds. <span class="status status--mock">Mock only</span>

Plain mode prints session notes to stderr as `[level] note`. It waits for queued saves on exit, including after an interruption. If any queued saves fail, it prints a summary to stderr and exits with a non-zero status. Failed background saves show the retained spool path when available. <span class="status status--mock">Mock only</span>

| Plain session exit | Behavior |
| --- | --- |
| Ctrl-C | Immediately sends ESTOP, discards any open episode, and quits with follower torque on and no prompt. Prints `interrupted: followers hold (ESTOP); restart to continue` to stderr and exits with status `130`, including when queued saves fail. <span class="status status--mock">Mock only</span> |
| EOF or `quit` | Closes the session. On a TTY, asks about torque and release when the devices require confirmation. |

`stop` does not turn off torque. `FAULT` / `ESTOP` / `RELEASED` do not recover automatically. The start and shutdown procedure on hardware is in [Rakuda2: teleoperated collection](../tutorials/rakuda2/collect.md).

## Sensor selection { #sensor-selection }

`--sensors camera,audio --observe camera` selects the sensors to start and record independently from the sensors the policy observes; `--sensors "" --observe ""` selects none. The launcher provides separate sensor and observation checkboxes and remembers selections. The rules are in [Sensor selection](configuration/sensors.md#sensor-selection); selecting from Python is shown in [Session](python-api/session.md#sensor-selection).

## Commands { #commands }

| Command | Purpose |
| --- | --- |
| [`launch`](#launch) | Open the launcher (same as `roboloom [robot]`) |
| [`init`](#init) | Generate the robot configuration |
| [`skills`](#skills) | Install or check the Agent Skill for coding agents |
| [`validate`](#validate) | Validate the configuration and dataflow without opening devices |
| [`run`](#run) | Collect with the operator screen |
| [`record`](#record) | Collect episodes of a fixed length |
| [`infer`](#infer) | Run episodes with a policy |
| [`session`](#session) | Send an operation to a running `run` |
| [`serve-policy`](#serve-policy) | Serve a policy from another process |
| [`check-policy`](#check-policy) | Check a policy and its hooks on a recorded episode |
| [`check-dataset`](#check-dataset) | Check a recorded dataset |
| [`delete-episodes`](#delete-episodes) | Copy a dataset without some of its episodes |
| [`label`](#label) | Give a saved episode its evaluation verdict |
| [`results`](#results) | Count an evaluation's successes by task, policy and field |
| [`convert-handheld`](#convert-handheld) | Turn a hand-held recording into a training dataset |
| [`setup`](#setup) | Find which device is which node and write it to the configuration (PiPER, Pika) |
| [`probe`](#probe) | Inspect a bus or device read-only |
| [`calibrate-joints`](#calibrate-joints) | Save the measured counts at the URDF zero pose |
| [`measure-travel`](#measure-travel) | Save the range of motion moved by hand |
| [`identify-gravity`](#identify-gravity) | Identify the gravity model |
| [`capture-pose`](#capture-pose) | Save a follower's current pose |
| [`commission`](#commission) | Bring the EEPROM in line with the configuration |
| [`watchdog-test`](#watchdog-test) | Bench test: the Bus Watchdog |
| [`check-hold`](#check-hold) | Bench test: does a follower keep its pose once commands stop |
| [`tune-gravity`](#tune-gravity) | Tune gravity compensation interactively |
| [`gravity-check`](#gravity-check) | Measure the change in pose with and without compensation |

`calibrate-joints`, `measure-travel`, `identify-gravity`, `commission`, `watchdog-test`, `tune-gravity` and `gravity-check` are for Dynamixel robots only (`probe` reads Dynamixel, PiPER, Pika Gripper and Pika Sense); given a node that is not Dynamixel, they refuse and say why. `commission`, `watchdog-test`, `check-hold`, and `gravity-check` refuse a mock configuration.

A bus is opened by one process at a time: opening the bus a dataflow uses with `probe` or `tune-gravity` (or the other way round) stops the second one with `... is in use by another process`.

## roboloom launch { #launch }

Open the launcher, choose the operation (`run`, `record`, `infer`) and the options, then start ([Launcher](#launcher)).

```text
roboloom [robot] [--set PATH=VALUE ...] [COMMON_OPTIONS]
roboloom launch [robot] [--set PATH=VALUE ...] [COMMON_OPTIONS]
```

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `robot` | robot name or path | the only robot | Given, the robot list is skipped and the next screen opens |
| Common options | — | — | [Common options](#common-options); they become the launcher's initial values |
| `--set PATH=VALUE` | text, repeatable | — | Change one value of a node ([details](#set)) <span class="status status--mock">Mock only</span> |

What the launcher starts with: <span class="status status--mock">Mock only</span>

| Given | Initial values |
| --- | --- |
| nothing | The choices of the last launch, else the configuration's defaults |
| `--with`, `--without` | The configuration's default options with these changes, instead of the options, sensors and observations of the last launch. When the last launch was `infer` and these options leave `policy` out, the operation is `run` |
| `--experiment` | The experiment's options by the same rule, and the task, length, episodes, home, save confirmation and video codec the file gives. What it leaves out is as in the last launch. The operation is `infer` when its options enable `policy`, else `record` when it gives `seconds`. `infer` turns `policy` on by itself, so a file for it may leave the option out: with `steps`, or with `nodes` that are there only with `policy`, the launcher opens on `infer` with `policy` on, unless `--without policy` or an option that conflicts with `policy` is given. The robot list is skipped when the file names the robot. The choices are not kept for the next launch |
| `--sensors`, `--observe`, `--video-codec`, `--mock` | These choices, over the ones above |
| `--set` | The choices stay, except that a value for `observe` or `recorder.video_codec` replaces the observations or the codec of the last launch. The summary lists the values, and they apply to what is started |

```bash
uv run roboloom                                   # launcher
uv run roboloom --experiment drawer               # launcher with the experiment's values
```

## roboloom init { #init }

Generate the robot configuration (`.roboloom/<robot>/`) from a template (the shipped templates are `rakuda2` and `piper-pika`).

```text
roboloom init <robot> [--root DIR] [--template PACKAGE_OR_DIR] [--update]
```

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `robot` | str | required | Robot name; the project is named after it |
| `--root DIR` | path | `.roboloom` | Parent directory of the project |
| `--template PACKAGE_OR_DIR` | package or path | the shipped template | Make it from a template roboloom does not ship: a package holding `template/` (`my_lab.robots.arm`) or a directory ([From your own package](../contribution/index.md#own-types)) |
| `--update` | flag | off | Bring an existing project up to the installed template: add missing files, replace files still as they were copied, and leave edited and measured files alone, listing the keys and options only the template has |

```bash
uv run roboloom init rakuda2
```

## roboloom skills { #skills }

Copy the Agent Skill for coding agents into your project's `.agents/skills/` and `.claude/skills/` (`install`), check that the copies match this version (`check`; exit status 1 otherwise), or print where the packaged skill is (`path`). Opens no device ("Use with coding agents" in [Installation](../get-started/installation.md)).

```text
roboloom skills install|check|path [--agent all|agents|claude] [--root DIR] [--force]
```

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `action` | `install`, `check`, `path` | required | What to do |
| `--agent` | `all`, `agents`, `claude` | `all` | Which agents' skills directory (`agents`: `.agents/skills`, `claude`: `.claude/skills`) |
| `--root DIR` | path | `.` | The project root |
| `--force` | flag | off | Replace a copy that differs |

```bash
uv run roboloom skills install
```

## roboloom validate { #validate }

Validate the configuration and dataflow without opening devices. Prints the enabled options, the dataset name and the video codec.

| Checked | How |
| --- | --- |
| Configuration and dataflow | Loaded as at launch, with the chosen options or experiment. A node those leave out is not checked |
| The `factory` of the policy and of each hook, also of [episode hooks](configuration/hooks.md) | Imported in a process of its own, from where the policy node imports it, and must be callable. With `backend: server` the policy's `factory` is left out: it belongs to the server's environment |

A factory is not called: a wrong `kwargs` or a missing checkpoint shows when the policy node loads it. The import runs the modules' top-level code and can take several seconds (e.g. PyTorch), so do not run `validate` while a real robot is running.

```text
roboloom validate [robot] [--set PATH=VALUE ...] [COMMON_OPTIONS]
```

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `robot` | robot name or path | the only robot | The configuration to validate |
| Common options | — | — | [Common options](#common-options) (including `--experiment`) |
| `--set PATH=VALUE` | text, repeatable | — | Change one value of a node ([details](#set)) <span class="status status--mock">Mock only</span> |

```bash
uv run roboloom validate --with digit
```

## roboloom run { #run }

Start the dataflow and keep collecting with the operator screen ([run operations](#run-operations)).

```text
roboloom run [robot] [--plain] [--set PATH=VALUE ...] [COMMON_OPTIONS]
```

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `robot` | robot name or path | the only robot | The configuration to start |
| `--plain` | flag | off | Use line input and skip the launcher. `start <task>` waits for the start result, then prints `recording '<task>'` or `error: <message>` to stdout. If the recorder refuses after `start` was broadcast, the session sends `stop`. `load_policy` likewise takes no other line until the policy is loaded or refused, then prints which policy it is or `error: <message>`; Ctrl-C stays ESTOP meanwhile. See the plain session exit table above. <span class="status status--mock">Mock only</span> |
| Common options | — | — | [Common options](#common-options) |
| `--set PATH=VALUE` | text, repeatable | — | Change one value of a node ([details](#set)) <span class="status status--mock">Mock only</span> |

```bash
uv run roboloom run --with gravity                # start without the launcher
uv run roboloom run --mock                        # mock devices
```

## roboloom record { #record }

Collect episodes of a fixed length, then exit. Select Start for each episode once ready ([Operator screen](operator-screen.md#operations)).

<span class="status status--mock">Mock only</span> With [background saving](../data/recording.md#background-saving), `--plain` waits for queued saves after the last episode and prints the saved results. The operator screen logs results as they arrive and waits for the queue on confirmed exit.

```text
roboloom record [robot] --task TEXT --seconds N [--episodes N] [--home [NAME]] [--confirm] [--plain] [--set PATH=VALUE ...] [COMMON_OPTIONS]
```

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `robot` | robot name or path | the only robot | The configuration to start |
| `--task TEXT` | str | required (or `task:` in the experiment file) | Task text stored with every frame |
| `--seconds N` | float | required (or `seconds:` in the experiment file) | Length of an episode, in seconds |
| `--episodes N` | int | 1 | Number of episodes |
| `--home [NAME]` | flag or pose name | off | Move to the controllers' default poses or the named pose before every episode. In the operator screen, confirm or skip the first move in [Move home](operator-screen.md#move-home). Plain mode with a TTY on stdin waits for readiness, then prints the pose and the estimate (worst joint, distance, and ETA) when available. Press Enter to move or type `skip` to begin in place. Later moves are automatic <span class="status status--mock">Mock only</span> |
| `--confirm` | flag | off | Ask whether to save or discard after each episode. In plain mode, stdin must be a TTY. Answer `save`, `save success`, `save failure`, or `discard` (`s` and `d` also work); [fields](../policy/evaluation.md#fields) may follow, as in `save failure cause=slip`. The prompt prints the values of the experiment's `field_choices`. Discard repeats the episode number. EOF discards the episode and closes the session. Ctrl-C sends ESTOP before discarding and quits with the followers holding. <span class="status status--mock">Mock only</span> |
| `--plain` | flag | off | Start episodes automatically without the operator screen |
| Common options | — | — | [Common options](#common-options) |
| `--set PATH=VALUE` | text, repeatable | — | Change one value of a node ([details](#set)) <span class="status status--mock">Mock only</span> |

When the experiment file gives `steps:`, pass `--seconds` (steps count a policy's actions and do not apply to `record`).

```bash
uv run roboloom record --task "pick up the cup" --seconds 30 --home
```

## roboloom infer { #infer }

Run episodes with a policy. Enables the option `policy` automatically. Saving requires a task from `--task` or the experiment file ([Running a policy](../policy/run.md)).

```text
roboloom infer [robot] (--seconds N | --steps N) [--episodes N] [--home [NAME]] [--confirm] [--policy MODULE:CALLABLE] [--policy-kwargs JSON] [--task TEXT] [--plain] [--set PATH=VALUE ...] [COMMON_OPTIONS]
```

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `robot` | robot name or path | the only robot | The configuration to start |
| `--seconds N` | float | this or `--steps` is required (or the experiment file) | Length of an episode, in seconds |
| `--steps N` | int | — | End each episode after the policy executes this many actions in that episode (at least 1, mutually exclusive with `--seconds`). <span class="status status--mock">Mock only</span> |
| `--episodes N` | int | 1 | Number of episodes |
| `--home [NAME]` | flag or pose name | off | Move to the policy's default poses or the named pose before every episode ([policy home](../policy/run.md#home)). On a TTY the first move uses the same confirmation as [`record --home`](#record) <span class="status status--mock">Mock only</span> |
| `--policy MODULE:CALLABLE` | str | the YAML's `factory` | The callable returning the policy |
| `--policy-kwargs JSON` | JSON object | the YAML's `kwargs` | Replaces the factory arguments. Use `{}` to pass no arguments. <span class="status status--mock">Mock only</span> |
| `--task TEXT` | str | — | Task given to the policy; with it, runs are saved. Without it the run starts with `episodes are not saved: give --task (or task: in the experiment) to keep them` <span class="status status--mock">Mock only</span> |
| `--confirm` | flag | off | Same prompt as [`record --confirm`](#record). Requires a task from `--task` or the experiment file. <span class="status status--mock">Mock only</span> |
| `--plain` | flag | off | Start episodes automatically without the operator screen. The launch line shows the factory or server address and any overridden kwargs. <span class="status status--mock">Mock only</span> |
| Common options | — | — | [Common options](#common-options) |
| `--set PATH=VALUE` | text, repeatable | — | Change one value of a node ([details](#set)) <span class="status status--mock">Mock only</span> |

| Episode failure | Behavior |
| --- | --- |
| The policy stops on its own or refuses a start after the recorder has accepted it | The episode fails and is discarded. The operator screen shows the reason and keeps the episode number for retry. `--plain` exits with the error. <span class="status status--mock">Mock only</span> |

```bash
uv run roboloom infer --seconds 20 --policy my_lab.policies:load
uv run roboloom infer --experiment drawer         # configs/roboloom/drawer.yaml
```

## roboloom session { #session }

Send one operation to a running `run`.

```text
roboloom session [robot] <operation> [argument]
roboloom session [robot] home [NAME]
roboloom session [robot] load_policy [factory=<module:callable>] [kwargs.<key>=<value> ...]
```

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `robot` | robot name or path | the only robot | The configuration of the running `run` (whatever its options) |
| `operation` | one of below | required | `start`, `stop`, `save`, `discard`, `home`, `estop`, `release`, `quit`; with a policy controller also `load_policy`; with `teleop:` in the policy also `teleop`, `policy`, `stop_teleop` ([teleoperation and interventions](../policy/intervention.md#teleop)). When every controller follows operator input, `teleop` and `stop_teleop` are available for [teleop outside an episode](../controllers/index.md#teleop) without recording. <span class="status status--mock">Mock only</span> |
| `argument` | str | — | Task for `start`, verdict (`success` or `failure`) for `save`, with [fields](../policy/evaluation.md#fields) in the same quotes (`'failure cause=slip'`), pose name for `home`. Omit `NAME` to use each controller's configured default |
| `KEY=VALUE` | text, repeatable | — | Only for `load_policy`: `kwargs.<key>=<value>` changes one of the loaded policy's kwargs, `factory=<module:callable>` names another policy. The operator screen and the plain output say when it is loaded or why not ([values and rules](../policy/run.md#load-policy)) <span class="status status--mock">Mock only</span> |

```bash
uv run roboloom session home
uv run roboloom session home ready
uv run roboloom session save success
uv run roboloom session load_policy kwargs.checkpoint=$PWD/outputs/act/last
```

## roboloom serve-policy { #serve-policy }

<span class="status status--mock">Mock only</span>

Serve a policy from this environment to a policy node with `backend: server` ([another process](../policy/remote.md#running-the-policy-in-another-process)). Reads no robot configuration.

```text
roboloom serve-policy (<module:callable> | --from POLICY_YAML | --experiment EXPERIMENT_YAML) [--kwargs JSON] [--address HOST:PORT] [--authkey-env NAME]
```

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `policy` | `module:callable` | — | The callable returning the policy (exactly one of this, `--from`, `--experiment`) |
| `--from POLICY_YAML` | path | — | Use the `factory`, `kwargs` and `server.address` of this policy node file (e.g. `.roboloom/<robot>/nodes/policy.yaml`) |
| `--experiment EXPERIMENT_YAML` | path | — | Use the `factory`, `kwargs` and `server.address` this experiment file (e.g. `configs/roboloom/<name>.yaml`) gives the policy |
| `--kwargs JSON` | JSON | the file's `kwargs` | Arguments of the callable (replace the file's) |
| `--address HOST:PORT` | str | the file's `server.address`, else `127.0.0.1:18765` | Where to listen |
| `--authkey-env NAME` | str | the file's `server.authkey_env`, else `ROBOLOOM_POLICY_AUTHKEY` | Environment variable holding the shared secret |

```bash
uv run roboloom serve-policy --from .roboloom/rakuda2/nodes/policy.yaml
```

## roboloom check-policy { #check-policy }

<span class="status status--mock">Mock only</span>

Give a recorded episode to a policy and its hooks through the policy controller and compare their commands with the recorded actions, open loop ([Checking a policy on a recording](../policy/evaluation.md#check-policy)). Opens no device and always uses mock values for what the configuration leaves open. Enables the option `policy` automatically. Exit code 1 when the policy or a hook ended it early.

```text
roboloom check-policy [robot] --dataset DIR --episode N [--policy MODULE:CALLABLE] [--policy-kwargs JSON] [--out DIR] [COMMON_OPTIONS]
```

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `robot` | robot name or path | the only robot | The configuration with the policy controller |
| `--dataset DIR` | path | required | The recorded dataset |
| `--episode N` | int | required | The episode's index in the dataset |
| `--policy MODULE:CALLABLE` | str | the YAML's `factory` | Function that returns the policy |
| `--policy-kwargs JSON` | JSON object | the YAML's `kwargs` | Replaces all of the factory's arguments, as in [`infer`](#infer) |
| `--out DIR` | path | — | Write `rows.parquet` here (replacing an older one). Without it only the summary is printed |
| Common options | — | — | [Common options](#common-options) (`--experiment` gives the robot, the options and the policy; `--mock` changes nothing) |

| Column of `rows.parquet` | Type | Value (one row per action) |
| --- | --- | --- |
| `row` | int | The recorded row that was observed |
| `t_s` | float | Seconds since the start of the episode |
| `chunk` | int | Counts the inferences: the chunk the action is from |
| `infer_ms` | float | How long the inference took; null when the action came from the queue |
| `policy` | list of float | What the policy returned (NaN where it did, on `hold` joints) |
| `filtered` | list of float | After `hold` and the hooks |
| `command` | list of float | The command at the end of the action's period, after interpolation and `max_speed` |
| `recorded` | list of float | The dataset's `action` in this row |
| `changed` | bool | A hook changed the action |
| `intervention` | bool | The dataset's `action.intervention`; null when it does not record it |

The vectors have the order of the dataset's `action`; the file's metadata has the `names` and `units` as JSON. When the observation is stale or not there yet, no action is taken and there is no row; the summary says for how long.

```bash
uv run roboloom check-policy --experiment cup --dataset .roboloom/rakuda2/datasets/rakuda2 --episode 3
uv run roboloom check-policy rakuda2 --dataset /data/cup --episode 0 --policy my_policy:load --out outputs/check
```

## roboloom check-dataset { #check-dataset }

Check a recorded dataset by reading it only: episode counts against the files, video length against the rows, the share of rows whose `valid` is 0, the count of verdicts and of [runs that ended early](../data/recording.md#aborted-runs). Exit code 1 when something is wrong ([Checking the data](../data/check-and-train.md)).

<span class="status status--mock">Mock only</span> The `episode spool:` note reports ready and unfinished [spool episodes](../data/recording.md#background-saving).

```text
roboloom check-dataset [robot | DATASET_DIR] [--recover] [COMMON_OPTIONS]
```

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `robot` | robot name or path, or a dataset directory | the only robot's dataset | The dataset to check; select a dataset whose name an option changes with `--with` |
| `--recover` | flag | off | Roll back an interrupted dataset write before checking ([Saved episodes](../data/recording.md#saved-episodes)) |
| Common options | — | — | [Common options](#common-options) (`--with`, `--without` and `--experiment` decide the dataset name) |

```bash
uv run roboloom check-dataset --with digit
```

## roboloom delete-episodes { #delete-episodes }

<span class="status status--mock">Mock only</span> Copy a dataset without some of its episodes, keeping the verdicts, notes, fields and policy records of the others under their new numbers ([Deleting episodes](../data/check-and-train.md#delete-episodes)). The dataset it reads is not changed. The new one is checked as `check-dataset` does; nothing is left behind when that fails.

```text
roboloom delete-episodes [robot | DATASET_DIR] <episode> [<episode> ...] --output DIR [--reason TEXT] [COMMON_OPTIONS]
```

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `robot` | robot name or path, or a dataset directory | the only robot's dataset | The dataset to read; select a dataset whose name an option changes with `--with` |
| `episode` | int | required | The indices of the episodes to leave out |
| `--output DIR` | path | required | The new dataset's directory; refused when it exists |
| `--reason TEXT` | str | — | Kept in the new dataset's `meta/roboloom.json` |
| Common options | — | — | [Common options](#common-options) (`--with`, `--without` and `--experiment` decide the dataset name) |

It refuses a dataset with an episode still being recorded or saved, a dataset with other `problems` than a wrong video length of an episode to leave out, and leaving out every episode. When the recorder was killed before it wrote the newest episode's record, the command refuses too and names the file that still holds the verdict, note and fields; give them to the episode with [`label`](#label) before you record into the dataset again. LeRobot cannot write every mixture of one-row and longer episodes when more than ten are kept; the command then names the one-row episodes to delete too.

```bash
uv run roboloom delete-episodes --with digit 2 5 --output datasets/clean --reason "dropped the cup"
```

## roboloom label { #label }

Give a saved episode its evaluation verdict, a note or [fields](../policy/evaluation.md#fields), or change them. What is left out stays as it is. Appends to the dataset's `meta/roboloom_episodes.jsonl` and prints the count of verdicts ([Episode records](../data/recording.md#episode-records)).

```text
roboloom label [robot | DATASET_DIR] <episode | last> [success|failure] [--note TEXT] [--field NAME=VALUE ...] [COMMON_OPTIONS]
```

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `robot` | robot name or path, or a dataset directory | the only robot's dataset | The dataset; select a dataset whose name an option changes with `--with` |
| `episode` | int or `last` | required | The episode's index in the dataset. `last`: the newest saved episode, whose task and time of saving are printed. An episode that is being recorded, or that is stopped and not yet saved or discarded, is not counted. Refused while an episode accepted by `save` is not written yet <span class="status status--mock">Mock only</span> |
| `verdict` | `success`, `failure` | — | The verdict; required without `--note` and `--field` |
| `--note TEXT` | str | — | Free text kept with the verdict |
| `--field NAME=VALUE` | str | — | A named value kept with the episode; may be repeated. `NAME=` removes the field <span class="status status--mock">Mock only</span> |
| Common options | — | — | [Common options](#common-options) (`--with`, `--without` and `--experiment` decide the dataset name) |

```bash
uv run roboloom label --with policy 3 failure     # episode 3 of the evaluation dataset
uv run roboloom label --with policy last failure  # the newest one
uv run roboloom label --with policy 3 --field object=cup --field cause=slip
```

## roboloom results { #results }

<span class="status status--mock">Mock only</span> Show how the runs of an evaluation went: every episode and every [run that ended early](../data/recording.md#aborted-runs), then the successes by task, policy and [field](../policy/evaluation.md#fields). Reads the dataset's metadata only. The output is explained in [Counting the results](../policy/evaluation.md#results).

```text
roboloom results [robot | DATASET_DIR] [--by NAME ...] [--csv PATH] [COMMON_OPTIONS]
```

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `robot` | robot name or path, or a dataset directory | the only robot's dataset | The dataset; select a dataset whose name an option changes with `--with` |
| `--by NAME ...` | `task`, `policy` or the name of a field | the task, the policy and every field | What to count by. `fields.NAME` is always a field, also one called `task` or `policy`. A field that no run has is an error |
| `--csv PATH` | path | — | Also write one line per run to this file, replacing it |
| Common options | — | — | [Common options](#common-options) (`--with`, `--without` and `--experiment` decide the dataset name) |

| CSV column | Content |
| --- | --- |
| `episode` | The episode's index; empty for an aborted run |
| `result` | `success`, `failure`, `unlabelled` or `aborted` |
| `ended` | What ended an aborted run (`estop`, `fault`, ...) |
| `saved` | When the episode was saved, or the run aborted |
| `task`, `frames` | The task and the number of rows |
| `policy`, `policy_kwargs` | The factory and its arguments as JSON; for a policy server, `server <address>` and what its policy describes. `unknown` when not recorded, empty without a policy |
| `note` | The note; the reason of an aborted run |
| `fields.<name>` | One column per field |

```bash
uv run roboloom results --with policy --by policy --csv results.csv
```

## roboloom convert-handheld { #convert-handheld }

<span class="status status--dev">In development</span>

Turn a hand-held recording (a configuration without followers) into a training dataset whose actions are relative poses ([Hand-held collection](../tutorials/pika-handheld.md)).

```text
roboloom convert-handheld [robot] [--action delta|relative-chunk] [--horizon N] [--hands A,B] [--max-gap N] [--output DIR] [--repo-id ID]
```

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `robot` | robot name or path | the only robot | The configuration that recorded (its dataset is read) |
| `--action` | `delta`, `relative-chunk` | `delta` | `delta`: one step `inv(P[t]) P[t+1]`; `relative-chunk`: `inv(P[t]) P[t+k]`, k=1..horizon, in one row (train with chunk_size 1) |
| `--horizon N` | int | 16 | Steps of `relative-chunk` |
| `--hands A,B` | list of names | every pose | The pose inputs to convert |
| `--max-gap N` | int | 3 | Untracked rows filled per gap |
| `--output DIR` | path | `<output>-<action>` of the recording | Where to write |
| `--repo-id ID` | str | `<repo_id>-<action>` | Repo id of the result |

```bash
uv run roboloom convert-handheld --action relative-chunk --horizon 16
```

## roboloom setup { #setup }

<span class="status status--dev">In development</span> Find which CAN interface, serial port and tracker is which PiPER, Pika Gripper and Pika Sense in the configuration, and write them to the node files. Devices are only read: nothing is enabled, moved, or zeroed. The steps are in [PiPER + Pika: robot setup](../tutorials/piper-pika/setup.md).

```text
roboloom setup [robot] [--step check,can,arms,senses,trackers,grippers,validate]
```

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `robot` | str | the only one in `.roboloom/` | Robot configuration |
| `--step A,B` | list of steps | all (in this order) | Steps to run |

- Arms are found by turning the named arm's joint1 by hand, Senses by opening and closing them, trackers by moving the Sense, and Grippers by unplugging and replugging their USB. A device is assigned only when exactly one thing changed.
- Values already set are shown first; Enter keeps them and `r` finds the device again.
- When a CAN interface is not up, the `sudo ip link ...` commands to run are shown (not run).
- It stops if any PiPER has its motors enabled (disabling makes the arm drop, so setup does not disable it).

```bash
uv run roboloom setup piper-pika
uv run roboloom setup piper-pika --step grippers
```

## roboloom probe { #probe }

Inspect a Dynamixel bus read-only: IDs, models, registers, and read times (a rough rate limit). Given a CAN interface such as `can0` (a name without `/`), read the PiPER ([in development](../robots/piper/index.md)) there: firmware, joint angles, state, enabling, temperatures and faults (enables and moves nothing). With `--device pika`, read the Pika Gripper ([in development](../robots/pika/index.md)) on a serial port: version, angle, status bits, temperatures and feedback rates. With `--device pika_sense`, read a Pika Sense's ([in development](../controllers/pose-ik.md)) serial link: version, jaw angle, `Command` and feedback rates.

```text
roboloom probe <port> [--device dynamixel|pika|pika_sense] [--ids 1,2,3] [--baudrate N]
```

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `port` | str | required | Serial port (Dynamixel, Pika) or CAN interface (PiPER) |
| `--device` | `dynamixel`, `pika`, `pika_sense` | `dynamixel` | What is on a serial port (a CAN interface is a PiPER) |
| `--ids 1,2,3` | list of integers | the IDs a broadcast ping finds | Dynamixel IDs to read |
| `--baudrate N` | int | 1000000 | Baud rate |

```bash
uv run roboloom probe /dev/ttyUSB0
```

## roboloom calibrate-joints { #calibrate-joints }

Save measured counts at the URDF zero pose to the calibration. It does not write to the bus, but it saves local YAML. The arm torque must be off.

```text
roboloom calibrate-joints <calibration> [--joints A,B]
```

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `calibration` | path | required | The calibration YAML |
| `--joints A,B` | list of names | every joint | Joints to record |

```bash
uv run roboloom calibrate-joints .roboloom/rakuda2/calibration/leader_right.yaml
```

## roboloom measure-travel { #measure-travel }

Save the range of motion moved by hand. It does not write to the bus, but it saves local YAML. The arm torque must be off.

```text
roboloom measure-travel <calibration> --out PATH
```

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `calibration` | path | required | The calibration YAML |
| `--out PATH` | path | required | Where to save the travel |

```bash
uv run roboloom measure-travel .roboloom/rakuda2/calibration/leader_right.yaml --out .roboloom/rakuda2/calibration/travel_right.yaml
```

## roboloom identify-gravity { #identify-gravity }

Measure holding current and identify the gravity model (leader gravity compensation, the follower `model_residual` estimator). `--collect` energizes the motors, so it asks the operator first.

```text
roboloom identify-gravity <calibration> --out PATH [--collect] [--data NPZ] [--delta N] [--max-rms-mA X]
```

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `calibration` | path | required | The calibration YAML |
| `--out PATH` | path | required | Where to save the gravity model |
| `--collect` | flag | off | Collect new poses first (energizes the arm) |
| `--data NPZ` | path | next to `--out` | npz of holding currents |
| `--delta N` | int | 30 | Approach offset, in counts |
| `--max-rms-mA X` | float | 15.0 | Largest RMS residual of the fit, in mA; above it the model is not saved |

```bash
uv run roboloom identify-gravity .roboloom/rakuda2/calibration/leader_right.yaml --out .roboloom/rakuda2/calibration/gravity_right.yaml --collect
```

## roboloom capture-pose { #capture-pose }

Save a follower's current pose as `poses/<follower>/<name>.yaml` (moves nothing), for `home`.

```text
roboloom capture-pose [robot] [follower] <name> [--force] [COMMON_OPTIONS]
```

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `robot` | robot name or path | the only robot | The configuration |
| `follower` | str | the only follower | The follower to read (may be omitted when there is one) |
| `name` | str | required | The pose name |
| `--force` | flag | off | Replace an existing pose |
| Common options | — | — | [Common options](#common-options) |

```bash
uv run roboloom capture-pose ready
```

## roboloom commission { #commission }

Read a node's EEPROM (Operating Mode, Current Limit), compare it with the configuration, write after a diff and operator confirmation, then read it back.

```text
roboloom commission [robot] <node> [COMMON_OPTIONS]
```

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `robot` | robot name or path | the only robot | The configuration |
| `node` | str | required | The Dynamixel node |
| Common options | — | — | [Common options](#common-options) (options change the expected values) |

```bash
uv run roboloom commission leader --with gravity
```

## roboloom watchdog-test { #watchdog-test }

Bench test: check that the Bus Watchdog stops a current-mode motor (energizes it). The node needs `bus_watchdog_ms`.

```text
roboloom watchdog-test [robot] <node> <joint> [--current-mA X] [COMMON_OPTIONS]
```

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `robot` | robot name or path | the only robot | The configuration |
| `node` | str | required | The Dynamixel node |
| `joint` | str | required | The joint to push |
| `--current-mA X` | float | 30.0 | Current to push with, in mA |
| Common options | — | — | [Common options](#common-options) |

```bash
uv run roboloom watchdog-test leader r_arm_sh_pitch1 --with gravity
```

## roboloom check-hold { #check-hold }

Bench test: measure whether a follower keeps its pose once commands stop, and after confirmation write `unattended:` to its YAML (energizes it). Only for models that declare `unattended` unknown ([Behaviour without torque and when left alone](configuration/followers.md#torque-off-and-unattended)).

```text
roboloom check-hold [robot] <follower> --tolerance X [--seconds N] [COMMON_OPTIONS]
```

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `robot` | robot name or path | the only robot | The configuration |
| `follower` | str | required | The follower to test |
| `--tolerance X` | float | required | Largest change still counted as holding, in the follower's unit |
| `--seconds N` | float | 10.0 | How long to watch after the commands stop, in seconds |
| Common options | — | — | [Common options](#common-options) |

```bash
uv run roboloom check-hold left --tolerance 0.02                 # PiPER's left
```

## roboloom tune-gravity { #tune-gravity }

Tune the leader's gravity compensation gain and hold joint by joint (energizes the arm). Requires a TTY before opening any device. Stop the dataflow that opens the same bus first. For the keys, see [Gravity tuning](operator-screen.md#gravity-tuning).

```text
roboloom tune-gravity [robot] <node> <group> [COMMON_OPTIONS]
```

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `robot` | robot name or path | the only robot | The configuration |
| `node` | str | required | The Dynamixel leader node |
| `group` | str | required | The `gravity_comp` group (e.g. `right_arm`) |
| Common options | — | — | [Common options](#common-options) (`--with gravity` selects the gravity-compensated configuration) |

```bash
uv run roboloom tune-gravity leader right_arm --with gravity
```

## roboloom gravity-check { #gravity-check }

At the same pose, release the arm once per multiple of the configured gains and measure the change in pose with and without compensation (energizes the arm).

```text
roboloom gravity-check [robot] <node> <group> [--poses N] [--scales 1,0] [COMMON_OPTIONS]
```

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `robot` | robot name or path | the only robot | The configuration |
| `node` | str | required | The Dynamixel leader node |
| `group` | str | required | The control group (e.g. `right_arm`) |
| `--poses N` | int | 3 | Number of poses to try |
| `--scales 1,0` | list of numbers | `1,0` | Multiples of the configured gains to try at each pose (e.g. `1,0,2,-2`) |
| Common options | — | — | [Common options](#common-options) (`--with gravity`) |

```bash
uv run roboloom gravity-check leader right_arm --with gravity
```
