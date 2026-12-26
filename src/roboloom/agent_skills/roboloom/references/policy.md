# Policies

A `type: policy` controller drives **every follower** with a learned policy, inside the
dataflow (policy node). Own policies and LeRobot checkpoints load the same way.

> Status: own policies have been used with the Rakuda2 configuration and mock devices.
> LeRobot policies were checked only with the mock PiPER + Pika configuration (a briefly
> trained ACT), not on hardware or with a well-trained policy. Tell the user.

## Configuration (`nodes/policy.yaml`, Rakuda2 template)

```yaml
type: policy
followers: [follower]               # every follower, in configuration order
factory: roboloom.policy:hold       # "module:callable" returning the policy (template default: hold still)
kwargs: {}
observe: [camera]                  # explicit inputs/sensors; [] for joint state only
rate_hz: 15                         # set to the training dataset's dataset_fps
interpolation_multiplier: auto      # commands at rate_hz * N; left out/auto: from control_hz
action_horizon: 8                   # chunk steps executed before asking again (1 for mode: step)
max_speed: {follower: 1024}         # per follower, follower unit/s
command_deadline_ms: 300
```

- The `factory` module is looked up in installed packages first, then in
  `.roboloom/<robot>/` (so `.roboloom/rakuda2/my_policy.py` → `factory: my_policy:load`,
  no `PYTHONPATH`). An installed module of the same name wins. The
  project root, `src/` and the working directory are not searched.
- Write paths in `kwargs` as absolute paths (`$PWD/...` in a shell): the dataflow runs in a
  temporary directory, so a relative path is not found. Only a policy with `backend: server`
  sees them from the directory its server was started in.
- In the Rakuda2 template the option `policy` removes the leader and joint controller,
  adds `controllers.policy`, makes DIGIT optional, conflicts with `gravity`, and records to
  `-eval`. `roboloom infer` enables it; `--policy` / `--policy-kwargs` override the YAML;
  `--set controllers.policy.kwargs.<key>=<value>` changes one argument (Mock only).
