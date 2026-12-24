"""Notes of a policy's hooks as columns of the dataset (`hooks[].record` in the YAML).

The columns are `hook.<hook>.<note>`, plus `hook.<hook>.valid`, and depend on the YAML
alone: no hook is imported. The policy node sends what a step noted together with the
sequence numbers of the commands made from it, on an output of its own (`HOOK_VALUES`),
and a row takes the notes of the command it records as `action`. Neither the commands nor
the followers know of it.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import TYPE_CHECKING

import numpy as np

from ..core.protocol import Envelope
from ..hooks.config import VALID, record_column

if TYPE_CHECKING:
    from ..config import RobotConfig

HOOK_VALUES = "hook_values"  # a policy node's output: the notes to record


def hook_values_stream(controller: str) -> str:
    """The recorder's input carrying `controller`'s HOOK_VALUES output."""
    return f"{HOOK_VALUES}_{controller}"


def hook_columns(cfg: RobotConfig) -> dict[str, dict[str, dict[str, str]]]:
    """Controller -> hook -> column -> dtype, for the hooks that declare any."""
    out: dict[str, dict[str, dict[str, str]]] = {}
    owners: dict[str, str] = {}
    for name, controller in cfg.controllers.items():
        if not controller.accepts_hooks:
            continue
        for entry in controller.cfg.get("hooks", []):
            if not entry.get("record"):
                continue
            hook = entry["name"]
            if hook in owners:
                raise ValueError(
                    f"hooks named {hook!r} of {owners[hook]} and {name} both record notes; "
                    "their columns need names of their own"
                )
            owners[hook] = name
            out.setdefault(name, {})[hook] = {
                record_column(hook, note): dtype
                for note, dtype in entry["record"].items()
            }
    return out


class HookValues:
    """What the hooks of one controller noted, joined to rows by command."""

    def __init__(
        self, columns: Mapping[str, Mapping[str, str]], followers: Collection[str]
    ):
        self.columns = columns  # hook -> column -> dtype
        self.followers = followers  # that take this controller's commands
        self.by_command: dict[int, Mapping[str, float]] = {}
        self.used: dict[str, int] = {}  # each follower's last recorded command
        self.last: dict[str, float] = {}  # each column's last value this episode

    def begin(self) -> None:
        """A new episode. What came already stays: it may belong to its first command."""
        self.used, self.last = {}, {}

    def clear(self) -> None:
        self.by_command = {}

    def ingest(self, msg: Envelope) -> None:
        for seq in msg.payload["command_seqs"]:
            self.by_command[seq] = msg.payload["values"]

    def row(self, commands: Mapping[str, int]) -> dict[str, np.ndarray]:
        """The columns of a row in which each follower recorded the command `commands`
        gives. A note not made for them repeats its last value (0 before the first), and
        `valid` is 1 when all of a hook's were."""
        mine = {name: seq for name, seq in commands.items() if name in self.followers}
        self.used.update(mine)
        noted: dict[str, float] = {}
        for seq in sorted(mine.values()):  # followers can be one action apart
            noted.update(self.by_command.get(seq, {}))
        self.last.update(noted)
        out: dict[str, np.ndarray] = {}
        for hook, columns in self.columns.items():
            for column, dtype in columns.items():
                out[column] = np.asarray([self.last.get(column, 0)], dtype=dtype)
            valid = all(column in noted for column in columns)
            out[record_column(hook, VALID)] = np.asarray([valid], dtype=np.float32)
        return out

    def prune(self) -> None:
        """Drop the notes of commands no later row can record."""
        if len(self.used) == len(self.followers):
            done = min(self.used.values())
            self.by_command = {
                seq: values for seq, values in self.by_command.items() if seq > done
            }
