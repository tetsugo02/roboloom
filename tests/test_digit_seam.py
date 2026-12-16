"""DIGIT seam detection and stream recovery, without hardware or network."""

import time
from threading import Event
from types import SimpleNamespace

import numpy as np
import pytest
import yaml

from roboloom.config import load_config
from roboloom.core.source import ConstantReader, Sample
from roboloom.errors import ConfigError
from roboloom.sensors.tactile.digit import DigitReader, DigitSensor
from roboloom.sensors.tactile.seam import Band, band_shifts, find_band, find_seam
from roboloom.sensors.vision.base import ShapeCheckedReader
from roboloom.sensors.vision.latest import LatestFrameReader
from roboloom.ui.render import RENDERERS


def native_image() -> np.ndarray:
    """A DIGIT-like native frame (240x320x3 uint8): smooth asymmetric illumination
    with a few soft blobs, no hard horizontal edges."""
    y, x = np.mgrid[0:240, 0:320].astype(np.float64)
    r2 = ((y - 120) / 240) ** 2 + ((x - 160) / 320) ** 2
    base = 220.0 - 0.6 * y - 40.0 * r2
    img = np.stack([base, base * 0.92, base * 0.85], axis=2)
    for by, bx, sigma, amp in (
        (60, 80, 25, 40),
        (170, 240, 30, 35),
        (120, 160, 45, 25),
    ):
        blob = amp * np.exp(-((y - by) ** 2 + (x - bx) ** 2) / (2 * sigma**2))
        img += blob[..., None]
    return np.clip(img, 0, 255).astype(np.uint8)


def to_get_frame(native: np.ndarray) -> np.ndarray:
    """What digit.get_frame() returns: the native frame transposed, then flipped along
    its first axis (cv2.flip(frame, 0)); native rows stay on axis 1."""
    return np.ascontiguousarray(native.transpose(1, 0, 2)[::-1])


def test_clean_image_has_no_seam():
    assert find_seam(to_get_frame(native_image())) is None


def test_contact_shapes_have_no_seam():
    native = native_image()
    y, x = np.mgrid[0:240, 0:320]
    ellipse = native.copy()  # a bright filled ellipse: contact in the middle
    ellipse[((y - 120) / 35) ** 2 + ((x - 160) / 90) ** 2 <= 1] = 255
    assert find_seam(to_get_frame(ellipse)) is None
    circle = native.copy()  # a bright filled circle touching the top edge
    circle[(y - 28) ** 2 + (x - 160) ** 2 <= 28**2] = 255
    assert find_seam(to_get_frame(circle)) is None


@pytest.mark.parametrize("shift", [1, 37, 120, 239 - 1])
def test_rolled_image_seam_is_the_shift(shift):
    rolled = np.roll(native_image(), shift, axis=0)
    assert find_seam(to_get_frame(rolled)) == shift


def test_find_seam_does_not_mutate_the_frame():
    frame = to_get_frame(np.roll(native_image(), 37, axis=0))
    before = frame.copy()
    find_seam(frame)
    np.testing.assert_array_equal(frame, before)


def test_find_seam_rejects_a_2d_array():
    with pytest.raises(ValueError):
        find_seam(np.zeros((240, 320), np.uint8))


def test_find_seam_is_fast_enough_for_every_tick():
    frame = to_get_frame(native_image())  # 320x240x3, as get_frame returns it
    began = time.perf_counter()
    for _ in range(200):
        find_seam(frame)
    assert time.perf_counter() - began < 2.0


class FakeDigit:
    """A list of frames to return in order; counts get_frame calls and disconnects."""

    def __init__(self, frames):
        self.frames = list(frames)
        self.calls = 0
        self.disconnects = 0

    def get_frame(self):
        frame = self.frames[self.calls]
        self.calls += 1
        return frame

    def disconnect(self):
        self.disconnects += 1


class Opener:
    """Hands out digits in order; after the first, raises while `fail` is set."""

    def __init__(self, *digits, fail=False):
        self.digits = list(digits)
        self.opens = 0
        self.fail = fail

    def __call__(self):
        self.opens += 1
        if self.opens > 1 and self.fail:
            raise ConnectionError("usb gone")
        return self.digits.pop(0)  # a failed attempt hands out no digit


