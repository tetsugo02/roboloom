#!/usr/bin/env python3
"""Executable dora node. The node id selects its role from the robot's configuration."""

from __future__ import annotations

import contextlib
import itertools
import json
import logging
import os
import queue
import shutil
import sys
import threading
import time
from collections import deque
from collections.abc import Mapping
from functools import partial
from pathlib import Path

from roboloom.config import (
    RobotConfig,
    env_options,
    observes_sources,
    parse_config,
    read_config,
)
from roboloom.control.homing import available_homes
from roboloom.control.trace import FollowerTrace
from roboloom.controllers.base import Controller, FollowerView
from roboloom.controllers.policy import PolicyController
from roboloom.controllers.teleop import teleop_mode
from roboloom.core import node_log
from roboloom.core.protocol import Envelope, Publisher
from roboloom.core.source import Source
from roboloom.core.status import GcPauses, StatusReporter, format_free_gb
from roboloom.errors import ConfigError
from roboloom.estimators.base import Estimate, Estimator
from roboloom.hooks import EndReason
from roboloom.inputs.base import SYNC_CANCEL_COMMANDS
from roboloom.recording import ACTION, EpisodeRecorder, SaveFailed, episodes, spool
from roboloom.recording.episodes import (
    check_aborted,
    check_label,
    merge_fields,
    parse_save,
)
from roboloom.recording.hook_values import HOOK_VALUES
from roboloom.recording.saver import BackgroundSaver
from roboloom.robots.base import Follower
from roboloom.robots.safety import FollowerSafety

COMMANDS = (
    "start",
    "stop",
    "save",
    "discard",
    "estop",
    "release",
    "home",
    "quit",
    # drive with operator input before an episode or during a policy intervention.
    # Hand back to the policy during an episode, or stop teleoperating outside one.
    "teleop",
    "policy",
    "stop_teleop",
    "load_policy",  # another policy, outside an episode (runtime.policy_load)
)
from roboloom.runtime import hook_requests
from roboloom.runtime.episode_events import Why
from roboloom.runtime.events import (
    _decode_event as _decode_event,  # noqa: PLC0414 - re-exported for the node loops
)
from roboloom.runtime.events import _event, _quit, _send
from roboloom.runtime.events import _events as _batch_events
from roboloom.runtime.flow import (
    DERIVE_PREFIX,
    HOOK_REQUEST,
    HOOKS,
    INTENT_PREFIX,
    STATE_PREFIX,
    STATUS_SUFFIX,
    command_output,
)
from roboloom.runtime.policy_load import (
    USAGE,
    AwaitedLoad,
    load_warning,
    parse_words,
    policy_node,
)
from roboloom.runtime.session_hooks import REQUESTS, REQUESTS_CLOSED, SessionHooks
from roboloom.trackers.base import Tracker


def _events(node) -> list[tuple[str | None, Envelope | None]]:
    """The batch of events (`runtime.events._events`), read with this module's
    `_event`, where tests patch it."""
    return _batch_events(node, take=_event)


log = logging.getLogger("roboloom.runtime.node")  # __name__ is __main__ in a node

READY = ("following", "ready", "running")  # controller states that may start an episode
MAX_FAILED_SAVES = 2
FIFO_READ = 4096  # bytes at once: as many as one write of a command has at most
# How long the session FIFO may have no writer before the operator counts as gone. The
# launching process keeps it open for as long as it lives (Session.launch).
OPERATOR_GONE_NS = 300_000_000
# ... and how long the followers then hold (their state and the last reports still
# arrive) before the dataflow ends
QUIT_AFTER_NS = 300_000_000


def _disk_space_warning(free_gb: float, min_free_gb: float) -> str | None:
    if min_free_gb > 0 and free_gb < min_free_gb:
        return (
            f"only {format_free_gb(free_gb)} GB free on the dataset's disk "
            f"(min_free_gb {min_free_gb:g}); free space, then retry start"
        )
    return None


def _save_failure_warning(n: int, error: str, background_save: bool) -> str | None:
    if n < MAX_FAILED_SAVES:
        return None
    message = f"the last {n} saves failed ({error}); "
    if background_save:
        return (
            message + "the episodes are kept in the spool: fix the cause (e.g. disk "
            "space) and restart to retry them"
        )
    return message + "fix the cause (e.g. disk space) and restart recording"


def start_warning(cfg: RobotConfig, latest: dict[str, dict], now_ns: int) -> str | None:
    """Why an episode may not start yet (checked before start reaches the robot and
    recorder), or None. `latest` maps node names to their last status."""
    recorder = latest.get("recorder")
    if recorder is not None:
        # every node takes `start` on its own: one that refuses must not leave the
        # followers and the policy running an episode nobody records
        if not 0 <= now_ns - recorder["t_ns"] <= 1_000_000_000:
            return "recorder: no recent status; wait and retry start"
        fields = recorder["fields"]
        state = fields.get("state")
        if state == "saving":
            return "the previous episode is still being saved; wait, then retry start"
        if state == "stopped":
            return (
                "the stopped episode is neither saved nor discarded: save or discard "
                "it, then retry start"
            )
        if state == "recording":
            return "an episode is already being recorded: stop it first"
        warning = _save_failure_warning(
            fields.get("failed_saves", 0),
            fields.get("last_save_error", ""),
            cfg.recorder.get("background_save", True),
        )
        if warning:
            return warning
        free_gb = fields.get("free_gb")
        if free_gb is not None:
            warning = _disk_space_warning(free_gb, fields.get("min_free_gb", 0))
            if warning:
                return warning
        n = fields.get("pending_saves", 0)
        m = fields.get("max_pending_saves", 2)
        if n >= m:
            return (
                f"{n} episodes are waiting to be saved (max_pending_saves {m}); "
                "wait, then retry start"
            )
    return (
        latched_follower_warning(cfg, latest)
        or hooks_warning(cfg, latest)
        or controller_warning(cfg, latest, now_ns)
    )


def hooks_warning(cfg: RobotConfig, latest: dict[str, dict]) -> str | None:
    """Why the episode hooks keep an episode from starting: without them its checks and
    what they record would be missing unnoticed."""
    if not cfg.hooks:
        return None
    fields = latest.get(HOOKS, {}).get("fields", {})
    if fields.get("state") == "failed":  # waiting does not help
        return node_log.with_log(f"hooks: {fields.get('error')}", fields)
    if fields.get("state") != "ready":
        return "hooks: still loading; wait, then retry start"
    return None


def follower_latch_warning(follower: str, fields: Mapping[str, object]) -> str | None:
    mode = fields.get("mode")
    if mode in FollowerSafety.LATCHED:
        reason = fields.get("reason")
        detail = f" ({reason})" if reason else ""
        return f"{follower} latched {mode}{detail}: restart required"
    return None


def latched_follower_warning(cfg: RobotConfig, latest: dict[str, dict]) -> str | None:
    for follower in cfg.followers:
        if warning := follower_latch_warning(
            follower, latest.get(follower, {}).get("fields", {})
        ):
            return warning
    return None


def controller_warning(
    cfg: RobotConfig, latest: dict[str, dict], now_ns: int, retry: str = "start"
) -> str | None:
    """Why the controllers may not drive the followers yet (not ready, not aligned,
    moving home), or None. `retry` names the operation the messages tell to retry."""
    for name in cfg.controllers:
        status = latest.get(name)
        # Reports arrive at 4 Hz; never start from missing or outdated readiness.
        if status is None or not 0 <= now_ns - status["t_ns"] <= 1_000_000_000:
            return f"{name}: no recent controller status; wait and retry {retry}"
        fields = status["fields"]
        state = fields.get("state")
        if state == "aligning":
            return (
                f"{name}: move the leader: {fields.get('worst_joint')} differs by "
                f"{fields.get('worst_diff')} (tolerance {fields.get('tolerance')}); "
                f"align the leader with the follower, then retry {retry}"
            )
        if state == "failed":  # e.g. the policy did not load: waiting does not help
            why = fields.get("error") or "see its log"
            return node_log.with_log(f"{name}: controller failed: {why}", fields)
        if state == "disconnected":  # it connects again by itself
            return f"{name}: {fields.get('error')}"
        if state == "follower_fault":
            if str(fields.get("stopped_by", "")).endswith(" silent"):
                return f"{name}: no recent follower status; wait and retry {retry}"
            return f"{name}: follower latched; restart required"
        if state not in READY:
            return (
                f"{name}: controller is {state}; wait until ready, then retry {retry}"
            )
        controller = cfg.controllers[name]
        pair = [
            *controller.followers,
            *([controller.source.name] if controller.source else []),
        ]
        for node in pair:
            moving = latest.get(node, {}).get("fields", {})
            if moving.get("home_state") in ("moving", "settling"):
                return (
                    f"{node} is still moving home ({moving.get('home')}); "
                    f"wait, then retry {retry}"
                )
            if node in cfg.followers and moving.get("home_state") == "short":
                return f"{node}: {home_short(moving)}"

        # Checked before every start: following can leave the follower behind the leader
        # (speed and range limits), and the first alignment says nothing about later ones.
        diff, tolerance = fields.get("worst_diff"), fields.get("tolerance")
        if diff is not None and tolerance is not None and diff > tolerance:
            return (
                f"{name}: the follower is not at the leader: {fields.get('worst_joint')} "
                f"differs by {diff} (tolerance {tolerance}); hold the leader still near "
                f"the follower, then retry {retry}"
            )
    return None


