import json
import sys
import time
from argparse import Namespace
from unittest.mock import Mock, call

import pytest
from conftest import make_fake_session, mock_project
from rich.console import Console

from roboloom.cli import _plain_loop, _start, main
from roboloom.config import load_config
from roboloom.controllers.joint import JointController
from roboloom.core.protocol import Envelope, Publisher
from roboloom.core.status import StatusReporter
from roboloom.runtime.node import COMMANDS
from roboloom.runtime.session import EpisodeResult, Session, SessionError
from roboloom.ui import record as record_ui
from roboloom.ui.client import SessionClient
from roboloom.ui.launcher import LaunchPlan
from roboloom.ui.live import LineEditor
from roboloom.ui.models import NOT_SAVED, NodeSnapshot
from roboloom.ui.presenters import present
from roboloom.ui.record import record
from roboloom.ui.render import RENDERERS, describe_report, render

S = 1_000_000_000


@pytest.mark.parametrize("end", ["quit", EOFError, KeyboardInterrupt])
def test_plain_loop_leaves_shutdown_to_session(end, monkeypatch, capsys):
    session = Mock(spec=Session)
    session.alive = True
    session.client = Mock(spec=SessionClient)
    session.reports.return_value = []
    read = Mock(return_value=end) if isinstance(end, str) else Mock(side_effect=end)
    monkeypatch.setattr("builtins.input", read)

    if end is KeyboardInterrupt:
        with pytest.raises(KeyboardInterrupt):
            _plain_loop(session)
    else:
        _plain_loop(session)

    session.client.send.assert_not_called()
    help_line = capsys.readouterr().out.strip().removeprefix("Commands: ")
    usages = {
        "start": "start <task>",
        "save": "save [success|failure] [name=value ...]",
        "home": "home [pose]",
        "load_policy": "load_policy [factory=<module:callable>] "
        "[kwargs.<key>=<value> ...]",
    }
    assert help_line.split(", ") == [usages.get(cmd, cmd) for cmd in COMMANDS]


@pytest.mark.parametrize(
    "during", ["recording", "confirm", "first home", "run", "release"]
)
def test_plain_interrupt_aborts_without_release(tmp_path, monkeypatch, capsys, during):
    config = mock_project(tmp_path) / "config.yaml"
    session = make_fake_session(tmp_path, load_config(config), operator=Mock())
    monkeypatch.setattr(Session, "launch", Mock(return_value=session))
    session.wait_ready = Mock()
    session.wait_report = Mock(return_value={})
    abort = Mock(wraps=session.abort)
    monkeypatch.setattr(session, "abort", abort)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    read = Mock(
        side_effect=["release", KeyboardInterrupt]
        if during == "release"
        else KeyboardInterrupt
    )
    monkeypatch.setattr("builtins.input", read)
    if during in ("run", "release"):
        args = ["run", str(config), "--plain"]
    else:
        args = ["record", str(config), "--plain", "--task", "pick", "--seconds", "1"]
        if during == "recording":
            monkeypatch.setattr(
                session, "_check_running", Mock(side_effect=KeyboardInterrupt)
            )
        elif during == "confirm":
            args.append("--confirm")
        else:
            args.append("--home")

    with pytest.raises(SystemExit) as error:
        main(args)

    assert error.value.code == 130
    assert (
        capsys.readouterr().err
        == "interrupted: followers hold (ESTOP); restart to continue\n"
    )
    abort.assert_called_once_with()
    session.operator.prompt.assert_not_called()
    sent = [c.args[0] for c in session.client.send.call_args_list]
    commands = [json.loads(line)["command"] for line in sent[:-1]]
    expected = {
        "recording": ["start", "estop", "discard"],
        "confirm": ["start", "stop", "estop", "discard"],
    }
    assert commands == expected.get(during, ["estop"])
    assert sent[-1] == "quit"


@pytest.mark.parametrize("end", ["quit", EOFError])
def test_plain_normal_exit_prompts_about_release(tmp_path, monkeypatch, end):
    config = mock_project(tmp_path) / "config.yaml"
    session = make_fake_session(tmp_path, load_config(config), operator=Mock())
    session.operator.prompt.return_value = ""
    monkeypatch.setattr(Session, "launch", Mock(return_value=session))
    read = Mock(return_value=end) if isinstance(end, str) else Mock(side_effect=end)
    monkeypatch.setattr("builtins.input", read)

    main(["run", str(config), "--plain"])

    session.operator.prompt.assert_called_once()
    assert "Enter ends with the torque off" in session.operator.prompt.call_args.args[0]
    assert session.client.send.call_args_list == [call("release"), call("quit")]


