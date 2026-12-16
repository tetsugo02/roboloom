"""DIGIT `backend: v4l2` without hardware: a fake cv2 and a temporary sysfs tree."""

from __future__ import annotations

import builtins
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import numpy as np
import pytest

from roboloom.sensors.tactile import digit as digit_module
from roboloom.sensors.tactile.digit import (
    STREAM_FPS,
    DigitReader,
    DigitSensor,
    find_digit_device,
    open_v4l2_digit,
)

CAP_V4L2 = 200
FOURCC, WIDTH, HEIGHT, FPS, BUFFERSIZE, ZOOM = 6, 3, 4, 5, 38, 27


def fourcc(text: str) -> int:
    return sum(ord(c) << (8 * i) for i, c in enumerate(text))


class FakeCapture:
    """cv2.VideoCapture: records settings; `delivers` overrides what get() reports."""

    def __init__(self, path, api, *, opened=True, delivers=None, frames=None):
        self.path, self.api, self.opened = path, api, opened
        self.props: dict[int, float] = {}
        self.delivers = delivers or {}
        self.frames = list(frames or [])
        self.released = False

    def isOpened(self):
        return self.opened

    def set(self, prop, value):
        self.props[prop] = value
        return True

    def get(self, prop):
        return float(self.delivers.get(prop, self.props.get(prop, 0)))

    def read(self):
        if not self.frames:
            return False, None
        return True, self.frames.pop(0)

    def release(self):
        self.released = True


def fake_cv2(monkeypatch, **capture_kwargs):
    made: list[FakeCapture] = []

    def capture(path, api):
        made.append(FakeCapture(path, api, **capture_kwargs))
        return made[-1]

    cv2 = SimpleNamespace(
        CAP_V4L2=CAP_V4L2,
        CAP_PROP_FOURCC=FOURCC,
        CAP_PROP_FRAME_WIDTH=WIDTH,
        CAP_PROP_FRAME_HEIGHT=HEIGHT,
        CAP_PROP_FPS=FPS,
        CAP_PROP_BUFFERSIZE=BUFFERSIZE,
        CAP_PROP_ZOOM=ZOOM,
        VideoCapture=capture,
        VideoWriter_fourcc=lambda *c: fourcc("".join(c)),
    )
    monkeypatch.setitem(sys.modules, "cv2", cv2)
    return made


def stream_frame(height=240, width=320) -> np.ndarray:
    """A BGR stream frame (height, width, 3) with distinct values everywhere."""
    return (
        (np.arange(height * width * 3) % 251).astype(np.uint8).reshape(height, width, 3)
    )


# --- opening -------------------------------------------------------------------------


def test_open_sets_yuyv_size_and_rate_only(monkeypatch):
    made = fake_cv2(monkeypatch)
    digit = open_v4l2_digit("/dev/video7", 320, 240, 30, "digit")
    (capture,) = made
    assert (capture.path, capture.api) == ("/dev/video7", CAP_V4L2)
    assert capture.props == {
        FOURCC: fourcc("YUYV"),
        WIDTH: 320,
        HEIGHT: 240,
        FPS: 30.0,
    }
    assert BUFFERSIZE not in capture.props and ZOOM not in capture.props
    assert not capture.released
    digit.disconnect()
    assert capture.released


@pytest.mark.parametrize(
    ("delivers", "message"),
    [
        ({WIDTH: 640, HEIGHT: 480}, "delivers 640x480 30 fps 'YUYV'"),
        ({FPS: 60.0}, "delivers 320x240 60 fps 'YUYV'"),
        ({FOURCC: fourcc("MJPG")}, "delivers 320x240 30 fps 'MJPG'"),
    ],
)
def test_open_refuses_and_releases_a_wrong_readback(monkeypatch, delivers, message):
    made = fake_cv2(monkeypatch, delivers=delivers)
    with pytest.raises(ValueError, match=message):
        open_v4l2_digit("/dev/video7", 320, 240, 30, "digit")
    assert made[0].released


def test_open_accepts_a_rate_within_half_a_frame(monkeypatch):
    fake_cv2(monkeypatch, delivers={FPS: 30.3})
    open_v4l2_digit("/dev/video7", 320, 240, 30, "digit")


def test_open_refuses_and_releases_an_unopened_device(monkeypatch):
    made = fake_cv2(monkeypatch, opened=False)
    with pytest.raises(ConnectionError, match="digit: cannot open /dev/video7"):
        open_v4l2_digit("/dev/video7", 320, 240, 30, "digit")
    assert made[0].released


def test_failed_read_raises(monkeypatch):
    fake_cv2(monkeypatch)
    digit = open_v4l2_digit("/dev/video7", 320, 240, 30, "digit")
    with pytest.raises(ConnectionError, match="cannot read a frame from /dev/video7"):
        digit.get_frame()


