"""What each saved episode was: `meta/roboloom_episodes.jsonl` in the dataset.

One line is appended when an episode is saved: its task, rows, quality metrics, what
the controllers reported when it ended (a policy's inference time, the chunks it
dropped, its error), the operator's verdict and any named values (`fields`: the
object, the cause of a failure) when some were given. `roboloom label` appends a line
with them afterwards. Lines are only ever appended; `read` merges the lines of an
episode, later ones winning.

LeRobot does not read this file: a dataset trains the same with or without it. It is
what an evaluation run is counted from (`summary`).

A run that ended early (ESTOP, a follower's FAULT, a policy that raised, ...) is not
saved. Its outcome is one line of another file, `meta/roboloom_aborted.jsonl`: every line
of the episode records names an episode of the dataset, and this one has none.
"""

from __future__ import annotations

import json
import os
import shlex
import time
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

from ..core.checks import finite
from . import journal, spool

EPISODES = "meta/roboloom_episodes.jsonl"
ABORTED = "meta/roboloom_aborted.jsonl"
LABELS = ("success", "failure")
# what ended a run early: the operator's ESTOP or a follower that latched it, a follower's
# FAULT, a policy or another controller that failed, a node that stopped, Ctrl-C
ENDED = ("estop", "fault", "policy", "controller", "node", "interrupt")
REASON_BYTES = 1024  # with FIELDS_BYTES in one FIFO write
Field = str | int | float | bool
FIELD_NAME_LENGTH = 64
FIELDS_BYTES = 2048  # a command is one FIFO write, whole only up to 4096 bytes


def check_label(label: object) -> str | None:
    """`label` as it is stored: None (no verdict) or one of LABELS."""
    if label is None or label == "":
        return None
    if label not in LABELS:
        raise ValueError(f"label must be {' or '.join(LABELS)}, not {label!r}")
    return str(label)


def plain_fields(fields: Mapping[str, Field | None]) -> dict[str, Field | None]:
    """`fields` with numpy's scalars (a joint value read with `Session.latest`) as
    Python's, which JSON can take."""
    return {n: v.item() if isinstance(v, np.generic) else v for n, v in fields.items()}


def check_fields(fields: Mapping[str, Field | None] | None) -> dict[str, Field]:
    """`fields` as they are stored: names with text, a finite number or true/false. A
    value of None removes the field. Raises ValueError for anything else, and when the
    fields are longer than FIELDS_BYTES as JSON."""
    if fields is None:
        return {}
    if not isinstance(fields, Mapping):
        raise ValueError(  # noqa: TRY004 - one exception for whatever cannot be stored
            f"fields: expected names and values, not {fields!r}"
        )
    fields = plain_fields(fields)
    for name, value in fields.items():
        if (
            not isinstance(name, str)
            or not name
            or name != name.strip()
            or len(name) > FIELD_NAME_LENGTH
            or any(c in name for c in "=\r\n")
        ):
            raise ValueError(
                f"field name {name!r}: expected at most {FIELD_NAME_LENGTH} characters, "
                "without '=', line breaks or spaces around it"
            )
        # a whole number of any size (bool is one too): finite() cannot take 10**400
        if not (value is None or isinstance(value, (str, int)) or finite(value)):
            raise ValueError(
                f"field {name}: expected text, a finite number or true/false, not "
                f"{value!r}"
            )
    size = len(json.dumps(dict(fields)).encode())
    if size > FIELDS_BYTES:
        raise ValueError(f"fields: expected at most {FIELDS_BYTES} bytes, not {size}")
    return {name: value for name, value in fields.items() if value is not None}


