# Recording and datasets

With the `record` extra, episodes are saved as **LeRobotDataset** (format v3.0; `lerobot>=0.6.1,<0.8`) at
`output` (relative to `config.yaml`) under `repo_id`, both suffixed by enabled options'
`dataset` names. `task` is stored in every frame and works as the language instruction.

## Features

| Feature | Content |
| --- | --- |
| `observation.state` | every follower's joint positions, joined in configuration order; `names` are `<follower>.<joint>` |
| `observation.effort` | followers with `record_effort: true`; units must not mix (N·m vs mA is refused) |
| `observation.images.<sensor>` | camera/tactile images, HWC uint8 RGB (stored as video) |
| `observation.<input>` | each input's reading: a leader's joint positions (`observation.leader`, joint names without prefix) or a pose input's 10 fields (`x`…`qw`, `gripper`, `tracking`, `engaged`) |
| `observation.meta.<node>.valid/capture_age_ms/ready_age_ms` (float32), `seq/capture_ns/ready_ns/receive_ns` (int64) | per recorded node (inputs, followers, sensors): sample used in this row, its ages, sequence number, timestamps |
| `action` | first command each follower sent in the row's interval, same order as state |
| `action.valid` | 1 when every follower sent a command in that row |
| `action.clamped` | 1 when any follower clipped its command to `max_speed` |
| `action.meta.<follower>.valid/clamped/seq/sent_ns` | per-follower details |

- Rows without a command hold the follower's kept target (not zeros). LeRobot training
  ignores `action.valid`; filter by it yourself if you only want valid rows.
- A sample older than `recorder.max_age_ms.<node>` is missing: `observation.meta.<node>.valid` 0, `seq` -1,
  and the value repeats that node's last valid sample (zeros only before its first one).
  Every input, follower and sensor needs an entry; entries for nodes not in the configuration
  (and misspelled names) are ignored.
- Missing observations are the last valid value plus validity flags. Timestamps distinguish capture,
  availability, reception and sending (monotonic clock).
- A row is final once every follower's commands passed its interval or after `grace_ms`
  (500 ms).

## Quality warnings

`recorder.quality` in `nodes/recorder.yaml`:

| Key | Default |
| --- | --- |
| `max_missing_rate` | 0.05 |
| `min_action_valid_rate` | 0.9 |
| `max_interval_ms` | 100 |

Results (`EpisodeResult.metrics`, `.warnings`) report missing rate, valid action rate and
per-follower control intervals. Use `keep=lambda ep: ep.ok` to drop warned episodes.
The operator screen keeps the last saved episode's warnings in its banner until the next
save: `last episode: digit_left: 6% of rows missing (limit 5%)`, or `last 3 episodes: ...`
when they repeat (Mock only).

## Appending and resuming

