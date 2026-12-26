"""A robot roboloom does not ship: its class is named by reference (`type:
module:Class`) and found by every node process, and its template makes a project."""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path

import pytest
import yaml

from roboloom.config import load_config
from roboloom.core.registry import Registry, load_reference
from roboloom.errors import ConfigError
from roboloom.project import RECORD, init_project, update_project
from roboloom.recording import manifest
from roboloom.robots import FOLLOWERS
from roboloom.robots.base import Follower

EXAMPLE = str(Path(__file__).resolve().parents[1] / "examples" / "own_robot")


def _project(tmp_path: Path) -> Path:
    init_project("lab_arm", tmp_path / ".roboloom", template=EXAMPLE)
    return tmp_path / ".roboloom" / "lab_arm"


def test_a_class_next_to_the_configuration_is_found_by_reference(tmp_path):
    project = _project(tmp_path)
    cfg = load_config(project / "config.yaml", mock=True)
    arm = cfg.followers["arm"]
    assert type(arm).__name__ == "MyArm" and isinstance(arm, Follower)
    assert arm.joint_names == ("shoulder", "elbow") and arm.unit == "rad"
    assert arm.address == "mock://arm"  # the template's mock.yaml
    # the class says which keys it reads, so its YAML is checked like a built-in one
    node = project / "nodes" / "follower.yaml"
    node.write_text(node.read_text() + "adress: 10.0.0.2\n")
    with pytest.raises(
        ConfigError, match=r"unknown keys adress \(did you mean address"
    ):
        load_config(project / "config.yaml", mock=True)


@pytest.mark.parametrize(
    ("reference", "message"),
    [
        ("my_arm:JOINTS", "is not a Follower subclass"),
        ("my_arm:Missing", "has no attribute 'Missing'"),
        ("no_such_module:Arm", "No module named 'no_such_module'"),
        ("not_a_type", "unsupported follower type.*or module:Class"),
    ],
)
def test_a_reference_that_is_not_a_follower_class_is_refused(
    tmp_path, reference, message
):
    project = _project(tmp_path)
    node = project / "nodes" / "follower.yaml"
    node.write_text(node.read_text().replace("my_arm:MyArm", reference))
    with pytest.raises(ConfigError, match=message):
        load_config(project / "config.yaml", mock=True)


def test_a_reference_names_any_object_and_installed_modules_come_first(tmp_path):
    (tmp_path / "json.py").write_text("dumps = 'shadow'\n")  # must not win
    assert load_reference("json:dumps", [str(tmp_path)]) is json.dumps
    assert FOLLOWERS.get("roboloom.robots.base:Follower") is Follower
    plain: Registry = Registry("thing", {})
    assert plain.get("json:JSONDecoder") is json.JSONDecoder  # no base to check
    with pytest.raises(ConfigError, match="expected 'module:attribute'"):
        load_reference("json:")


def _refused(reference: str, search: list[str], what: str = "policy") -> str:
    importlib.invalidate_caches()  # files written within one tick of the clock
    with pytest.raises(ConfigError) as refused:
        load_reference(reference, search, what)
    return str(refused.value)


@pytest.fixture
def robot_dir(tmp_path, monkeypatch):
    """A robot's directory; what is imported from it is forgotten afterwards."""
    monkeypatch.setattr(sys, "path", list(sys.path))
    known = set(sys.modules)
    directory = tmp_path / ".roboloom" / "arm"
    directory.mkdir(parents=True)
    yield directory
    for name in set(sys.modules) - known:
        del sys.modules[name]


def test_a_missing_module_tells_where_it_was_looked_for(robot_dir, monkeypatch):
    # the three places people put it: the project, its src/ and a package in it
    project = robot_dir.parents[1]
    for name in ("ref_policy.py", "src/ref_policy.py", "ref_pkg/ref_policy.py"):
        (project / name).parent.mkdir(exist_ok=True)
        (project / name).write_text("def load(): ...\n")
    monkeypatch.chdir(project)
    message = _refused("ref_policy:load", [str(robot_dir)])
    assert message.startswith(
        "policy 'ref_policy:load': No module named 'ref_policy'. Searched: "
        f"the installed packages, PYTHONPATH and {robot_dir};"
    )
    assert "the directory the command ran in is searched only when" in message
    assert message.endswith(f"Put ref_policy.py in {robot_dir}, or install its package")
    message = _refused("ref_pkg.ref_policy:load", [str(robot_dir)])
    assert f"Put ref_pkg/ in {robot_dir}, or install its package" in message
    # without a robot's directory (e.g. a policy server)
    message = _refused("ref_policy:load", [""])
    assert "Searched: the installed packages and PYTHONPATH;" in message
    assert message.endswith("Install its package, or put its directory on PYTHONPATH")
    monkeypatch.syspath_prepend(str(project / "src"))
    assert callable(load_reference("ref_policy:load", [str(robot_dir)]))