def next_episode_index(fields: dict) -> int | None:
    """The index the next episode gets if it is saved, from the recorder's status
    fields: the saved episodes plus those still queued for a background save."""
    saved = fields.get("episodes")
    if not isinstance(saved, int):
        return None
    return saved + int(fields.get("pending_saves") or 0)


def recorder_state_after(report: dict) -> str | None:
    """The recorder's state once it sent `report`, or None when the report does not
    tell. Its status follows up to a quarter of a second later; without this a `start`
    right after `save` or `discard` would be refused on the old one."""
    command = report.get("command")
    if command == "save" and (
        "saved_frames" in report or report.get("dropped") or report.get("queued")
    ):
        return "idle"
    if command == "discard" and report.get("ok"):
        return "idle"
    if command == "stop" and report.get("ok"):
        return "stopped"
    if command == "stop" and report.get("dropped"):
        return "idle"
    if command == "start" and report.get("ok"):
        return "recording"
    return None


def home_short(fields: dict) -> str:
    """Why a follower's home move ended out of tolerance, and what to do."""
    return (
        f"did not reach home {fields.get('home')}: {fields.get('home_joint')} is "
        f"{fields.get('home_diff')} from the pose (tolerance "
        f"{fields.get('home_tolerance')}); move home again, or support the arm / "
        "raise home.tolerance"
    )


def home_warning(
    cfg: RobotConfig, latest: dict[str, dict], now_ns: int, pose: str = ""
) -> str | None:
    """Why `home` may not run now (the robot would move during an episode), or None."""
    if warning := latched_follower_warning(cfg, latest):
        return warning
    if not any(c.homes for c in cfg.controllers.values()):
        return "no controller has a home pose (home: in the controller YAML)"
    if pose:
        valid, invalid, _ = available_homes(cfg)
        if pose in invalid:
            return f"invalid home pose {pose!r}: {invalid[pose]}"
        if pose not in valid:
            return (
                f"unknown home pose {pose!r}; valid poses: {', '.join(valid) or 'none'}"
            )
    recorder = latest.get("recorder", {}).get("fields", {})
    if recorder.get("state") == "recording":
        return "stop the episode before moving home"
    for name in cfg.followers:
        status = latest.get(name)
        if status is None:
            continue
        # A node that hangs reports nothing: its last status may be older than its fault,
        # and the other followers would start without it.
        if not 0 <= now_ns - status["t_ns"] <= 1_000_000_000:
            return f"{name}: no recent follower status; wait and retry home"
        if status.get("fields", {}).get("armed"):
            return (
                f"{name} is following; stop it (stop, or stop_teleop) before moving "
                "home"
            )
    return None


def _follower_home_warning(cfg: RobotConfig, latest: dict[str, dict]) -> str | None:
    for follower in cfg.followers:
        fields = latest.get(follower, {}).get("fields", {})
        if fields.get("home_state") in ("moving", "settling"):
            return f"{follower} is moving home; wait, then retry teleop"
    return None


def _operator_teleop_warning(
    cfg: RobotConfig, command: str, latest: dict[str, dict], now_ns: int
) -> str | None:
    """Check operator teleop commands. Outside an episode, `stop_teleop` is idempotent
    and accepted regardless of the last reported armed state."""
    recording = latest.get("recorder", {}).get("fields", {}).get("state") == "recording"
    if command == "policy":
        return "no policy: the input drives the followers"
    if command == "stop_teleop":
        return "during an episode use stop" if recording else None
    if recording:
        return "an episode is running: the input already drives"
    if any(latest.get(f, {}).get("fields", {}).get("armed") for f in cfg.followers):
        return "already teleoperating"
    return _follower_home_warning(cfg, latest) or controller_warning(
        cfg, latest, now_ns, retry="teleop"
    )


def teleop_warning(
    cfg: RobotConfig, command: str, latest: dict[str, dict], now_ns: int
) -> str | None:
    """Why `teleop`, `policy` or `stop_teleop` may not run now, or None."""
    if command != "stop_teleop" and (warning := latched_follower_warning(cfg, latest)):
        return warning
    mode = teleop_mode(cfg.controllers)
    if mode is None:
        return (
            "no teleoperation configured (teleop: in the policy YAML, or "
            "controllers that follow an operator input)"
        )
    if mode.policy is None:
        return _operator_teleop_warning(cfg, command, latest, now_ns)
    recording = latest.get("recorder", {}).get("fields", {}).get("state") == "recording"
    control = latest.get(mode.policy, {}).get("fields", {}).get("control")
    if command == "policy":
        if not recording:
            return "no episode running: start one (the policy starts with it)"
        if control != "teleop":
            return "the policy is already driving"
        return None
    if command == "stop_teleop":
        if recording:
            return "during an episode use stop (or policy to hand back)"
        return None
    if latest.get(mode.policy, {}).get("fields", {}).get("state") == "loading":
        return f"{mode.policy}: a policy is being loaded; wait, then retry teleop"
    return _follower_home_warning(cfg, latest)


def parse_command(line: str) -> dict:
    """A command line from the FIFO: JSON {"id", "command", "task"} from a Session
    (`save` may carry "label", "note" and "fields", `discard` "aborted" and "fields" of
    a run that ended early, `load_policy` "factory" and "kwargs"), or plain
    `start <task>` / `save <label> <name>=<value>` / `load_policy kwargs.<key>=<value>`
    typed by an operator (no id). A typed `save` or a `load_policy` line that cannot be
    read has an "error"."""
    line = line.strip()
    if line.startswith("{"):
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            return {"command": line, "task": ""}
        request = {
            "id": data.get("id"),
            "command": str(data.get("command", "")),
            "task": str(data.get("task", "")),
        }
        for key in ("label", "note", "pose"):
            if data.get(key):
                request[key] = str(data[key])
        for key in ("fields", "aborted"):
            if isinstance(data.get(key), dict) and data[key]:
                request[key] = data[key]
        if request["command"] == "load_policy":
            for key, kind in (("factory", str), ("kwargs", dict)):
                if data.get(key) is None:
                    continue
                if not isinstance(data[key], kind):
                    request["error"] = f"{key}: expected {USAGE}"
                request[key] = data[key]
        return request
    command, _, task = line.partition(" ")
    request = {"command": command, "task": task.strip()}
    if command == "save" and request["task"]:  # `save failure cause=slip`
        request["task"] = ""
        try:
            label, fields = parse_save(task)
        except ValueError as exc:  # the caller refuses it
            return {**request, "error": str(exc)}
        request |= {"label": label} if label else {}
        request |= {"fields": fields} if fields else {}
    if command == "load_policy":
        request["task"] = ""
        try:
            request |= parse_words(task)
        except ConfigError as exc:  # the caller refuses it
            request["error"] = str(exc)
    return request


def _home_pose_arg(payload: Mapping[str, object]) -> str:
    return str(payload.get("pose") or payload.get("task") or "").strip()


