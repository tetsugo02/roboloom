"""`roboloom delete-episodes`: a dataset without some of its episodes, with everything
roboloom keeps about the others.

LeRobot's `delete_episodes` writes the rows, the videos and its own metadata of the kept
episodes into a new dataset and numbers them from 0 again. It does not know roboloom's
files. This adds them with the new numbers (`renumber`): the episode records
(`recording.episodes`: verdicts, notes, fields, what the policy reported), the runs that
ended early, the runs and configurations of `recording.manifest`. It also computes the
statistics of the renumbered columns again, which LeRobot copies as they were.

The source is only read. The new dataset is written next to the output, checked as
`roboloom check-dataset` does, and gets its name last: an output that exists is whole.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import time
import traceback
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import numpy as np

from ..version import version
from . import episodes as records
from . import journal, manifest, spool
from .check import DatasetReport, check_dataset

# the columns a deletion changes in the rows that stay
RENUMBERED = ("index", "episode_index", "task_index")


def renumber(count: int, removed: Iterable[int]) -> dict[int, int]:
    """Old index -> new index of the episodes that stay when `removed` are deleted from a
    dataset of `count` episodes. Raises ValueError when there is nothing to delete, an
    index the dataset does not hold, or nothing left."""
    gone = set(removed)
    if not gone:
        raise ValueError("name at least one episode to delete")
    if unknown := sorted(gone - set(range(count))):
        held = f"episodes 0..{count - 1}" if count else "no episodes"
        raise ValueError(
            f"not in the dataset, which holds {held}: {', '.join(map(str, unknown))}"
        )
    if len(gone) == count:
        raise ValueError(
            f"all {count} episodes are named: a dataset keeps at least one"
        )
    kept = [k for k in range(count) if k not in gone]
    return {old: new for new, old in enumerate(kept)}


def describe_renumbering(kept: Mapping[int, int]) -> str:
    """`renumber` in words: `0 -> 0, 2 -> 1, 4..6 -> 2..4`."""
    runs: list[list[int]] = []  # the first and the last old index of each run
    for old in kept:
        if runs and old == runs[-1][1] + 1:
            runs[-1][1] = old
        else:
            runs.append([old, old])
    return ", ".join(
        f"{first} -> {kept[first]}"
        if first == last
        else f"{first}..{last} -> {kept[first]}..{kept[last]}"
        for first, last in runs
    )


def delete_episodes(
    source: str | Path,
    episodes: Iterable[int],
    output: str | Path,
    reason: str | None = None,
) -> DatasetReport:
    """Write the dataset `source` without `episodes` to the new directory `output`;
    returns what `check_dataset` says about it.

    The kept episodes are numbered from 0 in their old order (`renumber`), and their
    verdicts, notes, fields and policy records go with them. `meta/roboloom.json` gets an
    `edited` entry: the date, the removed episodes (as `source` numbered them), `reason`
    and the name of `source`. `source` is not changed.

    Raises ValueError, and leaves no output, when `output` exists, an episode is not in
    the dataset or none would be left, an episode of `source` is still being recorded or
    saved, its newest episode has no record because the recorder was killed, or `source`
    is not whole. A video that is not as long as its episode is no reason to refuse when
    that episode is the one to delete."""
    source, output = Path(source), Path(output)
    count = records.total(source)
    if output.exists():
        raise ValueError(f"{output} exists; give a new directory")
    if output.resolve().is_relative_to(source.resolve()):
        raise ValueError(f"{output} is inside the dataset it would be copied from")
    kept = renumber(count, episodes)
    removed = [k for k in range(count) if k not in kept]
    _settled(source, count)
    if problems := _unsolved(check_dataset(source), removed):
        raise ValueError(f"{source} is not whole:\n  " + "\n  ".join(problems))

    staging = output.with_name(f".{output.name}.staging")
    if staging.exists():  # of a run that was killed
        shutil.rmtree(staging)
    try:
        _copy(source, removed, staging)
        _add_records(source, staging, kept, count, reason)
        _add_statistics(staging)
        report = check_dataset(staging)
        if not report.ok:
            raise ValueError(
                "the new dataset is not whole and was removed:\n  "
                + "\n  ".join(report.problems)
            )
        _settled(source, count)  # nothing was recorded into it in the meantime
        staging.rename(output)
    except BaseException as exc:
        # LeRobot's writer keeps episodes to write and does so when it is collected, in a
        # directory it creates again if need be: let it go before the removal
        traceback.clear_frames(exc.__traceback__)
        shutil.rmtree(staging, ignore_errors=True)
        raise
    report.root = output
    return report


def _settled(source: Path, count: int) -> None:
    """Refuse while the newest episodes of `source` and their records are not all in its
    files."""
    # looked for before the records: a save writes the record, then removes the directory
    committed = spool.committed(source)
    if committed and count - 1 not in records.read(source):
        # checked first: the advice below, to open the dataset for recording, would delete
        # the only copy (`spool.prune`)
        raise ValueError(
            f"episode {count - 1} of {source} has no record yet: its verdict, note and "
            f"fields are only in {committed[-1] / spool.METADATA}. End the recording "
            "session; if none runs, a save was interrupted: give the episode what that "
            f"file says with `roboloom label {shlex.quote(str(source))} {count - 1} "
            "[success|failure] [--note TEXT] [--field NAME=VALUE]`, then try again. Do "
            "not record into the dataset before that: it deletes the file"
        )
    ready, unfinished = spool.counts(source)
    if ready or unfinished:
        raise ValueError(
            f"{source} has {ready + unfinished} episodes in {spool.DIRECTORY} that are "
            "being recorded or still to be saved: end the recording session; if none "
            "runs, open the dataset for recording once more, then try again"
            f"{spool.failed_note(source)}"
        )
    if (source / journal.JOURNAL).exists():
        raise ValueError(
            f"a save into {source} is running or was interrupted: end the recording "
            "session; if none runs, `roboloom check-dataset --recover` undoes it"
        )
    if records.total(source) != count:
        raise ValueError(f"{source} changed while it was being copied; try again")


def _unsolved(report: DatasetReport, removed: list[int]) -> list[str]:
    """The problems that deleting `removed` does not solve."""
    named = "|".join(map(str, removed))
    solved = re.compile(rf"episode ({named}): .* video frames for \d+ rows")
    return [text for text in report.problems if not solved.fullmatch(text)]


def _copy(source: Path, removed: list[int], target: Path) -> None:
    """The kept episodes' rows, videos and LeRobot metadata."""
    from lerobot.datasets.dataset_tools import delete_episodes as without
    from lerobot.datasets.lerobot_dataset import LeRobotDataset

    # the name is not stored: the dataset is found by its directory
    name = f"local/{target.name}"
    dataset = LeRobotDataset(name, root=source)
    try:
        without(dataset, removed, output_dir=target, repo_id=name)
        return
    except ValueError as exc:
        # LeRobot writes the metadata in batches of ten episodes, with the column types of
        # the first one; in a batch of only one-row episodes some statistics are integers
        lengths = enumerate(dataset.meta.episodes["length"])
        short = [k for k, rows in lengths if rows == 1 and k not in removed]
        if not short or "Table schema does not match" not in str(exc):
            raise
    # without `exc`: its text lists every column twice
    raise ValueError(
        f"LeRobot cannot write the episodes with one row ({', '.join(map(str, short))}) "
        "together with the longer ones: delete them too"
    )