def lay_over(
    fields: Mapping[str, Field | None], added: Iterable[tuple[str, Field | None]]
) -> tuple[dict[str, Field | None], list[str]]:
    """`fields` with the names and values `added` laid over them one after another, and
    the names of those left out: with them the fields would be longer than FIELDS_BYTES as
    JSON. None is kept as such (it removes a field) and always fits."""

    def length(name: str, value: Field | None) -> int:
        # {"a": 1, "b": 2} is as long as {"a": 1} and {"b": 2}
        return 0 if value is None else len(json.dumps({name: value}))

    out, left_out = dict(fields), []
    stored = {name: value for name, value in out.items() if value is not None}
    size = len(json.dumps(stored)) if stored else 0
    for name, value in added:
        new = size - length(name, out.get(name)) + length(name, value)
        if new > FIELDS_BYTES and value is not None:
            left_out.append(name)
        else:
            out[name], size = value, new
    return out, left_out


def merge_fields(*layers: Mapping[str, Field | None] | None) -> dict[str, Field]:
    """The fields of one episode, given in several places; a later one wins: what the
    experiment says of every episode, then what the save command gives. A value of None
    takes away what the ones before say. Raises ValueError as `check_fields`."""
    merged: dict[str, Field | None] = {}
    for layer in layers:
        check_fields(layer)
        merged.update(layer or {})
    return check_fields(merged)


def check_field_choices(
    choices: Mapping[str, Sequence[Field] | None] | None,
) -> dict[str, list[Field]]:
    """An experiment's `field_choices`: the values to choose from, by the field's name. A
    field with None is not asked for. Raises ValueError for what cannot be chosen."""
    checked: dict[str, list[Field]] = {}
    for name, values in (choices or {}).items():
        if values is None:
            continue
        where = f"field_choices.{name}"
        if not isinstance(values, list | tuple) or not values:
            raise ValueError(f"{where}: expected a list of values, not {values!r}")
        texts: set[str] = set()
        for value in values:
            check_fields({name: value})
            if value is None or value == "":
                raise ValueError(f"{where}: an empty value; no value is always offered")
            if field_text(value) in texts:
                raise ValueError(f"{where}: {field_text(value)!r} is there twice")
            texts.add(field_text(value))
        checked[name] = list(values)
    return checked


def as_chosen(
    fields: Mapping[str, Field | None], choices: Mapping[str, Sequence[Field]]
) -> dict[str, Field | None]:
    """Typed `fields` with the values of `choices` that they name: 5, not "5"."""
    return {
        name: next((v for v in choices.get(name, ()) if field_text(v) == value), value)
        for name, value in fields.items()
    }


def field_text(value: Field) -> str:
    """A field's value as text, the same whether it was typed or given from Python."""
    return value if isinstance(value, str) else json.dumps(value)


def describe_fields(fields: Mapping[str, Field]) -> str:
    return ", ".join(f"{name}={field_text(value)}" for name, value in fields.items())


def parse_field(text: str) -> tuple[str, str | None]:
    """`name=value` as typed; `name=` is None, which removes the field."""
    name, given, value = text.partition("=")
    if not given:
        raise ValueError(f"give a field as name=value, not {text!r}")
    return name, value or None


def parse_save(text: str) -> tuple[str | None, dict[str, str | None]]:
    """What a typed `save` carries: `failure cause=slip object="red cup"` is the verdict
    and the fields. Raises ValueError when it cannot be stored."""
    try:
        words = shlex.split(text)
    except ValueError as exc:
        raise ValueError(f"save {text}: {exc}") from None
    fields = dict(parse_field(word) for word in words if "=" in word)
    check_fields(fields)
    return check_label(" ".join(word for word in words if "=" not in word)), fields


def check_aborted(aborted: Mapping[str, object]) -> dict[str, str]:
    """`aborted` as it is sent and stored: `ended` (one of ENDED), the `node` it happened
    at and the `reason`, cut to REASON_BYTES as JSON. Raises ValueError for another
    `ended`."""
    ended = aborted.get("ended")
    if ended not in ENDED:
        raise ValueError(f"ended must be one of {', '.join(ENDED)}, not {ended!r}")
    reason = str(aborted.get("reason") or "")[:REASON_BYTES]
    while len(json.dumps(reason)) > REASON_BYTES:
        reason = reason[:-1]
    return {
        "ended": str(ended),
        "node": str(aborted.get("node") or ""),
        "reason": reason,
    }


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _append(root: Path, entry: dict, name: str = EPISODES, sync: bool = True) -> None:
    path = Path(root) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    line = (json.dumps(entry, default=str) + "\n").encode()
    with open(path, "ab+") as out:
        if out.seek(0, os.SEEK_END):
            out.seek(-1, os.SEEK_END)
            if out.read(1) != b"\n":  # a line cut off by a crash: not glued to it
                line = b"\n" + line
        out.write(line)  # append mode: at the end, wherever the position is
        out.flush()
        if sync:
            os.fsync(out.fileno())