def _session(node, cfg: RobotConfig):
    """Forward terminal commands; collect reports and the latest status of every node for the CLI."""
    p = Publisher("session")
    fifo = os.environ["ROBOLOOM_SESSION_FIFO"]
    status_path = os.environ.get("ROBOLOOM_STATUS_PATH")
    fd = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
    pending = b""
    latest: dict[str, dict] = {}
    written_ns = 0
    attached = False  # the launching process holds the FIFO open (it sent `attach`)
    unheld_ns = 0  # since when nobody does
    gone_ns = 0  # when the operator was found gone (0: it is there)
    quitting = False
    recorder_closed = False
    external_save_ids = itertools.count(-1, -1)
    awaited: AwaitedLoad | None = None  # a load_policy the policy node has not ended
    # what the policy node runs, by the commands sent: an episode? or nothing any more?
    episode = stopped = False

    def report(payload: dict) -> None:
        print(payload, flush=True)
        with open(os.environ["ROBOLOOM_REPORT_PATH"], "a") as out:
            out.write(json.dumps(payload) + "\n")

    hooks = SessionHooks(cfg, partial(_send, node), report) if cfg.hooks else None
    asks = hook_requests.HookRequests(cfg, report, teleop_warning)

    def forward(request: dict, why: Why | None = None) -> None:
        nonlocal episode, stopped
        if (command := request["command"]) in ("start", "teleop"):
            episode, stopped = episode or command == "start", False
        elif command in ("stop", "discard"):
            episode, stopped = False, True
        elif command == "stop_teleop" and not episode:
            stopped = True
        msg = p.make("session", request)
        _send(node, "control", msg)
        if hooks is not None:
            hooks.sent(request, latest, why)
        starting = hooks.starting if hooks is not None else None
        asks.sent(request, msg.t_ready_ns, starting)

    def recorder_report(msg: Envelope) -> None:
        payload = msg.payload
        state = recorder_state_after(payload)
        if payload.get("command") == "save" and "episodes" in payload:
            # a synchronous save tells the next episode's index before the status does
            payload = {**payload, "pending": 0, "total_episodes": payload["episodes"]}
        progress = "pending" in payload
        recorder = latest.get("recorder")
        if recorder is not None and msg.t_ready_ns >= recorder["t_ns"]:
            if state is not None:
                recorder["fields"]["state"] = state
            if progress:
                recorder["fields"].update(
                    pending_saves=payload["pending"], episodes=payload["total_episodes"]
                )
            elif state == "idle" and payload.get("command") == "save":
                recorder["fields"]["pending_saves"] = 0  # the save failed
            if state is not None or progress:
                recorder["t_ns"] = msg.t_ready_ns
        report({**payload, "recorder_t_ns": msg.t_ready_ns} if progress else payload)
        if hooks is not None:
            hooks.reported(msg.payload)
        asks.reported(msg.payload)
        if (
            payload.get("command") == "start"
            and "error" in payload
            and payload.get("id") is None
            # not when it came right behind another start: that episode goes on
            and latest.get("recorder", {}).get("fields", {}).get("state") != "recording"
        ):
            # The others took a typed `start` that the recorder refused, and no Session
            # waits for the answer to stop them (`Session.start`).
            forward({"command": "stop", "task": ""})

    try:
        while True:
            if quitting:
                if recorder_closed:
                    return
                event_id, msg = _event(node)
                if event_id == "report_closed":
                    report({"command": "recorder_closed"})
                    return
                if event_id == "report" and msg is not None:
                    if msg.payload.get("command") == "quit":
                        return
                    recorder_report(msg)
                elif asks.take(event_id, msg):
                    pass
                elif hooks is not None and event_id in (REQUESTS, REQUESTS_CLOSED):
                    hooks.take(event_id, msg)
                continue
            try:
                data = os.read(fd, FIFO_READ)
            except BlockingIOError:  # a writer holds the FIFO, nothing to read
                data, unheld_ns = b"", 0
            else:
                pending += data
                if data or not attached:
                    unheld_ns = 0
                else:  # an empty read: no process has the FIFO open for writing
                    unheld_ns = unheld_ns or time.monotonic_ns()
            if (
                not gone_ns
                and unheld_ns
                and time.monotonic_ns() - unheld_ns > OPERATOR_GONE_NS
            ):
                # However the operator's process ended (killed, crashed, its terminal
                # closed), nobody is left to stop the robot: stop it, then end.
                gone_ns = time.monotonic_ns()
                report(
                    {
                        "note": "the operator's process is gone: the episode is "
                        "discarded, the followers hold and the dataflow ends",
                        "level": "error",
                    }
                )
                if hooks is not None:  # nobody watches what a held start would move
                    hooks.cancel("the end of the operator's process")
                why: Why = ("shutdown", "", "the operator's process is gone")
                forward({"command": "discard", "task": ""}, why)
            if gone_ns and time.monotonic_ns() - gone_ns > QUIT_AFTER_NS:
                forward({"command": "quit", "task": ""})
                quitting = True
                continue
            while b"\n" in pending:
                raw, pending = pending.split(b"\n", 1)
                request = parse_command(raw.decode())
                cmd = request["command"]
                if cmd == "attach":  # from Session.launch; not an operation
                    attached = True
                    continue
                if cmd not in COMMANDS:
                    report({**request, "error": f"unknown command {cmd!r}"})
                    continue
                if hooks is not None and cmd != "save":
                    hooks.cancel(cmd)  # it is newer than a start that still waits
                if cmd in ("start", "home"):
                    now = time.monotonic_ns()
                    warning = (
                        start_warning(cfg, latest, now)
                        if cmd == "start"
                        else home_warning(cfg, latest, now, _home_pose_arg(request))
                    )
                    if warning is not None:
                        report({**request, "warning": warning})
                        continue
                # the index the episode gets if saved, for episode lifecycle events
                index = next_episode_index(latest.get("recorder", {}).get("fields", {}))
                if cmd == "start":
                    awaited = None  # if any, a lost one: shown until now
                if cmd == "start" and index is not None:
                    request["episode_index"] = index
                if cmd == "start" and hooks is not None and hooks.hold(request, latest):
                    continue  # it goes out below, once the hooks agree
                if cmd in ("teleop", "policy", "stop_teleop"):
                    warning = teleop_warning(cfg, cmd, latest, time.monotonic_ns())
                    if warning is not None:
                        report({**request, "warning": warning})
                        continue
                if cmd == "load_policy":
                    now = time.monotonic_ns()
                    warning = request.get("error") or load_warning(cfg, latest, now)
                    if warning is not None:
                        request.pop("error", None)
                        if request.get("id") is None:
                            # typed: `infer --plain` shows notes alone, and unseen the
                            # next episodes would count for the wrong policy
                            text = f"{cmd} not started: {warning}"
                            report({"note": text, "level": "warn"})
                        else:
                            report({**request, "warning": warning})
                        continue
                    if request.get("id") is None:
                        request["id"] = next(external_save_ids)
                    policy = policy_node(cfg)
                    assert policy is not None  # checked by load_warning
                    awaited = AwaitedLoad(policy, request["id"], latest, now)
                    if stopped:
                        request["stopped"] = True
                if cmd == "save":
                    # nothing is saved under a mistyped verdict or field
                    try:
                        if "error" in request:
                            raise ValueError(request["error"])
                        check_label(request.get("label"))
                        given = request.pop("fields", None)
                        fields = merge_fields(cfg.episode_fields, given)
                        if hooks is not None:
                            fields = hooks.fields(given)
                    except ValueError as exc:
                        refused = {"id": request.get("id"), "command": cmd}
                        report({**refused, "error": str(exc)})
                        continue
                    if fields:
                        request["fields"] = fields
                    if request.get("id") is None:
                        # Session IDs are positive and startup retries have no ID.
                        request["id"] = next(external_save_ids)
                if cmd == "discard" and "aborted" in request:
                    # never refused: the robot stops also when the outcome cannot be kept
                    fields = request.pop("fields", None)
                    try:
                        request["aborted"] = check_aborted(request["aborted"])
                        request["fields"] = merge_fields(cfg.episode_fields, fields)
                        if hooks is not None:
                            request["fields"] = hooks.fields(fields)
                    except ValueError:
                        del request["aborted"]
                if cmd == "save" or (cmd == "discard" and "aborted" in request):
                    # what the controllers say now goes into the episode's record: a
                    # policy's inference time, the chunks it dropped, its error
                    request["controllers"] = {
                        name: latest[name].get("fields", {})
                        for name in cfg.controllers
                        if name in latest
                    }
                    if asks.asked:
                        request["requests"] = asks.asked
                forward(request)
                # progress shows in the robot, leader and policy status
                if cmd in ("home", "teleop", "policy", "stop_teleop", "load_policy"):
                    report({**request, "ok": True})
                if cmd == "quit":
                    quitting = True
                    break
            if quitting:
                continue
            # what hooks asked for, unless a command of the operator is still on its way
            if not pending and len(data) < FIFO_READ and not unheld_ns:
                asks.decide(latest, time.monotonic_ns(), forward)
            if (
                hooks is not None
                and not unheld_ns  # else the operator may be gone
                and (held := hooks.agreed()) is not None
            ):
                # nothing newer came; is everything else still ready after the check?
                warning = start_warning(cfg, latest, time.monotonic_ns())
                index = next_episode_index(latest.get("recorder", {}).get("fields", {}))
                if index is not None:
                    held["episode_index"] = index
                if warning is None:
                    forward(held)
                else:
                    hooks.refuse(warning)
            event_id, msg = _event(node)
            if event_id == "report_closed":
                recorder_closed = True
                report({"command": "recorder_closed"})
            elif event_id == "report" and msg is not None:
                recorder_report(msg)
            elif (
                event_id is not None
                and event_id.endswith(STATUS_SUFFIX)
                and msg is not None
            ):
                name = event_id.removesuffix(STATUS_SUFFIX)
                # a status made before the report that set the state says the old one
                if msg.t_ready_ns >= latest.get(name, {}).get("t_ns", 0):
                    latest[name] = {**msg.payload, "t_ns": msg.t_ready_ns}
                    if awaited is not None and name == awaited.node:
                        fields = latest[name]["fields"]
                        if awaited.seen(fields, msg.t_ready_ns):
                            if awaited.ident < 0:  # typed: nobody waits for the end
                                report(awaited.note(fields))
                            if not awaited.lost:
                                awaited = None
            elif asks.take(event_id, msg):
                pass  # decided on once the operator's commands are read again
            elif hooks is not None and event_id in (REQUESTS, REQUESTS_CLOSED):
                hooks.take(event_id, msg)
            now = time.monotonic_ns()
            if (
                status_path and latest and now - written_ns > 200_000_000
            ):  # at most 5 Hz
                tmp = f"{status_path}.tmp"
                with open(tmp, "w") as out:
                    json.dump(
                        {
                            "t_ns": now,
                            "config": cfg.path,
                            "mode": cfg.mode,
                            "nodes": latest,
                        },
                        out,
                    )
                os.replace(tmp, status_path)
                written_ns = now
    finally:
        if hooks is not None and quitting:
            hooks.finish(partial(_event, node))
        os.close(fd)
        if gone_ns:  # what Session.close would have removed
            try:
                os.unlink(fifo)
            except OSError:
                pass
            reports = Path(os.environ["ROBOLOOM_REPORT_PATH"])
            log_dir = os.environ.get("ROBOLOOM_LOG_DIR")
            if log_dir:  # nobody reads them any more: keep them with the logs
                try:
                    shutil.copy(reports, Path(log_dir) / "reports.jsonl")
                except OSError:
                    pass
            shutil.rmtree(reports.parent, ignore_errors=True)


