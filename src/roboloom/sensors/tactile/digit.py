"""DIGIT tactile sensor frames.

Two ways to open the stream (`backend`):

- `sdk` (extra: digit; the default outside Linux): `digit_interface.Digit`. It opens the device with
  `cv2.VideoCapture(path)` without naming a backend; OpenCV 4.13 then picks FFmpeg,
  whose property `set` calls fail in silence, so the stream stays QVGA 60 fps whatever
  `fps` says.
- `v4l2` (the default on Linux): OpenCV's V4L2 backend directly, found by serial in sysfs. Opening sets
  YUYV, the stream size and `fps`, and refuses a device that does not deliver them.
"""

from __future__ import annotations

import contextlib
import os
import sys
import time
from collections.abc import Callable
from importlib import import_module
from pathlib import Path
from typing import Any

import numpy as np

from ...core.checks import identity, positive
from ...core.source import Reader, Sample
from ..vision._opencv import fourcc_name
from .base import TactileImageSensor
from .seam import Band, find_band, find_seam

# digit_interface streams; get_frame() transposes, so frames are (width, height, 3) of the stream.
RESOLUTIONS = {"QVGA": (320, 240), "VGA": (640, 480)}
# Rates per stream, the same as digit_interface's Digit.STREAMS (kept here so that
# `backend: v4l2` does not import digit_interface).
STREAM_FPS = {"QVGA": (60, 30), "VGA": (30, 15)}
BACKENDS = ("sdk", "v4l2")
# V4L2 sets and checks the stream settings; it exists on Linux only.
DEFAULT_BACKEND = "v4l2" if sys.platform.startswith("linux") else "sdk"
SYSFS_ROOT = "/sys"  # where find_digit_device looks; tests point it elsewhere

REOPEN_EVERY_S = 0.5  # fastest retry of a failed stream reopen
BAND_LOG_EVERY_S = 10.0  # after the first dropped band, at most one band line per this


def _log(message: str) -> None:
    """stderr, and `digit.log` in the session's log directory: dora keeps a running
    node's stderr only in the session's temporary flow directory, removed at the end."""
    print(message, file=sys.stderr, flush=True)
    log_dir = os.environ.get("ROBOLOOM_LOG_DIR")
    if log_dir:
        with (
            contextlib.suppress(OSError),
            open(Path(log_dir) / "digit.log", "a") as out,
        ):
            out.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n")


