"""A sensor of your own that reads one number, next to the configuration that uses it.

`nodes/force.yaml` names it by reference (`type: my_force:ForceSensor`); every node
process imports it from this directory. Start from this file for a sensor roboloom does
not ship: give it your keys and column, and return your device from `open`.
"""

from __future__ import annotations

import math
import time

import numpy as np

from roboloom.core.checks import identity
from roboloom.core.protocol import Envelope
from roboloom.core.source import Features, Reader, Sample, Source


class MockForce:
    """The opened device. A real one has the same two methods."""

    def read(self) -> Sample | None:
        """One reading and when it was taken; None when there is no new one."""
        now = time.monotonic_ns()
        return Sample(np.array([2.0 + math.sin(now / 1e9)]), now)

    def close(self) -> None:
        pass


class ForceSensor(Source):
    kind = "force"  # what its samples are published as
    # the keys of its YAML, `type` and `fps` (Source.keys) too; any other key is refused
    keys = (*Source.keys, "port")

    def __init__(self, name: str, cfg: dict):
        """Check the YAML. Every node process does this, so no device is opened here."""
        super().__init__(name, cfg)
        self.port = identity(cfg.get("port"), f"{name}.port")

    def device_ids(self) -> tuple[str, ...]:
        return (self.port,)  # no two nodes may open the same device

    def open(self, mock: bool, dataset_fps: float) -> Reader:
        """The device, opened once, in the sensor's own process."""
        if mock:
            return MockForce()
        raise NotImplementedError(f"{self.name}: connect to {self.port} here")

    def encode(self, sample: Sample) -> dict:
        """What the node sends for a reading: numbers, texts, lists or arrays."""
        return {"force": float(sample.value[0])}

    def features(self, dataset_fps: float) -> Features:
        """The columns of the dataset. One number has the shape (1,)."""
        return {
            f"observation.{self.name}": {
                "dtype": "float32",
                "shape": (1,),
                "names": ["force_N"],
            }
        }

    def frame(self, msg: Envelope | None, dataset_fps: float) -> dict[str, np.ndarray]:
        """The values of one row, in the dtype and shape of `features`; `msg` is None
        until the first reading arrives."""
        force = msg.payload["force"] if msg is not None else 0.0
        return {f"observation.{self.name}": np.array([force], dtype=np.float32)}
