"""Bounded, JSON-safe metadata for the policy loaded by an inference node."""

from __future__ import annotations

import math
import os
import stat
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

MAX_TEXT = 512
MAX_TOTAL_TEXT = 4096
MAX_VALUES = 128
MAX_DEPTH = 8
MAX_FILES = 16
MAX_DIR_ENTRIES = 10_000


@dataclass(frozen=True)
class PolicyArguments:
    values: dict[str, object]
    strings: list[tuple[str, str]]
    truncated: bool


def _text(value: str) -> str:
    return value if len(value) <= MAX_TEXT else value[: MAX_TEXT - 1] + "…"


def _repr(value: object) -> str:
    try:
        return repr(value)
    except Exception:  # noqa: BLE001 - metadata from a custom object is optional
        return f"<{type(value).__name__}>"


def _json_copy(
    data: dict, observe: Callable[[str, str], None] | None = None
) -> tuple[dict[str, object], bool]:
    """Copy a mapping, observing its string values before shortening them."""
    remaining = MAX_VALUES
    characters = MAX_TOTAL_TEXT
    truncated = False

    def text(value: str) -> str:
        nonlocal characters, truncated
        limit = min(MAX_TEXT, characters)
        characters -= min(len(value), limit)
        if len(value) <= limit:
            return value
        truncated = True
        return value[: limit - 1] + "…" if limit else ""

    def entries(value: dict, pointer: str, depth: int) -> dict[str, object]:
        nonlocal truncated
        out: dict[str, object] = {}
        for key, item in value.items():
            if remaining == 0 or characters == 0:
                truncated = True
                break
            name = text(key if isinstance(key, str) else _repr(key))
            segment = name.replace("~", "~0").replace("/", "~1")
            out[name] = copy(item, f"{pointer}/{segment}", depth)
        return out

    def copy(value: object, pointer: str, depth: int) -> object:
        nonlocal remaining, truncated
        remaining -= 1
        if isinstance(value, str):
            if observe is not None:
                observe(pointer, value)
            return text(value)
        if depth >= MAX_DEPTH and isinstance(value, (dict, list, tuple)):
            truncated = True
            return None
        if isinstance(value, dict):
            return entries(value, pointer, depth + 1)
        if isinstance(value, (list, tuple)):
            result = []
            for index, item in enumerate(value):
                if remaining == 0 or characters == 0:
                    truncated = True
                    break
                result.append(copy(item, f"{pointer}/{index}", depth + 1))
            return result
        if value is None or isinstance(value, bool):
            return value
        if isinstance(value, int) and value.bit_length() <= 4096:
            return value
        if isinstance(value, float) and math.isfinite(value):
            return value
        return text(_repr(value))

    result = entries(data, "", 0)
    return result, truncated


def _directory(path: Path, mtime_ns: int) -> tuple[int, int, bool]:
    """Sum regular files and find their newest mtime without following nested links."""
    pending = [path]
    remaining = MAX_DIR_ENTRIES
    size, newest = 0, None
    truncated = False
    while pending:
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    if remaining == 0:
                        return size, mtime_ns if newest is None else newest, True
                    remaining -= 1
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        truncated = True
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        pending.append(Path(entry.path))
                    elif stat.S_ISREG(info.st_mode):
                        size += info.st_size
                        newest = (
                            info.st_mtime_ns
                            if newest is None
                            else max(newest, info.st_mtime_ns)
                        )
        except OSError:
            truncated = True
    return size, mtime_ns if newest is None else newest, truncated


def _file(
    key: str, value: str, cwd: Path | None, robot_dir: Path | None
) -> dict[str, object] | None:
    if not value:
        return None
    path = Path(value)
    candidates = (
        [("absolute", path)]
        if path.is_absolute()
        else ([("cwd", cwd / path)] if cwd is not None else [])
        + ([("robot", robot_dir / path)] if robot_dir is not None else [])
    )
    for base, candidate in candidates:
        try:
            resolved = candidate.resolve(strict=True)
            info = resolved.stat()
            is_dir = stat.S_ISDIR(info.st_mode)
            if not (is_dir or stat.S_ISREG(info.st_mode)):
                continue
            size, mtime_ns, truncated = (
                _directory(resolved, info.st_mtime_ns)
                if is_dir
                else (info.st_size, info.st_mtime_ns, False)
            )
            mtime = datetime.fromtimestamp(mtime_ns / 1e9, UTC).isoformat()
        except (OSError, ValueError, RuntimeError, OverflowError):
            continue  # missing or inaccessible paths are optional metadata
        absolute = str(resolved)
        file: dict[str, object] = {
            "key": _text(key),
            "path": _text(value),
            "resolved": _text(absolute),
            "base": base,
            "size": size,
            "mtime": mtime,
        }
        if truncated or max(len(key), len(value), len(absolute)) > MAX_TEXT:
            file["truncated"] = True
        return file
    return None


def snapshot_arguments(kwargs: dict) -> PolicyArguments:
    """Keep the passed values and candidate paths before calling the factory."""
    strings: list[tuple[str, str]] = []

    def observe(key: str, value: str) -> None:
        strings.append((key, value))

    values, truncated = _json_copy(kwargs, observe)
    return PolicyArguments(values, strings, truncated)


def local_policy(
    factory: str,
    kwargs: PolicyArguments,
    source: dict[str, str],
    robot_dir: str,
) -> dict[str, object]:
    """Record the effective arguments and any files they refer to at load time."""
    files: list[dict[str, object]] = []
    truncated = kwargs.truncated
    try:
        cwd = Path.cwd()
    except OSError:
        cwd = None
    robot = Path(robot_dir) if robot_dir else None

    for key, value in kwargs.strings:
        if len(files) == MAX_FILES:
            truncated = True
            break
        if (file := _file(key, value, cwd, robot)) is not None:
            files.append(file)

    result: dict[str, object] = {
        "backend": "local",
        "factory": factory,
        "kwargs": kwargs.values,
        "source": source,
        "files": files,
    }
    if truncated:
        result["truncated"] = True
    return result


def describe_policy(policy: object) -> dict[str, object]:
    """Call an optional describe() once, retaining errors as metadata."""
    try:
        describe = getattr(policy, "describe", None)
        if not callable(describe):
            return {}
        value = describe()
        if not isinstance(value, dict):
            raise TypeError("describe() must return a dict")
        description, truncated = _json_copy(value)
    except Exception as exc:  # noqa: BLE001 - a description never prevents load
        return {"describe_error": description_error(exc)}
    return {"describe": description, **({"truncated": True} if truncated else {})}


def description_error(error: Exception) -> str:
    try:
        message = str(error)
    except Exception:  # noqa: BLE001 - the custom exception may have a broken __str__
        message = _repr(error)
    return _text(f"{type(error).__name__}: {message}")
