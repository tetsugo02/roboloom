"""What hooks ask of the session (`hooks.link.HookLink`), from a policy node or the `hooks`
node: the session node shows what they say, and decides on their `teleop` and `stop`.

No code of a hook runs here. `HookRequests` follows the commands the session node sends, so
that nothing a hook asked for comes after ESTOP, after the episode it was asked in, or
against a newer command of the operator. A `teleop` that passes goes out like the operator's
own. A `stop` is told to the process that runs the episode (`Session.stop_request`), which
ends it as when its time is up and decides on the save: that process would go on recording
an episode that had been stopped behind its back.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field

from ..config import RobotConfig
from ..controllers.teleop import teleop_mode
from ..core.protocol import Envelope, Publisher
from ..hooks.link import COMMANDS, HookOutbox
from .flow import HOOK_REQUEST, HOOKS, REQUEST_PREFIX, hook_nodes

log = logging.getLogger("roboloom.runtime.hook_requests")
MAX_WAITING = 100  # requests not decided yet; more are dropped
MAX_RECORDS = 500  # in one message: reading it must not hold up an ESTOP
# the operator's commands an older request must not come after
OPERATOR = ("teleop", "policy", "stop", "discard", "estop", "release", "home", "quit")


def messages(publisher: Publisher, outbox: HookOutbox) -> list[Envelope]:
    """What the hooks of a node have sent, with the time each did, for the session.

    dora drops what overflows the session's input (`flow.HOOK_QUEUE`), and a hook may
    record many values at once. So up to MAX_RECORDS `record` messages in a row are one
    here: the first, with the others as its `more` (`recorded`). The rate of all others is
    limited (`hooks.link`)."""
    out: list[Envelope] = []
    first: dict | None = None
    for sent_ns, message in outbox.stamped():
        if message["command"] != "record":
            first = None
        elif first is not None and len(first.get("more", ())) < MAX_RECORDS - 1:
            first.setdefault("more", []).append(message)
            continue
        else:
            first = message
        out.append(publisher.make(HOOK_REQUEST, message, sent_ns))
    return out


def recorded(message: Mapping) -> Iterator[Mapping]:
    """The `record` messages in this one, in the order the hooks sent them."""
    yield message
    yield from message.get("more", ())


def told(message: Mapping) -> dict:
    """The report of a `notify`."""
    text, hook = message["text"], message["hook"]
    return {"note": f"{hook}: {text}", "level": message["level"], "hook": hook}


def _allowed(cfg: RobotConfig, node: str) -> set[str]:
    if node == HOOKS and cfg.hooks:
        lists = [hook.get("requests", ()) for hook in cfg.hooks]
    else:
        lists = [e.requests for e in getattr(cfg.controllers[node], "hook_entries", ())]
    return {command for requests in lists for command in requests}


@dataclass
class _Episode:
    idents: tuple[int | None, ...]  # of its `start`, and what the hooks node calls it
    started_ns: int
    open: bool = True
    asked: list[dict] = field(default_factory=list)  # for its record


@dataclass
class _Request:
    node: str
    message: Mapping
    asked_ns: int

    @property
    def key(self) -> tuple[str, str, str]:
        return self.node, self.message["hook"], self.message["command"]


class HookRequests:
    """All methods are called by the session node's loop and return at once."""

    def __init__(
        self,
        cfg: RobotConfig,
        report: Callable[[dict], None],
        teleop_warning: Callable[[RobotConfig, str, dict, int], str | None],
    ):
        self._cfg, self._report = cfg, report
        self._teleop_warning = teleop_warning  # the check of the operator's `teleop`
        self.inputs = {f"{REQUEST_PREFIX}{name}": name for name in hook_nodes(cfg)}
        # what the YAML allows some hook of each node; the link knows it for each hook
        self._allowed = {name: _allowed(cfg, name) for name in self.inputs.values()}
        self._waiting: list[_Request] = []
        self._episode: _Episode | None = None
        self._driver = ""  # who was told to drive: "policy" or "teleop"
        self._operator, self._operator_ns = "", 0  # the last command, and when
        self._ended = ""  # ESTOP or release was sent: the followers stay latched
        # answered until the control changes, or told until the next episode
        self._answered: set[tuple[str, str, str]] = set()
        self._told: set[tuple[str, str, str]] = set()

    @property
    def asked(self) -> list[dict]:
        """What was asked for in the last episode and how it was answered (`requests` of
        its record)."""
        return self._episode.asked if self._episode is not None else []

    def sent(self, request: Mapping, now: int, hooks_id: int | None = None) -> None:
        """`request` went to the nodes. `hooks_id`: of a `start`, the episode's id as the
        hooks node has it (one typed into the FIFO has none of its own)."""
        command = request["command"]
        if command == "start":
            self._episode = _Episode((request.get("id"), hooks_id), now)
            self._driver = "policy"
            self._answered.clear()
            self._told.clear()
        elif command in ("stop", "discard", "quit"):
            self._close()
        elif command in ("estop", "release"):
            self._ended = "ESTOP" if command == "estop" else "release"
        elif command in ("teleop", "policy"):
            self._driver = command
            self._answered.clear()
        if command in OPERATOR and "requested_by" not in request:
            self._operator, self._operator_ns = command, now

    def reported(self, report: Mapping) -> None:
        """The recorder reported this."""
        if report.get("command") == "start" and not report.get("ok"):
            self._close()  # nobody records it: the operator's process stops it

    def _close(self) -> None:
        if self._episode is not None:
            self._episode.open = False

    def take(self, event_id: str | None, msg: Envelope | None) -> bool:
        """Whether this input of the session is one for here. What hooks say is shown at
        once; what they ask for waits for `decide`."""
        node = self.inputs.get(event_id or "")
        if node is None or msg is None or msg.kind != HOOK_REQUEST:
            return False
        try:
            return self._take(node, msg)
        except Exception:  # what a hook sends must not end the node that forwards ESTOP
            log.exception("a message of the hooks")
            return True

    def _take(self, node: str, msg: Envelope) -> bool:
        request = _Request(node, msg.payload, msg.t_capture_ns)
        command = msg.payload["command"]
        if command == "notify":
            self._report(told(msg.payload))
        elif command in COMMANDS:
            if len(self._waiting) < MAX_WAITING:
                self._waiting.append(request)
        elif node == HOOKS and self._cfg.hooks:
            return False  # `record` is for `SessionHooks`
        else:
            for each in recorded(msg.payload):
                hook, key = each["hook"], (node, each["hook"], command)
                if key in self._told:
                    continue
                self._told.add(key)
                text = (
                    f"{hook}: {command} is for episode hooks; a policy's hook uses "
                    "ctx.note"
                )
                self._report({"note": text, "level": "warn", "hook": hook})
        return True

    def decide(
        self,
        latest: dict[str, dict],
        now: int,
        forward: Callable[[dict], None],
    ) -> None:
        """Answer what was asked for. The caller has read the operator's commands after it
        took the requests, so that a command which came first is known here."""
        waiting, self._waiting = self._waiting, []
        for request in waiting:
            try:
                self._decide(request, latest, now, forward)
            except Exception:
                log.exception("a request of a hook")

    def _decide(
        self,
        request: _Request,
        latest: dict[str, dict],
        now: int,
        forward: Callable[[dict], None],
    ) -> None:
        if request.key in self._answered:
            return
        message, episode = request.message, self._episode
        hook, command, reason = message["hook"], message["command"], message["text"]
        asks = f"{hook} asks {'to stop' if command == 'stop' else 'for teleop'}"
        why = f" ({reason})" if reason else ""
        if (
            episode is None
            or not episode.open
            or request.asked_ns < episode.started_ns
            or message["episode"] not in (None, *episode.idents)
        ):
            if request.key not in self._told:
                self._told.add(request.key)
                text = f"{asks}{why}: ignored, its episode is not running"
                self._report({"note": text, "level": "info"})
            return
        refused, level = self._refusal(request, episode, latest, now)
        episode.asked.append(
            {
                "t_s": round((request.asked_ns - episode.started_ns) / 1e9, 3),
                "hook": hook,
                "command": command,
                "reason": reason,
                "accepted": not refused,
                "refused": refused,
            }
        )
        if refused:
            text = f"{asks}{why}: refused, {refused}"
            self._report({"note": text, "level": level, "hook": hook})
        elif command == "teleop":
            forward(
                {
                    "command": command,
                    "task": "",
                    "requested_by": hook,
                    "reason": reason,
                }
            )
            text = f"{hook} hands over to the leader{why}"
            self._report({"note": text, "level": "warn", "hook": hook})
        else:
            text, ident = f"{asks}: {reason}" if reason else asks, episode.idents[0]
            asked = {"command": command, "hook": hook, "reason": reason}
            self._report(
                {
                    "note": text,
                    "level": "warn",
                    "hook": hook,
                    "hook_request": {**asked, "episode": ident},
                }
            )
            if ident is None:  # typed into the FIFO: no process runs this episode
                forward({"command": "stop", "task": "", "requested_by": hook})
        if request.asked_ns > self._operator_ns:  # else asked again, it is a new one
            self._answered.add(request.key)

    def _refusal(
        self, request: _Request, episode: _Episode, latest: dict[str, dict], now: int
    ) -> tuple[str, str]:
        """Why not, and the level it is told at; an empty text when it may."""
        command = request.message["command"]
        if self._ended:
            return f"{self._ended} was sent", "info"
        if request.asked_ns <= self._operator_ns:
            return f"the operator's {self._operator} came first", "info"
        if not request.message["allowed"] or command not in self._allowed[request.node]:
            return "requests: in its YAML entry does not allow it", "warn"
        if command == "stop":
            return "", ""
        mode = teleop_mode(self._cfg.controllers)
        policy = mode.policy if mode is not None else None
        if policy is not None:
            if getattr(self._cfg.controllers[policy], "teleop_sync", None) is not None:
                return "with teleop_sync only the operator starts a takeover", "warn"
            if self._driver == "teleop":
                return "the leader drives already", "info"
            fields = latest.get(policy, {}).get("fields", {})
            ident = fields.get("episode")
            if (
                ident is not None
                and ident in episode.idents
                and fields.get("running") is False
            ):
                return "the policy has stopped", "warn"
        warning = self._teleop_warning(self._cfg, command, latest, now)
        return warning or "", "warn"
