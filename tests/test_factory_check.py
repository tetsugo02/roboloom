"""`roboloom validate` imports the policy and hook factories a configuration names, in a
process of its own; loading a configuration never does."""

from __future__ import annotations

import os
import signal
import time
from pathlib import Path

import pytest
import yaml

from roboloom import cli
from roboloom.config import load_config
from roboloom.project import init_project

EXAMPLE = str(Path(__file__).resolve().parents[1] / "examples" / "own_robot")
POLICY = """
from pathlib import Path

print("a module may print while it is imported")
HORIZON = 4


def load():
    (Path(__file__).parent / "called").touch()


def gate(limit):
    (Path(__file__).parent / "called").touch()
"""
MODULES = {
    "my_policy": POLICY,
    "broken": "raise RuntimeError('no weights here')\n",
    "leaves": "import sys\nsys.exit('this module is a script')\n",
    "dies": "import os\nprint('last words', flush=True)\nos._exit(7)\n",
    "asks": "import os\nMODE = os.environ['ROBOLOOM_MODE']\n\ndef load(): pass\n",
    "leaves_a_helper": """
import subprocess
from pathlib import Path

helper = subprocess.Popen(["sleep", "60"])
Path(__file__).with_name("helper.pid").write_text(str(helper.pid))


def load(): pass
""",
}


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A mock project whose policy node takes the given settings; returns its config."""
    monkeypatch.setattr(
        "roboloom.runtime.session.validate_flow", lambda cfg, directory: directory
    )
    init_project("lab_arm", tmp_path / ".roboloom", template=EXAMPLE)
    robot = tmp_path / ".roboloom" / "lab_arm"
    for name, text in MODULES.items():
        (robot / f"{name}.py").write_text(text)

    def configured(**settings) -> Path:
        node = robot / "nodes" / "policy.yaml"
        data = {**yaml.safe_load(node.read_text()), "factory": "my_policy:load"}
        node.write_text(yaml.safe_dump({**data, **settings}))
        return robot / "config.yaml"

    return configured


def _refusal(config: Path, capsys) -> str:
    with pytest.raises(SystemExit) as refused:
        cli.main(["validate", str(config), "--mock"])
    assert "Valid:" not in capsys.readouterr().out
    assert str(refused.value.code).startswith("error: ")  # exit status 1
    return str(refused.value.code)


@pytest.mark.parametrize(
    ("reference", "messages"),
    [
        ("no_such_module:load", ["No module named 'no_such_module'"]),
        ("my_policy:laod", ["has no attribute 'laod'"]),
        ("my_policy:HORIZON", ["int is not callable"]),
        ("broken:load", ["RuntimeError: no weights here", "broken.py:1"]),
        ("leaves:load", ["SystemExit: this module is a script"]),
        ("dies:load", ["ended the process", "exit status 7", "last words"]),
    ],
)
def test_validate_refuses_a_factory_that_cannot_be_imported(
    project, capsys, reference, messages
):
    message = _refusal(project(factory=reference), capsys)
    for part in ("controllers.policy.factory", reference, *messages):
        assert part in message
    hooks = [{"factory": "my_policy:gate"}, {"factory": reference}]
    message = _refusal(project(hooks=hooks), capsys)
    for part in ("controllers.policy.hooks[1].factory", reference, *messages):
        assert part in message
    assert "my_policy:load" not in message and "my_policy:gate" not in message


def test_validate_names_every_wrong_factory_at_once(project, capsys):
    hooks = [{"factory": "my_policy:gaet"}, {"factory": "no_such_module:gate"}]
    message = _refusal(project(factory="my_policy:laod", hooks=hooks), capsys)
    assert "'laod'" in message and "'gaet'" in message and "'no_such_module'" in message


def test_validate_imports_but_does_not_call_the_factories(project, capsys):
    config = project(hooks=[{"factory": "my_policy:gate", "kwargs": {"limti": 1}}])
    cli.main(["validate", str(config), "--mock"])
    assert "Valid:" in capsys.readouterr().out
    assert not (config.parent / "called").exists()


def test_validate_leaves_a_servers_policy_to_the_server(project, capsys):
    served = {"factory": "only_on_the_server:load", "backend": "server"}
    cli.main(["validate", str(project(**served)), "--mock"])
    assert "Valid:" in capsys.readouterr().out
    # hooks run in the policy node whatever runs the policy
    config = project(**served, hooks=[{"factory": "my_policy:gaet"}])
    message = _refusal(config, capsys)
    assert "'gaet'" in message and "only_on_the_server" not in message


def test_validate_looks_where_the_policy_node_looks(
    project, tmp_path, monkeypatch, capsys
):
    # the dataflow runs in a temporary directory: neither the directory the command ran
    # in nor a relative PYTHONPATH finds a module there
    (tmp_path / "beside").mkdir()
    for directory in (tmp_path, tmp_path / "beside"):
        (directory / "only_here.py").write_text(POLICY)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PYTHONPATH", "beside")
    config = project(factory="only_here:load")
    assert "No module named 'only_here'" in _refusal(config, capsys)
    monkeypatch.setenv("PYTHONPATH", str(tmp_path / "beside"))
    cli.main(["validate", str(config), "--mock"])
    assert "Valid:" in capsys.readouterr().out


def test_validate_gives_a_module_the_environment_of_a_node(project, capsys):
    cli.main(["validate", str(project(factory="asks:load")), "--mock"])
    assert "Valid:" in capsys.readouterr().out


def test_validate_does_not_wait_for_what_a_module_started(project, capsys):
    config = project(factory="leaves_a_helper:load")
    began = time.monotonic()
    cli.main(["validate", str(config), "--mock"])
    took = time.monotonic() - began
    os.kill(int((config.parent / "helper.pid").read_text()), signal.SIGKILL)
    assert "Valid:" in capsys.readouterr().out
    assert took < 40


def test_loading_a_configuration_imports_no_factory(project):
    config = project(factory="dies:load", hooks=[{"factory": "dies:gate"}])
    assert load_config(config, mock=True).controllers["policy"].cfg["factory"]