def _prepare(node, work, on_event=None) -> bool:
    """Run `work()` (slow start-up: importing torch, loading a model, opening a
    dataset) on a thread while this one keeps taking the node's events (passed to
    `on_event` when given, else dropped). Returns False when `quit` came meanwhile.

    A node that does not read for seconds gets everything queued for it in one reply;
    with camera frames that passes dora's 64 MB limit, the reply is lost and the node's
    timer never ticks again (seen on a machine with two cores, where loading is slow).
    An exception of `work` is raised here."""
    failure: list[BaseException] = []

    def run() -> None:
        try:
            work()
        except BaseException as exc:  # noqa: BLE001 - raised below, on the node's thread
            failure.append(exc)
        node_log.recapture()  # a policy may have set up logging for itself

    worker = threading.Thread(target=run, name="prepare", daemon=True)
    worker.start()
    while worker.is_alive():
        for event_id, msg in _events(node):
            if _quit(event_id, msg):
                return False
            if on_event is not None and event_id is not None:
                on_event(event_id, msg)
    if failure:
        raise failure[0]
    return True


def _source(node, source: Source, cfg: RobotConfig, role: str):
    """Inputs and sensors: read the device on every tick and publish its sample."""
    reader = source.open(cfg.mock, cfg.dataset_fps)
    set_home = getattr(reader, "set_home", None)
    # A leader moves home with the follower it leads: through its own controller, or
    # through a teleop controller of a policy (the policy's `home:` for that follower).
    for owner in cfg.controllers.values():
        for pair in (owner, *owner.nested()):
            leader_pose = getattr(pair, "leader_pose", None)
            if set_home is None or pair.source is not source or leader_pose is None:
                continue
            home = owner.homes.get(pair.follower.name)
            if home is not None:
                goals = {
                    name: leader_pose(home.target(pair.follower.joint_names, name))
                    for name in home.poses
                }
                set_home(goals[home.pose.name], home, goals=goals)
    log_dir = os.environ.get("ROBOLOOM_LOG_DIR")
    start_trace = getattr(reader, "start_trace", None)
    if log_dir and start_trace is not None:
        start_trace(Path(log_dir) / f"{source.name}_trace.npz")
    extra = getattr(reader, "status", None)
    p = Publisher(source.name)
    status = StatusReporter(Publisher(source.name), role)
    on_session = getattr(reader, "on_session", None)
    on_feedback = getattr(reader, "on_feedback", None)
    on_sync = getattr(reader, "on_sync", None)
    sync_cancelled_ns = -1
    on_tracker = getattr(reader, "on_tracker", None)
    on_input = getattr(reader, "on_input", None)
    gc_pauses = GcPauses()
    samples: deque[int] = deque(maxlen=60)
    work: deque[float] = deque(maxlen=60)  # ms in read()
    misses = 0
    try:
        while True:
            event_id, msg = _event(node)
            if event_id == "session" and msg is not None:
                if on_session is not None or on_sync is not None:
                    command = msg.payload["command"]
                    if on_sync is not None and command in SYNC_CANCEL_COMMANDS:
                        sync_cancelled_ns = msg.t_ready_ns
                if on_session is not None:
                    argument = (
                        _home_pose_arg(msg.payload)
                        if command == "home"
                        else msg.payload.get("task", "")
                    )
                    on_session(command, argument)
                if _quit(event_id, msg):
                    return
                continue
            if event_id == "feedback" and msg is not None:
                if on_feedback is not None:
                    on_feedback(msg)
                continue
            if event_id == "sync" and msg is not None:
                # A request can arrive after the session command that cancelled it.
                if on_sync is not None and msg.t_capture_ns > sync_cancelled_ns:
                    on_sync(msg)
                continue
            if event_id == "tracker" and msg is not None:
                if on_tracker is not None:
                    on_tracker(msg)
                continue
            if (
                event_id is not None
                and event_id.startswith(DERIVE_PREFIX)
                and msg is not None
            ):
                if on_input is not None:
                    on_input(event_id.removeprefix(DERIVE_PREFIX), msg)
                continue
            if event_id == "tick":
                began = time.perf_counter()
                sample = reader.read()
                work.append((time.perf_counter() - began) * 1e3)
                if sample is not None:
                    _send(
                        node,
                        "sample",
                        p.make(source.kind, source.encode(sample), sample.capture_ns),
                    )
                    samples.append(time.monotonic_ns())
                else:
                    misses += 1
            now = time.monotonic_ns()
            if status.due(now):
                rate = (
                    (len(samples) - 1) / ((samples[-1] - samples[0]) / 1e9)
                    if len(samples) > 1 and samples[-1] > samples[0]
                    else 0.0
                )
                own = extra() if extra is not None else {}
                age_ms = (now - samples[-1]) / 1e6 if samples else None
                # a reader may know better how old its data is (`sensors.derived`)
                age_ms = own.get("age_ms", age_ms)
                level = "ok" if age_ms is not None and age_ms < 500 else "warn"
                fields = {
                    "rate_hz": round(rate, 1),
                    "age_ms": None if age_ms is None else round(age_ms),
                    "misses": misses,
                    **_work_fields(work),
                    "gc_max_ms": gc_pauses.take(),
                    **own,
                }
                _send(node, "status", status.make(fields, level, now))
    finally:
        reader.close()


def _tracker(node, tracker: Tracker, cfg: RobotConfig):
    """A tracking system: publish every tracked pose on each tick for the inputs that
    hold its objects (`roboloom.trackers`)."""
    reader = tracker.open(cfg.mock)
    p = Publisher(tracker.name)
    status = StatusReporter(Publisher(tracker.name), "tracker")
    gc_pauses = GcPauses()
    sent: deque[int] = deque(maxlen=60)
    work: deque[float] = deque(maxlen=60)  # ms in read()
    try:
        while True:
            event_id, msg = _event(node)
            if _quit(event_id, msg):
                return
            if event_id == "tick":
                began = time.perf_counter()
                poses = reader.read()
                work.append((time.perf_counter() - began) * 1e3)
                _send(node, "poses", p.make(tracker.kind, tracker.encode(poses)))
                sent.append(time.monotonic_ns())
            now = time.monotonic_ns()
            if status.due(now):
                rate = (
                    (len(sent) - 1) / ((sent[-1] - sent[0]) / 1e9)
                    if len(sent) > 1 and sent[-1] > sent[0]
                    else 0.0
                )
                fields = {
                    "rate_hz": round(rate, 1),
                    **_work_fields(work),
                    "gc_max_ms": gc_pauses.take(),
                    **reader.status(),
                }
                level = "error" if fields.get("error") else "ok"
                _send(node, "status", status.make(fields, level, now))
    finally:
        reader.close()


