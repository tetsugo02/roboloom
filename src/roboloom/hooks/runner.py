"""Synchronous steps, per-hook ordered event workers and write enforcement."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from queue import Queue
from typing import Any

import numpy as np

from .config import BoundHook, record_column
from .events import BARRIERS, EPISODE_EVENTS, EpisodeEnded, EpisodeStarted, Event
from .types import Requirements, Scalar, StepContext

log = logging.getLogger(__name__)
START_TIMEOUT_S = 60.0
DRAIN_TIMEOUT_S = 60.0
MAX_ERROR_CHARS = 256  # of an error's text in the status
MAX_FLOAT32 = float(np.finfo(np.float32).max)
MAX_TRACEBACKS = 10  # distinct step errors logged with one, per hook and episode


class HookError(RuntimeError):
    """A hook with on_error: fail refused a control period or barrier."""


@dataclass
class HookStats:
    ms: float = 0.0
    max_ms: float = 0.0
    errors: int = 0
    over: int = 0
    changed: int = 0
    notes: dict[str, Scalar] = field(default_factory=dict)
    last_error: str = ""

    def count_error(self, error: BaseException) -> None:
        """Every error of a hook, of a step or an event, goes through here."""
        self.errors += 1
        self.last_error = _error_text(error)

    def summary(self) -> dict[str, Any]:
        """What the status, an episode's record and `check_policy` say of the hook."""
        return {
            "changed": self.changed,
            "errors": self.errors,
            "over": self.over,
            "max_ms": round(self.max_ms, 3),
            "last_error": self.last_error,
            "notes": dict(self.notes),
        }


def _refusal(answer: object) -> str:
    """What `check_start` returned, as text; empty when the episode may start."""
    if answer is None:
        return ""
    if not isinstance(answer, str) or not answer.strip():
        raise TypeError(
            f"check_start must return None (start) or a reason (text), not {answer!r}"
        )
    return " ".join(answer.split())


def _error_text(error: BaseException) -> str:
    try:
        text = str(error)
    except Exception:  # noqa: BLE001 - a broken __str__ must not end the hook's thread
        text = "(no text)"
    return f"{type(error).__name__}: {text}".splitlines()[0][:MAX_ERROR_CHARS]


def _budget_ms(requirements: Requirements, rate_hz: float) -> float:
    """The hook's `budget_ms`; by default half an action period."""
    budget = requirements.budget_ms
    return 500.0 / rate_hz if budget is None else budget


def _recorded(value: Scalar, dtype: str) -> float | int | None:
    """A note as its column takes it; None when it does not fit."""
    if dtype == "int64":
        whole = isinstance(value, int) and -(2**63) <= value < 2**63
        return int(value) if whole else None  # type: ignore[arg-type]
    if not isinstance(value, (int, float)) or abs(value) > MAX_FLOAT32:
        return None
    return float(value)


@dataclass
class _Delivery:
    event: Event
    stats: HookStats  # of the episode the event belongs to: it may be handled later
    settle: Callable[[], None] | None = None
    ask: bool = False  # call check_start instead, and keep its answer
    refusal: str = ""  # why the hook says no; empty: it does not
    done: threading.Event = field(default_factory=threading.Event)


