"""A loaded `RobotConfig` that was changed is refused at launch (its nodes load the files
again, so they ran with the old values in silence); an untouched one never is."""

from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import numpy as np
import pytest
from conftest import dual_mock, mock_project
from test_tools import gravity_tree

from roboloom.config import (
    ROLES,
    RobotConfig,
    declared_options,
    load_config,
    parse_config,
    select_options,
)
from roboloom.control.homing import available_homes
from roboloom.controllers.joint import JointController
from roboloom.errors import ConfigError
from roboloom.loaded import changed_settings
from roboloom.project import init_project
from roboloom.recording.manifest import snapshot
from roboloom.recording.schema import features
from roboloom.recording.video import check_video_encoding
from roboloom.runtime import session as session_runtime
from roboloom.runtime.flow import build_flow
from roboloom.runtime.node import config_from_env
from roboloom.runtime.session import Session, config_env, steps_timeout
from roboloom.ui.launcher import policy_summary


class Launching(Exception):
    """The launch went past its checks of the configuration."""


@pytest.fixture
def launch(monkeypatch) -> Callable[[RobotConfig], None]:
    """`Session.launch` up to the point where it would start something."""
    monkeypatch.setattr(session_runtime, "_dora", Mock(side_effect=Launching))
    monkeypatch.setattr(
        session_runtime.subprocess, "Popen", Mock(side_effect=Launching)
    )
    return lambda cfg: Session.launch(cfg, screen=False, operator=None)


@pytest.fixture
def config(tmp_path) -> Path:
    return mock_project(tmp_path / ".roboloom") / "config.yaml"


# -- a changed configuration ---------------------------------------------------------


def _controller(cfg: RobotConfig) -> Any:
    return cfg.controllers["controller"]


def _policy(cfg: RobotConfig) -> Any:
    return cfg.controllers["policy"]


def _teleop(cfg: RobotConfig) -> Any:
    return _policy(cfg).teleop["controller"]


def _set(owner: Callable[[RobotConfig], object], name: str, value: object):
    return lambda cfg: setattr(owner(cfg), name, value)


CHANGES = {
    # what the issue names
    "output": ((), lambda cfg: setattr(cfg, "output", Path("data/trial"))),
    "repo_id": ((), lambda cfg: setattr(cfg, "repo_id", "local/trial")),
    "dataset_fps": ((), lambda cfg: setattr(cfg, "dataset_fps", 10)),
    "controllers.controller.max_speed": ((), _set(_controller, "max_speed", 100)),
    # the other settings
    "recorder.grace_ms": ((), lambda cfg: cfg.recorder.update(grace_ms=1)),
    "recorder.video_codec": ((), lambda cfg: cfg.recorder.update(video_codec="av1")),
    "quality.missing_rate": ((), lambda cfg: cfg.quality.update(missing_rate=0.9)),
    "max_age_ms.camera": ((), lambda cfg: cfg.max_age_ms.update(camera=1)),
    "viewer": ((), lambda cfg: setattr(cfg, "viewer", {"rate_hz": 5})),
    "mode": ((), lambda cfg: setattr(cfg, "mode", "hardware")),
    "options": ((), lambda cfg: setattr(cfg, "options", ("digit",))),
    "path": ((), lambda cfg: setattr(cfg, "path", "elsewhere/config.yaml")),
    "experiment": ((), lambda cfg: setattr(cfg, "experiment", {"name": "x"})),
    # nodes: their attributes, their YAML, values inside a list, the nodes themselves
    "controllers.controller.input_timeout_ms": (
        (),
        lambda cfg: _controller(cfg).cfg.update(input_timeout_ms=1),
    ),
    "followers.follower.control_hz": (
        (),
        lambda cfg: setattr(cfg.followers["follower"], "control_hz", 5),
    ),
    "followers.follower.limits": (
        (),
        lambda cfg: cfg.followers["follower"].cfg["limits"][0].update(max=4000),
    ),
    "sensors.camera": ((), lambda cfg: cfg.sensors.pop("camera")),
    "controllers.other": (
        (),
        lambda cfg: cfg.controllers.update(other=_controller(cfg)),
    ),
    "controllers.controller": (  # another class
        (),
        _set(_controller, "__class__", type("Mine", (JointController,), {})),
    ),
    "controllers.policy.rate_hz": (("policy",), _set(_policy, "rate_hz", 3)),
    "controllers.policy.kwargs.checkpoint": (
        ("policy",),
        lambda cfg: _policy(cfg).cfg.setdefault("kwargs", {}).update(checkpoint="x"),
    ),
    "controllers.policy.max_speed.follower": (
        ("policy",),
        lambda cfg: _policy(cfg).max_speed.update(follower=1.0),
    ),
    # a controller inside the policy
    "controllers.policy.teleop.controller.max_speed": (
        ("policy_teleop",),
        lambda cfg: _teleop(cfg).cfg.update(max_speed=1),
    ),
    "controllers.policy.controller.max_speed": (
        ("policy_teleop",),
        _set(_teleop, "max_speed", 1),
    ),
}


