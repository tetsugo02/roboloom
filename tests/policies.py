"""Policies the dataflow tests load by reference ("policies:creep"); tests/ is on PYTHONPATH."""

import logging
import time

import numpy as np


class Creep:
    """Moves the first joint up by `step` counts per action, in chunks of `horizon`."""

    def __init__(self, step: float = 5.0, horizon: int = 4, infer_s: float = 0.0):
        self.step, self.horizon, self.infer_s = step, horizon, infer_s

    def reset(self) -> None:
        pass

    def infer(self, observation: dict) -> np.ndarray:
        missing = {"observation.state", "observation.images.camera", "task"} - set(
            observation
        )
        if missing or observation["task"] != "creep":
            raise ValueError(f"unexpected observation: missing {missing}")
        time.sleep(self.infer_s)
        state = np.asarray(observation["observation.state"], dtype=float)
        chunk = np.repeat(state[None, :], self.horizon, axis=0)
        chunk[:, 0] += self.step * np.arange(1, self.horizon + 1)
        return chunk


def creep(
    step: float = 5.0, horizon: int = 4, load_s: float = 0.0, infer_s: float = 0.0
) -> Creep:
    time.sleep(load_s)  # a model that takes a while to load
    return Creep(step, horizon, infer_s)


class Wide(Creep):
    """Asks for more actions of a chunk than the YAML of the tests."""

    def options(self) -> dict:
        return {"action_horizon": 3}


def wide(step: float = 5.0) -> Wide:
    return Wide(step)


def broken() -> object:
    return object()


class Flaky(Creep):
    """Raises once, in its first episode's third inference; fine afterwards."""

    def __init__(self) -> None:
        super().__init__(horizon=1)
        self.episodes = self.calls = 0

    def reset(self) -> None:
        self.episodes += 1
        self.calls = 0

    def infer(self, observation: dict) -> np.ndarray:
        self.calls += 1
        if self.episodes == 1 and self.calls == 3:
            raise RuntimeError("out of memory (simulated)")
        return super().infer(observation)


def flaky() -> Flaky:
    return Flaky()


class CrashError(BaseException):
    """Not an Exception: the policy node does not catch it and dies."""


class Loud(Creep):
    """Prints and logs. Its first inference raises, its second takes the node down."""

    def __init__(self) -> None:
        super().__init__(horizon=1)
        self.raised = False

    def reset(self) -> None:
        print("loud: printed", 1)
        logging.getLogger("loud").info("logged %d", 1)

    def infer(self, observation: dict) -> np.ndarray:
        if self.raised:
            raise CrashError("gone in the second episode")
        self.raised = True
        # the text of a node failure in dora.log: must not be taken for one
        raise KeyError("model server exited with code 7")


def loud() -> Loud:
    return Loud()


class BadEvents:
    """An event-only hook whose handlers raise."""

    def requirements(self):
        from roboloom.hooks import Requirements

        return Requirements()

    def on_event(self, event) -> None:
        raise RuntimeError(f"no handler for {event.kind}")


def bad_events() -> BadEvents:
    return BadEvents()


class ClosingEvents:
    """An event-only hook that says when it is closed."""

    def on_event(self, event) -> None:
        pass

    def close(self) -> None:
        print("closing the events")


def closing_events() -> ClosingEvents:
    return ClosingEvents()


class Gate:
    """Mock hook factory used by Session.launch dataset tests."""

    def __init__(self, joint: str):
        self.joint = joint

    def requirements(self):
        from roboloom.hooks import Requirements

        return Requirements(writes=(self.joint,))

    def step(self, action, ctx):
        action[ctx.index(self.joint)] += 1
        return action


def gate(joint: str) -> Gate:
    return Gate(joint)


class NotingGate(Gate):
    """Moves the joint by one count per action, and notes where to."""

    def step(self, action, ctx):
        i = ctx.index(self.joint)
        if ctx.step == 0:
            self.first = float(ctx.held[i])
        action[i] = self.first + ctx.step + 1
        ctx.note(target=float(action[i]), step=ctx.step, phase="closing")
        return action


def noting_gate(joint: str) -> NotingGate:
    return NotingGate(joint)


class Slow:
    """Sleeps 0.2 s per inference to exercise asynchronous policy execution."""

    def reset(self) -> None:
        pass

    def infer(self, observation: dict) -> np.ndarray:
        time.sleep(0.2)
        state = np.asarray(observation["observation.state"], dtype=float)
        return np.repeat(state[None, :], 8, axis=0)


def slow() -> Slow:
    return Slow()


class Asks:
    """A hook that asks for a takeover and for the end of the episode in every step from
    these ones on."""

    def __init__(self, teleop_at: int, stop_at: int) -> None:
        self.teleop_at, self.stop_at = teleop_at, stop_at

    def requirements(self):
        from roboloom.hooks import Requirements

        return Requirements(sources=("policy", "teleop"), requests=("teleop", "stop"))

    def step(self, action, ctx):
        if ctx.step == 0:
            ctx.notify("ready")
        if ctx.step >= self.teleop_at:
            ctx.request("teleop", f"step {ctx.step}")
        if ctx.step >= self.stop_at:
            ctx.request("stop", f"step {ctx.step}")


def asks(teleop_at: int = 10**9, stop_at: int = 10**9) -> Asks:
    return Asks(teleop_at, stop_at)