class _Entry:
    def __init__(self, bound: BoundHook):
        self.bound = bound
        self.lock = threading.Lock()
        self.stats = HookStats()
        self.pending: Exception | None = None
        self.traced: set[str] = set()  # step errors this episode logged in full
        self.queue: Queue[_Delivery | None] = Queue()
        self.put_count = self.done_count = 0  # events; each has one writing thread
        self.thread: threading.Thread | None = None
        if any(
            callable(getattr(bound.hook, name, None))
            for name in ("on_event", "check_start")
        ):
            self.thread = threading.Thread(
                target=self._work, daemon=True, name=f"hook-{bound.name}"
            )
            self.thread.start()

    def put(
        self,
        event: Event,
        *,
        settle: Callable[[], None] | None = None,
        ask: bool = False,
    ) -> _Delivery:
        delivery = _Delivery(event, self.stats, settle, ask)
        self.put_count += 1
        self.queue.put(delivery)
        return delivery

    @property
    def queued(self) -> int:
        """The events not handled yet, with the one being handled."""
        return self.put_count - self.done_count

    def _handle(self, delivery: _Delivery) -> None:
        event = delivery.event
        hook: Any = self.bound.hook
        if self.bound.link is not None and event.kind in EPISODE_EVENTS:
            self.bound.link.handling(event)
        if delivery.ask:
            delivery.refusal = _refusal(hook.check_start(event))
            return
        handler = getattr(hook, "on_event", None)
        if callable(handler):
            handler(event)

    def _close(self) -> None:
        close = getattr(self.bound.hook, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                log.exception("hook %s close raised", self.bound.name)

    def _work(self) -> None:
        try:
            while (delivery := self.queue.get()) is not None:
                try:
                    if delivery.settle is not None:
                        delivery.settle()
                    with self.lock:
                        self._handle(delivery)
                except BaseException as exc:  # counted, never raised: also what is
                    # no Exception, like asyncio.CancelledError or SystemExit
                    delivery.stats.count_error(exc)
                    delivery.refusal = delivery.stats.last_error
                    log.exception(
                        "hook %s event %s raised", self.bound.name, delivery.event.kind
                    )
                finally:
                    self.done_count += 1
                    delivery.done.set()
        finally:
            with self.lock:
                self._close()

    def new_error(self, error: Exception) -> bool:
        """Whether to log the traceback: a step can fail the same way every period."""
        text = _error_text(error)
        if text in self.traced or len(self.traced) >= MAX_TRACEBACKS:
            return False
        self.traced.add(text)
        return True


class HookChain:
    """Run bound hooks in order; step and event methods of one hook never overlap.

    ``start_timeout_s`` is injectable for tests. Event errors are logged and counted; a
    barrier timeout uses on_error. No synchronous step can be interrupted by a time budget.
    """

    def __init__(
        self,
        hooks: Sequence[BoundHook] = (),
        *,
        start_timeout_s: float = START_TIMEOUT_S,
    ):
        self.entries = [_Entry(h) for h in hooks]
        self.start_timeout_s = start_timeout_s
        self.filtered = 0
        self.ms = self.max_ms = 0.0
        # dataset column -> value: the declared notes since the caller cleared it
        self.recorded: dict[str, float | int] = {}
        self.closed = False
        owners: dict[str, str] = {}
        for h in hooks:
            for name in h.requirements.writes:
                if name in owners:
                    log.warning(
                        "hook writes overlap at %s: %s then %s (later wins)",
                        name,
                        owners[name],
                        h.name,
                    )
                owners[name] = h.name

    @property
    def observe(self) -> tuple[str, ...]:
        return tuple(
            dict.fromkeys(k for e in self.entries for k in e.bound.requirements.observe)
        )

    def reset_stats(self) -> None:
        self.filtered = 0
        self.ms = self.max_ms = 0.0
        self.recorded.clear()
        for entry in self.entries:
            entry.stats = HookStats()
            entry.pending = None
            entry.traced.clear()

    @staticmethod
    def _error_value(
        entry: _Entry, action: np.ndarray, ctx: StepContext, error: Exception
    ) -> np.ndarray:
        """The single decision point for refused/failed entries (future fallback seam)."""
        mode = entry.bound.requirements.on_error
        if mode == "fail":
            raise HookError(f"hook {entry.bound.name}: {error}") from error
        output = action.copy()
        if mode == "hold":
            output[ctx.writable_mask] = ctx.held[ctx.writable_mask]
        return output

    def _keep(self, entry: _Entry, noted: Mapping[str, Scalar]) -> None:
        """Keep what a step noted for its columns. A value that does not fit counts as an
        error of the hook, but the hook has decided: the action stays."""
        for note, dtype in entry.bound.record.items():
            value = noted.get(note)
            if value is None:
                continue
            kept = _recorded(value, dtype)
            if kept is None:
                error = ValueError(f"record.{note}: expected {dtype}, not {value!r}")
                entry.stats.count_error(error)
                if entry.new_error(error):
                    log.warning("hook %s: %s", entry.bound.name, error)
            else:
                self.recorded[record_column(entry.bound.name, note)] = kept

    def run(self, action: np.ndarray, ctx: StepContext) -> np.ndarray:
        """One period. Each hook sees the preceding output and only its observation."""
        chosen = np.asarray(action, dtype=np.float64)
        if chosen.shape != (len(ctx.names),) or not np.isfinite(chosen).all():
            raise HookError("hook chain requires a finite complete action")
        out = chosen.copy()
        total = 0.0
        for entry in self.entries:
            bound = entry.bound
            step = getattr(bound.hook, "step", None)
            if not callable(step) or ctx.source not in bound.requirements.sources:
                continue
            noted: dict[str, Scalar] = {}
            context = ctx.for_hook(
                bound.requirements, entry.stats.notes, noted, bound.link
            )
            before = out.copy()
            t0 = time.perf_counter()
            acquired = False
            pending, entry.pending = entry.pending, None
            try:
                if pending is not None:
                    raise pending
                acquired = entry.lock.acquire(blocking=False)
                if not acquired:
                    raise TimeoutError("previous event is still running")
                result = step(out.copy(), context)
                if result is None:
                    result = before
                after = np.asarray(result, dtype=np.float64)
                if after.shape != before.shape or not np.isfinite(after).all():
                    raise ValueError(
                        f"expected finite action shape {before.shape}; got {after.shape}"
                    )
                mask = ~context.writable_mask
                if after[mask].tobytes() != before[mask].tobytes():
                    raise ValueError("changed entries outside declared writes")
                out = after.copy()
            except Exception as exc:  # hook failures use on_error
                if pending is None:
                    entry.stats.count_error(exc)
                # with `fail` the traceback is in the HookError, which the caller logs
                full = bound.requirements.on_error != "fail" and entry.new_error(exc)
                log.warning("hook %s step error: %s", bound.name, exc, exc_info=full)
                out = self._error_value(entry, before, context, exc)
            finally:
                if acquired:
                    entry.lock.release()
                ms = (time.perf_counter() - t0) * 1000
                total += ms
                self.ms = total
                self.max_ms = max(total, self.max_ms)
                entry.stats.ms = ms
                entry.stats.max_ms = max(ms, entry.stats.max_ms)
                budget = _budget_ms(bound.requirements, ctx.rate_hz)
                if ms > budget:
                    entry.stats.over += 1
                    log.warning(
                        "hook %s over budget: %.3f ms > %.3f ms", bound.name, ms, budget
                    )
            entry.stats.changed += int(bool(np.any(out != before)))
            self._keep(entry, noted)
        self.ms = total
        self.max_ms = max(total, self.max_ms)
        self.filtered += int(bool(np.any(out != chosen)))
        return out

    def emit(
        self,
        event: Event,
        *,
        rate_hz: float = 1.0,
        settle: Callable[[], None] | None = None,
    ) -> None:
        """Queue for every event hook; barriers wait only for hooks with a step: for each up
        to 10 times its `budget_ms`, counted for all of them from the same moment."""
        deliveries: list[tuple[_Entry, _Delivery]] = []
        for entry in self.entries:
            link = entry.bound.link
            if link is not None and isinstance(event, EpisodeStarted):
                link.started(event.episode_id)
            if entry.thread is not None:
                delivery = entry.put(
                    event, settle=settle if isinstance(event, EpisodeEnded) else None
                )
                deliveries.append((entry, delivery))
            elif link is not None and event.kind in EPISODE_EVENTS:
                link.handling(event)
        waiting = [
            (entry, delivery)
            for entry, delivery in deliveries
            if event.kind in BARRIERS
            and callable(getattr(entry.bound.hook, "step", None))
        ]
        start = time.monotonic()  # they work at the same time, each on its thread
        for entry, delivery in waiting:
            timeout = (
                self.start_timeout_s
                if event.kind == "episode_started"
                else 10 * _budget_ms(entry.bound.requirements, rate_hz) / 1000
            )
            if not delivery.done.wait(max(0.0, start + timeout - time.monotonic())):
                error = TimeoutError(
                    f"{event.kind} barrier timed out after {timeout:g} s"
                )
                entry.stats.count_error(error)
                log.warning("hook %s: %s", entry.bound.name, error)
                if event.kind == "episode_started":
                    raise HookError(f"hook {entry.bound.name}: {error}")
                # A pending hold/pass is applied at the next period, never concurrently.
                entry.pending = error
                if entry.bound.requirements.on_error == "fail":
                    raise HookError(f"hook {entry.bound.name}: {error}")

    def summaries(self) -> dict[str, dict[str, Any]]:
        """Per hook, by name in the order they run; a name used again gets its index."""
        out: dict[str, dict[str, Any]] = {}
        for i, entry in enumerate(self.entries):
            name = entry.bound.name
            while name in out:
                name += f":{i}"
            out[name] = entry.stats.summary()
        return out

    def status(self) -> dict[str, Any]:
        return {
            "hook_ms": round(self.ms, 3),
            "hook_max_ms": round(self.max_ms, 3),
            "hook_errors": sum(e.stats.errors for e in self.entries),
            "hook_error": "; ".join(  # the last one of each hook that had any
                f"{e.bound.name}: {e.stats.last_error}"
                for e in self.entries
                if e.stats.last_error
            ),
            "hook_over": sum(e.stats.over for e in self.entries),
            "filtered": self.filtered,
            "hooks": self.summaries(),
        }

    def log_stats(self) -> None:
        for entry in self.entries:
            log.info("hook %s episode stats: %s", entry.bound.name, asdict(entry.stats))

    def close(self, timeout: float = DRAIN_TIMEOUT_S) -> bool:
        """Drain workers, then close. On timeout the worker closes after its queue."""
        if self.closed:
            return not any(e.thread and e.thread.is_alive() for e in self.entries)
        self.closed = True
        for entry in self.entries:
            if entry.thread is not None:
                entry.queue.put(None)
            else:
                with entry.lock:
                    entry._close()
        deadline = time.monotonic() + timeout
        drained = True
        for entry in self.entries:
            if entry.thread is not None:
                entry.thread.join(max(0.0, deadline - time.monotonic()))
                if entry.thread.is_alive():
                    drained = False
                    log.warning(
                        "hook %s still draining after %g s", entry.bound.name, timeout
                    )
        return drained
