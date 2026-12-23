"""Check a source's values against the features it declares, before an episode starts.

LeRobot compares each row with the dataset's features only when it gets the row, which
with background saving is after the episode: a sensor class whose `frame()` returns
another dtype than its `features()` says would lose every episode it records. This says
the same as LeRobot's `validate_frame`, never more, but names the node.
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
    source's newest sample) could not be saved. A source without a sample is checked with
    the values it records meanwhile (`frame(None)`).

    `spooled`: the rows go through the spool, which turns every value into an array."""
    recorded = features(cfg)
    wrong = []
    for name, source in cfg.sources.items():
        values = source.frame(msgs.get(name), cfg.dataset_fps)
        own = source.features(cfg.dataset_fps)
        wrong += [
            f"{name}: {key} is missing from what frame() returns"
            for key in own
            if key not in values
        ]
        for key, value in values.items():
            if key in recorded:
                problem = _mismatch(value, recorded[key], spooled)
            else:  # "task" is the row's own text
                problem = "" if key == "task" else "is not in features()"
            if problem:
                wrong.append(f"{name}: {key} {problem}")
    if wrong:
        raise ValueError(
            "the episode could not be saved, so it was not started: " + "; ".join(wrong)
        )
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