class DigitReader:
    """DIGIT frames, dropping seamed frames and reopening a rolled stream.

    A seam (`seam.find_seam`) marks a frame whose rows are circularly shifted or
    carry a pasted band; such a frame is dropped (read returns None). The roll
    persists until the stream is reopened, so `recover_after` consecutive seamed
    frames disconnect and open it again. A failed reopen is retried at most every
    0.5 s and raises ConnectionError once it has failed for longer than `lost_s`.

    A band (`seam.find_band`, checked against the last accepted frame) is also
    dropped, but it lasts one frame: it does not count towards `recover_after`.
    """

    def __init__(
        self,
        open_digit: Callable[[], Any],
        name: str,
        *,
        seam_check: bool = True,
        recover_after: int = 3,
        warmup_frames: int = 10,
        lost_s: float = 5.0,
        clock: Callable[[], float] = time.monotonic,
        log: Callable[[str], None] = _log,
    ):
        self.open_digit, self.name = open_digit, name
        self.seam_check, self.recover_after = seam_check, recover_after
        self.warmup_frames, self.lost_s = warmup_frames, lost_s
        self.clock, self.log = clock, log
        self.seams = 0
        self.recoveries = 0
        self.seam_row: int | None = None
        self.bands = 0
        self.read_errors = 0
        self._consecutive = 0
        self._failed_reads = 0
        self._previous: np.ndarray | None = None  # last accepted frame of this stream
        self._band_logged: float | None = None
        self._recover_started: float | None = None
        self._last_try: float | None = None
        self.digit: Any = open_digit()
        self._warmup()

    def _warmup(self) -> None:
        for _ in range(self.warmup_frames):
            self.digit.get_frame()

    @property
    def stream_epoch(self) -> int:
        # Incremented before disconnecting or waiting for the new stream.
        return self.recoveries

    def _try_reopen(self) -> bool:
        """One open attempt while the stream is closed; True when it is open again."""
        now = self.clock()
        self._last_try = now
        try:
            self.digit = self.open_digit()
            try:
                self._warmup()
            except Exception:
                with contextlib.suppress(Exception):
                    self.digit.disconnect()
                self.digit = None
                raise
        except Exception as exc:
            if self._recover_started is None:
                self._recover_started = now
            if now - self._recover_started > self.lost_s:
                raise ConnectionError(
                    f"{self.name}: cannot reopen the DIGIT stream for {self.lost_s:.0f} s: {exc}"
                ) from exc
            return False
        self._recover_started = None
        return True

    def _reopen(self, why: str) -> None:
        self._consecutive = self._failed_reads = 0
        self.recoveries += 1
        self.log(
            f"{self.name}: {why}, reopening the DIGIT stream "
            f"(recovery {self.recoveries})"
        )
        with contextlib.suppress(Exception):
            self.digit.disconnect()
        self.digit = None
        self._previous = None  # the new stream starts without a reference
        self._recover_started = self.clock()
        self._try_reopen()

    def read(self) -> Sample | None:
        if self.digit is None:  # a failed reopen: retry slowly until it works
            now = self.clock()
            if self._last_try is not None and now - self._last_try < REOPEN_EVERY_S:
                return None
            if not self._try_reopen():
                return None
        try:
            frame = self.digit.get_frame()  # OpenCV BGR
        except Exception as exc:  # noqa: BLE001 - digit_interface raises a bare Exception
            # One failed grab (FFmpeg rejects a short or corrupted USB frame) must not
            # end the node: drop it, and reopen when it keeps failing.
            self.read_errors += 1
            self._failed_reads += 1
            if self._failed_reads == 1:
                self.log(
                    f"{self.name}: frame read failed: {exc} (read errors {self.read_errors})"
                )
            if self._failed_reads >= self.recover_after:
                self._reopen(f"{self._failed_reads} frame reads failed in a row")
            return None
        self._failed_reads = 0
        capture_ns = time.monotonic_ns()
        if self.seam_check:
            row = find_seam(frame)
            if row is not None:
                self.seams += 1
                self.seam_row = row
                self._consecutive += 1
                if self._consecutive >= self.recover_after:
                    self._reopen(f"row seam at {row}")
                return None
            band = find_band(frame, self._previous)
            if band is not None:  # one frame: dropped, not counted towards a reopen
                self.bands += 1
                self._log_band(band)
                return None
            self._previous = frame
        self._consecutive = 0
        return Sample(np.ascontiguousarray(frame[..., ::-1]), capture_ns)

    def _log_band(self, band: Band) -> None:
        now = self.clock()
        if self._band_logged is not None and now - self._band_logged < BAND_LOG_EVERY_S:
            return
        self._band_logged = now
        self.log(
            f"{self.name}: dropped a frame with pasted rows: {band.rows} native rows "
            f"from {band.row} repeat the rows {band.shift} further on "
            f"(bands {self.bands}, seams {self.seams}, recoveries {self.recoveries})"
        )

    def status(self) -> dict:
        if not self.seam_check:
            return {}
        return {
            "seams": self.seams,
            "recoveries": self.recoveries,
            "seam_row": self.seam_row,
            "bands": self.bands,
            "read_errors": self.read_errors,
        }

    def close(self) -> None:
        if self.bands or self.seams or self.read_errors:
            self.log(
                f"{self.name}: closing; bands {self.bands}, seams {self.seams}, "
                f"read errors {self.read_errors}, recoveries {self.recoveries}"
            )
        if self.digit is not None:
            self.digit.disconnect()


def _sysfs_text(path: Path) -> str | None:
    try:
        return path.read_text().strip()
    except OSError:
        return None


def find_digit_device(serial: str, sysfs: str | Path | None = None) -> str:
    """The `/dev/videoN` of the DIGIT with this USB serial number.

    Scans `<sysfs>/class/video4linux/video*` for the capture node (`index` 0) whose
    parent USB device has this `serial` (udev's ID_SERIAL_SHORT, which
    digit_interface matches). Raises ConnectionError listing the DIGIT serials found.
    """
    root = Path(SYSFS_ROOT if sysfs is None else sysfs)
    digits: list[str] = []
    for node in sorted((root / "class" / "video4linux").glob("video*")):
        if _sysfs_text(node / "index") != "0":
            continue  # metadata nodes of the same camera
        try:
            usb = (node / "device").resolve(strict=True).parent  # interface -> device
        except OSError:
            continue
        found = _sysfs_text(usb / "serial")
        if found == serial:
            return f"/dev/{node.name}"
        if found is not None and "DIGIT" in (_sysfs_text(usb / "product") or ""):
            digits.append(found)
    listed = ", ".join(sorted(digits)) or "none"
    raise ConnectionError(
        f"no DIGIT with serial {serial}; DIGIT serials found: {listed}"
    )


class _V4l2Digit:
    """An open DIGIT V4L2 stream with the two methods DigitReader uses."""

    def __init__(self, capture: Any, device: str, name: str):
        self.capture, self.device, self.name = capture, device, name

    def get_frame(self) -> np.ndarray:
        """BGR (width, height, 3) of the stream, as digit_interface's get_frame():
        cv2.transpose then cv2.flip(frame, 0). A failed read raises, like it."""
        ok, frame = self.capture.read()
        if not ok or frame is None:
            raise ConnectionError(
                f"{self.name}: cannot read a frame from {self.device}"
            )
        return np.ascontiguousarray(frame.transpose(1, 0, 2)[::-1])

    def disconnect(self) -> None:
        self.capture.release()