def _work_fields(work: deque[float]) -> dict:
    """Time one tick spends in the device (bus I/O and control laws): the headroom left
    under the period tells how far `control_hz` / `poll_hz` can go."""
    if not work:
        return {"work_ms": None, "work_max_ms": None}
    return {"work_ms": round(work[-1], 1), "work_max_ms": round(max(work), 1)}


def _home_follower(
    safety: FollowerSafety, robot: Follower, cfg: RobotConfig, pose_name: str = ""
) -> str:
    """Start the move to the controller's saved pose; the error text, or ""."""
    spec = cfg.controller_for(robot.name).homes.get(robot.name)
    if spec is None:
        return ""  # this follower has no home pose; it stays where it is
    try:
        pose = spec.get(pose_name or None)
        safety.home(
            spec.target(robot.joint_names, pose.name),
            spec.max_speed,
            pose.name,
            tolerance=spec.tolerance,
        )
    except (ConfigError, RuntimeError, ValueError) as exc:
        return str(exc)
    return ""


def _home_fields(safety: FollowerSafety) -> dict:
    if safety.homing is not None:
        elapsed = (time.monotonic_ns() - safety.homing_since_ns) / 1e9
        return {
            "home": safety.home_name,
            "home_state": "moving",
            "home_progress": round(safety.homing.progress(elapsed), 2),
            "home_since_ns": safety.homing_since_ns,
        }
    state = (
        "reached"
        if safety.home_reached
        else "short"
        if safety.home_short
        else "settling"
        if safety.home_settling_ns is not None
        else ""
    )
    if not state:
        return {}
    out = {
        "home": safety.home_name,
        "home_state": state,
        "home_since_ns": safety.homing_since_ns,
    }
    if safety.home_diff is not None:  # how far the measured joints are from the pose
        out["home_joint"], diff = safety.home_diff
        out["home_diff"] = round(diff, 4)
        out["home_tolerance"] = safety.home_tolerance
    return out


def _mock_start(bus, robot: Follower, cfg: RobotConfig) -> None:
    """Mock devices only: the mock follower starts where its mock leader rests. Nobody
    can move a mock leader to align it with the follower, so where the leader's laws
    hold it away from the mock's first pose (a trigger spring's `rest`) `start` would
    wait for an alignment that never comes."""
    controller = cfg.controller_for(robot.name)
    source = controller.source
    pose = getattr(controller, "follower_pose", None)
    inner = getattr(bus, "bus", bus)  # the mock bus inside a JointDevice
    if source is None or pose is None or not hasattr(inner, "values"):
        return
    reader = source.open(True, cfg.dataset_fps)
    try:
        sample = None
        for _ in range(3):  # its laws need a tick to pull the mock joints to rest
            sample = reader.read() or sample
    finally:
        reader.close()
    if sample is not None:
        inner.values = pose([float(x) for x in sample.value])


def _follower(node, robot: Follower, cfg: RobotConfig):
    bus = robot.open_device(cfg.mock)
    if cfg.mock:
        _mock_start(bus, robot, cfg)
    safety = FollowerSafety(robot.safety_config(), bus)
    traits = robot.traits()
    spec = cfg.controller_for(robot.name).homes.get(robot.name)
    status = StatusReporter(Publisher(robot.name), "follower")
    intervals: deque[float] = deque(maxlen=int(robot.control_hz * 2))
    clamped: deque[bool] = deque(maxlen=int(robot.control_hz * 2))
    rejected: deque[bool] = deque(maxlen=int(robot.control_hz * 2))
    work: deque[float] = deque(maxlen=int(robot.control_hz * 2))  # ms in tick()
    gc_pauses = GcPauses()
    error = ""
    log_dir = os.environ.get("ROBOLOOM_LOG_DIR")
    trace = (
        FollowerTrace(
            Path(log_dir) / f"{robot.name}_trace.npz",
            robot.joint_names,
            FollowerSafety.MODES,
        )
        if log_dir
        else None
    )
    try:
        safety.start()
        while True:
            event_id, msg = _event(node)
            if event_id == "command" and msg is not None:
                safety.accept(msg)
            elif event_id == "session" and msg is not None:
                command = msg.payload["command"]
                if command in ("start", "teleop"):
                    safety.arm()  # teleop: follow the leader without recording
                elif command in ("stop", "discard", "stop_teleop"):
                    safety.stop()
                elif command in ("estop", "quit"):
                    safety.stop(estop=True)
                elif command == "release":
                    safety.stop()  # the operator confirmed: stop following, then let go
                    try:
                        safety.release()
                    except RuntimeError as exc:
                        error = str(exc)
                elif command == "home":
                    error = _home_follower(
                        safety, robot, cfg, _home_pose_arg(msg.payload)
                    )
                if command == "quit":
                    return
            elif event_id == "tick":
                began = time.perf_counter()
                state, action = safety.tick()
                work.append((time.perf_counter() - began) * 1e3)
                _send(node, "state", state)
                _send(node, ACTION, action)
                if trace is not None:
                    # the tick's time (the state's own is older when a read failed)
                    trace.add(state.t_ready_ns, state.payload)
                intervals.append(state.payload["tick_interval_ms"])
                clamped.append(bool(action.payload["clamped"]))
                rejected.append(bool(state.payload["rejected"]))
            now = time.monotonic_ns()
            if status.due(now):
                fields = {
                    "mode": safety.mode,
                    "reason": safety.reason,
                    "health": safety.health_problem,
                    "armed": safety.armed,
                    "tick_ms": round(intervals[-1], 1) if intervals else None,
                    "tick_max_ms": round(max(intervals), 1) if intervals else None,
                    **_work_fields(work),
                    "clamped_2s": sum(clamped),
                    "rejected_2s": sum(rejected),
                    "last_reject": safety.last_reject if any(rejected) else "",
                    "gc_max_ms": gc_pauses.take(),
                    "error": error,
                    # bus reads that had to be repeated since the start (None: a bus
                    # that does not count them)
                    "bus_retries": getattr(getattr(bus, "bus", bus), "retries", None),
                    **_home_fields(safety),
                    "torque_off": traits.torque_off,
                    "unattended": traits.unattended,
                }
                current = safety.current or safety.hold_target
                if spec is not None and current is not None:
                    fields["home_estimates"] = {
                        name: spec.estimate(current, robot.joint_names, name)
                        for name in spec.poses
                    }
                level = {"FAULT": "error", "ESTOP": "error", "RELEASED": "warn"}.get(
                    safety.mode, "warn" if any(rejected) else "ok"
                )
                _send(node, "status", status.make(fields, level, now))
    finally:
        try:
            if trace is not None:
                trace.save()
        finally:
            bus.close()


