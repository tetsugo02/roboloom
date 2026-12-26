"""`roboloom results`: how the runs of an evaluation went, by task, policy and field.

Reads the dataset's metadata only: the episode records (`recording.episodes`), the runs
that ended early, and the number of episodes in `meta/info.json`. A success rate always
stands next to the runs it is taken from. When runs ended early it is given twice: among
the runs with a verdict, and with the aborted runs counted as not successful.
"""

from __future__ import annotations

import csv
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rich.cells import cell_len

from . import episodes

COLUMNS = (
    "episode",
    "result",
    "ended",
    "saved",
    "task",
    "frames",
    "policy",
    "policy_kwargs",
    "note",
)
UNKNOWN = "unknown"  # the policy of a run whose record does not tell it
NOTE_LENGTH = 80  # of a note in the printed table; the CSV has all of it


@dataclass
class Tally:
    """How the runs of one group went.

    Attributes:
        value: What the group has in common: the task, the field's value as text, or the
            policy (its factory, or `server <address>`). Empty when a run has none.
        success: The runs labelled `success`.
        failure: The runs labelled `failure`.
        unlabelled: The saved episodes without a verdict.
        aborted: The runs that ended early and were not saved.
        policy_kwargs: For a group of `by="policy"`, the policy's arguments (of a policy
            server, what its policy says about itself), when they are recorded.
    """

    value: str
    success: int = 0
    failure: int = 0
    unlabelled: int = 0
    aborted: int = 0
    policy_kwargs: dict | None = None

    @property
    def rate(self) -> float | None:
        """The share of successes among the runs with a verdict; None without one."""
        labelled = self.success + self.failure
        return self.success / labelled if labelled else None

    @property
    def rate_with_aborted(self) -> float | None:
        """The same with the aborted runs counted as not successful."""
        runs = self.success + self.failure + self.aborted
        return self.success / runs if runs else None

    def describe(self) -> str:
        """`success 7/10 (70%), 7/12 (58%) counting 2 aborted, 1 unlabelled`"""
        labelled = self.success + self.failure
        parts = []
        if labelled:
            parts.append(_share(self.success, labelled))
        if self.aborted:
            share = _share(self.success, labelled + self.aborted)
            parts.append(f"{share} counting {self.aborted} aborted")
        if parts:
            parts[0] = f"success {parts[0]}"
        if self.unlabelled:
            parts.append(f"{self.unlabelled} unlabelled")
        return ", ".join(parts)


def _share(count: int, runs: int) -> str:
    return f"{count}/{runs} ({100 * count / runs:.0f}%)"  # as `episodes.summary` rounds


def _policy(controllers: object) -> tuple[str, dict | None]:
    """The policy that drove a run and its arguments, from what the controllers reported.
    ("", None) when no controller is a policy."""
    if not isinstance(controllers, Mapping):
        return UNKNOWN, None
    found: dict[str, tuple[str, dict | None]] = {}
    for name, status in controllers.items():
        if not isinstance(status, Mapping):
            continue
        record = status.get("policy")
        if isinstance(record, Mapping) and record.get("factory"):
            found[name] = str(record["factory"]), dict(record.get("kwargs") or {})
        elif isinstance(record, Mapping) and isinstance(record.get("server"), Mapping):
            # what the server runs is not known here, unless its policy describes itself
            address = record["server"].get("address", "")
            found[name] = f"server {address}", record.get("describe")
        elif record is not None or "queued" in status:  # a policy node's status has it
            found[name] = UNKNOWN, None
    if len(found) == 1:
        return next(iter(found.values()))
    if not found:
        return "", None
    names = " + ".join(policy for policy, _ in found.values())
    return names, {name: kwargs for name, (_, kwargs) in found.items()}


