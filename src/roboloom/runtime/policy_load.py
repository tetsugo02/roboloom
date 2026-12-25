"""The session command `load_policy`: its words, when it is refused, and what the session
node makes of the policy's status until the policy node has seen the command.

Session node -> policy node: {"id", "command": "load_policy", "factory"?, "kwargs"?,
"stopped"?}. The policy node answers in its status: `policy_load: {"id", "state": loading |
loaded | refused, "error"}` (`PolicyController.begin_load`).

dora drops most of what is sent while a synchronous inference holds the policy node. A lost
load is refused (`AwaitedLoad`). `stopped` says that the last episode was ended: when that
`stop` was lost, the policy node ends the episode now, or it would refuse every load."""

from __future__ import annotations

import json
import shlex
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from ..config import overlay, parse_change
from ..controllers.policy import PolicyController
from ..errors import ConfigError

if TYPE_CHECKING:
    from ..config import RobotConfig

MAX_KWARGS = 200  # characters of them in the operator's log
LOST_NS = 1_000_000_000  # a status made this long after a command should report it.
LOST_STATUSES = 3  # An inference may delay that by one or two, not by this many
USAGE = "[factory=<module:callable>] [kwargs.<key>=<value> ...]"


def parse_words(words: str | Sequence[str]) -> dict[str, Any]:
    """`factory` and `kwargs` from words such as `kwargs.checkpoint=/data/x.ckpt`, or
    from a typed line, split as a shell does. Dots go into nested kwargs."""
    try:
        words = shlex.split(words) if isinstance(words, str) else words
    except ValueError as exc:  # an open quote
        raise ConfigError(f"load_policy: {exc}") from None
    out: dict[str, Any] = {}
    for word in words:
        path, value = parse_change(word)
        first, *keys = path.split(".")
        if first == "factory" and not keys:
            out["factory"] = str(value)
        elif first == "kwargs" and keys:
            for key in reversed(keys):
                value = {key: value}
            out["kwargs"] = overlay(out.get("kwargs", {}), value)
        else:
            raise ConfigError(f"load_policy: {word!r}: expected {USAGE}")
    return out


def policy_node(cfg: RobotConfig) -> str | None:
    """The controller `load_policy` is for."""
    return next(
        (n for n, c in cfg.controllers.items() if isinstance(c, PolicyController)), None
    )


def load_warning(
    cfg: RobotConfig, latest: Mapping[str, dict], now_ns: int
) -> str | None:
    """Why another policy may not be loaded now, or None. Whether an episode or a
    teleoperation still runs, the policy node checks itself."""
    name = policy_node(cfg)
    if name is None:
        return "no `type: policy` controller"
    controller = cfg.controllers[name]
    if isinstance(controller, PolicyController) and controller.backend == "server":
        policy = latest.get(name, {}).get("fields", {})
        if policy.get("state") == "failed" and not policy.get("policy"):
            return (
                "this run never reached its policy server: start the server, then launch "
                "again"
            )
        return (
            "with backend: server the policy server loads the policy: restart the server "
            "with the other policy, and this run connects to it again"
        )
    for node in ("recorder", name):
        status = latest.get(node)
        if status is None or not 0 <= now_ns - status["t_ns"] <= 1_000_000_000:
            return f"{node}: no recent status; wait and retry load_policy"
    state = latest["recorder"]["fields"].get("state")
    if state == "recording":
        return "an episode is being recorded: stop it, then save or discard it first"
    if state == "stopped":
        return "the stopped episode is neither saved nor discarded: do that first"
    if state == "saving":
        return "the previous episode is still being saved; wait, then retry load_policy"
    if latest[name]["fields"].get("state") == "loading":
        return "a policy is already being loaded; wait until it is ready"
    return None


class AwaitedLoad:
    """A `load_policy` the session node has sent. A status of the policy node from before
    it took the command still says `ready`: until one reports this load, the policy
    counts as loading, so no `start` gets through. When several made clearly later still
    do not report it, the node never took the command: the load is refused."""

    def __init__(self, node: str, ident: int, latest: dict[str, dict], now_ns: int):
        self.node, self.ident, self.sent_ns = node, ident, now_ns
        self.silent = 0  # statuses that should report this load and do not
        latest[node]["fields"]["state"] = "loading"
        latest[node]["t_ns"] = now_ns

    @property
    def lost(self) -> bool:
        return self.silent >= LOST_STATUSES

    def seen(self, fields: dict, t_ns: int) -> bool:
        """Correct `fields` of the policy node's status, made at `t_ns`; True once the
        load has ended. A lost one stays in the later statuses, which a waiting Session
        polls, until the next `start` or `load_policy`."""
        load = fields.get("policy_load") or {}
        if load.get("id") == self.ident:
            self.silent = 0  # also when it comes after all
            return load.get("state") != "loading"
        self.silent += t_ns - self.sent_ns > LOST_NS
        if not self.lost:
            fields["state"] = "loading"
            return False
        error = "the policy node did not take the command; retry load_policy"
        fields["policy_load"] = {"id": self.ident, "state": "refused", "error": error}
        return self.silent == LOST_STATUSES

    def note(self, fields: dict) -> dict:
        """The report of an ended load, for a command nobody waits for."""
        load = fields.get("policy_load") or {}
        if load.get("state") == "loaded":
            return {"note": loaded(fields), "level": "info"}
        return {"note": refusal(load, fields), "level": "warn"}


def loaded(fields: Mapping[str, Any]) -> str:
    """What the operator reads once a policy is loaded, from its status."""
    policy = fields.get("policy") or {}
    kwargs = json.dumps(policy.get("kwargs") or {}, ensure_ascii=False)
    if len(kwargs) > MAX_KWARGS:
        kwargs = kwargs[: MAX_KWARGS - 1] + "…"
    return f"the policy is loaded: {policy.get('factory')} {kwargs}"


def refusal(load: Mapping[str, Any], fields: Mapping[str, Any]) -> str:
    """What the operator reads about a refused load."""
    kept = "the previous policy stays" if "policy" in fields else "no policy is loaded"
    return f"the policy was not loaded ({load.get('error')}); {kept}"
