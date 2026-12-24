"""The `hooks` node: the episode hooks (`hooks:` of the configuration) in a process of
their own.

It gets the events of every episode from the session node, whatever drives the robot, and
gives them to each hook on that hook's own thread, in order. A slow hook, or one that
raises, therefore holds back neither the robot nor the other hooks. Only a hook with
`check_start: true` is waited for, before an episode starts (`check_start`).

The node ends when the session node says that there are no more events, not on `quit`: the
last episodes are saved after it. What the hooks send (`hooks.link`) leaves through the
main loop here.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..config import RobotConfig
from ..core import node_log
from ..core.protocol import Publisher
from ..core.status import StatusReporter
from ..errors import ConfigError
from ..hooks import HookChain, HookSpec
from ..hooks.config import BoundHook, build_episode_hooks
from ..hooks.events import EpisodeStarting, Event, episode_event
from ..hooks.link import HookOutbox
from ..recording.schema import state_names
from . import hook_requests
from .events import _decode_event, _events, _send
from .flow import HOOK_REQUEST, HOOKS
from .session_hooks import CLOSING, DRAIN_S, START_CHECK

log = logging.getLogger("roboloom.runtime.episode_hooks")


def hook_spec(cfg: RobotConfig) -> HookSpec:
    """What an episode hook is told of the robot: the entries of the recorded action and
    the dataset's rate. It gets no observations and no commands."""
    fps = cfg.dataset_fps
    return HookSpec(
        names=tuple(state_names(cfg.followers)),
        units=tuple(f.unit for f in cfg.followers.values() for _ in f.joint_names),
        hold=(),
        observation={},
        rate_hz=fps,
        command_hz=fps,
        dataset_fps=fps,
        sources=(),
    )


@dataclass
class _Question:
    """One hook asked whether an episode may start."""

    hook: str
    delivery: Any  # hooks.runner._Delivery
    timeout_s: float
    asked: float

    def refusal(self, now: float) -> str | None:
        """Why not; empty when it may; None while the hook has not answered."""
        if self.delivery.done.is_set():
            why = self.delivery.refusal
            return f"{self.hook}: {why}" if why else ""
        if now - self.asked < self.timeout_s:
            return None
        return (
            f"{self.hook}: no answer to the start within {self.timeout_s:g} s "
            "(its check, or an event before it, is still running)"
        )


class EpisodeHooks:
    """The hooks of one run. Its methods return at once; the hooks work on threads."""

    def __init__(self, cfg: RobotConfig):
        self.cfg = cfg
        self.outbox = HookOutbox()
        self.state, self.error = "loading", ""
        self._entries = cfg.hooks or []
        self._chain = HookChain()
        self._built: list[BoundHook] = []
        self._waiting: list[Event] = []  # until the hooks are loaded
        self._questions: list[_Question] = []
        self._asked: int | None = None  # the episode they are about
        self._loader = threading.Thread(target=self._load, name="load", daemon=True)
        self._loader.start()

    def _load(self) -> None:
        """Import and build the hooks: slow for one that imports torch, say."""
        try:
            self._built = build_episode_hooks(
                self._entries,
                hook_spec(self.cfg),
                self.outbox.link,
                [str(Path(self.cfg.path).parent)],
            )
        except BaseException as exc:
            log.exception("loading the hooks failed")
            known = str(exc) if isinstance(exc, ConfigError) else ""
            self.error = known or f"{type(exc).__name__}: {exc}"  # never empty
        node_log.recapture()  # a hook may have set up logging for itself

    def poll(self) -> None:
        """Take over the hooks once they are loaded."""
        if self.state != "loading" or self._loader.is_alive():
            return
        self.state = "failed" if self.error else "ready"
        if self.state == "ready":
            self._chain = HookChain(self._built)
        waiting, self._waiting = self._waiting, []
        for event in waiting:
            self.handle(event)

    def handle(self, event: Event) -> None:
        if self.state == "loading":
            self._waiting.append(event)
        elif not isinstance(event, EpisodeStarting):
            self._chain.emit(event)  # nothing waits: no hook here has a step
        elif self.state == "ready":  # else the session refuses every start
            now = time.monotonic()
            self._asked = event.episode_id
            self._questions = [
                _Question(
                    hook.bound.name,
                    hook.put(event, ask=True),
                    settings["timeout_s"],
                    now,
                )
                for hook, settings in zip(
                    self._chain.entries, self._entries, strict=True
                )
                if settings["check_start"]
            ]

    def answer(self) -> dict[str, Any] | None:
        """The answer to the last `EpisodeStarting`, once: when a hook refuses it, or all
        agree."""
        if not self._questions:
            return None
        now = time.monotonic()
        said = [question.refusal(now) for question in self._questions]
        refused = next((why for why in said if why), "")
        if not refused and None in said:
            return None
        self._questions = []
        return {"id": self._asked, "refused": refused}

    @property
    def asking(self) -> bool:
        return bool(self._questions)

    def status(self) -> tuple[dict[str, Any], str]:
        """The node's status fields and their level."""
        hooks: dict[str, dict[str, Any]] = {}
        for (name, stats), entry in zip(
            self._chain.summaries().items(), self._chain.entries, strict=True
        ):
            hooks[name] = {
                "errors": stats["errors"],
                "last_error": stats["last_error"],
                "queued": entry.queued,
            }
        failing = any(hook["errors"] for hook in hooks.values())
        fields = {"state": self.state, "error": self.error, "hooks": hooks}
        if (self.error or failing) and (path := node_log.path_for(HOOKS)) is not None:
            fields["log"] = str(path)
        return fields, "error" if self.error else "warn" if failing else "ok"

    def closer(self) -> threading.Thread:
        """A thread that lets the hooks work off their events and closes them."""
        thread = threading.Thread(
            target=self._chain.close, args=(DRAIN_S,), name="close", daemon=True
        )
        thread.start()
        return thread

    def tell_unhandled(self) -> None:
        """Say which hooks did not get through their events in time."""
        for entry in self._chain.entries:
            if entry.queued:
                self.outbox.link(entry.bound.name).notify(
                    f"{entry.queued} events not handled {DRAIN_S:g} s after the end",
                    "warn",
                )


def run(node, cfg: RobotConfig) -> None:
    """The node's loop. Its first status goes out before a hook is loaded."""
    publisher = Publisher(HOOKS)
    status = StatusReporter(publisher, HOOKS)
    hooks = EpisodeHooks(cfg)

    def send() -> None:
        for message in hook_requests.messages(publisher, hooks.outbox):
            _send(node, HOOK_REQUEST, message)

    def take(node):  # sooner while a start waits for the answer
        return _decode_event(node.next(timeout=0.01 if hooks.asking else 0.1))

    closing = False
    while not closing:
        for event_id, msg in _events(node, take):
            if event_id == "event_closed":  # the session node has ended
                closing = True
            elif event_id == "event" and msg is not None:
                if msg.kind == CLOSING:
                    closing = True
                else:
                    hooks.handle(episode_event(msg.payload))
        hooks.poll()
        send()  # before the answer: what a check recorded or said belongs to it
        if (answer := hooks.answer()) is not None:
            send()
            _send(node, HOOK_REQUEST, publisher.make(START_CHECK, answer))
        now = time.monotonic_ns()
        if status.due(now):
            _send(node, "status", status.make(*hooks.status(), now))
    closer = hooks.closer()
    while closer.is_alive():
        send()
        time.sleep(0.02)
    hooks.tell_unhandled()
    send()
