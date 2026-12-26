"""The dataflow end to end (dora run, mock devices), driven through `Session` and the CLI."""

import json
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock

import pytest
from conftest import make_fake_session, mock_project

from roboloom.config import load_config
from roboloom.errors import ConfigError
from roboloom.runtime import session as session_runtime
from roboloom.runtime.node import MAX_FAILED_SAVES
from roboloom.runtime.session import EpisodeInfo, Session, SessionError, steps_done


def test_steps_done_filters_by_episode():
    status = {
        "old_policy": {"fields": {"episode": 5, "step": 300}},
        "policy": {"fields": {"episode": 6, "step": 4}},
        "untagged": {"fields": {"step": 20}},
    }
    assert steps_done(status) == 300
    assert steps_done(status, episode=6) == 4
    assert steps_done(status, episode=7) == 0


def test_record_counts_only_steps_of_each_episode(tmp_path, monkeypatch):
    session = make_fake_session(tmp_path)
    monkeypatch.setattr(session, "wait_ready", Mock())
    reports = []
    steps = iter(())
    stopped_at = []
    progress = []

    def send(line):
        nonlocal steps
        request = json.loads(line)
        command = request["command"]
        if command == "start":
            previous = session.episode_id
            current = request["id"]
            stale = [] if previous is None else [(previous, 300)]
            steps = iter([*stale, (current, 1), (current, 2), (current, 3)])
        elif command == "stop":
            stopped_at.append(progress[-1])
        reports.append({**request, "episodes": len(stopped_at)})

    def poll():
        batch = reports.copy()
        reports.clear()
        return batch

    def status():
        episode, step = next(steps)
        return {"nodes": {"policy": {"fields": {"episode": episode, "step": step}}}}

    session.client.send.side_effect = send
    session.client.new_reports.side_effect = poll
    session.client.status.side_effect = status

    def tick(status):
        progress.append(steps_done(status, episode=session.episode_id))

    for _ in range(2):
        result = session.record("task", 2, steps=3, tick_s=0, on_tick=tick)
        assert result.saved
    assert progress == [1, 2, 3, 0, 1, 2, 3]
    assert stopped_at == [3, 3]


@pytest.mark.e2e
def test_session_records_episodes_named_by_a_function(tmp_path):
    project = mock_project(tmp_path / ".roboloom")
    names: list[EpisodeInfo] = []

    def task(info: EpisodeInfo) -> str:
        names.append(info)
        return f"pick #{info.index}"

    with Session.launch(project / "config.yaml") as s:
        assert s.screen is None and s.operator is None  # pytest: not a tty
        s.wait_ready(30)
        s.record(task, 1.0)
        (first,) = s.wait_saves()
        dropped = s.record("drop me", 0.5, keep=lambda ep: False)
        s.record(task, 1.0)
        (second,) = s.wait_saves()
        assert s.episodes == 2
    assert (first.task, first.index, first.saved) == ("pick #0", 0, True)
    assert (second.task, second.index) == ("pick #1", 1)
    assert not dropped.saved and dropped.frames > 0 and "rows" in dropped.metrics
    # the first rows of an episode wait for the robot to go HOLD -> ACTIVE
    assert first.frames > 5 and first.metrics["action_valid_rate"] > 0.5
    assert [i.number for i in names] == [0, 1] and names[1].previous == ["pick #0"]
    assert not (project / "datasets" / "rakuda2.fifo").exists()

    from lerobot.datasets.lerobot_dataset import LeRobotDataset

    dataset = LeRobotDataset("local/rakuda2", root=project / "datasets" / "rakuda2")
    assert dataset.num_episodes == 2
    tasks = {dataset[i]["task"] for i in range(len(dataset))}
    assert tasks == {"pick #0", "pick #1"}


def test_hardware_is_the_default_and_mock_overrides_it(tmp_path):
    project = mock_project(tmp_path / ".roboloom")
    path = project / "config.yaml"
    path.write_text(path.read_text().replace("mode: mock\n", ""))
    assert not load_config(path).mock  # no `mode:` means the hardware
    assert load_config(path, mock=True).mock


