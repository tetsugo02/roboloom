"""The events of an episode, from what the session node sees anyway: the commands it sends
to the nodes and the recorder's reports. No dora and no hook code here.

After `episode_started` come one `episode_ended` and then exactly one of `episode_saved`,
`episode_save_failed` and `episode_discarded`. With background saving that last one can
arrive after the `episode_started` of the next episode, so `episode_id` tells which episode
an event belongs to.
"""

from __future__ import annotations

import itertools
import time
from collections.abc import Mapping
from dataclasses import dataclass, field

from ..config import RobotConfig
from ..controllers.policy import PolicyController
from ..hooks.events import (
    DiscardReason,
    EndReason,
    EpisodeDiscarded,
    EpisodeEnded,
    EpisodeSaved,
    EpisodeSaveFailed,
    EpisodeStarted,
    EpisodeStarting,
    Event,
)
from ..recording.metrics import assess

Why = tuple[DiscardReason, str, str]  # reason, node, error
SHUTDOWN: Why = ("shutdown", "", "")
END_REASONS: dict[DiscardReason, EndReason] = {
    "estop": "estop",
    "interrupt": "interrupted",
    "discarded": "discarded",
    "shutdown": "shutdown",
}  # of an episode discarded while it was recorded; any other one failed


@dataclass
class _Episode:
    ident: int  # of its `start` command; negative for one typed into the FIFO
    task: str
    index: int | None
    started_at: float = 0.0
    t0: float = field(default_factory=time.monotonic)
    estop: bool = False  # sent while it was recorded
    ended: bool = False