@pytest.mark.parametrize("name", CHANGES)
def test_a_changed_configuration_is_refused_by_name(config, launch, name):
    options, change = CHANGES[name]
    enabled = select_options(declared_options(config), options)
    cfg = load_config(config, options=enabled)
    with pytest.raises(Launching):
        launch(cfg)
    change(cfg)
    assert changed_settings(cfg) == [name]
    with pytest.raises(ConfigError, match=f"changed after it was loaded: {name}") as no:
        launch(cfg)
    assert f"\n  {name}: " in str(no.value)  # what to do instead


def test_a_copy_with_other_values_is_refused(config, launch):
    cfg = load_config(config)
    for copied in (
        replace(cfg, output="data/trial", dataset_fps=5),
        copy.copy(cfg),
        copy.deepcopy(cfg),
    ):
        copied.output, copied.dataset_fps = "data/trial", 5
        assert changed_settings(copied) == ["output", "dataset_fps"]
        with pytest.raises(ConfigError, match="output, dataset_fps"):
            launch(copied)
    assert changed_settings(cfg) == []
    assert changed_settings(replace(cfg)) == []


def test_the_refusal_names_a_way_that_reaches_the_nodes(config, launch, tmp_path):
    cfg = load_config(config)
    cfg.output = str(tmp_path / "trial")
    cfg.repo_id = "local/trial"
    _controller(cfg).cfg["max_speed"] = 100
    cfg.followers["follower"].cfg["control_hz"] = 50
    cfg.dataset_fps = 10
    cfg.recorder["grace_ms"] = 100
    cfg.quality["max_missing_rate"] = 0.2
    cfg.max_age_ms["camera"] = 900
    cfg.sensors.pop("camera")
    cfg.mode = "hardware"
    with pytest.raises(ConfigError) as refused:
        launch(cfg)
    message = str(refused.value)
    # not all is lost: the nodes would get the mode and the sensors
    assert "most of what is set on the loaded one does not reach them" in message
    for line in (
        "mode: mock=...",
        "repo_id: experiment={'dataset': {'repo_id': ...}}",
        "output: experiment={'dataset': {'root': ...}}",
        (
            "dataset_fps: "
            "experiment={'dataset': {'root': ..., 'repo_id': ..., 'fps': ...}}"
        ),
        "recorder.grace_ms: experiment={'nodes': {'recorder': {'grace_ms': ...}}}",
        (
            "quality.max_missing_rate: experiment="
            "{'nodes': {'recorder': {'quality': {'max_missing_rate': ...}}}}"
        ),
        "max_age_ms.camera: write it in the recorder's node file",
        "sensors.camera: sensors=[...]",
        (
            "controllers.controller.max_speed: "
            "experiment={'nodes': {'controllers.controller': {'max_speed': ...}}}"
        ),
        "followers.follower.control_hz: write it in the node's file",
    ):
        assert f"\n  {line}\n" in f"{message}\n"
    again = load_config(
        config,
        mock=True,
        sensors=[],
        experiment={
            "dataset": {
                "root": str(tmp_path / "trial"),
                "repo_id": "local/trial",
                "fps": 10,
            },
            "nodes": {
                "controllers.controller": {"max_speed": 100},
                "recorder": {"grace_ms": 100, "quality": {"max_missing_rate": 0.2}},
            },
        },
    )
    with pytest.raises(Launching):
        launch(again)
    for loaded in (again, config_from_env(again.path, config_env(again))):  # a node's
        assert loaded.output == str(tmp_path / "trial")
        assert loaded.repo_id == "local/trial" and not loaded.sensors
        assert _controller(loaded).cfg["max_speed"] == 100
        assert loaded.dataset_fps == 10 and loaded.recorder["grace_ms"] == 100
        assert loaded.quality["max_missing_rate"] == 0.2


