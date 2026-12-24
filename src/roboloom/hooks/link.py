"""What a hook sends to the session node: `HookLink`, given to it through `connect`.

A call only queues a message. The main loop of the hook's node takes it from the
`HookOutbox` and sends it as `hook_request`; the session node acts on it.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from queue import Empty, SimpleQueue
from typing import TYPE_CHECKING, Any, Literal, get_args

import numpy as np

if TYPE_CHECKING:
    from .types import Scalar

log = logging.getLogger(__name__)
Level = Literal["info", "warn", "error"]
MAX_TEXT = 256


class HookLink:
    """A hook's way to the operator and to the episode's record. Any thread may call it;
    nothing waits for it. Outside a dataflow (`roboloom check-policy`, tests) what a hook
    sends is checked and then dropped."""

    def __init__(self, hook: str = "", put: Callable[[dict], None] | None = None):
        self.hook, self._put = hook, put
        # of the last episode event the hook was given: what `record` is about
        self.episode: int | None = None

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
        """Show the operator `text` (its first 256 characters) with the hook's name."""
        if level not in get_args(Level):
            raise ValueError(
                f"notify: level must be info, warn or error, not {level!r}"
            )
        self._send("notify", text=" ".join(str(text).split())[:MAX_TEXT], level=level)

    def record(self, episode_id: int | None = None, **fields: Scalar) -> None:
        """Add named values (text, finite numbers, booleans) to the `fields` of an
        episode's record, up to 2048 bytes as JSON. By default the episode is that of the
        event being handled; `episode_id` names another one. A value given when the episode
        is saved wins over the hook's of the same name; None takes back an own one."""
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
        self._queue: SimpleQueue[dict[str, Any]] = SimpleQueue()

    def link(self, hook: str) -> HookLink:
        return HookLink(hook, self._queue.put)

    def take(self) -> list[dict[str, Any]]:
        out = []
        while True:
            try:
                out.append(self._queue.get_nowait())
            except Empty:
                return out