def table(root: str | Path) -> list[dict[str, Any]]:
    """One row for every episode of the dataset, then one for every run that ended early.

    A row holds `episode` (None for an aborted run), `result` (`success`, `failure`,
    `unlabelled` or `aborted`), `ended` (what ended an aborted run), `saved` (when it was
    saved or aborted), `task`, `frames`, `policy`, `policy_kwargs`, `note` (the reason of
    an aborted run) and `fields`. `policy` is the factory or `server <address>`, empty
    when no policy drove, and `unknown` when the record does not tell."""
    records = episodes.read(root)
    rows = []
    for index in range(episodes.total(root)):
        record = records.get(index, {})
        label = record.get("label")
        rows.append(
            _row(
                record,
                episode=index,
                result=label if label in episodes.LABELS else "unlabelled",
                saved=record.get("saved") or "",
                note=record.get("note") or "",
            )
        )
    for run in episodes.read_aborted(root):
        rows.append(
            _row(
                run,
                result="aborted",
                ended=str(run.get("ended") or ""),
                saved=run.get("aborted") or "",
                note=run.get("reason") or "",
            )
        )
    return rows


def _row(record: Mapping[str, Any], **values: object) -> dict[str, Any]:
    policy, kwargs = _policy(record.get("controllers"))
    row = {
        "episode": None,
        "ended": "",
        "task": record.get("task") or "",
        "frames": record.get("frames"),
        "policy": policy,
        "policy_kwargs": kwargs,
        **values,
    }
    return {key: row[key] for key in COLUMNS} | {"fields": record.get("fields") or {}}


def field_names(rows: Iterable[Mapping[str, Any]]) -> list[str]:
    """The names of the fields the rows have, in the order they appear."""
    return list(dict.fromkeys(name for row in rows for name in row["fields"]))


def _key(row: Mapping[str, Any]) -> str:
    """What tells one policy from another: its factory (or server) and arguments, not
    where they were given or what the files were like."""
    return json.dumps([row["policy"], row["policy_kwargs"]], sort_keys=True)


def tally(rows: Sequence[Mapping[str, Any]], by: str | None = None) -> list[Tally]:
    """Count the rows of `table` by `"task"`, `"policy"` or the name of a field, in the
    order the groups appear; None counts all of them in one group. `"fields.<name>"` is
    always a field, also one called `task` or `policy`. Raises ValueError for a field that
    no row has."""
    groups: dict[str, Tally] = {}
    name = (by or "").removeprefix("fields.")
    if by not in (None, "task", "policy") and name not in (names := field_names(rows)):
        given = f"; fields: {', '.join(names)}" if names else ""
        raise ValueError(f"no run has the field {name!r}{given}")
    for row in rows:
        kwargs = None
        if by is None:
            key = value = ""
        elif by == "task":
            key = value = str(row["task"])
        elif by == "policy":
            key, value, kwargs = _key(row), row["policy"], row["policy_kwargs"]
        else:
            given = row["fields"].get(name)
            key = value = "" if given is None else episodes.field_text(given)
        group = groups.setdefault(key, Tally(value, policy_kwargs=kwargs))
        setattr(group, row["result"], getattr(group, row["result"]) + 1)
    return list(groups.values()) if rows or by else [Tally("")]


def write_csv(rows: Sequence[Mapping[str, Any]], path: str | Path) -> None:
    """Write the rows of `table` to a CSV file: the columns COLUMNS, then `fields.<name>`
    for every field. `policy_kwargs` is JSON."""
    names = field_names(rows)
    with open(path, "w", newline="", encoding="utf-8") as out:
        writer = csv.writer(out)
        writer.writerow([*COLUMNS, *(f"fields.{name}" for name in names)])
        for row in rows:
            kwargs = row["policy_kwargs"]
            shown = {
                **row,
                "policy_kwargs": None
                if kwargs is None
                else json.dumps(kwargs, ensure_ascii=False),
            }
            fields = (row["fields"].get(name) for name in names)
            writer.writerow(
                [shown[key] for key in COLUMNS]
                + ["" if v is None else episodes.field_text(v) for v in fields]
            )


# -- as text ----------------------------------------------------------------------------


def _letters(index: int) -> str:
    """A, B, ..., Z, AA, AB, ..."""
    out = ""
    index += 1
    while index:
        index, rest = divmod(index - 1, 26)
        out = chr(ord("A") + rest) + out
    return out


