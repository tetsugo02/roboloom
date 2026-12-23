"""Sensors computed from other nodes: their samples, capture times, flow and refusals."""

import inspect
import shutil
import time
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
import yaml

from roboloom.config import load_config
from roboloom.controllers.policy import PolicyController
from roboloom.core.protocol import Envelope
from roboloom.errors import ConfigError
from roboloom.recording import EpisodeRecorder, features
from roboloom.runtime import node as runtime
from roboloom.runtime.flow import build_flow
from roboloom.sensors.derived import DerivedSensor
from roboloom.sensors.vision.base import ImageSensor

MS = 1_000_000


class GripTouch(DerivedSensor):
    """The right gripper's position and how much the two touch images differ."""

    keys = (*DerivedSensor.keys, "joint")

    def compute(self, inputs):
        joint = self.sources["follower"].joint_names.index(self.cfg["joint"])
        left = inputs["digit_left"].payload["image"].astype(np.float32)
        right = inputs["digit_right"].payload["image"].astype(np.float32)
        grip = inputs["follower"].payload["positions"][joint]
        return np.array([grip, np.abs(left - right).mean()], np.float32)

    def encode(self, sample):
        return {"value": sample.value}

    def features(self, dataset_fps):
        return {
            f"observation.{self.name}": {
                "dtype": "float32",
                "shape": (2,),
                "names": ["grip", "touch_difference"],
            }
        }

    def frame(self, msg, dataset_fps):
        value = msg.payload["value"] if msg else np.zeros(2, np.float32)
        return {f"observation.{self.name}": value}


class Sometimes(GripTouch):
    """Has no value while the gripper is open."""

    calls = 0

    def compute(self, inputs):
        self.calls += 1
        value = super().compute(inputs)
        return value if value[0] < 2000 else None


GRIP_TOUCH = {
    "type": "test_derived_sensor:GripTouch",
    "fps": 30,
    "inputs": ["follower", "digit_left", "digit_right"],
    "joint": "r_arm_grip",
}


def project(tmp_path: Path, **sensors: dict) -> Path:
    """The mock example with these sensors added, as files; its config.yaml."""
    target = tmp_path / "derived"
    shutil.copytree("examples/mock", target, ignore=shutil.ignore_patterns("logs"))
    path = target / "config.yaml"
    config = yaml.safe_load(path.read_text())
    config["output"] = str(tmp_path / "dataset")
    recorder = yaml.safe_load((target / "nodes/recorder.yaml").read_text())
    for name, settings in sensors.items():
        config["sensors"][name] = f"nodes/{name}.yaml"
        recorder["max_age_ms"][name] = 300
        (target / f"nodes/{name}.yaml").write_text(yaml.safe_dump(settings))
    (target / "nodes/recorder.yaml").write_text(yaml.safe_dump(recorder))
    path.write_text(yaml.safe_dump(config, sort_keys=False))
    return path


def state(capture_ns: int, position: float = 1500.0) -> Envelope:
    payload = {"positions": [position] * 17}
    return Envelope("follower_state", "follower", "b", 0, capture_ns, 2**62, payload)


def with_policy(path: Path, factory: str) -> None:
    """Let a policy that observes `grip_touch` drive the follower of this project."""
    config = yaml.safe_load(path.read_text())
    config["inputs"] = {}
    config["controllers"] = {"policy": "nodes/policy.yaml"}
    path.write_text(yaml.safe_dump(config, sort_keys=False))
    policy = {
        "type": "policy",
        "followers": ["follower"],
        "factory": factory,
        "observe": ["grip_touch"],
        "rate_hz": 10,
        "max_speed": {"follower": 500},
        "command_deadline_ms": 300,
    }
    (path.parent / "nodes/policy.yaml").write_text(yaml.safe_dump(policy))


def touch(name: str, capture_ns: int, level: int = 0) -> Envelope:
    payload = {"image": np.full((4, 3, 3), level, np.uint8)}
    return Envelope("image", name, "b", 0, capture_ns, 2**62, payload)


