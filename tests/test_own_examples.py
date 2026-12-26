"""The two examples of a class of one's own (`examples/own_sensor`, `examples/own_controller`):
they load, do what they say and record with mock devices, the pages show their code, and the
errors met on the way there name what to change."""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

import numpy as np
import pytest
import yaml

from roboloom.config import RobotConfig, load_config
from roboloom.controllers.base import FollowerView
from roboloom.controllers.joint import JointController
from roboloom.core.protocol import Envelope
from roboloom.core.source import Sample
from roboloom.errors import ConfigError
from roboloom.project import init_project

REPO = Path(__file__).resolve().parents[1]
EXAMPLES = REPO / "examples"
MODULES = ("my_force", "my_filter", "my_devices", "my_arm")
MS = 1_000_000


@pytest.fixture(autouse=True)
def _imported_afresh(monkeypatch):
    """Every test imports these modules from the project it loads."""
    monkeypatch.setattr(sys, "path", list(sys.path))
    for name in MODULES:
        sys.modules.pop(name, None)
    yield
    for name in MODULES:
        sys.modules.pop(name, None)


def _project(tmp_path: Path, example: str) -> Path:
    """A project made from the example, as `roboloom init --template` makes it."""
    init_project("lab", tmp_path / ".roboloom", template=str(EXAMPLES / example))
    return tmp_path / ".roboloom" / "lab"


def _load(example: str) -> RobotConfig:
    return load_config(EXAMPLES / example / "config.yaml", mock=True)


# -- the sensor ------------------------------------------------------------------------


def test_the_sensor_gives_what_it_declares():
    cfg = _load("own_sensor")
    sensor = cfg.sensors["force"]
    assert type(sensor).__name__ == "ForceSensor" and not cfg.followers
    assert sensor.device_ids() == ("mock://force",)  # the template's mock.yaml
    (key, feature), *more = sensor.features(cfg.dataset_fps).items()
    assert not more and key == "observation.force" and feature["shape"] == (1,)
    payload = sensor.encode(Sample(np.array([2.5]), 1))
    msg = Envelope(sensor.kind, "force", "b", 0, 1, 1, payload)
    for given, expected in ((msg, 2.5), (None, 0.0)):
        value = sensor.frame(given, cfg.dataset_fps)[key]
        assert value.dtype == feature["dtype"] and value.shape == feature["shape"]
        assert value[0] == expected
    with pytest.raises(NotImplementedError, match="connect to mock://force here"):
        sensor.open(False, cfg.dataset_fps)


# -- the controller --------------------------------------------------------------------


def _follow(
    controller: JointController, leader: list[float], gap: tuple[int, int] = (0, 0)
) -> list[float | None]:
    """The shoulder targets commanded while the leader reads these shoulder angles, one
    every 20 ms, by a follower that reaches each target at once. `gap` (index, ms): from
    this reading on, the samples come this much later."""
    controller.reset()
    held, sent, start = [0.0, 0.0], [], controller.last_seq + 1
    for k, angle in enumerate(leader, start):
        now = 1000 * MS + k * 20 * MS  # before the present, also just after a boot
        if k - start >= gap[0]:
            now += gap[1] * MS
        intent = Envelope(
            "joint_intent", "leader", "b", k, now, now, {"positions": [angle, 0.0]}
        )
        view = FollowerView(held, held, None, "ACTIVE", now)
        command = controller.update(intent, {"arm": view}, now).get("arm")
        held = held if command is None else command.payload["positions"]
        sent.append(None if command is None else held[0])
    return sent


def _filtered_and_plain() -> tuple[JointController, JointController]:
    """The example's controller, and a `joint` controller with the same settings."""
    filtered = _load("own_controller").controllers["teleop"]
    assert isinstance(filtered, JointController) and filtered.source is not None
    plain = JointController(
        "plain",
        {k: v for k, v in filtered.cfg.items() if k != "filter_s"},
        filtered.source,
        filtered.followers,
    )
    return filtered, plain


