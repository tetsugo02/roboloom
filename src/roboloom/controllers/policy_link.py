"""The way back to a policy server that went away: a thread connects again and asks the
server what the launch asked it (`PolicyController.poll_link`)."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from ..policy.remote import NoServerError, RemotePolicy, RemotePolicyError, unavailable

log = logging.getLogger(__name__)

RETRY_S = 1.0  # between two attempts


class Relink:
    """Tries until a server answers whose policy `ask` accepts. `ask` binds the policy
    and returns its description; what it raises refuses the policy. The node's own thread
    takes the result with `finish` once `done`."""

    def __init__(
        self, policy: RemotePolicy, ask: Callable[[RemotePolicy], dict[str, object]]
    ):
        self.policy = policy
        # the controller's state and error meanwhile, replaced as one
        self.report = ("disconnected", f"{policy.lost}; connecting again")
        self.done = threading.Event()
        self._new: RemotePolicy | None = None
        self._description: dict[str, object] = {}
        self._ended = threading.Event()
        log.warning(self.report[1])
        threading.Thread(
            target=self._run, args=(ask,), daemon=True, name="policy-link"
        ).start()

    def _run(self, ask: Callable[[RemotePolicy], dict[str, object]]) -> None:
        while not self._ended.is_set():
            new = None
            try:
                new = self.policy.again()
                self._description = ask(new)
                if new.lost:  # while it described itself, which never raises
                    raise ConnectionError(new.lost)
            except Exception as exc:  # noqa: BLE001 - reported by the node's thread
                if new is not None:
                    new.close()  # the server answers one connection at a time
                if not self._ended.is_set():
                    self._tell(exc)
                self._ended.wait(RETRY_S)
            else:
                self._new = new
                self.done.set()
                if self._ended.is_set():
                    new.close()
                return

    def _tell(self, exc: Exception) -> None:
        if unavailable(exc):
            # nobody listens, or the server is just ending: nothing to add
            silent = isinstance(exc, (NoServerError, ConnectionError, EOFError))
            why = "" if silent else f": {_line(exc)}"
            report = ("disconnected", f"{self.policy.lost}; connecting again{why}")
        else:
            text = (
                f"policy server {self.policy.address} is back, but its policy does not "
                f"fit this run: {_line(exc)}; start the server with one that does, or "
                "launch again"
            )
            report = ("failed", text)
        if report != self.report:  # once, not every second
            log.warning(report[1], exc_info=exc if report[0] == "failed" else None)
        self.report = report

    def finish(self) -> dict[str, object]:
        """Use the new connection from now on; the description of its policy."""
        assert self._new is not None
        self.policy.adopt(self._new)
        log.info("policy server %s: connected again", self.policy.address)
        return self._description

    def end(self) -> None:
        """Stop trying."""
        self._ended.set()
        if self._new is not None:
            self._new.close()


def _line(exc: Exception) -> str:
    """The first line of the error: a server's has the traceback after it."""
    text = (str(exc).splitlines() or [""])[0]
    # what roboloom raises itself, and the server's errors, say all of it
    plain = isinstance(exc, (ValueError, RemotePolicyError)) and text
    return text if plain else f"{type(exc).__name__}: {text}"
