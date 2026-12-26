"""Another policy for a running node: what `PolicyController._build` makes, and the thread
it is made on (`PolicyController.begin_load`)."""

from __future__ import annotations

import gc
import logging
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ..core import node_log
from ..hooks import HookChain
from ..hooks.runner import DRAIN_TIMEOUT_S

if TYPE_CHECKING:
    from ..policy import Policy
    from .joint import JointController

log = logging.getLogger(__name__)

SETTLE_S = 10.0  # how long a reset waits for an inference that is still running


@dataclass(frozen=True)
class Needs:
    """What a policy needs from the controller (`options()`, else the YAML), checked."""

    history: int
    hold: tuple[str, ...]
    horizon: int
    timing: bool = False
    # teleop_sync: the joints each teleop controller syncs and rests, given `hold`
    sync: dict[JointController, tuple[tuple[int, ...], tuple[int, ...]]] = field(
        default_factory=dict
    )


@dataclass(frozen=True)
class Candidate:
    """A policy built and checked, ready to be used (`PolicyController._install`)."""

    policy: Policy
    hooks: HookChain
    hook_sources: dict[str, tuple[str, ...]]  # observation key -> the nodes it is from
    needs: Needs
    provenance: dict[str, object]
    # the `factory` and `kwargs` that replaced the YAML's (None: the YAML's)
    arguments: tuple[str | None, dict | None]

    def close(self) -> None:
        """Close it without having used it."""
        retire(self.policy, self.hooks)


def own(value: Any) -> Any:
    """`value` with its mappings and lists copied: a factory may change what it is given."""
    if isinstance(value, dict):
        return {key: own(item) for key, item in value.items()}
    if isinstance(value, list):
        return [own(item) for item in value]
    return value


def retire(
    policy: object, hooks: HookChain | None = None, running: Sequence[Any] = ()
) -> None:
    """Close a policy that is not used (any more), after its `running` inferences and
    the last events of its hooks. A policy need not have `close()`; errors are logged."""
    deadline = time.monotonic() + SETTLE_S
    for job in running:
        if not job.done.wait(max(0.0, deadline - time.monotonic())):
            log.warning("closing a policy whose inference is still running")
    if hooks is not None:
        hooks.close()
        if any(entry.bound.hook is policy for entry in hooks.entries):
            return  # the policy is one of its own hooks: closed with them
    end = getattr(policy, "close", None)
    if callable(end):
        try:
            end()
        except Exception:
            log.exception("closing a policy failed")


class Load:
    """One build on a thread, and then the end of the policy it replaces on another. The
    node's own thread takes the result once `done` and waits until nothing is `closing`
    (`PolicyController.poll_load`)."""

    def __init__(self, ident: int | None, build: Callable[[], Candidate]):
        self.ident = ident
        self.candidate: Candidate | None = None
        self.error = ""  # only the text: a traceback would keep the failed model alive
        self.done = threading.Event()
        self._closer: threading.Thread | None = None
        self._deadline = 0.0
        threading.Thread(
            target=self._run, args=(build,), daemon=True, name="load-policy"
        ).start()

    def _run(self, build: Callable[[], Candidate]) -> None:
        try:
            gc.collect()  # the policy replaced before: its memory is needed now
            self.candidate = build()
        except BaseException as exc:  # reported by the node's thread
            node_log.recapture()  # before the traceback: the policy may have ended it
            log.exception("loading another policy failed")
            self.error = f"{type(exc).__name__}: {exc}"
        finally:
            node_log.recapture()  # a policy may have set up logging for itself
            if self.error:
                gc.collect()  # what was built: only now does no traceback hold it
            self.done.set()

    @property
    def installed(self) -> bool:
        return self._closer is not None

    def close_with(self, close: Callable[[], None]) -> None:
        """The candidate is in use now; `close` ends the policy it replaced."""
        self._deadline = time.monotonic() + SETTLE_S + DRAIN_TIMEOUT_S
        last = [close]  # the only reference to the replaced policy
        del close

        def end() -> None:
            last.pop()()
            gc.collect()  # a policy and its hooks may refer to each other

        self._closer = threading.Thread(target=end, daemon=True, name="retire-policy")
        self._closer.start()

    @property
    def closing(self) -> bool:
        """Whether the replaced policy is still at work, up to the time it may take."""
        closer = self._closer
        return (
            closer is not None
            and closer.is_alive()
            and time.monotonic() < self._deadline
        )

    def end(self) -> None:
        """The node ends: close what this load has built or replaced."""
        if self._closer is not None:
            self._closer.join(max(0.0, self._deadline - time.monotonic()))
        elif self.done.is_set() and self.candidate is not None:
            self.candidate.close()  # built, never used
