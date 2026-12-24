"""What was changed in a `RobotConfig` after it was loaded.

The nodes of the dataflow load the configuration again, from its files and the launch
choices (`runtime.session.config_env`), so most of what is set on the loaded object does
not reach them (a few choices do, e.g. the mode and the video codec). `parse_config`
keeps the settings it ended with in `RobotConfig._loaded`, and `Session.launch` refuses
a configuration that holds others.

A difference must never be reported for a configuration nobody changed: it would stop
every run. So only plain data is compared, and of a node only its class, its YAML
mapping and the attributes named like the keys it reads. What a node object works out
or remembers while it runs (`deadline_ms`, `state`, `aligned`, ...) is not compared,
nor is any attribute of a class of your own (`type: module:Class`): it may keep such
values under the name of a key, too. Its `cfg` is compared: it must not write into that.
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import PurePath
from typing import TYPE_CHECKING, Any

import numpy as np

if TYPE_CHECKING:
    from .config import RobotConfig

# the fields of RobotConfig that are plain data; its nodes are taken by role
FIELDS = (
    "path",
    "robot",
    "mode",
    "options",
    "experiment",
    "repo_id",
    "output",
    "dataset_fps",
    "max_age_ms",
    "recorder",
    "quality",
    "viewer",
    "hooks",
)

# named like a key, but a policy sets it itself when it is loaded (`options()`)
SET_BY_NODE = ("hold",)


@dataclass(frozen=True)
class _Other:
    """An object that is not plain data; only its class is kept."""

    name: str


@dataclass(frozen=True)
class _Node:
    kind: type
    cfg: Any
    attributes: dict[str, Any]


def _plain(value: object) -> Any:
    """A copy of `value` as plain data, which later edits of `value` do not reach."""
    if isinstance(value, np.generic | np.ndarray):
        value = value.tolist()
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, PurePath):
        return str(value)
    if isinstance(value, Mapping):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(item) for item in value]
    return _Other(type(value).__qualname__)


def _node(node: object, cfg: bool = True) -> _Node:
    settings = getattr(node, "cfg", None)
    keys: set[Any] = set()
    if type(node).__module__.startswith("roboloom."):
        keys = {*(settings or ()), *getattr(type(node), "keys", ())} - {*SET_BY_NODE}
    return _Node(
        type(node),
        _plain(settings) if cfg else None,
        {
            key: _plain(value)
            for key, value in getattr(node, "__dict__", {}).items()
            if key in keys
        },
    )


def loaded_settings(cfg: RobotConfig) -> dict[str, Any]:
    """The settings `cfg` holds now, by name (`output`, `controllers.policy`)."""
    from .config import ROLES

    out = {name: _plain(getattr(cfg, name)) for name in FIELDS}
    for role in ROLES:
        for name, node in getattr(cfg, role).items():
            out[f"{role}.{name}"] = _node(node)
    for controller in cfg.controllers.values():
        for inner in controller.nested():  # its YAML mapping is in its owner's
            out[f"controllers.{inner.name}"] = _node(inner, cfg=False)
    return out


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(map(_same, a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same(a[key], b[key]) for key in a)
    if isinstance(a, float) and isinstance(b, float) and math.isnan(a):
        return math.isnan(b)
    return bool(a == b)


def _differences(name: str, a: Any, b: Any) -> Iterator[str]:
    """Where `b` differs from `a`: the dotted keys of mappings, a list as a whole."""
    if isinstance(a, dict) and isinstance(b, dict):
        for key in dict.fromkeys((*a, *b)):
            if key in a and key in b:
                yield from _differences(f"{name}.{key}", a[key], b[key])
            else:
                yield f"{name}.{key}"
    elif not _same(a, b):
        yield name


def _node_differences(name: str, a: _Node, b: _Node) -> Iterator[str]:
    if a.kind is not b.kind:
        yield name
        return
    yield from _differences(name, a.cfg, b.cfg)
    for key in dict.fromkeys((*a.attributes, *b.attributes)):
        x, y = a.attributes.get(key), b.attributes.get(key)
        if not isinstance(x, _Other) and not isinstance(y, _Other):
            yield from _differences(f"{name}.{key}", x, y)
        elif not (isinstance(x, _Other) and isinstance(y, _Other)):
            yield f"{name}.{key}"  # an object set or removed; two are not compared


def changed_settings(cfg: RobotConfig) -> list[str]:
    """The settings of `cfg` that are no longer as they were loaded, by dotted name
    (`output`, `recorder.grace_ms`, `controllers.controller.max_speed`; a node's name
    when it was added, removed or replaced). A `RobotConfig` built by hand has none."""
    before = cfg._loaded
    if before is None:
        return []
    now = loaded_settings(cfg)
    names: list[str] = []
    for name in dict.fromkeys((*before, *now)):
        if name not in before or name not in now:
            names.append(name)
        elif isinstance(before[name], _Node):
            names.extend(_node_differences(name, before[name], now[name]))
        else:
            names.extend(_differences(name, before[name], now[name]))
    return list(dict.fromkeys(names))


_ARGUMENTS = {  # what `load_config` takes for a setting
    "path": "config=...",
    "robot": "config=...",
    "mode": "mock=...",
    "options": "options=[...]",
    "repo_id": "experiment={'dataset': {'repo_id': ...}}",
    "output": "experiment={'dataset': {'root': ...}}",
    "dataset_fps": "experiment={'dataset': {'root': ..., 'repo_id': ..., 'fps': ...}}",
    "recorder.video_codec": "video_codec=...",
}
_IN_CONFIG = "write it in the configuration file"
_IN_FILES = {  # the settings no argument changes
    "max_age_ms": "write it in the recorder's node file",
    "viewer": "write it in the viewer's node file",
    "hooks": "write it in the node file of the hooks",
}


def _instead(cfg: RobotConfig, name: str) -> str:
    """How to give the setting `name` so that the nodes get it."""
    from .config import FIXED_ROLES

    if name in _ARGUMENTS:
        return _ARGUMENTS[name]
    head, *rest = name.split(".")
    if head == "experiment":
        return "experiment=..."
    if head in _IN_FILES:
        return _IN_FILES[head]
    if head in ("recorder", "quality"):
        settings = "{" + (f"'{rest[0]}': ..." if rest else "...") + "}"
        settings = settings if head == "recorder" else f"{{'quality': {settings}}}"
        return f"experiment={{'nodes': {{'recorder': {settings}}}}}"
    if len(rest) < 2:  # a node added, removed or replaced
        return "sensors=[...]" if head == "sensors" else _IN_CONFIG
    node, key, *inner = rest
    in_files = [f"{node}.{key}", f"{node}.{inner[0]}" if inner else ""]
    nested = (
        [c.name for c in cfg.controllers[node].nested()]
        if (head == "controllers" and node in cfg.controllers)
        else []
    )
    # an experiment changes neither a follower nor a controller inside another one
    if head in FIXED_ROLES or any(name in nested for name in in_files):
        return "write it in the node's file"
    return f"experiment={{'nodes': {{'{head}.{node}': {{'{key}': ...}}}}}}"


def change_refusal(cfg: RobotConfig, changed: list[str]) -> str:
    """Why `Session.launch` does not start `cfg`, and what to do instead."""
    return (
        f"{cfg.path}: changed after it was loaded: {', '.join(changed)}. The nodes load "
        "the configuration again from its files, so most of what is set on the loaded "
        "one does not reach them. Give it to load_config (or to Session.launch with the "
        "robot's name), or write it in the files:\n  "
        + "\n  ".join(f"{name}: {_instead(cfg, name)}" for name in changed)
    )