def _add_records(
    source: Path, target: Path, kept: dict[int, int], count: int, reason: str | None
) -> None:
    """roboloom's own files, with the new numbers."""
    from ..handheld.convert import METADATA as HANDHELD

    if (source / records.EPISODES).exists():
        lines = [
            json.dumps({**entry, "episode": kept[entry["episode"]]}, default=str)
            for entry in records.lines(source)
            if entry["episode"] in kept
        ]
        (target / records.EPISODES).write_text("".join(f"{x}\n" for x in lines))
    for name in (records.ABORTED, HANDHELD):  # they name no episode of the dataset
        if (source / name).exists():
            shutil.copy2(source / name, target / name)
    if (source / manifest.CONFIGS).exists():
        shutil.copytree(source / manifest.CONFIGS, target / manifest.CONFIGS)
    removed = [k for k in range(count) if k not in kept]
    entry = {
        "date": time.strftime("%Y-%m-%d"),
        "removed_episodes": removed,
        "reason": reason or "",
        "by": f"roboloom delete-episodes {version()}",
        "source": Path(os.path.abspath(source)).name,
    }
    manifest.note_edit(source, target, entry, kept, count)


def _add_statistics(root: Path) -> None:
    """The statistics of the RENUMBERED columns, per episode and of the whole dataset."""
    import pyarrow as pa
    import pyarrow.parquet as pq
    from lerobot.datasets.compute_stats import aggregate_stats, compute_episode_stats

    features = json.loads((root / "meta" / "info.json").read_text())["features"]
    tables = [
        pq.read_table(path, columns=list(RENUMBERED))
        for path in sorted((root / "data").glob("*/*.parquet"))
    ]
    rows = {
        name: np.concatenate([table.column(name).to_numpy() for table in tables])
        for name in RENUMBERED
    }
    everything = []
    for path in sorted((root / "meta" / "episodes").glob("*/*.parquet")):
        table = pq.read_table(path)
        stats = []
        for index in table.column("episode_index").to_pylist():
            own = rows["episode_index"] == index
            stats.append(
                compute_episode_stats({n: rows[n][own] for n in RENUMBERED}, features)
            )
        for position, field in enumerate(table.schema):
            _, _, column = field.name.partition("stats/")
            name, _, kind = column.rpartition("/")
            if name in RENUMBERED:
                values = [np.ravel(one[name][kind]).tolist() for one in stats]
                table = table.set_column(
                    position, field, pa.array(values, type=field.type)
                )
        pq.write_table(table, path)
        everything += stats
    path = root / "meta" / "stats.json"
    whole: dict[str, Any] = json.loads(path.read_text())
    for name, values in aggregate_stats(everything).items():
        whole[name] = {kind: np.ravel(v).tolist() for kind, v in values.items()}
    path.write_text(json.dumps(whole, indent=4, ensure_ascii=False))
