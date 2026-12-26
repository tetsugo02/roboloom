"""Public hook declarations and the lazily read per-call context."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from functools import cached_property
from typing import Any, Literal

import numpy as np

from .events import Event
from .link import Command, HookLink, Level

HOOKS_API = 1
Source = Literal["policy", "teleop"]
Scalar = str | int | float | bool | None


@dataclass(frozen=True)
class Requirements:
    """Resources a hook needs. Future API additions have defaults."""

    observe: tuple[str, ...] = ()
    writes: tuple[str, ...] = ()
    sources: tuple[str, ...] = ("policy",)
    on_error: str | None = None
    budget_ms: float | None = None
    api: int = HOOKS_API
    # what it may ask the session for (`StepContext.request`): "teleop", "stop"
    requests: tuple[str, ...] = ()


@dataclass(frozen=True)
class HookSpec:
    """The node's action layout and features of its observed sources only."""

    names: tuple[str, ...]
    units: tuple[str, ...]
    hold: tuple[str, ...]
    observation: Mapping[str, Mapping[str, Any]]
    rate_hz: float
    command_hz: float
    dataset_fps: float
    sources: tuple[str, ...]
    api: int = HOOKS_API


class Hook:
    """Optional methods: requirements, connect, bind, step, check_start, on_event, close.

    A step implementation accepts ``(action: np.ndarray, ctx: StepContext)`` and
    returns an array or None (unchanged). Event handlers run on a per-hook worker.

    An episode hook (``hooks:`` of the configuration) has no ``step``. With
    ``check_start: true`` its ``check_start(event: EpisodeStarting)`` returns None to let
    the episode start, or the reason (text) why not.

    ``link`` and ``connect`` are reserved names: before ``bind``, roboloom calls
    ``connect(link)``, which sets ``self.link``. A hook with a ``link`` of its own keeps it
    and is not connected; a warning in the log says so.

    A class of your own without this base gets ``connect`` as an episode hook only; in a
    policy node it has ``ctx.notify`` and ``ctx.request``.
    """

    link: HookLink = HookLink()

    def requirements(self) -> Requirements:
        return Requirements()

    def connect(self, link: HookLink) -> None:
        """Called before ``bind`` with what the hook sends its messages through."""
        object.__setattr__(self, "link", link)  # of a frozen dataclass, too

    def bind(self, spec: HookSpec) -> None:
        """Raise ConfigError to refuse the node's configuration."""

    def on_event(self, event: Event) -> None:
        """Route an event to the optional ``on_<kind>(event)`` method."""
        handler = getattr(self, f"on_{event.kind}", None)
        if callable(handler):
            handler(event)

    def close(self) -> None:
        """Release hook-owned resources after draining the event queue."""


def readonly(array: np.ndarray) -> np.ndarray:
    """An isolated read-only snapshot, without freezing the producer's array."""
    out = array.copy()
    out.flags.writeable = False
    return out


class _Observation(Mapping[str, Any]):
    def __init__(self, keys: tuple[str, ...], load: Callable[[], Mapping[str, Any]]):
        self.allowed = keys
        self.load = load

    def __getitem__(self, key: str) -> Any:
        if key not in self.allowed:
            raise KeyError(f"{key!r} was not declared in hook requirements.observe")
        value = self.load()[key]
        return readonly(value) if isinstance(value, np.ndarray) else value

    def __iter__(self) -> Iterator[str]:
        return iter(self.allowed)

    def __len__(self) -> int:
        return len(self.allowed)


@dataclass
class StepContext:
    """One step invocation; snapshots and observations are built only when read.

    ``previous`` is the last command sent, ``held`` the follower's current target,
    and ``state`` its measured position. Arrays and observations are read-only.
    ``note`` accepts up to 16 small scalar fields, retained in this hook's stats: the
    status and the episode's record have the last value of each. Those the YAML declares
    (``hooks[].record``) are recorded in every row, too. ``notify`` tells the operator
    something, ``request`` asks to stop the episode or to hand it to the leader.
    """

    source: Source
    step: int
    t_ns: int
    rate_hz: float
    task: str
    episode_index: int | None
    names: tuple[str, ...]
    chunk: ChunkPosition | None = None
    _held: Callable[[], np.ndarray] = field(default=lambda: np.empty(0), repr=False)
    _previous: Callable[[], np.ndarray] = field(default=lambda: np.empty(0), repr=False)
    _state: Callable[[], np.ndarray] = field(default=lambda: np.empty(0), repr=False)
    _observation: Callable[[], Mapping[str, Any]] = field(default=dict, repr=False)
    _observe: tuple[str, ...] = field(default=(), repr=False)
    _hold: tuple[str, ...] = field(default=(), repr=False)
    _writes: tuple[str, ...] = field(default=(), repr=False)
    _notes: dict[str, Scalar] = field(default_factory=dict, repr=False)
    _noted: dict[str, Scalar] = field(default_factory=dict, repr=False)  # in this step
    _link: HookLink = field(default_factory=HookLink, repr=False)

    def index(self, name: str) -> int:
        return self.names.index(name)

    @cached_property
    def held(self) -> np.ndarray:
        return readonly(self._held())

    @cached_property
    def previous(self) -> np.ndarray:
        return readonly(self._previous())

    @cached_property
    def state(self) -> np.ndarray:
        return readonly(self._state())

    @cached_property
    def hold_mask(self) -> np.ndarray:
        return readonly(np.asarray([n in self._hold for n in self.names], dtype=bool))

    @cached_property
    def writable_mask(self) -> np.ndarray:
        return readonly(np.asarray([n in self._writes for n in self.names], dtype=bool))

    @cached_property
    def observation(self) -> Mapping[str, Any]:
        return _Observation(self._observe, self._observation)

    def note(self, **fields: Scalar) -> None:
        if len(self._notes.keys() | fields.keys()) > 16 or any(
            not isinstance(v, (str, int, float, bool, type(None)))
            or (isinstance(v, str) and len(v) > 256)
            or (isinstance(v, float) and not np.isfinite(v))
            or len(k) > 64
            for k, v in fields.items()
        ):
            raise ValueError("hook notes must be at most 16 small finite scalar fields")
        self._notes.update(fields)
        self._noted.update(fields)

    def notify(self, text: str, level: Level = "info") -> None:
        """Show the operator `text`, as `HookLink.notify`."""
        self._link.notify(text, level)

    def request(self, command: Command, reason: str = "") -> None:
        """Ask to stop the episode or for the operator's leader to take over, as
        `HookLink.request`. This step's action is sent all the same."""
        self._link.request(command, reason)

    def for_hook(
        self,
        requirements: Requirements,
        notes: dict[str, Scalar],
        noted: dict[str, Scalar] | None = None,
        link: HookLink | None = None,
    ) -> StepContext:
        return replace(
            self,
            _observe=requirements.observe,
            _writes=requirements.writes,
            _notes=notes,
            _noted={} if noted is None else noted,
            _link=HookLink() if link is None else link,
        )


@dataclass(frozen=True)
class ChunkPosition:
    id: int
    position: int
    length: int