def _entries(path: Path) -> list[dict]:
    """The lines of `path`, without those cut off by a crash. A missing file has none."""
    if not path.exists():
        return []
    entries = []
    for line in path.read_text().splitlines():
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(entry, dict):
            entries.append(entry)
    return entries


def lines(root: str | Path) -> list[dict]:
    """The lines of the episode records, oldest first and not merged (`read` does that).
    A line cut off by a crash is skipped."""
    return [
        entry
        for entry in _entries(Path(root) / EPISODES)
        if isinstance(entry.get("episode"), int)
    ]


def read(root: str | Path) -> dict[int, dict]:
    """Episode index -> its record. A line cut off by a crash is skipped."""
    merged: dict[int, dict] = {}
    for entry in lines(root):
        if (
            "saved" in entry
        ):  # the episode itself: whatever the index held before is gone
            merged[entry["episode"]] = entry
        else:
            merged.setdefault(entry["episode"], {}).update(entry)
    return merged


def saved(
    root: str | Path,
    episode: int,
    task: str,
    frames: int,
    metrics: dict,
    label: str | None = None,
    note: str | None = None,
    controllers: dict | None = None,
    fields: Mapping[str, Field | None] | None = None,
    requests: list[dict] | None = None,
) -> dict:
    """Record that `episode` was saved; returns the line written. `requests`: what hooks
    asked for in it and the answers (`runtime.hook_requests`)."""
    entry: dict[str, Any] = {
        "episode": int(episode),
        "saved": _now(),
        "task": task,
        "frames": int(frames),
        "metrics": metrics,
        "label": check_label(label),
    }
    if note:
        entry["note"] = str(note)
    if controllers:
        entry["controllers"] = controllers
    if named := check_fields(fields):
        entry["fields"] = named
    if requests:
        entry["requests"] = requests
    _append(Path(root), entry)
    return entry


def aborted(
    root: str | Path,
    ended: str,
    task: str,
    frames: int,
    *,
    node: str = "",
    reason: str = "",
    controllers: dict | None = None,
    fields: Mapping[str, Field | None] | None = None,
    requests: list[dict] | None = None,
) -> dict:
    """Record that a run of `task` ended early and was not saved; returns the line written.
    `ended` is one of ENDED and `frames` the rows that were dropped."""
    entry: dict[str, Any] = {
        "aborted": _now(),
        **check_aborted({"ended": ended, "node": node, "reason": reason}),
        "task": task,
        "frames": int(frames),
    }
    if controllers:
        entry["controllers"] = controllers
    if named := check_fields(fields):
        entry["fields"] = named
    if requests:
        entry["requests"] = requests
    # written on the recorder's own thread, which must go on taking samples: not synced
    _append(Path(root), entry, ABORTED, sync=False)
    return entry


def read_aborted(root: str | Path) -> list[dict]:
    """The runs that ended early, oldest first. A line cut off by a crash is skipped."""
    return _entries(Path(root) / ABORTED)


def aborted_summary(root: str | Path) -> str | None:
    """How many runs ended early, and by what; None when none did."""
    counts = Counter(str(entry.get("ended")) for entry in read_aborted(root))
    if not counts:
        return None
    number = counts.total()
    causes = ", ".join(f"{count} {ended}" for ended, count in counts.most_common())
    runs = (
        "1 run ended early and was"
        if number == 1
        else f"{number} runs ended early and were"
    )
    return f"aborted: {runs} not saved ({causes})"