New episodes append to the same dataset across runs. On resume, FPS and features are
checked; a mismatch is refused. **Do not delete data to get around it** – change `output`,
or give the option that changed the features a `dataset` name. The same holds for the
video codec: without `video_codec` the saved videos' codec is reused, and a different
explicit one is refused ([configuration](configuration.md#video-codec)).

## Background saving

**Mock only.** In the dora dataflow (`roboloom run`, `roboloom record`, `Session`),
these keys go in `nodes/recorder.yaml`. The Rakuda2 and PiPER templates set
`background_save` and `max_pending_saves`.

```yaml
background_save: true
max_pending_saves: 2
min_free_gb: 10
streaming_encoding: false
```

- `background_save` defaults to `true`. Set it to `false` for synchronous saves
  (`save` waits, `start` is refused during `saving`). `streaming_encoding: true`
  requires `background_save: false` because its encoder holds one episode.
  `InProcessSession` always saves synchronously.
- During recording the recorder stages images under `<dataset root>/roboloom_spool/<seq>/`
  as PNG (2D or 3-/4-channel `uint8`) or `.npy` (other arrays). `stop` writes the other
  features to `rows.npz`. `save` publishes `episode.json` with `ready: true` and returns
  once queued. One saver thread imports episodes in order using the save journal and
  removes their spool directories after commit.
- `max_pending_saves` is an integer ≥ 1 (default `2`) and counts the active save too.
  Below the limit, `start` can follow a queued `save` as soon as ready. At the limit
  `start` reports `N episodes are waiting to be saved (max_pending_saves M); wait, then retry start`.
  The recorder status includes `pending_saves` and `max_pending_saves`. The screen
  shows `saving N queued` and logs acceptance and completion separately.
- The dora recorder refuses `start` below `min_free_gb` (default `10` GB, `0`
  disables the limit). Its status shows `free_gb` and `min_free_gb`.
- It also refuses `start` when `frame()` of an input or sensor differs from its
  `features()` (columns, dtype, shape) or raises: the episode could not be saved. A
  source that has sent no sample yet is checked with `frame(None)`, and the message says
  so: wait for its first sample and retry, or correct the class. The followers and the
  policy have received `start` by then: at every attempt they may move for a moment
  before they are stopped. See [extending.md](extending.md).
- Two consecutive failed saves accepted during this run block `start`. The status
  shows `failed_saves` and `last_save_error`. The streak covers synchronous saves
  and background saves with a `save_id`. A successful save in the streak clears
  it. Startup retries report their results separately.
- On a write failure the dataset returns to the preceding saved state. A failed
  background episode stays ready in the spool, and its error report includes the
  path in `kept`. The recorder attempts to append each error and UTC time to
  `episode.json` under `failures`. A failed synchronous write drops its episode.
  Background errors arrive later and subsequent queued saves continue.
  An error after the commit receipt is written appears as a warning on the saved
  episode's completion report.
  `quit` and `Session.close()` wait for the queue. `roboloom record --plain` prints
  the final results after waiting. In the operator screen, read the results in Logs.
- After fixing a save failure or after the recorder process dies, reopen the same
  dataset for recording. The recorder
  rolls back an interrupted write, removes unfinished spool episodes, and imports
  accepted episodes that had yet to commit. A warning gives the count for import
  and how many failed before.
  Startup recovery also runs with `background_save: false`.
- Before upload or training, finish the session and check `roboloom check-dataset`
  for the `episode spool:` note. If ready or unfinished episodes remain, reopen for
  recording, allow the recorder to finish, and recheck. `--recover` rolls back an
  interrupted dataset write. The failed-episode note gives the count and most
  recent recorded error. To drop an individual retained episode, end the session
  and remove its `roboloom_spool/<seq>` directory.

## What a completed save guarantees

- A completed save closes the episode's files. Once reported as saved, the episode
  stays readable across process exit.
- In Python, use `save(wait=True)` to wait for one write, or `wait_saves()` to
  collect all outstanding results. See [python-api.md](python-api.md#fine-grained-control).
- `meta/roboloom.json` holds the roboloom version, the unit of each `action` /
  `observation.state` entry, and each recording run's options and configuration
  (`meta/roboloom_config/`). A run with an explicit policy override has the overridden
  `factory` or `kwargs` keys in `sessions[].policy` (Mock only).
- After a dataset commit the recorder attempts to append one JSON line to
  `meta/roboloom_episodes.jsonl`: `episode`,
  `saved`, `task`, `frames`, `metrics`, `controllers` (each controller's status when
  `save` was requested: a policy's `infer_max_ms`, `dropped`, `error`, `hooks`), `label` (`success` /
  `failure` / null), `note`, `fields` and `requests` (what hooks asked for with
  `ctx.request`: `t_s`, `hook`, `command`, `reason`, `accepted`, `refused`; absent without any,
  Mock only). Set the verdict when saving (`save(label=...)`,
  `record(..., label=...)`, typed `save success`) or afterwards with
  `roboloom label [robot] <episode|last> success|failure` (appends a line; later lines win;
  in Python `episodes.label(root, episodes.last(root), "success")`).
  Read it with `roboloom.recording.episodes.read(root)`; LeRobot ignores the file.
- `fields` (Mock only) are named values such as the object or the cause of a failure:
  `save(fields={"object": "cup", "distance_cm": 5})`, `record(..., fields=...)`, typed
  `save failure cause=slip object="red cup"`, or afterwards
  `roboloom label [robot] 3 --field cause=slip` (`cause=` removes it). For values that hold
  for a whole experiment, or that the operator picks from a list when saving, use `fields`
  and `field_choices` in the experiment file
  ([configuration.md](configuration.md#experiment-files)). Values are text,
  finite numbers or booleans; typed ones are text. Names have no `=` and at most 64
  characters, all fields together at most 2048 bytes as JSON; anything else is refused
  before saving. The key is absent when no field was given. An annotation line always
  holds the complete verdict, note and fields. `labelled` is when a person last gave any of
  them after the save; a value an episode hook adds late does not set it.
- A run that ended early (ESTOP, FAULT, a failed policy, controller or node, Ctrl-C) is
  discarded, and its outcome is appended to **another file**, `meta/roboloom_aborted.jsonl`
  (Mock only): `aborted` (when), `ended` (`estop` / `fault` / `policy` / `controller` /
  `node` / `interrupt`), `node`, `reason`, `task`, `frames`, `controllers`, `fields` and
  `requests`. It
  has no `episode`: the run has no index in the dataset. `roboloom record`, `infer` with a
  task and `Session.record` write it. An episode the operator discards or `keep` rejects,
  quitting, an error of `on_tick` and a policy that refused the start (raised before its
  first action) write nothing. Not covered: episodes of `roboloom
  run`, a recorder or dataflow that died, an episode lost while saving. Read it with
  `roboloom.recording.episodes.read_aborted(root)`, and give its count next to a success
  rate.
- `controllers.<controller>.policy` contains the effective local factory, kwargs and
  their sources, existing argument paths with sizes and modification times, and any
  optional `describe()` output or error. A remote policy records the server settings
  and description when available. File metadata is bounded and does not hash contents
  (Mock only).
- `roboloom check-dataset [robot|dataset dir]` reads a dataset only and lists what is
  broken (exit code 1), the share of rows whose `valid` is 0 and the counts of verdicts and
  of runs that ended early. Run it before training and after a crash. **Do not repair a dataset by editing its files.**
- To delete episodes, use `roboloom delete-episodes [robot|dataset dir] 2 5 --output DIR
  --reason "..."` (Mock only), not `lerobot-edit-dataset`: LeRobot's tool loses the verdicts,
  notes and policy records. It writes a new dataset and leaves the source as it is; the kept
  episodes are numbered from 0 again, so tables and logs that name episodes by index are out
  of date (it prints old -> new). `meta/roboloom.json` gets an `edited` entry. In Python:
  `roboloom.recording.edit.delete_episodes(source, [2, 5], output, reason=None)`. Do not swap
  the directories or remove the old one without asking the user.

## Training

```bash
uv add 'roboloom[policy,train]'
uv run lerobot-train \
  --dataset.repo_id=local/rakuda2-digit \
  --dataset.root=.roboloom/rakuda2/datasets/rakuda2-digit \
  --policy.type=act --policy.device=cuda --policy.push_to_hub=false \
  --trackio.enable=false --output_dir=outputs/train/act_rakuda2
```

`--dataset.repo_id` = the configuration's `repo_id` (with option suffixes);
`--dataset.root` = its `output` seen from the project root. See [policy.md](policy.md).

## Episode hooks (mock only)

For a signal, a notification, conditions in the record or a check before the start, in
collection and inference alike: a class named in `nodes/hooks.yaml`
([configuration.md](configuration.md#episode-hooks-mock-only)). It runs in its own process and
gets no images, observations or commands: to check or change a policy's commands, use a
[hook of the policy node](policy.md#local-hooks-mock-only).

```python
# .roboloom/<robot>/bench.py
from pathlib import Path

from roboloom.hooks import EpisodeSaved, EpisodeStarting, Hook


class Bench(Hook):
    def __init__(self, notice: str):
        self.notice = Path(notice)

    # called only with `check_start: true` in the YAML
    def check_start(self, event: EpisodeStarting) -> str | None:
        if self.notice.exists():
            return "the bench is blocked"  # the start is refused with this reason
        self.link.record(bench="free")  # into `fields` of the episode's record
        return None

    def on_episode_saved(self, event: EpisodeSaved) -> None:
        self.link.notify(f"episode {event.episode_index}: {event.frames} rows")
```

- Order: `episode_started`, `episode_ended`, then exactly one of `episode_saved`
  (`episode_index`, `frames`, `label`, `metrics`, `warnings`), `episode_save_failed`
  (`error`, `kept`), `episode_discarded` (`reason`, `node`, `error`). With background saving
  `episode_saved` can come after the next start: compare `episode_id`.
- `reason`: the `ended` of a run that ended early (`estop`, `fault`, `policy`, `controller`,
  `node`, `interrupt`), else `discarded` or `shutdown`.
- `check_start` that raises or takes longer than `timeout_s` refuses the start. `event.status`
  has every node's status fields. A newer command cancels a start that waits.
- The dataset keeps a copy of `nodes/hooks.yaml`: read tokens and webhook URLs from
  environment variables, not from `kwargs`.
- `link.notify(text, level="info")` tells the operator (and rings with `bell: true`).
  `link.request("stop", reason)` ends the running episode as at its time limit, with
  `requests: [stop]` in the YAML entry; `teleop` only makes sense with a policy
  ([policy.md](policy.md#local-hooks-mock-only)).
- `link.record(name=value)` belongs to the episode of the event being handled. Values given
  with the save win over the same names. 2048 bytes per episode, with the experiment's `fields`:
  values are kept one by one in their order, a note names those that do not fit; `name=None`
  takes one back. A discarded episode has none.
- Handler errors never stop an episode: `hooks.log`, and `errors`/`last_error` in the node's
  status. The hooks have 10 s after the last episode.
- `InProcessSession` refuses a configuration with `hooks:`.

## Hook changes (mock only)

`action.filtered`: float32 [1], present only when a policy's YAML hooks list includes
an entry with nonempty writes (factory or from: policy); a subclass of the policy
controller (`type: module:Class`) counts too, but datasets it recorded with v0.2.4 or
older lack the column and cannot be appended to. Schema selection uses YAML
alone; the recorder never imports the hook. All valid sent commands/followers in a row
are ORed, even when the first command was unchanged. The flag reflects hook changes
before interpolation/speed/safety limits; policy teleop carries it too. No writing
claims means no column. Preserve dataset schema compatibility; choose another output
and repo_id for a different feature layout rather than silently appending.
Controller status adds hook_ms, hook_max_ms, hook_errors (step errors, barrier failures and
event handler exceptions), hook_error (last text per hook), hook_over, filtered, and log (the
node's log file) after an error; `hooks` has changed/errors/over/max_ms/last_error/notes per
hook name, and is in the episode's record (`controllers.<policy>.hooks`; from the last
status, so the final 250 ms or so of a run can be missing when `save` comes before the
policy node has reported the end). The same is
logged at end in `<policy controller>.log`. EpisodeEnded.filtered_steps counts
periods changed by the chain. See [policy](policy.md#local-hooks-mock-only).

`hook.<name>.<note>` (float32 or int64) and `hook.<name>.valid` (float32), each [1], exist
only for notes declared in the YAML (`hooks[].record`). A row has what the hook noted in the
step whose command the row records as `action`. `valid` is 0 when that step did not note
every declared value; the values then repeat the episode's last ones (0 before the first).
Filter on `valid` before using them.

## Live view (Rerun)

Mock only. Requires the `viz` extra and the `viewer` option (or top-level `viewer:` key).
See [configuration.md](configuration.md#live-viewer) for keys and targets.

```bash
uv run roboloom record rakuda2 --with digit,viewer --task "pick" --seconds 30
uv run roboloom infer rakuda2 --seconds 20 --with viewer
```

- The robot PC starts or reuses the Rerun server by default. In the interactive screen,
  select the `viewer` node to see the shareable URL (`url`) and localhost URL (`local_url`)
  in the Selected node details. With `--plain`, read them in `viewer.log` in the run's log
  directory (`.roboloom/<robot>/logs/<dataset>-<time>/`).
- Open the shareable URL on the viewing machine. If the robot PC's hostname does not resolve,
  set `public_host` to a hostname or IP the viewing machine can reach. A firewall can block
  either port. For SSH or Orca port forwarding, forward both `9090` (HTTP) and `9876` (gRPC)
  to the same local ports and open the localhost URL.
- If the page opens but reports `Failed to fetch`, check the gRPC server's CORS settings.
  A new server allows the shareable URL's origin. Add other page origins or glob patterns
  to `cors_allow_origins`. A reused server keeps its original CORS settings, so stop it
  before the next run to apply changes.
- Set `open_browser: true` to open the web viewer on the robot PC. The server stays up
  after the run. To stop it, replace `12345` in `kill -INT -- -12345` with the PID in
  `viewer.log` of the run that started it. The leading minus addresses the process group.
- Move back on the `roboloom` timeline to review earlier frames and scalars retained
  within Rerun's memory limits. Set `save` to write a `.rrd` file for later review.
- Logged entities:
  - `observation.images.<sensor>`: temporal images on `roboloom`. Repeated static writes
    froze the live web viewer at 10 Hz.
  - `observation.state`, `observation.leader`, `observation.effort`: scalars with history
    on the `roboloom` timeline.
  - `action.<follower>` (e.g. `action.follower`): per-follower scalars with history,
    logged only when every follower sent a valid action of matching joint count.
  - `meta/<stream>/capture_age_ms`: per-stream capture age in ms; `session/events`: text
    log of `start`/`stop`/`save`/`discard`.
