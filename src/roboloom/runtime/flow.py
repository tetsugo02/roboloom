"""Render the dora dataflow from a validated configuration."""

from __future__ import annotations

import math
import sys
from collections.abc import Iterable
from pathlib import Path

import yaml

from ..config import RobotConfig
from ..control.interpolation import whole_hz
from ..controllers.policy import PolicyController
from ..errors import ConfigError
from ..recording import ACTION, action_stream
from ..recording.hook_values import HOOK_VALUES, hook_columns, hook_values_stream

STATUS_SUFFIX = "_status"  # session input ids; runtime.node reads the same suffix
STATE_PREFIX = "state_"  # a controller's input carrying one follower's state


INTENT_PREFIX = "intent_"  # a policy node's inputs from its teleop controllers' inputs
DERIVE_PREFIX = "derive_"  # a sensor's inputs from the nodes it is computed from
HOOKS = "hooks"  # the node of the episode hooks
SESSION_EVENTS = "events"  # the session's output to it, its input `event`
HOOK_REQUEST = "hook_request"  # what a node's hooks ask of the session (hooks.link)
REQUEST_PREFIX = "request_"  # ... and the session's input for it, by node
HOOK_QUEUE = 100  # messages; each must arrive


def command_output(follower: str) -> str:
    """A controller's output carrying its commands for `follower`."""
    return f"command_{follower}"


def hook_nodes(cfg: RobotConfig) -> list[str]:
    """The nodes whose hooks can send the session something (`HOOK_REQUEST`)."""
    policies = [
        name
        for name, c in cfg.controllers.items()
        if isinstance(c, PolicyController) and c.may_ask
    ]
    return [*policies, *([HOOKS] if cfg.hooks else [])]


def timer(rate_hz: float, name: str) -> str:
    """The dora timer that ticks `name` at `rate_hz`. dora takes a whole number of Hz or
    of milliseconds per tick; any other rate is refused (it used to be cut to whole Hz
    in silence: 12.5 Hz ran at 12)."""
    if whole_hz(rate_hz):
        return f"dora/timer/hz/{round(rate_hz)}"
    period_ms = 1000 / rate_hz
    if round(period_ms) >= 1 and abs(period_ms - round(period_ms)) < 1e-6:
        return f"dora/timer/millis/{round(period_ms)}"
    raise ConfigError(
        f"{name}: {rate_hz:g} Hz is neither a whole number of Hz nor a whole number of "
        "milliseconds per tick (e.g. 30, or 12.5 = 80 ms); choose such a rate"
    )


def build_flow(cfg: RobotConfig, latest: Iterable[str] = ()) -> dict:
    """The dataflow of `cfg`. `latest`: the recorded streams `Session.latest` reads, through
    one more node; without any, the flow has no trace of it."""
    flow = _robot_flow(cfg)
    names = tuple(latest)
    if names:
        flow["nodes"].append(_latest_node(cfg, flow["nodes"], names))
    return flow


def _latest_node(cfg: RobotConfig, nodes: list[dict], names: tuple[str, ...]) -> dict:
    """Reads the streams the recorder reads, but only the newest sample of each. It has no
    status output, so nothing waits for it."""
    recorder = next(n for n in nodes if n["id"] == "recorder")
    script = Path(__file__).with_name("node.py").resolve()
    streams = {
        name: {
            "source": recorder["inputs"][name]["source"],
            "queue_size": 1,
            "queue_policy": "drop_oldest",
        }
        for name in names
    }
    return {
        **recorder,
        "id": "latest",
        "args": f"{script} latest {cfg.path}",
        "inputs": {**streams, "session": "session/control"},
        "outputs": [],
    }