def run_source(monkeypatch, cfg, name, events) -> list[tuple[str, Envelope]]:
    """Feed `events` (event id, message or None; or a function returning one) to the
    node of sensor `name`: what it sent."""
    quit = Envelope("session", "session", "b", 0, 0, 0, {"command": "quit"})
    pending = iter([*events, ("session", quit)])

    def event(_):
        item = next(pending)
        return item() if callable(item) else item

    sent: list[tuple[str, Envelope]] = []
    monkeypatch.setattr(runtime, "_event", event)
    monkeypatch.setattr(runtime, "_send", lambda _, port, msg: sent.append((port, msg)))
    runtime._source(None, cfg.sensors[name], cfg, "sensor")
    return sent


def samples(sent: list[tuple[str, Envelope]]) -> list[Envelope]:
    return [msg for port, msg in sent if port == "sample"]


# -- the node -----------------------------------------------------------------------


def test_a_sample_is_as_old_as_its_oldest_input(tmp_path, monkeypatch):
    cfg = load_config(project(tmp_path, grip_touch=GRIP_TOUCH))
    t = time.monotonic_ns()
    sent = run_source(
        monkeypatch,
        cfg,
        "grip_touch",
        [
            ("tick", None),
            ("derive_follower", state(t - 9 * MS)),
            ("derive_digit_left", touch("digit_left", t - 50 * MS, 10)),
            ("tick", None),  # digit_right has not sent anything yet
            ("derive_digit_right", touch("digit_right", t - 20 * MS, 4)),
            ("tick", None),
            ("tick", None),  # nothing new: no second sample of the same inputs
            ("derive_follower", state(t - 2 * MS, 1700.0)),
            ("derive_digit_right", touch("digit_right", t - 10 * MS, 12)),
            ("derive_digit_right", touch("digit_right", t - 5 * MS, 13)),
            ("tick", None),  # digit_left stopped: the value stays as old as its frame
            ("derive_digit_left", touch("digit_left", t - 1 * MS, 13)),
            ("tick", None),
        ],
    )
    first, second, third = samples(sent)
    assert [m.kind for m in (first, second, third)] == ["derived"] * 3
    assert first.payload["value"].tolist() == [1500, 6]
    assert first.t_capture_ns == t - 50 * MS
    assert second.payload["value"].tolist() == [1700, 3]
    assert second.t_capture_ns == t - 50 * MS
    assert third.payload["value"].tolist() == [1700, 0]
    assert third.t_capture_ns == t - 5 * MS


def test_no_value_sends_no_sample_and_is_not_computed_again(tmp_path, monkeypatch):
    settings = {**GRIP_TOUCH, "type": "test_derived_sensor:Sometimes"}
    cfg = load_config(project(tmp_path, grip_touch=settings))
    t = time.monotonic_ns()
    sent = run_source(
        monkeypatch,
        cfg,
        "grip_touch",
        [
            ("derive_digit_left", touch("digit_left", t)),
            ("derive_digit_right", touch("digit_right", t)),
            ("derive_follower", state(t, 2500.0)),
            ("tick", None),
            ("tick", None),
            ("derive_follower", state(t, 1900.0)),
            ("tick", None),
        ],
    )
    (sample,) = samples(sent)
    assert sample.payload["value"][0] == 1900
    sensor = cfg.sensors["grip_touch"]
    assert isinstance(sensor, Sometimes) and sensor.calls == 2


