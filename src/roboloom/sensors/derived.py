"""Sensors that open no device: they compute a value from the newest samples of other
nodes, so the dataset, a policy and the viewer all get the same definition of it.

A subclass writes `compute`, and `encode`, `features` and `frame` like any other sensor:

    class TouchDifference(DerivedSensor):      # .roboloom/<robot>/my_sensors.py
        def compute(self, inputs):
            left, right = (inputs[n].payload["image"] for n in self.inputs)
            return left.astype(np.float32) - right.astype(np.float32)

    type: my_sensors:TouchDifference           # nodes/touch_difference.yaml
    fps: 30
    inputs: [digit_left, digit_right]
"""

from __future__ import annotations

import time
from abc import abstractmethod
from collections.abc import Mapping
from typing import Any, ClassVar

import numpy as np

from ..core.checks import positive
from ..core.protocol import Envelope
from ..core.source import Reader, Recordable, Sample, Source
from ..errors import ConfigError


class DerivedSensor(Source):
    """A value computed `fps` times a second from the nodes its YAML lists in `inputs`
    (operator inputs, followers, sensors that are not derived themselves).

    Its samples carry the capture time of the oldest input used, so `max_age_ms` and the
    recorded ages see how old the data is, not when it was computed."""

    kind = "derived"
    keys: ClassVar[tuple[str, ...]] = ("type", "fps", "inputs")

    def __init__(self, name: str, cfg: dict):
        super().__init__(name, cfg)
        positive(cfg.get("fps"), f"{name}.fps")
        inputs = cfg.get("inputs")
        if (
            not isinstance(inputs, list)
            or not inputs
            or not all(isinstance(n, str) for n in inputs)
            or len(set(inputs)) != len(inputs)
        ):
            raise ConfigError(
                f"sensors.{name}.inputs: expected a list of different node names "
                "(inputs, followers or sensors) to compute from"
            )
        self.inputs: tuple[str, ...] = tuple(inputs)
        # the configured input, follower or sensor behind each name, set on loading
        # (before `features` is asked for): `self.sources["follower"].joint_names`
        self.sources: dict[str, Any] = {}

    def input_nodes(self) -> tuple[str, ...]:
        return self.inputs

    def bind_inputs(self, sources: Mapping[str, Recordable]) -> None:
        """Take the configured nodes behind `inputs`; called once on loading."""
        self.sources = dict(sources)

    @abstractmethod
    def compute(self, inputs: Mapping[str, Envelope]) -> np.ndarray | None:
        """The value for the newest message of every input (by node name, in the YAML's
        order; `msg.payload["positions"]` of a follower, `msg.payload["image"]` of a
        camera), or None when there is none now: then no sample is sent. Called at most
        `fps` times a second, only once every input has sent something and only when one
        of them is new. An exception stops the node, as a failed device read does."""

    def open(self, mock: bool, dataset_fps: float) -> Reader:
        return DerivedReader(self)  # with mock devices too: their samples come in


class DerivedReader:
    """Keeps the newest message of each input and computes when one has changed."""

    def __init__(self, sensor: DerivedSensor):
        self.sensor = sensor
        self.latest: dict[str, Envelope] = {}
        self.changed = False
        self.capture_ns: int | None = None  # of the last sample

    def on_input(self, name: str, msg: Envelope) -> None:
        self.latest[name] = msg
        self.changed = True

    def _missing(self) -> list[str]:
        return [n for n in self.sensor.inputs if n not in self.latest]

    def read(self) -> Sample | None:
        if not self.changed or self._missing():
            return None
        self.changed = False
        inputs = {n: self.latest[n] for n in self.sensor.inputs}
        value = self.sensor.compute(inputs)
        if value is None:
            return None
        self.capture_ns = min(msg.t_capture_ns for msg in inputs.values())
        return Sample(value, self.capture_ns)

    def status(self) -> dict[str, object]:
        """`age_ms` is the age of the data (the oldest input of the last sample), which
        goes on growing while samples are computed from an input that stopped."""
        if missing := self._missing():
            return {"waiting_for": ", ".join(missing)}
        if self.capture_ns is None:
            return {}
        return {"age_ms": round((time.monotonic_ns() - self.capture_ns) / 1e6)}

    def close(self) -> None:
        pass