def test_orientation_matches_digit_interface(monkeypatch):
    di = pytest.importorskip("digit_interface.digit")
    frame = stream_frame()
    sdk = di.Digit()  # no serial: does not look for a device
    sdk._Digit__dev = FakeCapture("", 0, frames=[frame.copy()])
    expected = sdk.get_frame()
    fake_cv2(monkeypatch, frames=[frame.copy()])
    got = open_v4l2_digit("/dev/video7", 320, 240, 30, "digit").get_frame()
    assert got.shape == expected.shape == (320, 240, 3)
    np.testing.assert_array_equal(got, expected)


def test_orientation_without_digit_interface(monkeypatch):
    # cv2.transpose then cv2.flip(frame, 0): rows of the transposed frame reversed
    frame = stream_frame()
    fake_cv2(monkeypatch, frames=[frame])
    got = open_v4l2_digit("/dev/video7", 320, 240, 30, "digit").get_frame()
    assert got.flags.c_contiguous
    assert got[0, 0].tolist() == frame[0, -1].tolist()
    assert got[-1, 0].tolist() == frame[0, 0].tolist()
    assert got[0, -1].tolist() == frame[-1, -1].tolist()


# --- sysfs ---------------------------------------------------------------------------


def add_video(root: Path, node: str, *, index: int, serial: str, product="DIGIT"):
    usb = root / "devices" / "usb1" / f"1-{serial}"
    interface = usb / f"1-{serial}:1.0"
    interface.mkdir(parents=True, exist_ok=True)
    (usb / "serial").write_text(serial + "\n")
    (usb / "product").write_text(product + "\n")
    video = root / "class" / "video4linux" / node
    video.mkdir(parents=True)
    (video / "index").write_text(f"{index}\n")
    (video / "device").symlink_to(interface)


def test_find_by_serial_with_index_zero(tmp_path):
    add_video(tmp_path, "video2", index=1, serial="D20001")
    add_video(tmp_path, "video3", index=0, serial="D20001")
    add_video(tmp_path, "video4", index=0, serial="D20002")
    assert find_digit_device("D20001", tmp_path) == "/dev/video3"
    assert find_digit_device("D20002", tmp_path) == "/dev/video4"


def test_only_index_zero_counts(tmp_path):
    add_video(tmp_path, "video5", index=1, serial="D20001")
    with pytest.raises(ConnectionError, match="DIGIT serials found: none"):
        find_digit_device("D20001", tmp_path)


def test_unknown_serial_lists_the_digits_found(tmp_path):
    add_video(tmp_path, "video0", index=0, serial="CAM1", product="USB Camera")
    add_video(tmp_path, "video1", index=0, serial="D20002")
    add_video(tmp_path, "video2", index=0, serial="D20001")
    with pytest.raises(
        ConnectionError,
        match="no DIGIT with serial D9; DIGIT serials found: D20001, D20002",
    ):
        find_digit_device("D9", tmp_path)


def test_missing_sysfs_tree(tmp_path):
    with pytest.raises(ConnectionError, match="found: none"):
        find_digit_device("D1", tmp_path)


# --- sensor configuration -------------------------------------------------------------


def digit_cfg(**extra):
    cfg = {"height": 320, "width": 240, "fps": 30, "serial": "D20001"}
    cfg.update(extra)
    return cfg


def test_backend_defaults_to_v4l2_on_linux(monkeypatch):
    assert digit_module.DEFAULT_BACKEND == (
        "v4l2" if sys.platform.startswith("linux") else "sdk"
    )
    monkeypatch.setattr(digit_module, "DEFAULT_BACKEND", "v4l2")
    assert DigitSensor("digit", digit_cfg()).backend == "v4l2"
    monkeypatch.setattr(digit_module, "DEFAULT_BACKEND", "sdk")
    assert DigitSensor("digit", digit_cfg()).backend == "sdk"
    assert "backend" in DigitSensor.keys


@pytest.mark.parametrize("value", ["V4L2", "ffmpeg", None, 1])
def test_backend_must_be_known(value):
    with pytest.raises(ValueError, match="digit.backend"):
        DigitSensor("digit", digit_cfg(backend=value))


@pytest.mark.parametrize(
    ("resolution", "height", "width", "fps"),
    [
        ("QVGA", 320, 240, 60),
        ("QVGA", 320, 240, 30),
        ("VGA", 640, 480, 30),
        ("VGA", 640, 480, 15),
    ],
)
def test_v4l2_accepts_the_stream_rates(resolution, height, width, fps):
    cfg = digit_cfg(
        backend="v4l2", resolution=resolution, height=height, width=width, fps=fps
    )
    assert DigitSensor("digit", cfg).fps == fps


def test_v4l2_refuses_an_unsupported_rate():
    with pytest.raises(ValueError, match=r"digit: QVGA supports fps \[30, 60\]"):
        DigitSensor("digit", digit_cfg(backend="v4l2", fps=15))


def test_stream_rates_match_digit_interface():
    di = pytest.importorskip("digit_interface.digit")
    for resolution, rates in STREAM_FPS.items():
        stream = di.Digit.STREAMS[resolution]
        assert sorted(stream["fps"].values()) == sorted(rates)
        res = stream["resolution"]
        assert (res["width"], res["height"]) == digit_module.RESOLUTIONS[resolution]