def test_ctrl_c_at_the_exit_prompt_quits_in_estop(tmp_path, monkeypatch, capsys):
    config = mock_project(tmp_path) / "config.yaml"
    operator = Mock()
    operator.prompt.side_effect = KeyboardInterrupt
    session = make_fake_session(tmp_path, load_config(config), operator=operator)
    monkeypatch.setattr(Session, "launch", Mock(return_value=session))
    monkeypatch.setattr("builtins.input", Mock(return_value="quit"))

    with pytest.raises(SystemExit) as error:
        main(["run", str(config), "--plain"])

    assert error.value.code == 130
    assert (
        capsys.readouterr().err
        == "interrupted: followers hold (ESTOP); restart to continue\n"
    )
    estop, quit_command = [c.args[0] for c in session.client.send.call_args_list]
    assert json.loads(estop)["command"] == "estop"
    assert quit_command == "quit"
    operator.prompt.assert_called_once()


@pytest.mark.parametrize(
    ("line", "task", "error"),
    [
        ("start pick", "pick", SessionError("start: disk full")),
        ("start", "", ValueError("task is required")),
    ],
)
def test_plain_loop_routes_start_through_session(
    line, task, error, monkeypatch, capsys
):
    session = Mock(spec=Session)
    session.alive = True
    session.client = Mock(spec=SessionClient)
    session.reports.return_value = []
    session.start.side_effect = [error, None]
    monkeypatch.setattr(
        "builtins.input", Mock(side_effect=[line, "start place object", "quit"])
    )

    _plain_loop(session)

    assert session.start.call_args_list == [call(task), call("place object")]
    session.client.send.assert_not_called()
    output = capsys.readouterr()
    assert output.out.splitlines()[1:] == [
        f"error: {error}",
        "recording 'place object'",
    ]
    assert output.err == ""


def test_plain_record_prints_initial_and_per_episode_wait_reasons(
    tmp_path, monkeypatch, capsys
):
    session = make_fake_session(tmp_path)
    reasons = [
        "free space on the dataset's disk",
        "align the leader",
        "wait for a save",
    ]
    pending_reasons = iter(reasons)

    def wait_ready(timeout, *, on_wait):
        on_wait(next(pending_reasons))

    monkeypatch.setattr(session, "wait_ready", wait_ready)
    monkeypatch.setattr(session, "start", Mock())
    monkeypatch.setattr(
        session, "stop", Mock(return_value=EpisodeResult("task", False, 1))
    )
    monkeypatch.setattr(
        session, "save", Mock(return_value=EpisodeResult("task", True, 1, 0))
    )

    record(session, "task", 0, episodes=2)

    output = capsys.readouterr()
    assert [
        line for line in output.out.splitlines() if line.startswith("waiting:")
    ] == [f"waiting: {reason}" for reason in reasons]
    assert output.err == ""


def test_plain_infer_reports_steps_of_the_current_episode(
    tmp_path, monkeypatch, capsys
):
    session = make_fake_session(tmp_path, _episode_id=8)
    monkeypatch.setattr(session, "wait_ready", Mock())
    monkeypatch.setattr(record_ui, "PLAIN_PROGRESS_S", 0)

    def run(task, seconds, *, on_tick, **kwargs):
        for episode, step in [(7, 300), (8, 2)]:
            on_tick({"policy": {"fields": {"episode": episode, "step": step}}})
        return EpisodeResult(task, True, 2, 0)

    monkeypatch.setattr(session, "record", run)
    record(session, "task", 5, steps=3)

    lines = capsys.readouterr().out.splitlines()
    assert any(line.startswith("episode 1/1  step 0/3") for line in lines)
    assert any(line.startswith("episode 1/1  step 2/3") for line in lines)
    assert "ended by time at 2/3 steps" in lines


@pytest.mark.parametrize("task", ["", " ", "pick"])
def test_plain_infer_without_a_task_says_that_nothing_is_saved(
    tmp_path, monkeypatch, capsys, task
):
    session = make_fake_session(tmp_path, close=Mock())
    monkeypatch.setattr(Session, "launch", Mock(return_value=session))
    monkeypatch.setattr(session, "wait_ready", Mock())
    run = Mock(side_effect=lambda name, *_, **__: EpisodeResult(name, False, 2))
    monkeypatch.setattr(session, "record", run)
    plan = LaunchPlan(mode="infer", task=task, seconds=1, episodes=2)
    _start(Namespace(), session.cfg, plan, live=False, reselect=False)

    out = capsys.readouterr().out
    named = task.strip() or "inference"
    assert run.call_count == 2 and run.call_args.args[0] == named
    if task.strip():
        assert NOT_SAVED not in out
    else:
        assert out.count(NOT_SAVED) == 1
        assert out.index(NOT_SAVED) < out.index("episode 1/2: recording")
        assert "give --task" in NOT_SAVED


