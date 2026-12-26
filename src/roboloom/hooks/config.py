"""Validate YAML limits before loading hooks, then validate their declarations."""

from __future__ import annotations

import inspect
import logging
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from ..core.checks import positive, unknown_keys
from ..core.registry import load_reference
from ..errors import ConfigError
from .link import COMMANDS, HookLink
from .types import HOOKS_API, Hook, HookSpec, Requirements

log = logging.getLogger(__name__)
ON_ERROR = {
    "fail": "fail the episode",
    "hold": "hold written entries",
    "pass": "pass input",
}
SOURCES = {"policy", "teleop"}
KEYS = (
    "factory",
    "from",
    "kwargs",
    "writes",
    "sources",
    "on_error",
    "budget_ms",
    "name",
    "record",
    "requests",
)
# of the episode hooks (`hooks:` of the configuration), which get events and no commands
EPISODE_KEYS = ("factory", "kwargs", "name", "check_start", "timeout_s", "requests")
CHECK_TIMEOUT_S = 5.0
RECORD_DTYPES = ("float32", "int64")
MAX_RECORDED = 16  # as many as `StepContext.note` takes
VALID = "valid"  # the column next to a hook's declared ones
NOTE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
RECORD_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _names(raw: object, where: str, allowed: set[str] | None = None) -> tuple[str, ...]:
    if not isinstance(raw, (list, tuple)) or not all(isinstance(x, str) for x in raw):
        raise ConfigError(f"{where}: expected a list of names")
    if len(set(raw)) != len(raw) or (allowed is not None and not set(raw) <= allowed):
        raise ConfigError(
            f"{where}: names must be unique and from {sorted(allowed or [])}"
        )
    return tuple(raw)


def _requests(raw: object, where: str) -> tuple[str, ...]:
    return _names(raw, f"{where}.requests", set(COMMANDS))


def refuse_teleop_sync(requests: Sequence[str], where: str) -> None:
    """A hook may not start a takeover in which the leader moves by its motors: nobody at
    the leader would have asked for that."""
    if "teleop" in requests:
        raise ConfigError(
            f"{where}: requests: [teleop] is not available with teleop_sync, which moves "
            "the leader at a takeover: only the operator starts one there. Tell the "
            "operator with notify instead, or ask for stop"
        )


def _error(raw: object, where: str) -> None:
    if not isinstance(raw, str) or raw not in ON_ERROR:
        raise ConfigError(f"{where}: expected one of {', '.join(ON_ERROR)}")


def _budget(raw: object, where: str) -> float:
    try:
        return positive(raw, where)
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc


def record_column(hook: str, note: str) -> str:
    """The dataset column of a note declared in `hooks[].record`."""
    return f"hook.{hook}.{note}"


def _record(raw: object, name: str | None, where: str) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise ConfigError(
            f"{where}.record: expected a mapping of a note's name to its dtype"
        )
    for note, dtype in raw.items():
        if not isinstance(note, str) or not NOTE.fullmatch(note) or note == VALID:
            raise ConfigError(
                f"{where}.record: {note!r}: expected letters, digits and _ (no digit "
                f"first), at most 64, and not {VALID}, which roboloom adds"
            )
        if dtype not in RECORD_DTYPES:
            raise ConfigError(
                f"{where}.record.{note}: expected {' or '.join(RECORD_DTYPES)}"
            )
    if len(raw) > MAX_RECORDED:
        raise ConfigError(f"{where}.record: at most {MAX_RECORDED} notes")
    if raw and (name is None or not RECORD_NAME.fullmatch(name)):
        raise ConfigError(
            f"{where}.record needs a name: for the hook, of letters, digits, _ and -: "
            f"its columns are {record_column('<name>', '<note>')}"
        )
    return dict(raw)


@dataclass(frozen=True)
class HookEntry:
    factory: str | None = None
    kwargs: dict | None = None
    writes: tuple[str, ...] = ()
    sources: tuple[str, ...] | None = None
    on_error: str | None = None
    budget_ms: float | None = None
    name: str | None = None
    record: Mapping[str, str] = field(default_factory=dict)  # note -> dtype
    requests: tuple[str, ...] = ()  # what it may ask the session for