def test_warmup_frames_are_discarded_at_open():
    clean = to_get_frame(native_image())
    digit = FakeDigit([clean] * 12)
    opener = Opener(digit)
    reader = DigitReader(opener, "digit", warmup_frames=10, log=lambda _: None)
    assert opener.opens == 1
    assert digit.calls == 10
    sample = reader.read()
    assert isinstance(sample, Sample)
    assert digit.calls == 11
    np.testing.assert_array_equal(sample.value, clean[..., ::-1])
    reader.close()
    assert digit.disconnects == 1


def test_persistent_seams_reopen_the_stream_once():
    native = native_image()
    clean = to_get_frame(native)
    seamed = to_get_frame(np.roll(native, 37, axis=0))
    assert not np.array_equal(clean[..., 0], clean[..., 2])  # channels differ
    first = FakeDigit([seamed] * 6)  # 3 warmup + 3 seam reads
    second = FakeDigit([clean] * 4)  # 3 warmup + 1 read
    opener = Opener(first, second)
    logs = []
    reader = DigitReader(
        opener, "digit", recover_after=3, warmup_frames=3, log=logs.append
    )
    assert first.calls == 3
    for _ in range(3):
        assert reader.read() is None
    assert reader.status() == {
        "seams": 3,
        "recoveries": 1,
        "seam_row": 37,
        "bands": 0,
        "read_errors": 0,
    }
    assert first.disconnects == 1
    assert opener.opens == 2
    assert second.calls == 3  # warmup discarded after the reopen
    assert logs == ["digit: row seam at 37, reopening the DIGIT stream (recovery 1)"]
    sample = reader.read()  # the next clean frame, BGR reversed to RGB
    np.testing.assert_array_equal(sample.value, clean[..., ::-1])
    assert second.calls == 4
    assert reader.status()["recoveries"] == 1


def test_a_clean_frame_resets_the_consecutive_count():
    native = native_image()
    clean = to_get_frame(native)
    seamed = to_get_frame(np.roll(native, 37, axis=0))
    digit = FakeDigit([seamed, seamed, clean, seamed, seamed])
    opener = Opener(digit)
    reader = DigitReader(
        opener, "digit", recover_after=3, warmup_frames=0, log=lambda _: None
    )
    assert reader.read() is None
    assert reader.read() is None
    assert reader.read() is not None  # clean: resets the count
    assert reader.read() is None
    assert reader.read() is None
    assert reader.status() == {
        "seams": 4,
        "recoveries": 0,
        "seam_row": 37,
        "bands": 0,
        "read_errors": 0,
    }
    assert opener.opens == 1
    assert digit.disconnects == 0


def test_seam_check_off_returns_every_frame():
    seamed = to_get_frame(np.roll(native_image(), 37, axis=0))
    digit = FakeDigit([seamed] * 5)
    reader = DigitReader(
        Opener(digit), "digit", seam_check=False, warmup_frames=0, log=lambda _: None
    )
    for _ in range(5):
        sample = reader.read()
        np.testing.assert_array_equal(sample.value, seamed[..., ::-1])
    assert reader.status() == {}


def test_failed_reopen_retries_slowly_then_raises():
    native = native_image()
    clean = to_get_frame(native)
    seamed = to_get_frame(np.roll(native, 37, axis=0))
    first = FakeDigit([seamed] * 3)
    second = FakeDigit([clean] * 2)
    opener = Opener(first, second, fail=True)
    now = [0.0]
    attempts = []

    def open_digit():
        if opener.opens:  # reopens only; the first open is not a recovery attempt
            attempts.append(now[0])
        return opener()

    reader = DigitReader(
        open_digit,
        "digit",
        recover_after=3,
        warmup_frames=0,
        lost_s=5.0,
        clock=lambda: now[0],
        log=lambda _: None,
    )
    for _ in range(3):
        assert reader.read() is None
    assert attempts == [0.0]  # recovery started at t=0: the immediate reopen failed
    assert reader.status()["recoveries"] == 1
    now[0] = 0.4
    assert reader.read() is None
    assert attempts == [0.0]  # no retry before 0.5 s
    for t in (0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 4.5, 5.0):
        now[0] = t
        assert reader.read() is None
    assert attempts == [0.0, 0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 4.5, 5.0]
    now[0] = 5.5  # failing for longer than lost_s since the recovery started
    with pytest.raises(
        ConnectionError, match="digit: cannot reopen the DIGIT stream for 5 s: usb gone"
    ):
        reader.read()
    opener.fail = False  # a later success clears the failure
    now[0] = 6.0
    sample = reader.read()
    np.testing.assert_array_equal(sample.value, clean[..., ::-1])
    assert reader.status()["recoveries"] == 1
    assert reader.read() is not None


