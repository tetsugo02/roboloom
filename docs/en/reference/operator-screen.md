# Operator screen

| Detail | Description |
| --- | --- |
| — | Interactive `run`, `record`, `infer`, and `tune-gravity` use Textual. There is a launcher that chooses the operation and launch options before starting, and an operator screen that controls the running dataflow. The operator screen does not edit configuration or switch options. Options are never switched while the dataflow runs (they change control modes). |

## Launcher { #launcher }

| Detail | Description |
| --- | --- |
| — | `roboloom` (or `roboloom launch`) always opens it, with the options it is given as [initial values](cli.md#launch). Naming the robot, as in `roboloom rakuda2`, skips the robot list. In an interactive terminal, `run`, `record`, and `infer` also open the launcher first unless `--with`, `--without`, `--experiment`, or `--plain` is given; the command's arguments become its initial values. |

### Screens { #launcher-screens }

Launcher validation, launch error recovery, and the home selector <span class="status status--mock">Mock only</span>

| Screen or field | Contents |
| --- | --- |
| Robot list | On the left the robots under `.roboloom/` with a `config.yaml` (with their dataset name and default options), on the right the highlighted robot's configuration (file, dataset name, and each option with its help, `requires`, conflicts, dataset name, and whether it is on by default). The cursor starts on the last robot |
| Operation | Choose `run`, `record`, or `infer`. For `record` and `infer`, enter task, seconds, and episodes. With `infer` and no task, a line under the field says that the episodes are not saved <span class="status status--mock">Mock only</span> |
| Home controls | Check `Move home before every episode` and select a pose or keep the default. These controls appear for `record` and `infer` when the selected configuration has `home:` |
| Ask to save or discard after every episode | For `record` and `infer`, enable per-episode save confirmation. The launcher remembers the choice <span class="status status--mock">Mock only</span> |
| Options | The configuration's `options:` as cards with their `help` text (green when on, a yellow line and the reason when a conflict would turn one off). Ticking one also enables the options in its `requires` and unticks those in `conflicts`; unticking one also unticks the options that require it. The card of a conflicting option says in its text which options it would turn off (`turning it on turns off: ...`). Switching to `infer` enables the declared `policy` option. Switching back restores its selection from before `infer` <span class="status status--mock">Mock only</span> |
| Devices | "mock devices (no hardware)" uses mock devices. "Video codec (storage: video)" chooses the video codec (`YAML / dataset`, `AV1`, `H.264`); `YAML / dataset` keeps the recorder YAML's choice (when appending, the saved videos' codec; H.264 when neither says; [Video codec](configuration/recorder.md#video-codec)) |
| Summary | The operation, `mock` or `HARDWARE` (`mock (mode: mock in config.yaml)` when the YAML declares mock without the checkbox), the enabled options, the dataset name, the video codec, and the node files that are replaced (removals as `(removed)`). With `--experiment`, also its name, and the dataset is the experiment's. With [`--set`](cli.md#set), a line for each value. A length in steps, from `infer --steps` or the experiment, is a line of its own; typing seconds replaces it <span class="status status--mock">Mock only</span>. With a policy controller or the `policy` option, the line `Policy drives the robot when an episode starts` also shows the factory or server address when known, including a `--policy` override. <span class="status status--mock">Mock only</span> Before launch, `load_config` validates the selection. Invalid configurations (e.g. `infer` observing an unknown node) show the reason and disable Launch |
| Sensors and policy observations | Separate checkboxes for the sensors to start and the policy's observations. The observation checkboxes follow the selected policy YAML when launch options change, including when switching to inference. Once observations are explicitly selected (including an empty selection), later mode or option changes preserve them ([sensor selection](cli.md#sensor-selection)) |

| Detail | Description |
| --- | --- |
| — | The second screen is split into the operation pane on the left (Operation, Devices), the options pane on the right, and the summary pane at the bottom. Below 90 columns the panes stack vertically. |

### Keys { #launcher-keys }

| Key or action | Effect |
| --- | --- |
| Enter (robot list) | Select and move on to the next screen |
| Esc (robot list) | Exit without starting anything |
| Launch (Ctrl-S) | Start. On `RoboloomError`, return to the launcher with the same selection and an error banner |
| Cancel | Exit without starting anything |
| Back (Esc) | When it came from the robot list, return to the list; otherwise Esc is the same as Cancel |
| Drag a border, or focus it and use the arrow keys | Resize the panes (as on the operator screen) |
| Double-click a border, Ctrl-R | Reset the pane sizes |

### Saved choices { #launcher-files }

| File | Contents |
| --- | --- |
| `.roboloom/logs/last_robot` | The robot chosen; where the list's cursor starts next time |
| `.roboloom/<robot>/logs/last_launch.yaml` | The operation, options, devices, sensor and observation choices, and selected `home_pose`; the next initial values. Observations keep whether they use the YAML defaults or an explicit override. Choices made with `--experiment` are not kept <span class="status status--mock">Mock only</span> |

## Layout { #layout }

State banner and action buttons <span class="status status--mock">Mock only</span>

| Area | Contents |
| --- | --- |
| Header and status banner | Three lines. The first shows robot and mode beside the red `[e] ESTOP` button. The second shows state and progress. During recording in `run`, it shows elapsed time, rows, saved episodes, and task. `NOT SAVED` marks an `infer` run without a task. The third shows the `Driver: POLICY` or `Driver: LEADER` badge when applicable, warnings, and node indicators. `start` readiness appears in Operations |
| Status tab | The node list and details, side by side at widths of 100 columns or more; below that, use Details to inspect the selected node |
| Policy row with `teleop_sync` | `teleop: syncing leader` shows signed distances for synced joints outside tolerance. `hold N s` counts down the remaining hold (`sync_hold_s`). `teleop sync timed out` appears if sync times out before pickup. [Leader sync](../policy/intervention.md#teleop-sync) <span class="status status--mock">Mock only</span> |
| Policy row with `backend: server` | `disconnected` with the server's address while the server is gone. After the node has connected again, `policy server connected again: <describe()>` until the next `start`. [Restarting the server](../policy/remote.md#restart) <span class="status status--mock">Mock only</span> |
| Leader row with `teleop_sync` | The home state shows `holding` or `releasing` as applicable. `sync rejected` includes the reason a request was refused. `trigger_rest` lists active rest overrides by leader joint. <span class="status status--mock">Mock only</span> |
| Recorder row | Shows the recorder state and `saving N queued` when saves are pending, including the active one. Details include `pending_saves` and `max_pending_saves`. [Background saving](../data/recording.md#background-saving) <span class="status status--mock">Mock only</span> |
| Details tab | The selected node's state, fields, units, and update age. Node selection changes the display; operations still target the whole dataflow |
| Logs tab | Hidden until its tab is selected. Scrolls independently; messages arriving while it is hidden are retained, and new entries preserve your position while reading older logs. Retains up to 10,000 lines; the full dora log stays in `logs/` beside the configuration |
| Operations | Stays below every tab. Large action buttons change with the state. Focus moves to the primary button when the state changes, except during command input or a dialog. Refusals immediately show the reason above the buttons and flash a button |
| Dividers | The vertical divider between the node list and details changes their widths; the horizontal divider above Operations changes the heights (also in Logs and at 80×24). Double-click a divider to reset that direction. Minimum sizes keep the panes and command input usable |

| Detail | Description |
| --- | --- |
| — | Resizing preserves the active tab, node selection, and command text. Width and height proportions last for the session and survive terminal resizing and tab changes. They are not saved to disk. |

### Colors { #colors }

| Item | Color |
| --- | --- |
| Node state (list and details) | Green when OK, yellow for warnings, red for errors |
| A node with no update for over 2 s | Red `STALE` |
| Home pose name (details) | Magenta |
| Task being recorded (details) | Cyan |
| Limits, rejections and errors (details) | Yellow or red |
| Header warning, `UNSAVED` | Yellow |
| `HOLD`, `TELEOP`, `● REC` | Success, accent, and error colors, respectively |
| `STOPPED`, `HOMING` | Warning color |
| Home details (`holding`, `releasing`) | Warning color <span class="status status--mock">Mock only</span> |
| `ESTOP`, `FOLLOWER LATCHED` | White on red for `ESTOP`, error color for `FAULT` and `RELEASED`. The banner shows the condition that requires a restart <span class="status status--mock">Mock only</span> |
| Unavailable operations | Dimmed |
| Log lines | Keep the color of each report (recording, emergency stop and so on) |

## Keys { #keys }

| Key | Action |
| --- | --- |
| ↑ / ↓ | Select an item; browse history in the command input |
| Enter | Run the selected operation or submit a command |
| Tab / Shift-Tab | Cycle command-name completions in the input; change focus elsewhere |
| Ctrl-N / Ctrl-P | Move between panes; they also focus the dividers |
| Ctrl-L | Focus the command input |
| Esc | Cancel completion or a confirmation; release an active drag |
| Ctrl-G | Request emergency stop without confirmation (also in confirmations and while dragging) |
| Ctrl-C | Send ESTOP immediately and quit with the followers holding. Works in dialogs and command input. In `tune-gravity`, this opens the Save / Discard dialog. <span class="status status--mock">Mock only</span> |
| Ctrl-Q | Open the exit confirmation |
| Ctrl-O | Open Logs at the latest entry |
| Arrow keys (divider focused) | Resize along the divider's direction |
| Ctrl-R / Home (divider focused) | Reset that divider |

| Detail | Description |
| --- | --- |
| — | Outside input and confirmations, these character keys request operations. They are suppressed while typing and inside dialogs. The Move home dialog and the one for a [field](#field-choices) also accept `e` for ESTOP. All but Space and `e` can be [changed](#key-map). |

| Key | Operation |
| --- | --- |
| Space | Activate the focused action button. The primary action starts from `HOLD` or `TELEOP` and stops during `● REC` |
| `e` | ESTOP |
| `q` | Quit |
| `h` | Open [Move home](#move-home) when available |
| `s` | Save |
| `y` / `n` | Save the stopped episode as `success` / `failure`. In other states they are refused <span class="status status--mock">Mock only</span> |
| `d` | Open Discard confirmation <span class="status status--mock">Mock only</span> |
| `r` | Release with confirmation. In `tune-gravity`, resume |
| `t` | Toggle `TELEOP: OFF ⇄ ON` outside an episode or `DRIVER: POLICY ⇄ LEADER` during a policy episode with `teleop:`. The label shows the current state. [Teleop outside an episode](../controllers/index.md#teleop), [policy interventions](../policy/intervention.md#teleop) <span class="status status--mock">Mock only</span> |
| `p` | Hand the robot back to the policy during a policy episode with `teleop:` |

| Alias | Same as |
| --- | --- |
| F2 | Focus the command input |
| F6 / Shift-F6 | Pane movement |
| F12 | Emergency stop |
| Ctrl-End | Latest log entry |

| Detail | Description |
| --- | --- |
| — | The footer displays the primary Ctrl combinations. |

### Key map { #key-map }

<span class="status status--mock">Mock only</span>

`keys` of [`nodes/session.yaml`](configuration/recorder.md#session) gives operations other keys. A foot pedal that the computer sees as a keyboard then works as it is. A button shows the first key of its operation; the keys of `finish_*`, which have no button, are in the line above the buttons during an episode.

```yaml
# nodes/session.yaml
type: terminal
keys:
  primary: f13            # one pedal: start and stop
  success: [y, f14]       # another: save as a success; `y` still does it
  finish_failure: f15     # a third: stop and save as a failure at once
```

| Operation | Default | Applies in | Request |
| --- | --- | --- | --- |
| `primary` | — (Space always does it) | `HOLD`, `TELEOP`, complete, `● REC` | Start, or Stop during `● REC` |
| `success`, `failure` | `y`, `n` | `STOPPED` | `save success`, `save failure` |
| `finish_success`, `finish_failure` | — | `● REC` | `finish success`, `finish failure`: one press ends the episode and saves it ([Operations](#operations)) |
| `save` | `s` | `STOPPED` | Save |
| `discard`, `home`, `teleop`, `policy`, `release`, `quit` | `d`, `h`, `t`, `p`, `r`, `q` | every state | As in the table above, with the same confirmations |

| Item | Rule |
| --- | --- |
| Value | A key or a list of keys. It replaces the operation's default keys; `[]` leaves it without a key |
| Key names | One character (`y`, `"="`), `f1`, `f3`-`f5`, `f7`-`f11`, `f13`-`f24`, `pageup`, `pagedown` |
| Fixed keys | `e`, Ctrl-G and F12 (ESTOP), Space, Enter, Esc, Tab, the arrow keys, Home, End, F2, F6 and every Ctrl or Shift combination cannot be given to an operation |
| One key for two operations | Allowed when they never apply in the same state, e.g. `primary: f13` with `success: [y, f13]`. Otherwise the configuration is refused. With these two on one key, a double tap saves the episode as a success before anyone has judged it, and so does a Stop pressed just as the time or the steps of a run with `--confirm` end. Give such runs separate keys, as above |
| Where they work | A character key works like the default ones. The other keys also work while the command input has the focus. No mapped key works in a dialog or in `tune-gravity` |
| `run` | Start opens the task input, so the task is still typed |
| A key held down | It repeats, as Space does, and each repetition is a press. Tap a pedal that has several operations, or turn its repetition off |
| Terminal | F13 to F24 have to be passed on by the desktop and the terminal. Shift-F1 to Shift-F12 count as F13 to F24 as well in most terminals (not Shift-F3 and Shift-F6), which is a way to try a key map without a pedal. If a pedal does nothing, set it to a letter or to PageUp / PageDown |

### Command input { #command-input }

| Detail | Description |
| --- | --- |
| — | Supports cursor movement, Delete, Backspace, and Japanese text. |
| — | History lasts only for this session. Confirmation answers are excluded from history. |
| — | Completion never executes an operation: Enter first accepts the visible candidate, and a second Enter submits it. |
| — | Submitting a command returns focus to the current primary action. Esc closes a visible completion list first. Press Esc with no list open to return focus to the action area and keep the draft. State changes leave focus in the input while you type. <span class="status status--mock">Mock only</span> |
| — | Multiline paste becomes one space-separated line and is not submitted automatically. |

## Bell { #bell }

<span class="status status--mock">Mock only</span>

With `bell: true` in [`nodes/session.yaml`](configuration/recorder.md#session), the terminal's bell tells what happens while you look at the robot instead of the screen. It is off by default.

| Bells | When |
| --- | --- |
| 1 | An episode started, or ended: its time or steps are over, or it was stopped, also by a hook. A hook says something (`notify`), or asks in vain because of `ESTOP`, a newer command of yours or a leader that drives already |
| 2 | An episode ended with quality warnings, a start was refused, or the robot did not get ready for the next episode (e.g. the move home failed). A [hook](../policy/hooks.md#requests) warns, hands over to the leader, or is refused for any other reason |
| 3 | A save failed, also in the background; a node, a controller or the policy failed or stopped by itself during an episode; `ESTOP` or `FAULT`; a hook reports an error |

| Item | Behavior |
| --- | --- |
| Several at once | One after the other with a pause between them, a failure first. The same signal again within 1 s is not repeated |
| No bell | Discard, other refused operations of yours, `--plain`, and `tune-gravity`. A start, stop or save sent from another terminal ([`roboloom session`](cli.md#session)) rings only when the save fails |
| Terminal | The terminal you sit at rings, also over SSH. Its settings can mute the bell or show it instead, and so can tmux (`bell-action`, `visual-bell`). Try it with `printf '\a'` in the same terminal |

## Operations { #operations }

| Detail | Description |
| --- | --- |
| — | Use the action buttons or command input. See [run operations](cli.md#run-operations). |

| Operation | On the screen |
| --- | --- |
| `start <task>` | Start in `run` opens the task input. In teleop it starts from the current pose. In `record` and `infer`, Start uses the task given at launch, and a task typed after `start` in the command input is that of this one episode; the next one, also after a Discard, has the launch task again. In an `infer` run without a task, a typed one goes to the policy only: the log says that nothing is saved <span class="status status--mock">Mock only</span> |
| `stop` | Stop following and recording. For an episode awaiting a decision, quality warnings appear in the state banner and above Save and Discard as `Quality: ...`. Each warning is also logged at stop <span class="status status--mock">Mock only</span> |
| `finish [success\|failure]` | During an episode: stop, then save with the verdict, without the choice in between. Quality warnings are not shown before the save; they are in the log and, as those of the last episode, in the state banner. When the save fails, the episode stays stopped for another Save or a Discard. An experiment with `field_choices` [asks](#field-choices) after the stop, before the save. Refused outside an episode and in a run that saves nothing. A mistyped verdict or field is refused too, and the episode goes on. For keys, see [Key map](#key-map) <span class="status status--mock">Mock only</span> |
| `save` | While stopped, choose Save, `Save success` (`y`), or `Save failure` (`n`). The verdict buttons send `save success` or `save failure` ([Episode records](../data/recording.md#episode-records)). The command input also takes [fields](../policy/evaluation.md#fields): `save failure cause=slip` <span class="status status--mock">Mock only</span> |
| `discard` | The button, `d`, and the typed command open a confirmation with the task and row count when available. Cancel is selected first. Choose **Discard the episode** to discard its data. An active recording continues while the dialog is open <span class="status status--mock">Mock only</span> |
| `home [NAME]` | Use [Move home](#move-home) or enter a command. Omit `NAME` for the configured defaults. Toggle teleop off before moving home. Readiness is checked after arrival |
| `load_policy [factory=<module:callable>] [kwargs.<key>=<value> ...]` | Command input only, with a policy controller. The policy row shows `loading`, and Start and Teleop are disabled until it ends. The log then names the loaded policy. If it is refused, the present policy stays and its row shows `policy not loaded: <reason>` until the next `start`. [Loading another policy](../policy/run.md#load-policy) <span class="status status--mock">Mock only</span> |
| `release` | Names, from the devices' traits ([Behaviour without torque and when left alone](configuration/followers.md#torque-off-and-unattended)), what to support and what to empty, and asks you to confirm |
| `estop` | Emergency stop. Reports send failure, sent but unconfirmed, and fresh follower ESTOP confirmation separately; it cannot guarantee delivery through a disconnected bus or dataflow |
| `quit` | Open the exit confirmation |

| Save log line | Meaning |
| --- | --- |
| `queued for save (N pending)` | The recorder accepted `save` <span class="status status--mock">Mock only</span> |
| `saved dataset episode N 'task' (F frames)` | The background write completed. `N` is the episode's index in the dataset. Quality metrics can follow on the same line <span class="status status--mock">Mock only</span> |
| `episode #<n> 'task' was not saved (<cause>); kept in <path>, retried the next time the dataset is opened for recording` | A background write failed. External saves show `episode 'task'` and startup retries show `an episode left from an earlier run ('task')`. The notification includes the retry instruction when the report has a spool path <span class="status status--mock">Mock only</span> |
| `the episode was not saved (<cause>); dropped` | A synchronous write failed and the recorder dropped the episode <span class="status status--mock">Mock only</span> |

### Fields asked for when saving { #field-choices }

<span class="status status--mock">Mock only</span>

With `field_choices` in the [experiment file](configuration/index.md#experiments), a save opens a list for each of its fields in turn. The episode is saved after the last answer.

| Item | Behavior |
| --- | --- |
| Asked at | Save, `Save success`, `Save failure`, their keys, `finish`, and a typed `save` or `finish`. `finish` stops the episode first |
| Not asked for | A field that the command gives. `save failure cause=slip` is not asked for `cause`; a typed value need not be in the list |
| List | Cancel (selected first), `(no value)`, then the values. `(no value)` leaves the field out, also when the experiment's `fields` has it |
| Cancel, Esc | Nothing is saved. The episode stays stopped for another save or a Discard |
| ESTOP | `e`, Ctrl-G and F12 send it. The list stays open, and the episode can still be saved |
| Episodes saved without asking | Those that `record` and `infer` save by themselves, without `--confirm` (the log says so at the start), and saves typed in `run --plain`, sent from another terminal or from Python. At the `--confirm` prompt of `--plain`, which prints the values, type the fields |

### After a node failure { #node-failure }

<span class="status status--mock">Mock only</span>

| Situation | Behavior |
| --- | --- |
| A node fails while the dataflow is still running | The banner names the failed node and says a restart is required. Start, Home, Teleop, and Policy are disabled. Stop, Save, Discard, Release, ESTOP, and Quit remain available as permitted by the current state |
| A manual episode is recording | The screen requests Stop once. After the recorder confirms the stop, choose Save or Discard, then quit and restart |
| A recording plan is running an episode | The episode is discarded if the recorder is still running, and its outcome is kept ([Runs that ended early](../data/recording.md#aborted-runs)). The log names the failed node and asks for a restart |
| The recorder fails | Stop, Save, and Discard return `the recorder failed: restart required`. Quit and restart |

### Latched followers { #latched-followers }

<span class="status status--mock">Mock only</span>

| Situation | Behavior |
| --- | --- |
| A follower reports `FAULT`, `ESTOP`, or `RELEASED` | The banner reports `<follower> latched <MODE> (<reason>): restart required`. The reason appears when available. Start, Home, Teleop, and Policy are disabled. Stop, Save, Discard, Release, Quit, and ESTOP remain available as permitted by the current state |

### Move home { #move-home }

<span class="status status--mock">Mock only</span>

| Field or key | Behavior |
| --- | --- |
| `Pose`, `worst joint`, `dist`, `time` | Pose, worst joint of the follower with the longest estimated move, that distance in follower units, and estimated time. `> timeout!` marks an estimate beyond the configured timeout |
| Unavailable pose | Disabled with a reason |
| `Moves:` | Devices that will move |
| Enter / Esc / `e` | Move to the selected pose / cancel / ESTOP |
| Right after a stop | Before the move the screen waits, at most 1 s, until every follower's status confirms the stop. When a follower has latched, still follows or has reported nothing for 1 s, the move is refused and nothing moves |
| After the move | The operation ends when every moving device reaches the pose; it does not wait for the leader and the follower to match. While the leader is farther from the follower than `alignment_tolerance`, Start and Teleop stay disabled and their reason names the joint and its difference. Move the leader to the follower, then start |
| First planned move after launch | With `--home [NAME]` or the launcher's `Move home before every episode` enabled, the dialog opens with the planned pose selected. Esc skips that first move and proceeds to readiness. If Home is unavailable when you confirm, the screen skips the move and logs the reason. Press `h` to move home when available. Later planned moves run automatically |

### Exit confirmation { #exit-confirmation }

| Detail | Description |
| --- | --- |
| Ctrl-Q / `q` / `quit` | Open the confirmation with Cancel selected. The confirmation names the devices that go (or may go) limp when the session ends and what to do about them. |
| Ctrl-C in a session | Immediately send ESTOP, close any dialog, discard the recording or stopped episode, and quit with follower torque on. Queued saves still finish. <span class="status status--mock">Mock only</span> |
| Ctrl-C in `tune-gravity` | Open the Save / Discard dialog with Cancel selected. |

| Choice | Shown when | Effect |
| --- | --- | --- |
| Cancel | always | Return to the operator screen |
| Follower hold | some follower holds (otherwise "Quit without releasing") | Quit with the followers holding |
| Release and quit | some follower has torque | Confirm support, release, and quit |
| Quit and choose options again (followers hold) | an interactive terminal started from the CLI | Quit with the followers holding and return to the launcher to choose options again |

| Detail | Description |
| --- | --- |
| — | Actuated inputs release on exit even when followers hold. |
| — | UI failure keeps followers holding unless a release choice was already confirmed. |
| — | <span class="status status--mock">Mock only</span> Confirmed exit waits for [queued saves](../data/recording.md#background-saving) to finish. |
| — | When the whole roboloom process stops (killed, its terminal closed), the dataflow discards the episode in progress, lets the followers hold and ends. |

## record and infer { #record-and-infer }

| Detail | Description |
| --- | --- |
| — | `record` and `infer` show readiness, episode count, remaining time, and save results. |

| Item | Behavior |
| --- | --- |
| Start | Select Start after readiness. When home is configured for the plan, confirm or skip the first move in [Move home](#move-home) <span class="status status--mock">Mock only</span> |
| Saving | By default, `record` saves automatically, and `infer` saves automatically when given a task. Stop can end an episode early and apply the same save policy |
| Save confirmation | After the time limit, step limit, or Stop, `--confirm` shows `STOPPED — save or discard` and any quality warnings. Choose Save, `Save success`, `Save failure`, or Discard. Resolve the episode before starting or using teleop. A save counts when written or queued. <span class="status status--mock">Mock only</span> |
| Quality of the last save | The status banner keeps the [quality warnings](configuration/recorder.md#quality) of the last saved episode until the next one is saved, also when it was saved automatically: `last episode: digit_left: 6% of rows missing (limit 5%)`. From the second episode in a row with warnings it gives their number, as in `last 3 episodes: ...`, with the newest one's warnings. An episode saved without warnings clears it; a discarded one does not change it. Between episodes one warning fits 80 columns; during an episode it comes after the task, where a narrow terminal cuts it. While an episode waits for save or discard, `Quality: ...` shows that episode's own warnings instead <span class="status status--mock">Mock only</span> |
| Discard | Confirm Discard to drop the current episode during recording or while waiting for a save decision. The same episode number is prepared again, with an automatic home move when configured. <span class="status status--mock">Mock only</span> |
| Policy stops | If the policy ends the episode unexpectedly or refuses a start after recording begins, the screen logs the reason and the path of the policy's log file, discards the episode, and keeps its number for retry. <span class="status status--mock">Mock only</span> |
| Count | After the requested episodes, the exit confirmation opens. The count is a goal, not a limit: close the confirmation and you can move the robot with Move home or the teleop toggle and run another episode with Start (shown as `episode 3 (2 planned)`). `--plain` ends after the count |
| Episode number | `episode 3/10 (dataset episode 42)`: the third episode of this run, and the index it gets in the dataset if it is saved. The first starts at 1 in every run; the second counts from 0 over all runs, and `roboloom label` takes it. It counts the saves still queued as done. When one of them fails, the index is one lower; the `saved dataset episode N` line is what holds. During an episode it is left out where the terminal has no room for it beside the progress and the task (below about 110 columns with a task of 25 characters). Not shown when the run saves nothing <span class="status status--mock">Mock only</span> |

| Detail | Description |
| --- | --- |
| — | During an episode the second line of the status banner shows progress. |
| — | `● REC  episode 2/10 (dataset episode 41)  137/500  00:27 / 01:40  [██░░░░░░░░] 27%` |
| — | When the length is given in steps (`infer --steps`, `steps` in an experiment file), the counter shows the policy's actions in the current episode. It starts at zero and the episode ends at the target count or time limit. With a length in seconds the bar shows the share of the time. <span class="status status--mock">Mock only</span> |

## Gravity tuning { #gravity-tuning }

| Detail | Description |
| --- | --- |
| — | `tune-gravity` remains a separate command ([`roboloom tune-gravity`](cli.md#tune-gravity)). Stop the dataflow before opening the same bus. Its node list selects joints, and Details describes the selected joint and measured/model/sent current in mA. The `OptionList` and command input share these commands: |
| — | `joint <name>`<br>`gain +`<br>`gain -`<br>`hold +`<br>`hold -`<br>`compare`<br>`resume`<br>`save`<br>`estop`<br>`quit` |

| Key | Action | Range |
| --- | --- | --- |
| `]` / `[` | Raise or lower the selected joint's gain | steps of 0.1 in [0, 3] |
| `=` / `-` | Raise or lower hold | steps of 5 mA in [0, 100] |
| `0` | Compare gravity | — |
| `j` / `k` | Select the next or previous joint | — |
| `r` | Resume a recoverable STOPPED state after support | — |
| Ctrl-G | Release torque at the next control step and latch ESTOP; resume cannot energize the device again until restart | — |

| Detail | Description |
| --- | --- |
| — | The character keys work outside input and dialogs. Opening, energizing, reading, changing values, and closing belong to one control thread at the configured period. File saving uses a detached snapshot on another thread. Changes made during saving stay unsaved. Exit offers Cancel, Save and quit, and Discard and quit; Cancel is initially selected. See [Gravity tuning](../explanation/gravity-compensation.md) for physical commissioning and interpretation. |

## Plain mode and Python API { #plain-mode }

| Invocation | Behavior |
| --- | --- |
| `run --plain` | Keeps line input |
| `record --plain`, `infer --plain` | Start episodes automatically. With stdin on a TTY, `--home [NAME]` prompts before the first move and `--confirm` prompts before saving <span class="status status--mock">Mock only</span> |
| Non-TTY | Selects these paths automatically |
| `tune-gravity` (non-TTY) | Rejected before opening any device |

| Detail | Description |
| --- | --- |
| — | `Session.launch(..., screen="auto")` continues to use a Rich status display at approximately 10 Hz. It reads no stdin, so `print()`, `input()`, and the existing operator exit prompts continue to work. `screen=False` disables that display; `operator=None` disables operator prompts. The CLI Textual backend launches with both settings and performs its own confirmations. See [Session](python-api/session.md). |

## Extending the display { #extending-the-display }

| Detail | Description |
| --- | --- |
| — | Follower, input, sensor, and controller registration and status publication remain the normal extension path. Publish the usual role, level, timestamp, and fields through `StatusReporter`; choose field names that include units. Joint counts, names, IDs, and units are not fixed in the common screen. Unknown roles and fields use generic key/value details. |
| — | A special display is optional. Register a presenter explicitly before starting the application. Device kind (the node YAML's `type`) takes precedence over a role presenter; existing `ui.render.RENDERERS` role renderers remain the next fallback, followed by generic values. The Presenter receives a `NodeSnapshot` and returns a `Presentation`, without widgets or device access: |
| — | `register_presenter(kind="my_stage")` / `register_presenter(role="my_role")`: `NodeSnapshot` → `Presentation(state, explanation, values)` (`values`: pairs of a field's name and its text) |
| — | Use `role="my_role"` instead for a role presenter. A backend provides typed `Snapshot` / `Capabilities` / `Operation` values and receives operation requests through `ui.models.Backend`. Operations declare availability, reasons, and confirmation requirements for both menu and input. Backend and device implementations do not depend on Textual widgets. Extensions are explicit Python registrations; there is no external plugin discovery or new configuration format. |
| — | Thread notifications use [Textual messages](https://textual.textualize.io/guide/workers/). The tests use fake backends, MockBus, and [run_test / Pilot](https://textual.textualize.io/guide/testing/). Mock success does not establish hardware stop timing or collection quality. |

## Hook status { #hooks }

| Field | Unit | Meaning |
| --- | --- | --- |
| `hook_ms` <span class="status status--mock">Mock only</span> | ms | Total step-hook time in the latest period |
| `hook_max_ms` <span class="status status--mock">Mock only</span> | ms | Largest total this episode |
| `hook_errors` <span class="status status--mock">Mock only</span> | count | Step errors, barrier failures and exceptions of event handlers this episode |
| `hook_error` <span class="status status--mock">Mock only</span> | — | The last error of each hook that had one: `<hook>: <error>` |
| `log` <span class="status status--mock">Mock only</span> | path | The node's log file, with the tracebacks. Present after a policy failure, a refused start or takeover, or a hook error |
| `hook_over` <span class="status status--mock">Mock only</span> | count | Hook calls exceeding their measured budget |
| `filtered` <span class="status status--mock">Mock only</span> | periods | Periods changed by the chain this episode (policy and teleop) |
| `hooks` <span class="status status--mock">Mock only</span> | — | Per hook, by name: `changed` (periods), `errors`, `over`, `max_ms`, `last_error` and `notes` (the last value of each `ctx.note`). In the node's details, not in its one-line summary |

The `hooks` node of [episode hooks](../data/episode-hooks.md) has [fields of its own](configuration/hooks.md#status).