def parse_hooks(
    raw: object,
    names: Sequence[str],
    *,
    teleop: bool = False,
    backend: str = "process",
    teleop_sync: bool = False,
) -> tuple[HookEntry, ...]:
    """Parse a policy node's hooks without importing factories or the policy."""
    if not isinstance(raw, list):
        raise ConfigError("hooks: expected a list")
    out: list[HookEntry] = []
    policy_seen = False
    recording: dict[str, int] = {}
    for i, entry in enumerate(raw):
        where = f"hooks[{i}]"
        if not isinstance(entry, dict):
            raise ConfigError(f"{where}: expected a mapping")
        unknown_keys(entry, KEYS, where)
        if ("factory" in entry) == ("from" in entry):
            raise ConfigError(f"{where}: exactly one of factory or from is required")
        factory = entry.get("factory")
        if "from" in entry:
            if entry["from"] != "policy" or policy_seen:
                raise ConfigError(f"{where}: from: policy is allowed at most once")
            policy_seen = True
            if "kwargs" in entry:
                raise ConfigError(f"{where}: kwargs requires a factory")
        elif not isinstance(factory, str) or ":" not in factory:
            raise ConfigError(f"{where}.factory: expected module:callable")
        if not isinstance(entry.get("kwargs", {}), dict):
            raise ConfigError(f"{where}.kwargs: expected a mapping")
        writes = _names(entry.get("writes", []), f"{where}.writes", set(names))
        sources = (
            _names(entry["sources"], f"{where}.sources", SOURCES)
            if "sources" in entry
            else None
        )
        if sources is not None and "teleop" in sources and not teleop:
            raise ConfigError(f"{where}: sources: [teleop] requires teleop:")
        if factory is None and writes and backend == "server":
            raise ConfigError(
                f"{where}: from: policy with writes requires backend: process"
            )
        if "on_error" in entry:
            _error(entry["on_error"], f"{where}.on_error")
        budget = (
            _budget(entry["budget_ms"], f"{where}.budget_ms")
            if "budget_ms" in entry
            else None
        )
        name = entry.get("name")
        if name is not None and (not isinstance(name, str) or not name):
            raise ConfigError(f"{where}.name: expected nonempty text")
        record = _record(entry.get("record", {}), name, where)
        if record:
            assert name is not None  # checked by _record
            if factory is None and backend == "server":
                raise ConfigError(
                    f"{where}: from: policy with record requires backend: process"
                )
            if name in recording:
                raise ConfigError(
                    f"{where}.name: {name!r} is the name of hooks[{recording[name]}] "
                    "too, and both record notes; their columns need names of their own"
                )
            recording[name] = i
        requests = _requests(entry.get("requests", []), where)
        if requests and factory is None and backend == "server":
            raise ConfigError(
                f"{where}: from: policy with requests requires backend: process"
            )
        if "teleop" in requests and not teleop:
            raise ConfigError(f"{where}: requests: [teleop] requires teleop:")
        if teleop_sync:
            refuse_teleop_sync(requests, where)
        out.append(
            HookEntry(
                factory,
                entry.get("kwargs"),
                writes,
                sources,
                entry.get("on_error"),
                budget,
                name,
                record,
                requests,
            )
        )
    return tuple(out)


def parse_episode_hooks(raw: object, where: str) -> list[dict[str, Any]]:
    """The episode hooks of a configuration as plain data, with their defaults. No factory
    is imported."""
    if not isinstance(raw, list):
        raise ConfigError(f"{where}: hooks: expected a list")
    out: list[dict[str, Any]] = []
    for i, entry in enumerate(raw):
        at = f"{where}: hooks[{i}]"
        if not isinstance(entry, dict):
            raise ConfigError(f"{at}: expected a mapping")
        if others := [k for k in KEYS if k in entry and k not in EPISODE_KEYS]:
            raise ConfigError(
                f"{at}: {', '.join(others)}: only for the hooks: of a policy controller; "
                "the hooks here get the events of an episode, not its commands"
            )
        unknown_keys(entry, EPISODE_KEYS, at)
        factory = entry.get("factory")
        if not isinstance(factory, str) or ":" not in factory:
            raise ConfigError(f"{at}.factory: expected module:callable")
        kwargs = entry.get("kwargs", {})
        if not isinstance(kwargs, dict):
            raise ConfigError(f"{at}.kwargs: expected a mapping")
        name = entry.get("name")
        if name is not None and (not isinstance(name, str) or not name):
            raise ConfigError(f"{at}.name: expected nonempty text")
        if name is not None and name in [hook["name"] for hook in out]:
            raise ConfigError(f"{at}.name: {name!r} is the name of another hook, too")
        check = entry.get("check_start", False)
        if not isinstance(check, bool):
            raise ConfigError(f"{at}.check_start: expected true or false")
        if "timeout_s" in entry and not check:
            raise ConfigError(f"{at}.timeout_s: needs check_start: true")
        out.append(
            {
                "factory": factory,
                "kwargs": kwargs,
                "name": name,
                "check_start": check,
                "timeout_s": _budget(
                    entry.get("timeout_s", CHECK_TIMEOUT_S), f"{at}.timeout_s"
                ),
                "requests": list(_requests(entry.get("requests", []), at)),
            }
        )
    return out