def test_the_status_names_a_missing_input_and_shows_the_age_of_the_oldest(
    tmp_path, monkeypatch
):
    cfg = load_config(project(tmp_path, grip_touch=GRIP_TOUCH))
    clock = [time.monotonic_ns()]
    monkeypatch.setattr(time, "monotonic_ns", lambda: clock[0])
    t = clock[0]

    def later():
        clock[0] += 300 * MS
        return ("tick", None)

    sent = run_source(
        monkeypatch,
        cfg,
        "grip_touch",
        [
            ("derive_follower", state(t)),
            ("tick", None),
            ("derive_digit_left", touch("digit_left", t - 400 * MS)),
            ("derive_digit_right", touch("digit_right", t)),
            later,  # sent just now, but the left image is 700 ms old
        ],
    )
    first, last = (m.payload for port, m in sent if port == "status")
    assert first["fields"]["waiting_for"] == "digit_left, digit_right"
    assert first["fields"]["age_ms"] is None and first["level"] == "warn"
    assert "waiting_for" not in last["fields"]
    assert last["fields"]["age_ms"] == 700 and last["level"] == "warn"


def test_a_value_from_an_old_input_is_recorded_as_missing(tmp_path, monkeypatch):
    """The input itself may be older (its own max_age_ms) than what is computed from it."""
    cfg = load_config(project(tmp_path, grip_touch=GRIP_TOUCH))
    cfg.max_age_ms.update(digit_left=2000, grip_touch=300)
    t = time.monotonic_ns()
    left = touch("digit_left", t - 500 * MS, 9)
    inputs = [
        ("derive_digit_right", touch("digit_right", t - 10 * MS)),
        ("derive_follower", state(t - 10 * MS)),
    ]
    fresh = touch("digit_left", t - 10 * MS, 5)
    (good,) = samples(
        run_source(
            monkeypatch,
            cfg,
            "grip_touch",
            [("derive_digit_left", fresh), *inputs, ("tick", None)],
        )
    )
    (old,) = samples(
        run_source(
            monkeypatch,
            cfg,
            "grip_touch",
            [("derive_digit_left", left), *inputs, ("tick", None)],
        )
    )
    for sample, valid, difference in ((good, 1, 5), (old, 0, 0)):
        start = sample.t_ready_ns + MS
        recorder = EpisodeRecorder(cfg)
        recorder.start("touch", start, write=False)
        for name, msg in (("digit_left", left), ("grip_touch", sample)):
            ready = min(msg.t_ready_ns, start)
            recorder.ingest(name, replace(msg, t_ready_ns=ready, t_receive_ns=start))
        recorder.stop(start + 100 * MS)
        row = recorder.frames()[0]
        assert row["observation.meta.digit_left.valid"][0] == 1
        assert row["observation.meta.grip_touch.valid"][0] == valid
        assert row["observation.grip_touch"][1] == difference


def test_a_value_from_an_old_input_stops_a_policy_that_observes_it(
    tmp_path, monkeypatch
):
    class Still:
        def reset(self):
            pass

        def infer(self, observation):
            assert observation["observation.grip_touch"].shape == (2,)
            return observation["observation.state"]

    path = project(tmp_path, grip_touch=GRIP_TOUCH)
    with_policy(path, "unused:load")
    cfg = load_config(path)
    controller = cfg.controllers["policy"]
    assert isinstance(controller, PolicyController)
    controller.policy = Still()
    controller.start("touch")
    t = time.monotonic_ns()
    others = [
        ("derive_digit_right", touch("digit_right", t)),
        ("derive_follower", state(t)),
        ("tick", None),
    ]
    controller.observe("follower", state(t))
    for age_ms, state_now in ((400, "stale_observation"), (100, "running")):
        left = touch("digit_left", t - age_ms * MS)  # both values are computed now
        events = [("derive_digit_left", left), *others]
        (sample,) = samples(run_source(monkeypatch, cfg, "grip_touch", events))
        controller.observe("grip_touch", sample)
        assert bool(controller.tick(t)) == (state_now == "running")
        assert controller.status()["state"] == state_now


def test_an_error_in_compute_ends_the_node(tmp_path, monkeypatch):
    cfg = load_config(project(tmp_path, grip_touch=GRIP_TOUCH))
    grey = replace(touch("digit_left", 1), payload={"image": np.zeros((4, 3))})
    with pytest.raises(ValueError, match="broadcast"):
        run_source(
            monkeypatch,
            cfg,
            "grip_touch",
            [
                ("derive_follower", state(1)),
                ("derive_digit_left", grey),
                ("derive_digit_right", touch("digit_right", 1)),
                ("tick", None),
            ],
        )


