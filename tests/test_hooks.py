"""Hook declarations, write enforcement and ordered per-hook event workers."""

from __future__ import annotations

import json
import threading
import time
from dataclasses import asdict
from types import SimpleNamespace

import numpy as np
import pytest

from roboloom.errors import ConfigError
from roboloom.hooks import (
    HOOKS_API,
    ControlChanged,
    EpisodeEnded,
    EpisodeStarted,
    Hook,
    HookChain,
    HookError,
    HookSpec,
    PolicyRestarted,
    Requirements,
    StepContext,
    runner,
)
from roboloom.hooks.config import build_hooks, parse_hooks

NAMES = ("a.arm", "b.grip")
SPEC = HookSpec(
    NAMES,
    ("rad", "m"),
    ("b.grip",),
    {"observation.state": {}},
    10,
    100,
    30,
    ("policy", "teleop"),
)


class Change:
    def __init__(self, req=None, function=None):
        self.req, self.function = (
            req if req is not None else Requirements(writes=("b.grip",)),
            function,
        )
        self.contexts = []

    def requirements(self):
        return self.req

    def step(self, action, ctx):
        self.contexts.append(ctx)
        if self.function is not None:
            return self.function(action, ctx)
        action[ctx.index("b.grip")] += 2
        return action


def context(source="policy"):
    return StepContext(
        source,
        0,
        100,
        10,
        "task",
        3,
        NAMES,
        _held=lambda: np.array([10.0, 20.0]),
        _previous=lambda: np.array([9.0, 19.0]),
        _state=lambda: np.array([8.0, 18.0]),
        _hold=("b.grip",),
        _observation=lambda: {"observation.state": np.ones(2), "secret": np.zeros(1)},
    )


def chain(hooks, entries=None, **kwargs):
    entries = (
        entries if entries is not None else [{"from": "policy", "writes": list(NAMES)}]
    )
    return HookChain(
        build_hooks(parse_hooks(entries, NAMES, teleop=True), hooks, SPEC), **kwargs
    )


def test_order_overlap_and_held_entries_are_writable(caplog):
    first, second = Change(), Change(function=lambda a, ctx: a * [1, 3])
    c = chain([first, second])
    assert c.run(np.array([1.0, 2.0]), context()).tolist() == [1.0, 12.0]
    ctx = first.contexts[0]
    assert ctx.held.tolist() == [10, 20] and ctx.previous.tolist() == [9, 19]
    assert ctx.state.tolist() == [8, 18]
    assert ctx.hold_mask.tolist() == [False, True]
    assert ctx.writable_mask.tolist() == [False, True]
    assert not ctx.held.flags.writeable
    assert "overlap" in caplog.text
    assert c.filtered == 1 and all(e.stats.changed == 1 for e in c.entries)
    c.close()


@pytest.mark.parametrize(
    "mode,expected", [("hold", [1.0, 20.0]), ("pass", [1.0, 2.0]), ("fail", None)]
)
@pytest.mark.parametrize(
    "failure", ["raise", "shape", "finite", "outside", "signed_zero"]
)
def test_on_error_and_bit_identical_writes(mode, expected, failure):
    def broken(action, ctx):
        if failure == "raise":
            raise RuntimeError("broken")
        if failure == "shape":
            return action[:1]
        if failure == "finite":
            action[1] = np.nan
        if failure == "outside":
            action[0] += 1
        if failure == "signed_zero":
            action[0] = -0.0
        return action

    c = chain([Change(Requirements(writes=("b.grip",), on_error=mode), broken)])
    action = np.array([0.0 if failure == "signed_zero" else 1.0, 2.0])
    if expected is None:
        with pytest.raises(HookError):
            c.run(action, context())
    else:
        expected[0] = action[0]
        assert c.run(action, context()).tolist() == expected
    assert c.status()["hook_errors"] == 1
    c.close()


def test_defaults_and_none_mean_unchanged():
    c = chain([Change(Requirements(), lambda a, ctx: None)], entries=[])
    assert c.entries[0].bound.requirements.on_error == "pass"
    assert np.array_equal(c.run(np.array([1.0, 2.0]), context()), [1, 2])
    assert c.filtered == 0
    c.close()


