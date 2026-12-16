"""Horizontal seams in DIGIT frames: a rolled stream or a pasted band of rows.

A seam is one native row where the pixel values jump across most columns: the
row-wise difference peaks there in most columns at once, far above the rows on
either side. Smooth illumination and contact blobs never do that. numpy only;
no cv2 import, so this runs wherever the reader runs.

A band (`find_band`) is the one-frame form: some native rows carry the rows a
multiple of 50 further on (QVGA), so those rows repeat elsewhere in the same frame.
"""

from __future__ import annotations

from typing import NamedTuple

import numpy as np

SEAM_MIN_COLUMNS = 0.5  # share of columns whose largest jump is at the seam row
SEAM_MIN_RATIO = 10.0  # seam row's mean jump / mean jump of the 5 rows on each side

# Bands. Measured on QVGA: the pasted rows are byte copies of the rows 50k further on,
# circularly (row r shows row (r + 50k) mod 240), k = 1..4. 50 QVGA rows are 32,000
# bytes of YUYV; the shift is computed from that byte count, so VGA (1,280 bytes a
# row) gets 25-row steps. VGA is unverified: whether its step is 25 or 50 rows is not
# known, and a wrong step only misses bands (it cannot make clean frames match).
BAND_SHIFT_BYTES = 32_000
BAND_SHIFT_STEPS = 4  # k = 1..4
BAND_COLUMN_STEP = 2  # compare every second native column (YUYV pairs share chroma)
BAND_COPY_DIFF = 4.0  # mean |row - row 50k on| at or below this: the rows are copies
BAND_PREVIOUS_DIFF = 8.0  # ... or at or below this when the previous frame is given
BAND_PREVIOUS_GAIN = 10.0  # and the same two rows differed by this much more there
BAND_MIN_ROWS = 2  # consecutive copied rows that make a band
BAND_MAX_SHARE = 0.75  # more matching rows than this share: uniform rows, not a band
BAND_MAX_CLIPPED = 0.25  # rows with more values at 0-1 or 254-255 are no evidence


class Band(NamedTuple):
    """`rows` native rows from `row` repeat the rows `shift` further on (modulo the
    frame height); either side may be the pasted one."""

    row: int
    rows: int
    shift: int


def find_seam(
    frame: np.ndarray,
    min_columns: float = SEAM_MIN_COLUMNS,
    min_ratio: float = SEAM_MIN_RATIO,
) -> int | None:
    """The native row index (0-based, the row after the jump) of a horizontal seam in a DIGIT
    frame as get_frame() returns it (transposed, HxWx3 uint8), or None."""
    if frame.ndim != 3 or frame.shape[2] != 3:
        raise ValueError(f"expected an HxWx3 frame, got shape {frame.shape}")
    native = frame.transpose(1, 0, 2).astype(np.int16)  # (rows, cols, 3)
    diff = np.abs(np.diff(native, axis=0)).max(axis=2)  # (rows-1, cols)
    rows = diff.argmax(axis=0)
    modal = int(np.bincount(rows).argmax())
    frac = float(np.mean(rows == modal))
    peak = float(diff[modal].mean())
    neighbours = np.concatenate(
        [diff[max(modal - 5, 0) : modal], diff[modal + 1 : modal + 6]]
    )
    ratio = peak / max(float(neighbours.mean()), 0.1) if neighbours.size else peak / 0.1
    return modal + 1 if frac >= min_columns and ratio >= min_ratio else None


def band_shifts(frame_shape: tuple[int, ...]) -> tuple[int, ...]:
    """The native row shifts a band may carry, for a frame of this get_frame() shape
    (native width, native height, 3): QVGA (50, 100, 150, 200), VGA (25, 50, 75, 100)."""
    width, height = frame_shape[0], frame_shape[1]
    step = BAND_SHIFT_BYTES // (2 * width)  # YUYV: 2 bytes a pixel
    if step < 1:
        return ()
    return tuple(step * k for k in range(1, BAND_SHIFT_STEPS + 1) if step * k < height)