# -- an untouched configuration ------------------------------------------------------


def _use(cfg: RobotConfig) -> None:
    """Everything the launching process does with a configuration before it starts."""
    features(cfg)
    build_flow(cfg)
    check_video_encoding(cfg)
    config_env(cfg)
    policy_summary(cfg)
    available_homes(cfg)
    snapshot(cfg)
    if any(hasattr(c, "rate_hz") for c in cfg.controllers.values()):
        steps_timeout(cfg, 10)
    for owner in (*cfg.inputs.values(), *cfg.followers.values()):
        expected = getattr(owner, "expected_eeprom", None)
        if expected is not None:  # `cli._commission`, on hardware
            expected()


RAKUDA2 = (
    *("", "digit", "policy", "policy_teleop", "viewer", "pika"),
    *("digit policy", "digit policy_teleop viewer"),
)


@pytest.mark.usefixtures("rerun_present")
@pytest.mark.parametrize("experiment", [False, True], ids=["robot", "experiment"])
@pytest.mark.parametrize("mock", [True, False], ids=["mock", "hardware"])
@pytest.mark.parametrize("options", RAKUDA2, ids=lambda o: o or "defaults")
def test_an_untouched_rakuda2_never_differs(config, launch, options, mock, experiment):
    if options == "pika" and not mock:
        pytest.skip("pika runs in mock only")
    enabled = select_options(declared_options(config), options.split())
    controller = "policy" if "policy" in options else "controller"
    given = {
        "dataset": {"root": "data/x", "repo_id": "local/x"},
        "nodes": {f"controllers.{controller}": {"command_deadline_ms": 150}},
    }
    cfg = load_config(
        config, options=enabled, mock=mock, experiment=given if experiment else None
    )
    assert cfg.mock is mock and (cfg.experiment is not None) is experiment
    assert changed_settings(cfg) == []
    for _ in range(2):  # a second launch of the same object
        with pytest.raises(Launching):
            launch(cfg)
        _use(cfg)
        assert changed_settings(cfg) == []
    child = config_from_env(cfg.path, config_env(cfg))
    assert changed_settings(child) == []


@pytest.mark.parametrize("mode", ["mock", "hardware"])
def test_an_untouched_gravity_leader_never_differs(tmp_path, mode):
    tree = gravity_tree(tmp_path)
    tree["settings"]["mode"] = mode
    cfg = parse_config(tree)
    assert changed_settings(cfg) == []
    build_flow(cfg)
    config_env(cfg)
    cfg.inputs["leader"].expected_eeprom()
    assert changed_settings(cfg) == []


@pytest.mark.parametrize(
    "name", ["mock", "bilateral", "dual", "own robot", "piper-pika", "piper-mock"]
)
def test_other_untouched_robots_never_differ(tmp_path, name):
    path, options = Path("examples/mock/config.yaml"), None
    if name == "bilateral":
        options = ["bilateral"]
    elif name == "dual":
        path = dual_mock(tmp_path)
    elif name == "own robot":
        path = Path("examples/own_robot/config.yaml")
    elif name == "piper-pika":
        init_project("piper-pika", tmp_path)
        path = tmp_path / "piper-pika" / "config.yaml"
    elif name == "piper-mock":
        path = Path(".roboloom/piper-mock/config.yaml")
    cfg = load_config(path, options=options, mock=True)
    assert changed_settings(cfg) == []
    _use(cfg)
    assert changed_settings(cfg) == []


def test_equal_values_and_running_state_are_no_change(config, launch):
    given = {"nodes": {"controllers.policy": {"kwargs": {"x": float("nan"), "y": [1]}}}}
    cfg = load_config(config, options=["policy"], experiment=given)
    cfg.output, cfg.options = Path(cfg.output), list(cfg.options)
    cfg.dataset_fps = np.float64(cfg.dataset_fps)
    _policy(cfg).cfg["kwargs"].update(x=float("nan"), y=(1,))
    assert changed_settings(cfg) == []
    cfg = load_config(config)  # stepped in this process, then launched
    _controller(cfg).reset()
    _controller(cfg).last_seq = 7
    assert _controller(cfg).state == "follower_fault"
    with pytest.raises(Launching):
        launch(cfg)


