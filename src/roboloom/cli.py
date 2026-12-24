"""The `roboloom` command: a thin layer over `roboloom.setup` and `roboloom.runtime.Session`."""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import shlex
import sys
import tempfile
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .agent_skills import TARGETS as SKILL_TARGETS
from .config import (
    INFER_OPTION,
    Experiment,
    Option,
    RobotConfig,
    declared_options,
    is_configuration,
    load_config,
    load_experiment,
    parse_change,
    read_config,
    resolve_config,
    select_options,
    with_changes,
)
from .errors import Cancelled, ConfigError, RoboloomError
from .recording.episodes import LABELS
from .recording.video import (
    check_video_encoding,
    normalize_video_codec,
    video_codec_names,
)
from .runtime.flow import build_flow, hook_nodes
from .version import version

if TYPE_CHECKING:
    from .runtime.session import Session
    from .ui.launcher import LaunchPlan

# Subcommands whose first word may name the configuration (a robot under .roboloom/ or a
# YAML file). Commands without other positional words always read it as one.
CONFIGURED = {
    "check-dataset",
    "check-policy",
    "delete-episodes",
    "label",
    "results",
    "convert-handheld",
    "launch",
    "run",
    "record",
    "infer",
    "validate",
    "session",
    "commission",
    "watchdog-test",
    "check-hold",
    "gravity-check",
    "tune-gravity",
    "capture-pose",
    "setup",
}
ONLY_CONFIG = {
    "setup",
    "launch",
    "run",
    "record",
    "infer",
    "validate",
    "convert-handheld",
    "check-dataset",
    "check-policy",
    "results",
}
LAST = "last"  # `label last`: the newest episode of the dataset
SESSION_OPERATIONS = (
    "start",
    "stop",
    "save",
    "discard",
    "estop",
    "release",
    "home",
    "quit",
    # a policy with `teleop:` (runtime.node.COMMANDS)
    "teleop",
    "policy",
    "stop_teleop",
    "load_policy",
)


class _SessionInterrupted(RoboloomError):
    """A plain session ended after Ctrl-C."""


class _Removed(argparse.Action):
    """`--hardware` is gone: real devices are the default; say so instead of ignoring it."""

    def __init__(self, option_strings, dest, **kwargs):
        super().__init__(option_strings, dest, nargs=0, help=argparse.SUPPRESS)

    def __call__(self, parser, namespace, values, option_string=None):
        parser.error(
            "--hardware is no longer needed: real devices are the default; "
            "pass --mock for mock devices"
        )


def _dataset_root(args: argparse.Namespace) -> Path:
    """The dataset a command names: a dataset directory, or the robot's dataset (with
    the options given, which are part of its name)."""
    target = Path(args.config) if args.config else None
    if target is None or not (target / "meta" / "info.json").exists():
        target = Path(_load(args).output)
    return target


def _names(text: str) -> list[str]:
    return [n.strip() for n in text.split(",") if n.strip()]


class _VersionAction(argparse.Action):
    """Evaluate `version()` only when `--version` is requested."""

    def __init__(
        self,
        option_strings,
        dest=argparse.SUPPRESS,
        default=argparse.SUPPRESS,
        **kwargs,
    ):
        super().__init__(option_strings, dest=dest, default=default, nargs=0, **kwargs)

    def __call__(self, parser, namespace, values, option_string=None):
        print(f"{parser.prog} {version()}")
        parser.exit()


def _episode(text: str) -> int | str:
    """The episode `label` names: its index in the dataset, or LAST."""
    try:
        return text if text == LAST else int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"expected an episode's index in the dataset or {LAST}, not {text!r}"
        ) from None


def _starts_with_episode(words: list[str]) -> bool:
    """`label 3 ...` or `label last ...`. `last` followed by an episode is a robot or a
    dataset directory of that name."""
    following = words[1] if len(words) > 1 else ""
    return words[0].isdigit() or (
        words[0] == LAST and not (following == LAST or following.isdigit())
    )


