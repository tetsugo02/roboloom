"""An episode is not recorded when a source's `frame()` disagrees with its `features()`:
LeRobot would refuse the rows only once the episode is over, when it is saved."""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
import torch
from PIL import Image
from test_video_codec import _cfg

from roboloom.config import RobotConfig, load_config, parse_config, read_config
from roboloom.core.protocol import Envelope
from roboloom.core.source import ConstantReader, Source
from roboloom.estimators.base import Estimate
from roboloom.recording import EpisodeRecorder, spool
from roboloom.recording.first_row import check_first_row
from roboloom.sensors import SENSORS

KEY = "observation.probe"
F32 = {"dtype": "float32", "shape": (2,), "names": None}


class Probe(Source):
    """A sensor whose features and values the test chooses."""

    kind = "probe"

    def __init__(self, features: dict, values: dict, empty: dict | None = None):
        super().__init__("probe", {"fps": 10})
        self._features, self._values = features, values
        self._empty = values if empty is None else empty

    def open(self, mock, dataset_fps):
        return ConstantReader(np.zeros(2))

    def encode(self, sample):
        return {}

    def features(self, dataset_fps):
        return {key: dict(value) for key, value in self._features.items()}

    def frame(self, msg, dataset_fps):
        return dict(self._values if msg is not None else self._empty)


def _probed(tmp_path: Path, probe: Probe, background: bool = True) -> RobotConfig:
    cfg = _cfg(tmp_path)
    return replace(
        cfg,
        sensors={**cfg.sensors, "probe": probe},
        max_age_ms={**cfg.max_age_ms, "probe": 1000},
        recorder={"background_save": background},
    )


def _recorder(cfg: RobotConfig, *, sampled: bool = True) -> EpisodeRecorder:
    recorder = EpisodeRecorder(cfg, **cfg.recorder)
    recorder.open_dataset()
    if sampled:
        t = time.monotonic_ns()
        recorder.ingest("probe", Envelope("probe", "probe", "boot", 0, t, t, {}))
    return recorder


@pytest.mark.parametrize("background", [True, False])
@pytest.mark.parametrize(
    ("features", "values", "message"),
    [
        (
            {KEY: F32},
            {KEY: np.zeros(2)},
            r"probe: observation\.probe.*float64.*float32",
        ),
        (
            {KEY: F32},
            {KEY: np.zeros(3, np.float32)},
            r"probe: observation\.probe.*\(3,\).*\(2,\)",
        ),
        ({KEY: F32}, {}, r"probe: observation\.probe.*missing"),
        (
            {KEY: F32},
            {KEY: np.zeros(2, np.float32), "observation.extra": np.zeros(1)},
            r"probe: observation\.extra.*not in features\(\)",
        ),
        (
            {KEY: {"dtype": "video", "shape": (4, 6, 3), "names": None}},
            {KEY: np.zeros((6, 4, 3), np.uint8)},
            r"probe: observation\.probe.*\(6, 4, 3\).*\(4, 6, 3\)",
        ),
        (
            {KEY: {"dtype": "string", "shape": (1,), "names": None}},
            {KEY: np.zeros(1, np.float32)},
            r"probe: observation\.probe is .*text",
        ),
    ],
)
def test_start_is_refused_with_the_node_and_the_column(
    tmp_path, features, values, message, background
):
    cfg = _probed(tmp_path, Probe(features, values), background)
    recorder = _recorder(cfg)
    with pytest.raises(ValueError, match=message):
        recorder.start("pick")
    # nothing is left behind: no episode to stop, save, or retry at the next launch
    assert not recorder.active and not recorder.stopped and recorder.spool is None
    assert not list((Path(cfg.output) / spool.DIRECTORY).glob("*"))
    recorder.close()


def test_every_wrong_column_is_named_at_once(tmp_path):
    features = {KEY: F32, "observation.other": F32}
    probe = Probe(features, {KEY: np.zeros(2), "observation.other": np.zeros(2)})
    recorder = _recorder(_probed(tmp_path, probe))
    with pytest.raises(ValueError, match=r"observation\.probe.*observation\.other"):
        recorder.start("pick")
    recorder.close()


