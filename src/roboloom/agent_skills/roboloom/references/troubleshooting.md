# Troubleshooting

The CLI prints user-actionable errors as `error: <message>` without a traceback
(`RoboloomError` subclasses: `ConfigError`, `SetupError`, `HardwareError`, `SessionError`,
`roboloom.errors.Cancelled`). Fragments below are quoted from the code, so grep the
message. Errors raised inside a node (driver, recorder, missing package) reach the caller
as `SessionError` "<nodes> failed: restart required; log <path>" or "the dataflow exited (<code>); log
<path>" with diagnostic lines. Find the full `dora.log` under `.roboloom/<robot>/logs/<dataset>-<time>/`.
The same directory has `<node>.log` per node: its `print` and `logging` output and the
tracebacks, also of errors that do not end the node (Mock only). Failure messages of a policy
end with `; log <path>`: read that file first.

**Never fix an error by** raising limits, currents, `max_speed`, `max_jump` or Current
Limits; setting `allow_unvalidated: true`; editing `registers` to match the motors;
guessing a `SET_` value; or deleting a dataset. See [safety.md](safety.md).

## Configuration (`load_config`, `validate`; no device opened)

| Message fragment | Cause | Fix |
| --- | --- | --- |
| `template values still to fill (see the README next to the configuration)` | A referenced file still has a `SET_...` value; each line is `<location>: SET_...` | Ask the user or name the measurement step that produces it ([project-layout.md](project-layout.md), [setup.md](setup.md)). Option files are checked only with that option on |
| `<node>: unknown keys <key> (did you mean <name>?); it reads ...` | A key the node (or a `control` group's law, a `limits` entry, ...) does not read: misspelled, or meant for another node type | Fix the spelling or remove the key. A downstream class lists all of them in `keys`, `type` and `fps` too ([extending.md](extending.md)); the message names its file |
| `max_age_ms.<name>: expected positive finite number` | A recorded node (input, follower, sensor) without a limit for the age of its samples | Add `<name>: <ms>` under `max_age_ms` in the `nodes/recorder.yaml` the message names |
| `<node>: <rate> Hz is neither a whole number of Hz nor a whole number of milliseconds per tick` | dora's timers cannot tick that rate (`control_hz`, `poll_hz`, `fps`, `rate_hz`) | Use e.g. 30, 120 or 12.5 (80 ms) |
| `<port> is in use by another process (a running roboloom dataflow, probe or tune-gravity?)` | Another process has the serial bus open | End that process (`roboloom session quit`, or the other tool) and retry; never run two on one bus |
| `remote policy ...: the policy server is serving another policy node` | A second policy node connected to a busy `serve-policy` | End the other dataflow, or start a second server on another `--address` |
| `policy server <address>: the connection is lost; connecting again` (state `disconnected`) | The policy server ended, or restarts (Mock only). Text after it: a wrong key, or a busy server | Start the server again the same way; the run connects by itself. An episode it ended in has failed |
| `policy server <address> is back, but its policy does not fit this run: ...` | The restarted server's policy has other `options()` or hook events (both values are shown), or its `bind` raised (Mock only) | Restart the server with a policy that fits, or launch the run again |
| `no .roboloom/<robot>/config.yaml here (create one with` | No configuration under the project root (`.roboloom/`) | Run from the project root; `roboloom init <robot>` (templates: `rakuda2`, `piper-pika`) or write one by hand |
| `several robots under .roboloom: ...; name one` | More than one robot directory | Pass the robot name or a `config.yaml` path |
| `unknown robot 'x'; available: rakuda2, piper-pika` | The package has no template of that name | Use one of these names; for a robot of your own `--template <package or directory>` ([extending.md](extending.md)) |
| `choose mock, options in load_config(...) before passing a RobotConfig` | `Session.launch(cfg, mock=...)` with a loaded configuration | Give them to `load_config`, or pass the robot's name to `Session.launch` |
| `changed after it was loaded: <settings>` | A loaded `RobotConfig` was changed or copied with other values, or a node class of your own wrote into its `self.cfg` (keep such values in attributes); the nodes load the files again and would not get most of these values | Do what the message lists per setting: an argument of `load_config`, or the YAML file ([python-api.md](python-api.md)) |
| `unknown options [...]; available: ...` | Option name not in `options:` | Use a listed name (`--with`, `options=[...]`) |
| `option X requires Y` / `option X cannot be used with Y` / `options X, Y cannot be used together` | `requires` / `conflicts` of the option | Enable the required one or drop one (Rakuda2: `policy` conflicts with `gravity`) |
| `options X and Y both set <role>.<node>; make one require the other or declare them as conflicts` | Two options replace the same node | Add `requires:` or `conflicts:` to one of them |
| `options.X changes the recorded features; give it` `` `dataset: <name>` `` | Your option adds/removes recorded nodes without a dataset name | Add `dataset: <short-name>` to the option |
| `unknown keys [...] (allowed: ...)`, `robots: renamed to followers`, `robot_id: ...remove robot_id` | Unknown or renamed top-level key | Rename or remove as the message says |
| `max_speed_counts_per_s was renamed` | Old controller key | `max_speed` in the follower's unit/s (policy: `{follower: ...}`) |
| `unsupported follower type 'x'; expected one of ...` (also `input`, `sensor`, `controller`) | `type:` is neither a type of roboloom nor a reference `module:Class` | Use a listed type, or name a class of your own as `module:Class` ([extending.md](extending.md)) |
| `duplicate port or sensor ID` | Two nodes name the same port/serial | Each device belongs to one node |
| `Rakuda2 motor IDs/order must match explicit canonical mapping` / `follower.limits needs 17 explicit bounds` | A list of the 17 joints was edited or shortened | Restore the template's list; to use only some joints, name them in `joints` ([robots/rakuda2.md](robots/rakuda2.md)) |
| `follower.unused: ... say what they do: hold ... or torque_off` | `joints` leaves joints out | Ask the user which; it decides whether an arm is stiff or hangs |
| `is not validated on hardware; set allow_unvalidated: true to override` | Hardware run of an unvalidated control law (`impedance`) | Do not set the flag; use a validated law |
| `needs registers.current_limit <= N mA` / `goal_current_mA ... exceeds registers.current_limit` / `current-mode law X needs bus_watchdog_ms` | Current-mode safety preconditions | Tell the user; never raise currents. Current Limit is written by `roboloom commission` with the user present |
| `no tuning file; run roboloom tune-gravity` / `not measured yet; run roboloom measure-travel` | Option `gravity` before its measurements | Do the measurement steps in order ([setup.md](setup.md)) with the user |
| `X needs real motors; ... runs in mock mode` | A setup step on a mock configuration | Setup steps are hardware only; drop `mode: mock` / `--mock` with the user present |
| `<sensors or inputs>.<name>: <class> does not set` `` `kind` `` | A downstream input or sensor class without `kind` | Add `kind = "<text>"` to the class, in the file the message names ([extending.md](extending.md)) |
| `controllers.<name>.factory '<module:callable>': ...` / `controllers.<name>.hooks[i].factory ...` from `validate` | The policy or hook factory cannot be imported or is not callable; the same would fail at launch | Fix the name or the module. It is looked up in the installed packages, `PYTHONPATH` (absolute paths) and `.roboloom/<robot>/`, not in the directory the command ran in |
| `hooks[i].factory '<module:callable>': ...` from `validate`; `start: hooks: ...` | An episode hook (`hooks:` of the configuration) cannot be imported or built (Mock only) | The same places are searched. The traceback is in `hooks.log`. Recording without the hook needs `hooks:` or its option off: ask the user |
| `start: <hook>: <reason>` | An episode hook with `check_start: true` refused the start, raised or took longer than `timeout_s` (Mock only) | Do what the reason says, then start again |
| `dora validate failed:` / `dora CLI unavailable; run from the project environment (uv run ...) after uv sync` | Generated dataflow invalid / `dora` not in the venv | `uv sync`; run through `uv run`; report the dora output |

## Startup on hardware (follower or leader node)

| Message fragment | Cause | Fix |
| --- | --- | --- |
| `motor configuration differs from <node> YAML:` with `model A != expected B`, `unknown model number`, `<register> X != expected Y` | EEPROM/model differs from `registers` (new or replaced motor, wrong port) | Check the port with `roboloom probe`; then `roboloom commission <node>` with the user present (it shows the plan and asks). Never edit `registers` to match |
| `software limits [a, b] outside EEPROM [lo, hi]` | Follower `limits` wider than EEPROM position limits | Narrow `limits` to the measured safe range, or commission; never widen EEPROM limits on your own |
| `... still have torque, but` `` `joints` `` `leaves them out` | `unused: torque_off` (or a leader's `joints`) after a session that ended holding | The user supports the arms and runs once with all 17 joints and `release`, or cuts the motors' power; never switch torque off for them |
| `cannot give torque: <joint> is at N but its motor kept the goal M` | `unused: hold`: a joint without torque, used or left out, lies outside its motor's EEPROM position limits | The user moves it by hand inside them, then starts again |
| `operating modes differ; run` `` `roboloom commission` `` | Laws need another Operating Mode | `roboloom commission <node>` with the user present |
| `cannot open Dynamixel bus <port>`, `missing motor N`, `Dynamixel sync read failed` | Wrong port, no power, cable, or another process holds the port | Quit other runs; check power and cable; `roboloom probe` (needs the bus free) |
| `torque is on; another process may own this bus` / `torque is on; stop the dataflow first` | A setup step while a dataflow or another tool owns the bus | Quit the running dataflow first |
| `torque is on for some of these motors; support the arm, release it, then retry` | `commission` refuses torqued motors | User supports the arm and releases it |
| `PiPER on <can>: ...` / `Pika Gripper on <port>: no ... feedback` / `Pika Sense on <port>:` | CAN interface down, power, USB path | Hints in the message; creating CAN interfaces needs an administrator. In development, mock only |
| DIGIT image starts mid-frame / shifted; `seams`/`recoveries`/`bands` in the sensor status; `row seam at <row>, reopening the DIGIT stream (recovery <n>)` or `dropped a frame with pasted rows` (also in `digit.log` of the run's log directory) | The DIGIT stream delivers rolled frames (one seam row where most columns jump) or a pasted band of rows; cause unknown, reported upstream without a fix | Automatic: seamed and band frames are dropped (the recorded row repeats the last valid image, `observation.meta.<name>.valid` 0); after `recover_after` consecutive seamed ones the stream is reopened and `warmup_frames` frames are discarded (bands do not count). The counters alone are not an error. A reopen failing for 5 s stops the node (`cannot reopen the DIGIT stream for 5 s`). Keys and upstream reports: [sensors.md](sensors.md) |
| DIGIT runs at 60 fps although `fps: 30` | `backend: sdk`: OpenCV opens it with FFmpeg and the settings fail in silence | Expected with `sdk`; `backend: v4l2` (the default on Linux) sets and checks `fps`. Keys: [sensors.md](sensors.md) |
| `no DIGIT with serial <s>; DIGIT serials found: ...` | `backend: v4l2` found no V4L2 capture node whose USB device has that serial | Check the cable and `serial`; the message lists the connected DIGITs |
| `<node> (DIGIT <s>): /dev/videoN delivers ..., not ... 'YUYV'` | `backend: v4l2`: the device did not accept the size, format or rate | Check with `v4l2-ctl -d /dev/videoN --list-formats-ext`; another process may hold the device |
| `another run of this robot is using <fifo>` | A dataflow of this robot is running (or one started within the last 30 s) | End it: `roboloom session quit`. A FIFO left by a run that died is removed automatically |
| `start not started: the stopped episode is neither saved nor discarded` / `still being saved` / `already being recorded` | The current episode is stopped, saving synchronously, or recording | `save` or `discard` a stopped episode, wait for a synchronous save, or `stop` the current recording; then retry `start` |
| `N episodes are waiting to be saved (max_pending_saves M); wait, then retry start` | [Background save queue](recording.md#background-saving) is at its limit, including the active save | Wait until `pending_saves` is below `max_pending_saves`, then retry `start` |
| `only ... GB free on the dataset's disk (min_free_gb ...)` | Free space is below the configured limit | Free space on the dataset's filesystem. `wait_ready()` continues once the recorder reports enough space. Retry a direct `start` after freeing space. `min_free_gb: 0` disables the limit |
| `the episode could not be saved, so it was not recorded: <node>: <column> is float64 (2,), features() says float32 (2,)`, or `<node>: frame() raised ...`; `the episode was not recorded: ... (<node> has sent no sample yet: ...)` | `frame()` of a downstream input or sensor class returns other columns, dtypes or shapes than its `features()`, or raises | Correct the class and restart ([extending.md](extending.md)). With `has sent no sample yet` only what `frame(None)` returns is wrong: wait for the first sample and retry, or correct it. At every attempt the policy may run and the followers may move for a moment before they are stopped. Episodes such a class left in the spool earlier still cannot be saved: ask before removing them |
| `the last N saves failed (...)` | Two or more consecutive saves failed | `wait_ready()` raises as soon as it observes the limit. Fix the cause and restart recording into the same dataset to retry retained spool episodes. An already queued save that succeeds can still reset the counter |
| `EpisodeFailed: <controller> failed during the episode: ...` | A controller reported failure and the episode was discarded | Read the error. A policy that failed during an episode can be ready again after it ends. A policy that failed to load requires a restart |
| `<policy> stopped during the episode: ...` | The policy stopped unexpectedly or refused its start after recording began. The episode was discarded (Mock only) | Read the reason in the error, such as a silent follower or an exception in `infer`; the traceback is in the file after `; log`. Resolve it before starting another episode |
| `<hook> asks for teleop (...): refused, <why>` / `<hook> asks to stop: ...` | A hook called `ctx.request` (Mock only). The first says why the session did not do it; a missing permission is `requests:` in the hook's YAML entry | See `requests` in the episode's record. Adding a permission lets the hook act during a run: ask the user |
| `hook_errors` above 0, `hook error: <hook>: <error>` | A hook's `step`, event handler or barrier failed. With `on_error: pass` or `hold`, and for every event handler, the episode goes on (Mock only) | The traceback is in `<policy controller>.log`, once per distinct step error and episode |
| `stale_observation`, rising `stale_drops` | The named observed source exceeded its `max_age_ms`. The policy holds until fresh samples return. `stale_drops` counts interrupted chunks in the episode (Mock only) | Check the source's sample delivery and capture timestamps. The controller resets and resumes on fresh samples |
| `slow_inference` / `slow inference: ... > max_age_ms.<source> ...` | The last sync inference exceeded the tightest observed age limit. Sync inference blocks sample receipt and the command loop. A queued chunk discounts that block, while a new inference still needs fresh samples (Mock only) | Use `inference: async` if the policy must keep receiving samples and sending commands during a slow inference |
| `EpisodeFailed: <follower> is FAULT` / `EpisodeFailed: <follower> is ESTOP` | A follower latched during the episode; the episode was discarded | Resolve the reported cause, then quit and restart |
| `the operator's process is gone: ...` (in `logs/<run>/reports.jsonl`) | The launching process died while the dataflow ran; the followers were left holding | Nothing to clean up; start a new run |

## Session and start

| Message fragment | Cause | Fix |
| --- | --- | --- |
| `move the leader: <joint> differs by D (tolerance T)` (state `aligning`) | Leader not within `alignment_tolerance` of the follower | The user moves the leader to the follower's pose and retries. Do not widen the tolerance, except per joint for a gripper that holds an object (it cannot close to a squeezed leader): `alignment_tolerance` on that entry of `joints` |
| `<controller>: controller is None; wait until ready` | `status()` of a downstream controller class gives no `state`; waiting does not help | Return a `state` ([extending.md](extending.md)); a subclass of `JointController` has one |
| `the follower is not at the leader:` | Follower lagging (speed/range limits) | Hold the leader still near the follower, retry |
| `waiting: <reason>` / `not ready after 30 s:` | Plain `record` or `infer` is waiting for readiness, or `wait_ready` reached its timeout | Address the reported reason. `wait_ready(on_wait=...)` lets Python callers display that reason during the wait |
| `controller failed:` | E.g. the policy did not load or `bind` raised | Read the error and the traceback in the file after `; log`; waiting does not help |
| `<nodes> failed: restart required` | A node exited while the dataflow is still running | Stop, Save, and Discard still work while the recorder is alive. The operator screen requests Stop once for a manual recording. Resolve the stopped episode, quit, and restart after fixing the cause. Release and ESTOP remain available (Mock only) |
| `<follower> latched <MODE> (<reason>): restart required` | A follower reported `FAULT`, `ESTOP`, or `RELEASED`. The reason appears when available | Start, Home, Teleop, and Policy are disabled. Resolve any open episode as permitted, quit, and restart after fixing the cause (Mock only) |
| `<follower> is following; stop it ...` (`home`) / `already teleoperating` | It follows, or `home` / `teleop` was typed (`run --plain`, `roboloom session`) right after a stop: a follower reports only four times a second | Stop it, or send the command again. `Session.home()` and `Session.teleop()` wait for that report; refused all the same, the follower did not take the stop: check its node |
| `<follower>: no recent follower status; wait and retry home` | Its node has reported nothing for 1 s | Retry once. If it stays, the node hangs: quit and see its log |
| `the recorder failed: restart required` | The recorder exited and cannot handle Stop, Save, or Discard | Quit and restart after fixing the cause (Mock only) |
| Controller status `stopped_by: <follower> FAULT` (or `ESTOP`), or follower mode `RELEASED` | Latched FAULT/ESTOP/RELEASED | Check the follower's original `reason` and latest `health` (Mock only). With the arm supported, `quit` and relaunch after fixing the cause ([safety.md](safety.md)) |
| `release turns torque off: ...; then pass confirm=True` | `Session.release()` needs confirmation | Only after the user supports the arm |
| `no running` `` `run` `` `to send to` | `roboloom session` with no `run` alive | Start `roboloom run` first |
| `the launcher needs an interactive terminal; use run --plain` | No TTY | `roboloom run --plain` or `roboloom record` |
| `Cancelled`: `commission cancelled; nothing was written`, `stopped by the operator` | Operator declined | Nothing changed; ask the user |

## Recording, policies, extras, Python API

| Message fragment | Cause | Fix |
| --- | --- | --- |
| `existing dataset schema differs:` (recorder log) | Features or `dataset_fps` changed against an existing `output` | New `output`, or a `dataset:` name on the option. Moving the old dataset away is the user's decision, so ask first. **Never delete or overwrite the dataset** |
| `the dataset's fps is written as a decimal, and its videos cannot be saved` (recorder log) | An earlier version wrote `"fps": 15.0` to `meta/info.json` from a decimal `dataset_fps` | Make the edit to `info.json` that the message gives, then record again |
| `the episode was not saved (<cause>); dropped` / `episode #<n> 'task' was not saved (<cause>); kept in <path>, retried the next time the dataset is opened for recording` | The write failed (disk full, a video that does not match the rows). A failed synchronous write drops the episode. A background failure keeps it in the spool and can arrive during the next recording. External saves begin with `episode 'task'` and startup retries with `an episode left from an earlier run ('task')` | Earlier saves stay intact and later queued saves continue. Fix the cause and reopen the dataset to retry kept episodes. Plain mode reports queued failures on stderr and exits non-zero. In Python, `wait_saves()` retains the full report `error` and `save_failures` keeps the operator messages |
| `the dataset was put back to its last saved episode: a save had been interrupted` | A partial dataset write was rolled back | Check with `roboloom check-dataset`. Accepted background episodes are retried when the dataset opens for recording |
| `episode spool:` in `check-dataset` notes | Ready episodes await import or unfinished episodes remain from an interrupted run | Reopen the same dataset for recording, quit to drain the queue, then check again before uploading or training |
| `episodes failed to save and are kept in roboloom_spool` in `check-dataset` notes | Ready episodes have recorded save failures. The note includes the latest error | Fix the cause and reopen the dataset for recording. To drop one kept episode, end the session and remove its `roboloom_spool/<seq>` directory |
| `No module named 'lerobot'` (recorder) / `converting needs lerobot` | `record` extra missing | `uv add 'roboloom[record]'` |
| `No module named 'cv2'` | Core dependencies missing | Run `uv sync` or reinstall roboloom |
| `No module named 'pyrealsense2'` / `'sounddevice'` | `hardware` extra missing | `uv add 'roboloom[hardware]'` |
| `No module named 'librosa'` | `audio` extra missing (`mel_mono`; `hardware` has only `sounddevice`) | `uv add 'roboloom[audio]'` |
| `No module named 'digit_interface'` | `digit` extra missing | `uv add 'roboloom[digit]'` |
| both `opencv-python` and `opencv-python-headless` in `uv pip list` | another dependency (or upstream digit-interface from PyPI) requires opencv-python | remove that requirement, then `uv sync --reinstall-package opencv-python-headless` (the two share `cv2/`) |
| `No module named 'piper_sdk'` | `piper` extra missing | `uv add 'roboloom[piper]'` |
| `No module named 'dynamixel_sdk'` | `rakuda2` extra missing | `uv add 'roboloom[rakuda2]'` |
| `pysurvive ... unavailable` | `pika` extra missing, or not Linux x86_64 (the wheel exists only there) | `uv add 'roboloom[pika]'` on Linux x86_64; ask an administrator for the tracker udev rules; see [installation.md](installation.md) |
| `pose controllers need pinocchio` | `ik` extra missing | `uv add 'roboloom[ik]'` |
| `the viewer needs Rerun; install the viz extra:` | `viewer` option / `viewer:` enabled without the `viz` extra | `uv add 'roboloom[viz]'` (or disable the `viewer` option) |
| `LeRobot policies need lerobot with torch` | `policy` extra missing | `uv add 'roboloom[policy]'` (+ `lerobot[diffusion]` etc. per policy type) |
| `policy 'x': expected 'module:callable'` | Missing `:` | `my_lab.policies:load` |
| `policy 'x': No module named ... Searched: ...` | The module itself is not installed, on `PYTHONPATH` or in `.roboloom/<robot>/`. The project root, `src/` and the working directory are not searched | Put the file where the error says or install the package ([policy.md](policy.md)). The same for a hook factory or `type: module:Class` |
| `policy 'x': <module> was found, but importing it failed: ... (<file>:<line>)` | The module (or the package named instead) exists; something it imports is missing in this environment or cannot be imported. Other exceptions of its top-level code, e.g. a `SyntaxError`, show with their own text | Install the missing package (`uv add`) or fix that line; do not move the policy file |
| `policy 'x': module ... has no attribute` | The function after `:` is not in the module; an installed module of the same name may have been found instead | Fix the name, or rename the file |
| `must return an object with reset() and infer()` | Factory returns the wrong thing | Return a `roboloom.Policy` |
| `does not fit this configuration:` | Checkpoint features vs. `observe:` | Add sources to `observe:` or map with `kwargs.rename` |
| `has no` `` `type: policy` `` `controller` | `infer` without a policy option | Declare an option named `policy` |
| `InProcessSession drives one follower` / `controllers without an input (a policy, or one on a timer) run in the dora dataflow` / `a leader whose motors run control laws needs its own process` | Configuration too big for `InProcessSession` | Use `Session` ([in-process.md](in-process.md)) |
| `the installed skill differs from this roboloom's` | Skill copy outdated | `uv run roboloom skills install --force` |
| uv: Python version / `requires-python` resolution failure | Project allows Python below 3.12 | Set `requires-python` to `">=3.12"` or higher ([installation.md](installation.md)) |