def test_the_controller_filters_and_keeps_what_the_joint_controller_checks():
    filtered, plain = _filtered_and_plain()
    # it starts on the leader itself, then a step of the leader arrives smoothed
    step = [0.0] * 5 + [0.03] * 60
    raw, smooth = _follow(plain, step), _follow(filtered, step)
    assert raw[4] == smooth[4] == 0 and raw[5] == pytest.approx(0.03)
    assert smooth[5] == pytest.approx(
        0.03 * 0.02 / (0.1 + 0.02)
    )  # dt / (filter_s + dt)
    rise = np.diff(np.array(smooth[4:], dtype=float))
    assert np.all(rise > 0) and smooth[-1] == pytest.approx(0.03, abs=1e-4)
    # max_speed still bounds every step, and is reached: 1.5 rad/s, 0.03 rad in 20 ms
    steps = np.diff(np.array(_follow(filtered, [0.0] * 5 + [1.0] * 100), dtype=float))
    assert steps.max() == pytest.approx(0.03)
    # a leader away from the follower commands nothing, however long it stays there
    assert _follow(filtered, [0.5] * 50) == [None] * 50
    assert filtered.status()["state"] == "aligning"
    # the filter keeps no memory of where the leader was then
    back = _follow(filtered, [0.5] * 5 + [0.2] * 2)[5:]
    assert back == pytest.approx([0, 0.03], abs=1e-5)


@pytest.mark.parametrize(("filter_s", "leader"), [(0.1, 0.4), (1.0, 1.5)])
def test_the_controller_aligns_again_when_the_input_was_away(filter_s, leader):
    """Longer than `input_timeout_ms` (150) without a sample: the leader itself, not its
    filtered value, must be within `alignment_tolerance` (0.3) of the follower."""
    filtered, plain = _filtered_and_plain()
    filtered.filter_s = filter_s
    moved = [0.0] * 20 + [leader] * 50
    for controller in (plain, filtered):
        sent = _follow(controller, moved, gap=(20, 200))
        assert sent == [0.0] * 20 + [None] * 50, controller.name
        assert controller.status()["state"] == "aligning"
        # back within the tolerance it starts again; a shorter gap interrupts nothing
        near = _follow(controller, [0.0] * 20 + [0.2] * 5, gap=(20, 200))
        assert near[20] == pytest.approx(0, abs=1e-5) and near[21] > 0
        assert None not in _follow(controller, moved, gap=(20, 100))


# -- both, in a dataflow ---------------------------------------------------------------


def _record(project: Path, seconds: float) -> dict[str, np.ndarray]:
    """The columns of one episode recorded with mock devices."""
    import pandas as pd

    from roboloom.recording.check import check_dataset
    from roboloom.runtime.session import Session

    with Session.launch(
        project / "config.yaml", mock=True, log_dir=project / "logs"
    ) as s:
        s.wait_ready(60)
        s.record("try it", seconds)
        (result,) = s.wait_saves()
        root = Path(s.cfg.output)
    assert result.saved, result
    assert not check_dataset(root).problems
    (file,) = (root / "data").rglob("*.parquet")
    table = pd.read_parquet(file)
    return {  # a column of single numbers is flat, one of vectors holds arrays
        key: np.stack(list(values)) if values.dtype == object else values[:, None]
        for key, values in ((key, table[key].to_numpy()) for key in table)
        if key.startswith(("observation.", "action"))
    }


@pytest.mark.e2e
def test_the_sensor_is_recorded(tmp_path):
    columns = _record(_project(tmp_path, "own_sensor"), 2.0)
    force = columns["observation.force"]
    assert force.dtype == np.float32 and force.shape == (len(force), 1)
    assert columns["observation.meta.force.valid"].mean() > 0.9
    assert np.ptp(force) > 0.2 and 0.9 < force.min() and force.max() < 3.1


@pytest.mark.e2e
def test_the_controller_drives_the_follower(tmp_path):
    columns = _record(_project(tmp_path, "own_controller"), 5.0)  # the leader's 4 s
    assert columns["action.valid"].mean() > 0.9
    leader, action, state = (
        columns[key][8:, 0]  # after the follower has caught up
        for key in ("observation.leader", "action", "observation.state")
    )
    for moved in (action, state):
        assert np.ptp(moved) > 0.3 and np.corrcoef(leader, moved)[0, 1] > 0.9
    assert np.abs(action - leader).max() < 0.15