def digit_cfg(**extra):
    cfg = {"height": 320, "width": 240, "fps": 30, "serial": "D1"}
    cfg.update(extra)
    return cfg


def test_sensor_defaults():
    sensor = DigitSensor("digit", digit_cfg())
    assert sensor.seam_check is True
    assert sensor.recover_after == 3
    assert sensor.warmup_frames == 10


@pytest.mark.parametrize("value", ["yes", 1, 0, None])
def test_seam_check_must_be_a_bool(value):
    with pytest.raises(TypeError, match="digit.seam_check"):
        DigitSensor("digit", digit_cfg(seam_check=value))


@pytest.mark.parametrize("value", [0, True, 1.5, -1, "3"])
def test_recover_after_must_be_an_int_at_least_one(value):
    with pytest.raises(ValueError, match="digit.recover_after"):
        DigitSensor("digit", digit_cfg(recover_after=value))


@pytest.mark.parametrize("value", [-1, True, 2.5, "10"])
def test_warmup_frames_must_be_a_non_negative_int(value):
    with pytest.raises(ValueError, match="digit.warmup_frames"):
        DigitSensor("digit", digit_cfg(warmup_frames=value))


def write_project(tmp_path, digit_cfg_extra):
    (tmp_path / "digit.yaml").write_text(
        yaml.safe_dump(
            {
                "type": "digit",
                "height": 320,
                "width": 240,
                "fps": 30,
                "serial": "D1",
                **digit_cfg_extra,
            }
        )
    )
    (tmp_path / "recorder.yaml").write_text("max_age_ms: {digit: 1000}\n")
    (tmp_path / "session.yaml").write_text("type: terminal\n")
    path = tmp_path / "config.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "repo_id": "local/seam",
                "output": "data",
                "mode": "mock",
                "dataset_fps": 10,
                "followers": {},
                "sensors": {"digit": "digit.yaml"},
                "recorder": "recorder.yaml",
                "session": "session.yaml",
            }
        )
    )
    return path


def test_unknown_keys_are_refused_at_config_load(tmp_path):
    path = write_project(tmp_path, {"seam_chek": True})
    with pytest.raises(ConfigError, match="sensors.digit: unknown keys seam_chek"):
        load_config(path)


def test_new_keys_load(tmp_path):
    path = write_project(
        tmp_path, {"seam_check": False, "recover_after": 5, "warmup_frames": 2}
    )
    sensor = load_config(path).sensors["digit"]
    assert sensor.seam_check is False
    assert sensor.recover_after == 5
    assert sensor.warmup_frames == 2


def test_shape_checked_reader_forwards_status():
    class Inner:
        def read(self):
            return None

        def close(self):
            pass

        def status(self):
            return {"seams": 2}

    reader = ShapeCheckedReader("digit", Inner(), (320, 240, 3))
    assert reader.status() == {"seams": 2}


def test_shape_checked_reader_without_inner_status():
    reader = ShapeCheckedReader(
        "cam", ConstantReader(np.zeros((320, 240, 3), np.uint8)), (320, 240, 3)
    )
    assert reader.status() == {}


def test_source_render_shows_seams_and_recoveries():
    _, detail = RENDERERS["sensor"](
        {"rate_hz": 30, "age_ms": 10, "misses": 4, "seams": 3, "recoveries": 1}
    )
    assert "seams 3  recoveries 1" in detail.plain
    spans = {detail.plain[s.start : s.end]: str(s.style) for s in detail.spans}
    assert spans["seams 3  recoveries 1"] == "yellow"
    _, detail = RENDERERS["sensor"]({"rate_hz": 30, "age_ms": 10, "misses": 0})
    assert "seams" not in detail.plain
    _, detail = RENDERERS["sensor"](
        {"rate_hz": 30, "age_ms": 10, "seams": 0, "recoveries": 0}
    )
    assert "seams" not in detail.plain