def test_observation_is_restricted_lazy_and_read_only():
    called = []

    def read(action, ctx):
        assert list(ctx.observation) == ["observation.state"]
        with pytest.raises(KeyError, match="observe"):
            ctx.observation["secret"]
        with pytest.raises(ValueError):
            ctx.observation["observation.state"][0] = 7
        ctx.note(open=False, probability=0.3)

    h = Change(Requirements(observe=("observation.state",)), read)
    c = chain([h], [])
    ctx = context()
    ctx._observation = lambda: called.append(True) or {"observation.state": np.ones(2)}
    assert not called
    c.run(np.ones(2), ctx)
    assert called == [True] and c.entries[0].stats.notes["probability"] == 0.3
    with pytest.raises(ValueError, match="scalar"):
        h.contexts[0].note(large="x" * 257)
    c.close()


@pytest.mark.parametrize(
    ("entry", "match"),
    [
        ({"factory": "m:f", "from": "policy"}, None),
        ({}, None),
        ({"from": "other"}, None),
        ({"factory": "missing"}, None),
        ({"factory": "m:f", "writes": ["a.unknown"]}, None),
        ({"factory": "m:f", "writes": ["a.arm", "a.arm"]}, None),
        ({"factory": "m:f", "sources": ["other"]}, None),
        ({"factory": "m:f", "on_error": "fallback"}, None),
        ({"factory": "m:f", "on_overrun": "fail"}, None),
        ({"from": "policy", "kwargs": {}}, None),
        ({"factory": "m:f", "kwargs": []}, None),
        ({"factory": "m:f", "name": 4}, None),
        ({"factory": "m:f", "budget_ms": 0}, "positive"),
        ({"factory": "m:f", "budget_ms": -1}, "positive"),
        ({"factory": "m:f", "budget_ms": float("inf")}, "positive"),
        ({"factory": "m:f", "budget_ms": float("nan")}, "positive"),
        ({"factory": "m:f", "budget_ms": True}, "positive"),
        ({"factory": "m:f", "budget_ms": "1"}, "positive"),
    ],
)
def test_invalid_yaml(entry, match):
    with pytest.raises(ConfigError, match=match):
        parse_hooks([entry], NAMES)


def test_policy_claim_and_new_api_refused():
    with pytest.raises(ConfigError, match="exceed YAML"):
        chain([Change()], [{"from": "policy"}])
    with pytest.raises(ConfigError, match="API"):
        chain([Change(Requirements(api=HOOKS_API + 1))], [])
    with pytest.raises(ConfigError, match="at most once"):
        parse_hooks([{"from": "policy"}, {"from": "policy"}], NAMES)
    with pytest.raises(ConfigError, match="backend: process"):
        parse_hooks([{"from": "policy", "writes": ["b.grip"]}], NAMES, backend="server")
    with pytest.raises(ConfigError, match="requires teleop"):
        parse_hooks([{"factory": "m:f", "sources": ["teleop"]}], NAMES)


def test_narrowed_sources_and_budget(caplog):
    c = chain(
        [Change(Requirements(writes=("b.grip",), sources=("policy", "teleop")))],
        [
            {
                "from": "policy",
                "writes": ["b.grip"],
                "sources": ["teleop"],
                "budget_ms": 1e-12,
            }
        ],
    )
    assert c.run(np.ones(2), context()).tolist() == [1.0, 1.0]
    assert c.run(np.ones(2), context("teleop")).tolist() == [1.0, 3.0]
    assert c.entries[0].stats.over == 1 and "over budget" in caplog.text
    c.close()
    # A fast hook must not count as over budget by default (500 / rate_hz ms).
    caplog.clear()
    default_c = chain(
        [Change(Requirements(writes=("b.grip",), sources=("teleop",)))],
        [{"from": "policy", "writes": ["b.grip"]}],
    )
    default_c.run(np.ones(2), context("teleop"))
    assert default_c.entries[0].stats.over == 0 and "over budget" not in caplog.text
    default_c.close()


class Events(Hook):
    def __init__(self):
        self.seen = []
        self.block = threading.Event()
        self.entered = threading.Event()
        self.closed = False

    def requirements(self):
        return Requirements(on_error="pass", budget_ms=50)

    def on_episode_ended(self, event):
        self.entered.set()
        assert self.block.wait(2)
        self.seen.append(event.kind)

    def on_episode_started(self, event):
        self.seen.append(event.kind)

    def step(self, action, ctx):
        return None

    def close(self):
        self.closed = True


