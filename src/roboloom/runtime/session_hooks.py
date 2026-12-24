"""The session node's part of the episode hooks: it tells them what happens to an episode,
holds a `start` until those with `check_start` agree, and does what hooks ask for.

The hooks themselves run in the `hooks` node (`runtime.episode_hooks`), never here: this
node forwards ESTOP. All methods are called by the session node's loop and return at once,
except `finish`. What a hook records after its episode was saved is written on a thread.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from ..config import RobotConfig
from ..core.protocol import Envelope, Publisher
from ..hooks.config import check_timeout_s
from ..hooks.events import EpisodeDiscarded, EpisodeSaved, EpisodeSaveFailed, Event
from ..hooks.link import COMMANDS
from ..recording import episodes
from ..recording.episodes import Field, check_fields
from .episode_events import EpisodeEvents, Why
from .flow import HOOKS, REQUEST_PREFIX, SESSION_EVENTS
from .hook_requests import told

log = logging.getLogger("roboloom.runtime.session_hooks")
CLOSING = "closing"  # after the last event: the hooks node ends once all are handled
START_CHECK = "start_check"  # its answer to `episode_starting`
DRAIN_S = 10.0  # how long the hooks may still work after the recorder has ended
MARGIN_S = 2.0  # ... and how much later than it should the hooks node may answer
REQUESTS = f"{REQUEST_PREFIX}{HOOKS}"
REQUESTS_CLOSED = f"{REQUESTS}_closed"
ENDED = "hooks: their node has ended (see its log): restart required"

Values = dict[str, Field | None]


@dataclass
class _Record:
    """What hooks recorded for one episode, and what of it the episode's record has."""

    values: Values = field(default_factory=dict)
    written: Values = field(default_factory=dict)
    given: frozenset[str] = frozenset()  # names given at the save: they win
    index: int | None = None  # in the dataset, once saved

    def late(self) -> Values:
        """What the record does not have yet."""
        return {
            name: value
            for name, value in self.values.items()
            if name not in self.given and self.written.get(name) != value
        }


@dataclass
class _Held:
    request: dict
    ident: int | None
    deadline: float
    agreed: bool = False


