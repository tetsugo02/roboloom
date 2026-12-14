"""Latest-frame capture and publication with event-controlled fake devices."""

import time
from dataclasses import replace
from queue import Empty, Queue
from threading import Event, current_thread
from types import SimpleNamespace

import numpy as np
import pytest

from roboloom.config import load_config
from roboloom.core.protocol import Publisher
from roboloom.core.source import Sample
from roboloom.recording import EpisodeRecorder
from roboloom.runtime import node
from roboloom.sensors.tactile.digit import DigitSensor
from roboloom.sensors.vision import latest
from roboloom.sensors.vision.base import ShapeCheckedReader
from roboloom.sensors.vision.latest import LatestFrameReader
from roboloom.sensors.vision.opencv import OpenCVRGB
from roboloom.sensors.vision.realsense import RealSenseRGB
from roboloom.sensors.vision.v4l2 import V4l2RGB

SHAPE = (2, 3, 3)
SECOND = 1_000_000_000


class FakeReader:
    def __init__(self):
        self.frames: Queue[Sample | Exception | Event] = Queue()
        self.closed = Event()
        self.close_threads = []
        self.read_threads = []

    def read(self):
        self.read_threads.append(current_thread())
        while True:
            try:
                item = self.frames.get(timeout=0.02)
            except Empty:
                return None
            if isinstance(item, Event):
                item.set()
            elif isinstance(item, Exception):
                raise item
            else:
                return item

    def close(self):
        self.close_threads.append(current_thread())
        self.closed.set()

    def wait_until_consumed(self):
        reached = Event()
        self.frames.put(reached)
        assert reached.wait(2)


