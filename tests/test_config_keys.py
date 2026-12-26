"""A key nothing reads is refused when the configuration is loaded: a misspelled one
(`torqe: false`) would otherwise be ignored in silence and the default used."""

from __future__ import annotations

from copy import deepcopy

import pytest
import yaml
from conftest import rakuda2_tree

from roboloom.config import _check_keys, parse_config, read_config
from roboloom.controllers import CONTROLLERS
from roboloom.core.checks import unknown_keys
from roboloom.errors import ConfigError
from roboloom.estimators import ESTIMATORS
from roboloom.inputs import INPUTS
from roboloom.robots import FOLLOWERS
from roboloom.robots.base import Follower
from roboloom.sensors import SENSORS
from roboloom.ui.keys import DEFAULTS


def _rakuda2_base() -> dict:
    tree = rakuda2_tree()
    tree["settings"]["mode"] = "mock"
    parse_config(deepcopy(tree))  # loads as it is
    return tree


def _mock_base() -> dict:
    tree = read_config("examples/mock/config.yaml")
    parse_config(deepcopy(tree))
    return tree


_RAKUDA2_TREE = _rakuda2_base()
_MOCK_TREE = _mock_base()


def _rakuda2(change) -> None:
    tree = deepcopy(_RAKUDA2_TREE)
    change(tree)
    parse_config(tree)


def _mock(change) -> None:
    tree = deepcopy(_MOCK_TREE)
    change(tree)
    parse_config(tree)


def _health(tree: dict) -> None:
    tree["followers"]["follower"]["health"] = {
        "every_ticks": 10,
        "max_temprature_c": 70,
    }


def _free_group(tree: dict) -> None:
    groups = tree["inputs"]["leader"]["control"]
    next(g for g in groups if g["law"] == "free")["kd"] = 0.5


@pytest.mark.parametrize(
    ("load", "change", "message"),
    [
        (
            _rakuda2,
            lambda t: t["followers"]["follower"].update(torqe=False),
            r"followers\.follower: unknown keys torqe \(did you mean torque\?\)",
        ),
        (
            _rakuda2,
            lambda t: t["followers"]["follower"]["limits"][0].update(max_sped=100),
            r"limits \(torso_yaw\): unknown keys max_sped \(did you mean max_speed\?\)",
        ),
        (_rakuda2, _health, r"follower\.health: unknown keys max_temprature_c"),
        # a law reads its own keys only: damping means nothing to a free joint
        (_rakuda2, _free_group, r"leader\.control\.\w+ \(law free\): unknown keys kd"),
        (
            _rakuda2,
            lambda t: t["inputs"]["leader"].update(pol_hz=60),
            r"inputs\.leader: unknown keys pol_hz \(did you mean poll_hz\?\)",
        ),
        (
            _rakuda2,
            lambda t: t["sensors"]["camera"].update(widht=640),
            r"sensors\.camera: unknown keys widht \(did you mean width\?\)",
        ),
        (
            _rakuda2,
            lambda t: t["controllers"]["controller"].update(max_sped=100),
            r"controllers\.controller: unknown keys max_sped",
        ),
        (
            _rakuda2,
            lambda t: t["recorder"].update(grace_m=100),
            r"recorder: unknown keys grace_m \(did you mean grace_ms\?\)",
        ),
        (
            _mock,
            lambda t: t["recorder"].update(min_free_g=10),
            r"recorder: unknown keys min_free_g \(did you mean min_free_gb\?\)",
        ),
        (_rakuda2, lambda t: t["session"].update(typ=1), r"session: unknown keys typ"),
        (
            _mock,
            lambda t: t["controllers"]["controller"]["joints"][0].update(scal=2),
            r"controller\.joints: unknown keys scal",
        ),
    ],
)
def test_a_key_nothing_reads_is_refused_with_the_nearest_name(load, change, message):
    with pytest.raises(ConfigError, match=message):
        load(change)


def test_the_message_lists_what_is_read():
    with pytest.raises(ConfigError, match=r"it reads max, min$"):
        unknown_keys({"min": 0, "maxx": 1}, ("min", "max"), "limits")
    unknown_keys({"min": 0, "__file__": "x"}, ("min",), "limits")  # added on loading