def _controller(node, controller: Controller):
    """Step the controller on every intent, or on its timer when it follows no input
    (`Controller.update_timed`), once every follower it drives has reported.

    A follower that latched FAULT or ESTOP, or whose state is older than
    `follower_timeout_ms`, resets the controller: no follower of the group gets a command
    until it has re-aligned (the controller contract)."""
    views: dict[str, FollowerView] = {}
    status = StatusReporter(Publisher(controller.name), "controller")
    last_intent_ns = 0
    commands: deque[int] = deque(
        maxlen=1000
    )  # send times; command_hz counts the last second
    timeout_ns = int(controller.cfg.get("input_timeout_ms", 150) * 1e6)
    stale_ns = int(controller.cfg.get("follower_timeout_ms", 150) * 1e6)
    stopped = ""  # why the group is reset: a latched or silent follower
    follows_input = controller.uses_input or bool(controller.intent_inputs())
    while True:
        event_id, msg = _event(node)
        if _quit(event_id, msg):
            return
        now = time.monotonic_ns()
        follower = (
            event_id.removeprefix(STATE_PREFIX)
            if event_id is not None and event_id.startswith(STATE_PREFIX)
            else None
        )
        if follower in controller.followers and msg is not None:
            views[follower] = FollowerView.of(msg, now)
            if views[follower].mode in ("FAULT", "ESTOP"):
                controller.reset()
                stopped = f"{follower} {views[follower].mode}"
            elif stopped.startswith(f"{follower} "):
                stopped = ""
        elif (
            event_id == "estimate"
            and msg is not None
            and controller.feedback is not None
        ):
            following = controller.status().get("state") == "following"
            mode = views.get(controller.follower.name)
            feedback = controller.feedback.make(
                msg, mode.mode if mode else None, following
            )
            if feedback is not None:
                _send(node, "feedback", feedback)
        elif (
            event_id is not None
            and (event_id == "intent" or event_id.startswith(INTENT_PREFIX))
            and msg is not None
        ):
            last_intent_ns = now
            missing = [n for n in controller.followers if n not in views]
            silent = [n for n, v in views.items() if now - v.t_ns > stale_ns]
            if silent and not stopped:
                controller.reset()
                stopped = f"{silent[0]} silent"
            elif not silent and stopped.endswith(" silent"):
                stopped = ""
            latched = [n for n, v in views.items() if v.mode in ("FAULT", "ESTOP")]
            if not missing and not silent and not latched:
                sent = (
                    controller.update(msg, views)
                    if event_id == "intent"
                    else controller.update_from(
                        event_id.removeprefix(INTENT_PREFIX), msg, views
                    )
                )
                for name, command in sent.items():
                    _send(node, command_output(name), command)
                if sent:
                    commands.append(time.monotonic_ns())
        elif (
            event_id is not None and event_id.startswith("observe_") and msg is not None
        ):
            controller.observe(event_id.removeprefix("observe_"), msg)
        elif event_id == "tick":
            # the conditions of an intent, checked here on the timer
            missing = [n for n in controller.followers if n not in views]
            silent = [n for n, v in views.items() if now - v.t_ns > stale_ns]
            if silent and not stopped:
                controller.reset()
                stopped = f"{silent[0]} silent"
            elif not silent and stopped.endswith(" silent"):
                stopped = ""
            latched = [n for n, v in views.items() if v.mode in ("FAULT", "ESTOP")]
            if not missing and not silent and not latched:
                sent = controller.update_timed(views)
                for name, command in sent.items():
                    _send(node, command_output(name), command)
                if sent:
                    commands.append(time.monotonic_ns())
        if status.due(now):
            fields = controller.status()
            if not follows_input:  # a class may return the same dict every time, and
                fields = dict(fields)  # a state added below must not stay in it
            if follows_input and now - last_intent_ns > timeout_ns:
                fields["state"] = "input_stale" if last_intent_ns else "waiting_input"
            waiting = [
                n
                for n in controller.followers
                if n not in views or now - views[n].t_ns > stale_ns
            ]
            if waiting:
                fields["waiting_state"] = ", ".join(waiting)
            if stopped:
                fields["stopped_by"] = stopped
            if not follows_input:  # ready as long as its followers report
                if stopped:
                    fields["state"] = "follower_fault"
                elif waiting:
                    fields["state"] = "waiting_follower"
                else:
                    fields.setdefault("state", "ready")
            recent = [t for t in commands if now - t < 1e9]
            fields["command_hz"] = len(recent)
            going = ("following",) if follows_input else READY
            level = "ok" if fields.get("state") in going else "warn"
            _send(node, "status", status.make(fields, level, now))


def _estimator(node, estimator: Estimator):
    """Estimate the follower's external effort from each state it publishes."""
    p = Publisher(estimator.name)
    status = StatusReporter(Publisher(estimator.name), "estimator")
    states: deque[int] = deque(maxlen=60)
    work: deque[float] = deque(maxlen=60)  # ms in update()
    last: Estimate | None = None
    while True:
        event_id, msg = _event(node)
        if _quit(event_id, msg):
            return
        if event_id == "follower" and msg is not None:
            began = time.perf_counter()
            last = estimator.update(msg.payload)
            work.append((time.perf_counter() - began) * 1e3)
            _send(
                node,
                "estimate",
                p.make(
                    estimator.kind,
                    estimator.encode(last, msg.t_capture_ns),
                    msg.t_capture_ns,
                ),
            )
            states.append(time.monotonic_ns())
        now = time.monotonic_ns()
        if status.due(now):
            rate = (
                (len(states) - 1) / ((states[-1] - states[0]) / 1e9)
                if len(states) > 1 and states[-1] > states[0]
                else 0.0
            )
            age_ms = (now - states[-1]) / 1e6 if states else None
            fields = {
                "rate_hz": round(rate, 1),
                "age_ms": None if age_ms is None else round(age_ms),
                "valid": last is not None and last.valid,
                "contact": last is not None and last.contact,
                # L1 norm the contact thresholds compare (estimator unit)
                "residual_l1": (
                    round(sum(abs(r) for r in last.residual), 1)
                    if last is not None and last.valid
                    else None
                ),
                **_work_fields(work),
            }
            level = "ok" if age_ms is not None and age_ms < 500 else "warn"
            _send(node, "status", status.make(fields, level, now))


WARMUP_SETTLE_NS = 100_000_000  # 100 ms: past any first-message dora stall
SLOW_TICK_NS = 10_000_000  # 10 ms: a tick that blocked the event loop (sync infer)