def text_of(renderable) -> str:
    console = Console(record=True, width=160)
    console.print(renderable)
    return console.export_text()


def test_status_reporter_is_throttled():
    reporter = StatusReporter(Publisher("follower"), "follower", period_s=0.25)
    assert reporter.maybe({"mode": "HOLD"}, now_ns=S) is not None
    assert reporter.maybe({"mode": "HOLD"}, now_ns=S + S // 10) is None
    msg = reporter.maybe({"mode": "ACTIVE"}, "ok", now_ns=S + S // 2)
    assert msg is not None
    assert msg.payload == {
        "role": "follower",
        "level": "ok",
        "fields": {"mode": "ACTIVE"},
    }


def test_controller_reports_why_it_is_not_following():
    ctl = load_config("examples/mock/config.yaml").controllers["controller"]
    assert isinstance(ctl, JointController)
    now = time.monotonic_ns()
    far = [2048] * 17
    far[2] = 2400  # head_pitch 352 counts away
    ctl.step(
        Envelope("joint_intent", "leader", "boot", 0, now, now, {"positions": far}),
        [2048] * 17,
        now,
    )
    status = ctl.status()
    assert (
        status["state"] == "aligning"
        and status["worst_joint"] == "head_pitch"
        and status["worst_diff"] == 352
    )
    ctl.step(
        Envelope(
            "joint_intent", "leader", "boot", 1, now, now, {"positions": [2048] * 17}
        ),
        [2048] * 17,
        now,
    )
    assert ctl.status()["state"] == "following"
    old = now - 2 * S
    ctl.step(
        Envelope(
            "joint_intent", "leader", "boot", 2, old, old, {"positions": [2048] * 17}
        ),
        [2048] * 17,
        now,
    )
    assert ctl.status()["state"] == "input_stale"


def test_render_known_unknown_and_stale_nodes():
    now = 100 * S
    status = {
        "experiment": "/x/experiment.yaml",
        "mode": "hardware",
        "nodes": {
            "follower": {
                "role": "follower",
                "level": "error",
                "t_ns": now,
                "fields": {
                    "mode": "FAULT",
                    "reason": "hardware error [0, 4]",
                    "health": "bus: health read failed",
                    "armed": False,
                },
            },
            "controller": {
                "role": "controller",
                "level": "warn",
                "t_ns": now,
                "fields": {
                    "state": "aligning",
                    "worst_joint": "body/head_pitch",
                    "worst_diff": 310,
                    "tolerance": 150,
                },
            },
            "gripper_ft": {
                "role": "force_sensor",
                "level": "ok",
                "t_ns": now,
                "fields": {"state": "ok", "fz_N": 1.5},
            },
            "camera": {
                "role": "sensor",
                "level": "ok",
                "t_ns": now - 5 * S,
                "fields": {"rate_hz": 30},
            },
        },
    }
    text = text_of(render(status, ["saved"], "roboloom> ", now_ns=now))
    assert "FAULT" in text and "hardware error" in text
    assert "health: bus: health read failed" in text
    assert "body/head_pitch differs by 310" in text
    assert "fz_N=1.5" in text  # unregistered role falls back to key=value
    assert "no status 5 s" in text
    assert text.index("follower") < text.index("controller") < text.index("camera")
    assert "sensor" in RENDERERS and "follower" in RENDERERS


def test_report_lines():
    warning = describe_report(
        {"command": "start", "warning": "l_arm_wr_yaw differs by 380.0 (tolerance 150)"}
    )
    assert warning.style == "bold yellow"
    assert warning.plain == (
        "start not started: l_arm_wr_yaw differs by 380.0 (tolerance 150)"
    )
    assert (
        "saved 10 frames"
        in describe_report(
            {
                "saved_frames": 10,
                "episodes": 2,
                "metrics": {"missing_rate": {"camera": 0.1}},
            }
        ).plain
    )
    assert (
        describe_report({"follower_mode": "FAULT", "reason": "bus"}).style == "bold red"
    )
    assert (
        "save failed"
        in describe_report({"command": "save", "error": "empty episode"}).plain
    )


def test_policy_row_shows_slow_inference_and_stale_drops():
    state, detail = RENDERERS["controller"](
        {
            "state": "running",
            "infer_ms": 600.0,
            "slow_inference": "600.0 ms > max_age_ms.camera 200 ms",
            "stale_drops": 2,
        }
    )
    assert state == "running"
    assert "slow inference: 600.0 ms > max_age_ms.camera 200 ms" in detail.plain
    assert "stale drops: 2" in detail.plain
    _, detail = RENDERERS["controller"]({"state": "running", "stale_drops": 0})
    assert "stale" not in detail.plain


def test_raw_background_save_failure_renders_the_cause_and_kept_path_once():
    line = describe_report(
        {
            "command": "saved",
            "save_id": -1,
            "task": "pick",
            "error": "the episode was not saved (OSError: disk full); it is kept in spool/1",
            "cause": "OSError: disk full",
            "kept": "spool/1",
        }
    )
    assert line.style == "bold red"
    assert line.plain == (
        "episode 'pick' was not saved (OSError: disk full); kept in spool/1, "
        "retried the next time the dataset is opened for recording"
    )


def test_line_editor_and_client_files(tmp_path):
    editor = LineEditor()
    assert [editor.feed(c) for c in "stoq\x7fp"] == [None] * 6 and editor.feed(
        "\r"
    ) == "stop"
    assert (
        editor.feed("x") is None and editor.feed("\x15") is None and editor.buffer == ""
    )
    assert editor.feed("\x03") == "quit"
    report, status = tmp_path / "report.jsonl", tmp_path / "status.json"
    report.write_text(json.dumps({"saved_frames": 1}) + "\n" + '{"partial"')
    client = SessionClient(tmp_path / "fifo", report, status)
    assert client.new_reports() == [{"saved_frames": 1}]
    with open(report, "a") as f:
        f.write(": 1}\n")
    assert client.new_reports() == [{"partial": 1}]
    assert client.status() is None
    status.write_text(json.dumps({"nodes": {}}))
    assert client.status() == {"nodes": {}}


@pytest.mark.parametrize(
    ("link_fields", "link_values"),
    [
        (
            {
                "local_url": "http://localhost:9090/",
                "url": "http://robot.example:9090/",
            },
            (
                ("url", "http://robot.example:9090/"),
                ("local_url", "http://localhost:9090/"),
            ),
        ),
        ({}, ()),
        ({"url": None, "local_url": ""}, ()),
    ],
)
def test_viewer_presentation_values(link_fields, link_values):
    target = "rerun+http://robot.example:9876/proxy"
    node = NodeSnapshot(
        "viewer",
        "viewer",
        fields={
            "state": "viewing",
            "streams": 2,
            "drawn": 8,
            "errors": 0,
            "target": target,
            **link_fields,
        },
    )
    description = present(node)
    assert description.state == "viewing"
    assert description.explanation.plain == "streams=2  drawn=8  errors=0"
    assert description.values == (("target", target), *link_values)


def test_recorder_presentation_rounds_disk_space_down():
    node = NodeSnapshot(
        "recorder", "recorder", fields={"free_gb": 9.98, "min_free_gb": 10}
    )

    assert present(node).values == (("free_gb", "9.9"), ("min_free_gb", "10"))
    assert node.fields["free_gb"] == 9.98


def styles_of(text) -> dict[str, str]:
    """Plain substring -> style of each styled span of a rich Text."""
    return {text.plain[s.start : s.end]: str(s.style) for s in text.spans}


def test_home_pose_and_problems_stand_out_in_the_detail():
    _, detail = RENDERERS["controller"]({"state": "following", "home": "ready"})
    assert "home pose: ready.yaml" in detail.plain
    assert styles_of(detail)["ready.yaml"] == "bold magenta"
    _, detail = RENDERERS["follower"](
        {
            "mode": "HOMING",
            "armed": False,
            "home": "ready",
            "home_state": "moving",
            "home_progress": 0.4,
            "error": "bus failed",
        }
    )
    spans = styles_of(detail)
    assert spans["ready"] == "bold magenta" and spans["moving 40%"] == "yellow"
    assert spans["last error: bus failed"] == "bold red"
    _, detail = RENDERERS["input"](
        {
            "rate_hz": 120,
            "age_ms": 0,
            "home": "ready",
            "home_state": "short",
            "home_far": {"r_arm_sh_roll": -42},
            "work_ms": 7.5,
            "work_max_ms": 7.5,
        }
    )
    spans = styles_of(detail)
    assert spans["short"] == "yellow" and "r_arm_sh_roll -42" in detail.plain
    assert spans["work 7.5 ms (max 7.5)"] == "yellow"  # 7.5 of 8.3 ms: little room


def test_home_is_inactive_without_a_saved_pose():
    without = {"nodes": {"controller": {"role": "controller", "fields": {}}}}
    with_home = {
        "nodes": {"controller": {"role": "controller", "fields": {"home": "ready"}}}
    }
    off = text_of(render(without, [], "> ", now_ns=0))
    on = text_of(render(with_home, [], "> ", now_ns=0))
    assert "home (no home pose)" in off and "(no home pose)" not in on
    from roboloom.ui.render import command_line

    line = command_line(False, ("Enter: start", "h: home"))
    assert styles_of(line)["h: home"] == "strike"
