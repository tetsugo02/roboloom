"""Drain a camera continuously and let the consumer take the newest frame."""

from __future__ import annotations

import time
from collections import deque
from threading import Event, Lock, Thread

from ...core.source import Reader, Sample

_NO_FRAME_WAIT_S = 0.01
_CLOSE_TIMEOUT_S = 2.0
_RATE_WINDOW_NS = 1_000_000_000


class LatestFrameReader:
    """Expose each newest sample once, at the caller's polling rate.

    A reader can expose a nonblocking `stream_epoch` counter that increments
    before a reconnect. Samples from a previous epoch are discarded.
    """

    def __init__(self, reader: Reader, *, name: str) -> None:
        self._reader = reader
        self._name = name
        self._latest: Sample | None = None
        self._generation = 0
        self._seen = 0
        self._epoch = 0
        self._overwritten_frames = 0
        self._captures: deque[int] = deque()
        self._error: BaseException | None = None
        self._close_error: BaseException | None = None
        self._lock = Lock()
        self._stop_event = Event()
        self._worker = Thread(target=self._capture, name=f"{name}-capture", daemon=True)
        try:
            self._worker.start()
        except RuntimeError:
            # No worker owns the open device if the thread could not start.
            self._reader.close()
            raise

    def _current_sample(self) -> Sample | None:
        """Access the slot with the lock held."""
        if self._epoch != getattr(self._reader, "stream_epoch", 0):
            self._latest = None
        return self._latest

    def _trim_captures(self, now: int) -> None:
        while self._captures and self._captures[0] <= now - _RATE_WINDOW_NS:
            self._captures.popleft()

    def _capture(self) -> None:
        try:
            while not self._stop_event.is_set():
                sample = self._reader.read()
                if sample is None:
                    self._stop_event.wait(_NO_FRAME_WAIT_S)
                    continue
                with self._lock:
                    if self._stop_event.is_set():
                        break
                    if (
                        self._current_sample() is not None
                        and self._seen != self._generation
                    ):
                        self._overwritten_frames += 1
                    self._latest = sample
                    self._epoch = getattr(self._reader, "stream_epoch", 0)
                    self._generation += 1
                    self._captures.append(sample.capture_ns)
                    self._trim_captures(sample.capture_ns)
        except BaseException as exc:  # noqa: BLE001 - propagate on the consumer thread
            with self._lock:
                self._error = exc
        finally:
            try:
                self._reader.close()
            except BaseException as exc:  # noqa: BLE001 - propagate from close()
                self._close_error = exc
            finally:
                with self._lock:
                    self._latest = None

    def read(self) -> Sample | None:
        with self._lock:
            if self._stop_event.is_set():
                return None
            if self._error is not None:
                raise self._error
            sample = self._current_sample()
            if self._seen == self._generation or sample is None:
                return None
            self._seen = self._generation
            return sample

    def status(self) -> dict[str, object]:
        inner = getattr(self._reader, "status", None)
        fields: dict[str, object] = inner() if callable(inner) else {}
        with self._lock:
            sample = self._current_sample()
            now = time.monotonic_ns()
            self._trim_captures(now)
            return {
                **fields,
                "capture_rate_hz": len(self._captures) * (1e9 / _RATE_WINDOW_NS),
                "overwritten_frames": self._overwritten_frames,
                "latest_frame_age_ms": (
                    (now - sample.capture_ns) / 1e6 if sample is not None else None
                ),
            }

    def close(self) -> None:
        self._stop_event.set()
        self._worker.join(timeout=_CLOSE_TIMEOUT_S)
        if self._worker.is_alive():
            raise TimeoutError(
                f"{self._name}: capture thread did not stop within {_CLOSE_TIMEOUT_S:g} s"
            )
        if self._close_error is not None:
            raise self._close_error