def _policy(node, controller: PolicyController):
    """Infer and send commands on the node's timer while an episode runs.

    `ROBOLOOM_POLICY` ("module:callable") and `ROBOLOOM_POLICY_KWARGS` (JSON) override the
    configured policy, so `roboloom infer --policy` needs no edited YAML."""
    status = StatusReporter(Publisher(controller.name), "controller")
    notes = Publisher(controller.name)  # not the commands' sequence numbers
    kwargs = os.environ.get("ROBOLOOM_POLICY_KWARGS")
    warm_sent: dict[str, int] = {}
    warmed: set[str] = set()
    received: dict[str, int] = {}  # when each follower's state last arrived

    def handle_sample(event_id: str, msg: Envelope | None) -> bool:
        if msg is None:
            return False
        if event_id.startswith(STATE_PREFIX):
            follower = event_id.removeprefix(STATE_PREFIX)
            if follower not in controller.followers:
                return False
            now = time.monotonic_ns()
            received[follower] = now
            controller.observe(follower, msg)
            if follower not in warm_sent:
                # The first message on a dora connection stalls the receiving follower
                # loop (130-500 ms measured in mock). Send it now, while the follower is
                # not armed and ignores commands, and wait until a fresh state confirms
                # the follower finished stalling before reporting ready.
                if controller.records_notes and not warm_sent:
                    # the recorder must not stall in the first rows of an episode
                    nothing: dict = {"command_seqs": [], "values": {}}
                    _send(node, HOOK_VALUES, notes.make(HOOK_VALUES, nothing))
                warm_sent[follower] = now
                _send(
                    node,
                    command_output(follower),
                    controller.command(follower, list(msg.payload["positions"]), now),
                )
            elif (
                follower not in warmed
                and msg.t_ready_ns - warm_sent[follower] >= WARMUP_SETTLE_NS
            ):
                warmed.add(follower)
                return len(warmed) == len(controller.followers)
        elif event_id.startswith("observe_"):
            controller.observe(event_id.removeprefix("observe_"), msg)
        return False

    try:
        loaded = _prepare(
            node,
            lambda: controller.load(
                os.environ.get("ROBOLOOM_POLICY") or None,
                json.loads(kwargs) if kwargs else None,
            ),
            on_event=handle_sample,
        )
        if not loaded:  # quit while loading
            return
    except Exception as exc:  # shown on the operator screen; start refused
        log.exception("loading the policy failed")
        controller.state, controller.error = "failed", f"loading the policy: {exc}"
    commands: deque[int] = deque(
        maxlen=1000
    )  # send times; command_hz counts the last second
    stale_ns = int(controller.cfg.get("follower_timeout_ms", 150) * 1e6)
    stopped = ""  # why the running episode was stopped: a silent follower
    tick_done_ns: int | None = None
    sync_outputs = controller.sync_outputs()
    log_path = node_log.path_for(controller.name)
    while True:
        if controller.poll_load():
            status.last_ns = None
        for event_id, msg in _events(node):
            if _quit(event_id, msg):
                return
            if (
                event_id is not None
                and event_id.startswith(STATE_PREFIX)
                and msg is not None
            ):
                follower = event_id.removeprefix(STATE_PREFIX)
                if follower in controller.followers:
                    if handle_sample(event_id, msg):
                        status.last_ns = None
                    if controller.control == "teleop" and msg.payload.get("mode") in (
                        "FAULT",
                        "ESTOP",
                    ):
                        stopped = f"{follower} {msg.payload.get('mode')}"
                        # teleop re-aligns after a latched follower
                        controller.reset(stopped)
                        # a leader still syncing stops too (and its triggers rest)
                        for leader, cancel in controller.take_sync_cancels().items():
                            _send(node, sync_outputs[leader], cancel)
            elif (
                event_id is not None
                and event_id.startswith("observe_")
                and msg is not None
            ):
                handle_sample(event_id, msg)
            elif (
                event_id is not None
                and event_id.startswith(INTENT_PREFIX)
                and msg is not None
            ):
                sent = controller.teleop_update(
                    event_id.removeprefix(INTENT_PREFIX), msg
                )
                for name, command in sent.items():
                    _send(node, command_output(name), command)
                if sent:
                    commands.append(time.monotonic_ns())
                if noted := controller.hook_values(sent):
                    _send(node, HOOK_VALUES, notes.make(HOOK_VALUES, noted))
                for leader, release in controller.take_sync_releases().items():
                    _send(node, sync_outputs[leader], release)
            elif event_id == "session" and msg is not None:
                command = msg.payload["command"]
                by_hook = msg.payload.get("requested_by")
                if command == "teleop" and by_hook and not controller.running:
                    # the episode failed meanwhile, and keeps the reason it ended for
                    log.warning("teleop for hook %s: the episode has ended", by_hook)
                    continue
                if command == "start":
                    stopped = ""
                if command in ("start", "load_policy"):
                    status.last_ns = None  # publish the new episode or refusal promptly
                if command in ("stop", "discard", "estop", "release"):
                    status.last_ns = None  # what the whole episode did, for its record
                if command in ("save", "discard", "load_policy"):
                    # the last episode's record has its policy by now, or there is none
                    controller.episode_policy = {}
                if command in ("start", "teleop", "policy", "stop_teleop") and (
                    controller.policy is not None
                ):
                    # what the last episode failed with, or a refused teleop/policy,
                    # shows until the next attempt
                    controller.error = ""
                began_command = time.monotonic_ns()
                try:
                    if command in ("stop", "discard", "estop", "release"):
                        # also ends a failed episode: ready again
                        reasons: dict[str, EndReason] = {
                            "stop": "stopped",
                            "discard": "discarded",
                            "estop": "estop",
                            "release": "released",
                        }
                        reason = reasons[command]
                        controller.stop(reason)
                    elif (
                        command == "teleop"
                    ):  # works also when the policy failed to load
                        requests = controller.begin_teleop(msg.t_ready_ns)
                        for leader, request in (requests or {}).items():
                            _send(node, sync_outputs[leader], request)
                        stopped = ""
                    elif command == "stop_teleop":
                        controller.end_teleop()
                    elif command == "start":
                        controller.start(
                            msg.payload.get("task", ""),
                            msg.payload.get("episode_index"),
                            msg.payload.get("id"),
                        )
                    elif command == "policy" and controller.policy is not None:
                        controller.resume_policy()
                    elif command == "load_policy":
                        if msg.payload.get("stopped") and (
                            controller.running or controller.control
                        ):  # that `stop` or `stop_teleop` never arrived here
                            controller.stop()
                        controller.begin_load(
                            msg.payload.get("factory"),
                            msg.payload.get("kwargs"),
                            msg.payload.get("id"),
                        )
                except (
                    RuntimeError
                ) as exc:  # refused: shown on the screen, the followers hold
                    log.warning("%s refused", command, exc_info=True)
                    if command == "start":
                        controller.refuse_start(
                            msg.payload.get("id"), controller.error or f"start: {exc}"
                        )
                    elif command == "load_policy":
                        controller.refuse_load(msg.payload.get("id"), str(exc))
                    else:
                        controller.error = f"{command}: {exc}"
                except Exception as exc:  # e.g. the policy's reset() raised
                    log.exception("%s failed", command)
                    controller.fail(f"{command}: {type(exc).__name__}: {exc}")
                done_command = time.monotonic_ns()
                if done_command - began_command > SLOW_TICK_NS:
                    # a hook's handler (or the policy's reset) held this loop, and
                    # with it the followers' states
                    tick_done_ns = done_command
            elif event_id == "tick":
                now = time.monotonic_ns()
                silent = [
                    n
                    for n in controller.followers
                    if n in received and now - received[n] > stale_ns
                ]
                if silent and (controller.running or controller.control):
                    if tick_done_ns is not None and now - tick_done_ns < stale_ns:
                        sent = {}
                    else:
                        # a frozen state would make the policy act on a robot that is not there
                        stopped = f"{silent[0]} silent"
                        controller.reset(stopped)
                        for leader, cancel in controller.take_sync_cancels().items():
                            _send(node, sync_outputs[leader], cancel)
                        sent = {}
                else:
                    began_tick = now
                    try:
                        sent = controller.tick()
                    except Exception as exc:  # a bad policy output stops the episode
                        log.exception("the policy stopped the episode")
                        controller.fail(f"{type(exc).__name__}: {exc}")
                        sent = {}
                    done_tick = time.monotonic_ns()
                    if done_tick - began_tick > SLOW_TICK_NS:
                        tick_done_ns = done_tick
                for name, command in sent.items():
                    _send(node, command_output(name), command)
                if sent:
                    commands.append(time.monotonic_ns())
                if noted := controller.hook_values(sent):  # after the commands
                    _send(node, HOOK_VALUES, notes.make(HOOK_VALUES, noted))
        for asked in hook_requests.messages(notes, controller.outbox):
            _send(node, HOOK_REQUEST, asked)
        # after the commands: an episode ended just now is not reported `ready` first
        if controller.poll_link():
            status.last_ns = None
        now = time.monotonic_ns()
        if status.due(now):
            fields = controller.status()
            if fields.get("state") == "ready" and warmed != set(controller.followers):
                fields["state"] = "warming"
                fields["waiting_state"] = ", ".join(
                    n for n in controller.followers if n not in warmed
                )
            fields["command_hz"] = len([t for t in commands if now - t < 1e9])
            if stopped:
                fields["stopped_by"] = stopped
            # what these say in one line is in the log with its traceback
            if log_path is not None and (
                fields.get("hook_errors")
                or fields.get("policy_load", {}).get("state") == "refused"
                or (fields.get("error") and fields["state"] != "stale_observation")
            ):
                fields["log"] = str(log_path)
            level = (
                "error"
                if fields.get("state") == "failed"
                else "ok"
                if fields.get("state") in ("ready", "running")
                and not (controller.running and controller.stale_drops)
                else "warn"
            )
            _send(node, "status", status.make(fields, level, now))