def _native_rows(frame: np.ndarray) -> np.ndarray:
    """(height, values): every BAND_COLUMN_STEP-th column of each native row, 3 channels."""
    height = frame.shape[1]
    native = np.ascontiguousarray(frame[::BAND_COLUMN_STEP].transpose(1, 0, 2))
    return native.reshape(height, -1)


def _row_diffs(native: np.ndarray, shifts: tuple[int, ...]) -> np.ndarray:
    """(len(shifts), height): mean |native row r - native row (r + shift) mod height|."""
    height = native.shape[0]
    wrapped = np.concatenate([native, native[: max(shifts)]])
    diffs = np.empty((len(shifts), height), np.float32)
    for i, shift in enumerate(shifts):
        other = wrapped[shift : shift + height]
        # |a - b| in uint8 without a wider copy of the frame
        diffs[i] = (np.maximum(native, other) - np.minimum(native, other)).sum(
            axis=1, dtype=np.uint32
        )
    diffs /= native.shape[1]
    return diffs


def _as_uint8(frame: np.ndarray, name: str) -> np.ndarray:
    if frame.ndim != 3 or frame.shape[2] != 3:
        raise ValueError(f"expected an HxWx3 {name}, got shape {frame.shape}")
    if frame.dtype != np.uint8:
        frame = np.clip(frame, 0, 255).astype(np.uint8)
    return frame


def find_band(
    frame: np.ndarray,
    previous: np.ndarray | None = None,
    *,
    copy_diff: float = BAND_COPY_DIFF,
    previous_diff: float = BAND_PREVIOUS_DIFF,
    previous_gain: float = BAND_PREVIOUS_GAIN,
    min_rows: int = BAND_MIN_ROWS,
) -> Band | None:
    """The longest band of pasted rows in a DIGIT frame as get_frame() returns it, or None.

    Rows r and (r + shift) mod height (shift from `band_shifts`) count as copies when
    their mean absolute difference is at most `copy_diff`. With `previous` (the last
    accepted frame of the same stream), they also count when it is at most
    `previous_diff` and the same two rows of `previous` differed by at least
    `previous_gain` more: they have just become alike. `min_rows` consecutive copied
    rows make a band. Rows that are mostly saturated are no evidence, and a shift where
    most rows match (uniform rows) is ignored.
    """
    frame = _as_uint8(frame, "frame")
    shifts = band_shifts(frame.shape)
    if not shifts:
        return None
    native = _native_rows(frame)
    diffs = _row_diffs(native, shifts)
    copied = diffs <= copy_diff
    if previous is not None and previous.shape == frame.shape:
        maybe = (diffs <= previous_diff) & ~copied
        if maybe.any():  # the previous frame's rows are compared only when needed
            before = _row_diffs(
                _native_rows(_as_uint8(previous, "previous frame")), shifts
            )
            copied |= maybe & (before - diffs >= previous_gain)
    height = frame.shape[1]
    if copied.any():  # saturated rows equal each other without being copies
        clipped = np.count_nonzero((native <= 1) | (native >= 254), axis=1)
        flat = clipped > BAND_MAX_CLIPPED * native.shape[1]
        if flat.any():
            for i, shift in enumerate(shifts):
                copied[i] &= ~(flat | np.roll(flat, -shift))
    best: Band | None = None
    for i, shift in enumerate(shifts):
        row = copied[i]
        if not row.any() or row.sum() > BAND_MAX_SHARE * height:
            continue
        edges = np.flatnonzero(np.diff(np.concatenate([[0], row.view(np.int8), [0]])))
        for start, stop in zip(edges[::2], edges[1::2], strict=True):
            if stop - start >= min_rows and (best is None or stop - start > best.rows):
                best = Band(int(start), int(stop - start), shift)
    return best