def test_an_object_set_or_removed_is_a_change(config):
    from roboloom.drivers.mock import MockMotion

    leader = {"mock_motion": {"amplitude": 60, "period_s": 8}}
    moving = {"nodes": {"inputs.leader": leader}}
    for experiment, value in ((None, MockMotion(60, 8, (0, 1))), (moving, None)):
        cfg = load_config(config, mock=True, options=[], experiment=experiment)
        assert changed_settings(cfg) == []
        cfg.inputs["leader"].mock_motion = value  # type: ignore[attr-defined]
        assert changed_settings(cfg) == ["inputs.leader.mock_motion"]


def test_a_policy_loaded_in_this_process_is_no_change(config, launch):
    """The policy's `options()` replace the controller's `hold`."""
    (config.parent / "holding.py").write_text(
        "from policies import Creep\n"
        "class Holding(Creep):\n"
        "    def options(self):\n"
        "        return {'hold': ['follower.torso_yaw'], 'action_horizon': 4}\n"
    )
    enabled = select_options(declared_options(config), ["policy_teleop"])
    cfg = load_config(config, options=enabled)
    policy = _policy(cfg)
    policy.load("holding:Holding", {})
    policy.start("task", 0)
    policy.shutdown()
    assert policy.hold == ("follower.torso_yaw",) and policy.cfg.get("hold") is None
    assert changed_settings(cfg) == []
    with pytest.raises(Launching):
        launch(cfg)
    policy.cfg["hold"] = ["follower.torso_yaw"]
    assert changed_settings(cfg) == ["controllers.policy.hold"]


def test_a_node_class_of_your_own_never_differs(config, launch):
    """Whatever such a class keeps on itself or puts under the name of a key; what is
    set on it is not noticed either, only its YAML is compared."""
    robot = config.parent
    (robot / "own.py").write_text(
        "from functools import cached_property\n"
        "from roboloom.sensors.vision.realsense import RealSenseRGB\n"
        "class Own(RealSenseRGB):\n"
        "    keys = (*RealSenseRGB.keys, 'model', 'crop', 'gain')\n"
        "    nested = True\n"
        "    def __init__(self, name, cfg):\n"
        "        super().__init__(name, cfg)\n"
        "        self.model, self.gain, self.calls = None, None, 0\n"
        "    @cached_property\n"
        "    def crop(self):\n"
        "        return [2 * x for x in self.cfg['crop']]\n"
        "    def rate_hz(self, fps):\n"
        "        self.model, self.calls = object(), self.calls + 1\n"
        "        self.gain = self.crop[0] / 2\n"
        "        return super().rate_hz(fps)\n"
    )
    camera = robot / "nodes" / "camera.yaml"
    text = camera.read_text()
    assert "type: realsense_rgb" in text
    camera.write_text(
        text.replace("type: realsense_rgb", "type: own:Own")
        + "model: m\ncrop: [1, 2]\ngain: 3\n"
    )
    cfg = load_config(config)
    assert type(cfg.sensors["camera"]).__name__ == "Own"
    for _ in range(2):
        with pytest.raises(Launching):
            launch(cfg)
        _use(cfg)
        assert cfg.sensors["camera"].calls and changed_settings(cfg) == []
    cfg.sensors["camera"].cfg["crop"] = [0, 0]
    assert changed_settings(cfg) == ["sensors.camera.crop"]


def test_a_configuration_built_by_hand_is_not_compared(config):
    cfg = load_config(config)
    values = {name: getattr(cfg, name) for name in ROLES}
    built = RobotConfig("rakuda2", "local/x", "x", 15, path=cfg.path, **values)
    built.output = "y"
    assert changed_settings(built) == [] and built == replace(built, _loaded={})


@pytest.mark.e2e
def test_one_loaded_configuration_can_be_launched_twice(config, tmp_path):
    cfg = load_config(config)
    for run in ("first", "second"):
        with Session.launch(
            cfg, log_dir=tmp_path / run, screen=False, operator=None
        ) as s:
            s.wait_ready(30)
            s.record(run, 0.5)
            (saved,) = s.wait_saves()
        assert saved.saved and changed_settings(cfg) == []