def _robot_flow(cfg: RobotConfig) -> dict:
    script = str(Path(__file__).with_name("node.py").resolve())
    fps = cfg.dataset_fps

    def node(name, inputs, outputs, tick=None):
        if tick is not None:
            inputs = {**inputs, "tick": timer(tick, name)}
        return {
            "id": name,
            # this interpreter, so nodes import the same roboloom without an activated venv
            "path": sys.executable,
            "args": f"{script} {name} {cfg.path}",
            "inputs": inputs,
            "outputs": outputs,
            "restart_policy": "never",
        }

    session = {"session": "session/control"}  # every node ends on `quit`
    # a source without a rate of its own runs at the fastest follower it drives (an
    # input: through its controllers), or else at the fastest follower of the robot (a
    # configuration without followers gives every source its own rate, see config)
    fastest = max((f.control_hz for f in cfg.followers.values()), default=fps)
    # controllers owned by another (a policy's `teleop:`, `parts:`) follow inputs too
    teleop = [t for c in cfg.controllers.values() for t in c.nested()]
    driven = {
        n: max(
            (
                f.control_hz
                for c in [*cfg.controllers.values(), *teleop]
                if c.source is s
                for f in c.followers.values()
            ),
            default=fastest,
        )
        for n, s in cfg.inputs.items()
    }

    def rate(name: str, source) -> float:
        return source.rate_hz(fps) or driven.get(name, fastest)

    def latest(output: str) -> dict:
        return {"source": output, "queue_size": 1, "queue_policy": "drop_oldest"}

    # force feedback: the controller that sends it to each input
    feedback = {
        c.source.name: name
        for name, c in cfg.controllers.items()
        if c.feedback is not None and c.source is not None
    }
    sync_outputs = {
        name: c.sync_outputs()
        for name, c in cfg.controllers.items()
        if isinstance(c, PolicyController) and c.teleop_sync is not None
    }
    sync = {
        leader: f"{name}/{output}"
        for name, outputs in sync_outputs.items()
        for leader, output in outputs.items()
    }
    # tracking systems: one node each serves the inputs that hold its tracked objects
    readers = {
        name: getattr(source, "tracker_system", lambda: None)()
        for name, source in cfg.inputs.items()
    }
    nodes = [
        node(
            name,
            session,
            ["poses", "status"],
            tracker.rate_hz()
            or max(
                (rate(n, cfg.inputs[n]) for n, s in readers.items() if s == name),
                default=fastest,
            ),
        )
        for name, tracker in cfg.trackers.items()
    ]
    nodes += [
        node(
            name,
            {
                **session,
                **(
                    {"feedback": latest(f"{feedback[name]}/feedback")}
                    if name in feedback
                    else {}
                ),
                **({"sync": latest(sync[name])} if name in sync else {}),
                **(
                    {"tracker": latest(f"{readers[name]}/poses")}
                    if readers[name] is not None
                    else {}
                ),
            },
            ["sample", "status"],
            rate(name, source),
        )
        for name, source in cfg.inputs.items()
    ]

    noting = hook_columns(cfg)  # the controllers whose hooks record notes
    asking = hook_nodes(cfg)
    for name, c in cfg.controllers.items():
        inputs: dict[str, object] = {
            **{f"{STATE_PREFIX}{f}": f"{f}/state" for f in c.followers},
            **session,
        }
        outputs = [*(command_output(f) for f in c.followers), "status"]
        if c.source is not None:
            inputs["intent"] = f"{c.source.name}/sample"
        # the newest sample of what it observes, for `Controller.observe`
        inputs.update({f"observe_{n}": latest(f"{n}/sample") for n in c.observes()})
        # a policy steps its teleop controllers on every sample of their inputs
        inputs.update({f"{INTENT_PREFIX}{n}": f"{n}/sample" for n in c.intent_inputs()})
        if c.feedback is not None:
            inputs["estimate"] = latest(f"{c.feedback.estimator_name}/estimate")
            outputs.append("feedback")
        outputs.extend(sync_outputs.get(name, {}).values())
        if name in noting:
            outputs.append(HOOK_VALUES)
        if name in asking:
            outputs.append(HOOK_REQUEST)
        # a policy runs at its command rate (rate_hz * interpolation_multiplier)
        nodes.append(node(name, inputs, outputs, c.command_hz))
        if c.command_hz is not None and not isinstance(c, PolicyController):
            # at most one tick waits, so a stall is not followed by a burst of updates
            # (a policy node collapses the ticks it missed itself)
            nodes[-1]["inputs"]["tick"] = latest(nodes[-1]["inputs"]["tick"])
    # estimators run on each follower state they receive, so they need no timer
    nodes += [
        node(
            name,
            {"follower": latest(f"{e.follower}/state"), **session},
            ["estimate", "status"],
        )
        for name, e in cfg.estimators.items()
    ]
    nodes += [
        node(
            name,
            {
                "command": {
                    "source": f"{cfg.controller_for(name).name}/{command_output(name)}",
                    "queue_size": 1,
                    "queue_policy": "drop_oldest",
                },
                "session": "session/control",
            },
            ["state", ACTION, "status"],
            robot.control_hz,
        )
        for name, robot in cfg.followers.items()
    ]
    nodes += [
        node(
            name,
            {
                **session,
                **{
                    f"{DERIVE_PREFIX}{n}": latest(
                        f"{n}/{'state' if n in cfg.followers else 'sample'}"
                    )
                    for n in sensor.input_nodes()
                },
            },
            ["sample", "status"],
            rate(name, sensor),
        )
        for name, sensor in cfg.sensors.items()
    ]
    # Bounded recorder queues: while `save` encodes video the recorder does not read, and dora
    # hands a node all queued events in one reply (64 MB limit). Keep about `queue_s` per stream.
    queue_s = float(cfg.recorder.get("queue_s", 0.5))

    def bounded(output: str, rate_hz: float) -> dict:
        return {
            "source": output,
            "queue_size": max(2, math.ceil(rate_hz * queue_s)),
            "queue_policy": "drop_oldest",
        }

    rates = {
        **{n: rate(n, s) for n, s in {**cfg.inputs, **cfg.sensors}.items()},
        **{n: r.control_hz for n, r in cfg.followers.items()},
        **{n: cfg.followers[e.follower].control_hz for n, e in cfg.estimators.items()},
    }
    published = {
        **{n: "state" for n in cfg.followers},
        **{n: "estimate" for n in cfg.estimators},
    }
    recorded = {
        name: bounded(f"{name}/{published.get(name, 'sample')}", rates[name])
        for name in cfg.sources
    }
    for name, follower in cfg.followers.items():
        recorded[action_stream(name)] = bounded(f"{name}/{ACTION}", follower.control_hz)
    for name in noting:  # one message per command: of the policy or, meanwhile, teleop
        c = cfg.controllers[name]
        hz = [c.command_hz or fps, *(rate(n, cfg.inputs[n]) for n in c.intent_inputs())]
        recorded[hook_values_stream(name)] = bounded(f"{name}/{HOOK_VALUES}", max(hz))
    nodes.append(node("recorder", {**recorded, **session}, ["report", "status"]))
    if cfg.viewer is not None:
        # the same streams the recorder records, each only its newest sample: the
        # view follows the observations without ever holding a source back
        nodes.append(
            node(
                "viewer",
                {
                    **{
                        name: latest(f"{name}/{published.get(name, 'sample')}")
                        for name in cfg.sources
                    },
                    **{
                        action_stream(name): latest(f"{name}/{ACTION}")
                        for name in cfg.followers
                    },
                    **session,
                },
                ["status"],
                cfg.viewer["rate_hz"],
            )
        )
    session_outputs = ["control"]
    if cfg.hooks:
        session_outputs.append(SESSION_EVENTS)
        events = {"source": f"session/{SESSION_EVENTS}", "queue_size": HOOK_QUEUE}
        # no `session` input: it ends after the last events, which come after `quit`
        nodes.append(node(HOOKS, {"event": events}, [HOOK_REQUEST, "status"]))
    requests = {
        f"{REQUEST_PREFIX}{name}": {
            "source": f"{name}/{HOOK_REQUEST}",
            "queue_size": HOOK_QUEUE,
        }
        for name in asking
    }
    statuses = {
        f"{name}{STATUS_SUFFIX}": {
            "source": f"{name}/status",
            "queue_size": 2,
            "queue_policy": "drop_oldest",
        }
        for name in [n["id"] for n in nodes]
    }
    nodes.append(
        node(
            "session",
            {"report": "recorder/report", **statuses, **requests},
            session_outputs,
        )
    )
    return {"nodes": nodes}


def write_flow(cfg: RobotConfig, path: str | Path, latest: Iterable[str] = ()) -> Path:
    target = Path(path)
    target.write_text(yaml.safe_dump(build_flow(cfg, latest), sort_keys=False))
    return target