def ended():
    return EpisodeEnded("task", "stopped", "", 0, "out", 1, 4, 0, 0.0, 1, 1.0, 2.0)


def test_start_barrier_sits_behind_end_and_refuses_blocked_start():
    h = Events()
    c = chain([h], [], start_timeout_s=0.01)
    c.emit(ended())
    assert h.entered.wait(1)
    with pytest.raises(HookError, match="barrier timed out"):
        c.emit(EpisodeStarted("next", 1, "out", 3.0))
    h.block.set()
    c.emit(EpisodeStarted("retry", 1, "out", 4.0))
    assert h.seen == ["episode_ended", "episode_started", "episode_started"]
    assert c.close() and h.closed


def test_event_only_hook_never_blocks_and_close_drains():
    class EventOnly(Events):
        step = None

    h = EventOnly()
    c = chain([h], [], start_timeout_s=0.001)
    c.emit(ended())
    assert h.entered.wait(1)
    c.emit(EpisodeStarted("next", 1, None, 3.0))
    assert h.seen == []
    assert not c.close(timeout=0.001)
    assert not h.closed
    h.block.set()
    c.entries[0].thread.join(1)
    assert h.closed and h.seen == ["episode_ended", "episode_started"]


def test_no_concurrent_methods_and_barrier_timeout_uses_on_error():
    h = Events()
    h.requirements = lambda: Requirements(
        writes=("b.grip",), on_error="hold", budget_ms=0.001
    )
    c = chain([h])
    c.emit(ended())
    assert h.entered.wait(1)
    c.emit(ControlChanged("policy", "teleop", "takeover"))
    assert c.run(np.ones(2), context()).tolist() == [1.0, 20.0]
    assert c.entries[0].stats.errors == 1
    h.block.set()
    c.close()


class Waits:
    """A clock that stands still, but for the waits for a hook's event: one in `stuck` is
    never done, so the whole timeout passes."""

    def __init__(self, monkeypatch, stuck=()):
        self.now, self.timeouts, self.stuck = 0.0, [], stuck
        put = runner._Entry.put

        def put_watched(entry, *args, **kwargs):
            delivery = put(entry, *args, **kwargs)
            done = delivery.done

            def wait(timeout):
                self.timeouts.append(timeout)
                if entry.bound.hook.name not in self.stuck:
                    return done.wait(2)
                self.now += timeout
                return False

            delivery.done = SimpleNamespace(wait=wait, set=done.set)
            return delivery

        monkeypatch.setattr(runner._Entry, "put", put_watched)
        monkeypatch.setattr(runner, "time", SimpleNamespace(monotonic=lambda: self.now))


class Both(Hook):
    """Events and a step."""

    def __init__(self, name="", budget_ms=None, on_error=None):
        self.name, self.budget_ms, self.on_error = name, budget_ms, on_error

    def requirements(self):
        return Requirements(budget_ms=self.budget_ms, on_error=self.on_error)

    def step(self, action, ctx):
        return None


TAKEOVER = ControlChanged("policy", "teleop", "takeover")


@pytest.mark.parametrize("rate_hz", [5, 10, 15, 30])
@pytest.mark.parametrize("budget_ms", [None, 3.0])
def test_event_barriers_wait_for_ten_budgets(monkeypatch, rate_hz, budget_ms):
    waits = Waits(monkeypatch)
    c = chain([Both(budget_ms=budget_ms)], [])
    c.emit(TAKEOVER, rate_hz=rate_hz)
    c.emit(PolicyRestarted("handback"), rate_hz=rate_hz)
    # by default half an action period, 500 / rate_hz ms
    expected = 5 / rate_hz if budget_ms is None else 0.03
    assert waits.timeouts == pytest.approx([expected] * 2)
    monkeypatch.undo()
    c.close()