def test_min_free_gb_is_passed_to_the_recorder():
    tree = deepcopy(_MOCK_TREE)
    assert parse_config(tree).recorder["min_free_gb"] == 10
    tree["recorder"]["min_free_gb"] = 0.5
    assert parse_config(tree).recorder["min_free_gb"] == 0.5


def _session(text: str) -> dict:
    """The settings of the operator screen from the text of nodes/session.yaml."""
    tree = deepcopy(_MOCK_TREE)
    tree["session"] = yaml.safe_load(text)
    before = deepcopy(tree["session"])
    session = parse_config(tree).session
    assert tree["session"] == before  # no defaults: they would change every config hash
    return session


@pytest.mark.parametrize("text", ["type: terminal", "type: terminal\nkeys:"])
def test_the_screens_keys_without_settings(text):
    assert _session(text) == {"keys": DEFAULTS, "bell": False}


def test_the_bell_is_on_only_when_it_is_asked_for():
    assert _session("type: terminal\nbell: true")["bell"] is True
    assert _session("type: terminal\nbell: false")["bell"] is False
    for value in ("1", "'true'", "loud", "", "[true]"):
        with pytest.raises(ConfigError, match="bell must be true or false"):
            _session(f"type: terminal\nbell: {value}")


def test_the_screens_keys_replace_the_defaults_of_their_operation():
    keys = _session(
        """
        type: terminal
        keys:
          primary: f13        # one pedal: start, stop, then save as a success
          success: [y, F13]
          failure: n
          finish_success: PageUp
          finish_failure: y   # during the episode; `success` has it when stopped
          home: 1
          discard: []
        """
    )["keys"]
    assert keys == {
        **DEFAULTS,
        "primary": ("f13",),
        "success": ("y", "f13"),
        "finish_success": ("pageup",),
        "finish_failure": ("y",),
        "home": ("1",),
        "discard": (),
    }


@pytest.mark.parametrize(
    ("keys", "message"),
    [
        ("{sucess: f13}", r"keys: unknown keys sucess \(did you mean success\?\)"),
        ("[f13]", r"keys must be a mapping"),
        ("{estop: x}", r"keys: unknown keys estop"),
        *(
            (f"{{save: {key}}}", r"keys\.save: .* is fixed")
            for key in ("e", "' '", "space", "Enter", "tab", "f2", "f6", "f12")
        ),
        *(
            (f"{{save: {key}}}", r"keys\.save: .* is fixed")
            for key in ("ctrl+g", "Ctrl-C", "shift+f6", "escape", "left", "home")
        ),
        *(
            (f"{{save: {key}}}", r"keys\.save: .* is not a key")
            for key in ("f25", "pedal", "yes", "10", "~", "{a: b}", "''", "[[f13]]")
        ),
        # the same key for two operations that a state has both
        ("{primary: h}", r"keys: 'h' is given to primary and home"),
        ("{finish_success: f13, primary: f13}", r"'f13' is given to primary and fin"),
        ("{finish_success: x, finish_failure: x}", r"'x' is given to finish_success"),
        ("{failure: s}", r"'s' is given to failure and save"),
        ("{quit: y}", r"'y' is given to success and quit"),
    ],
)
def test_keys_the_screen_cannot_take_are_refused(keys, message):
    with pytest.raises(ConfigError, match=message):
        _session(f"type: terminal\nkeys: {keys}")


@pytest.mark.parametrize(
    "registry",
    [FOLLOWERS, INPUTS, SENSORS, CONTROLLERS, ESTIMATORS],
    ids=lambda r: r.kind,
)
def test_every_type_of_the_package_says_which_keys_it_reads(registry):
    for name in registry.names():
        cls = registry.get(name)
        assert "keys" in vars(cls), f"{registry.kind} type {name}: declare `keys`"
        assert "type" in cls.keys


def test_a_class_that_does_not_declare_its_keys_is_not_checked():
    class Mine(Follower):  # an extension that reads a key of its own
        safety_traits = Follower.safety_traits

    cfg = {"address": "10.0.0.2"}
    _check_keys(Mine.__new__(Mine), cfg, "followers.mine")  # no `keys` of its own

    class Declared(Mine):
        safety_traits = Follower.safety_traits
        keys = (*Follower.keys, "address")

    _check_keys(Declared.__new__(Declared), cfg, "followers.mine")
    with pytest.raises(ConfigError, match="unknown keys adress"):
        _check_keys(Declared.__new__(Declared), {"adress": 1}, "followers.mine")