def check_timeout_s(hooks: Sequence[Mapping[str, Any]] | None) -> float:
    """The longest a start waits for the hooks that check it; 0 when none does."""
    return max((h["timeout_s"] for h in hooks or () if h["check_start"]), default=0.0)


@dataclass(frozen=True)
class BoundHook:
    hook: object
    name: str
    requirements: Requirements
    record: Mapping[str, str] = field(default_factory=dict)  # note -> dtype
    link: HookLink | None = None


def _steps(hook: object) -> bool:
    return callable(getattr(hook, "step", None))


Connect = Callable[[str, Sequence[str]], HookLink]  # a hook's name, its `requests`


def _keeps_link(hook: object, name: str) -> bool:
    """Whether a `Hook` uses the name `link` for something of its own. That stays, so the
    hook is not connected. One that is built again has the HookLink of the last time."""
    if not isinstance(hook, Hook) or isinstance(
        inspect.getattr_static(hook, "link"), HookLink
    ):
        return False
    log.warning(
        "hook %s: it has a `link` of its own, so roboloom does not call its connect and "
        "it gets no HookLink. link and connect are reserved names of Hook; rename the "
        "hook's to use self.link.notify, request or record",
        name,
    )
    return True


def _check_requests(hook: str, wanted: Sequence[str], allowed: Sequence[str]) -> None:
    _names(wanted, f"hook {hook}: requests", set(COMMANDS))
    if missing := [command for command in wanted if command not in allowed]:
        raise ConfigError(
            f"hook {hook}: it asks for {', '.join(missing)}, which its entry in the YAML "
            f"does not allow; add requests: [{', '.join(wanted)}] there"
        )


def build_episode_hooks(
    entries: Sequence[Mapping[str, Any]],
    spec: HookSpec,
    connect: Connect,
    search: Sequence[str] = (),
) -> list[BoundHook]:
    """Build the hooks of `parse_episode_hooks`, in order. `connect` makes a hook's link."""
    result: list[BoundHook] = []
    built: list[object] = []
    try:
        for i, entry in enumerate(entries):
            hook = load_reference(entry["factory"], search, "hook")(**entry["kwargs"])
            built.append(hook)
            name = entry["name"] or f"{type(hook).__name__}:{i}"
            if _steps(hook):  # it would never be called
                raise ConfigError(
                    f"hook {name}: it has a step, which only the hooks: of a policy "
                    "controller run; the hooks of the configuration get events"
                )
            read = getattr(hook, "requirements", None)
            req = read() if callable(read) else Requirements()
            if not isinstance(req, Requirements):
                raise ConfigError(
                    f"hook {name}: requirements() must return Requirements"
                )
            if req.api != HOOKS_API or req.observe or req.writes:
                raise ConfigError(
                    f"hook {name}: requires {req}; an episode hook gets API {HOOKS_API} "
                    "and neither observations nor commands"
                )
            allowed = entry.get("requests", ())
            _check_requests(name, req.requests, allowed)
            asked = callable(getattr(hook, "check_start", None))
            if entry["check_start"] and not asked:
                raise ConfigError(f"hook {name}: check_start: true, but it has none")
            if asked and not entry["check_start"]:
                log.warning(
                    "hook %s: its check_start is not asked, because the YAML does not "
                    "say check_start: true",
                    name,
                )
            link = connect(name, allowed)
            for method, argument in (("connect", link), ("bind", spec)):
                if method == "connect" and _keeps_link(hook, name):
                    continue
                if callable(call := getattr(hook, method, None)):
                    call(argument)
            result.append(BoundHook(hook, name, req, link=link))
        if len({id(hook) for hook in built}) != len(built):
            raise ConfigError("each hook instance may occur only once")
    except BaseException:
        _close_all(built)
        raise
    return result