@pytest.mark.parametrize("stuck", ["abc", "a", "c"])
def test_all_hooks_of_an_event_share_one_wait(monkeypatch, stuck):
    waits = Waits(monkeypatch, stuck)
    hooks = [Both("a"), Both("b", budget_ms=3.0), Both("c")]
    c = chain(hooks, [])
    c.emit(TAKEOVER, rate_hz=10)
    assert waits.now == pytest.approx(0.5)  # not 0.5 + 0.03 + 0.5
    c.emit(PolicyRestarted("handback"), rate_hz=10)  # a handback is two events
    assert waits.now == pytest.approx(1.0)
    assert (
        len(waits.timeouts) == 6
    )  # each of them was looked at, also past the deadline
    for hook, entry in zip(hooks, c.entries, strict=True):
        assert (entry.pending is not None) == (hook.name in stuck)
        assert entry.stats.errors == (2 if hook.name in stuck else 0)
        if hook.name in stuck:  # its whole wait, not what the others left of it
            seconds = 0.03 if hook.name == "b" else 0.5
            said = f"policy_restarted barrier timed out after {seconds} s"
            assert said in str(entry.pending)
    monkeypatch.undo()
    c.close()


@pytest.mark.parametrize("order", ["ab", "ba"])
def test_a_small_budget_is_not_stretched_by_a_large_one(monkeypatch, order):
    waits = Waits(monkeypatch, "a")
    a, b = Both("a", budget_ms=3.0, on_error="fail"), Both("b", budget_ms=100.0)
    c = chain([a, b] if order == "ab" else [b, a], [])
    with pytest.raises(HookError, match="control_changed barrier timed out after 0.03"):
        c.emit(TAKEOVER, rate_hz=10)
    assert waits.now == pytest.approx(0.03)
    monkeypatch.undo()
    c.close()


def test_a_start_waits_as_long_for_every_hook(monkeypatch):
    waits = Waits(monkeypatch)
    c = chain([Both("a", budget_ms=3.0), Both("b")], [], start_timeout_s=7.0)
    c.emit(EpisodeStarted("pick", 0, "out", 1.0), rate_hz=10)
    assert waits.timeouts == pytest.approx([7.0] * 2)
    monkeypatch.undo()
    c.close()


def test_the_first_hook_that_may_not_fail_ends_the_wait(monkeypatch):
    waits = Waits(monkeypatch, "ab")
    c = chain([Both("a", on_error="fail"), Both("b", on_error="fail")], [])
    with pytest.raises(HookError, match="control_changed barrier timed out"):
        c.emit(TAKEOVER, rate_hz=10)
    assert waits.now == pytest.approx(0.5) and len(waits.timeouts) == 1
    monkeypatch.undo()
    c.close()


def test_a_handler_shorter_than_the_default_wait_does_not_fail_the_episode():
    class Busy(Hook):
        def requirements(self):
            return Requirements(writes=("b.grip",))  # on_error: fail

        def on_control_changed(self, event):
            time.sleep(0.02)

        def step(self, action, ctx):
            return None

    c = chain([Busy()])
    c.emit(ControlChanged("policy", "teleop", "takeover"), rate_hz=10)
    assert c.entries[0].stats.errors == 0
    assert c.run(np.ones(2), context()).tolist() == [1.0, 1.0]
    c.close()


def test_event_errors_logged_and_settle_precedes_end(caplog):
    order = []

    class Bad(Hook):
        def on_episode_ended(self, event):
            order.append("end")
            raise RuntimeError("event broke")

    c = chain([Bad()], [])
    c.emit(ended(), settle=lambda: order.append("settle"))
    c.close()
    assert order == ["settle", "end"] and "event broke" in caplog.text
    assert json.loads(json.dumps(asdict(ended())))["kind"] == "episode_ended"


def test_event_errors_are_counted_with_their_text():
    class Bad(Hook):
        def on_episode_started(self, event):
            raise RuntimeError("no gate\nfor this task")

    c = chain([Bad()], [])
    assert c.status()["hook_errors"] == 0 and c.status()["hook_error"] == ""
    c.emit(EpisodeStarted("task", 1, "out", 3.0))
    c.close()
    assert c.status()["hook_errors"] == 1
    name = c.entries[0].bound.name
    assert c.status()["hook_error"] == f"{name}: RuntimeError: no gate"
    assert c.entries[0].stats.last_error == "RuntimeError: no gate"


def test_an_event_error_without_a_text_does_not_end_the_worker():
    class Broken(Exception):
        def __str__(self):
            raise RuntimeError("no text")

    class Bad(Hook):
        def on_episode_started(self, event):
            raise Broken

        def step(self, action, ctx):
            return None

    c = chain([Bad()], [], start_timeout_s=2.0)
    for k in range(2):  # the second waits for the worker
        c.emit(EpisodeStarted("task", k, "out", 3.0))
    c.close()
    assert c.status()["hook_errors"] == 2
    assert c.status()["hook_error"].endswith(": Broken: (no text)")