- Start real-hardware inference with the default `roboloom.policy:hold` to check the path.
- `interpolation_multiplier: N` (left out/`auto`: the largest N with `rate_hz * N` whole Hz and
  <= the slowest follower's `control_hz`, e.g. 8 for 15 Hz at 120 Hz; `1`: no interpolation)
  commands at `rate_hz * N`: one action every N
  ticks, the straight line from the previous action in between (LeRobot's
  `ActionInterpolator`; roboloom also ramps the first action from the held target).
  Keep `rate_hz` at the training fps; never raise it to command faster. `rate_hz * N`
  must be whole Hz and <= every follower's `control_hz`. Followers lag one action period;
  the recorded `action` is the interpolated target.
- `interpolation: pchip` (default `linear`): a monotone cubic through the same actions
  (each reached at its own time, no overshoot between two actions; uses the next queued
  action, falls back to the line's slope at a chunk's last action). Speed is continuous
  at an action only while that lookahead holds: it can jump at a chunk boundary,
  with `action_horizon: 1`, and when `inference: async` replaces the queue.
- `inference: async` (default `sync`): `infer` runs on a worker thread while queued
  actions keep going; the next inference starts when `replan_at` actions are left (`auto`:
  half of `action_horizon`); the new chunk replaces the queue minus the d actions executed
  since its observation (`dropped`). Queue empty first: followers hold (`late_inference`).
  No blending of chunks; LeRobot RTC: not supported. A chunk must start at its
  observation's time: `roboloom.policy.replay:load` refuses async (`spec.inference`).
- `home: {pose, max_speed, tolerance[, timeout_s][, choices]}` (several followers: `{follower: {...}}`)
  moves the followers to a saved pose with `home [NAME]`, `Session.home(pose=...)`, or
  `infer --home [NAME]`. See [home configuration](configuration.md#controllers-and-followers).
  Every joint must come within `tolerance` within 2 s after the move (`reached`).
  Otherwise the move reports `short` and start is refused. The same applies to teleop homes.
- `teleop_hold: true` (default false, Mock only) requires `teleop:` and keeps the effective
  `hold` list (`follower.joint`, including overrides from policy options) at takeover targets
  or measured positions if targets are absent. Held joints skip pickup during setup and
  intervention. Their targets are restored after hooks before speed limiting. Use a complete
  joint map for the input device. Custom takeover controllers must implement `HeldTakeover`.
- `teleop: [controller.yaml]` (Rakuda2 option `policy_teleop`, dataset `-eval-teleop`):
  session commands `teleop` (outside an episode: drive with the leader, unrecorded;
  during one: an intervention), `policy` (hand back during an episode), `stop_teleop`
  (end teleop outside an episode). Python uses `Session.teleop()`, `Session.policy()`,
  and `Session.stop_teleop()`. The screen uses one `t` toggle for both directions.
  `Session.stop_teleop()` returns once every follower holds.
  Joints are taken over one by one: each holds until the leader is within the teleop
  controller's `alignment_tolerance` or crosses it (a gripper stays closed until the
  trigger reaches it). Teleop commands from pickup onward carry `action.intervention` = 1. Only `type: joint`
  teleop controllers (pose_ik refused). Handing back calls `policy.reset()`.

- `observation_history: N` (default 1): the observation is sampled once per action and
  `infer` also gets `observation["history"]`: every array stacked `[N, ...]`, oldest first,
  current frame last (the first frame fills it), plus `"action"` `[N, n]`, the command
  sent before each frame (after `max_speed`, as recorded in `action`). `hold: [<follower>.<joint>, ...]`: action entries the policy
  does not drive; whatever it returns there (NaN too) becomes the held target, other
  entries must be finite. A policy may return both (and `action_horizon`) from an optional
  `options()`; it wins over the YAML. `bind(spec)` sees `spec.history`, `spec.hold`,
  `spec.units`. Normalization, resizing and decoding deltas stay in the policy.
- For delay compensation, `options()` may also return `"timing": True` (no YAML key; Mock
  only): `infer` then gets `observation["timing"]` = `{"now_ns", "step", "dropped",
  "sources": {"<node>": {"capture_ns", "age_ms"}}}`: when the inference started, the
  policy actions executed in this episode, the actions the last async chunk lost, and
  each follower's and observed node's capture time. Times are the robot host's monotonic
  clock; do not compare them with a policy server's clock.
- Inference requires each observed input or sensor to be within its
  `recorder.max_age_ms.<node>` at start. A sync chunk discounts time the node spent
  blocked in its inference until a new post-inference sample for each source arrives.
  A frozen source still expires within its age limit after the block. On
  `stale_observation` the followers hold, even mid-interpolation, and fresh samples
  trigger `reset()`. See `slow_inference` and `stale_drops` in controller status
  (Mock only).

- A model that cannot share roboloom's environment (other torch) or runs elsewhere:
  keep the policy's own `factory`/`kwargs` in the YAML and add `backend: server`
  (default `backend: process`: the policy node loads it) with
  `server: {address: "127.0.0.1:18765"}` (also `timeout_s`, `connect_timeout_s`,
  `authkey_env`). Start the server in the model's environment and directory with
  `roboloom serve-policy --from <that YAML>` (or, when an experiment file gives the
  policy, `--experiment <file>`, with the files it `extends` next to it; it refuses
  unknown keys, `followers.*` and `recorder.max_age_ms` in them, as a launch does; also
  `python -m roboloom.policy.remote --from ...`; needs only numpy + roboloom without extras). `--policy`/`--policy-kwargs` are
  refused with `backend: server`. The older `factory: roboloom.policy.remote:connect`
  with `kwargs: {address: ...}` still works.
  To correct the policy or serve another checkpoint during a run, restart only the server
  (Mock only): between episodes the controller shows `disconnected`, connects again by
  itself and turns `ready` with the new `describe()` in its status (`reconnected`). A
  policy with other `options()` or hook events, or one whose `bind` raises, turns it
  `failed` until the server is restarted with one that fits. A server that ends during an
  episode fails that episode. `start` is refused while the server is gone.
  Both sides need the same `ROBOLOOM_POLICY_AUTHKEY`. `bind`/`reset`/`infer`/`options` are
  forwarded; policy errors show on the controller line. Not encrypted: loopback or a
  trusted network only.

- roboloom fixes no model form: joint selection (`hold`), normalization, image
  preprocessing and decoding the model's action form (deltas) into absolute targets are
  the policy's; history, interpolation, speed limit and safety are roboloom's. A lower
  action rate: train on every k-th row, `rate_hz = dataset_fps / k`. A worked example
  (train script + policy with `options()`) is `examples/policies/chunk_mlp.py` in the
  roboloom repository. For training, table columns are in `LeRobotDataset(...).hf_dataset`.
- `roboloom.policy.replay:load` (`kwargs: {path, episode: 0, horizon: 8, stride: 1}`)
  replays one recorded episode's `action` (or a `.npy` `[T, n]`) open loop through the
  policy path: checks the path without a model. Names and rate are checked at load;
  `home` to the first pose first, low `max_speed`.

- With `teleop:` and `home:`, `home` moves the teleop leader to the pose as well; leader
  joints in a `law: position` group stay there afterwards (e.g. torso and head, to keep
  the camera angle while the leader moves the arms). Order: `home`, toggle teleop on
  if needed, then `start`.

## Leader sync

`teleop_sync` (Mock only) goes alongside `teleop` in the policy YAML. It moves
mapped joints on actuated joint leaders to the follower's held targets before
pickup. Position-law groups can move directly. Current-law groups need `homing`.
Passive joint leaders can use the joint controller's `pickup_blend_s`.

```yaml
teleop: [controller.yaml]
teleop_sync:
  max_speed: 400
  settle_tolerance: 100
  timeout_s: 5
  hold_s: 2
  release_s: 0.25
  leader:
    triggers: true
```

- Required keys are `max_speed` (leader unit/s), `settle_tolerance` (follower unit),
  and `timeout_s` (s). Every synced joint stays within tolerance for `settle_s`
  (0.3 s by default) before the optional `hold_s` (0 s) begins. An unsettled
  sync can time out. `release_s` (0 s) fades out the current-law sync springs.
- The optional `leader` mapping defaults to `{}`. `kp_mA_per_count` and `max_mA`
  go together and override the current-law group's `homing` gain and cap during
  sync. `kd_mA_per_count_s` defaults to 0 and damps current-law sync springs.
- `leader.triggers` defaults to false. It relocates the rest of return springs
  (`spring` or fixed-target `current_position`) to the held gripper pose.
  Each teleop joint controller needs an eligible mapped joint outside `teleop_hold`.
  Rest joints join the settle check. The override appears as `trigger_rest` in
  leader status and persists after sync release until cancellation or the next sync.
- Sync hold commands carry `action.intervention` 0. Pickup and subsequent teleop
  commands carry 1.

## Writing a policy

Rakuda2 defaults to joint state + RealSense without DIGIT. Set `observe: []` for joint
state only, or `observe: [camera, digit_left, digit_right]` and enable `digit` for tactile
inputs. Enabling `digit` alone only adds recorded sensors; it does not change policy
inputs. All observed sensors must exist in `sensors`. To avoid opening unused sensors,
also remove their nodes from `config.yaml`. A checkpoint requiring DIGIT cannot run
unchanged without it; LeRobot checks this at load, custom policies can use `bind`.

Existing project files are not overwritten on update. Migrate older Rakuda2 configs
with `roboloom init rakuda2 --update` (adds `nodes/policy.yaml`, lists the options
`config.yaml` lacks), then by removing `options.policy.requires: [digit]` and setting `observe: [camera]` in
`nodes/policy.yaml`. Evaluation datasets are `rakuda2-eval` without DIGIT and
`rakuda2-digit-eval` with the `digit` option.

```python
# my_lab/policies.py  (or .roboloom/<robot>/my_policy.py)
import numpy as np


class MyPolicy:
    def __init__(self, checkpoint: str):
        self.checkpoint = checkpoint

    def bind(self, spec):  # optional, once after loading; raise if the config differs
        if "observation.images.camera" not in spec.observation:
            raise ValueError("add camera to observe")

    def reset(self):  # each episode start
        pass

    def infer(self, observation) -> np.ndarray:
        state = observation["observation.state"]  # float32 [n]
        image = observation["observation.images.camera"]  # uint8 [h, w, 3] RGB
        task = observation["task"]
        return np.asarray(state)  # [n] one step, or [H, n] a chunk


def load(checkpoint: str) -> MyPolicy:
    return MyPolicy(checkpoint)
```

- Protocol: `roboloom.Policy` (`reset()`, `infer(observation)`); optional `bind(spec)`
  with `roboloom.policy.PolicySpec(observation, action, rate_hz, dataset_fps)`:
  `observation` maps feature name → `{"dtype", "shape", "names"}`, `action` is the tuple
  of `<follower>.<joint>` names.
- Observation keys are the dataset feature names; output is joint targets in the order and
  **units** of the recorded `action` (Rakuda2: 17 counts; PiPER+Pika mock: 14 rad).
- A failing `bind` marks the controller `failed`; `infer` and `Session.wait_ready` stop
  with the reason.
- Optional `describe() -> dict` runs once after setup, including `bind`. Return small
  metadata such as the checkpoint step or training run. The output or error is stored
  in the evaluation episode's policy metadata (Mock only).
- `infer` or `reset` raising during an episode: the controller turns `failed`, the
  followers hold, the episode is discarded (`EpisodeFailed`). After `stop`/`discard`
  the policy is `ready` again; the error stays on its row until the next `start`.
- Debugging your own policy: its `print` and `logging` output (from INFO) and the tracebacks of
  `load`, `bind`, `reset`, `infer` and hooks are in `<policy controller>.log` in the run's log
  directory (Mock only; [configuration.md](configuration.md#logs)). `status()` names the file
  as `log` after a failure. With `backend: server` the policy prints in the server's terminal.

## Running

```bash
uv run roboloom infer --seconds 30 --policy my_lab.policies:load \
  --policy-kwargs "{\"checkpoint\": \"$PWD/outputs/act/last\"}" --task "pick up the cup"
# or everything in the project's configs/roboloom/cup.yaml (configuration.md):
uv run roboloom infer --experiment cup
```

```python
from pathlib import Path

from roboloom import Session

with Session.launch(
    "rakuda2",
    options=["policy"],
    policy="my_lab.policies:load",
    policy_kwargs={"checkpoint": str(Path("outputs/act/last").resolve())},
) as s:
    s.wait_ready()
    for k in range(10):
        # judge(ep: EpisodeResult) -> "success" | "failure" | None: your own check
        s.record(f"pick up the cup (eval {k})", seconds=30, label=judge)
```

To compare checkpoints without a restart (Mock only), load the next one between two
episodes: `s.load_policy({"checkpoint": "/abs/b.ckpt"})`, `roboloom session load_policy
kwargs.checkpoint=/abs/b.ckpt`, or the same words in the operator screen's command input.
`kwargs` are laid over the loaded ones (dots for nested keys; values as in `--set`);
`factory=<module:callable>` starts from empty kwargs; no words reload the same policy. The
new policy is built and checked beside the old one (both in memory); a failure keeps the old
one and raises `SessionError`. Refused during an episode, before save/discard, while
teleoperating and with `backend: server` (restart the server instead). `observe`, `rate_hz`, `hooks:` and the dataset stay
as launched, and edited Python code needs a new launch. Each episode's record names the
policy that ran it. An optional `close()` of the policy is called when it is replaced.

`label`: `"success"` / `"failure"`, or a function of the stopped `EpisodeResult`
returning one (None: no verdict). The verdict, the policy's status (`infer_max_ms`,
`dropped`, `error`) and the metrics go to the evaluation dataset's
`meta/roboloom_episodes.jsonl`; `roboloom label [robot] --with policy <episode>
success|failure` sets it afterwards and `roboloom check-dataset --with policy` counts
them. A run that ended early (ESTOP, FAULT, a failed policy) is not saved; its outcome goes
to `meta/roboloom_aborted.jsonl` ([recording.md](recording.md), Mock only), so report it
next to the success rate. To count an evaluation, do not parse these files:
`roboloom results --with policy [--by policy object] [--csv results.csv]` counts by task,
policy (factory and kwargs) and field, always with the number of runs, and
`roboloom.recording.results.table(root)` / `tally(rows, by)` do it in Python (Mock only).
From the operator screen: press `y` / `n` on a stopped episode or type `save success` /
`save failure`. Conditions and causes go into `fields` ([recording.md](recording.md), Mock only).

By default inference is synchronous: no command is sent during `infer`; if it exceeds
`command_deadline_ms` the followers HOLD and wait (`inference: async` avoids the pause). Targets are clipped to `max_speed` and
checked by `FollowerSafety` as in teleoperation. LeRobot RTC is not supported. `InProcessSession.step(policy=fn)` is the in-process alternative
(see [in-process.md](in-process.md)).

## Checking on a recording

Before a new policy or hook runs on the robot, give it a recorded episode (Mock only):

```bash
uv run roboloom check-policy --experiment cup --dataset <dataset dir> --episode 3 --out outputs/check
```

```python
from roboloom.config import load_config
from roboloom.policy.offline import check_policy

cfg = load_config("rakuda2", options=["policy"], mock=True)
# policy=, policy_kwargs= as in Session.launch
result = check_policy(cfg, "/data/cup", episode=3)
print(result.describe())
error = abs(result.column("policy") - result.column("recorded"))  # [actions, joints]
```

- The rows pass the real policy controller: history, chunks, `hold`, hooks, interpolation,
  `max_speed`. No device is opened and no dataflow started. `FollowerSafety` does not run.
- Open loop: the policy's actions do not change the next observation. A small difference is
  not evidence of success on the robot; say so when you report it.
- The recorded action is the first command sent in the row. On a recording a policy drove with
  interpolation, the same policy still differs by about one action.
- Rows go by faster than on the robot. Hooks and policies must take the time from `ctx.t_ns` or
  `observation["timing"]`; what they read from `time.time()` is not the recording's.
- `rows.parquet`: one row per action with `row`, `t_s`, `chunk`, `infer_ms`, `policy`,
  `filtered` (after `hold` and hooks), `command`, `recorded`, `changed`, `intervention`.
- What hooks say and ask for (`ctx.notify`, `ctx.request`) is printed with its row and kept in
  `PolicyCheck.requests`; nothing is done.
- Hooks run for real and may write into the log directory of robot runs. The command lists them
  first; ask the user before running it when a hook writes logs, or give it another path.
- Refused: `inference: async`, and a dataset without the observed features or with other
  shapes or names. Exit code 1 when the policy or a hook fails during the episode.
- It uses the GPU the robot's policy uses: do not run it while a robot session is running.

## LeRobot checkpoints

Needs `uv add 'roboloom[policy]'` (+ `lerobot[diffusion]`, `lerobot[smolvla]`,
`lerobot[pi]` for those policies).

```yaml
factory: roboloom.policy.lerobot:load
kwargs:
  path: /path/to/project/outputs/train/act/checkpoints/last/pretrained_model   # or a Hub ID
  device: auto      # cuda if available
  mode: step        # step (select_action; use action_horizon: 1) or chunk (ACT-like only)
  rename: {}        # {checkpoint feature: this config's feature}
  # revision: main  # Hub revision
action_horizon: 1
```

Loading checks the checkpoint's `observation.state`, `observation.images.*`,
`observation.environment_state` and action size against this configuration and refuses
mismatches by name. ACT temporal ensembling works only with `mode: step`.

## Training with LeRobot

```bash
uv add 'roboloom[policy,train]'
uv run lerobot-train --dataset.repo_id=<repo_id> --dataset.root=<output from project root> \
  --policy.type=act --policy.device=cuda --policy.push_to_hub=false \
  --trackio.enable=false --output_dir=outputs/train/act
```

- Checkpoint: `<output_dir>/checkpoints/last/pretrained_model` → `path` (absolute); no `rename`
  needed for the same configuration.
- Path check on CPU in minutes: `--policy.device=cpu --steps=200 --batch_size=8`; offline:
  `--policy.pretrained_backbone_weights=null`.
- Check that a GPU is free (`labstatus` on the lab machines) before GPU work.

## Local hooks (mock only)

Use a hook of the policy node (`hooks:` in the policy controller's YAML) to check or change
the policy's commands in every action period, with a `step`. To act at the start, end, save or
discard of every episode, in collection too, or to refuse a start, use an
[episode hook](recording.md#episode-hooks-mock-only) instead (`hooks:` in `config.yaml`).
A policy may optionally return
`Sequence[Hook]` from `hooks()`, called after `bind`. A standalone hook factory works
with LeRobot/replay too. Writing policy contributions require this explicit claim:

```yaml
hooks:
  - from: policy
    writes: [follower.r_arm_grip, follower.l_arm_grip]
```

```python
from roboloom.hooks import Hook, HookSpec, Requirements, StepContext, EpisodeEnded


class GripperHook(Hook):
    def requirements(self) -> Requirements:
        return Requirements(
            observe=(
                "observation.state",
                "observation.images.digit_left",
                "observation.images.digit_right",
            ),
            writes=("follower.r_arm_grip", "follower.l_arm_grip"),
            on_error="hold",
        )

    def step(self, action, ctx: StepContext):
        # Read declared keys through ctx.observation; return an array or None.
        # ctx.chunk has id/position/length on policy steps and is None on teleop.
        return action

    def on_episode_ended(self, event: EpisodeEnded):
        # Finish video/log output here, on this hook's ordered event worker.
        pass
```

- `Requirements.sources` defaults to `(policy,)`; include teleop to support takeover.
  YAML `sources` may only narrow it; teleop requires the policy's `teleop:` controllers.
- Factory entry keys: `factory`, `kwargs`, `writes`, `sources`, `on_error`, `budget_ms`,
  `name`, `record`, `requests`. Exactly one of `factory` and `from`; at most one
  `from: policy` slot.
  All declared writes must fit inside the YAML limit; overlapping claims run in order.
- Hold substitution precedes hooks. Claimed held joints may be written; remove old
  gripper-not-in-hold guards and NaN embedding from adapters. Keep shape/finite and
  outside-writes entries unchanged. Interpolation, max_speed and FollowerSafety follow.
- Steps run locally and synchronously during episodes, once per queued action (policy)
  or after pickup/alignment (policy teleop), never on the pchip lookahead. `hooks:`
  of any other controller is refused. `ctx.names` is the follower slice during teleop.
- Observations are lazy, declared keys only, read-only arrays. Undeclared keys raise
  KeyError mentioning observe. No full image frame is built just because a hook exists.
- Error policies: fail (writing default), hold (only written entries), pass (observe-only
  default). Budget defaults to `500 / rate_hz` ms (teleop: half the measured input period);
  overruns count/warn only. V1 has no fallback or on_overrun. API = 1; newer refused.
- Each hook has one ordered event worker; its methods never overlap. Start barrier
  waits 60 s, ControlChanged/PolicyRestarted barriers up to budget_ms * 10 (by default
  5000 / rate_hz ms: 500 ms at 10 Hz), for step hooks only: all at the same time (no
  sum), each by its own budget. A handback is two events, so up to twice that. The policy
  node takes no command meanwhile: keep these handlers short. During a handback the
  screen still shows the leader as the driver, so `t` sends `policy` again, not a takeover:
  press it again when the driver has changed (ESTOP always works). EpisodeEnded is async,
  after orphaned inference waits (10 s cap). Next start queues behind it; a 60 s timeout
  refuses start. Event errors are logged and counted in `hook_errors`, not fatal.
  Shutdown drains 60 s then workers close when finished. Protect state shared with async
  infer using the policy's own lock (the hook lock does not serialize infer).
- Events: EpisodeStarted, EpisodeEnded (stopped/discarded/failed/estop/released/
  interrupted/shutdown), ControlChanged (takeover/handback), PolicyRestarted
  (handback/stale_recovered), ObservationStale. Base on_event routes to on_<kind>.
- Remote capabilities protocol 2 forwards lifecycle events only through RemoteEvents
  under the inference call lock. A handler that raises on the server is logged in the
  server's terminal, not counted in `hook_errors`. Server step_hooks refuse connect: local factory or
  backend: process. Older servers have no events. from: policy with writes, record
  or requests + server is refused at config load.
- Record `action.filtered` only for YAML writing claims; see [recording](recording.md).
- `ctx.notify(text, level="info"|"warn"|"error")` shows the operator a line (screen, `--plain`,
  and the bell when it is on); no permission needed. `ctx.request("teleop"|"stop", reason)`
  asks to hand over to the leader or to end the episode as at its time limit. It needs
  `requests: [teleop, stop]` in the hook's YAML entry, and `Requirements(requests=...)` makes
  a missing permission a refusal at load. The session decides with the operator's own checks
  (`teleop:` configured, no FAULT/ESTOP); anything the operator did later, ESTOP and the end
  of the episode win. The answer is on the screen and in `requests` of the episode's record.
  Calling both in every step is fine: a request counts once until the control changes. It does
  not change the step's action. `requests: [teleop]` with `teleop_sync` is refused at load
  (the leader's arms would move by motor with nobody at them): use `notify`, and the operator
  presses `t`. After a hook's takeover `t` hands back to the policy (it is a toggle).
  **Ask the user before you give a hook `requests: [teleop]` or `[stop]`**: it then acts
  during a robot run without anybody pressing a key. Outside `step`:
  `self.link.notify/request` (class derived from `Hook`). `check-policy` only prints them.
  `link` and `connect` are reserved names of `Hook` (roboloom calls `connect(link)` before
  `bind`): never use them for a device. A hook with its own `link` keeps it, unconnected,
  with a warning in the log; a `connect` of its own is called with the link.
- `ctx.note(score=0.8)` keeps up to 16 scalars; the last value of each is in the status and
  the episode's record, per hook (`controllers.<policy>.hooks`). To have a note in every
  row, declare it: `name: gate` and `record: {score: float32, open: int64}` add the columns
  `hook.gate.score`, `hook.gate.open` and `hook.gate.valid`. Declare only what the user
  wants kept: it changes the dataset's features, so the episodes need a new dataset. Note
  every declared value in every step (`valid` is 1 only then). `float32` takes numbers and
  booleans, `int64` whole numbers and booleans; anything else counts in `hook_errors` and
  leaves the action alone. Refused: `record` without `name`, a name used by two recording
  hooks, `from: policy` when the policy brings no hook or several with a `step`, or with
  `backend: server`.
  Report hooks as mock only, never hardware-verified. Effort feedback paths remain
  available for future extensions; do not resume paused bilateral work.
