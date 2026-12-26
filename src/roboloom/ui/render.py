"""Render node statuses (see `roboloom.core.status`) as rich renderables. No terminal I/O here.

Each status has a role; `RENDERERS[role]` turns its fields into (state, detail).
Unregistered roles fall back to key=value, so a new follower or sensor shows up by
publishing fields, and gets a tailored row by registering one function.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterable
from functools import partial
from pathlib import Path

from rich.console import Group, RenderableType
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from ..recording.episodes import describe_fields

STALE_S = 2.0
LEVEL_STYLE = {"ok": "green", "warn": "yellow", "error": "bold red"}
ROLE_ORDER = ("follower", "controller", "input", "sensor", "recorder")

Renderer = Callable[[dict], tuple[str, "str | Text"]]  # fields -> (state, detail)
RENDERERS: dict[str, Renderer] = {}

# What the operator must notice stands out in the detail column.
HOME = "bold magenta"  # the saved pose `home` moves to
GOOD, WATCH, BAD = "green", "yellow", "bold red"


def register(role: str) -> Callable[[Renderer], Renderer]:
    def add(fn: Renderer) -> Renderer:
        RENDERERS[role] = fn
        return fn

    return add


def key_values(fields: dict, skip: Iterable[str] = ()) -> str:
    return "  ".join(
        f"{k}={v}"
        for k, v in fields.items()
        if k not in skip and v not in (None, "", {}, [])
    )


def generic(fields: dict) -> tuple[str, str]:
    state = fields.get("state", fields.get("mode", ""))
    return str(state), key_values(fields, ("state", "mode"))


@register("viewer")
def viewer(f: dict) -> tuple[str, Text]:
    counts = {key: f.get(key) for key in ("streams", "drawn", "errors")}
    detail = joined(
        [
            key_values(counts),
            Text(str(f["error"]), style=BAD) if f.get("error") else None,
            Text(str(f["browser_error"]), style=WATCH)
            if f.get("browser_error")
            else None,
        ]
    )
    return str(f.get("state", "")), detail


@register("hooks")
def hooks(f: dict) -> tuple[str, Text]:
    """The episode hooks: why they did not load, else what each has still to handle and
    its last error."""
    parts: list[Text | str | None] = [
        Text(str(f["error"]), style=BAD) if f.get("error") else None
    ]
    for name, hook in (f.get("hooks") or {}).items():
        parts.append(name)
        if hook.get("queued"):
            parts.append(Text(f"{hook['queued']} events waiting", style=WATCH))
        if hook.get("last_error"):
            errors = f"{hook['errors']} errors, last: {hook['last_error']}"
            parts.append(Text(errors, style=WATCH))
    return str(f.get("state", "")), joined(parts)


def joined(parts: Iterable[Text | str | None], sep: str = "  ") -> Text:
    """Detail parts (plain or styled) separated by two spaces; None parts are left out."""
    out = Text()
    for part in (p for p in parts if p):
        if out:
            out.append(sep)
        out.append_text(part if isinstance(part, Text) else Text(part))
    return out


GC_SHOWN_MS = 5.0  # shorter collections are routine
BUSY = 0.7  # work beyond this share of the tick leaves too little room


def _work(f: dict) -> Text | None:
    if f.get("work_ms") is None:
        return None
    text = f"work {f['work_ms']} ms (max {f.get('work_max_ms')})"
    period = f.get("tick_ms") or (1000 / f["rate_hz"] if f.get("rate_hz") else None)
    busy = period and (f.get("work_max_ms") or 0) > BUSY * period
    return Text(text, style=WATCH if busy else "")


def _gc(f: dict) -> Text | None:
    pause = f.get("gc_max_ms") or 0
    return Text(f"gc pause {pause} ms", style=WATCH) if pause >= GC_SHOWN_MS else None


def _without_torque(f: dict) -> Text | None:
    """What the operator must do about a follower roboloom no longer commands (released,
    or latched FAULT or ESTOP, after which it is left alone), from its safety traits."""
    mode, torque_off = f.get("mode"), f.get("torque_off")
    todo = {
        "falls": "support it (falls without torque)",
        "lets_go": "take out any object (lets go without torque)",
    }.get(str(torque_off))
    if todo is None:
        return None
    if mode == "RELEASED":
        return Text(f"torque off: {todo}", style=WATCH)
    # FAULT and ESTOP both stop writing to the bus: the follower is left alone
    if mode in ("FAULT", "ESTOP") and f.get("unattended") != "holds":
        limp = "goes limp" if f.get("unattended") == "torque_off" else "may go limp"
        return Text(f"left uncommanded it {limp}: {todo}", style=BAD)
    return None


@register("follower")
def follower(f: dict) -> tuple[str, Text]:
    detail = joined(
        [
            Text(f"reason: {f['reason']}", style=BAD) if f.get("reason") else None,
            Text(f"health: {f['health']}", style=BAD) if f.get("health") else None,
            _without_torque(f),
            Text("armed", style=GOOD) if f.get("armed") else Text("not armed", "dim"),
            f"tick {f['tick_ms']} ms (max {f.get('tick_max_ms')})"
            if f.get("tick_ms") is not None
            else None,
            _work(f),
            Text(f"clamped {f['clamped_2s']}/2s", style=WATCH)
            if f.get("clamped_2s")
            else None,
            Text(f"REJECTED {f['rejected_2s']}/2s: {f.get('last_reject')}", style=BAD)
            if f.get("rejected_2s")
            else None,
            _gc(f),
            # a bus that loses packets: check the cable and the adapter
            Text(f"bus reads repeated: {f['bus_retries']}", style=WATCH)
            if f.get("bus_retries")
            else None,
            _home(f) if f.get("home") else None,
            Text(f"last error: {f['error']}", style=BAD) if f.get("error") else None,
        ]
    )
    return str(f.get("mode", "")), detail


def _home(f: dict) -> Text:
    """Progress of a move to the saved home pose (robot and actuated leader)."""
    text = Text("home ") + Text(f"{f['home']}", style=HOME) + Text(": ")
    state = f.get("home_state")
    if state == "moving":
        text.append(f"moving {round(100 * (f.get('home_progress') or 0))}%", WATCH)
    elif state in ("holding", "releasing"):
        text.append(state, WATCH)
    elif state == "settling":  # the move ended; the joints are not within tolerance yet
        text.append("settling", WATCH)
    elif state == "short":  # friction stopped a spring short of the pose (a leader),
        # or a follower's joints stayed out of tolerance
        text.append("short", BAD if f.get("home_tolerance") is not None else WATCH)
    else:
        text.append("reached", GOOD)
    if f.get("home_joint") is not None and state in ("settling", "short"):
        text.append(
            f" ({f['home_joint']} off by {f.get('home_diff')}, tolerance "
            f"{f.get('home_tolerance')})",
            WATCH,
        )
    if f.get("home_far"):
        off = ", ".join(f"{j} {d:+d}" for j, d in f["home_far"].items())
        text.append(f" (off by: {off})", WATCH)
    if f.get("home_skipped"):
        text.append(f" (not moved: {', '.join(f['home_skipped'])})", WATCH)
    return text


POSE_STATES = {
    "ready": "engage on the hand-held device (Pika Sense: double-click) to follow",
    "tracking_lost": "the hand-held device is not tracked (base stations, line of sight)",
    "input_jump": "the hand-held pose jumped; engage again",
    "out_of_workspace": "the target is outside the workspace; the arm holds",
    "unreachable": "the IK cannot reach the target; the arm holds",
}


MAX_SERVED = 200  # characters of what a policy server's policy says about itself


@register("controller")
def controller(f: dict) -> tuple[str, Text]:
    state = str(f.get("state", ""))
    if state == "aligning":
        detail = Text(
            f"move the leader: {f.get('worst_joint')} differs by "
            f"{f.get('worst_diff')} (tolerance {f.get('tolerance')})",
            style=WATCH,
        )
    elif state == "input_stale":
        detail = Text("no recent leader input", style=WATCH)
    elif state == "follower_fault":
        if str(f.get("stopped_by", "")).endswith(" silent"):
            detail = Text("no recent follower status", style=WATCH)
        else:
            detail = Text("follower latched; restart required", style=BAD)
    elif f.get("teleop_state", state) == "syncing":
        far = ", ".join(f"{j} {d:+g}" for j, d in f.get("syncing", {}).items())
        detail = Text(
            "teleop: syncing leader" + (f" ({far})" if far else ""), style=WATCH
        )
        if (left := f.get("sync_hold_s")) is not None:
            detail.append(f" (hold {left:g} s)", WATCH)
    elif f.get("pickup"):  # a policy's teleop takes the joints over one by one
        far = ", ".join(f"{j} {d:+g}" for j, d in f["pickup"].items())
        detail = Text(f"teleop: move the leader to the held joints: {far}", style=WATCH)
    elif state in POSE_STATES and "engaged" in f:  # pose_ik: what the operator does
        detail = Text(POSE_STATES[state], style=WATCH)
        if f.get("position_error_mm") is not None:
            detail.append(
                f"  (IK error {f['position_error_mm']} mm, {f['rotation_error_deg']} deg)"
            )
    elif state == "disconnected":  # said below, also beside a teleop pickup
        detail = Text()
    else:
        detail = Text(
            key_values(
                f,
                (
                    "state",
                    "tolerance",
                    "worst_joint",
                    "worst_diff",
                    "home",
                    "pickup",
                    "policy",
                    "slow_inference",
                    "stale_drops",
                    "hook_error",
                    "hooks",
                    "log",
                    "policy_load",
                    "reconnected",
                ),
            )
        )
    if state == "disconnected":  # from the policy server
        detail = joined([detail, Text(str(f.get("error")), style=WATCH)])
    if slow := f.get("slow_inference"):
        detail = joined([detail, Text(f"slow inference: {slow}", style=WATCH)])
    if drops := f.get("stale_drops"):
        detail = joined([detail, Text(f"stale drops: {drops}", style=WATCH)])
    if f.get("home"):  # the saved pose `home` moves this pair to
        detail = joined([detail, Text("home pose: ") + Text(f"{f['home']}.yaml", HOME)])
    if f.get("sync_timeout"):
        detail = joined([detail, Text("teleop sync timed out", style=WATCH)])
    if hook_error := f.get("hook_error"):
        detail = joined([detail, Text(f"hook error: {hook_error}", style=WATCH)])
    load = f.get("policy_load") or {}
    if load.get("state") == "refused":  # until the next start or load
        text = f"policy not loaded: {load.get('error')}"
        detail = joined([detail, Text(text, style=WATCH)])
    if (served := f.get("reconnected")) is not None:  # until the next start
        text = "policy server connected again"
        if served:  # what its policy says about itself: is it the one wanted?
            text += f": {json.dumps(served, ensure_ascii=False)}"
            text = text if len(text) <= MAX_SERVED else text[: MAX_SERVED - 1] + "…"
        detail = joined([detail, text])
    if log := f.get("log"):  # where the tracebacks are
        detail = joined([detail, f"log: {log}"])
    return state, detail


def _source(f: dict, work: bool = False) -> tuple[str, Text]:
    age = f.get("age_ms")
    state = "no samples" if age is None else "stale" if age >= 500 else "streaming"
    detail = joined(
        [
            f"{f.get('rate_hz', 0)} Hz",
            Text(f"age {age} ms", style=WATCH if age is None or age >= 500 else ""),
            _work(f) if work else None,
            _home(f) if f.get("home") else None,
            Text(f"home error: {f['home_error']}", style=BAD)
            if f.get("home_error")
            else None,
            Text(f"sync rejected: {f['sync_rejected']}", style=BAD)
            if f.get("sync_rejected")
            else None,
            Text(f"misses {f['misses']}", style=WATCH) if f.get("misses") else None,
            Text(f"seams {f['seams']}  recoveries {f['recoveries']}", style=WATCH)
            if f.get("seams") or f.get("recoveries")
            else None,
            Text(f"bands {f['bands']}", style=WATCH) if f.get("bands") else None,
            _gc(f),
        ]
    )
    if f.get("current_mA"):  # actuated leader: sent/measured mA of the pushed joints
        detail.append(
            "\nmA sent/measured: "
            + "  ".join(f"{j} {c[0]}/{c[1]}" for j, c in f["current_mA"].items()),
            style="dim",
        )
    if rest := f.get("trigger_rest"):
        detail.append(
            "\ntrigger_rest: " + ", ".join(f"{j} {v:g}" for j, v in rest.items()),
            style="dim",
        )
    return state, detail


RENDERERS["sensor"] = _source  # a camera's read waits for its next frame: no work time
RENDERERS["input"] = partial(_source, work=True)


@register("recorder")
def recorder(f: dict) -> tuple[str, Text]:
    detail = joined(
        [
            f"episodes {f.get('episodes')}",
            f"saving {f['pending_saves']} queued" if f.get("pending_saves") else None,
            Text(f"task '{f['task']}'", style="bold cyan") if f.get("task") else None,
            f"{f.get('rows')} rows  {f.get('elapsed_s')} s"
            if f.get("state") == "recording"
            else None,
            Text(
                "missing " + ", ".join(f"{k}:{v}" for k, v in f["missing"].items()),
                style=WATCH,
            )
            if f.get("missing")
            else None,
            Text(
                "no command "
                + ", ".join(f"{k}:{v}" for k, v in f["no_action"].items()),
                style=WATCH,
            )
            if f.get("no_action")
            else None,
        ]
    )
    return str(f.get("state", "")), detail


COMMANDS = (
    "start <task>",
    "stop",
    "save",
    "discard",
    "home",
    "estop",
    "release",
    "quit",
)


def home_available(status: dict | None) -> bool:
    """Whether a controller reports a saved home pose (else `home` is inactive)."""
    nodes = (status or {}).get("nodes", {})
    return any(
        item.get("role") == "controller" and item.get("fields", {}).get("home")
        for item in nodes.values()
    )


def command_line(home: bool, commands: Iterable[str] = COMMANDS) -> Text:
    """The help line; `home` is struck through when no home pose is configured."""
    out = Text(style="dim")
    for k, command in enumerate(commands):
        if k:
            out.append(" | ")
        if command.startswith(("home", "h:")) and not home:
            out.append(command, style="strike")
            out.append(" (no home pose)")
        else:
            out.append(command)
    return out


def node_table(status: dict | None, now_ns: int) -> Table:
    table = Table(expand=True, show_edge=False, pad_edge=False)
    table.add_column("node", style="bold", no_wrap=True)
    table.add_column("role", style="dim", no_wrap=True)
    table.add_column("state", no_wrap=True)
    table.add_column(
        "detail", overflow="fold", ratio=1
    )  # the other columns fit their content
    nodes = (status or {}).get("nodes", {})
    order = {r: i for i, r in enumerate(ROLE_ORDER)}
    for name, item in sorted(
        nodes.items(), key=lambda kv: (order.get(kv[1].get("role"), 99), kv[0])
    ):
        role = item.get("role", "?")
        age_s = (now_ns - item.get("t_ns", 0)) / 1e9
        if age_s > STALE_S:
            table.add_row(
                name,
                role,
                Text(f"no status {age_s:.0f} s", style="bold red"),
                "node stopped or blocked?",
            )
            continue
        state, detail = RENDERERS.get(role, generic)(item.get("fields", {}))
        table.add_row(
            name,
            role,
            Text(state, style=LEVEL_STYLE.get(item.get("level", "ok"), "")),
            detail,
        )
    if not nodes:
        table.add_row("-", "-", Text("waiting for nodes", style="yellow"), "")
    return table


def render(
    status: dict | None,
    messages: Iterable[Text | str],
    prompt: Text | str,
    now_ns: int | None = None,
    title: str = "roboloom",
    log_path: Path | None = None,
    keys: str | Text | None = None,
) -> RenderableType:
    now = time.monotonic_ns() if now_ns is None else now_ns
    header = Text(title, style="bold")
    if status:
        config = Path(status.get("config", ""))
        header.append(
            f"  {config.parent.name}/{config.name}  mode={status.get('mode')}",
            style="dim",
        )
    if log_path is not None:
        header.append(f"  log: {log_path}", style="dim")
    lines = list(messages)[-8:]
    log = (
        Group(*(m if isinstance(m, Text) else Text(m) for m in lines))
        if lines
        else Text("")
    )
    if keys is None:
        help_line = command_line(home_available(status))
    else:
        help_line = keys if isinstance(keys, Text) else Text(keys, style="dim")
    return Group(
        header,
        Panel(node_table(status, now), title="nodes", border_style="blue"),
        Panel(log, title="messages", border_style="dim", height=10),
        help_line,
        prompt if isinstance(prompt, Text) else Text(prompt),
    )


def is_save_failure(report: dict) -> bool:
    """A failed write, including synchronous saves that dropped the episode."""
    command = report.get("command")
    return "error" in report and (
        command == "saved"
        or (command == "save" and bool(report.get("cause") or report.get("dropped")))
    )


def save_failure_message(
    report: dict, *, number: int | None = None, task: str = ""
) -> str:
    task = report.get("task") or task
    if number is not None:
        episode = f"episode #{number} {task!r}"
    elif report.get("command") == "save":
        episode = "the episode"
    elif report.get("save_id") is None:
        episode = f"an episode left from an earlier run ({task!r})"
    else:
        episode = f"episode {task!r}"

    cause = report.get("cause")
    if cause:
        message = f"{episode} was not saved ({cause})"
    else:
        error = str(report["error"])
        if error.startswith("the episode was not saved"):
            message = episode + error.removeprefix("the episode")
        elif "was not saved" in error:
            message = f"{episode}: {error}"
        else:
            message = f"{episode} was not saved: {error}"

    if kept := report.get("kept"):
        if cause or f"kept in {kept}" not in message:
            message += f"; kept in {kept}, retried the next time the dataset is opened for recording"
    elif cause and report.get("dropped"):
        message += "; dropped"
    return message


def describe_report(report: dict) -> Text:
    """One message line for a recorder report, session warning or Session note."""
    if "note" in report:
        style = {"warn": "yellow", "error": "bold red"}.get(report.get("level", ""), "")
        return Text(str(report["note"]), style=style)
    if "warning" in report:
        return Text(
            f"{report.get('command', '')} not started: {report['warning']}",
            style="bold yellow",
        )
    if report.get("command") == "recorder_closed":
        return Text("the recorder stopped", style="bold red")
    if is_save_failure(report):
        return Text(save_failure_message(report), style="bold red")
    if "error" in report:
        return Text(
            f"{report.get('command', '')} failed: {report['error']}", style="bold red"
        )
    if "saved_frames" in report:
        m = report.get("metrics", {})
        missing = {
            k: round(v * 100, 1) for k, v in m.get("missing_rate", {}).items() if v
        }
        ticks = list((m.get("control_interval_ms") or {}).values())  # per follower
        p99 = max((t.get("p99", 0) for t in ticks), default=0)
        worst = max((t.get("max", 0) for t in ticks), default=0)
        if report.get("command") == "saved":
            saved = (
                f"saved dataset episode {report['index']} '{report['task']}' "
                f"({report['saved_frames']} frames)"
            )
        else:
            saved = f"saved {report['saved_frames']} frames"
            # a synchronous save gives the number of episodes in the dataset after it
            if held := report.get("episodes"):
                saved += f" (dataset episode {held - 1})"
        text = f"{saved}  tick p99 {p99:.1f} ms max {worst:.1f} ms"
        if missing:
            text += f"  missing % {missing}"
        if report.get("label"):
            text += f"  labelled {report['label']}"
        if report.get("fields"):
            text += f"  {describe_fields(report['fields'])}"
        return Text(text, style="green")
    if report.get("ok"):
        command = report.get("command", "")
        if command == "save" and report.get("queued"):
            return Text(f"queued for save ({report['pending']} pending)", style="cyan")
        if command == "start":
            return Text(f"recording '{report.get('task', '')}'", style="cyan")
        if command == "stop":
            rows = report.get("metrics", {}).get("rows")
            return Text(f"stopped ({rows} rows); save or discard", style="cyan")
        if command == "home":
            return Text("home: moving to the saved pose", style="magenta")
        if command == "load_policy":
            return Text("loading the policy; the followers hold", style="cyan")
        return Text(f"{command} done", style="dim")
    if "follower_mode" in report:
        style = "bold red" if report["follower_mode"] in ("FAULT", "ESTOP") else "cyan"
        reason = f" ({report['reason']})" if report.get("reason") else ""
        name = report.get("follower", "follower")
        return Text(f"{name} -> {report['follower_mode']}{reason}", style=style)
    return Text(str(report))