def test_a_late_event_error_is_not_charged_to_the_next_episode(caplog):
    class Late(Events):
        def on_episode_ended(self, event):
            super().on_episode_ended(event)
            raise RuntimeError("upload failed")

    h = Late()
    c = chain([h], [])
    c.emit(ended())
    assert h.entered.wait(1)
    finished = c.entries[0].stats
    c.reset_stats()  # the next episode begins while the handler still runs
    h.block.set()
    c.close()
    assert "upload failed" in caplog.text
    assert c.status()["hook_errors"] == 0 and c.status()["hook_error"] == ""
    assert finished.errors == 1 and "upload failed" in finished.last_error


def test_a_repeated_step_error_logs_one_traceback_per_episode(caplog):
    text = "gate broke"

    def broken(action, ctx):
        raise RuntimeError(text.format(len(caplog.records)))

    c = chain([Change(Requirements(on_error="pass"), broken)], [])
    for _ in range(20):
        c.run(np.ones(2), context())
    assert c.status()["hook_errors"] == 20
    assert "RuntimeError: gate broke" in c.status()["hook_error"]
    assert caplog.text.count("Traceback (most recent call last)") == 1
    assert "in broken" in caplog.text  # where it happened
    c.reset_stats()
    c.run(np.ones(2), context())
    assert caplog.text.count("Traceback (most recent call last)") == 2
    # a text that changes every period does not fill the log with tracebacks either
    text = "gate at {}"
    for _ in range(100):
        c.run(np.ones(2), context())
    assert caplog.text.count("Traceback (most recent call last)") < 20
    c.close()


def test_policy_slot_order_and_factory_claim(monkeypatch):
    first, policy, last = Change(), Change(), Change()
    factories = {"local:first": lambda: first, "local:last": lambda: last}
    monkeypatch.setattr(
        "roboloom.hooks.config.load_reference", lambda ref, *args: factories[ref]
    )
    entries = [
        {"factory": "local:first", "writes": ["b.grip"]},
        {"from": "policy", "writes": ["b.grip"]},
        {"factory": "local:last", "writes": ["b.grip"]},
    ]
    c = chain([policy], entries)
    assert [e.bound.hook for e in c.entries] == [first, policy, last]
    c.close()
    with pytest.raises(ConfigError, match="exceed YAML"):
        chain([], [{"factory": "local:first"}])


def test_source_declaration_can_be_narrowed_to_node_offer():
    hook = Change(Requirements(sources=("policy", "teleop")), lambda a, c: None)
    spec = HookSpec(NAMES, ("rad", "m"), (), {}, 10, 10, 30, ("policy",))
    bound = build_hooks(
        parse_hooks([{"from": "policy", "sources": ["policy"]}], NAMES), [hook], spec
    )
    assert bound[0].requirements.sources == ("policy",)


def test_bind_spec_and_unknown_observations_refuse():
    class Bound(Change):
        def bind(self, spec):
            assert spec is SPEC and spec.api == HOOKS_API
            raise ConfigError("model mismatch")

    with pytest.raises(ConfigError, match="model mismatch"):
        chain([Bound()])
    with pytest.raises(ConfigError, match="observe"):
        chain([Change(Requirements(observe=("observation.images.undeclared",)))], [])


def test_missing_claim_lists_union_of_policy_writes():
    hooks = [Change(Requirements(writes=("a.arm",))), Change()]
    with pytest.raises(
        ConfigError, match=r"- from: policy\n  writes: \[a.arm, b.grip\]"
    ):
        chain(hooks, [])


def test_failed_factory_closes_already_created_hooks_without_masking_error(
    monkeypatch, caplog
):
    closed = []

    class Resource(Change):
        def close(self):
            closed.append(True)
            raise RuntimeError("close broke")

    def factory(ref, *args):
        if ref == "local:bad":
            raise ConfigError("factory broke")
        return Resource

    monkeypatch.setattr("roboloom.hooks.config.load_reference", factory)
    with pytest.raises(ConfigError, match="factory broke"):
        chain(
            [],
            [
                {"factory": "local:resource", "writes": ["b.grip"]},
                {"factory": "local:bad"},
            ],
        )
    assert closed == [True] and "close broke" in caplog.text