@pytest.mark.parametrize("consumer_hz", [30, 10])
def test_latest_at_slower_consumer_rates_and_after_two_second_pause(
    consumer_hz, monkeypatch
):
    fake = FakeReader()
    reader = LatestFrameReader(fake, name="camera")
    base = time.monotonic_ns() - 3 * SECOND
    sent = 0
    monkeypatch.setattr(
        latest, "time", SimpleNamespace(monotonic_ns=lambda: base + sent * SECOND // 60)
    )

    def capture(count):
        nonlocal sent
        for _ in range(count):
            sent += 1
            fake.frames.put(
                Sample(np.full(SHAPE, sent, np.uint8), base + sent * SECOND // 60)
            )
        fake.wait_until_consumed()

    try:
        assert reader.read() is None
        for _ in range(consumer_hz):
            capture(60 // consumer_hz)
            sample = reader.read()
            assert sample is not None
            assert np.all(sample.value == sent)
            assert sample.capture_ns == base + sent * SECOND // 60
            assert reader.read() is None
        capture(120)  # 2 s on the simulated camera clock with no consumer reads
        sample = reader.read()
        assert sample is not None and np.all(sample.value == 180)
        fields = reader.status()
        assert fields["overwritten_frames"] == 180 - (consumer_hz + 1)
        assert fields["latest_frame_age_ms"] == 0.0
        assert fields["capture_rate_hz"] == 60.0
    finally:
        reader.close()
    reader.close()
    assert reader.read() is None
    (worker,) = fake.close_threads
    assert all(thread is worker for thread in fake.read_threads)
    assert worker is not current_thread() and not worker.is_alive()


def test_worker_error_reaches_consumer_even_with_unread_frame():
    fake = FakeReader()
    reader = LatestFrameReader(fake, name="camera")
    try:
        fake.frames.put(Sample(np.zeros(SHAPE, np.uint8), time.monotonic_ns()))
        fake.frames.put(ConnectionError("camera disconnected"))
        assert fake.closed.wait(2)
        with pytest.raises(ConnectionError, match="camera disconnected"):
            reader.read()
    finally:
        reader.close()
    assert len(fake.close_threads) == 1


def test_timeout_does_not_release_device_while_capture_is_blocked(monkeypatch):
    entered, release = Event(), Event()

    class BlockedReader(FakeReader):
        def read(self):
            entered.set()
            assert release.wait(3)

    fake = BlockedReader()
    monkeypatch.setattr(latest, "_CLOSE_TIMEOUT_S", 0.03)
    reader = LatestFrameReader(fake, name="blocked")
    try:
        assert entered.wait(2)
        with pytest.raises(TimeoutError, match="blocked: capture thread"):
            reader.close()
        assert reader.read() is None
        assert not fake.closed.is_set()
    finally:
        release.set()
        assert fake.closed.wait(2)
        reader.close()
    (worker,) = fake.close_threads
    assert worker is not current_thread() and not worker.is_alive()


@pytest.mark.parametrize(
    ("sensor_class", "properties", "uses_worker"),
    [
        (DigitSensor, {"serial": "D1", "height": 320, "width": 240}, True),
        (OpenCVRGB, {"device": 0}, True),
        (V4l2RGB, {"device": "/dev/video0"}, True),
        (RealSenseRGB, {"serial": "RS1"}, False),
    ],
)
def test_sensor_open_defaults_and_sync_paths(
    monkeypatch, sensor_class, properties, uses_worker
):
    config = {"width": 3, "height": 2, "fps": 30, **properties}
    fake = FakeReader()
    monkeypatch.setattr(sensor_class, "open_device", lambda _: fake)
    sensor = sensor_class("camera", config)
    reader = sensor.open(mock=False, dataset_fps=10)
    try:
        assert isinstance(
            reader, LatestFrameReader if uses_worker else ShapeCheckedReader
        )
        assert sensor.rate_hz(10) == 30
    finally:
        reader.close()
    mock = sensor.open(mock=True, dataset_fps=10)
    assert isinstance(mock, ShapeCheckedReader)
    np.testing.assert_array_equal(mock.read().value, np.zeros(sensor.shape, np.uint8))

    if uses_worker:
        for value in ("true", 1, None):
            with pytest.raises(TypeError, match="camera.latest_frame"):
                sensor_class("camera", {**config, "latest_frame": value})
        camera = sensor_class("camera", {**config, "latest_frame": False})
        sync = camera.open(mock=False, dataset_fps=10)
        try:
            assert isinstance(sync, ShapeCheckedReader)
            sample = Sample(np.zeros(camera.shape, np.uint8), time.monotonic_ns())
            fake.frames.put(sample)
            assert sync.read() is sample
            assert fake.read_threads[-1] is current_thread()
        finally:
            sync.close()


@pytest.mark.parametrize(
    "frame",
    [np.zeros((3, 2, 3), np.uint8), np.zeros(SHAPE, np.float32)],
)
def test_frame_is_checked_before_it_enters_latest_slot(monkeypatch, frame):
    fake = FakeReader()
    camera = OpenCVRGB("camera", {"device": 0, "width": 3, "height": 2, "fps": 30})
    monkeypatch.setattr(camera, "open_device", lambda: fake)
    fake.frames.put(Sample(frame, time.monotonic_ns()))
    reader = camera.open(mock=False, dataset_fps=10)
    try:
        assert fake.closed.wait(2)
        with pytest.raises(ValueError, match="camera: frame .* configured .* uint8"):
            reader.read()
    finally:
        reader.close()


def test_source_publishes_original_capture_time_and_recorder_marks_stale(monkeypatch):
    cfg = replace(load_config("examples/mock/config.yaml"), mode="real", controllers={})
    camera = OpenCVRGB("camera", {"device": 0, "width": 3, "height": 2, "fps": 30})
    cfg = replace(cfg, sensors={"camera": camera})
    fake = FakeReader()
    monkeypatch.setattr(camera, "open_device", lambda: fake)
    sample = Sample(np.full(SHAPE, 7, np.uint8), time.monotonic_ns())
    fake.frames.put(sample)
    quit_msg = Publisher("session").make("session", {"command": "quit"})

    def events():
        fake.wait_until_consumed()
        yield "tick", None
        yield "tick", None
        yield "session", quit_msg

    events_iter = events()
    sent = []
    monkeypatch.setattr(node, "_event", lambda _: next(events_iter))
    monkeypatch.setattr(node, "_send", lambda _, port, msg: sent.append((port, msg)))
    node._source(None, camera, cfg, "sensor")

    (image,) = [msg for port, msg in sent if port == "sample"]
    assert image.t_capture_ns == sample.capture_ns
    status = next(msg.payload["fields"] for port, msg in sent if port == "status")
    assert {
        "capture_rate_hz",
        "rate_hz",
        "overwritten_frames",
        "latest_frame_age_ms",
    } <= status.keys()
    recorder = EpisodeRecorder(cfg)
    start = image.t_ready_ns + 1
    recorder.start("camera", start, write=False)
    recorder.ingest("camera", replace(image, t_receive_ns=start))
    recorder.stop(start + SECOND)
    first, *_, last = recorder.frames()
    assert first["observation.meta.camera.valid"][0] == 1
    assert last["observation.meta.camera.valid"][0] == 0
    for row in (first, last):
        rgb = row["observation.images.camera"]
        assert rgb.dtype == np.uint8 and rgb.shape == SHAPE and np.all(rgb == 7)
