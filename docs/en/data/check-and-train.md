# Checking and training

How to check a recorded dataset before training, leave out episodes you do not want, and train with LeRobot.

## Checking a dataset { #check-dataset }

`roboloom check-dataset [robot]` checks a dataset by reading it only ([CLI](../reference/cli.md#check-dataset)). Name a robot (with `--with` / `--without` as recorded) or a dataset directory.

```bash
uv run roboloom check-dataset --with policy
```

| Output | Content |
| --- | --- |
| Summary | Episodes, rows, fps, robot, the roboloom version that recorded it, file counts; with episode records, the verdict counts (`labels: 7 success, 3 failure, ...`) |
| `problems` | What is broken: unreadable files, counts that disagree between `info.json` and the episode metadata, episode indices with gaps, missing videos and videos that do not match their rows, a half-written episode |
| `notes` | What to know before training: the share of rows that are 0, per `*.valid` column; the share of rows whose `action` is all zeros (recorded before rows without a command kept the held target) |
| `episode spool:` (in `notes`) | Counts ready and unfinished episodes still in the [spool](recording.md#background-saving) <span class="status status--mock">Mock only</span> |
| `episodes failed to save and are kept in roboloom_spool` (in `notes`) | Counts retained episodes with recorded save failures and shows the latest error. Reopen the dataset for recording to retry. To drop one, end the recording session and delete its `roboloom_spool/<seq>` directory <span class="status status--mock">Mock only</span> |

- With `problems`, the command exits with code 1.
- If a dataset write was interrupted, `--recover` rolls it back before checking. Reopening the dataset for recording also rolls it back and processes any remaining spool episodes ([What happens to a saved episode](recording.md#saved-episodes)).
- <span class="status status--mock">Mock only</span> Before upload or training, finish the recording session and check for an `episode spool:` note even when `problems: none` appears. If there are spool episodes, reopen the dataset for recording, let the recorder finish, then check again.
- What `valid` means is in [Validity flags](format.md#valid); the values of rows that are 0 are in [Missing data](format.md#missing-data).

## Leaving out bad episodes { #excluding-episodes }

The per-episode metrics ([Episode records](recording.md#episode-records)) tell which episodes to train on.

```python
from roboloom.recording import episodes

records = episodes.read(".roboloom/rakuda2/datasets/rakuda2")
keep = [
    index
    for index, record in sorted(records.items())
    if record.get("metrics", {}).get("action_valid_rate", 0) >= 0.9
]
print(keep)
```

Pass the indices to `lerobot-train` as `--dataset.episodes`, and it trains on those episodes only.

```bash
uv run lerobot-train \
  --dataset.repo_id=local/rakuda2 \
  --dataset.root=.roboloom/rakuda2/datasets/rakuda2 \
  --dataset.episodes='[0, 1, 3, 4]' \
  --policy.type=act --policy.device=cuda --policy.push_to_hub=false \
  --trackio.enable=false \
  --output_dir=outputs/train/act_rakuda2
```

- `--dataset.episodes` selects rows only. The normalization statistics stay those of the whole dataset (`meta/stats.json`). When the left-out episodes hold outlying values, make a dataset without them instead ([Deleting episodes](#delete-episodes)).
- To recompute the statistics of a whole dataset, use LeRobot's `lerobot-edit-dataset`, which the extras `record` and `train` install. It was checked on a mock dataset with LeRobot 0.7.0. <span class="status status--mock">Mock only</span>

    ```bash
    uv run lerobot-edit-dataset --repo_id local/rakuda2 \
      --root .roboloom/rakuda2/datasets/rakuda2 \
      --new_repo_id local/rakuda2-stats \
      --new_root .roboloom/rakuda2/datasets/rakuda2-stats \
      --operation.type recompute_stats
    ```

    - `--repo_id` is required even with `--root`.
    - The result goes to `--new_root`, as a copy of the dataset. Without `--new_root` it goes under `~/.cache/huggingface/lerobot/`, not into the project.
    - A directory that exists at `--new_root` is moved to `<name>_old`, and an earlier `<name>_old` is deleted.
    - The images' statistics are not recomputed but copied as they are. With LeRobot 0.7.0, `--operation.skip_image_video false` does not change that.
- The `--dataset.*` options of `lerobot-train` have no setting that selects rows by `action.valid` or the like. To select rows, read `LeRobotDataset(...).hf_dataset` and drop them yourself ([Missing data](format.md#missing-data)).

## Deleting episodes { #delete-episodes }

<span class="status status--mock">Mock only</span> `roboloom delete-episodes` writes a new dataset without the episodes you name ([CLI](../reference/cli.md#delete-episodes)). The dataset it reads is not changed.

```bash
uv run roboloom delete-episodes rakuda2 2 5 --output .roboloom/rakuda2/datasets/rakuda2-clean --reason "dropped the cup"
```

1. End the recording session. The command refuses while an episode is being recorded or still to be saved. With `background_save: false` it only notices one that is being saved.
2. Run the command. It checks the new dataset as `check-dataset` does and prints the old and new numbers (`renumbered: 0..1 -> 0..1, 3..4 -> 2..3, 6 -> 4`).
3. To go on recording into the new dataset, give it the old one's directory name; the command prints the `mv` lines. Keep the old directory until you have looked at the new one.

| What | In the new dataset |
| --- | --- |
| Rows, videos, statistics | Those of the kept episodes, numbered from 0. The statistics are the kept episodes' own |
| Verdicts, notes, `fields`, metrics, policy records | Kept with their episode, under its new number ([Episode records](recording.md#episode-records)) |
| Runs that ended early | All of them; they belong to no episode ([Runs that ended early](recording.md#aborted-runs)) |
| `meta/roboloom.json` | Each run's `first_episode` has its new number, and runs without a kept episode are left out. `edited` tells the date, the removed episodes (old numbers), the reason and the old directory's name ([Dataset metadata](recording.md#metadata)) |
| Your own files | Not copied and not changed. A hook's log or a table that names episodes by index keeps the old numbers |

LeRobot's own `lerobot-edit-dataset --operation.type delete_episodes` does not copy roboloom's files: the verdicts, notes and policy records are lost.

## Training with LeRobot { #training }

A dataset roboloom recorded (LeRobotDataset v3.0) trains with `lerobot-train` as it is. The extras, the command and how to run the trained checkpoint are in [Training with LeRobot](../policy/lerobot.md#training).

- `--dataset.repo_id` is the configuration's `repo_id`; `--dataset.root` is its `output`, from the robot's directory.
- `lerobot-train` does not look at the `*.valid` columns. In rows whose `action.valid` is 0, `action` holds the target each follower keeps.
- Before training on a GPU, check with `labstatus` that a GPU is free.
- An example of training your own model is in [From a recording to your own model](../policy/custom.md#from-recording-to-model).