def test_a_missing_submodule_names_the_package_that_was_found(robot_dir):
    package = robot_dir / "ref_pkg"
    package.mkdir()
    (package / "__init__.py").write_text("")
    message = _refused("ref_pkg.missing:load", [str(robot_dir)])
    assert "No module named 'ref_pkg.missing'" in message
    assert message.endswith(f"ref_pkg was found at {package}")
    # a package that does not import: nobody knows whether the module is in it
    (package / "__init__.py").write_text("import ref_part\n")
    del sys.modules["ref_pkg"]
    for reference in ("ref_pkg.missing:load", "ref_pkg:load"):
        message = _refused(reference, [str(robot_dir)])
        assert ": ref_pkg was found, but importing it failed: ModuleNot" in message
        assert message.endswith(f"named 'ref_part' ({package / '__init__.py'}:1)")


def test_a_missing_import_of_the_module_is_told_apart(robot_dir):
    policy, helper = robot_dir / "ref_policy.py", robot_dir / "ref_helper.py"
    # `ref` is missing: the start of the module's own name is not the module
    policy.write_text('"""My policy."""\nimport ref\n')
    assert _refused("ref_policy:load", [str(robot_dir)]) == (
        "policy 'ref_policy:load': ref_policy was found, but importing it failed: "
        f"ModuleNotFoundError: No module named 'ref' ({policy}:2)"
    )
    # ... also when a module it imports needs it
    policy.write_text("import ref_helper\n")
    helper.write_text("\n\nimport ref_policy.weights\n")
    message = _refused("ref_policy:load", [str(robot_dir)], "hook")
    assert message.startswith("hook 'ref_policy:load': ref_policy was found, but")
    assert f"({helper}:3)" in message


@pytest.mark.parametrize(
    ("code", "message"),
    [
        ("from json import no_such_name", "ImportError: cannot import name 'no_such"),
        ("raise ImportError('needs a GPU')", "ImportError: needs a GPU ("),
        ("import json\njson.no_such", "AttributeError: module 'json' has no attribute"),
    ],
)
def test_an_error_while_importing_is_not_a_missing_attribute(robot_dir, code, message):
    (robot_dir / "ref_broken.py").write_text(f"{code}\ndef load(): ...\n")
    refused = _refused("ref_broken:load", [str(robot_dir)])
    assert "ref_broken was found, but importing it failed: " + message in refused
    assert "ref_broken.py:" in refused


def test_a_module_without_the_attribute_is_told_as_before(robot_dir):
    (robot_dir / "ref_plain.py").write_text("")
    assert _refused("ref_plain:load", [str(robot_dir)]) == (
        "policy 'ref_plain:load': module 'ref_plain' has no attribute 'load'"
    )
    # a module that imports its parts on first use fails only at the attribute
    (robot_dir / "ref_lazy.py").write_text(
        "def __getattr__(name):\n    import ref_part\n"
    )
    assert _refused("ref_lazy:load", [str(robot_dir)]) == (
        "policy 'ref_lazy:load': No module named 'ref_part'"
    )


@pytest.mark.e2e
def test_every_node_process_finds_the_class(tmp_path):
    from roboloom.runtime.session import Session

    project = _project(tmp_path)
    with Session.launch(
        project / "config.yaml", mock=True, log_dir=tmp_path / "logs"
    ) as s:
        s.wait_ready(60)
        s.record("hold", 1.5)
        (result,) = s.wait_saves()
        root = Path(s.cfg.output)
    assert result.saved and result.metrics["action_valid_rate"] > 0.5, result.metrics
    assert manifest.read(root)["units"]["action"] == ["rad", "rad"]


# -- templates roboloom does not ship ---------------------------------------------------


def test_a_project_is_made_from_a_directory_or_a_package_and_updated_from_it(tmp_path):
    root = tmp_path / ".roboloom"
    project = _project(tmp_path)
    assert (project / "my_arm.py").is_file()  # the class travels with the template
    record = json.loads((project / RECORD).read_text())
    assert record["template"] == EXAMPLE and "my_arm.py" in record["files"]
    assert "nothing to do" in update_project(
        "lab_arm", root
    )  # found again by the record

    # a package holding template/: here the shipped one, under another project name
    init_project("second", root, template="roboloom.robots.rakuda2")
    assert (root / "second" / "nodes" / "follower.yaml").is_file()
    (root / "second" / "nodes" / "policy.yaml").unlink()
    assert "added:\n  nodes/policy.yaml" in update_project("second", root)


