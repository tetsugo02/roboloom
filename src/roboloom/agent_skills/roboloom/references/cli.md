# CLI

Prefix with `uv run` and run from the project root. `roboloom --version` prints the version; `roboloom <command> --help` lists the
arguments. `[robot]` is optional when `.roboloom/` holds one robot; a robot name or YAML
path also works. For commands with other positional words the first word is the robot only
when it names one (`roboloom commission follower` = `roboloom commission rakuda2 follower`).

Flags of commands that open devices:

| Flag | Meaning |
| --- | --- |
| `--with a,b` | enable options (plus what they `requires`; disables `conflicts`) |
| `--without a,b` | disable options (also `default: true` ones, and options requiring them) |
| `--mock` | mock devices instead of hardware (hardware is the default) |
| `--video-codec av1\|h264` | codec of `storage: video` images (omitted: the recorder YAML; see [configuration](configuration.md#video-codec)) |

`--hardware` was removed; passing it is an error.

`validate`, `launch`, `run`, `record` and `infer` also take `--set PATH=VALUE`, repeatable
(Mock only): one value of a node without writing a file, e.g.
`--set controllers.policy.rate_hz=5
--set controllers.policy.kwargs.checkpoint=$PWD/outputs/b.ckpt` (the other kwargs stay,
unlike `--policy-kwargs`). `PATH` is `<role>.<node>.<key>[.<key>...]` or `recorder.<key>`.
`VALUE` is JSON, YAML when it starts with `[` or `{`, else text (`True`/`False` are
booleans); a list is given whole (one of mappings with a `name` or `group` merges by it).
It wins over the experiment, and the later of two wins. Refused: what an experiment file
may not change (`followers.*`, `recorder.max_age_ms`), a node the experiment gives as a
node file, `kwargs`/`factory` together with `--policy-kwargs`/`--policy` or with `backend:
server`. The dataset's `meta/roboloom_config/` keeps the values under `set`. Not for
`check-policy` and the dataset commands. For a comparison that will be repeated, write an
experiment that
[`extends`](configuration.md#experiment-files) the first one instead.

## Commands

| Command | Purpose | Opens devices |
| --- | --- | --- |
| `roboloom [robot]` / `roboloom launch [robot]` | launcher: pick robot, operation, options, mock. Always opens it: `--with`, `--without`, `--sensors`, `--observe`, `--video-codec`, `--mock` and `--experiment` (options, task, length, episodes, home, confirm, video codec) become its initial values (Mock only) | on Launch |
| `roboloom init <robot> [--root DIR] [--template PKG_OR_DIR] [--update]` | create `.roboloom/<robot>/` from the template (shipped: `rakuda2`, `piper-pika`; `--template`: a package's `template/` or a directory); `--update` brings an existing project up to the installed template without overwriting edited or measured files | no |
| `roboloom validate [robot]` | check configuration + dataflow and import (not call) the policy and hook factories; print options and dataset. Imports e.g. PyTorch: not while a real robot runs | no |
| `roboloom setup [robot] [--step check,can,arms,senses,trackers,grippers,validate]` | identify which CAN adapter / serial port / tracker is which PiPER, Pika Gripper, Pika Sense (the person turns joint1, opens a Sense, moves a Sense, unplugs a gripper) and write them into the node files; interactive | reads |
| `roboloom probe <port> [--device dynamixel\|pika\|pika_sense] [--ids 1,2] [--baudrate N]` | read-only bus inspection (a name without `/` reads a PiPER on that CAN interface) | reads |
| `roboloom commission [robot] <node>` | diff and write Dynamixel EEPROM after confirmation | writes |
| `roboloom calibrate-joints <calibration>` | save counts at the URDF zero pose | reads |
| `roboloom measure-travel <calibration> --out <path>` | save range moved by hand | reads |
| `roboloom identify-gravity <calibration> --out <path> --collect` | holding currents → gravity model | energizes |
| `roboloom tune-gravity [robot] leader <group> --with gravity` | interactive gain/hold tuning (TTY only) | energizes |
| `roboloom gravity-check [robot] leader <group> --with gravity` | pose change with/without compensation | energizes |
| `roboloom watchdog-test [robot] <node> <joint>` | bench test of the Bus Watchdog | energizes |
| `roboloom check-hold [robot] <follower> --tolerance <v> [--seconds 10]` | measure `unattended` for `unknown` models | energizes |
| `roboloom capture-pose [robot] [follower] <name> [--force]` | save current follower pose to `poses/` | reads |
| `roboloom run [robot] [--plain]` | operator screen, many episodes | yes |
| `roboloom record [robot] --task <text> --seconds <n> [--episodes 1] [--home [NAME]] [--confirm] [--plain]` | fixed-length episodes. `--home` uses the configured defaults and `--home NAME` selects a saved pose before each episode. Saves automatically by default. `--confirm` asks whether to save or discard after each episode (mock only). `--plain` waits for queued writes at the end and prints final results. The operator screen logs each result and drains the queue on exit ([background saving](recording.md#background-saving)) | yes |
| `roboloom record\|infer --experiment <name\|file>` | run as the project's `configs/roboloom/<name>.yaml` says (robot, options, node settings such as the policy, dataset, task, length; see configuration.md); words on the command line win. `validate`, `check-dataset`, `label`, `results` take `--experiment` too | yes |
| `roboloom infer [robot] --seconds <n> \| --steps <n> [--episodes 1] [--policy mod:fn] [--policy-kwargs JSON] [--task <text>] [--home [NAME]] [--confirm] [--plain]` | Policy episodes. Enables option `policy`. `--home` uses the policy's default poses or `--home NAME` selects a saved pose. A task enables saving and is required for `--confirm` (Mock only). Without one the run prints `episodes are not saved: ...` at the start and the operator screen shows `NOT SAVED` (Mock only). `--steps` counts actions within each episode. An unexpected policy stop discards the episode and reports the reason (Mock only). | yes |
| `roboloom session [robot] <start\|stop\|save\|discard\|estop\|release\|home\|quit\|teleop\|policy\|stop_teleop\|load_policy> [argument]` | send one operation to a running `run`. The argument is a task for `start`, a verdict for `save`, or a pose name for `home`. `save success` / `save failure` saves with the verdict; `save 'failure cause=slip'` also with fields (Mock only). `load_policy [factory=mod:fn] [kwargs.<key>=<value> ...]` swaps the policy between episodes ([policy.md](policy.md#running), Mock only). When every controller follows operator input, `teleop` / `stop_teleop` work outside an episode without recording (Mock only). `stop_teleop` is accepted outside an episode even when the followers already hold. A policy with `teleop:` also supports taking over and handing back to the policy. | no |
| `roboloom serve-policy --experiment <experiment file>` or `--from <policy YAML>` or `<module:callable> [--kwargs JSON] [--address host:port] [--authkey-env VAR]` | serve a policy from this environment to a policy node with `backend: server` (the file's `factory`, `kwargs`, `server.address`) | no |
| `roboloom check-policy [robot] --dataset <dir> --episode <n> [--experiment <name>] [--policy mod:fn] [--policy-kwargs JSON] [--out <dir>]` | gives a recorded episode to the policy and its hooks (open loop, no dataflow), prints the difference from the recorded action, inference times and the rows hooks changed; `--out` writes `rows.parquet` ([policy.md](policy.md#checking-on-a-recording), Mock only) | no |
| `roboloom check-dataset [robot\|dataset dir] [--with a,b] [--recover]` | checks dataset integrity (exit 1 if broken) and row validity, and reports spool episodes in notes. `--recover` rolls back an interrupted dataset write | no |
| `roboloom delete-episodes [robot\|dataset dir] <episode> [<episode> ...] --output DIR [--reason TEXT] [--with a,b]` | copy a dataset without these episodes; verdicts, notes, fields and policy records of the others go along under their new numbers, which it prints. The source is not changed; `DIR` must not exist; refused while an episode is being recorded or saved, and when a killed recorder left the newest one without its record (the message names the file with the verdict; `label` the episode before anything opens the dataset for recording, which deletes that file). When LeRobot cannot write one-row episodes together with longer ones, the message names those to delete too (Mock only) | no |
| `roboloom label [robot\|dataset dir] <episode\|last> [success\|failure] [--note TEXT] [--field NAME=VALUE ...] [--with a,b]` | set or change a saved episode's evaluation verdict, note or named values (appends to `meta/roboloom_episodes.jsonl`; what is left out stays, `NAME=` removes a field), print the counts. `<episode>` is the index in the dataset: the screens print `episode 3/10 (dataset episode 42)`, and 42 is the one to give. `last` is the newest saved episode: one that is being recorded, or stopped and not yet saved or discarded, is not counted, and it is refused while an episode accepted by `save` is not written yet (`last` and `--field` are Mock only) | no |
| `roboloom results [robot\|dataset dir] [--by task\|policy\|<field> ...] [--csv PATH] [--with a,b]` | an evaluation's results: every episode and aborted run, then successes with their run counts by task, policy and field; both rates (among the labelled, and with aborted runs counted). Reads metadata only (Mock only) | no |
| `roboloom convert-handheld [robot] --action delta\|relative-chunk [--horizon 16] [--hands a,b] [--max-gap 3] [--output P] [--repo-id R]` | hand-held recording → training dataset (in development) | no |
| `roboloom skills install\|check\|path [--agent all\|agents\|claude] [--root .] [--force]` | install / check this agent skill | no |

`calibrate-joints`, `measure-travel`, `identify-gravity`, `commission`, `watchdog-test`,
`tune-gravity`, `gravity-check` are Dynamixel-only. `commission`, `watchdog-test`,
`check-hold`, `gravity-check` refuse mock configurations.

`infer --plain` prints the selected policy factory or server address and any overridden
kwargs. `--policy-kwargs '{}'` clears configured arguments. Evaluation saves include
policy metadata (Mock only). See [recording.md](recording.md#what-a-completed-save-guarantees).

## Examples

```bash
uv run roboloom validate --with digit
uv run roboloom run --mock
uv run roboloom run --with gravity              # skips the launcher
uv run roboloom record --with digit,viewer --task "pick up the cup" --seconds 30 --episodes 3 --home
uv run roboloom infer --seconds 20 --policy my_lab.policies:load --task "pick up the cup" --with viewer
uv run roboloom session start handover          # from another terminal
```

## Interactive vs. non-interactive

- In a terminal, `run`/`record`/`infer` open the launcher first unless `--with`,
  `--without`, `--experiment` or `--plain` is given. `roboloom` and `roboloom launch`
  open it whatever they are given. The last choice is kept in
  `.roboloom/<robot>/logs/last_launch.yaml`, but not one made with `--experiment`.
- Before a hardware launch from a terminal the CLI compares Dynamixel EEPROM with the
  chosen options and writes differences after confirmation (e.g. `gravity` changes the
  leader's Operating Mode).
- `record` and `infer` start episodes automatically with `--plain` or without a TTY
  (still hardware unless `--mock`). With `--confirm`, plain mode requires a TTY on
  stdin. Reply `save`, `save success`, `save failure` or `discard` (`s` and `d`
  also work; `save failure cause=slip` adds fields). `tune-gravity` refuses non-TTY.
- With `--home [NAME]` in plain mode on a TTY, the first move shows the planned pose,
  worst joint, distance, and ETA. Press Enter to move or type `skip` to start in place.
  Later moves are automatic. With non-TTY stdin, all moves are automatic (Mock only).
- When readiness takes at least 1 second, plain `record` and `infer` print
  `waiting: <reason>` to stdout. The latest changed reason appears at most once
  every 5 seconds after that.
- Plain mode prints Session notes to stderr as `[level] note`. It drains queued saves
  on exit, including after an interruption. If any queued saves fail, it prints a
  summary to stderr and exits with a non-zero status. Failed background saves include
  the retained spool path when available (Mock only).
- `run --plain` uses line input. `start <task>` waits for the result and prints
  `recording '<task>'` or `error: <message>` to stdout. If the recorder refuses after
  `start` was broadcast, the session sends `stop` (Mock only). `load_policy ...` takes no
  other line until it ends, then prints the loaded policy or `error: <message>`; Ctrl-C
  stays ESTOP meanwhile (Mock only).
  `quit` or EOF hands shutdown to `Session.close()`.
  On a TTY, when the devices require confirmation, the session asks about torque and
  release before sending `quit`.
- Ctrl-C calls `Session.abort()` in a plain session. It sends ESTOP first, discards
  any open episode, quits with the followers holding, and drains queued saves.
  It skips the release prompt, reports the interruption on stderr, and exits with
  status 130 (Mock only).

Use `roboloom session [robot] home [NAME]` to move to the named pose. Omit `NAME`
to use the configured defaults.

## Operator screen (Textual)

Operations include `start <task>`, `stop` (no torque change), `save`, `discard`, `home [NAME]`,
`release` (support confirmation), `estop`, `quit` (Cancel / follower hold / choose options
again / supported release; Cancel selected first). Keys: Ctrl-L command input, Tab
completion, ↑↓ history, Ctrl-N/Ctrl-P panes, **Ctrl-G emergency stop**, and Ctrl-Q for
the exit dialog. Ctrl-C sends ESTOP immediately and quits with the followers holding,
even in a dialog or command input (Mock only). In `tune-gravity`, Ctrl-C opens the
Save / Discard dialog. `FAULT`, `ESTOP`, `RELEASED` latch and require a restart.

- In `record` and `infer`, `start <task>` typed in the command input gives that one
  episode its task; Start, Space and plain `start` use the launch task. In an `infer` run
  without a task the typed one reaches the policy, but nothing is saved (Mock only).
- Submitting a command returns focus to the primary action. Esc closes completion
  first, then returns focus to the primary action while keeping the draft (Mock only).
- Space activates the focused button. The primary action starts in hold or teleop and
  stops while recording.
- `y` / `n` save a stopped episode as success / failure (`save success` / `save failure`);
  in other states they are refused (Mock only).
- `finish [success|failure]` typed during an episode stops and saves it at once, without
  the review of its quality warnings. It is an operation of the screen only, not of
  `roboloom session` or `--plain`. No key has it by default (Mock only).
- With `field_choices` in the experiment file, a save on the screen (after `finish`, too)
  first opens a list per field. Cancel or Esc saves nothing and leaves the episode
  stopped (Mock only).
- `keys:` in `nodes/session.yaml` gives operations other keys, e.g. for a foot pedal
  ([configuration.md](configuration.md#operator-screen-keys)).
- `bell: true` in the same file rings the terminal's bell: once when an episode starts or
  ends or a hook says something, twice for quality warnings at its end, a refused start, a
  failed move home before the next one, or a hook's warning or takeover, three times for a
  failed save, node, controller or policy, ESTOP and FAULT.
  Off by default; not in `--plain` or `tune-gravity`. `printf '\a'` tests whether the
  terminal can be heard (Mock only).
- `t` toggles `TELEOP: OFF ⇄ ON` outside an episode, or `DRIVER: POLICY ⇄ LEADER`
  during a policy episode with `teleop:`. The button shows the current state.
- `h` opens Move home. Select an available pose with Enter, cancel with Esc, or
  press `e` for ESTOP. The first planned move after launch opens this dialog with
  the configured pose selected. Esc skips the first move; later ones are automatic
  (Mock only).
- Discard opens a confirmation from the button, `d`, or the typed command. Cancel
  is selected first. The task and row count appear when available. An active
  recording continues while the dialog is open (Mock only).
- `r` opens Release confirmation. In `tune-gravity`, `r` resumes instead.

The launcher validates with `load_config` before enabling Launch. A launch error
returns to the launcher with selections intact. For `record` and `infer` with a
configured `home:`, choose the pose for pre-episode moves in the launcher.
Switching to `infer` enables the declared `policy` option. Leaving `infer` restores
its previous selection. The summary identifies policy-driven runs (Mock only).

With `--confirm` (mock only), use Save (`s`), `Save success` (`y`), `Save failure` (`n`),
or Discard (`d`) while stopped. Discard also works while an episode
of a recording plan is running (mock only). Discard repeats the episode number,
with Home when configured.