@pytest.mark.parametrize(
    "chosen",
    [
        {"mock": True},
        {"mock": False},
        {"options": ["policy"]},
        {"options": []},
        {"mock": True, "options": ["policy"]},
    ],
    ids=str,
)
def test_launch_refuses_mock_and_options_for_a_loaded_config(
    tmp_path, monkeypatch, chosen
):
    """They were ignored in silence, so `mock=True` launched the real robot."""
    cfg = load_config(mock_project(tmp_path / ".roboloom") / "config.yaml")
    launching = Mock(side_effect=AssertionError("the launch went on"))
    monkeypatch.setattr(session_runtime, "check_video_encoding", launching)
    monkeypatch.setattr(session_runtime, "_dora", launching)
    monkeypatch.setattr(session_runtime.subprocess, "Popen", launching)
    with pytest.raises(ConfigError) as refused:
        Session.launch(cfg, **chosen, screen=False, operator=None)
    assert f"choose {', '.join(chosen)} in load_config" in str(refused.value)
    launching.assert_not_called()
    assert not session_runtime.fifo_for(cfg).exists()


@pytest.mark.e2e
def test_cli_records_one_episode_by_name(tmp_path):
    mock_project(tmp_path / ".roboloom")
    result = subprocess.run(
        [sys.executable, "-m", "roboloom.cli", "record", "rakuda2"]
        + ["--task", "wave", "--seconds", "1"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
        env={**os.environ, "PYTHONUNBUFFERED": "1"},
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "saved dataset episode 0: 'wave'" in result.stdout


def test_quality_limits_become_warnings():
    from roboloom.recording import assess

    metrics = {
        "missing_rate": {"camera": 0.2, "leader": 0.0},
        "action_valid_rate": 0.95,
        "action_missing_rate": {"left": 0.0, "right": 0.05},
        "control_interval_ms": {"left": {"max": 130.0}, "right": {"max": 9.0}},
    }
    warnings = assess(metrics, {})
    assert len(warnings) == 2 and "camera" in warnings[0]
    assert warnings[1].startswith("left:") and "130 ms" in warnings[1]
    assert assess(metrics, {"max_missing_rate": 0.5, "max_interval_ms": 200}) == []
    # a low valid-action rate names the follower that sent no commands
    metrics.update(
        action_valid_rate=0.5, action_missing_rate={"left": 0.0, "right": 0.5}
    )
    (warning,) = assess(metrics, {"max_missing_rate": 0.5, "max_interval_ms": 200})
    assert "right 50%" in warning and "left" not in warning


@pytest.mark.e2e
def test_policy_drives_the_follower_and_its_runs_are_recorded(
    tmp_path, tests_pythonpath
):
    project = mock_project(tmp_path / ".roboloom")
    with Session.launch(
        project / "config.yaml",
        options=["policy"],
        policy="policies:creep",
        policy_kwargs={"step": 5.0},
    ) as s:
        s.wait_ready(30)  # the policy is loaded
        assert s.status()["policy"]["fields"]["state"] == "ready"
        s.record("creep", 1.5)
        (result,) = s.wait_saves()
        policy = s.status()["policy"]["fields"]
    assert result.saved and result.metrics["action_valid_rate"] > 0.5, result.metrics
    assert policy["state"] in ("ready", "running") and "infer_ms" in policy, policy

    from lerobot.datasets.lerobot_dataset import LeRobotDataset

    dataset = LeRobotDataset(s.cfg.repo_id, root=s.cfg.output)
    first = [float(dataset[i]["observation.state"][0]) for i in range(len(dataset))]
    assert first[-1] > first[0] + 20  # the policy moved joint 0 up


@pytest.mark.e2e
def test_a_policy_that_fails_to_load_blocks_start(tmp_path, tests_pythonpath):
    project = mock_project(tmp_path / ".roboloom")
    with Session.launch(
        project / "config.yaml", options=["policy"], policy="policies:broken"
    ) as s:
        with pytest.raises(SessionError, match="failed"):
            s.wait_ready(3)
        assert "reset() and infer()" in s.status()["policy"]["fields"]["error"]


class _ReadyClock:
    now = 0.0

    def monotonic(self) -> float:
        return self.now

    def monotonic_ns(self) -> int:
        return round(self.now * 1_000_000_000)

    def sleep(self, seconds: float) -> None:
        self.now = round(self.now + seconds, 9)


@pytest.fixture
def readiness(tmp_path, monkeypatch):
    session = make_fake_session(tmp_path)
    clock = _ReadyClock()
    monkeypatch.setattr(session_runtime, "time", clock)
    recorder = {"state": "idle"}

    def status():
        t_ns = clock.monotonic_ns()
        return {
            "nodes": {
                **{
                    name: {"fields": {"state": "following"}, "t_ns": t_ns}
                    for name in session.cfg.controllers
                },
                "recorder": {"fields": recorder, "t_ns": t_ns},
            }
        }

    session.client.status.side_effect = status
    return session, recorder, clock


@pytest.mark.parametrize("failures", [MAX_FAILED_SAVES, MAX_FAILED_SAVES + 1])
def test_wait_ready_refuses_repeated_save_failures_immediately(readiness, failures):
    session, recorder, clock = readiness
    recorder.update(failed_saves=failures, last_save_error="disk write failed")
    on_wait = Mock()

    with pytest.raises(SessionError) as error:
        session.wait_ready(timeout=120, on_wait=on_wait)

    assert str(error.value).startswith(
        f"the last {failures} saves failed (disk write failed)"
    )
    assert "restart" in str(error.value)
    assert clock.now == 0
    on_wait.assert_not_called()


def test_wait_ready_suppresses_a_brief_recording_status(readiness):
    session, recorder, clock = readiness
    status = session.client.status.side_effect
    on_wait = Mock()

    def recording_then_idle():
        recorder["state"] = "recording" if clock.now < 0.3 else "idle"
        return status()

    session.client.status.side_effect = recording_then_idle
    session.wait_ready(on_wait=on_wait)

    on_wait.assert_not_called()
    assert clock.now == 0.3


def test_wait_ready_suppresses_warnings_when_timeout_is_shorter_than_delay(readiness):
    session, recorder, _ = readiness
    recorder["state"] = "recording"
    on_wait = Mock()

    with pytest.raises(SessionError, match="not ready after 0.95 s"):
        session.wait_ready(timeout=0.95, on_wait=on_wait)

    on_wait.assert_not_called()


def test_wait_ready_waits_for_disk_space_to_recover(readiness):
    session, recorder, clock = readiness
    recorder.update(free_gb=2, min_free_gb=10, failed_saves=MAX_FAILED_SAVES - 1)
    notices = []

    def on_wait(warning):
        notices.append((clock.now, warning))
        recorder["free_gb"] = 10

    session.wait_ready(timeout=3, on_wait=on_wait)

    assert notices == [
        (
            1.0,
            "only 2.0 GB free on the dataset's disk (min_free_gb 10); free space, then retry start",
        )
    ]
    assert clock.now == 1.1


def test_wait_ready_reports_only_changed_warnings_at_the_throttle_interval(readiness):
    session, recorder, clock = readiness
    recorder["min_free_gb"] = 10
    status = session.client.status.side_effect
    notices = []

    def changing_status():
        if clock.now < 1:
            recorder["free_gb"] = 1
        elif clock.now < 3:
            recorder["free_gb"] = 2
        elif clock.now < 5:
            recorder["free_gb"] = 3
        elif clock.now < 12:
            recorder["free_gb"] = 4
        else:
            recorder["free_gb"] = 10
        return status()

    session.client.status.side_effect = changing_status
    session.wait_ready(
        timeout=20, on_wait=lambda warning: notices.append((clock.now, warning))
    )

    assert [notice[0] for notice in notices] == [1, 6]
    assert [notice[1].split(" GB")[0] for notice in notices] == ["only 2.0", "only 4.0"]
    assert clock.now == 12


def test_wait_ready_does_not_report_when_already_ready(readiness):
    session, _, clock = readiness
    on_wait = Mock()

    session.wait_ready(on_wait=on_wait)

    on_wait.assert_not_called()
    assert clock.now == 0


def test_node_failures_are_read_from_the_dora_log(tmp_path):
    session = make_fake_session(tmp_path)
    session.log_path.write_text("starting\n")
    assert session.node_errors() == []
    session.log_path.write_text(
        "\x1b[31mERROR\x1b[0m node_failure: node exited with error: ExitCode(1) node_id=recorder\n"
        "  File 'recorder.py', line 104\n"
        "ValueError: existing dataset schema or FPS differs from experiment: /data\n"
    )
    errors = session.node_errors()
    assert errors[0].startswith("ERROR node_failure") and errors[-1].startswith(
        "ValueError: existing dataset"
    )


def test_failed_nodes_are_unique_and_read_only_appended_bytes(tmp_path, monkeypatch):
    session = make_fake_session(tmp_path)
    open_path = Path.open
    reads = []

    @contextmanager
    def counted_open(path, *args, **kwargs):
        with open_path(path, *args, **kwargs) as stream:
            if path != session.log_path or args != ("rb",):
                yield stream
                return

            def read(size):
                offset = stream.tell()
                data = stream.read(size)
                reads.append((offset, data))
                return data

            wrapped = Mock(wraps=stream)
            wrapped.read.side_effect = read
            yield wrapped

    monkeypatch.setattr(Path, "open", counted_open)
    first = (
        b"starting\n"
        b"node_id=healthy is ready\n"
        b"node exited with error: ExitCode(1) node_id=lea"
    )
    session.log_path.write_bytes(first)
    assert session.failed_nodes() == []  # the unfinished line has no complete node ID
    assert session.failed_nodes() == []
    assert reads == [(0, first)]
    added = (
        b"der\n"
        b"\x1b[31mERROR\x1b[0m node exited with code 1 node_id=camera\n"
        b"node exited with error: ExitCode(1) node_id=leader\n"
    )
    with session.log_path.open("ab") as stream:
        stream.write(added)
    assert session.failed_nodes() == ["leader", "camera"]
    assert session.failed_nodes() == ["leader", "camera"]
    assert reads == [(0, first), (len(first), added)]


def test_failed_nodes_resets_after_truncation_or_replacement(tmp_path):
    session = make_fake_session(tmp_path)
    failure = "node exited with error: ExitCode(1) node_id="
    session.log_path.write_text(
        f"node_id=healthy is ready\n{failure}leader\n{failure}incomplete"
    )
    assert session.failed_nodes() == ["leader"]

    session.log_path.write_text(f"{failure}sensor\n")
    assert session.failed_nodes() == ["sensor"]

    replacement = tmp_path / "new.log"
    replacement.write_text(f"{failure}camera\n")  # same size, different inode
    replacement.replace(session.log_path)
    assert session.failed_nodes() == ["camera"]


@pytest.mark.e2e
def test_screen_and_the_question_before_the_leader_goes_limp(tmp_path, capsys):
    from roboloom.operator import ScriptedOperator

    project = mock_project(tmp_path / ".roboloom")
    operator = ScriptedOperator()
    with Session.launch(project / "config.yaml", screen=True, operator=operator) as s:
        assert s.actuated == ["leader"]  # the trigger spring runs a control law
        s.wait_ready(30)
        s.record("wave", 0.5)
        s.wait_saves()
        print("from the script")
        messages = [m.plain for m in s.screen.messages]
    assert any("recording 'wave'" in m for m in messages), messages
    assert any("saved" in m for m in messages), messages
    # the leader goes limp at the end either way; the follower holds unless released
    assert (
        "'hold' ends with follower holding (leader goes limp: support leader"
        in (operator.log[-1])
    )
    out = capsys.readouterr().out
    assert "from the script" in out and "nodes" in out  # printed above the screen


@pytest.mark.e2e
def test_api_auto_screen_leaves_input_to_the_script(
    tmp_path: Path, monkeypatch, capsys
):
    from io import StringIO

    class ScriptInput(StringIO):
        calls = 0

        def isatty(self) -> bool:
            return True

        def readline(self, size: int | None = -1) -> str:
            self.calls += 1
            return super().readline(-1 if size is None else size)

        def read(self, size: int | None = -1) -> str:
            raise AssertionError("the status screen consumed stdin")

    project = mock_project(tmp_path / ".roboloom")
    stdin = ScriptInput("answer from script\n")
    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    with Session.launch(project / "config.yaml", operator=None) as session:
        assert session.screen is not None
        print("script output")
        assert input("script prompt: ") == "answer from script"
        time.sleep(0.2)
        assert stdin.calls == 1
    assert stdin.calls == 1
    assert "script output" in capsys.readouterr().out


@pytest.mark.parametrize(("answer", "released"), [("", True), ("hold", False)])
def test_closing_releases_the_follower_unless_the_operator_says_hold(
    tmp_path, answer, released
):
    from roboloom.operator import ScriptedOperator

    project = mock_project(tmp_path / ".roboloom")
    cfg = load_config(project / "config.yaml")
    operator = ScriptedOperator(prompts=[answer])
    sent: list[str] = []
    s = make_fake_session(tmp_path, cfg, operator=operator)
    s.client.send.side_effect = sent.append
    with s:
        assert s.held == ["follower"]
    assert "Enter ends with the torque off" in operator.log[-1]
    assert sent == (["release", "quit"] if released else ["quit"])


@pytest.mark.parametrize("episode", [None, "open episode"])
def test_abort_sends_estop_before_discard_and_quit(tmp_path, episode):
    operator = Mock()
    session = make_fake_session(tmp_path, operator=operator, _episode=episode)
    session.wait_report = Mock(return_value={})

    session.abort()
    session.close()
    session.abort()

    sent = [c.args[0] for c in session.client.send.call_args_list]
    assert json.loads(sent[0])["command"] == "estop"
    if episode:
        assert json.loads(sent[1])["command"] == "discard"
    assert sent[1 + bool(episode) :] == ["quit"]
    assert session._episode is None
    operator.prompt.assert_not_called()
    session.process.wait.assert_called_once()


def test_abort_after_dataflow_exits(tmp_path):
    session = make_fake_session(tmp_path, operator=Mock())
    session.process.poll.return_value = 0
    session.abort()
    session.client.send.assert_not_called()
    session.operator.prompt.assert_not_called()
    session._workdir.cleanup.assert_called_once()


def test_interrupt_while_closing_an_open_episode_latches_and_skips_prompt(tmp_path):
    session = make_fake_session(tmp_path, operator=Mock(), _episode="open episode")
    session.wait_report = Mock(side_effect=[KeyboardInterrupt, {}])

    with pytest.raises(KeyboardInterrupt):
        session.close()

    sent = [c.args[0] for c in session.client.send.call_args_list]
    assert [json.loads(line)["command"] for line in sent[:-1]] == [
        "discard",
        "estop",
        "discard",
    ]
    assert sent[-1] == "quit"
    session.operator.prompt.assert_not_called()
    session.process.wait.assert_called_once()


def test_second_interrupt_during_abort_still_drains_saves(tmp_path):
    session = make_fake_session(tmp_path)
    session._wait_on_close = Mock(side_effect=[KeyboardInterrupt, None])

    with pytest.raises(KeyboardInterrupt):
        session.abort()

    estop, quit_command = [c.args[0] for c in session.client.send.call_args_list]
    assert json.loads(estop)["command"] == "estop"
    assert quit_command == "quit"
    assert session._wait_on_close.call_count == 2
    session.process.wait.assert_called_once()


def test_session_context_aborts_on_keyboard_interrupt(tmp_path):
    session = make_fake_session(tmp_path, operator=Mock())
    with pytest.raises(KeyboardInterrupt), session:
        raise KeyboardInterrupt

    estop, quit_command = [c.args[0] for c in session.client.send.call_args_list]
    assert json.loads(estop)["command"] == "estop"
    assert quit_command == "quit"
    session.operator.prompt.assert_not_called()


def test_launch_aborts_on_keyboard_interrupt(tmp_path, monkeypatch):
    operator = Mock()
    process = Mock()
    process.poll.return_value = None
    client = Mock()
    client.new_reports.return_value = []
    client.status.return_value = {"nodes": {}}
    monkeypatch.setattr(session_runtime, "_dora", Mock(return_value="mock dora"))
    monkeypatch.setattr(
        session_runtime, "validate_flow", Mock(return_value=tmp_path / "flow.yml")
    )
    monkeypatch.setattr(
        session_runtime,
        "subprocess",
        Mock(wraps=subprocess, Popen=Mock(return_value=process)),
    )
    monkeypatch.setattr(session_runtime, "SessionClient", Mock(return_value=client))
    monkeypatch.setattr(Session, "_wait_nodes", Mock(side_effect=KeyboardInterrupt))

    project = mock_project(tmp_path)
    with pytest.raises(KeyboardInterrupt):
        Session.launch(project / "config.yaml", operator=operator, screen=False)

    estop, quit_command = [c.args[0] for c in client.send.call_args_list]
    assert json.loads(estop)["command"] == "estop"
    assert quit_command == "quit"
    assert not session_runtime.fifo_for(load_config(project / "config.yaml")).exists()
    operator.prompt.assert_not_called()
    process.wait.assert_called_once()


@pytest.mark.parametrize("during", ["start", "recording", "keep", "label"])
def test_record_interrupt_sends_estop_before_discard(tmp_path, during):
    session = make_fake_session(tmp_path, operator=Mock())
    session.wait_ready = Mock()
    session.wait_report = Mock(return_value={})
    interrupt = Mock(side_effect=KeyboardInterrupt)
    if during == "start":
        session.wait_report.side_effect = [KeyboardInterrupt, {}]

    with pytest.raises(KeyboardInterrupt), session:
        session.record(
            "task",
            0 if during in ("keep", "label") else 5,
            on_tick=interrupt if during == "recording" else None,
            keep=interrupt if during == "keep" else None,
            label=interrupt if during == "label" else None,
        )

    sent = [c.args[0] for c in session.client.send.call_args_list]
    commands = [json.loads(line)["command"] for line in sent[:-1]]
    assert commands == [
        "start",
        *(["stop"] if during in ("keep", "label") else []),
        "estop",
        "discard",
    ]
    assert sent[-1] == "quit"
    session.operator.prompt.assert_not_called()


@pytest.mark.e2e
def test_release_while_following_stops_then_turns_the_torque_off(tmp_path):
    project = mock_project(tmp_path / ".roboloom")
    with Session.launch(project / "config.yaml", screen=False, operator=None) as s:
        s.wait_ready(30)
        s.start("released mid-episode")
        s.release(confirm=True)
        deadline = time.monotonic() + 5
        mode = None
        while time.monotonic() < deadline and mode != "RELEASED":
            mode = s.status().get("follower", {}).get("fields", {}).get("mode")
            time.sleep(0.1)
        assert mode == "RELEASED"


def test_live_quit_releases_the_follower_unless_hold(tmp_path):
    from roboloom.ui.live import LiveSession

    class Client:
        def __init__(self) -> None:
            self.sent: list[str] = []

        def send(self, line: str) -> None:
            self.sent.append(line)

    for answer, expected in (("", ["release", "quit"]), ("hold", ["quit"]), ("no", [])):
        client = Client()
        live = LiveSession(
            client,  # type: ignore[arg-type]
            None,  # type: ignore[arg-type]
            tmp_path / "dora.log",
            "test",
            limp_on_quit=["leader"],
            held=["follower"],
        )
        live.submit("quit")
        assert "follower torque off" in live.prompt().plain
        live.submit(answer)
        assert client.sent == expected