@pytest.mark.parametrize(
    ("empty", "wrong"),
    [
        ({KEY: np.zeros(2)}, r"probe: observation\.probe is float64 .* says float32"),
        # stacked with samples that follow it would become float32: none may follow
        ({KEY: np.zeros(2, np.float16)}, r"probe: observation\.probe is float16"),
        ({}, r"probe: observation\.probe is missing"),
    ],
    ids=["wider", "narrower", "missing"],
)
def test_a_source_that_sent_nothing_is_checked_with_its_empty_frame(
    tmp_path, empty, wrong
):
    probe = Probe({KEY: F32}, {KEY: np.zeros(2, np.float32)}, empty)
    recorder = _recorder(_probed(tmp_path, probe), sampled=False)
    with pytest.raises(ValueError, match=wrong + ".*no sample yet.*wait") as refused:
        recorder.start("pick")
    assert "could not be saved" not in str(refused.value)  # a sample may still come
    t = time.monotonic_ns()
    recorder.ingest("probe", Envelope("probe", "probe", "boot", 0, t, t, {}))
    recorder.start("pick")
    assert recorder.active
    recorder.discard()
    recorder.close()


def test_only_a_source_without_a_sample_is_said_to_have_sent_none(tmp_path):
    cfg = _probed(tmp_path, Probe({KEY: F32}, {KEY: np.zeros(2)}))
    other = Probe({"observation.other": F32}, {"observation.other": np.zeros(2)})
    cfg.sensors["other"] = other
    t = time.monotonic_ns()
    sampled = {"probe": Envelope("probe", "probe", "boot", 0, t, t, {})}
    with pytest.raises(ValueError, match="the episode could not be saved") as refused:
        check_first_row(cfg, sampled)
    probe, silent = str(refused.value).split("; ")
    assert "probe: observation.probe" in probe and "no sample" not in probe
    assert "other: observation.other" in silent
    assert "other has sent no sample yet: wait for its first one" in silent


@pytest.mark.parametrize("sampled", [True, False])
def test_a_frame_that_raises_is_refused_with_the_node(tmp_path, sampled):
    class Raising(Probe):
        def frame(self, msg, dataset_fps):
            return {KEY: msg.payload["force"]}

    recorder = _recorder(_probed(tmp_path, Raising({KEY: F32}, {})), sampled=sampled)
    error = "KeyError: 'force'" if sampled else "AttributeError: 'NoneType' object"
    with pytest.raises(
        ValueError, match=rf"probe: frame\(\) raised {error}"
    ) as refused:
        recorder.start("pick")
    assert ("no sample yet" in str(refused.value)) is not sampled
    assert not recorder.active and recorder.spool is None
    recorder.close()


# What the save accepts today must go on being recorded: the row reaches LeRobot as the
# spool gives it back, or as `frame()` returned it with `background_save: false`.
ACCEPTED = {
    "a list": (F32, [np.float32(1), np.float32(2)], [True, False]),
    "a list shape": ({**F32, "shape": [2]}, np.zeros(2, np.float32), [True, True]),
    "text": ({"dtype": "string", "shape": (1,), "names": None}, "abc", [True, True]),
    "a float image": (
        {"dtype": "image", "shape": (4, 6, 3), "names": None},
        np.zeros((4, 6, 3), np.float32),
        [True, True],
    ),
    "a PIL image": (
        {"dtype": "image", "shape": (4, 6, 3), "names": None},
        Image.new("RGB", (6, 4)),
        [True, True],
    ),
    "a tensor": (F32, torch.zeros(2), [True, True]),
    "a number": ({**F32, "shape": (1,)}, np.float32(1), [False, False]),
    # stacking the spooled rows makes the byte order this machine's
    "a big-endian array": (F32, np.zeros(2, ">f4"), [True, False]),
    "an image without channels": (
        {"dtype": "image", "shape": (4, 6), "names": None},
        np.zeros((4, 6), np.uint8),
        [False, False],
    ),
    "a channel-first image": (
        {"dtype": "image", "shape": (3, 4, 6), "names": None},
        np.zeros((4, 6, 3), np.uint8),
        [True, True],
    ),
}