def _close_all(hooks: Iterable[object]) -> None:
    """Close the hooks of a chain that is not used."""
    for hook in hooks:
        close = getattr(hook, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                log.exception("hook close raised after load refusal")


def build_hooks(
    entries: Sequence[HookEntry],
    policy_hooks: Sequence[object],
    spec: HookSpec,
    search: Sequence[str] = (),
    connect: Connect | None = None,
) -> list[BoundHook]:
    """Build and bind hooks in YAML order, checking every write claim. `connect` makes a
    hook's link; without it what the hooks send goes nowhere."""
    pending: list[tuple[object, HookEntry | None]] = []
    owned = {id(h): h for h in policy_hooks}
    result: list[BoundHook] = []
    try:
        if not any(e.factory is None for e in entries):
            pending.extend((h, None) for h in policy_hooks)
        for yaml_entry in entries:
            if yaml_entry.factory is None:
                pending.extend((h, yaml_entry) for h in policy_hooks)
            else:
                factory = load_reference(yaml_entry.factory, search, "hook")
                hook = factory(**(yaml_entry.kwargs or {}))
                owned[id(hook)] = hook
                pending.append((hook, yaml_entry))
        if len({id(h) for h, _ in pending}) != len(pending):
            raise ConfigError("each hook instance may occur only once in the chain")
        for yaml_entry in entries:
            count = sum(e is yaml_entry and _steps(h) for h, e in pending)
            if yaml_entry.record and count != 1:
                raise ConfigError(
                    f"hook {yaml_entry.name}: record needs one hook with a step, not "
                    f"{count}: a step notes the values"
                )
        declarations: list[Requirements] = []
        for hook, _ in pending:
            read = getattr(hook, "requirements", None)
            req = read() if callable(read) else Requirements()
            if not isinstance(req, Requirements):
                raise ConfigError("hook requirements() must return Requirements")
            if (
                isinstance(req.api, bool)
                or not isinstance(req.api, int)
                or not 1 <= req.api <= HOOKS_API
            ):
                raise ConfigError(
                    f"hook requires API {req.api}; node offers {HOOKS_API}"
                )
            _names(req.observe, "hook observe", set(spec.observation))
            _names(req.writes, "hook writes", set(spec.names))
            _names(req.sources, "hook sources", SOURCES)
            if req.on_error is not None:
                _error(req.on_error, "hook on_error")
            if req.budget_ms is not None:
                _budget(req.budget_ms, "hook budget_ms")
            _names(req.requests, "hook requests", set(COMMANDS))
            declarations.append(req)
        missing = tuple(
            dict.fromkeys(
                name
                for (_, entry), req in zip(pending, declarations, strict=True)
                if entry is None
                for name in req.writes
            )
        )
        asking = tuple(
            dict.fromkeys(
                command
                for (_, entry), req in zip(pending, declarations, strict=True)
                if entry is None
                for command in req.requests
            )
        )
        if missing or asking:
            raise ConfigError(
                f"policy hooks that {'write' if missing else 'ask for something'} require "
                "these exact YAML lines under hooks:\n- from: policy"
                + (f"\n  writes: [{', '.join(missing)}]" if missing else "")
                + (f"\n  requests: [{', '.join(asking)}]" if asking else "")
            )
        for i, ((hook, entry), req) in enumerate(
            zip(pending, declarations, strict=True)
        ):
            if entry is not None and not set(req.writes) <= set(entry.writes):
                raise ConfigError(
                    f"hook writes {req.writes} exceed YAML writes {entry.writes}"
                )
            sources = (
                entry.sources if entry and entry.sources is not None else req.sources
            )
            if not set(sources) <= set(spec.sources):
                raise ConfigError(
                    "hook sources include teleop but this node has no teleop:"
                )
            if not set(sources) <= set(req.sources):
                raise ConfigError("hook sources may only narrow requirements.sources")
            on_error = (
                (entry.on_error if entry else None)
                or req.on_error
                or ("fail" if req.writes else "pass")
            )
            _error(on_error, "hook on_error")
            budget = (
                entry.budget_ms
                if entry and entry.budget_ms is not None
                else req.budget_ms
            )
            req = replace(req, sources=sources, on_error=on_error, budget_ms=budget)
            name = entry.name if entry and entry.name else f"{type(hook).__name__}:{i}"
            allowed = entry.requests if entry else ()
            _check_requests(name, req.requests, allowed)
            link = (
                HookLink(name, None, allowed)
                if connect is None
                else connect(name, allowed)
            )
            # not of another class, whose `connect` may be something of its own
            if isinstance(hook, Hook) and not _keeps_link(hook, name):
                hook.connect(link)
            bind = getattr(hook, "bind", None)
            if callable(bind):
                bind(spec)
            record = entry.record if entry and _steps(hook) else {}
            result.append(BoundHook(hook, name, req, record, link))
    except BaseException:
        _close_all(owned.values())
        raise
    return result