@pytest.fixture
def no_digit_interface(monkeypatch):
    """Forget digit_interface and fail on any import of it."""
    for name in list(sys.modules):
        if name.split(".")[0] == "digit_interface":
            monkeypatch.delitem(sys.modules, name)

    def guarded(name, *args, **kwargs):
        if name.split(".")[0] == "digit_interface":
            raise AssertionError("backend: v4l2 imported digit_interface")
        return real_import(name, *args, **kwargs)

    real_import = builtins.__import__
    monkeypatch.setattr(builtins, "__import__", guarded)
    monkeypatch.setattr(
        digit_module, "import_module", lambda name: guarded(name, fromlist=["_"])
    )


def test_v4l2_opens_through_sysfs_without_digit_interface(
    monkeypatch, tmp_path, no_digit_interface
):
    add_video(tmp_path, "video9", index=0, serial="D20001")
    monkeypatch.setattr(digit_module, "SYSFS_ROOT", str(tmp_path))
    frame = stream_frame()
    made = fake_cv2(monkeypatch, frames=[frame] * 3)
    sensor = DigitSensor("digit", digit_cfg(backend="v4l2", fps=60, warmup_frames=2))
    reader = sensor.open_device()
    assert isinstance(reader, DigitReader)
    (capture,) = made
    assert capture.path == "/dev/video9" and capture.props[FPS] == 60.0
    sample = reader.read()
    assert sample is not None and sample.value.shape == (320, 240, 3)
    reader.close()
    assert capture.released
    assert not any(name.startswith("digit_interface") for name in sys.modules)


def test_v4l2_opener_raises_for_a_missing_serial(monkeypatch, tmp_path):
    add_video(tmp_path, "video1", index=0, serial="D20002")
    monkeypatch.setattr(digit_module, "SYSFS_ROOT", str(tmp_path))
    fake_cv2(monkeypatch)
    opener = DigitSensor("digit", digit_cfg(backend="v4l2")).digit_opener()
    with pytest.raises(ConnectionError, match="found: D20002"):
        opener()


def test_v4l2_read_failure_during_warmup_raises(monkeypatch, tmp_path):
    add_video(tmp_path, "video1", index=0, serial="D20001")
    monkeypatch.setattr(digit_module, "SYSFS_ROOT", str(tmp_path))
    fake_cv2(monkeypatch, frames=[])
    sensor = DigitSensor("digit", digit_cfg(backend="v4l2", warmup_frames=1))
    with pytest.raises(ConnectionError, match="cannot read a frame"):
        sensor.open_device()


class FakeSdkDigit:
    """digit_interface.Digit stand-in recording the calls of the sdk opener."""

    STREAMS: ClassVar[dict] = {
        "VGA": {
            "resolution": {"width": 640, "height": 480},
            "fps": {"30fps": 30, "15fps": 15},
        },
        "QVGA": {
            "resolution": {"width": 320, "height": 240},
            "fps": {"60fps": 60, "30fps": 30},
        },
    }
    calls: ClassVar[list] = []

    def __init__(self, serial=None, name=None):
        self.calls.append(("init", serial, name))

    def connect(self):
        self.calls.append(("connect",))

    def set_resolution(self, stream):
        self.calls.append(("set_resolution", stream["resolution"]))

    def set_fps(self, fps):
        self.calls.append(("set_fps", fps))

    def get_frame(self):
        return np.zeros((320, 240, 3), np.uint8)

    def disconnect(self):
        self.calls.append(("disconnect",))


def test_sdk_opens_through_digit_interface(monkeypatch):
    FakeSdkDigit.calls = []
    monkeypatch.setitem(
        sys.modules, "digit_interface", SimpleNamespace(Digit=FakeSdkDigit)
    )

    def no_cv2(*_):
        raise AssertionError("sdk must not open cv2 itself")

    monkeypatch.setitem(sys.modules, "cv2", SimpleNamespace(VideoCapture=no_cv2))
    sensor = DigitSensor(
        "digit", digit_cfg(name="left", warmup_frames=0, backend="sdk")
    )
    reader = sensor.open_device()
    assert FakeSdkDigit.calls == [
        ("init", "D20001", "left"),
        ("connect",),
        ("set_resolution", {"width": 320, "height": 240}),
        ("set_fps", 30),
    ]
    reader.close()
    assert FakeSdkDigit.calls[-1] == ("disconnect",)


def test_sdk_rate_is_still_checked_at_open(monkeypatch):
    monkeypatch.setitem(
        sys.modules, "digit_interface", SimpleNamespace(Digit=FakeSdkDigit)
    )
    sensor = DigitSensor(
        "digit", digit_cfg(fps=15, backend="sdk")
    )  # accepted until it opens
    with pytest.raises(ValueError, match=r"digit: QVGA supports fps \[30, 60\]"):
        sensor.open_device()