@pytest.mark.parametrize(
    ("template", "message"),
    [
        ("no.such.package", "neither a directory nor an importable package"),
        ("json", "holds no template/config.yaml"),
        (None, "unknown robot 'lab_arm'.*--template"),
    ],
)
def test_a_template_that_cannot_be_found_is_refused(tmp_path, template, message):
    with pytest.raises(ConfigError, match=message):
        init_project("lab_arm", tmp_path / ".roboloom", template=template)
    assert not (tmp_path / ".roboloom" / "lab_arm").exists()


def test_the_example_has_no_key_its_class_does_not_read():
    # the example is documentation: it must load as it is (mock stand-ins aside)
    files = sorted(Path(EXAMPLE).rglob("*.yaml"))
    assert [f.name for f in files if f.parent.name == "nodes"] == [
        "follower.yaml",
        "policy.yaml",
        "recorder.yaml",
        "session.yaml",
    ]
    assert yaml.safe_load((Path(EXAMPLE) / "mock.yaml").read_text()) == {
        "SET_ARM_ADDRESS": "mock://arm"
    }
    assert load_config(Path(EXAMPLE) / "config.yaml", mock=True).robot == "own_robot"


# -- a sensor class of your own --------------------------------------------------------

SENSOR = """
import numpy as np

from roboloom.core.source import ConstantReader, Source


class Bare(Source):
    def open(self, mock, dataset_fps):
        return ConstantReader(np.zeros(1, np.float32))

    def encode(self, sample):
        return {"value": sample.value}

    def features(self, dataset_fps):
        return {f"observation.{self.name}": {"dtype": "float32", "shape": (1,), "names": None}}

    def frame(self, msg, dataset_fps):
        value = msg.payload["value"] if msg else np.zeros(1, np.float32)
        return {f"observation.{self.name}": value}


class Kind(Bare):
    kind = "probe"


class Inherited(Kind):
    pass


class Chosen(Bare):
    def __init__(self, name, cfg):
        super().__init__(name, cfg)
        self.kind = "chosen"


class Empty(Bare):
    kind = ""


class Double(Kind):
    def frame(self, msg, dataset_fps):
        return {k: v.astype(float) for k, v in super().frame(msg, dataset_fps).items()}
"""


def _with_probe(tmp_path: Path, cls: str) -> Path:
    project = _project(tmp_path)
    (project / "my_sensor.py").write_text(SENSOR)
    (project / "nodes" / "probe.yaml").write_text(f"type: my_sensor:{cls}\nfps: 10\n")
    recorder = project / "nodes" / "recorder.yaml"
    recorder.write_text(recorder.read_text().rstrip() + "\n  probe: 500\n")
    config = project / "config.yaml"
    config.write_text(config.read_text() + "sensors:\n  probe: nodes/probe.yaml\n")
    return config


@pytest.mark.parametrize("cls", ["Kind", "Inherited", "Chosen"])
def test_a_sensor_class_says_the_kind_of_its_samples(tmp_path, cls):
    cfg = load_config(_with_probe(tmp_path, cls), mock=True)
    assert cfg.sensors["probe"].kind in ("probe", "chosen")


@pytest.mark.parametrize("cls", ["Bare", "Empty"])
def test_a_sensor_class_without_a_kind_is_refused_on_loading(tmp_path, cls):
    config = _with_probe(tmp_path, cls)
    with pytest.raises(ConfigError, match=rf"sensors\.probe: {cls} .*`kind`"):
        load_config(config, mock=True)


@pytest.mark.e2e
def test_an_episode_that_could_not_be_saved_does_not_start(tmp_path):
    from roboloom.recording import spool
    from roboloom.runtime.session import Session, SessionError

    config = _with_probe(tmp_path, "Double")
    with Session.launch(config, mock=True, log_dir=tmp_path / "logs") as s:
        s.wait_ready(60)
        with pytest.raises(
            SessionError, match=r"probe: observation\.probe is float64.*says float32"
        ):
            s.record("hold", 1.0)
        assert s.alive and s.status()["recorder"]["fields"]["state"] == "idle"
        root = Path(s.cfg.output)
    assert not list((root / spool.DIRECTORY).glob("*"))