# -- the configuration ----------------------------------------------------------------


def test_the_flow_wires_the_newest_sample_of_each_input(tmp_path):
    plain = build_flow(load_config("examples/mock/config.yaml"))
    path = project(tmp_path, grip_touch=GRIP_TOUCH)
    cfg = load_config(path)
    nodes = {n["id"]: n for n in build_flow(cfg)["nodes"]}

    def newest(output: str) -> dict:
        return {"source": output, "queue_size": 1, "queue_policy": "drop_oldest"}

    assert nodes["grip_touch"]["inputs"] == {
        "session": "session/control",
        "derive_follower": newest("follower/state"),
        "derive_digit_left": newest("digit_left/sample"),
        "derive_digit_right": newest("digit_right/sample"),
        "tick": "dora/timer/hz/30",
    }
    assert nodes["recorder"]["inputs"]["grip_touch"]["source"] == "grip_touch/sample"
    # every other node but the recorder and the session is wired as without it
    for node in plain["nodes"]:
        if node["id"] not in ("recorder", "session"):
            assert nodes[node["id"]]["inputs"] == node["inputs"], node["id"]
    for name in ("camera", "digit_left", "digit_right", "audio"):
        assert set(nodes[name]["inputs"]) == {"session", "tick"}
    key = "observation.grip_touch"
    assert features(cfg)[key]["names"] == ["grip", "touch_difference"]
    assert cfg.sensors["grip_touch"].device_ids() == ()


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"inputs": ["follower", "digt_left"]}, r"grip_touch\.inputs: digt_left .*"),
        ({"inputs": ["grip_touch"]}, r"\.inputs: grip_touch .* computed from itself"),
        ({"inputs": ["other"]}, r"\.inputs: other is computed from other nodes"),
        ({"inputs": ["controller"]}, r"\.inputs: controller .*input, follower or sen"),
        ({"inputs": []}, r"grip_touch\.inputs: expected a list"),
        ({"inputs": "follower"}, r"grip_touch\.inputs: expected a list"),
        ({"inputs": ["follower", "follower"]}, r"grip_touch\.inputs: expected a list"),
        ({"inputs": None}, r"grip_touch\.inputs: expected a list"),
        ({"fps": None}, r"grip_touch\.fps: expected positive"),
        ({"jiont": "r_arm_grip"}, r"unknown keys jiont \(did you mean joint\?\)"),
        ({"type": "roboloom.sensors.derived:DerivedSensor"}, r"abstract.*compute"),
    ],
)
def test_what_a_derived_sensor_cannot_read_is_refused(tmp_path, change, message):
    path = project(tmp_path, other=GRIP_TOUCH, grip_touch={**GRIP_TOUCH, **change})
    with pytest.raises(ConfigError, match=message):
        load_config(path)


def test_an_input_left_out_of_the_selection_is_named(tmp_path):
    path = project(tmp_path, grip_touch=GRIP_TOUCH)
    with pytest.raises(ConfigError, match=r"grip_touch\.inputs: digit_right .*sensors"):
        load_config(path, sensors=["camera", "digit_left", "grip_touch"])
    chosen = ["digit_left", "digit_right", "grip_touch"]
    assert list(load_config(path, sensors=chosen).sensors) == chosen
    # without the derived sensor nothing needs the other two
    assert list(load_config(path, sensors=["camera"]).sensors) == ["camera"]


def test_an_operator_input_cannot_read_other_nodes(tmp_path, monkeypatch):
    path = project(tmp_path)
    leader = "roboloom.inputs.rakuda_mini.arm.RakudaMini"
    monkeypatch.setattr(f"{leader}.input_nodes", lambda self: ("camera",))
    with pytest.raises(ConfigError, match=r"inputs\.leader: .*camera.*only a sensor"):
        load_config(path)