def test_latest_reader_invalidates_unread_frame_during_reopen():
    native = native_image()
    clean = to_get_frame(native)
    seamed = to_get_frame(np.roll(native, 37, axis=0))
    reopening, resume = Event(), Event()
    acquired, stop = Event(), Event()

    class ReopenedDigit(FakeDigit):
        def get_frame(self):
            if self.calls == 2:
                acquired.set()
                assert stop.wait(3)
                return clean
            return super().get_frame()

    first, second = FakeDigit([clean, clean, seamed]), ReopenedDigit([seamed, clean])

    def open_digit():
        if first.disconnects:
            reopening.set()
            assert resume.wait(3)
            return second
        return first

    driver = DigitReader(open_digit, "digit", recover_after=1, warmup_frames=1)
    reader = LatestFrameReader(
        ShapeCheckedReader("digit", driver, clean.shape), name="digit"
    )
    try:
        assert reopening.wait(2)
        assert reader.read() is None
        assert reader.status()["latest_frame_age_ms"] is None
        assert reader.status()["seams"] == reader.status()["recoveries"] == 1
        resume.set()
        assert acquired.wait(2)
        sample = reader.read()
        assert sample is not None
        np.testing.assert_array_equal(sample.value, clean[..., ::-1])
        assert reader.status()["overwritten_frames"] == 0
        assert reader.read() is None
    finally:
        resume.set()
        stop.set()
        reader.close()
    assert first.disconnects == second.disconnects == 1


def test_digit_timestamp_precedes_seam_detection(monkeypatch):
    clean = to_get_frame(native_image())
    clock = SimpleNamespace(ns=1)
    monkeypatch.setattr(
        "roboloom.sensors.tactile.digit.time",
        SimpleNamespace(monotonic_ns=lambda: clock.ns),
    )

    def find_seam(frame):
        assert frame is clean
        clock.ns = 2

    monkeypatch.setattr("roboloom.sensors.tactile.digit.find_seam", find_seam)
    digit = FakeDigit([clean])
    reader = DigitReader(lambda: digit, "digit", warmup_frames=0)
    try:
        sample = reader.read()
        assert sample is not None and sample.capture_ns == 1 and clock.ns == 2
    finally:
        reader.close()


@pytest.mark.parametrize("enabled", [True, False])
def test_latest_frame_is_accepted_at_config_load(tmp_path, enabled):
    path = write_project(tmp_path, {"latest_frame": enabled})
    config = load_config(path)
    sensor = config.sensors["digit"]
    assert isinstance(sensor, DigitSensor) and sensor.latest_frame is enabled


# Bands: one frame whose rows repeat the rows 50k further on (find_band).


def noisy_native(seed: int = 0, sigma: float = 1.6, base: np.ndarray | None = None):
    """native_image() (or `base`) with per-pixel sensor noise; raw DIGIT frames have
    sigma about 1.6 (median adjacent-row difference 3.2 to 3.4)."""
    rng = np.random.default_rng(seed)
    image = native_image() if base is None else base
    return np.clip(image + rng.normal(0, sigma, image.shape), 0, 255).astype(np.uint8)


def paste_band(native, row, rows, shift, start_col=0, end_col=0):
    """Rows `row`.. of `native` replaced in raster order by the bytes `shift` native
    rows further on (modulo the frame), as the DIGIT stream does: the band starts at
    column `start_col` of its first row and ends `end_col` columns into the row after
    its last, so its edges can fall mid-row."""
    height, width = native.shape[:2]
    flat = native.reshape(-1, 3)
    pasted = flat.copy()
    index = np.arange(row * width + start_col, (row + rows) * width + end_col)
    pasted[index % flat.shape[0]] = flat[(index + shift * width) % flat.shape[0]]
    return pasted.reshape(height, width, 3)