@pytest.mark.parametrize("background", [True, False])
@pytest.mark.parametrize("name", ACCEPTED)
def test_the_check_agrees_with_what_lerobot_accepts(tmp_path, name, background):
    from lerobot.datasets.feature_utils import validate_frame

    feature, value, saved = ACCEPTED[name]
    cfg = _probed(tmp_path, Probe({KEY: feature}, {KEY: value}), background)
    recorder = _recorder(cfg)
    assert recorder.dataset is not None

    def accepted() -> bool:
        """What LeRobot says of the row on this way to the dataset."""
        given = value.numpy() if isinstance(value, torch.Tensor) else value
        row = {KEY: given, "task": "pick"}  # `add_frame` converts tensors first
        if background:
            trial = spool.EpisodeSpool(
                tmp_path / "trial", (KEY,) if feature["dtype"] == "image" else (), 0
            )
            trial.add(row)
            trial.close()
            trial.mark_ready({"task": "pick"})
            (row,) = spool.rows(trial.path)
        features = {KEY: recorder.dataset.meta.features[KEY]}
        try:
            validate_frame(row, features)
        except ValueError:
            return False
        return True

    assert accepted() is saved[0 if background else 1]
    if accepted():
        recorder.start("pick")
        assert recorder.active
        recorder.discard()
    else:
        with pytest.raises(ValueError, match=KEY):
            recorder.start("pick")
    recorder.close()


MOCK = "examples/mock/config.yaml"
HAND_HELD = ".roboloom/pika-handheld-mock/config.yaml"
CAMERA = {"height": 48, "width": 64, "fps": 10}
SENSOR_SETTINGS = [
    {"type": "realsense_rgb", "serial": "1", **CAMERA},
    {"type": "opencv_rgb", "device": 0, **CAMERA},
    {"type": "v4l2_rgb", "device": "/dev/video0", "storage": "image", **CAMERA},
    {"type": "digit", "serial": "D1", "height": 320, "width": 240, "fps": 60},
    {"type": "pcm_mono", "device": "mic", "channels": 1, "sample_rate": 16000},
    {"type": "mel_mono", "device": "mic", "channels": 1},
]


def _with_every_sensor(tmp_path: Path) -> RobotConfig:
    sensors = {
        settings["type"]: SENSORS.get(settings["type"])(settings["type"], settings)
        for settings in SENSOR_SETTINGS
    }
    return replace(_cfg(tmp_path), sensors=sensors)


def _with_an_estimator(tmp_path: Path) -> RobotConfig:
    tree = read_config(MOCK, ["bilateral"])
    tree["estimators"]["effort"]["record"] = True
    tree["recorder"]["max_age_ms"]["effort"] = 100
    return parse_config(tree)


@pytest.mark.parametrize(
    ("load", "sources"),
    [
        (
            lambda tmp_path: load_config(MOCK),
            {"leader", "follower", "camera", "digit_left", "digit_right", "audio"},
        ),
        (_with_every_sensor, {s["type"] for s in SENSOR_SETTINGS}),
        (_with_an_estimator, {"leader", "follower", "effort"}),
        (
            lambda tmp_path: load_config(HAND_HELD),
            {"left_sense", "right_sense", "left_wrist"},
        ),
    ],
    ids=["mock", "sensors", "estimator", "hand-held"],
)
def test_built_in_sources_pass_with_and_without_a_sample(tmp_path, load, sources):
    cfg = load(tmp_path)
    assert sources <= set(cfg.sources)
    messages = {}
    for name, source in {**cfg.inputs, **cfg.sensors}.items():
        reader = source.open(True, cfg.dataset_fps)
        sample = reader.read()
        reader.close()
        assert sample is not None
        t = sample.capture_ns
        payload = source.encode(sample)
        messages[name] = Envelope(source.kind, name, "boot", 0, t, t, payload)
    for name, follower in cfg.followers.items():
        payload = {"positions": [2048] * len(follower.joint_names)}
        messages[name] = Envelope("follower_state", name, "boot", 0, 0, 0, payload)
    for name, estimator in cfg.estimators.items():
        estimate = Estimate([1.0] * len(estimator.joint_names), True, True)
        payload = estimator.encode(estimate, 0)
        messages[name] = Envelope(estimator.kind, name, "boot", 0, 0, 0, payload)
    assert set(messages) == set(cfg.sources)
    for spooled in (True, False):
        check_first_row(cfg, {}, spooled=spooled)
        check_first_row(cfg, messages, spooled=spooled)
