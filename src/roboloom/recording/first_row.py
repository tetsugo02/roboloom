"""Check a source's values against the features it declares, before recording starts.

LeRobot compares each row with the dataset's features only when it gets the row, which
with background saving is after the episode: a sensor class whose `frame()` returns
another dtype than its `features()` says would lose every episode it records. The values
are held to the same rules as in LeRobot's `validate_frame`, and the message names the
node.

A source that has sent no sample yet is refused by the same rules, although its episode
might be saved: stacking the spooled rows gives a column the wider dtype of its samples.
But when `start` comes nobody knows whether a sample will follow.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

import numpy as np

from ..core.protocol import Envelope
from .schema import features, joined_parts, observation_frame

if TYPE_CHECKING:
    from ..config import RobotConfig


def check_first_row(
    cfg: RobotConfig, msgs: Mapping[str, Envelope], *, spooled: bool = True
) -> None:
    """Raise ValueError naming the node and the column when a row made of `msgs` (each
    source's newest sample) could not be saved, or a `frame()` raises. A source without a
    sample is checked with the values it records meanwhile (`frame(None)`), and the
    message says so.

    `spooled`: the rows go through the spool, which turns every value into an array."""
    recorded = features(cfg)
    wrong: dict[str, list[str]] = {}
    cause = None
    for name, source in cfg.sources.items():
        try:
            values = source.frame(msgs.get(name), cfg.dataset_fps)
        except Exception as exc:  # noqa: BLE001 - the source's own code: name the node
            cause = cause or exc
            wrong[name] = [f"frame() raised {type(exc).__name__}: {exc}"]
            continue
        own = source.features(cfg.dataset_fps)
        found = [
            f"{key} is missing from what frame() returns"
            for key in own
            if key not in values
        ]
        for key, value in values.items():
            if key in recorded:
                problem = _mismatch(value, recorded[key], spooled)
            else:  # "task" is the row's own text
                problem = "" if key == "task" else "is not in features()"
            if problem:
                found.append(f"{key} {problem}")
        if found:
            wrong[name] = found
    if wrong:
        silent = [name for name in wrong if msgs.get(name) is None]
        why = "" if len(silent) == len(wrong) else "could not be saved, so it "
        lines = []
        for name, found in wrong.items():
            lines += [f"{name}: {problem}" for problem in found]
            if name in silent:
                lines[-1] += (
                    f" ({name} has sent no sample yet: wait for its first one, or "
                    "correct frame(None))"
                )
        raise ValueError(
            f"the episode {why}was not recorded: " + "; ".join(lines)
        ) from cause
    # the shared features are cast to their dtype; only a wrong length raises here
    shared = joined_parts(cfg.sources, cfg.dataset_fps)
    dict(observation_frame(cfg.sources, msgs, cfg.dataset_fps, keys=tuple(shared)))


def _mismatch(value: Any, feature: Mapping[str, Any], spooled: bool) -> str:
    """How `value` differs from its declared feature, or '' when LeRobot takes it."""
    dtype, shape = feature["dtype"], tuple(feature["shape"])
    said = f"features() says {'text' if dtype == 'string' else f'{dtype} {shape}'}"
    image = dtype in ("image", "video")
    if not spooled and not isinstance(value, str if dtype == "string" else np.ndarray):
        if image and _is_pil(value):
            return ""  # LeRobot does not look at its size
        if not hasattr(value, "detach"):  # nor a tensor, which it converts
            return f"is a {type(value).__name__}, {said}"
    array = np.asarray(value)
    if dtype == "string":
        fits = array.dtype.kind == "U" and array.ndim == 0
    elif image and len(shape) != 3:  # refused whatever the value is
        return f"needs a shape [height, width, channels], {said}"
    elif image:  # channels last or first, any dtype
        fits = array.shape in (shape, (*shape[1:], *shape[:1]))
    else:
        # the spool stacks the rows, which gives them this machine's byte order
        given = array.dtype.newbyteorder("=") if spooled else array.dtype
        try:
            fits = given == np.dtype(dtype) and array.shape == shape
        except TypeError:  # not a dtype this knows: LeRobot decides
            fits = True
    return "" if fits else f"is {array.dtype} {array.shape}, {said}"


def _is_pil(value: Any) -> bool:
    from PIL import Image

    return isinstance(value, Image.Image)