@pytest.mark.parametrize("sigma", [1.6, 2.0])
@pytest.mark.parametrize(
    ("row", "rows", "shift", "start_col", "end_col"),
    [
        (158, 23, 50, 0, 0),  # the measured left band of a raw recording
        (124, 16, 50, 0, 0),
        (100, 4, 50, 0, 0),  # a thin band
        (60, 5, -50, 170, 90),  # edges in the middle of a row
        (20, 120, 100, 33, 250),  # a wide band
        (200, 30, 50, 0, 0),  # source wraps past the last row (row r shows r+50-240)
        (210, 12, -200, 40, 300),
        (5, 8, 150, 300, 10),
    ],
)
def test_band_is_found(sigma, row, rows, shift, start_col, end_col):
    clean = noisy_native(1, sigma)
    frame = to_get_frame(paste_band(clean, row, rows, shift, start_col, end_col))
    previous = to_get_frame(noisy_native(2, sigma))
    for found in (find_band(frame), find_band(frame, previous)):
        # the reported pair can be another one: a band also repeats rows near its source
        assert found is not None and found.shift in band_shifts(frame.shape)


@pytest.mark.parametrize("sigma", [1.6, 2.0])
def test_several_bands_in_one_frame_are_found(sigma):
    native = noisy_native(3, sigma)
    for row, rows, shift, start_col in (
        (10, 6, 50, 100),
        (90, 40, -50, 120),
        (170, 4, 150, 200),
        (215, 9, 200, 70),
    ):
        native = paste_band(native, row, rows, shift, start_col, start_col // 2)
    frame = to_get_frame(native)
    assert find_band(frame) is not None
    # several seams: the argmax spreads, so find_seam misses this frame
    assert find_seam(frame) is None


def test_band_found_returns_where_the_rows_repeat():
    frame = to_get_frame(paste_band(noisy_native(4), 158, 23, 50))
    assert find_band(frame) == Band(158, 23, 50)


@pytest.mark.parametrize("seed", range(6))
@pytest.mark.parametrize("sigma", [1.6, 2.0])
def test_clean_noisy_frames_have_no_band(seed, sigma):
    previous = to_get_frame(noisy_native(seed + 100, sigma))
    frame = to_get_frame(noisy_native(seed, sigma))
    assert find_band(frame) is None
    assert find_band(frame, previous) is None


def contact_shapes() -> dict[str, np.ndarray]:
    native = native_image()
    y, x = np.mgrid[0:240, 0:320]
    shapes = {}
    ellipse = native.copy()
    ellipse[((y - 120) / 35) ** 2 + ((x - 160) / 90) ** 2 <= 1] = 255
    shapes["ellipse"] = ellipse
    circle = native.copy()
    circle[(y - 28) ** 2 + (x - 160) ** 2 <= 28**2] = 255
    shapes["circle at the top"] = circle
    # a ridge pattern repeating every 50 rows
    stripes = native.copy().astype(np.float64)
    stripes += 30 * np.sin(2 * np.pi * y / 50)[..., None]
    shapes["50-row ridges"] = np.clip(stripes, 0, 255).astype(np.uint8)
    pressed = native.copy()  # a wide flat press: rows saturate across all columns
    pressed[40:110] = 255
    shapes["flat press"] = pressed
    big = native.copy()  # a large saturated blob over most of the width
    big[((y - 120) / 90) ** 2 + ((x - 160) / 150) ** 2 <= 1] = 255
    shapes["large press"] = big
    return shapes


@pytest.mark.parametrize("shape", list(contact_shapes()))
def test_contact_shapes_have_no_band(shape):
    base = contact_shapes()[shape]
    frame = to_get_frame(noisy_native(5, 1.6, base))
    assert find_band(frame) is None
    if shape != "50-row ridges":
        # Against the scene before contact. Synthetic ridges whose step cancels the
        # illumination gradient 40 rows away fool the previous-frame test; none of
        # 103,744 recorded raw frames did.
        assert find_band(frame, to_get_frame(noisy_native(6))) is None


def test_uniform_rows_are_not_a_band():
    flat = np.full((240, 320, 3), 128, np.uint8)  # e.g. a covered sensor
    assert find_band(to_get_frame(flat)) is None
    assert find_band(to_get_frame(flat), to_get_frame(noisy_native(7))) is None


def test_previous_frame_finds_a_band_blurred_by_lossy_coding():
    """MP4-like: the pasted rows are no longer exact copies. Alone the frame needs
    copies within 4 grey levels; against the previous frame, 8 are enough when the same
    rows differed there."""
    clean = noisy_native(8, 0.0)
    rng = np.random.default_rng(9)
    pasted = paste_band(clean, 100, 8, 50).astype(np.float64)
    pasted[100:108] += rng.normal(0, 7.0, pasted[100:108].shape)  # blur the copy
    frame = to_get_frame(np.clip(pasted, 0, 255).astype(np.uint8))
    assert find_band(frame) is None
    found = find_band(frame, to_get_frame(clean))
    assert found is not None and found.shift == 50


def test_band_shifts_follow_the_stream_size():
    assert band_shifts((320, 240, 3)) == (50, 100, 150, 200)  # QVGA, measured
    assert band_shifts((640, 480, 3)) == (25, 50, 75, 100)  # VGA, unverified


def test_vga_clean_frame_has_no_band():
    y, x = np.mgrid[0:480, 0:640].astype(np.float64)
    base = 200.0 - 0.3 * y - 40.0 * ((y - 240) / 480) ** 2 - 30 * ((x - 320) / 640) ** 2
    native = np.stack([base, base * 0.9, base * 0.8], axis=2)
    assert find_band(to_get_frame(noisy_native(10, 1.6, native))) is None


def test_find_band_accepts_float_frames_and_does_not_mutate():
    frame = to_get_frame(paste_band(noisy_native(11), 50, 10, 50))
    before = frame.copy()
    assert find_band(frame.astype(np.float32)) == find_band(frame) is not None
    np.testing.assert_array_equal(frame, before)


def test_find_band_rejects_a_2d_array():
    with pytest.raises(ValueError):
        find_band(np.zeros((320, 240), np.uint8))


def test_find_band_is_fast_enough_for_every_tick():
    frame = to_get_frame(noisy_native(12))
    previous = to_get_frame(noisy_native(13))
    began = time.perf_counter()
    for _ in range(200):
        find_band(frame, previous)
    assert time.perf_counter() - began < 1.0  # 0.2 to 0.5 ms each on a desktop CPU


def test_band_frames_are_dropped_without_reopening():
    clean = to_get_frame(noisy_native(14))
    band = to_get_frame(paste_band(noisy_native(15), 120, 20, 50, 160, 160))
    assert find_seam(band) is None  # edges mid-row: no single seam row
    digit = FakeDigit([clean, band, band, band, band, clean])
    opener = Opener(digit)
    logs = []
    reader = DigitReader(
        opener, "digit", recover_after=3, warmup_frames=0, log=logs.append
    )
    assert reader.read() is not None
    for _ in range(4):
        assert reader.read() is None
    sample = reader.read()
    np.testing.assert_array_equal(sample.value, clean[..., ::-1])
    assert opener.opens == 1 and digit.disconnects == 0
    assert reader.status() == {
        "seams": 0,
        "recoveries": 0,
        "seam_row": None,
        "bands": 4,
        "read_errors": 0,
    }
    # the first band only: later ones fall within 10 s
    assert logs == [
        (
            "digit: dropped a frame with pasted rows: 19 native rows from 121 repeat "
            "the rows 50 further on (bands 1, seams 0, recoveries 0)"
        )
    ]


def test_a_band_neither_counts_nor_resets_the_consecutive_seams():
    native = noisy_native(16)
    seamed = to_get_frame(np.roll(native, 37, axis=0))
    band = to_get_frame(paste_band(noisy_native(17), 120, 20, 50, 160, 160))
    assert find_seam(band) is None
    first = FakeDigit([seamed, band, seamed, seamed])
    second = FakeDigit([to_get_frame(native)])
    opener = Opener(first, second)
    reader = DigitReader(
        opener, "digit", recover_after=3, warmup_frames=0, log=lambda _: None
    )
    for _ in range(4):
        assert reader.read() is None
    assert reader.status()["seams"] == 3 and reader.status()["bands"] == 1
    assert reader.recoveries == 1 and opener.opens == 2


def test_band_log_is_rate_limited_with_running_totals():
    clean = to_get_frame(noisy_native(18))
    band = to_get_frame(paste_band(noisy_native(19), 30, 6, 100, 160, 160))
    assert find_seam(band) is None
    now = [0.0]
    logs = []
    digit = FakeDigit([clean] + [band] * 5)
    reader = DigitReader(
        Opener(digit),
        "digit",
        warmup_frames=0,
        clock=lambda: now[0],
        log=logs.append,
    )
    reader.read()
    for t in (1.0, 2.0, 5.0, 11.0, 12.0):
        now[0] = t
        reader.read()
    assert [line.split("(")[1] for line in logs] == [
        "bands 1, seams 0, recoveries 0)",
        "bands 4, seams 0, recoveries 0)",
    ]
    reader.close()
    assert logs[-1] == "digit: closing; bands 5, seams 0, read errors 0, recoveries 0"


def test_reopen_forgets_the_previous_frame(monkeypatch):
    native = noisy_native(20)
    clean, seamed = to_get_frame(native), to_get_frame(np.roll(native, 37, axis=0))
    previous = []

    def find_band(frame, prev=None):
        previous.append(prev)

    monkeypatch.setattr("roboloom.sensors.tactile.digit.find_band", find_band)
    first = FakeDigit([clean, seamed])
    second = FakeDigit([clean, clean])
    reader = DigitReader(
        Opener(first, second),
        "digit",
        recover_after=1,
        warmup_frames=0,
        log=lambda _: None,
    )
    for _ in range(4):
        reader.read()
    assert previous[0] is None  # the first frame of a stream
    assert previous[1] is None  # the first frame after the reopen
    assert previous[2] is clean


def test_digit_log_goes_to_the_session_log_dir(tmp_path, monkeypatch, capsys):
    from roboloom.sensors.tactile.digit import _log

    monkeypatch.setenv("ROBOLOOM_LOG_DIR", str(tmp_path))
    _log("digit_left: dropped a frame")
    assert capsys.readouterr().err == "digit_left: dropped a frame\n"
    written = (tmp_path / "digit.log").read_text()
    assert written.endswith(" digit_left: dropped a frame\n")
    monkeypatch.delenv("ROBOLOOM_LOG_DIR")
    _log("no log dir")  # stderr only
    assert "no log dir" not in (tmp_path / "digit.log").read_text()


def test_source_render_shows_bands():
    _, detail = RENDERERS["sensor"]({"rate_hz": 30, "age_ms": 10, "bands": 2})
    assert "bands 2" in detail.plain
    _, detail = RENDERERS["sensor"](
        {"rate_hz": 30, "age_ms": 10, "bands": 0, "read_errors": 0}
    )
    assert "bands" not in detail.plain


class FailingDigit(FakeDigit):
    """Raises on the listed get_frame calls (0-based), like digit_interface does."""

    def __init__(self, frames, fail_at):
        super().__init__(frames)
        self.fail_at = set(fail_at)

    def get_frame(self):
        if self.calls in self.fail_at:
            self.calls += 1
            raise RuntimeError("Unable to grab frame")
        return super().get_frame()


def test_one_failed_read_is_dropped_and_the_stream_goes_on():
    clean = to_get_frame(native_image())
    digit = FailingDigit([clean] * 4, fail_at={1})
    logs = []
    reader = DigitReader(Opener(digit), "digit", warmup_frames=0, log=logs.append)
    assert reader.read() is not None
    assert reader.read() is None  # the failed grab
    assert reader.read() is not None
    assert reader.status()["read_errors"] == 1 and reader.status()["recoveries"] == 0
    assert digit.disconnects == 0
    assert "frame read failed" in logs[0]


def test_reads_failing_in_a_row_reopen_the_stream():
    clean = to_get_frame(native_image())
    first = FailingDigit([clean] * 4, fail_at={1, 2, 3})
    second = FakeDigit([clean] * 3)
    opener = Opener(first, second)
    reader = DigitReader(
        opener, "digit", recover_after=3, warmup_frames=1, log=lambda _: None
    )
    for _ in range(3):
        assert reader.read() is None
    assert first.disconnects == 1 and opener.opens == 2
    assert reader.status()["recoveries"] == 1 and reader.status()["read_errors"] == 3
    assert reader.read() is not None