def _with_config(argv: list[str]) -> list[str]:
    """Move an optional leading configuration word into `--config`, so `roboloom run`,
    `roboloom run rakuda2` and `roboloom commission follower` all parse."""
    if not argv or (
        argv[0].startswith("-") and argv[0] not in ("-h", "--help", "-V", "--version")
    ):
        argv = ["launch", *argv]  # `roboloom`, `roboloom --mock`: the launcher
    elif argv[0] not in CONFIGURED and is_configuration(argv[0]):
        argv = ["launch", *argv]  # `roboloom rakuda2`
    command, rest = argv[0], argv[1:]
    if command not in CONFIGURED or not rest or rest[0].startswith("-"):
        return argv
    word = rest[0]
    if (
        command in ONLY_CONFIG
        or (command == "session" and word not in SESSION_OPERATIONS)
        or (command == "label" and not _starts_with_episode(rest))
        or (command == "delete-episodes" and not word.isdigit())
        or is_configuration(word)
    ):
        return [command, "--config", word, *rest[1:]]
    return argv


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="roboloom",
        description="Without a command: the launcher (choose operation and options).",
    )
    parser.add_argument(
        "-V",
        "--version",
        action=_VersionAction,
        help="show program's version number and exit",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    # --config: the robot under .roboloom/ (optional when there is only one) or a YAML file
    configured = argparse.ArgumentParser(add_help=False)
    configured.add_argument("--config", default=None, help=argparse.SUPPRESS)
    configured.add_argument("--hardware", action=_Removed)
    # devices: launch options and mock/hardware
    devices = argparse.ArgumentParser(add_help=False)
    for selection in ("sensors", "observe"):
        devices.add_argument(
            "--" + selection,
            type=lambda value: [n.strip() for n in value.split(",") if n.strip()],
            default=None,
        )
    devices.add_argument(
        "--video-codec",
        default=None,
        metavar="CODEC",
        help="codec of storage: video images: "
        + ", ".join(video_codec_names())
        + " (default: the recorder YAML, else the saved videos', else h264)",
    )
    devices.add_argument(
        "--experiment",
        metavar="NAME",
        help="an experiment: configs/roboloom/NAME.yaml of this project, or a file. "
        "It gives the robot, the options, what its nodes are given (the policy), "
        "where the episodes go, and for launch/record/infer the task, length, episodes and "
        "home (words given here win)",
    )
    devices.add_argument(
        "--with",
        dest="with_",
        type=_names,
        default=None,
        metavar="A,B",
        help="enable these options (and what they require)",
    )
    devices.add_argument(
        "--without",
        type=_names,
        default=None,
        metavar="A,B",
        help="disable these options (also ones enabled by default)",
    )
    devices.add_argument(
        "--mock", action="store_true", help="mock devices instead of the hardware"
    )
    # single values, for the commands that run a configuration as it is written (not those
    # that write EEPROM or torque a motor by themselves)
    changes = argparse.ArgumentParser(add_help=False)
    changes.add_argument(
        "--set",
        dest="set_",
        action="append",
        metavar="PATH=VALUE",
        help="change one value of a node, as an experiment file's `nodes` would: "
        "controllers.policy.rate_hz=5, controllers.policy.kwargs.checkpoint=PATH, "
        "recorder.min_free_gb=1; may be repeated, and wins over the experiment",
    )
    init = sub.add_parser(
        "init", help="create .roboloom/<robot>/ from the robot's configuration template"
    )
    init.add_argument("robot")
    init.add_argument("--root", default=".roboloom")
    init.add_argument(
        "--template",
        default=None,
        metavar="PACKAGE_OR_DIR",
        help="a template that roboloom does not ship: a package holding template/ "
        "(my_lab.robots.arm) or a directory; the project is named after ROBOT",
    )
    init.add_argument(
        "--update",
        action="store_true",
        help="bring an existing project up to the installed template: add missing "
        "files, replace unchanged copies, list what edited files lack (measured and "
        "edited files are never overwritten)",
    )
    probe_cmd = sub.add_parser(
        "probe",
        help=(
            "read-only inspection of a Dynamixel bus, a PiPER arm on a CAN interface, "
            "or a Pika Gripper or Sense (--device pika, pika_sense)"
        ),
    )
    probe_cmd.add_argument(
        "port", help="serial port (Dynamixel, Pika) or CAN interface (PiPER)"
    )
    probe_cmd.add_argument(
        "--device",
        choices=("dynamixel", "pika", "pika_sense"),
        default="dynamixel",
        help=(
            "what is on a serial port: dynamixel (default), pika (Gripper) or pika_sense "
            "(a CAN interface is a PiPER)"
        ),
    )
    probe_cmd.add_argument(
        "--ids", type=lambda text: [int(x) for x in text.split(",")], default=None
    )
    probe_cmd.add_argument("--baudrate", type=int, default=1_000_000)
    setup_cmd = sub.add_parser(
        "setup",
        parents=[configured],
        help=(
            "find which CAN interface, serial port and tracker is which PiPER, Pika "
            "Gripper and Pika Sense, and write them into the configuration (read-only "
            "on the devices)"
        ),
    )
    setup_cmd.add_argument(
        "--step",
        type=_names,
        default=None,
        metavar="A,B",
        help="run only these steps: check, can, arms, senses, trackers, grippers, "
        "validate (default: all, in this order)",
    )
    com = sub.add_parser(
        "commission",
        parents=[configured, devices],
        help="Dynamixel: write the Operating Mode / Current Limit a node expects (EEPROM)",
    )
    com.add_argument("node")
    wd = sub.add_parser(
        "watchdog-test",
        parents=[configured, devices],
        help="Dynamixel bench test: does the Bus Watchdog stop a current-mode motor (torques it)",
    )
    wd.add_argument("node")
    wd.add_argument("joint")
    wd.add_argument("--current-mA", type=float, default=30.0)
    hold = sub.add_parser(
        "check-hold",
        parents=[configured, devices],
        help="bench test: does a follower keep its pose once roboloom stops commanding it "
        "(torques it; measures an unknown `unattended`)",
    )
    hold.add_argument("follower")
    hold.add_argument(
        "--tolerance",
        type=float,
        required=True,
        help="largest change still counted as holding, in the follower's unit",
    )
    hold.add_argument("--seconds", type=float, default=10.0)
    gc = sub.add_parser(
        "gravity-check",
        parents=[configured, devices],
        help="Dynamixel leader: release the arm with and without gravity compensation and compare (torques it)",
    )
    gc.add_argument("node")
    gc.add_argument("group", help="control group, e.g. right_arm")
    gc.add_argument("--poses", type=int, default=3)
    gc.add_argument(
        "--scales",
        type=lambda text: [float(x) for x in text.split(",")],
        default=[1.0, 0.0],
        help="multiples of the configured gains to try at each pose, e.g. 1,0,2,-2",
    )
    tune = sub.add_parser(
        "tune-gravity",
        parents=[configured, devices],
        help="Dynamixel leader: tune gravity compensation joint by joint with a live guide (torques the arm)",
    )
    tune.add_argument("node")
    tune.add_argument("group", help="gravity_comp group, e.g. right_arm")
    calib = sub.add_parser(
        "calibrate-joints",
        help="Dynamixel: record zero counts at the URDF zero pose (read-only)",
    )
    calib.add_argument("calibration")
    calib.add_argument("--joints", type=lambda text: text.split(","), default=None)
    travel = sub.add_parser(
        "measure-travel",
        help="Dynamixel: record each joint's travel while moving the limp arm (read-only)",
    )
    travel.add_argument("calibration")
    travel.add_argument("--out", required=True)
    pose = sub.add_parser(
        "capture-pose",
        parents=[configured, devices],
        help="save a follower's current pose as poses/<follower>/<name>.yaml (for home)",
    )
    pose.add_argument(
        "pose",
        nargs="+",
        metavar="[FOLLOWER] NAME",
        help="the follower node (may be omitted when there is one) and the pose name",
    )
    pose.add_argument("--force", action="store_true", help="replace an existing pose")
    ident = sub.add_parser(
        "identify-gravity",
        help="Dynamixel: collect holding currents and fit a gravity model",
    )
    ident.add_argument("calibration")
    ident.add_argument("--out", required=True)
    ident.add_argument(
        "--data", default=None, help="npz of holding currents (default: next to --out)"
    )
    ident.add_argument(
        "--collect",
        action="store_true",
        help="collect new poses first (torques the arm)",
    )
    ident.add_argument("--hardware", action=_Removed)
    ident.add_argument(
        "--delta", type=int, default=30, help="approach offset in counts"
    )
    ident.add_argument("--max-rms-mA", type=float, default=15.0)
    sub.add_parser(
        "validate",
        parents=[configured, devices, changes],
        help="check a configuration, its dora dataflow and that its policy and hooks "
        "can be imported (opens no device)",
    )
    sub.add_parser(
        "launch",
        parents=[configured, devices, changes],
        help="the launcher: choose the operation and options, then start (default)",
    )
    run_cmd = sub.add_parser(
        "run",
        parents=[configured, devices, changes],
        help="start the dataflow with the operator screen (many episodes)",
    )
    run_cmd.add_argument(
        "--plain",
        action="store_true",
        help="line-by-line prompt instead of the fixed screen",
    )
    rec = sub.add_parser(
        "record",
        parents=[configured, devices, changes],
        help="record episodes of a fixed length (default: one) and exit",
    )
    rec.add_argument(
        "--plain", action="store_true", help="record without the operator screen"
    )
    rec.add_argument("--task", help="task text stored with every frame")
    rec.add_argument("--seconds", type=float)
    rec.add_argument("--episodes", type=int)
    rec.add_argument(
        "--home",
        nargs="?",
        const=True,
        default=False,
        metavar="NAME",
        help="move to the controller's default or named home pose before every episode",
    )
    inf = sub.add_parser(
        "infer",
        parents=[configured, devices, changes],
        help="run a learned policy for fixed-length episodes (enables option `policy`)",
    )
    inf.add_argument(
        "--plain", action="store_true", help="infer without the operator screen"
    )
    inf.add_argument("--seconds", type=float)
    inf.add_argument(
        "--steps",
        type=int,
        help="end each episode after this many actions of the policy, instead of "
        "--seconds",
    )
    inf.add_argument("--episodes", type=int)
    inf.add_argument(
        "--home",
        nargs="?",
        const=True,
        default=False,
        metavar="NAME",
        help="move to the policy's default or named home pose before every episode",
    )
    inf.add_argument(
        "--policy", help="module:callable returning the policy (default: the YAML's)"
    )
    inf.add_argument(
        "--policy-kwargs", type=json.loads, default=None, help="JSON arguments"
    )
    inf.add_argument("--task", help="task given to the policy; with it, runs are saved")
    for command in (rec, inf):
        command.add_argument(
            "--confirm",
            action="store_true",
            help="after every episode, ask whether to save or discard it",
        )
    conv = sub.add_parser(
        "convert-handheld",
        parents=[configured],
        help="turn a hand-held recording (no followers) into relative pose actions "
        "for training",
    )
    conv.add_argument(
        "--action",
        choices=("delta", "relative-chunk"),
        default="delta",
        help="delta: one step inv(P[t]) P[t+1]; relative-chunk: inv(P[t]) P[t+k], "
        "k=1..horizon, in one row (train with chunk_size 1)",
    )
    conv.add_argument("--horizon", type=int, default=16, help="for relative-chunk")
    conv.add_argument(
        "--hands", type=_names, default=None, metavar="A,B", help="default: every pose"
    )
    conv.add_argument(
        "--max-gap", type=int, default=3, help="untracked rows filled per gap"
    )
    conv.add_argument("--output", help="default: <output>-<action> of the recording")
    conv.add_argument("--repo-id", help="default: <repo_id>-<action>")
    check = sub.add_parser(
        "check-dataset",
        parents=[configured, devices],
        help="is a recorded dataset whole, and which rows are not valid (reads only); "
        "names a robot (its dataset, with --with/--without as recorded) or a "
        "dataset directory",
    )
    check.add_argument(
        "--recover",
        action="store_true",
        help="first undo a save that was interrupted (the half-written episode)",
    )
    offline = sub.add_parser(
        "check-policy",
        parents=[configured, devices],
        help="give a recorded episode to a policy and its hooks and compare their "
        "commands with the recorded ones (opens no device)",
    )
    offline.add_argument(
        "--dataset", required=True, metavar="DIR", help="the recorded dataset"
    )
    offline.add_argument(
        "--episode", type=int, required=True, help="the episode's index in the dataset"
    )
    offline.add_argument(
        "--policy", help="module:callable returning the policy (default: the YAML's)"
    )
    offline.add_argument(
        "--policy-kwargs", type=json.loads, default=None, help="JSON arguments"
    )
    offline.add_argument(
        "--out", metavar="DIR", help="write rows.parquet, one row per action, here"
    )
    cut = sub.add_parser(
        "delete-episodes",
        parents=[configured, devices],
        help="copy a dataset without some of its episodes, with the verdicts, notes and "
        "policy records of the others; names a robot (its dataset, with --with/--without "
        "as recorded) or a dataset directory, which is not changed",
    )
    cut.add_argument(
        "episodes", nargs="+", type=int, help="the episodes' indices in the dataset"
    )
    cut.add_argument(
        "--output", required=True, metavar="DIR", help="the new dataset's directory"
    )
    cut.add_argument(
        "--reason", metavar="TEXT", help="kept in the new dataset's meta/roboloom.json"
    )
    sess = sub.add_parser(
        "session", parents=[configured], help="send one command to a running `run`"
    )
    sess.add_argument("operation", choices=SESSION_OPERATIONS)
    sess.add_argument(
        "task",
        nargs="?",
        default="",
        help="start: the task; home: the pose name; save: the episode's verdict "
        "(success or failure) and fields, quoted as one word: 'failure cause=slip'",
    )
    sess.add_argument(
        "changes",
        nargs="*",
        metavar="KEY=VALUE",
        help="load_policy: kwargs.<key>=<value> laid over the loaded policy's kwargs, "
        "factory=<module:callable> for another policy",
    )
    lab = sub.add_parser(
        "label",
        parents=[configured, devices],
        help="give a saved episode its verdict (an evaluation's success or failure), a "
        "note or named values; names a robot (its dataset, with --with/--without as "
        "recorded) or a dataset directory",
    )
    lab.add_argument(
        "episode",
        type=_episode,
        help="the episode's index in the dataset, or `last` for its newest one",
    )
    lab.add_argument("verdict", nargs="?", choices=LABELS)
    lab.add_argument("--note", help="free text kept with the verdict")
    lab.add_argument(
        "--field",
        action="append",
        metavar="NAME=VALUE",
        help="a named value kept with the episode, e.g. cause=slip (NAME= removes "
        "it); may be repeated",
    )
    counted = sub.add_parser(
        "results",
        parents=[configured, devices],
        help="how the runs of an evaluation went: every episode, and the successes by "
        "task, policy and field (reads the dataset's metadata only); names a robot (its "
        "dataset, with --with/--without as recorded) or a dataset directory",
    )
    counted.add_argument(
        "--by",
        nargs="+",
        action="extend",
        metavar="NAME",
        help="count by these: task, policy or the name of a field (default: all of them)",
    )
    counted.add_argument(
        "--csv", metavar="PATH", help="also write one line per run to this file"
    )
    serve = sub.add_parser(
        "serve-policy",
        help="serve a policy to a policy node with backend: server (--from its YAML)",
    )
    from .policy.remote import add_arguments as serve_arguments

    serve_arguments(serve)
    skills = sub.add_parser(
        "skills", help="the Agent Skill for coding agents (Claude Code, Codex, ...)"
    )
    skills.add_argument("action", choices=("install", "check", "path"))
    skills.add_argument(
        "--agent",
        choices=("all", *SKILL_TARGETS),
        default="all",
        help="which agents' skills directory (default: all)",
    )
    skills.add_argument("--root", default=".", help="the project root (default: .)")
    skills.add_argument(
        "--force", action="store_true", help="replace a copy that differs"
    )
    args, rest = parser.parse_known_args(
        _with_config(list(sys.argv[1:] if argv is None else argv))
    )
    if args.command == "label" and args.verdict is None and rest and rest[0] in LABELS:
        # Python 3.12.3 leaves an optional word that follows an option (`3 --note x success`)
        args.verdict = rest.pop(0)
    if args.command == "session" and args.operation != "load_policy":
        rest = [*args.changes, *rest]
    if rest:
        parser.error(f"unrecognized arguments: {' '.join(rest)}")
    try:
        _run_settings(args)
        _dispatch(args)
    except _SessionInterrupted:
        print(
            "interrupted: followers hold (ESTOP); restart to continue", file=sys.stderr
        )
        raise SystemExit(130) from None
    except Cancelled as exc:
        print(exc)
    except RoboloomError as exc:
        raise SystemExit(f"error: {exc}") from None


def _experiment(args: argparse.Namespace) -> Experiment | None:
    """The experiment the command line names (`--experiment`), loaded once, with the
    `--set` values laid over it. `--set` alone gives one without a name (`_named`)."""
    run = getattr(args, "experiment", None) or None
    if run is not None and not isinstance(run, Experiment):
        args.experiment = run = load_experiment(run)
    if changes := getattr(args, "set_", None):
        args.experiment = run = with_changes(run, map(parse_change, changes))
        args.set_ = None
    return run


def _named(args: argparse.Namespace) -> Experiment | None:
    """`_experiment` when there is a file: it says the options and how the run goes, which
    `--set` alone does not."""
    run = _experiment(args)
    return run if run is not None and run.name else None


def _run_settings(args: argparse.Namespace) -> None:
    """The experiment's robot when none is named; for `record` and `infer` also how
    the run goes: from the command line, else from the experiment, else the default."""
    if args.command == "serve-policy":
        return  # the server reads the file itself, without the robot's configuration
    run = _experiment(args)
    for option, key in (("policy", "factory"), ("policy_kwargs", "kwargs")):
        if run is None or getattr(args, option, None) is None:
            continue
        for path in run.set:  # the option would replace that value
            if path.startswith("controllers.") and path.split(".")[2] == key:
                raise ConfigError(
                    f"give --{option.replace('_', '-')} or --set {path}, not both"
                )
    if run is not None and getattr(args, "config", None) is None and run.robot:
        args.config = run.robot
    if args.command not in ("record", "infer"):
        return
    source = "the experiment" if _named(args) else "an experiment (--experiment)"
    if run is not None:
        for key in ("task", "episodes"):
            if getattr(args, key) is None:
                setattr(args, key, getattr(run, key))
        if args.home is False and run.home:
            args.home = run.home
        args.confirm = args.confirm or bool(run.confirm)
        # the length: what the command line says, else the file's seconds or steps
        if args.seconds is None and getattr(args, "steps", None) is None:
            args.seconds = run.seconds
            if args.command == "infer":
                args.steps = run.steps
            elif run.steps is not None:
                raise ConfigError(
                    f"record: experiment {run.name} gives steps, which count a "
                    "policy's actions; give --seconds"
                )
    steps = getattr(args, "steps", None)
    if steps is not None and args.seconds is not None:
        raise ConfigError("infer: give --seconds or --steps, not both")
    if steps is not None and steps < 1:
        raise ConfigError("infer: --steps must be at least 1")
    if args.seconds is None and steps is None:
        length = "--seconds or --steps" if args.command == "infer" else "--seconds"
        raise ConfigError(f"{args.command}: give {length}, or `seconds:` in {source}")
    if args.command == "record" and not args.task:
        raise ConfigError(f"record: give --task, or `task:` in {source}")
    args.task = args.task or ""
    if args.command == "infer" and args.confirm and not args.task.strip():
        raise ConfigError(f"infer: --confirm needs --task, or `task:` in {source}")
    args.episodes = args.episodes or 1


def _selection(args: argparse.Namespace, path: Path) -> tuple[str, ...] | None:
    """The options the command line asks for (None: the configuration's defaults)."""
    run = _experiment(args)
    with_ = [
        *(run.options or () if run else ()),
        *(getattr(args, "with_", None) or []),
    ]
    without = getattr(args, "without", None) or []
    options = _declared(path)
    if args.command in ("infer", "check-policy") and INFER_OPTION in options:
        with_.append(INFER_OPTION)
    if not with_ and not without:
        return None
    return select_options(options, with_, without)


def _declared(path: Path) -> dict[str, Option]:
    """The configuration's options, read without loading its nodes."""
    return declared_options(path)


def _load(args: argparse.Namespace) -> RobotConfig:
    path = resolve_config(args.config)
    return load_config(
        path,
        options=_selection(args, path),
        sensors=getattr(args, "sensors", None),
        observe=getattr(args, "observe", None),
        video_codec=getattr(args, "video_codec", None),
        mock=True if getattr(args, "mock", False) else None,
        experiment=_experiment(args),
    )


def _skills(args: argparse.Namespace) -> None:
    from . import agent_skills

    if args.action == "path":
        print(agent_skills.path())
        return
    targets = tuple(SKILL_TARGETS) if args.agent == "all" else (args.agent,)
    if args.action == "check":
        copies = agent_skills.check(args.root, targets)
        for copy in copies:
            print(copy.line())
        if any(c.state != "up to date" for c in copies):
            raise SystemExit("run `roboloom skills install --force` to update")
        return
    for copy in agent_skills.install(args.root, targets, force=args.force):
        done = "unchanged" if copy.state == "up to date" else "installed"
        print(f"{copy.target}: {copy.path} {done}")


def _dispatch(args: argparse.Namespace) -> None:
    from . import setup
    from .operator import TerminalOperator

    operator = TerminalOperator()
    if args.command == "skills":
        _skills(args)
        return
    if args.command == "serve-policy":
        from .policy import remote

        remote.run(args)
        return
    if args.command == "init":
        from .project import init_project, update_project

        make = update_project if args.update else init_project
        print(make(args.robot, args.root, args.template))
        return
    if args.command == "probe":
        from .probe import probe

        print(probe(args.port, args.ids, args.baudrate, device=args.device))
        return
    if args.command == "setup":
        from .setup.wizard import run_setup

        found = run_setup(resolve_config(args.config), operator, args.step)
        print(
            f"\nsetup: wrote {len(found.written)} value(s)"
            + (f", {len(found.notes)} note(s) above" if found.notes else "")
        )
        if found.valid is False:
            raise SystemExit(1)
        return
    if args.command == "commission":
        plan = setup.plan_commission(_load(args), args.node)
        if not plan.changes:
            print(f"{args.node}: EEPROM already matches the configuration")
            return
        print("\n".join(plan.lines()))
        written = setup.apply_commission(plan, operator)
        print(f"{args.node}: wrote and read back {written} values")
        return
    if args.command == "watchdog-test":
        result = setup.watchdog_test(
            _load(args), args.node, args.joint, operator, args.current_mA
        )
        print("\n".join(result.lines()))
        return
    if args.command == "check-hold":
        held = setup.check_hold(
            _load(args), args.follower, operator, args.tolerance, args.seconds
        )
        print("\n".join(held.lines()))
        return
    if args.command == "gravity-check":
        check = setup.gravity_check(
            _load(args), args.node, args.group, operator, args.poses, args.scales
        )
        print("\n".join(check.lines()))
        return
    if args.command == "tune-gravity":
        from .ui.tune import run

        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            raise ConfigError(
                "tune-gravity requires an interactive terminal; no device was opened"
            )
        tuned = _load(args)
        mode = "mock" if tuned.mock else "hardware"
        outcome = run(
            lambda: setup.open_tuning(tuned, args.node, args.group),
            f"tune-gravity  {args.node}.{args.group}  ({mode})",
        )
        print(outcome)
        return
    if args.command == "calibrate-joints":
        zeros = setup.calibrate_joints(args.calibration, operator, args.joints)
        print(
            f"recorded zeros for {len(zeros)} joints in {args.calibration}; "
            "check directions, then set confirmed: true"
        )
        return
    if args.command == "capture-pose":
        if len(args.pose) > 2:
            raise ConfigError("capture-pose takes [FOLLOWER] NAME")
        *follower, name = args.pose
        path = setup.capture_pose(
            _load(args),
            name,
            follower=follower[0] if follower else None,
            force=args.force,
        )
        print(
            f"saved {path}; select it with "
            f"home: {{pose: ../poses/{path.parent.name}/{path.name}}}"
        )
        return
    if args.command == "measure-travel":
        travel = setup.measure_travel(args.calibration, args.out, operator)
        print("\n".join(travel.lines()))
        return
    if args.command == "identify-gravity":
        fit = setup.identify_gravity(
            args.calibration,
            args.out,
            operator,
            data=args.data,
            collect=args.collect,
            delta=args.delta,
            max_rms_mA=args.max_rms_mA,
        )
        print("\n".join(fit.lines()))
        return
    if args.command == "check-policy":
        from .policy.offline import check_policy

        args.mock = True  # nothing is opened: no port or serial has to be filled in
        offline = check_policy(
            _load(args), args.dataset, args.episode, args.policy, args.policy_kwargs
        )
        print(offline.describe())
        if args.out:
            print(f"rows: {offline.write(args.out)}")
        if offline.error:
            raise SystemExit(1)
        return
    from .runtime.session import fifo_for, validate_flow

    if args.command == "session":
        # the FIFO belongs to the configuration file, whatever options the run chose
        cfg = load_config(resolve_config(args.config), mock=True)
        line = " ".join(x for x in (args.operation, args.task) if x)
        if args.operation == "load_policy":  # as JSON: a value may have spaces
            from .runtime.policy_load import parse_words

            words = [x for x in (args.task, *args.changes) if x]
            line = json.dumps({"command": args.operation, **parse_words(words)})
        send_session(fifo_for(cfg), line)
        return
    if args.command == "convert-handheld":
        from .handheld.convert import convert

        cfg = load_config(resolve_config(args.config))
        source = Path(cfg.output)
        report = convert(
            source,
            args.output or source.with_name(f"{source.name}-{args.action}"),
            args.repo_id or f"{cfg.repo_id}-{args.action}",
            action=args.action,
            horizon=args.horizon,
            hands=args.hands,
            max_gap=args.max_gap,
            source_repo_id=cfg.repo_id,
        )
        print(report.describe())
        return
    if args.command == "label":
        from .recording import episodes

        target = _dataset_root(args)
        try:
            fields = dict(episodes.parse_field(text) for text in args.field or ())
            if args.episode == LAST:
                args.episode = episodes.last(target)
                known = episodes.read(target).get(args.episode, {})
                print(
                    f"last: dataset episode {args.episode}"
                    + (
                        f", {known['task']!r}, saved {known['saved']}"
                        if "saved" in known
                        else " (no record)"
                    )
                )
            record = episodes.label(
                target, args.episode, args.verdict, args.note, fields
            )
        except ValueError as exc:
            raise ConfigError(str(exc)) from exc
        named = episodes.describe_fields(record.get("fields") or {})
        print(
            f"episode {args.episode} of {target}: {record['label'] or 'not labelled'}"
            + (f" ({record['note']})" if record.get("note") else "")
            + (f", {named}" if named else "")
        )
        print(episodes.summary(target, episodes.total(target)))
        return
    if args.command == "results":
        from .recording import results

        target = _dataset_root(args)
        try:
            rows = results.table(target)
            text = results.describe(rows, args.by)
        except ValueError as exc:
            raise ConfigError(str(exc)) from exc
        print(f"dataset: {target}\n{text}")
        if args.csv:
            try:
                results.write_csv(rows, args.csv)
            except OSError as exc:
                raise ConfigError(f"cannot write {args.csv}: {exc.strerror}") from exc
            print(f"wrote {args.csv}")
        return
    if args.command == "check-dataset":
        from .recording.check import check_dataset

        target = _dataset_root(args)
        checked = check_dataset(target, recover=args.recover)
        print(checked.describe())
        if not checked.ok:
            raise SystemExit(1)
        return
    if args.command == "delete-episodes":
        from .recording import edit, episodes

        target = _dataset_root(args)
        try:
            kept = edit.renumber(episodes.total(target), args.episodes)
            made = edit.delete_episodes(target, args.episodes, args.output, args.reason)
        except (ValueError, OSError) as exc:
            raise ConfigError(str(exc)) from exc
        print(made.describe())
        print(f"renumbered: {edit.describe_renumbering(kept)}")
        # `mv` onto a directory (kept from an earlier deletion) would move into it
        names = (f"{target}.before{n}" for n in ("", *range(2, 1000)))
        aside = next(name for name in names if not os.path.lexists(name))
        old, new = shlex.quote(str(target)), shlex.quote(args.output)
        print(
            f"{target} is unchanged. To go on recording into the new dataset, give it "
            f"that name:\n  mv {old} {shlex.quote(aside)} && mv {new} {old}"
        )
        return
    if args.command == "validate":
        from .runtime.factory_check import check_factories

        cfg = _load(args)
        with tempfile.TemporaryDirectory(prefix="roboloom-flow-") as directory:
            validate_flow(cfg, Path(directory))
        codec = check_video_encoding(cfg)
        check_factories(cfg)
        options = ", ".join(cfg.options) or "none"
        print(
            f"Valid: {cfg.path} ({len(build_flow(cfg)['nodes'])} nodes; "
            f"options: {options}; dataset: {cfg.repo_id}"
            + (f"; video codec: {codec}" if codec else "")
            + ")"
        )
        experiment = _experiment(args)
        if experiment is not None and experiment.dataset_from:  # episodes of both
            print(
                f"note: dataset {cfg.repo_id} ({cfg.output}) comes from "
                f"{experiment.dataset_from}"
            )
        for controller in cfg.controllers.values():
            for note in getattr(controller, "notes", list)():
                print(f"note: {note}")
        return
    _operate(args)


def _operate(args: argparse.Namespace) -> None:
    """run / record / infer / the launcher. `roboloom` without a robot starts with the
    robot list; the options screen's Back returns to it."""
    from .ui.launcher import BACK, choose_robot

    input_terminal = sys.stdin.isatty()
    if getattr(args, "confirm", False) and not input_terminal:
        raise ConfigError(f"{args.command}: --confirm requires a terminal on stdin")
    terminal = input_terminal and sys.stdout.isatty()
    if args.command == "launch" and not terminal:
        raise ConfigError("the launcher needs an interactive terminal; use run --plain")
    pick = args.command == "launch" and args.config is None
    while True:
        if pick:
            robot = choose_robot()
            if robot is None:
                print("cancelled; nothing was started")
                return
            args.config = robot
        if _operate_robot(args, terminal, back=pick) != BACK:
            return


def _experiment_options(
    args: argparse.Namespace, path: Path, chosen: tuple[str, ...]
) -> tuple[str, ...]:
    """The options the launcher opens an experiment with: `chosen`, or what `infer` would
    choose when the file is one for `infer` that leaves out the policy, which `infer`
    turns on by itself. It counts a policy's actions, or names nodes that only come with
    the policy."""
    run = _named(args)
    if run is None or INFER_OPTION in chosen:
        return chosen
    try:
        infer = argparse.Namespace(**{**vars(args), "command": "infer"})
        with_policy = _selection(infer, path)
    except ConfigError:  # not together with the options given: none is dropped
        return chosen
    if with_policy is None or INFER_OPTION not in with_policy:
        return chosen  # not declared, or `--without policy`

    def loads(selected: tuple[str, ...]) -> bool:
        try:
            read_config(path, selected, experiment=run)
        except (ValueError, TypeError, OSError):
            return False
        return True

    if run.steps is not None or (not loads(chosen) and loads(with_policy)):
        return with_policy
    return chosen


def _launcher_plan(
    args: argparse.Namespace,
    path: Path,
    given: tuple[str, ...] | None,
    options: dict[str, Option],
    last: LaunchPlan | None,
) -> LaunchPlan:
    """What the launcher opens with for `roboloom [launch]`: the last launch, with what
    the command line and its experiment say laid over it. `given`: `_selection`."""
    from .ui.launcher import LaunchPlan

    run = _named(args)
    plan = last or LaunchPlan(options=select_options(options))
    changes: dict[str, Any] = {}
    if given is not None or run is not None:
        # the sensors chosen last time belong to the options of last time
        changes.update(sensors=None, observe=None, policy_before_infer=None)
        chosen = select_options(options) if given is None else given
        changes["options"] = _experiment_options(args, path, chosen)
    given_now = _experiment(args)  # also what `--set` alone gives
    for settings in given_now.nodes.values() if given_now is not None else ():
        for key in ("observe", "video_codec"):
            if not isinstance(settings, str) and key in settings:
                changes[key] = None  # the last launch's would win over this one
    for key in ("sensors", "observe", "video_codec"):
        if (value := getattr(args, key, None)) is not None:
            changes[key] = value
    if "video_codec" in changes:  # the launcher has no button for an alias
        changes["video_codec"] = normalize_video_codec(changes["video_codec"])
    if getattr(args, "mock", False):
        changes["mock"] = True
    home = getattr(args, "home", None) or (run.home if run is not None else None)
    if home is not None:
        changes["home"] = bool(home)
        changes["home_pose"] = home if isinstance(home, str) else None
    if run is not None:
        for key in ("task", "episodes", "confirm"):
            if (value := getattr(run, key)) is not None:
                changes[key] = value
        if run.seconds is not None or run.steps is not None:
            changes.update(seconds=run.seconds or 0.0, steps=run.steps or 0)
    if "options" in changes:
        drives = INFER_OPTION in changes["options"]
        if run is not None and (drives or run.steps is not None):
            changes["mode"] = "infer"
        elif run is not None and run.seconds is not None:
            changes["mode"] = "record"
        elif plan.mode == "infer" and INFER_OPTION in options and not drives:
            changes["mode"] = "run"  # these options leave out the last launch's policy
        if drives and changes.get("mode", plan.mode) == "infer":
            changes["policy_before_infer"] = True  # given: stays on without `infer`
    return replace(plan, **changes)


def _operate_robot(
    args: argparse.Namespace, terminal: bool, *, back: bool
) -> str | None:
    """One robot: in a terminal the options screen comes first unless the options were
    given to `run`, `record` or `infer` (--with/--without/--experiment); `launch` always
    shows it, with what was given as its initial values. Quitting the operator screen
    with "choose options again" comes back to it. Returns BACK when the operator went
    back to the robot list."""
    from .ui.launcher import BACK, LaunchPlan, choose, load_last

    path = resolve_config(args.config)
    plain = getattr(args, "plain", False)
    given = _selection(args, path)
    asked = args.command != "launch" and bool(
        getattr(args, "with_", None)
        or getattr(args, "without", None)
        or _named(args)  # it says which options
    )
    mock = bool(getattr(args, "mock", False))
    args_home = getattr(args, "home", False)
    plan = LaunchPlan(
        mode="run" if args.command == "launch" else args.command,
        options=given or (),
        sensors=getattr(args, "sensors", None),
        observe=getattr(args, "observe", None),
        video_codec=getattr(args, "video_codec", None),
        mock=mock,
        task=getattr(args, "task", "") or "",
        seconds=getattr(args, "seconds", 0.0) or 0.0,
        steps=getattr(args, "steps", None) or 0,
        episodes=getattr(args, "episodes", 1) or 1,
        home=bool(args_home),
        confirm=getattr(args, "confirm", False),
        home_pose=args_home if isinstance(args_home, str) else None,
    )
    show = terminal and not plain and not asked
    if show:
        options = _declared(path)
        last = load_last(path, options)
        if args.command == "launch":
            plan = _launcher_plan(args, path, given, options, last)
        elif given is None:  # the options start as last time, else the defaults
            plan = replace(
                plan,
                options=last.options if last is not None else select_options(options),
            )
    launch_error = ""
    experiment = _experiment(args)
    while True:
        if show:
            choose_kwargs: dict[str, Any] = {"back": back}
            if launch_error:
                choose_kwargs["launch_error"] = launch_error
            if experiment is not None:
                choose_kwargs["experiment"] = experiment
            if policy := getattr(args, "policy", None):
                choose_kwargs["policy"] = policy
            chosen = choose(path, plan, **choose_kwargs)
            launch_error = ""
            if chosen == BACK:
                return BACK
            if not isinstance(chosen, LaunchPlan):
                print("cancelled; nothing was started")
                return None
            plan = chosen
        selected = plan.options if (show or given is not None) else None
        try:
            cfg = load_config(
                path,
                options=selected,
                mock=True if plan.mock else None,
                sensors=plan.sensors,
                observe=plan.observe,
                video_codec=plan.video_codec,
                experiment=experiment,
            )
            if terminal and not cfg.mock:
                _commission(cfg)
            outcome = _start(
                args,
                cfg,
                plan,
                live=terminal and not plain,
                reselect=terminal,
            )
        except RoboloomError as exc:
            if not show:
                raise
            launch_error = str(exc)
            continue
        if outcome != "reselect":
            return None
        show = True


def _commission(cfg: RobotConfig) -> None:
    """Options can change a node's Operating Mode or Current Limit (EEPROM), which the
    nodes check at startup. Before launching, show the differences and write them after
    the operator confirms (as `roboloom commission` does)."""
    from . import setup
    from .operator import TerminalOperator

    for name, owner in {**cfg.inputs, **cfg.followers}.items():
        if getattr(owner, "expected_eeprom", None) is None:
            continue
        plan = setup.plan_commission(cfg, name)
        if not plan.changes:
            continue
        print(f"{name}: the chosen options need different EEPROM values:")
        print("\n".join(f"  {line}" for line in plan.lines()))
        written = setup.apply_commission(plan, TerminalOperator())
        print(f"{name}: wrote and read back {written} values")


def _start(
    args: argparse.Namespace,
    cfg: RobotConfig,
    plan: LaunchPlan,
    *,
    live: bool,
    reselect: bool,
) -> str:
    from .runtime.session import QueuedSaveError, Session, SessionError
    from .ui.render import is_save_failure, save_failure_message

    policy = getattr(args, "policy", None)
    policy_kwargs = getattr(args, "policy_kwargs", None)
    home = (plan.home_pose or True) if plan.home else False
    steps = plan.steps or None
    if steps:  # the episode ends on the count; the time is only its limit
        from .runtime.session import steps_timeout

        plan = replace(plan, seconds=steps_timeout(cfg, steps))
    # a task names an `infer` run and keeps it; without one nothing is saved
    saves = plan.mode != "infer" or bool(plan.task.strip())
    task = plan.task if saves else "inference"
    if live:
        from .ui.app import run_backend
        from .ui.backend import RecordingPlan, SessionBackend

        recording = None
        if plan.mode in ("record", "infer"):
            recording = RecordingPlan(
                task,
                plan.seconds,
                plan.episodes,
                save=saves,
                home=home,
                steps=steps,
                confirm=plan.confirm,
            )
        backend = SessionBackend(
            lambda: Session.launch(
                cfg,
                policy=policy,
                policy_kwargs=policy_kwargs,
                screen=False,
                operator=None,
            ),
            mode=plan.mode,
            recording=recording,
            reselect=reselect,
        )
        outcome = run_backend(
            backend,
            keys=cfg.session.get("keys"),
            bell=cfg.session.get("bell", False),
        )
        if outcome == "failed":
            raise ConfigError(backend.failure)
        if backend.session is not None:
            print(f"logs: {backend.session.log_dir}")
        return outcome
    try:
        session = Session.launch(
            cfg, policy=policy, policy_kwargs=policy_kwargs, screen=False
        )
    except KeyboardInterrupt:
        raise _SessionInterrupted from None

    def print_note(item: dict) -> None:
        if "note" in item:
            print(
                f"[{item.get('level', 'info')}] {item['note']}",
                file=sys.stderr,
                flush=True,
            )

    error: BaseException | None = None
    interrupted = False
    try:
        session.listen(print_note)
        if plan.mode == "record":
            from .ui.record import record

            record(
                session,
                plan.task,
                plan.seconds,
                plan.episodes,
                home=home,
                confirm=plan.confirm,
            )
        elif plan.mode == "infer":
            from .ui.launcher import policy_summary
            from .ui.record import record

            if target := policy_summary(cfg, policy):
                arguments = (
                    f"  kwargs: {json.dumps(policy_kwargs, ensure_ascii=False)}"
                    if policy_kwargs is not None
                    else ""
                )
                print(f"policy: {target}{arguments}", flush=True)
            record(
                session,
                task,
                plan.seconds,
                plan.episodes,
                keep=lambda _: saves,
                home=home,
                steps=steps,
                confirm=plan.confirm,
                saves=saves,
            )
        else:
            if hook_nodes(cfg):
                threading.Thread(
                    target=_hear_hooks, args=(session,), daemon=True
                ).start()
            _plain_loop(session)
    except BaseException as exc:
        error = exc
        interrupted = isinstance(exc, KeyboardInterrupt) or (
            isinstance(exc, Cancelled)
            and (
                isinstance(exc.__cause__, KeyboardInterrupt)
                or isinstance(exc.__context__, KeyboardInterrupt)
            )
        )
        if (
            isinstance(exc, SessionError)
            and not isinstance(exc, QueuedSaveError)
            and is_save_failure(exc.report)
        ):
            raise SessionError(save_failure_message(exc.report), exc.report) from None
        raise
    finally:
        try:
            if interrupted:
                session.abort()
            else:
                session.close()
        except KeyboardInterrupt:
            interrupted = True
        if session.process.returncode:
            print(
                f"dora exited with {session.process.returncode}; end of its log:\n"
                f"{session.log_path.read_text()[-4000:]}"
            )
        print(f"logs: {session.log_dir}")
        if failures := session.save_failures:
            summary = f"{len(failures)} episodes were not saved:\n  " + "\n  ".join(
                failures
            )
            if not interrupted and (
                error is None or isinstance(error, (QueuedSaveError, Cancelled))
            ):
                raise SessionError(summary) from None
            print(summary, file=sys.stderr, flush=True)
        if interrupted:
            raise _SessionInterrupted from None
    return "done"


def send_session(fifo: Path, line: str) -> None:
    try:
        fd = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
    except (FileNotFoundError, OSError) as exc:
        raise ConfigError(
            f"no running `run` to send to ({fifo}: {exc.strerror})"
        ) from None
    try:
        os.write(fd, (line + "\n").encode())
    finally:
        os.close(fd)


def _hear_hooks(session: Session) -> None:
    """While `_plain_loop` waits for a line: show what hooks say (the session's listener
    does), and end the episode when one asks to stop."""
    answered = None
    with contextlib.suppress(OSError, RoboloomError):  # the session has ended
        while session.alive:
            asked = session.stop_request
            if asked is not None and asked is not answered:
                answered = asked
                session.client.send("stop")
                print("stopped for the hook; save or discard", flush=True)
            time.sleep(0.2)


def _plain_loop(session: Session) -> None:
    """Line input for plain runs. The caller closes the session after the loop."""
    from .runtime.node import COMMANDS, parse_command
    from .runtime.policy_load import USAGE, loaded, policy_node
    from .runtime.session import SessionError
    from .ui.render import describe_report

    usages = {
        "start": "<task>",
        "save": "[success|failure] [name=value ...]",
        "home": "[pose]",
        "load_policy": USAGE,
    }
    print(
        "Commands: "
        + ", ".join(f"{c} {usages[c]}" if c in usages else c for c in COMMANDS)
    )

    def show_reports() -> list[dict]:
        reports = session.reports()
        for report in reports:
            # The session listener prints recorder notes and queued save failures.
            if "note" not in report and not (
                report.get("command") == "saved" and "error" in report
            ):
                print(describe_report(report).plain, flush=True)
        return reports

    while session.alive:
        try:
            line = input("roboloom> ").strip()
        except EOFError:
            break
        show_reports()
        if not line:
            continue
        request = parse_command(line)
        command = request["command"]
        if command == "quit":
            break
        if command == "release":
            try:
                answer = input(
                    f"Before release: {session.release_note()}. Type yes to release: "
                )
            except EOFError:
                break
            if answer.strip() != "yes":
                print("release cancelled")
                continue
        try:
            ident = None
            if command == "start":
                task = request["task"]
                try:
                    session.start(task)
                except (SessionError, ValueError) as exc:
                    print(f"error: {exc}", flush=True)
                else:
                    print(f"recording '{task}'", flush=True)
            elif command == "save" and "error" in request:
                print(f"save failed: {request['error']}", flush=True)
            elif command == "save":
                extra = {
                    key: request[key]
                    for key in ("label", "note", "fields")
                    if key in request
                }
                ident = session._send_save(**extra)
            elif command == "load_policy":
                # Until its end is known, the next episode could run the old policy
                # unnoticed; no time limit, as Ctrl-C ends the wait with ESTOP.
                try:
                    if "error" in request:
                        raise ConfigError(request["error"])
                    print("loading the policy; Ctrl-C sends ESTOP", flush=True)
                    session.load_policy(
                        request.get("kwargs"),
                        factory=request.get("factory"),
                        timeout=math.inf,
                    )
                except RoboloomError as exc:
                    print(f"error: {exc}", flush=True)
                else:
                    node = policy_node(session.cfg) or ""
                    print(loaded(session.status()[node]["fields"]), flush=True)
            else:
                session.client.send(line)
        except OSError:
            if not session.alive:
                break
            raise
        if ident is not None:
            deadline = time.monotonic() + 120
            while session.alive and time.monotonic() < deadline:
                if any(
                    report.get("command") == "save" and report.get("id") == ident
                    for report in show_reports()
                ):
                    break
                time.sleep(0.1)
            else:
                if session.alive:
                    print("Save did not complete within 120 seconds", flush=True)


if __name__ == "__main__":
    main()