def _aligned(lines: Sequence[Sequence[str]], right: Sequence[int] = ()) -> list[str]:
    """The cells of `lines` in columns, two spaces apart."""
    widths = [max(map(cell_len, column)) for column in zip(*lines, strict=True)]
    out = []
    for cells in lines:
        padded = [
            " " * (width - cell_len(cell)) + cell
            if k in right
            else cell + " " * (width - cell_len(cell))
            for k, (cell, width) in enumerate(zip(cells, widths, strict=True))
        ]
        out.append("  ".join(padded).rstrip())
    return out


def _flat(kwargs: Mapping[str, Any] | None, prefix: str = "") -> dict[str, str]:
    """`{"a": {"b": 1}}` as `{"a.b": "1"}`."""
    out: dict[str, str] = {}
    for key, value in (kwargs or {}).items():
        if isinstance(value, Mapping) and value:
            out |= _flat(value, f"{prefix}{key}.")
        else:
            out[f"{prefix}{key}"] = (
                value
                if isinstance(value, str)
                else json.dumps(value, ensure_ascii=False)
            )
    return out


def _legend(named: Mapping[str, Tally]) -> list[str]:
    """What the letters stand for. Several policies: only the arguments that differ."""
    arguments = {letter: _flat(group.policy_kwargs) for letter, group in named.items()}
    keys = dict.fromkeys(key for kwargs in arguments.values() for key in kwargs)
    if len(named) > 1:
        keys = dict.fromkeys(
            key for key in keys if len({a.get(key) for a in arguments.values()}) > 1
        )
    lines = []
    for letter, group in named.items():
        kwargs = arguments[letter]
        shown = [f"{k}={kwargs[k]}" if k in kwargs else f"{k} not given" for k in keys]
        lines.append((letter, group.value, ", ".join(shown)))
    return [f"  {line}" for line in _aligned(lines)]


def describe(rows: Sequence[Mapping[str, Any]], by: Sequence[str] | None = None) -> str:
    """The rows of `table`, the policies they name and the counts by each of `by`
    (default: the task, the policy and every field) as `roboloom results` prints them."""
    if not rows:
        return "no episodes"
    policies = tally(rows, "policy")
    known = [group for group in policies if group.value not in ("", UNKNOWN)]
    named = {_letters(k): group for k, group in enumerate(known)}
    letters = {
        _key({"policy": group.value, "policy_kwargs": group.policy_kwargs}): letter
        for letter, group in named.items()
    }
    driven = any(group.value for group in policies)
    if by is None:
        by = ["task", *(["policy"] if driven else [])]
        for name in field_names(rows):
            taken = name in ("task", "policy") or name.startswith("fields.")
            by.append(f"fields.{name}" if taken else name)

    head = ["episode", "result", "frames", "policy", "task", "fields", "note"]
    cells = [head]
    for row in rows:
        note = " ".join(str(row["note"]).split())
        if row["ended"]:
            note = f"{row['ended']}: {note}" if note else row["ended"]
        cells.append(
            [
                "-" if row["episode"] is None else str(row["episode"]),
                row["result"],
                "-" if row["frames"] is None else str(row["frames"]),
                letters.get(_key(row), row["policy"] or "-"),
                " ".join(str(row["task"]).split()) or "-",
                episodes.describe_fields(row["fields"]),
                note if len(note) <= NOTE_LENGTH else note[: NOTE_LENGTH - 1] + "…",
            ]
        )
    # without what no row has
    kept = [
        k
        for k, name in enumerate(head)
        if name not in ("policy", "fields", "note")
        or (driven if name == "policy" else any(line[k] for line in cells[1:]))
    ]
    lines = _aligned([[line[k] for k in kept] for line in cells], right=(0, 2))
    if named:
        lines += ["", "policies:", *_legend(named)]
    (whole,) = tally(rows)
    lines += ["", f"all runs: {whole.describe()}"]
    for name in by:
        groups = []
        for group in tally(rows, name):
            value = " ".join(group.value.split())
            if name == "policy":
                policy = {"policy": group.value, "policy_kwargs": group.policy_kwargs}
                value = letters.get(_key(policy), value or "no policy")
            groups.append((value or "not given", group.describe()))
        lines += ["", f"by {name}:", *(f"  {line}" for line in _aligned(groups))]
    return "\n".join(lines)
