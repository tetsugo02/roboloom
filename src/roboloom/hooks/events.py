"""Immutable, JSON-safe lifecycle events delivered in order to each hook.

`EVENTS` are those of a policy node's hooks, `EPISODE_EVENTS` those of the episode hooks
(`runtime.episode_hooks`).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

EndReason = Literal[
    "stopped", "discarded", "failed", "estop", "released", "interrupted", "shutdown"
]
# What ended a run early, as `recording.episodes.ENDED` has it, or: the operator or the
# script dropped the episode, or closed the session with it open; the dataflow was told to
# end, or the operator's process was gone, with it open
DiscardReason = Literal[
    "estop",
    "fault",
    "policy",
    "controller",
    "node",
    "interrupt",
    "discarded",
    "shutdown",
]


@dataclass(frozen=True)
class EpisodeStarted:
    task: str
    episode_index: int | None
    dataset_root: str | None
    started_at: float
    episode_id: int | None = None
    kind: str = field(default="episode_started", init=False)


@dataclass(frozen=True)
class EpisodeEnded:
    """The end of an episode, before it is saved or discarded. An episode hook gets None
    for what only a policy node counts: `steps` to `filtered_steps`."""

    task: str
    reason: EndReason
    error: str
    episode_index: int | None
    dataset_root: str | None
    steps: int | None
    commands: int | None
    interventions: int | None
    intervention_s: float | None
    filtered_steps: int | None
    started_at: float
    duration_s: float
    episode_id: int | None = None
    kind: str = field(default="episode_ended", init=False)


@dataclass(frozen=True)
class ControlChanged:
    previous: str
    current: str
    reason: Literal["takeover", "handback"]
    kind: str = field(default="control_changed", init=False)


@dataclass(frozen=True)
class PolicyRestarted:
    reason: Literal["handback", "stale_recovered"]
    kind: str = field(default="policy_restarted", init=False)


@dataclass(frozen=True)
class ObservationStale:
    sources: tuple[str, ...]
    kind: str = field(default="observation_stale", init=False)


@dataclass(frozen=True)
class EpisodeStarting:
    """An episode is about to start: what `check_start` decides on. `status` has the
    latest status fields of every node, by its name."""

    task: str
    episode_id: int | None
    episode_index: int | None
    dataset_root: str | None
    status: Mapping[str, Mapping[str, Any]]
    kind: str = field(default="episode_starting", init=False)


@dataclass(frozen=True)
class EpisodeSaved:
    """The episode is in the dataset, as `episode_index`. `episode_id` is None for one
    that an earlier run had left to be saved. `warnings`: the quality limits it exceeded."""

    task: str
    episode_id: int | None
    episode_index: int
    dataset_root: str | None
    frames: int
    label: str | None
    metrics: Mapping[str, Any]
    warnings: tuple[str, ...]
    kind: str = field(default="episode_saved", init=False)


@dataclass(frozen=True)
class EpisodeSaveFailed:
    """The episode is not in the dataset. `kept`: where its rows wait for the next run,
    which saves them, or None when they are lost."""

    task: str
    episode_id: int | None
    dataset_root: str | None
    error: str
    kept: str | None = None
    kind: str = field(default="episode_save_failed", init=False)


@dataclass(frozen=True)
class EpisodeDiscarded:
    """The episode was dropped. `node` and `error` say where and why a run ended early."""

    task: str
    episode_id: int | None
    reason: DiscardReason
    error: str = ""
    node: str = ""
    kind: str = field(default="episode_discarded", init=False)


Event = (
    EpisodeStarted
    | EpisodeEnded
    | ControlChanged
    | PolicyRestarted
    | ObservationStale
    | EpisodeStarting
    | EpisodeSaved
    | EpisodeSaveFailed
    | EpisodeDiscarded
)
EVENTS: dict[str, type[Event]] = {
    "episode_started": EpisodeStarted,
    "episode_ended": EpisodeEnded,
    "control_changed": ControlChanged,
    "policy_restarted": PolicyRestarted,
    "observation_stale": ObservationStale,
}
EPISODE_EVENTS: dict[str, type[Event]] = {
    "episode_starting": EpisodeStarting,
    "episode_started": EpisodeStarted,
    "episode_ended": EpisodeEnded,
    "episode_saved": EpisodeSaved,
    "episode_save_failed": EpisodeSaveFailed,
    "episode_discarded": EpisodeDiscarded,
}
BARRIERS = {"episode_started", "control_changed", "policy_restarted"}


def episode_event(payload: Mapping[str, Any]) -> Event:
    """The event that was sent as `dataclasses.asdict(event)`."""
    fields: dict[str, Any] = dict(payload)
    if "warnings" in fields:
        fields["warnings"] = tuple(fields["warnings"])
    build: Any = EPISODE_EVENTS[fields.pop("kind")]
    return build(**fields)
