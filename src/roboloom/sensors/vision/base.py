"""Vision stream type: HWC RGB frames. Used directly when the caller supplies readers."""

from __future__ import annotations

from typing import Any, ClassVar

import numpy as np

from ...core.checks import positive
from ...core.protocol import Envelope
from ...core.source import ConstantReader, Features, Reader, Sample, Source
from .latest import LatestFrameReader


class ShapeCheckedReader:
    """Rejects frames whose shape or dtype differs from the configured feature."""

    def __init__(self, name: str, reader: Reader, shape: tuple[int, int, int]):
        self.name, self.reader, self.shape = name, reader, shape

    def read(self) -> Sample | None:
        sample = self.reader.read()
        if sample is not None and (
            sample.value.shape != self.shape or sample.value.dtype != np.uint8
        ):
            raise ValueError(
                f"{self.name}: frame {sample.value.shape} {sample.value.dtype} != configured {self.shape} uint8"
            )
        return sample

    @property
    def stream_epoch(self) -> int:
        return int(getattr(self.reader, "stream_epoch", 0))

    def status(self) -> dict[str, object]:
        inner = getattr(self.reader, "status", None)
        return inner() if callable(inner) else {}

    def close(self) -> None:
        self.reader.close()


class ImageSensor(Source):
    """HWC RGB frames stored as a LeRobot image or video feature."""

    kind = "image"
    keys: ClassVar[tuple[str, ...]] = ("type", "fps", "storage", "height", "width")
    latest_frame_default: ClassVar[bool] = False

    def __init__(self, name: str, cfg: dict):
        super().__init__(name, cfg)
        latest_frame = cfg.get("latest_frame", self.latest_frame_default)
        if not isinstance(latest_frame, bool):
            raise TypeError(f"{name}.latest_frame must be a bool")
        self.latest_frame = latest_frame
        self.storage = cfg.get("storage", "video")
        if self.storage not in ("video", "image"):
            raise ValueError(
                f"{name}.storage must be one of ['video', 'image'], got {self.storage!r}"
            )
        self.shape = (
            int(positive(cfg.get("height"), f"{name}.height")),
            int(positive(cfg.get("width"), f"{name}.width")),
            3,
        )

    def open(self, mock: bool, dataset_fps: float) -> Reader:
        reader = (
            ConstantReader(np.zeros(self.shape, np.uint8))
            if mock
            else self.open_device()
        )
        checked = ShapeCheckedReader(self.name, reader, self.shape)
        if not mock and self.latest_frame:
            return LatestFrameReader(checked, name=self.name)
        return checked

    def open_device(self) -> Reader:
        raise RuntimeError(f"{self.name}: no device driver; pass a reader instead")

    def encode(self, sample: Sample) -> dict:
        return {"image": np.asarray(sample.value)}

    def features(self, dataset_fps: float) -> Features:
        return {
            f"observation.images.{self.name}": {
                "dtype": self.storage,
                "shape": self.shape,
                "names": ["height", "width", "channels"],
            }
        }

    def frame(self, msg: Envelope | None, dataset_fps: float) -> dict[str, Any]:
        image = msg.payload["image"] if msg else np.zeros(self.shape, np.uint8)
        return {f"observation.images.{self.name}": image.astype(np.uint8)}