class SessionHooks:
    def __init__(
        self,
        cfg: RobotConfig,
        send: Callable[[str, Envelope], None],
        report: Callable[[dict], None],
    ):
        self._send, self._report = send, report
        self._publisher = Publisher("session")
        self._root = Path(cfg.output)
        self._events = EpisodeEvents(cfg)
        self._records: dict[int, _Record] = {}
        self._timeout_s = check_timeout_s(cfg.hooks)
        self._held: _Held | None = None
        self._connected = True
        self._lines: queue.Queue[tuple[int, Values, Values] | None] = queue.Queue()
        self._problems: queue.SimpleQueue[str] = queue.SimpleQueue()
        self._writer: threading.Thread | None = None

    # -- episodes --------------------------------------------------------------------

    @property
    def starting(self) -> int | None:
        """The id the hooks know the episode by whose `start` was sent last."""
        return self._events.starting

    def sent(
        self, request: Mapping, status: Mapping[str, dict], why: Why | None = None
    ) -> None:
        """`request` went to the nodes. `why`: of a `discard` nobody asked for."""
        if request["command"] == "start":
            self._held = None
        events = self._events.command(request, status, why)
        if (ident := self._events.starting) is not None:
            self._records.setdefault(ident, _Record())
        self._tell(events)

    def reported(self, report: Mapping) -> None:
        """The recorder reported this."""
        self._tell(self._events.report(report))

    def _tell(self, events: list[Event]) -> None:
        for event in events:
            self._publish("episode_event", asdict(event))
            if (
                not isinstance(
                    event, EpisodeSaved | EpisodeSaveFailed | EpisodeDiscarded
                )
                or event.episode_id is None
            ):
                continue
            if not isinstance(event, EpisodeSaved):
                self._records.pop(event.episode_id, None)
            elif record := self._records.get(event.episode_id):
                record.index = event.episode_index
                self._write(record)

    def _publish(self, kind: str, payload: dict[str, Any]) -> None:
        self._send(SESSION_EVENTS, self._publisher.make(kind, payload))

    # -- the check before a start ----------------------------------------------------

    def hold(self, request: dict, status: Mapping[str, dict]) -> bool:
        """Ask the hooks with `check_start` about this `start`, which then waits for
        `agreed`. False when there are none."""
        if not self._connected:
            self._report({**request, "warning": ENDED})
            return True
        if not self._timeout_s:
            return False
        event = self._events.ask(request, status)
        self._publish("episode_event", asdict(event))
        assert event.episode_id is not None
        self._records[event.episode_id] = _Record()
        deadline = time.monotonic() + self._timeout_s + MARGIN_S
        self._held = _Held(request, event.episode_id, deadline)
        return True

    def refuse(self, why: str) -> None:
        """The held `start` does not go out."""
        held, self._held = self._held, None
        if (ident := self._events.forget()) is not None:
            self._records.pop(ident, None)
        if held is not None:
            self._report({**held.request, "warning": why})

    def cancel(self, by: str) -> None:
        """Something newer than the held start: it must not come after it."""
        if self._held is not None:
            self.refuse(f"not started: {by} came before the hooks' answer")

    def agreed(self) -> dict | None:
        """The held `start` once the hooks agree. The session sends it, or refuses it."""
        if self._held is None:
            return None
        if not self._held.agreed and time.monotonic() > self._held.deadline:
            within = self._timeout_s + MARGIN_S
            self.refuse(f"hooks: no answer to the start within {within:g} s")
            return None
        return self._held.request if self._held.agreed else None

    # -- what the hooks send ---------------------------------------------------------

    def take(self, event_id: str, msg: Envelope | None) -> None:
        """An input of the session from the hooks node: a message, or that it has ended."""
        try:
            self._take(event_id, msg)
        except Exception:  # what a hook sends must not end the node that forwards ESTOP
            log.exception("a message of the hooks")

    def _take(self, event_id: str, msg: Envelope | None) -> None:
        self._report_problems()
        if event_id == REQUESTS_CLOSED:
            self._connected = False
            self.refuse(ENDED)
        elif msg is not None and msg.kind == START_CHECK:
            held = self._held
            if held is None or msg.payload["id"] != held.ident:
                return  # cancelled meanwhile
            if msg.payload["refused"]:
                self.refuse(msg.payload["refused"])
            else:
                held.agreed = True
        elif msg is not None:
            self._ask(msg.payload)

    def _ask(self, message: Mapping) -> None:
        hook, command = message["hook"], message["command"]
        if command == "record":
            self._record(hook, message["episode"], message["fields"])
        elif command == "notify":  # after the recorder has ended; else `HookRequests`
            self._report(told(message))
        elif command in COMMANDS:
            log.info("hook %s: %s asked for after the last episode", hook, command)
        else:
            log.warning("hook %s: unknown request %r", hook, command)

    # -- the fields hooks record -----------------------------------------------------

    def _record(self, hook: str, ident: int, fields: Values) -> None:
        record = self._records.get(ident)
        if record is None:  # it was not started, not saved, or never existed
            log.info(
                "hook %s: episode %s has no record; dropped %s", hook, ident, fields
            )
            return
        values = {**record.values, **fields}
        try:
            check_fields(values)
        except ValueError as exc:
            self._report({"note": f"{hook}: not recorded: {exc}", "level": "warn"})
            return
        record.values = values
        if record.index is not None:
            self._write(record)

    def fields(self, given: Mapping[str, Field | None] | None) -> dict[str, Field]:
        """The fields a `save` (or a discarded run that counts) sent now carries: what
        hooks recorded, under those `given` with it. Hooks never make a save fail."""
        named = check_fields(given)
        ident = self._events.current
        record = self._records.get(ident) if ident is not None else None
        if record is None:
            return named
        record.given = frozenset(given or ())
        try:
            named = check_fields({**record.values, **(given or {})})
        except ValueError as exc:
            note = f"what the hooks recorded is left out: {exc}"
            self._report({"note": note, "level": "warn"})
            record.given |= record.values.keys()
        record.written = dict(named)
        return named

    def _write(self, record: _Record) -> None:
        """Add what came too late for the save, in a line of its own."""
        late = record.late()
        if not late or record.index is None:
            return
        before = {name: record.written.get(name) for name in late}
        record.written |= late
        if self._writer is None:
            self._writer = threading.Thread(
                target=self._write_lines, name="hook-fields", daemon=True
            )
            self._writer.start()
        self._lines.put((record.index, late, before))

    def _write_lines(self) -> None:
        while (line := self._lines.get()) is not None:
            index, late, before = line
            try:
                now = episodes.read(self._root).get(index, {}).get("fields") or {}
                # what `roboloom label` has changed in the meantime is the operator's
                fields = {n: v for n, v in late.items() if now.get(n) == before[n]}
                if fields:
                    episodes.label(self._root, index, fields=fields)
            except Exception as exc:  # noqa: BLE001 - told; the episode itself is saved
                self._problems.put(
                    f"episode {index}: not recorded what its hooks added: {exc}"
                )

    def _report_problems(self) -> None:
        while not self._problems.empty():
            self._report({"note": self._problems.get(), "level": "warn"})

    # -- the end ---------------------------------------------------------------------

    def finish(self, event: Callable[[], tuple[str | None, Envelope | None]]) -> None:
        """The recorder has ended: send the last events, then take what the hooks still
        send (read with `event`) until their node has ended."""
        try:
            self._tell(self._events.close())
            self._publish(CLOSING, {})
            deadline = time.monotonic() + DRAIN_S + MARGIN_S
            while self._connected and time.monotonic() < deadline:
                event_id, msg = event()
                if event_id in (REQUESTS, REQUESTS_CLOSED):
                    self.take(event_id, msg)
            if self._writer is not None:
                self._lines.put(None)
                self._writer.join(MARGIN_S)
            self._report_problems()
        except Exception:  # the session node still has to clean up
            log.exception("the last events of the hooks")
