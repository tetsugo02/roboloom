"""Taking a follower over from where it is held, joint by joint (`JointPickup`).

When an operator takes over a follower that something else moved (a policy), the leader
is usually elsewhere. Rather than waiting until every joint is aligned, each joint stays
held until the leader's mapped value for it comes within `tolerance` of the held value or
crosses it; from then on that joint follows the leader. A gripper therefore stays closed
until the operator squeezes the trigger to where the gripper is.

With `blend_s` > 0 a caught joint does not jump to the leader: the gap at the catch
(held - leader) is added to the leader's value and fades out over `blend_s` seconds
(a half cosine). The follower starts from the held value, follows every move of the
leader at once, and closes the gap no faster than pi/2 * gap / blend_s on top of it.
"""

from __future__ import annotations

import math
import time
from collections.abc import Sequence


class JointPickup:
    def __init__(self, held: Sequence[float], tolerance: float, blend_s: float = 0.0):
        if not math.isfinite(blend_s) or blend_s < 0:
            raise ValueError("pickup blend_s must be a finite number >= 0")
        self.held = [float(x) for x in held]
        self.tolerance = float(tolerance)
        self.blend_s = float(blend_s)
        self.caught = [False] * len(self.held)
        self.previous: list[float] | None = None
        # signed target - held of the joints not caught yet (0 once caught)
        self.remaining = [0.0] * len(self.held)
        # held - target at the catch, still being absorbed (0 once absorbed or blend_s 0)
        self.offset = [0.0] * len(self.held)
        self.caught_ns: list[int | None] = [None] * len(self.held)

    @property
    def done(self) -> bool:
        """Every joint caught and its gap absorbed: the leader drives them all as is."""
        return all(self.caught) and not any(self.offset)

    def apply(self, target: Sequence[float], now_ns: int | None = None) -> list[float]:
        """`target` (the leader mapped onto the follower) with every joint not caught yet
        replaced by its held value, and the gap of a joint caught less than `blend_s` ago
        partly added back."""
        if len(target) != len(self.held):
            raise ValueError(
                f"pickup: {len(target)} joints, {len(self.held)} held values"
            )
        now = time.monotonic_ns() if now_ns is None else now_ns
        out = []
        for i, (t, h) in enumerate(zip(target, self.held, strict=True)):
            t = float(t)
            if not self.caught[i]:
                crossed = (
                    self.previous is not None and (self.previous[i] - h) * (t - h) <= 0
                )
                self.caught[i] = abs(t - h) <= self.tolerance or crossed
                if self.caught[i]:
                    self.caught_ns[i] = now
                    self.offset[i] = h - t if self.blend_s > 0 else 0.0
            self.remaining[i] = 0.0 if self.caught[i] else t - h
            if not self.caught[i]:
                out.append(h)
                continue
            if self.offset[i]:
                since = self.caught_ns[i]
                elapsed = 0.0 if since is None else max(0.0, (now - since) / 1e9)
                if elapsed >= self.blend_s:
                    self.offset[i] = 0.0
                else:
                    weight = 0.5 * (1.0 + math.cos(math.pi * elapsed / self.blend_s))
                    out.append(t + self.offset[i] * weight)
                    continue
            out.append(t)
        self.previous = [float(x) for x in target]
        return out