def open_v4l2_digit(
    device: str, width: int, height: int, fps: float, name: str
) -> _V4l2Digit:
    """Open `device` with OpenCV's V4L2 backend as YUYV `width`x`height` at `fps`;
    refuse (and release) a device that does not report these settings back."""
    cv2 = import_module("cv2")
    capture = cv2.VideoCapture(device, cv2.CAP_V4L2)
    try:
        if not capture.isOpened():
            raise ConnectionError(f"{name}: cannot open {device} with V4L2")
        capture.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"YUYV"))
        capture.set(cv2.CAP_PROP_FRAME_WIDTH, width)
        capture.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
        capture.set(cv2.CAP_PROP_FPS, float(fps))
        # CAP_PROP_BUFFERSIZE stays at the driver default (4): 1 timed out on hardware.
        # LED (CAP_PROP_ZOOM) is not set: the sdk path's set fails in silence, so
        # recorded data uses the default brightness.
        got_width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
        got_height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
        got_fps = float(capture.get(cv2.CAP_PROP_FPS))
        got_format = fourcc_name(int(capture.get(cv2.CAP_PROP_FOURCC)))
        if (
            (got_width, got_height) != (width, height)
            or got_format != "YUYV"
            or abs(got_fps - fps) > 0.5
        ):
            raise ValueError(
                f"{name}: {device} delivers {got_width}x{got_height} {got_fps:g} fps "
                f"{got_format!r}, not {width}x{height} {fps:g} fps 'YUYV'; check it "
                f"with `v4l2-ctl -d {device} --list-formats-ext` (package v4l-utils)"
            )
    except BaseException:
        capture.release()
        raise
    return _V4l2Digit(capture, device, name)


class DigitSensor(TactileImageSensor):
    latest_frame_default = True
    keys = (
        *TactileImageSensor.keys,
        "latest_frame",
        "resolution",
        "serial",
        "name",
        "seam_check",
        "recover_after",
        "warmup_frames",
        "backend",
    )

    def __init__(self, name: str, cfg: dict):
        resolution = cfg.get("resolution", "QVGA")
        if resolution not in RESOLUTIONS:
            raise ValueError(f"{name}.resolution must be one of {sorted(RESOLUTIONS)}")
        height, width = RESOLUTIONS[resolution]
        if (cfg.get("height"), cfg.get("width")) != (height, width):
            raise ValueError(
                f"{name}: {resolution} frames are height {height}, width {width}"
            )
        super().__init__(name, cfg)
        self.resolution = resolution
        self.serial = identity(cfg.get("serial"), f"{name}.serial")
        self.fps = positive(cfg.get("fps"), f"{name}.fps")
        seam_check = cfg.get("seam_check", True)
        if not isinstance(seam_check, bool):
            raise TypeError(f"{name}.seam_check must be a bool")
        self.seam_check = seam_check
        recover_after = cfg.get("recover_after", 3)
        if type(recover_after) is not int or recover_after < 1:
            raise ValueError(f"{name}.recover_after must be an integer >= 1")
        self.recover_after = recover_after
        warmup_frames = cfg.get("warmup_frames", 10)
        if type(warmup_frames) is not int or warmup_frames < 0:
            raise ValueError(f"{name}.warmup_frames must be an integer >= 0")
        self.warmup_frames = warmup_frames
        backend = cfg.get("backend", DEFAULT_BACKEND)
        if backend not in BACKENDS:
            raise ValueError(f"{name}.backend must be one of {list(BACKENDS)}")
        self.backend = backend
        if backend == "v4l2" and self.fps not in STREAM_FPS[resolution]:
            raise ValueError(
                f"{name}: {resolution} supports fps {sorted(STREAM_FPS[resolution])}"
            )

    def device_ids(self) -> tuple[str, ...]:
        return (self.serial,)

    def digit_opener(self) -> Callable[[], Any]:
        """A function that opens the stream with the configured `backend` and returns
        an object with `get_frame()` (BGR) and `disconnect()`, for DigitReader."""
        if self.backend == "v4l2":
            return self._v4l2_opener()
        return self._sdk_opener()

    def _v4l2_opener(self) -> Callable[[], Any]:
        stream_width, stream_height = RESOLUTIONS[self.resolution]
        label = f"{self.name} (DIGIT {self.serial})"

        def open_digit() -> _V4l2Digit:
            device = find_digit_device(self.serial)
            return open_v4l2_digit(device, stream_width, stream_height, self.fps, label)

        return open_digit

    def _sdk_opener(self) -> Callable[[], Any]:
        Digit = import_module("digit_interface").Digit

        stream = Digit.STREAMS[self.resolution]
        if self.fps not in stream["fps"].values():
            raise ValueError(
                f"{self.name}: {self.resolution} supports fps {sorted(stream['fps'].values())}"
            )
        device_name = self.cfg.get("name", self.serial)

        def open_digit() -> Any:
            digit = Digit(serial=self.serial, name=device_name)
            digit.connect()
            try:
                digit.set_resolution(stream)
                digit.set_fps(int(self.fps))
            except Exception:
                digit.disconnect()
                raise
            return digit

        return open_digit

    def open_device(self) -> Reader:
        return DigitReader(
            self.digit_opener(),
            self.name,
            seam_check=self.seam_check,
            recover_after=self.recover_after,
            warmup_frames=self.warmup_frames,
        )