# -- the arm, also the one of `examples/own_robot` -------------------------------------


@pytest.mark.parametrize("example", ["own_robot", "own_controller"])
def test_the_arm_does_not_claim_to_hold_before_it_is_measured(tmp_path, example):
    assert _load(example).followers["arm"].traits().unattended == "unknown"
    # so what `roboloom check-hold` measures can be written in its YAML
    project = _project(tmp_path, example)
    with (project / "nodes" / "follower.yaml").open("a") as node:
        node.write("unattended: torque_off\n")
    arm = load_config(project / "config.yaml", mock=True).followers["arm"]
    assert arm.traits().unattended == "torque_off"


# -- the pages show this code ----------------------------------------------------------


class _Bare(ast.NodeTransformer):
    """Code without its docstrings and annotations: what it does."""

    def visit_arg(self, node: ast.arg) -> ast.arg:
        node.annotation = None
        return node

    def _body(self, node):
        self.generic_visit(node)
        if ast.get_docstring(node) is not None:
            node.body = node.body[1:] or [ast.Pass()]
        return node

    visit_ClassDef = _body

    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.FunctionDef:
        node.returns = None
        return self._body(node)


def _classes(code: str) -> dict[str, str]:
    return {
        node.name: ast.dump(_Bare().visit(node))
        for node in ast.parse(code).body
        if isinstance(node, ast.ClassDef)
    }


@pytest.mark.parametrize(
    "page",
    [
        "docs/ja/contribution/own-classes.md",
        "docs/en/contribution/own-classes.md",
        "src/roboloom/agent_skills/roboloom/references/extending.md",
    ],
)
def test_the_pages_show_the_code_of_the_examples(page):
    text = (REPO / page).read_text()
    shown = re.findall(
        r"```python\n# (examples/\S+\.py)[^\n]*\n(.*?)```", text, re.DOTALL
    )
    assert {Path(file).name for file, _ in shown} == {"my_force.py", "my_filter.py"}
    for file, code in shown:
        assert _classes(code) == _classes((REPO / file).read_text()), file
    nodes = re.findall(r"```yaml\n# (nodes/\w+\.yaml)[^\n]*\n(.*?)```", text, re.DOTALL)
    assert nodes
    for file, code in nodes:
        written = [
            yaml.safe_load(p.read_text()) for p in EXAMPLES.glob(f"own_*/{file}")
        ]
        assert yaml.safe_load(code) in written, file


# -- the errors on the way there -------------------------------------------------------


@pytest.mark.parametrize(
    ("file", "old", "new", "message"),
    [
        (
            "my_force.py",
            'keys = (*Source.keys, "port")',
            'keys = ("port",)',
            (
                r"^sensors\.force: unknown keys type, fps; it reads port\. `keys` of "
                r"ForceSensor \(in {project}/my_force\.py\) lists .*, `type` too: "
                r"keys = \(\*Source\.keys, \.\.\.\)$"
            ),
        ),
        (
            "my_force.py",
            'kind = "force"',
            'sort = "force"',
            (
                r"^sensors\.force: ForceSensor does not set `kind`, .*: add it to the "
                r"class, in {project}/my_force\.py$"
            ),
        ),
        (
            "nodes/recorder.yaml",
            "  force: 200",
            "  # force: 200",
            (
                r"^max_age_ms\.force: expected positive finite number \(ms\)\. .* under "
                r"`max_age_ms` in {project}/nodes/recorder\.yaml, e\.g\. `force: 200`$"
            ),
        ),
    ],
    ids=["keys", "kind", "max_age_ms"],
)
def test_an_error_names_the_file_and_what_to_write_there(
    tmp_path, file, old, new, message
):
    project = _project(tmp_path, "own_sensor")
    path = project / file
    text = path.read_text()
    assert text.count(old) == 1
    path.write_text(text.replace(old, new))
    with pytest.raises(ConfigError) as refused:
        load_config(project / "config.yaml", mock=True)
    expected = message.replace("{project}", re.escape(str(project)))
    assert re.search(expected, str(refused.value)), refused.value