def test_an_option_that_adds_one_needs_a_dataset_of_its_own(tmp_path):
    path = project(tmp_path, grip_touch=GRIP_TOUCH)
    config = yaml.safe_load(path.read_text())
    del config["sensors"]["grip_touch"]
    option = {"set": {"sensors.grip_touch": "nodes/grip_touch.yaml"}}
    config["options"]["touch"] = option
    path.write_text(yaml.safe_dump(config))
    with pytest.raises(ConfigError, match=r"options\.touch changes the recorded feat"):
        load_config(path, options=["touch"])
    config["options"]["touch"] = {**option, "dataset": "touch"}
    path.write_text(yaml.safe_dump(config))
    assert "grip_touch" in load_config(path, options=["touch"]).sensors


def test_the_in_process_session_refuses_one_it_cannot_feed(tmp_path):
    from roboloom.api import InProcessSession

    path = project(tmp_path, grip_touch=GRIP_TOUCH)
    with pytest.raises(ConfigError, match=r"grip_touch: .*use roboloom\.Session"):
        InProcessSession.from_yaml(path, mock=True)
    # a reader of the caller's own needs no other node
    own = {"grip_touch": lambda: None}
    with InProcessSession.from_yaml(path, mock=True, sensors=own) as s:
        assert s.sensors["grip_touch"] is own["grip_touch"]


def test_sensors_without_inputs_name_none():
    camera = ImageSensor("camera", {"height": 2, "width": 3, "fps": 30})
    assert camera.input_nodes() == ()


# -- the dataflow -----------------------------------------------------------------------

POLICY = '''

class Still:
    """Holds the arm; refuses an observation without a plausible derived value."""

    def reset(self):
        pass

    def infer(self, observation):
        value = observation["observation.grip_touch"]
        state = observation["observation.state"]
        if value.shape != (2,) or abs(value[0] - state[GRIP]) > 50 or value[1] != 0:
            raise ValueError(f"unexpected derived value {value} at {state[GRIP]}")
        return state


def load():
    return Still()
'''


@pytest.mark.e2e
def test_a_derived_value_is_recorded_and_observed_in_mock(tmp_path):
    from roboloom.runtime.session import Session

    path = project(tmp_path, grip_touch={**GRIP_TOUCH, "type": "own_touch:GripTouch"})
    with_policy(path, "own_touch:load")
    follower = yaml.safe_load((path.parent / "nodes/follower.yaml").read_text())
    grip = [limit["name"] for limit in follower["limits"]].index("r_arm_grip")
    (path.parent / "own_touch.py").write_text(
        "import numpy as np\n\n"
        "from roboloom.sensors.derived import DerivedSensor\n\n"
        f"GRIP = {grip}\n\n\n{inspect.getsource(GripTouch)}{POLICY}"
    )
    with Session.launch(path, mock=True, log_dir=tmp_path / "logs") as s:
        s.wait_ready(30)
        s.record("touch", 1.5)
        (result,) = s.wait_saves()
        status = s.status()
        root = Path(s.cfg.output)
    assert result.saved and result.metrics["action_valid_rate"] > 0.5, result.metrics
    fields = status["grip_touch"]["fields"]
    assert fields["rate_hz"] > 10 and "waiting_for" not in fields, fields
    assert status["policy"]["fields"]["state"] in ("ready", "running"), status["policy"]
    import pyarrow.parquet as pq

    (table,) = (pq.read_table(f) for f in (root / "data").rglob("*.parquet"))
    value = np.asarray(table["observation.grip_touch"].to_pylist())
    held = np.asarray(table["observation.state"].to_pylist())[:, grip]
    valid = np.asarray(table["observation.meta.grip_touch.valid"].to_pylist()).ravel()
    assert valid.mean() > 0.8 and np.abs(value[:, 0] - held)[valid == 1].max() < 50
    # never younger than what it was computed from
    age = np.asarray(table["observation.meta.grip_touch.capture_age_ms"].to_pylist())
    assert (age.ravel()[valid == 1] > 0).all()
