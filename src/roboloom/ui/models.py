"""Terminal-independent contracts for operator backends and presenters."""

from __future__ import annotations

import shlex
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Literal, Protocol

from ..recording.episodes import Field, field_text

type Value = str | int | float | bool | None | list["Value"] | dict[str, "Value"]
Confirmation = Literal["discard", "release", "quit", "tuning-quit"]
OperatorState = Literal[
    "launching",
    "hold",
    "teleop",
    "recording",
    "stopped",
    "homing",
    "estop",
    "fault",
    "complete",
    "",
]
# said when a run starts whose episodes are discarded (`infer` without a task)
NOT_SAVED = (
    "episodes are not saved: give --task (or task: in the experiment) to keep them"
)
# said when a run starts that saves its episodes by itself, with the names of the fields
NOT_ASKED = (
    "field_choices: episodes are saved without asking for {}; give --confirm to be "
    "asked before each save"
)


@dataclass(frozen=True)
class Operation:
    command: str
    label: str
    enabled: bool = True
    reason: str = ""
    confirmation: Confirmation | None = None


@dataclass(frozen=True)
class Capabilities:
    home: bool = False
    release: bool = False
    hold: bool = False  # some follower keeps holding after quit
    # operator input can drive the followers outside an episode
    teleop: bool = False
    handback: bool = False  # take over from and hand back to a policy
    torqued: bool = False  # some follower has torque: quit may release it
    gravity: bool = False
    reselect: bool = False  # quit can come back to the launcher's option choice
    # what to do before release and quit, from the devices' safety traits (core.traits)
    release_note: str = ""
    quit_note: str = ""  # what goes limp when the session ends without release


@dataclass(frozen=True)
class NodeSnapshot:
    name: str
    role: str
    kind: str = ""
    level: str = "ok"
    age_s: float = 0.0
    fields: Mapping[str, Value] = field(default_factory=dict)
    t_ns: int = 0


@dataclass(frozen=True)
class HomeOption:
    name: str
    default: bool = False
    valid: bool = True
    reason: str = ""
    worst_joint: str = ""
    dist: float | None = None
    eta_s: float | None = None
    over_timeout: bool = False


@dataclass(frozen=True)
class Snapshot:
    title: str
    mode: str
    phase: str
    nodes: tuple[NodeSnapshot, ...] = ()
    operations: tuple[Operation, ...] = ()
    capabilities: Capabilities = Capabilities()
    warning: str = ""
    selected: str = ""
    dirty: bool = False
    state: OperatorState = ""
    control: str = ""
    episode: str = ""
    task: str = ""
    elapsed_s: float | None = None
    duration_s: float | None = None
    rows: int | None = None
    step: int | None = None
    steps: int | None = None
    saved_episodes: int = 0
    pending_saves: int = 0
    alignment: str = ""
    home_options: tuple[HomeOption, ...] = ()
    home_moves: str = ""
    quality: tuple[str, ...] = ()
    # None when no first move is pending. An empty pose selects configured defaults.
    home_prompt: str | None = None
    saves: bool = True  # False: the run's episodes are discarded (NOT_SAVED)
    # the quality warnings of the last saved episode, until the next save ("": none)
    last_quality: str = ""


@dataclass(frozen=True)
class LogEvent:
    text: str
    level: str = "info"
    style: str = ""  # rich style; empty: from the level


@dataclass(frozen=True)
class Closed:
    outcome: str = "done"


SignalKind = Literal["start", "end", "notice", "warning", "failure"]


@dataclass(frozen=True)
class Signal:
    """Something an operator who is not looking at the screen should notice: an episode
    started or ended, what a hook says, a warning (its quality, a refused start, a hook)
    or a failure (a save, a node or policy, ESTOP, FAULT). The app rings the bell for it."""

    kind: SignalKind


@dataclass(frozen=True)
class FieldQuestion:
    """A save waits until the operator has chosen the value of a field (`field_choices` of
    the experiment). The answer is the save again with that field, so nothing waits for
    it: unanswered, the episode stays stopped."""

    command: str  # the save as it was asked for
    name: str
    values: tuple[Field, ...]

    def answer(self, value: Field | None) -> str:
        """The command to submit for `value`; None: no value."""
        text = "" if value is None else field_text(value)
        return f"{self.command} {shlex.quote(f'{self.name}={text}')}"


Notice = Snapshot | LogEvent | Closed | Signal | FieldQuestion
Publish = Callable[[Notice], None]


class Backend(Protocol):
    """No Textual types and no device handles cross this boundary."""

    def start(self, publish: Publish) -> None: ...
    def submit(self, command: str) -> None: ...
    def emergency(self) -> None: ...
    def request_close(self, choice: str) -> None: ...
    def shutdown(self) -> None:
        """Cancel, join real threads and close resources; safe more than once."""
        ...