class EpisodeEvents:
    """Follows the episodes. Each method returns the events to send, in order."""

    def __init__(self, cfg: RobotConfig):
        self.cfg = cfg
        self.root = cfg.output
        self._idents = itertools.count(-1, -1)
        self._asked: _Episode | None = None  # its start waits for the hooks
        self._starting: _Episode | None = None  # `start` was sent, not yet reported
        self._episode: _Episode | None = None  # recorded, or stopped and to be decided
        self._saving: dict[int, _Episode] = {}  # by the id of their `save`
        self._why: Why | None = None  # of the `discard` that was sent
        self._quitting = False

    @property
    def current(self) -> int | None:
        """The id of the episode a `save` or a `discard` sent now is about."""
        return self._episode.ident if self._episode is not None else None

    @property
    def starting(self) -> int | None:
        """The id of the episode whose `start` was sent last and is not reported yet."""
        return self._starting.ident if self._starting is not None else None

    def _open(self, request: Mapping) -> _Episode:
        ident = request.get("id")
        return _Episode(
            next(self._idents) if ident is None else ident,
            request["task"],
            request.get("episode_index"),
        )

    def ask(self, request: Mapping, status: Mapping[str, dict]) -> EpisodeStarting:
        """The event for the hooks that decide on this `start`; the start itself follows
        as a command, or `forget`."""
        self._asked = episode = self._open(request)
        fields = {name: item["fields"] for name, item in status.items()}
        return EpisodeStarting(
            episode.task, episode.ident, episode.index, self.root, fields
        )

    def forget(self) -> int | None:
        """The start that was asked about does not come. Returns its episode's id."""
        asked, self._asked = self._asked, None
        return asked.ident if asked is not None else None

    def command(
        self, request: Mapping, status: Mapping[str, dict], why: Why | None = None
    ) -> list[Event]:
        """`request` was sent to the nodes. `why`: of a `discard` nobody asked for."""
        command, episode = request["command"], self._episode
        if command == "start":
            self._starting, self._asked = self._asked or self._open(request), None
            self._starting.index = request.get("episode_index")
        elif command == "estop":
            for opened in (self._starting, episode):
                if opened is not None and not opened.ended:
                    opened.estop = True
        elif command == "save" and episode is not None:
            self._saving[request["id"]] = episode
        elif command == "discard":
            self._why = why or self._discarded_by(request.get("aborted"), status)
        elif command == "quit":
            self._quitting = True
            if episode is not None and episode not in self._saving.values():
                return self._drop()  # the recorder does so, without a report
        return []

    def report(self, report: Mapping) -> list[Event]:
        """`report` came from the recorder."""
        command, episode = report.get("command"), self._episode
        if command == "start" and self._starting is not None:
            opened, self._starting = self._starting, None
            if not report.get("ok"):
                return []
            opened.started_at, opened.t0 = time.time(), time.monotonic()
            self._episode = opened
            return [
                EpisodeStarted(
                    opened.task,
                    opened.index,
                    self.root,
                    opened.started_at,
                    opened.ident,
                )
            ]
        if command == "saved":
            return [self._saved(self._pop(report.get("save_id")), report)]
        if command == "save":
            return self._answered_save(report)
        if command == "discard":
            if report.get("ok"):
                return self._drop()  # nothing when no episode was open
            self._why = None
        if episode is None:
            return []
        if command == "stop" and report.get("ok"):
            return [self._end(episode, "estop" if episode.estop else "stopped")]
        if command == "stop" and report.get("dropped"):  # its rows could not be written
            self._episode, error = None, str(report.get("error"))
            failed = EpisodeSaveFailed(episode.task, episode.ident, self.root, error)
            return [self._end(episode, "failed", error), failed]
        return []

    def close(self) -> list[Event]:
        """The recorder has ended: what becomes of the episodes without a report."""
        saving, self._saving = list(self._saving.values()), {}
        events: list[Event] = []
        if self._episode is not None and self._episode not in saving:
            events += self._drop()
        self._episode = None
        error = "the recorder ended before it reported the save"
        return events + [
            EpisodeSaveFailed(e.task, e.ident, self.root, error) for e in saving
        ]

    def _pop(self, save_id: int | None) -> _Episode | None:
        return None if save_id is None else self._saving.pop(save_id, None)

    def _answered_save(self, report: Mapping) -> list[Event]:
        if report.get("queued"):  # `saved` follows
            self._episode = None
            return []
        episode = self._pop(report.get("id"))
        if episode is None:
            return []
        if "saved_frames" in report or report.get("dropped"):
            self._episode = None
            return [self._saved(episode, report)]
        # refused: it can be saved again, but not once the recorder ends
        return self._drop() if self._quitting else []

    def _saved(self, episode: _Episode | None, report: Mapping) -> Event:
        ident = episode.ident if episode is not None else None
        task = report.get("task") or (episode.task if episode is not None else "")
        if "error" in report:
            return EpisodeSaveFailed(
                task, ident, self.root, str(report["error"]), report.get("kept")
            )
        metrics = report.get("metrics") or {}
        return EpisodeSaved(
            task,
            ident,
            report.get("index", report["episodes"] - 1),
            self.root,
            report["saved_frames"],
            report.get("label"),
            metrics,
            tuple(assess(metrics, self.cfg.quality)),
        )

    def _end(self, episode: _Episode, reason: EndReason, error: str = "") -> Event:
        episode.ended = True
        return EpisodeEnded(
            task=episode.task,
            reason=reason,
            error=error,
            episode_index=episode.index,
            dataset_root=self.root,
            steps=None,
            commands=None,
            interventions=None,
            intervention_s=None,
            filtered_steps=None,
            started_at=episode.started_at,
            duration_s=round(time.monotonic() - episode.t0, 3),
            episode_id=episode.ident,
        )

    def _drop(self) -> list[Event]:
        """The open episode was discarded, for the reason its `discard` had."""
        episode, self._episode = self._episode, None
        reason, node, error = self._why or SHUTDOWN
        self._why = None
        if episode is None:
            return []
        dropped = EpisodeDiscarded(episode.task, episode.ident, reason, error, node)
        if episode.ended:
            return [dropped]
        return [self._end(episode, END_REASONS.get(reason, "failed"), error), dropped]

    def _discarded_by(self, aborted: Mapping | None, status: Mapping[str, dict]) -> Why:
        """Why the open episode is discarded. A `discard` says so itself for a run that
        ended early and counts (`runtime.session.aborted_by`). One without it can still
        be of such a run, e.g. of an unsaved one: then the nodes' status tells."""
        if aborted:
            return aborted["ended"], aborted["node"], aborted["reason"]
        episode = self._episode or self._starting
        if episode is None or episode.ended:
            return "discarded", "", ""
        if episode.estop:
            return "estop", "", "ESTOP from the operator"
        fields = {name: item.get("fields", {}) for name, item in status.items()}
        for name in self.cfg.followers:
            mode = fields.get(name, {}).get("mode")
            if mode in ("FAULT", "ESTOP"):
                why = str(fields[name].get("reason") or "")
                return ("fault" if mode == "FAULT" else "estop"), name, why
        for name, controller in self.cfg.controllers.items():
            said = fields.get(name, {})
            refused = said.get("ended") in ("failed", "refused")
            if said.get("state") == "failed" or (
                refused and said.get("episode") == episode.ident
            ):
                policy = isinstance(controller, PolicyController)
                why = str(said.get("error") or "")
                return ("policy" if policy else "controller"), name, why
        return "discarded", "", ""
