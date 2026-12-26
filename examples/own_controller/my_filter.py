"""A controller of your own, next to the configuration that uses it.

`nodes/controller.yaml` names it by reference (`type: my_filter:FilteredJoint`). It is
the `joint` controller with a low-pass filter on the command. The filter stands before
the base class, which still aligns the leader and the follower before the first command,
limits the speed of what it sends and reports the `state` an episode needs to start. A
subclass of `Controller` itself would have to do all three.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import replace

from roboloom.controllers.base import FollowerView
from roboloom.controllers.joint import JointController
from roboloom.core.checks import positive
from roboloom.core.protocol import Envelope
from roboloom.inputs.base import InputDevice
from roboloom.robots.base import Follower


class FilteredJoint(JointController):
    # the keys of its YAML: those of the `joint` controller and its own
    keys = (*JointController.keys, "filter_s")

    def __init__(
        self,
        name: str,
        cfg: dict,
        source: InputDevice,
        followers: Mapping[str, Follower],
    ):
        super().__init__(name, cfg, source, followers)
        self.filter_s = positive(cfg.get("filter_s"), f"{name}.filter_s")
        self.filtered: list[float] = []
        self.filtered_ns = 0

    def update(
        self,
        intent: Envelope,
        views: Mapping[str, FollowerView],
        now_ns: int | None = None,
    ) -> dict[str, Envelope]:
        """The next command per follower. Called for every sample of the leader."""
        leader = intent.payload["positions"]
        now = time.monotonic_ns() if now_ns is None else now_ns
        # The base class aligns before the first command, and again after a gap in the
        # samples: give it the leader itself then, and start the filter from there.
        if (
            self.state != "following"
            or self.last_intent_ns is None
            or now - self.last_intent_ns > self.cfg["input_timeout_ms"] * 1e6
        ):
            self.filtered = leader
        else:
            dt = (intent.t_capture_ns - self.filtered_ns) / 1e9
            weight = dt / (self.filter_s + dt)
            self.filtered = [
                old + weight * (new - old)
                for old, new in zip(self.filtered, leader, strict=True)
            ]
        self.filtered_ns = intent.t_capture_ns
        smooth = replace(intent, payload={**intent.payload, "positions": self.filtered})
        return super().update(smooth, views, now)
