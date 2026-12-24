# Recording and resuming

How episodes are saved or discarded, and what a saved dataset keeps. The recorder's keys are in [Recorder configuration](../reference/configuration/recorder.md#recorder) and the command in the [CLI](../reference/cli.md#record).

## Saving and discarding { #save-and-discard }

- An episode begins with `start` and stops with `stop`. A stopped episode is then saved with `save` or dropped with `discard`. `roboloom record` and `Session.record` save it after stopping ([Choosing which episodes to keep](#choosing-episodes)).
- `save` queues the stopped episode by default in a dora dataflow. With `background_save: false`, it waits for the dataset write to finish. `InProcessSession` always saves synchronously.
- An episode in which a controller fails (a policy raising, for example) or a follower latches FAULT or ESTOP is discarded. Its rows are gone; its outcome is kept in a file of its own ([Runs that ended early](#aborted-runs)).
- The Python calls are in [Session](../reference/python-api/session.md).

## Live view (Rerun) { #live-view }

<span class="status status--mock">Mock only</span> With the `viz` extra installed, the `viewer` option displays live observations, follower actions (`action.<follower>`), capture ages (`meta/<stream>/capture_age_ms`), and session events (`start`, `stop`, `save`, `discard`). Use it with `run`, `record`, or `infer`. The dataset name stays the same. [Installation](../get-started/installation.md)

```bash
uv run roboloom record <robot> --with digit,viewer --task "pick" --seconds 30
uv run roboloom infer <robot> --seconds 20 --with viewer
```

1. Start a run with `viewer` enabled. The node starts or reuses a Rerun server on the robot PC by default. In the interactive screen, select the `viewer` node to see the shareable URL (`url`) and localhost URL (`local_url`) in the Selected node details. With `--plain`, read them in `viewer.log` in the run's [log directory](../reference/configuration/index.md#logs) (`.roboloom/<robot>/logs/<dataset name>-<time>/`).
2. Open the shareable URL in a browser on the other machine. If the robot PC's hostname does not resolve there, set `public_host` in `nodes/viewer.yaml` to a hostname or IP that machine can reach, then start a new run. A firewall can block either the web viewer or the gRPC port.
3. For access over SSH or an IDE such as Orca, forward both ports to the same local numbers and open the localhost URL. The defaults are `9090` for the viewer page and `9876` for the data stream.

```bash
ssh -N -L 9090:127.0.0.1:9090 -L 9876:127.0.0.1:9876 <robot-host>
```

- If the page opens but reports `Failed to fetch`, check whether the gRPC server allows the page's origin (scheme, host, and port). A newly started server automatically allows the shareable URL's origin. Add any other page origins or glob patterns to `cors_allow_origins` in `nodes/viewer.yaml`.
- Set `open_browser: true` in `nodes/viewer.yaml` to open the web viewer on the robot PC's own screen.
- Scrub back on the `roboloom` timeline to review older images and scalar samples. Rerun drops older live data as it reaches its memory limits. Set `save` to keep a `.rrd` recording.
- The server stays up when the run ends so the browser can keep viewing and later runs can reuse it. A reused server keeps its original CORS settings. To apply new settings, stop the server before the next run. For a server the node started, run `kill -INT -- -12345` on the robot PC, replacing `12345` with the PID in `viewer.log` of the run that started the server (`Rerun web viewer (PID 12345): ...`). The leading minus signals the server's process group.

See [Viewer configuration](../reference/configuration/viewer.md) for keys, modes, entity paths, and status fields, and [Why the viewer is a separate node](../explanation/viewer.md) for the process and timeline design.

## Background saving { #background-saving }

<span class="status status--mock">Mock only</span> Checked with mock dataflows and synthetic frames. The default applies to `roboloom run`, `roboloom record` and Python `Session`.

```mermaid
sequenceDiagram
  participant O as Operator / Session
  participant R as Recorder
  participant S as Saver thread
  participant D as LeRobot dataset
  O->>R: start → record → stop
  O->>R: save
  R->>S: enqueue ready spool
  R-->>O: queued, recorder idle
  par Next episode
    O->>R: start (if below limit)
  and Background save
    S->>D: import and commit
    S-->>O: saved or error
  end
```

| Step | What happens |
| --- | --- |
| `start` → `stop` | The recorder stages the episode under `<dataset root>/roboloom_spool/<seq>/`. During recording it writes PNGs for 2D `uint8` images and `uint8` images with 3 or 4 channels, and `.npy` for other image arrays. `stop` finishes the image writes and writes the buffered non-image features to `rows.npz`. |
| `save` | Publishes `episode.json` with `ready: true` and returns once queued. One saver thread imports episodes in order using the save journal and removes each episode's spool directory after committing it. |
| Next `start` | Can follow immediately when the recorder and controllers are ready and the [start checks](#recorder-start-checks) pass. |
| Save failure | The dataset returns to its pre-save state and the episode stays ready in the spool. The recorder attempts to append the error and its UTC time to `episode.json` under `failures`. The error may arrive during the next recording. Later queued episodes continue saving. |
| `quit` / `Session.close()` | Discards the unfinished episode and waits for queued saves to finish. `Session.close()` reports `saving N queued episodes ...` when it finds saves still pending. |

Reopen the same dataset for recording to retry failed saves or recover after a recorder process dies. The recorder rolls back any interrupted dataset write, removes unfinished spool episodes (including stopped episodes that were never queued), and queues the accepted episodes for import. The startup warning gives the number queued and how many failed before. An episode that committed before the process died is kept once, even if spool cleanup was interrupted. This recovery also runs with `background_save: false`.

If a step fails after the commit receipt is written, the recorder reports the episode as saved and includes a warning about the error.

Before uploading or training, finish the session and check `roboloom check-dataset` for an `episode spool:` note. If there are ready or unfinished episodes, reopen the dataset for recording and quit to finish recovery, then check again. `--recover` repairs an interrupted dataset write only. See [Checking a dataset](check-and-train.md#check-dataset).

To save synchronously, set `background_save: false` in [nodes/recorder.yaml](../reference/configuration/recorder.md#recorder). This setting is also required with `streaming_encoding: true`.

### Recorder start checks { #recorder-start-checks }

<span class="status status--mock">Mock only</span> The dora recorder checks these limits before starting an episode.

| Start is refused when | How to proceed |
| --- | --- |
| The dataset's filesystem has less than `min_free_gb` free (default `10` GB) | Free space on that filesystem. `wait_ready()` can continue as soon as the recorder reports enough space. After a direct `start` refusal, retry `start`. Set `min_free_gb: 0` to disable this limit. |
| `pending_saves` reaches `max_pending_saves`, including the active background save | Wait for a save to finish and retry `start`. |
| Two or more consecutive saves accepted during this run failed | `wait_ready()` raises immediately when it sees this limit. Fix the cause and restart recording into the same dataset to retry kept episodes. The count covers synchronous saves and background saves with a `save_id`. A successful save in this count clears it. Startup retries report their results separately. |
| What an input or sensor returns differs from what it declares (`frame()` against `features()`: a missing or extra column, another dtype or shape) or its `frame()` raises an exception, so the episode could not be saved | The message names the node and the column, or the exception. Correct the class and restart. A source that has sent no sample yet is checked with the values it records meanwhile (`frame(None)`), and the message says so: wait for its first sample and retry `start`, or correct those values. This check comes after `start` has reached the followers and the policy, so at every attempt the policy may run, and the arm may move, for a moment before both are stopped. |

### Checking on hardware { #checking-on-hardware }

<span class="status status--mock">Mock only</span> Run these checks from a [roboloom checkout](../contribution/index.md). Use a configured Rakuda2 with RealSense and keep `background_save: true`. To include DIGIT, pass `--with gravity,digit` if you normally use `gravity`. List all the options you want because `--with` replaces the defaults. Use a dedicated test dataset. The default is `datasets/rakuda2-bgsave-check`, and `--root` selects a different directory.

```bash
uv run python scripts/check_background_save.py compare rakuda2 --seconds 30 --episodes 5
uv run python scripts/check_background_save.py limit rakuda2 --seconds 1
uv run python scripts/check_background_save.py crash rakuda2 --seconds 20
```

Align the leader with the follower before each episode. Keep them aligned between episodes because the script attempts the next Start as soon as allowed by the check. For `compare`, use similar movements in both groups.

| Check | Procedure and approximate recording time |
| --- | --- |
| `compare` | Record five episodes after draining the save queue before each Start, then five with an immediate Start after Save. Allow five minutes for recording plus startup and save time. |
| `limit` | Record one-second episodes back to back and try Start at the queue limit. After a refusal, drain the queue and record and save one more episode. Allow up to `max_pending_saves + 3` seconds for recording, plus command and save time. |
| `crash` | Record for 20 seconds, then send `SIGKILL` only to the recorder while a save is pending. The script closes the dataflow and reopens the same dataset to verify recovery. Allow time for confirmation, restart and saving. |

For `crash`, support the leader and follower arms before confirming and keep them supported through shutdown and restart. Recording stops before the kill. Dora and the other nodes may keep running until the script closes the dataflow. On orderly shutdown, the follower stops and can keep holding in position mode. Current-mode joints can lose holding force when their device closes or its watchdog fires.

| Result or metric | What to check |
| --- | --- |
| Missing rates | Compare `missing_rate` per source and `action_missing_rate` per follower. `compare` warns if an overlap mean increases by more than 0.01 or crosses the configured quality limit. |
| Timing | Compare recording `queue_ms` and `latency_ms` p99 and max, and `control_interval_ms` max per follower. Review queue and latency values for slowdowns. The control interval is also checked against the configured quality limit. |
| `PASS` | The check observed the expected behavior, and the dataset passed validation. |
| `WARN` | `compare` could not confirm overlap around Start, or metrics crossed a comparison or quality limit. |
| `SKIP` | The queue did not reach the limit, the save completed before the crash could be induced, or the operator declined the kill. To reproduce more save load, try a longer duration or add sensors. |
| `FAIL` | A command, save, dataset check, or recovery check failed. |

The script prints the path to `background-save-result.json` in the session's log directory next to the robot's other logs (`.roboloom/<robot>/logs/bgsave-check-<time>/`; `recovery/` under it holds the restarted run of `crash`). Keep the JSON with the hardware results. It contains the arguments, roboloom version, timeline, per-episode metrics and verdict.

**Operator screen checklist.** Use a [test experiment](../reference/configuration/index.md#experiments) with its own `dataset.root`, then run:

```bash
uv run roboloom run rakuda2 --experiment ./bgsave-screen.yaml
```

- Align the leader. Record an episode, select Stop and then Save, and check that the recorder row shows `saving 1 queued`. With space in the queue, Start works immediately.
- With `max_pending_saves` queued, try Start and check for `N episodes are waiting to be saved (max_pending_saves M); wait, then retry start`.
- Check that `saved dataset episode N '...'` appears in the log after a queued save completes.
- Quit with a queued save and confirm that saving finishes before the screen closes. Check the test dataset after exit.
- If a save fails, check that the screen reports `episode #<n> '...' was not saved (<cause>); kept in <path>, retried the next time the dataset is opened for recording` as an error.

## Resuming { #resuming }

You can append further episodes to the same dataset. On resume, FPS and feature compatibility are checked. Give an option that changes the recorded features a `dataset`, so it gets a dataset of its own ([Launch options](../reference/configuration/index.md#launch-options)).

A dataset created by an earlier version from a decimal `dataset_fps` has `"fps": 15.0` in `meta/info.json`, and LeRobot cannot save its videos. The recorder refuses to append videos to it and shows the edit to make (`"fps": 15`). A dataset without videos is appended to as before.

## What happens to a saved episode { #saved-episodes }

- A completed save closes the episode's files. Once reported as saved, the episode stays readable even if the process is killed afterwards.
- So the rows, the episode metadata and each video are one file per episode (the layout LeRobot produces when `resume` is called for every episode). To merge the files before uploading to the Hub, use LeRobot's aggregation tools.
- When a save fails (for example the disk is full), the dataset is put back as it was before the save. [Background saving](#background-saving) keeps the failed episode in the spool. A failed synchronous write drops the episode.
- When a process stops during a dataset write, the save journal rolls back the partial write when recording resumes or with `check-dataset --recover`. [Background saving](#background-saving) reimports accepted spool episodes when recording resumes.
- A video that is not as long as the episode's rows (for example a frame could not be written) counts as a failed save.
- This covers a process that dies. It does not cover a power loss (LeRobot does not sync its files to the disk).

## Dataset metadata { #metadata }

`meta/roboloom.json` keeps the roboloom version that created the dataset, the unit of every entry of `action` and `observation.state`, and, for every run that saved an episode, its options and configuration (`meta/roboloom_config/<name>.json`, the nodes' values as loaded). Files a node file points to (gravity models, tuning, calibration) are not copied.

When a run overrides the policy factory or kwargs, `sessions[].policy` contains the explicit `factory` and/or `kwargs` overrides. The configuration snapshot holds the values from the configuration files, the experiment file and [`--set`](../reference/cli.md#set). <span class="status status--mock">Mock only</span>

A dataset made with [`roboloom delete-episodes`](check-and-train.md#delete-episodes) has an `edited` list, one entry per deletion: `date`, `removed_episodes` (as the dataset it was made from numbered them), `reason`, `by` (the roboloom version) and `source` (that dataset's directory name). <span class="status status--mock">Mock only</span>

## Episode records { #episode-records }

After the dataset write succeeds, the recorder attempts to append one line (JSON) to `meta/roboloom_episodes.jsonl`. The dataset commit can survive an interrupted or failed append to this file.

| Key | Content |
| --- | --- |
| `episode` | The episode's index in the dataset |
| `saved` | When it was saved |
| `task`, `frames` | The task and the number of rows |
| `metrics` | The recorder's metrics (missing rates, the share of valid actions, the control interval) |
| `controllers` | What each controller reported when `save` was requested. For a policy: `infer_ms` and `infer_max_ms` (inference time), `dropped` (the steps asynchronous inference dropped as late), `error` (also when a [policy server](../policy/remote.md#restart) was gone at that moment), `hook_errors` and `hook_error` (hooks), `log` (the node's log file, after an error), and so on |
| `controllers.<controller>.policy` | The loaded policy's factory, kwargs and file metadata, or the policy server's connection settings. Includes the optional `describe` output or `describe_error`. [Recorded policy metadata](../policy/run.md#policy-metadata) <span class="status status--mock">Mock only</span> |
| `controllers.<controller>.hooks` | What each hook did in the episode, by its name: `changed` (periods in which it changed the action), `errors`, `over`, `max_ms`, `last_error` and `notes` (the last value of each `ctx.note`). They come from the policy node's last status, sent when the episode ends. If `save` comes sooner (the node is still inferring) or the run is cut short, the last 250 ms or so can be missing; an error in `on_episode_ended` can be missing, too. [Values in every row](../policy/hooks.md#record) are declared in the YAML <span class="status status--mock">Mock only</span> |
| `label`, `note` | The evaluation verdict (`success` or `failure`; `null` when none was given) and a note |
| `fields` | Named values given with the episode, such as `{"object": "cup", "cause": "slip"}` ([Conditions and causes](../policy/evaluation.md#fields)). They include the `fields` of the [experiment file](../reference/configuration/index.md#experiments) and those [episode hooks](episode-hooks.md#record) added. Where two name the same field, the one given with the save wins over the hook's, and the hook's over the experiment's. Absent when there are none <span class="status status--mock">Mock only</span> |
| `requests` | What hooks asked for with [`request`](../policy/hooks.md#requests), in order: `t_s` (seconds since the start), `hook`, `command` (`teleop` or `stop`), `reason`, `accepted` and `refused` (why not, or an empty text). Absent without any <span class="status status--mock">Mock only</span> |

- A verdict is given when saving: `save(label=...)` and `record(..., label=...)` in Python ([Recording an evaluation's verdicts](../policy/evaluation.md#labels)), `save success` or `save failure` in the operator screen's command box or the `--plain` line input, `roboloom session save success` from another terminal.
- To set or change it afterwards, use `roboloom label [robot] <episode> success|failure` ([CLI](../reference/cli.md#label)). It also sets the note and `fields`. It appends a line with `episode`, `label`, `labelled` (when), and the `note` and `fields` if there are any. The line holds the complete verdict, note and fields after the change, also when only one of them changed. Reading merges the lines of an episode, later ones winning. No line is ever rewritten. A value that an [episode hook](episode-hooks.md#record) records after the save is appended in the same way, but `labelled` stays as it was: the line has it only if somebody had labelled the episode before.
- `roboloom check-dataset` counts the verdicts.
- LeRobot does not read this file; training is unaffected. An episode whose save failed, or that was discarded, has no line. [Runs that ended early](#aborted-runs) are in another file.
- From Python, `roboloom.recording.episodes.read(...)` reads it ([Python API: recording](../reference/python-api/recording.md)). An example that picks the episodes to train on is in [Leaving out bad episodes](check-and-train.md#excluding-episodes).

## Runs that ended early { #aborted-runs }

<span class="status status--mock">Mock only</span> A run cut short by ESTOP, FAULT or a failure is discarded, and its outcome is appended as one line (JSON) to `meta/roboloom_aborted.jsonl`. An evaluation can then count it as a run that did not succeed. The file appears with the first such run.

| Key | Content |
| --- | --- |
| `aborted` | When the run was discarded |
| `ended` | What ended it (next table) |
| `node`, `reason` | The node it happened at (empty when unknown) and the message, cut to 1024 bytes |
| `task`, `frames` | The task and the number of rows that were dropped |
| `controllers` | What each controller reported when the run was discarded, with the same keys as in [Episode records](#episode-records) |
| `fields` | The `fields` of the [experiment file](../reference/configuration/index.md#experiments), those [episode hooks](episode-hooks.md#record) added before the discard, and the values given as `record(..., fields={...})`; a later one of these wins. A function given as `fields` is not called. Absent when there are none |
| `requests` | What hooks asked for before the end, as in [Episode records](#episode-records). Absent without any |

| `ended` | When |
| --- | --- |
| `estop` | ESTOP from the operator screen, another terminal or Python, or a follower that latched it |
| `fault` | A follower latched FAULT |
| `policy` | The policy raised after its first action, or stopped on its own |
| `controller` | Another controller failed |
| `node` | A node exited, or a follower went silent |
| `interrupt` | Ctrl-C with `--plain` or in Python, or the torque was released during the run |

- `roboloom record`, `roboloom infer` with a task and `Session.record` write it. With your own `start` and `stop`, call `Session.discard(aborted={"ended": "fault", "reason": "..."})`.
- Not counted: an episode the operator discards or `keep` rejects, quitting, an error raised by `on_tick`, a start the policy refused (by raising before its first action, for example), and ESTOP or Ctrl-C after the run had ended (at the `--confirm` prompt, for example).
- Nothing can be written when the recorder or the whole dataflow has stopped, or the launching process was killed. Manually started episodes of `roboloom run` and episodes lost while saving are not covered either.
- A line has no `episode`: the run has no number in the dataset, and the episode numbers and `meta/roboloom_episodes.jsonl` stay as they are. LeRobot does not read the file.
- `roboloom check-dataset` counts the lines: `aborted: 2 runs ended early and were not saved (1 estop, 1 policy)`. To leave a run out, delete its line.
- From Python, `roboloom.recording.episodes.read_aborted(...)` returns them ([Python API: recording](../reference/python-api/recording.md)).

## Choosing which episodes to keep { #choosing-episodes }

- `record` calls `keep(result)` after stopping and before saving.
  - If it returns `False`, the episode is discarded.
- What `result` contains:
  - `metrics`: recorder metrics. Missing rate, valid action rate, control period distribution.
  - `warnings`: items that exceeded quality limits. `result.ok` is true when there are none.
- Quality limits can be changed in `quality` of `nodes/recorder.yaml` ([Quality limits](../reference/configuration/recorder.md#quality)).
  - `max_missing_rate` (default 0.05)
  - `min_action_valid_rate` (default 0.9)
  - `max_interval_ms` (default 100)
- `control_interval_ms` and `action_missing_rate` (the share of rows without a command) are per follower, and warnings name the follower.
- `roboloom record` and `infer` save without asking by default. The operator screen then keeps the warnings of the last saved episode on the screen until the next save ([Operator screen](../reference/operator-screen.md#record-and-infer)). <span class="status status--mock">Mock only</span>

```python
ok = s.record("pick up the cup", 30, keep=lambda ep: ep.ok)
```
