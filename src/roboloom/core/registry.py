"""Config `type` -> class lookup. Modules load on first use, so device SDKs stay optional.

A `type` is a built-in name (`rakuda2_follower`) or a reference `module:Class` to a
class of your own: of an installed package, or of a module next to the configuration
(`.roboloom/<robot>/my_robot.py` -> `type: my_robot:MyFollower`). Every node is a
process of its own that loads the configuration again, so a class is found by its
reference, never by registering it in one process.
"""

from __future__ import annotations

import importlib
import sys
import traceback
from collections.abc import Sequence
from importlib import import_module, invalidate_caches
from itertools import accumulate
from typing import Any

from ..errors import ConfigError


def load_reference(reference: str, search: Sequence[str] = (), what: str = "") -> Any:
    """The object `module:attribute` names. `search`: directories to import from after
    the installed packages (appended to `sys.path`, so a local file never shadows an
    installed module). The error tells a module that is not there, and where it was
    looked for, from one that is there and fails to import."""
    module, _, attribute = reference.partition(":")
    label = f"{what} {reference!r}".strip()
    if not module or not attribute:
        raise ConfigError(f"{label}: expected 'module:attribute'")
    added = [d for d in search if d and d not in sys.path]
    if added:
        sys.path.extend(added)
        invalidate_caches()
    try:
        loaded = import_module(module)
    except (ImportError, AttributeError) as exc:
        raise ConfigError(f"{label}: {_why(module, exc, search)}") from exc
    try:
        return getattr(loaded, attribute)
    except (ImportError, AttributeError) as exc:  # a lazy module imports only now
        raise ConfigError(f"{label}: {exc}") from exc


def _why(module: str, exc: ImportError | AttributeError, search: Sequence[str]) -> str:
    """Why importing `module` raised `exc`, and what to do about it."""
    missing = exc.name if isinstance(exc, ModuleNotFoundError) else None
    if not missing or not f"{module}.".startswith(f"{missing}."):
        # the part that failed: a package that did not import hides what is in it
        names = accumulate(module.split("."), "{}.{}".format)
        found = next((name for name in names if name not in sys.modules), module)
        return (
            f"{found} was found, but importing it failed: {type(exc).__name__}: "
            f"{exc}{_raised_at(exc)}"
        )
    package = missing.rpartition(".")[0]
    if package:
        paths = list(getattr(sys.modules.get(package), "__path__", ()))
        return f"{exc}" + (f"; {package} was found at {paths[0]}" if paths else "")
    dirs = " or ".join(dict.fromkeys(d for d in search if d))
    name = f"{module}.py" if module == missing else f"{missing}/"
    return (
        f"{exc}. Searched: the installed packages"
        + (f", PYTHONPATH and {dirs}" if dirs else " and PYTHONPATH")
        + "; the directory the command ran in is searched only when PYTHONPATH has it. "
        + (
            f"Put {name} in {dirs}, or install its package"
            if dirs
            else "Install its package, or put its directory on PYTHONPATH"
        )
    )


def _raised_at(exc: BaseException) -> str:
    """Where the import failed, as ` (file:line)`; empty when no Python code did."""
    skipped = (__file__, importlib.__file__)
    places = [
        f" ({frame.f_code.co_filename}:{line})"
        for frame, line in traceback.walk_tb(exc.__traceback__)
        if frame.f_code.co_filename not in skipped
        and not frame.f_code.co_filename.startswith("<frozen ")
    ]
    return places[-1] if places else ""


class Registry[T]:
    def __init__(self, kind: str, entries: dict[str, str], base: type | None = None):
        self.kind = kind
        self._entries = dict(entries)  # type name -> "module:attribute"
        self.base = base  # what a `module:Class` type must subclass

    def register(self, type_name: str, target: str) -> None:
        if type_name in self._entries:
            raise ValueError(f"{self.kind} type {type_name!r} already registered")
        self._entries[type_name] = target

    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._entries))

    def get(self, type_name: object, search: Sequence[str] = ()) -> type[T]:
        """The class of a built-in type name, or of a `module:Class` reference (see
        `load_reference` for `search`)."""
        if isinstance(type_name, str) and ":" in type_name:
            cls = load_reference(type_name, search, f"{self.kind} type")
            if not isinstance(cls, type) or (
                self.base is not None and not issubclass(cls, self.base)
            ):
                wanted = self.base.__name__ if self.base is not None else "class"
                raise ConfigError(
                    f"{self.kind} type {type_name!r} is not a {wanted} subclass"
                )
            return cls
        if not isinstance(type_name, str) or type_name not in self._entries:
            raise ValueError(
                f"unsupported {self.kind} type {type_name!r}; expected one of "
                f"{', '.join(self.names())}, or module:Class for a class of your own"
            )
        module, _, attribute = self._entries[type_name].partition(":")
        return getattr(import_module(module), attribute)