def total(root: str | Path) -> int:
    """How many episodes the dataset under `root` holds."""
    info = Path(root) / "meta" / "info.json"
    if not info.exists():
        raise ValueError(f"{root} holds no meta/info.json: not a LeRobot dataset")
    return int(json.loads(info.read_text()).get("total_episodes", 0))


def last(root: str | Path) -> int:
    """The index of the newest episode of the dataset under `root`. Raises ValueError when
    it holds none, and while a newer one is still to be saved: it has no index yet."""
    root = Path(root)
    waiting, _ = spool.counts(root)
    # a verdict written before the episode's own record would be lost (`read`)
    saving = (root / journal.JOURNAL).exists() or spool.finishing(root)
    count = total(root)  # read last: a save that ends in between is counted
    if waiting or saving:
        what = f"{waiting} in {spool.DIRECTORY}" if waiting else "a save is unfinished"
        raise ValueError(
            f"the newest episode is still to be saved into {root} ({what}): wait until "
            "it is saved, or give the index of the episode you mean"
            f"{spool.failed_note(root)}"
        )
    if not count:
        raise ValueError(f"{root} holds no episodes")
    return count - 1


def label(
    root: str | Path,
    episode: int,
    verdict: str | None = None,
    note: str | None = None,
    fields: Mapping[str, Field | None] | None = None,
) -> dict:
    """Give the saved `episode` its verdict, a note or fields; returns the episode's
    record. What is left out stays as it is; a field given as None is removed."""
    root = Path(root)
    count = total(root)
    if not 0 <= episode < count:
        held = f"episodes 0..{count - 1}" if count else "no episodes"
        raise ValueError(f"episode {episode} is not in {root} ({held})")
    checked = check_label(verdict)
    check_fields(fields)
    if checked is None and not note and not fields:
        raise ValueError(f"give a verdict ({' or '.join(LABELS)}), a note or fields")
    # the line holds the complete verdict, note and fields, not only what changed: a
    # reader may take an episode's last line, or lay each line over the ones before
    current = read(root).get(episode, {})
    entry: dict[str, Any] = {
        "episode": int(episode),
        "label": checked or current.get("label"),
        "labelled": _now(),
    }
    if note := note or current.get("note"):
        entry["note"] = str(note)
    named = {**(current.get("fields") or {}), **(fields or {})}
    if named:
        entry["fields"] = check_fields(named)
    _append(root, entry)
    return read(root)[episode]


def add_fields(
    root: str | Path, episode: int, fields: Mapping[str, Field | None]
) -> list[str]:
    """Add what a hook recorded after `episode` was saved, in a line as `label` appends
    it. Nobody has labelled the episode: `label`, `labelled` and `note` stay as they are,
    the last two absent if the episode has none. Returns the names of those `fields` that
    did not fit (`lay_over`)."""
    current = read(root).get(episode, {})
    named, left_out = lay_over(current.get("fields") or {}, fields.items())
    if len(left_out) == len(fields):
        return left_out
    entry: dict[str, Any] = {"episode": int(episode), "label": current.get("label")}
    entry |= {key: current[key] for key in ("labelled", "note") if current.get(key)}
    entry["fields"] = {name: v for name, v in named.items() if v is not None}
    _append(Path(root), entry)
    return left_out


def summary(root: str | Path, episodes: int) -> str | None:
    """How many of the dataset's `episodes` carry each verdict; None when no episode
    has a record."""
    records = read(root)
    if not records:
        return None
    counts = {name: 0 for name in LABELS}
    for index, record in records.items():
        if index < episodes and record.get("label") in counts:
            counts[record["label"]] += 1
    judged = sum(counts.values())
    text = ", ".join(f"{count} {name}" for name, count in counts.items())
    rate = (
        f" ({100 * counts['success'] / judged:.0f}% of the labelled)" if judged else ""
    )
    return f"labels: {text}, {episodes - judged} not labelled{rate}"