def _recorder(node, cfg: RobotConfig):
    """Records episodes. `save` (video encoding) runs on a worker thread so this loop keeps
    draining dora events; otherwise queued frames exceed dora's per-reply size limit and are lost."""
    p = Publisher("recorder")
    writer = EpisodeRecorder(cfg, **cfg.recorder)
    # creating/resuming takes ~1 s (more with the first import of LeRobot); never
    # inside an episode
    if not _prepare(node, writer.open_dataset):
        _send(node, "report", p.make("report", {"command": "quit"}))
        return
    assert writer.root is not None
    root = writer.root
    spool.prune(root)
    leftovers = spool.ready(root)
    follower_modes: dict[str, str | None] = {}
    saving: threading.Thread | None = None
    done: queue.Queue[dict] = queue.Queue()
    status = StatusReporter(Publisher("recorder"), "recorder")
    if writer.recovered:
        done.put(
            {
                "note": "the dataset was put back to its last saved episode: a save "
                "had been interrupted",
                "level": "warn",
            }
        )

    saver = (
        BackgroundSaver(writer, done.put, close_writer=writer.background_save)
        if writer.background_save or leftovers
        else None
    )
    if leftovers:
        assert saver is not None
        failed_before = len(spool.failed(root))
        done.put(
            {
                "note": f"{len(leftovers)} episodes left from an earlier run are being "
                f"saved ({failed_before} failed before)",
                "level": "warn",
            }
        )
        for path in leftovers:
            saver.submit(path, None)

    failed_saves = 0
    last_save_error = ""

    def flush_reports() -> None:
        nonlocal failed_saves, last_save_error
        while not done.empty():
            report = done.get()
            command = report.get("command")
            if command == "saved":
                assert saver is not None
                report["pending"], report["total_episodes"] = saver.progress
            # Startup imports report progress but do not affect this run's streak.
            if command == "save" or (
                command == "saved" and report.get("save_id") is not None
            ):
                if "error" in report:
                    failed_saves += 1
                    last_save_error = report.get("cause") or report["error"]
                else:
                    failed_saves = 0
                    last_save_error = ""
            _send(node, "report", p.make("report", report))

    def free_gb() -> float:
        return shutil.disk_usage(root).free / 1e9

    def save(metrics: dict, request: dict) -> None:
        ident = request.get("id")
        try:
            saved = {
                "command": "save",
                "id": ident,
                "saved_frames": writer.save(
                    request.get("label"),
                    request.get("note"),
                    request.get("controllers"),
                    request.get("fields"),
                    request.get("requests"),
                ),
                "episodes": writer.episodes,
                "metrics": metrics,
            }
            if request.get("label"):
                saved["label"] = request["label"]
            if request.get("fields"):
                saved["fields"] = request["fields"]
            done.put(saved)
        except Exception as exc:  # noqa: BLE001 - report session failure to operator
            failed = {"command": "save", "id": ident, "error": str(exc)}
            if isinstance(exc, SaveFailed):  # the episode is gone: nothing to retry
                failed["dropped"] = True
                if exc.cause is not None:
                    failed["cause"] = exc.cause
            else:
                failed["cause"] = f"{type(exc).__name__}: {exc}"
            done.put(failed)

    quitting = False
    try:
        while True:
            event_id, msg = _event(node)
            if saving is not None and not saving.is_alive():
                saving = None
            flush_reports()
            if quitting:
                if saving is None and (saver is None or saver.drain(timeout=0)):
                    flush_reports()
                    _send(node, "report", p.make("report", {"command": "quit"}))
                    return
                continue
            writer.poll()
            now = time.monotonic_ns()
            if status.due(now):
                pending, total = (
                    saver.progress if saver is not None else (0, writer.episodes)
                )
                if saving is not None:
                    pending = 1
                if not writer.background_save and pending == 0:
                    total = writer.episodes
                state = (
                    "saving"
                    if not writer.background_save and pending
                    else "recording"
                    if writer.active
                    else "stopped"
                    if writer.stopped
                    else "idle"
                )
                try:
                    available = free_gb()
                except OSError:
                    available = None
                fields = {
                    "state": state,
                    "task": writer.task if state != "idle" else "",
                    "rows": writer.written,
                    "elapsed_s": round((now - writer.t0_ns) / 1e9, 1)
                    if writer.active
                    else None,
                    "missing": {k: v for k, v in writer.missing.items() if v},
                    # rows in which a follower sent no command
                    "no_action": {k: v for k, v in writer.action_missing.items() if v},
                    "episodes": total,
                    "pending_saves": pending,
                    "max_pending_saves": writer.max_pending_saves,
                    "free_gb": available,
                    "min_free_gb": writer.min_free_gb,
                    "failed_saves": failed_saves,
                    "last_save_error": last_save_error,
                }
                level = (
                    "warn" if any(writer.missing.values()) and writer.active else "ok"
                )
                _send(node, "status", status.make(fields, level, now))
            if event_id in writer.hook_values and msg is not None:
                writer.ingest(event_id, msg)
            elif event_id in writer.samples and msg is not None:
                writer.ingest(event_id, msg)
                if event_id in cfg.followers and msg.payload.get(
                    "mode"
                ) != follower_modes.get(event_id):
                    follower_modes[event_id] = msg.payload.get("mode")
                    _send(
                        node,
                        "report",
                        p.make(
                            "report",
                            {
                                "follower": event_id,
                                "follower_mode": follower_modes[event_id],
                                "reason": msg.payload.get("reason", ""),
                            },
                        ),
                    )
            elif event_id == "session" and msg is not None:
                command = msg.payload["command"]
                ident = msg.payload.get("id")
                ack: dict | None = None  # answers a Session waiting on this command
                try:
                    if (
                        not writer.background_save
                        and (
                            saving is not None or (saver is not None and saver.pending)
                        )
                        and command in ("start", "save", "discard")
                    ):
                        raise RuntimeError(
                            "the previous episode is still being saved; retry shortly"
                        )
                    if command == "start":
                        if writer.min_free_gb > 0:
                            warning = _disk_space_warning(free_gb(), writer.min_free_gb)
                            if warning:
                                raise RuntimeError(warning)
                        flush_reports()
                        warning = _save_failure_warning(
                            failed_saves, last_save_error, writer.background_save
                        )
                        if warning:
                            raise RuntimeError(warning)
                        writer.start(msg.payload["task"])
                        ack = {"task": writer.task}
                    elif command == "stop":
                        writer.stop()
                        ack = {"metrics": writer.metrics()}
                    elif command == "save":
                        if not writer.stopped:
                            raise RuntimeError("stop the episode first")
                        label = check_label(msg.payload.get("label"))
                        if writer.background_save:
                            assert saver is not None
                            if saver.pending >= writer.max_pending_saves:
                                raise RuntimeError(
                                    "max_pending_saves reached; wait, then retry save"
                                )
                            metrics = writer.metrics()
                            path = writer.enqueue(
                                label,
                                msg.payload.get("note"),
                                msg.payload.get("controllers"),
                                msg.payload.get("fields"),
                                msg.payload.get("requests"),
                            )
                            saver.submit(path, ident)
                            pending, total = saver.progress
                            ack = {
                                "queued": True,
                                "pending": pending,
                                "total_episodes": total,
                                "metrics": metrics,
                                "label": label,
                            }
                            if msg.payload.get("fields"):
                                ack["fields"] = msg.payload["fields"]
                        else:
                            saving = threading.Thread(
                                target=save,
                                args=(writer.metrics(), dict(msg.payload)),
                                name="save-episode",
                            )
                            saving.start()
                    elif command == "discard":
                        aborted = msg.payload.get("aborted")
                        # an episode already accepted for saving did not end early
                        held = writer.active or writer.stopped
                        writer.discard()
                        if aborted and held:
                            with contextlib.suppress(
                                Exception
                            ):  # a note; it is dropped
                                episodes.aborted(
                                    root,
                                    task=writer.task,
                                    frames=writer.written,
                                    controllers=msg.payload.get("controllers"),
                                    fields=msg.payload.get("fields"),
                                    requests=msg.payload.get("requests"),
                                    **aborted,
                                )
                        ack = {}
                    elif command == "quit":
                        quitting = True
                        if writer.background_save:
                            writer.discard()
                except Exception as exc:  # noqa: BLE001 - report session failure to operator
                    failed = {"command": command, "id": ident, "error": str(exc)}
                    if command == "stop" and not writer.active and not writer.stopped:
                        failed["dropped"] = True  # stop discarded the episode
                    _send(node, "report", p.make("report", failed))
                else:
                    if ack is not None:
                        _send(
                            node,
                            "report",
                            p.make(
                                "report",
                                {"command": command, "id": ident, "ok": True, **ack},
                            ),
                        )
    finally:
        if saving is not None:
            saving.join()
        if saver is not None:
            saver.stop()
        if not writer.background_save:
            writer.close()
        elif writer.spool is not None:
            writer.discard()


def config_from_env(path: str, env: Mapping[str, str]) -> RobotConfig:
    """The configuration as the launching process chose it (`session.config_env`)."""
    mode = env.get("ROBOLOOM_MODE")
    tree = read_config(
        path,
        options=env_options(env.get("ROBOLOOM_OPTIONS")),
        mock=None if mode is None else mode == "mock",
        sensors=json.loads(env["ROBOLOOM_SENSORS"])
        if "ROBOLOOM_SENSORS" in env
        else None,
        experiment=json.loads(env["ROBOLOOM_EXPERIMENT"])
        if "ROBOLOOM_EXPERIMENT" in env
        else None,
    )
    for controller, selected in json.loads(env.get("ROBOLOOM_OBSERVE", "{}")).items():
        node = tree["controllers"][controller]
        # only where the parent could have changed it: a controller that observes
        if observes_sources(node):
            node["observe"] = selected
    if "ROBOLOOM_VIDEO_CODEC" in env:  # the parent's choice, None included
        tree["recorder"]["video_codec"] = json.loads(env["ROBOLOOM_VIDEO_CODEC"])
    return parse_config(tree)


def main() -> None:
    from dora import Node

    name, path = sys.argv[1:3]
    output = node_log.install(name)
    cfg = config_from_env(path, os.environ)
    node = Node()
    if output is not None:
        output.capture_logging()  # after Node(), which may set up logging itself
    if name == "session":
        _session(node, cfg)
    elif name == "recorder":
        _recorder(node, cfg)
    elif name == "viewer":
        from roboloom.runtime.viewer import run as _run_viewer

        _run_viewer(node, cfg)
    elif name == "latest" and "ROBOLOOM_LATEST" in os.environ:
        from roboloom.runtime import latest_samples

        latest_samples.run(node, cfg)
    elif name == HOOKS and cfg.hooks:
        from roboloom.runtime import episode_hooks

        episode_hooks.run(node, cfg)
    elif name in cfg.followers:
        _follower(node, cfg.followers[name], cfg)
    elif name in cfg.controllers:
        controller = cfg.controllers[name]
        if isinstance(controller, PolicyController):
            controller.dataset_root = cfg.output  # for episode lifecycle events
            try:
                _policy(node, controller)
            finally:  # an episode still running ends with the dataflow
                controller.shutdown()
        else:
            _controller(node, controller)
    elif name in cfg.trackers:
        _tracker(node, cfg.trackers[name], cfg)
    elif name in cfg.inputs:
        _source(node, cfg.inputs[name], cfg, "input")
    elif name in cfg.sensors:
        _source(node, cfg.sensors[name], cfg, "sensor")
    elif name in cfg.estimators:
        _estimator(node, cfg.estimators[name])
    else:
        raise SystemExit(f"unknown node {name!r}")


if __name__ == "__main__":
    main()
