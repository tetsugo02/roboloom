"""What a hook sends to the session node: `HookLink`, given to it through `connect`.

A call only queues a message. The main loop of the hook's node takes it from the
`HookOutbox` and sends it as `hook_request`; the session node acts on it
(`runtime.hook_requests`).
"""

from __future__ import annotations

import logging
import threading
import time
from collections import Counter
from collections.abc import Callable, Sequence
from queue import Empty, SimpleQueue
from typing import TYPE_CHECKING, Any, Literal, get_args

import numpy as np

if TYPE_CHECKING:
    from .events import Event
    from .types import Scalar

log = logging.getLogger(__name__)
Level = Literal["info", "warn", "error"]
Command = Literal["teleop", "stop"]
COMMANDS: tuple[str, ...] = get_args(Command)  # what `hooks[].requests` may allow
MAX_TEXT = 256
# A hook may say the same in every period. The operator reads it again after REPEAT_NS, and
# at most MAX_NOTES other texts of its level in that time; a request goes out again after
# ASK_AGAIN_NS (the session node answers it once until the control changes).
REPEAT_NS = 5_000_000_000
MAX_NOTES = 5
ASK_AGAIN_NS = 200_000_000


def _line(text: object) -> str:
    return " ".join(str(text).split())


class HookLink:
    """A hook's way to the operator, to the course of the episode and to its record. Any
    thread may call it; nothing waits for it. Where no session is (on a policy server, in
    a test of the hook) what it sends is checked and then dropped."""

    def __init__(
        self,
        hook: str = "",
        put: Callable[[dict], None] | None = None,
        requests: Sequence[str] = (),
        clock: Callable[[], int] = time.monotonic_ns,
    ):
        self.hook, self._put = hook, put
        self.requests = tuple(requests)  # what the YAML allows it to ask for
        # of the last episode event the hook was given: what `record` is about
        self.episode: int | None = None
        # The episode started last: what `request` is about. The thread that handles the
        # events can be behind; what a handler asks is about the one it has got to.
        self._started: int | None = None
        self._reached: int | None = None
        self._handler: int | None = None  # that thread
        self._clock, self._lock = clock, threading.Lock()
        self._told: dict[tuple[int | None, str, str], int] = {}  # texts -> when
        self._asked: dict[str, tuple[int | None, int]] = {}  # command -> episode, when
        self._left_out: Counter[str] = Counter()  # by level, since the last one shown

    def started(self, episode: int | None) -> None:
        """For the hook's node: this episode starts; its event may have to wait."""
        self._started = episode

    def handling(self, event: Event) -> None:
        """For the hook's node: this thread now gives the hook this episode event."""
        self._handler = threading.get_ident()
        self.episode = getattr(event, "episode_id", None)
        if event.kind == "episode_started":
            self._reached = self.episode

    def _send(self, command: str, **fields: Any) -> None:
        if self._put is None:
            log.debug("hook link: not connected, %s dropped", command)
            return
        message: dict[str, Any] = {
            "hook": self.hook,
            "command": command,
            "episode": self.episode,
            "text": "",
            "level": "info",
            "fields": {},
        }
        self._put(message | fields)

    def notify(self, text: str, level: Level = "info") -> None:
        """Show the operator `text` (its first 256 characters) with the hook's name. With
        `bell: true` it rings, too: once, twice for "warn", three times for "error". The
        same text is shown again after 5 s or in the next episode, so a `step` may call
        this in every period; at most 5 texts of a level are shown in 5 s."""
        if level not in get_args(Level):
            raise ValueError(
                f"notify: level must be info, warn or error, not {level!r}"
            )
        text = _line(text)[:MAX_TEXT]
        now, key = self._clock(), (self.episode, level, text)
        with self._lock:
            self._told = {
                k: t for k, t in self._told.items() if 0 <= now - t < REPEAT_NS
            }
            if key in self._told:
                return
            if sum(told == level for _, told, _ in self._told) >= MAX_NOTES:
                self._left_out[level] += 1
                return
            self._told[key] = now
            left_out = self._left_out.pop(level, 0)
        if left_out:
            more = f" (+{left_out} not shown)"
            text = text[: MAX_TEXT - len(more)] + more
        self._send("notify", text=text, level=level)

    def request(self, command: Command, reason: str = "") -> None:
        """Ask to end the running episode ("stop") or to hand it over to the operator's
        leader ("teleop"), as the operator does, with the same checks. Needs `requests:` in
        the YAML; what the operator does, and ESTOP, come first. The answer is shown and
        kept in the episode's record. Asking in every period counts once, until the control
        changes or the next episode starts. An event handler that is behind asks about the
        episode it has got to, and in vain once that is over."""
        if command not in COMMANDS:
            raise ValueError(f"request: expected teleop or stop, not {command!r}")
        now, behind = self._clock(), threading.get_ident() == self._handler
        episode = self._reached if behind else self._started
        with self._lock:
            last, asked = self._asked.get(command, (None, now - ASK_AGAIN_NS))
            if last == episode and 0 <= now - asked < ASK_AGAIN_NS:
                return
            self._asked[command] = episode, now
        text, allowed = _line(reason)[:MAX_TEXT], command in self.requests
        self._send(command, episode=episode, text=text, allowed=allowed)

    def record(self, episode_id: int | None = None, **fields: Scalar) -> None:
        """Add named values (text, finite numbers, booleans) to the `fields` of an
        episode's record, up to 2048 bytes as JSON: values are kept in their order as long
        as they fit, and a note names the others. By default the episode is that of the
        event being handled; `episode_id` names another one. A value given when the episode
        is saved wins over the hook's of the same name; None takes back an own one. Only
        for episode hooks: a policy's hook keeps values with `StepContext.note`."""
        from ..recording.episodes import check_fields

        named = {
            k: v.item() if isinstance(v, np.generic) else v for k, v in fields.items()
        }
        check_fields(named)
        if episode_id is not None and not isinstance(episode_id, (int, np.integer)):
            raise ValueError(
                "record: give the values by name, as in record(cup='red'); the first "
                f"argument is the episode_id of an event, not {episode_id!r}"
            )
        episode = self.episode if episode_id is None else int(episode_id)
        if self._put is not None and episode is None:
            raise ValueError(
                "record: which episode? None has started yet, or it is one of an earlier "
                "run (its episode_id is None)"
            )
        self._send("record", episode=episode, fields=named)


class HookOutbox:
    """The messages of a node's hooks, for its main loop to send."""

    def __init__(self) -> None:
        self._queue: SimpleQueue[tuple[int, dict[str, Any]]] = SimpleQueue()
        self.clock: Callable[[], int] = time.monotonic_ns  # for how often is too often

    def _put(self, message: dict[str, Any]) -> None:
        self._queue.put((time.monotonic_ns(), message))

    def link(self, hook: str, requests: Sequence[str] = ()) -> HookLink:
        return HookLink(hook, self._put, requests, lambda: self.clock())

    def stamped(self) -> list[tuple[int, dict[str, Any]]]:
        """The messages since the last call, each with the time the hook sent it at."""
        out = []
        while True:
            try:
                out.append(self._queue.get_nowait())
            except Empty:
                return out

    def take(self) -> list[dict[str, Any]]:
        return [message for _, message in self.stamped()]
