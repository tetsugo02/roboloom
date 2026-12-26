"""Experiments (`configs/roboloom/<name>.yaml` of the project): the robot and options,
what the nodes are given on top of their files, where the episodes go, and how
`roboloom infer|record --experiment` runs."""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml
from conftest import add_tests_pythonpath, mock_project
from test_policy_remote import KEY, _free_address

from roboloom import cli
from roboloom.config import declared_options, load_config, load_experiment
from roboloom.errors import ConfigError
from roboloom.policy import remote
from roboloom.recording import episodes
from roboloom.recording.manifest import snapshot
from roboloom.runtime.node import config_from_env
from roboloom.runtime.session import Session, config_env, steps_done, steps_timeout
from roboloom.ui import launcher
from roboloom.ui.launcher import LaunchPlan, last_path, load_last, save_last

EXPERIMENT = {
    "help": "the slow policy on the drawer task",
    "robot": "rakuda2",
    "options": ["policy"],
    "dataset": {"root": "data/drawer", "repo_id": "local/drawer"},
    "nodes": {
        "controllers.policy": {
            "factory": "policies:creep",
            "kwargs": {"step": 5.0},
            "rate_hz": 5,
        }
    },
    "task": "creep",
    "seconds": 1.5,
    "episodes": 2,
}


def _project(tmp_path: Path, monkeypatch, **changes) -> Path:
    """A project with a mock Rakuda2 and the experiment `drawer`, entered."""
    mock_project(tmp_path / ".roboloom")
    directory = tmp_path / "configs" / "roboloom"
    directory.mkdir(parents=True)
    experiment = {k: v for k, v in {**EXPERIMENT, **changes}.items() if v is not None}
    (directory / "drawer.yaml").write_text(yaml.safe_dump(experiment))
    monkeypatch.chdir(tmp_path)
    add_tests_pythonpath(monkeypatch)
    return directory / "drawer.yaml"


def _plans(monkeypatch) -> list:
    started: list = []
    monkeypatch.setattr(
        cli, "_start", lambda args, cfg, plan, **kw: started.append((cfg, plan))
    )
    return started


def test_an_experiment_lays_its_settings_over_the_robots(tmp_path, monkeypatch):
    file = _project(tmp_path, monkeypatch)
    run = load_experiment("drawer")
    assert run == load_experiment(file) == load_experiment(str(file))
    assert (run.name, run.robot, run.options) == ("drawer", "rakuda2", ("policy",))
    assert (run.task, run.seconds, run.episodes, run.home, run.steps) == (
        "creep",
        1.5,
        2,
        None,
        None,
    )
    assert run.dataset["root"] == str(tmp_path / "data" / "drawer")  # from the project
    cfg = load_config("rakuda2", options=run.options, experiment=run)
    policy = cfg.controllers["policy"]
    assert policy.rate_hz == 5 and policy.cfg["factory"] == "policies:creep"
    assert policy.cfg["kwargs"] == {"step": 5.0}
    assert policy.cfg["max_speed"] == {"follower": 1024}  # the robot's file, kept
    # the dataset is where the experiment says, without the options' names
    assert cfg.output == str(tmp_path / "data" / "drawer")
    assert cfg.repo_id == "local/drawer"
    # without it nothing changes; the nodes load it as the launching process did
    plain = load_config("rakuda2", options=["policy"])
    assert plain.controllers["policy"].rate_hz == 15
    assert plain.output.endswith("rakuda2-eval") and plain.experiment is None
    again = config_from_env(cfg.path, config_env(cfg))
    assert again.controllers["policy"].rate_hz == 5 and again.output == cfg.output
    saved = snapshot(cfg)
    assert saved is not None and saved["experiment"] == "drawer"
    assert saved["controllers"]["policy"]["rate_hz"] == 5


def test_a_node_may_be_given_another_file_of_the_robot(tmp_path, monkeypatch):
    nodes = {"controllers.policy": "nodes/policy_slow.yaml"}
    _project(tmp_path, monkeypatch, nodes=nodes, dataset=None)
    robot = tmp_path / ".roboloom" / "rakuda2" / "nodes"
    (robot / "policy_slow.yaml").write_text("extends: policy.yaml\nrate_hz: 3\n")
    run = load_experiment("drawer")
    cfg = load_config("rakuda2", options=run.options, experiment=run)
    assert cfg.controllers["policy"].rate_hz == 3
    assert cfg.output.endswith("rakuda2-eval")  # no dataset given: the robot's


def test_what_an_experiment_may_not_say_is_named(tmp_path, monkeypatch):
    _project(tmp_path, monkeypatch)
    for change, problem in (
        ({"secnds": 3}, "unknown keys secnds \\(did you mean seconds\\?\\)"),
        ({"seconds": 0}, "seconds: expected a positive number"),
        ({"episodes": 1.5}, "episodes: expected a whole number"),
        ({"home": ""}, "home: expected true, false, or a non-empty pose name"),
        ({"home": 1}, "home: expected true, false, or a non-empty pose name"),
        ({"confirm": 1}, "confirm: expected true or false"),
        ({"steps": 0}, "steps: expected a whole number, at least 1"),
        ({"steps": 50}, "write seconds or steps"),
        ({"dataset": {"rooot": "x"}}, "unknown keys rooot"),
        ({"nodes": {"policy": {}}}, "expected <role>.<node>"),
        (
            {"nodes": {"followers.follower": {"limits": []}}},
            "an experiment does not change a follower",
        ),
        ({"nodes": {"controllers.policy": 3}}, "expected a node file of the robot"),
    ):
        with pytest.raises(ConfigError, match=problem):
            load_experiment({**EXPERIMENT, **change})
    with pytest.raises(ConfigError, match="no experiment 'drawr'.*drawer"):
        load_experiment("drawr")
    # what only the robot's configuration can tell
    for nodes, problem in (
        (
            {"controllers.polcy": {"rate_hz": 5}},
            "nodes.controllers.polcy is not a node",
        ),
        ({"controllers.policy": {"rate_hx": 5}}, "rate_hx"),
    ):
        run = load_experiment({**EXPERIMENT, "nodes": nodes})
        with pytest.raises(ConfigError, match=problem):
            load_config("rakuda2", options=run.options, experiment=run)


def test_load_config_checks_a_mapping_like_the_file(tmp_path, monkeypatch):
    """It ignored a key it does not know, where `Session.launch` refuses it."""
    _project(tmp_path, monkeypatch)
    for change, problem in (
        ({"dataset_fps": 10}, "experiment: unknown keys dataset_fps"),
        ({"dataset": {"rooot": "x"}}, "experiment.dataset: unknown keys rooot"),
        ({"seconds": 0}, "experiment.seconds: expected a positive number"),
    ):
        with pytest.raises(ConfigError, match=problem):
            load_config(
                "rakuda2", options=["policy"], experiment={**EXPERIMENT, **change}
            )
    cfg = load_config("rakuda2", options=["policy"], experiment=EXPERIMENT)
    assert cfg.output == str(tmp_path / "data" / "drawer")  # from the project
    assert cfg.controllers["policy"].rate_hz == 5
    assert cfg.experiment == {
        "name": "experiment",
        "nodes": EXPERIMENT["nodes"],
        "dataset": {**EXPERIMENT["dataset"], "root": cfg.output},
    }
    saved = snapshot(cfg)
    assert saved is not None and saved["experiment"] == "experiment"
    # what a configuration was loaded with loads it again
    again = load_config("rakuda2", options=cfg.options, experiment=cfg.experiment)
    assert again.experiment == cfg.experiment and again.output == cfg.output
    child = config_from_env(cfg.path, config_env(cfg))
    assert child.experiment == cfg.experiment and child.output == cfg.output


def test_infer_runs_as_the_experiment_says(tmp_path, monkeypatch):
    file = _project(tmp_path, monkeypatch)
    started = _plans(monkeypatch)
    cli.main(["infer", "--plain", "--experiment", "drawer"])
    cli.main(
        ["infer", "--plain", "--experiment", str(file), "--seconds", "3", "--home"]
    )
    cli.main(["infer", "rakuda2", "--plain", "--experiment", "drawer", "--task", "x"])
    cfg, plan = started[0]
    assert cfg.controllers["policy"].rate_hz == 5 and cfg.repo_id == "local/drawer"
    assert (plan.task, plan.seconds, plan.episodes, plan.home) == (
        "creep",
        1.5,
        2,
        False,
    )
    # words on the command line win
    assert started[1][1].seconds == 3 and started[1][1].home
    assert started[2][1].task == "x" and started[2][1].episodes == 2
    with pytest.raises(SystemExit, match="no experiment 'drawr'"):
        cli.main(["infer", "--plain", "--experiment", "drawr"])
    with pytest.raises(SystemExit, match="give --seconds or --steps, or `seconds:`"):
        cli.main(["infer", "--plain"])


@pytest.mark.parametrize("command", ["record", "infer"])
@pytest.mark.parametrize(
    ("home_flag", "expected"),
    [([], "stow"), (["--home"], True), (["--home", "ready"], "ready")],
)
def test_home_name_reaches_plain_recording(
    tmp_path, monkeypatch, command, home_flag, expected
):
    from roboloom.ui import record

    file = _project(tmp_path, monkeypatch, home="stow")
    assert load_experiment(file).home == "stow"
    session = Mock()
    session.process.returncode = 0
    session.save_failures = []
    monkeypatch.setattr(Session, "launch", Mock(return_value=session))
    runner = Mock()
    monkeypatch.setattr(record, "record", runner)
    cli.main([command, "--plain", "--experiment", str(file), *home_flag])
    assert runner.call_args.kwargs["home"] == expected


def test_named_home_reaches_the_live_backend_without_the_launcher(
    tmp_path, monkeypatch
):
    from roboloom.ui import app

    file = _project(tmp_path, monkeypatch, home="stow")
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    run_backend = Mock(return_value="quit")
    monkeypatch.setattr(app, "run_backend", run_backend)
    cli.main(["record", "--experiment", str(file), "--home", "ready"])
    backend = run_backend.call_args.args[0]
    assert backend.recording.home == "ready"
    session = Mock()
    session.failed_nodes.return_value = []
    session.cfg.followers = {}
    backend._prepare(session)
    assert backend._home_prompt == "ready"
    session.home.assert_not_called()
    backend._execute(session, "home stow")
    session.home.assert_called_once_with(pose="stow")


def test_record_takes_an_experiment_too(tmp_path, monkeypatch):
    _project(
        tmp_path,
        monkeypatch,
        options=None,
        nodes=None,
        task="stack the cups",
        seconds=20,
        episodes=None,
        home=True,
    )
    started = _plans(monkeypatch)
    cli.main(["record", "--plain", "--experiment", "drawer"])
    cfg, plan = started[0]
    assert "policy" not in cfg.options and cfg.repo_id == "local/drawer"
    assert (plan.task, plan.seconds, plan.episodes, plan.home) == (
        "stack the cups",
        20,
        1,
        True,
    )
    with pytest.raises(SystemExit, match="record: give --task"):
        cli.main(["record", "--plain", "--seconds", "5"])


@pytest.mark.parametrize(
    ("configured", "flag", "expected"),
    [
        (None, False, False),
        (False, False, False),
        (True, False, True),
        (False, True, True),
    ],
)
def test_confirm_uses_the_flag_then_the_experiment(
    tmp_path, monkeypatch, configured, flag, expected
):
    _project(tmp_path, monkeypatch, confirm=configured)
    assert load_experiment("drawer").confirm is configured
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    started = _plans(monkeypatch)
    for mode in ("record", "infer"):
        cli.main(
            [
                mode,
                "--plain",
                "--experiment",
                "drawer",
                *(["--confirm"] if flag else []),
            ]
        )
    assert [plan.confirm for _, plan in started] == [expected, expected]


def test_infer_confirm_requires_a_task(monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    with pytest.raises(SystemExit, match="infer: --confirm needs --task"):
        cli.main(["infer", "--seconds", "1", "--confirm"])


@pytest.mark.parametrize("plain", [[], ["--plain"]])
def test_confirm_requires_a_terminal_on_stdin(monkeypatch, plain):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    with pytest.raises(SystemExit, match="--confirm requires a terminal on stdin"):
        cli.main(["record", "--task", "pick", "--seconds", "1", "--confirm", *plain])


def _launcher(monkeypatch, *answers) -> tuple[Mock, list]:
    """A terminal whose launcher answers `answers` (a LaunchPlan, "ok": what it opened
    with, or None: cancelled). Returns the launcher's mock, and what would be started;
    no device's EEPROM is read before that."""
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    left = list(answers)

    def show(_path, plan, **_):
        answer = left.pop(0) if left else None
        return plan if answer == "ok" else answer

    choose = Mock(side_effect=show)
    monkeypatch.setattr(launcher, "choose", choose)
    started = _plans(monkeypatch)
    # the comparison with the devices comes after the choice as well
    monkeypatch.setattr(cli, "_commission", lambda cfg: started.append((cfg, None)))
    return choose, started


@pytest.mark.parametrize(
    "words",
    [
        ["--experiment", "drawer"],
        ["launch", "--experiment", "drawer"],
        ["launch", "rakuda2", "--with", "digit"],
        ["rakuda2", "--without", "digit"],
        ["rakuda2", "--sensors", "camera"],
        ["rakuda2", "--observe", ""],
    ],
)
def test_launch_starts_nothing_before_the_choice(tmp_path, monkeypatch, words):
    _project(tmp_path, monkeypatch)
    choose, started = _launcher(monkeypatch)
    cli.main(words)
    assert choose.call_count == 1 and started == []


def test_the_launcher_opens_with_what_the_experiment_says(tmp_path, monkeypatch):
    file = _project(tmp_path, monkeypatch, home="stow", confirm=True)
    config = tmp_path / ".roboloom" / "rakuda2" / "config.yaml"
    last = LaunchPlan(
        mode="record",
        options=("digit",),
        mock=True,
        task="another task",
        seconds=99,
        episodes=7,
        sensors=["digit_left"],
        observe=["digit_left"],
        video_codec="av1",
    )
    save_last(config, last)
    remembered = last_path(config).read_text()
    choose, started = _launcher(monkeypatch, "ok")
    cli.main(["--experiment", "drawer"])  # its robot: no robot list either
    (shown,) = [call.args[1] for call in choose.call_args_list]
    assert shown == LaunchPlan(
        mode="infer",
        options=("policy",),
        mock=True,  # not said by the experiment: as last time
        task="creep",
        seconds=1.5,
        episodes=2,
        home=True,
        home_pose="stow",
        confirm=True,
        video_codec="av1",
        policy_before_infer=True,  # leaving infer keeps the experiment's policy
    )
    assert choose.call_args.kwargs["experiment"] == load_experiment(file)
    ((cfg, plan),) = started
    assert plan == shown and cfg.repo_id == "local/drawer"
    assert cfg.controllers["policy"].rate_hz == 5
    assert last_path(config).read_text() == remembered


@pytest.mark.parametrize(
    ("changes", "last", "expected"),
    [
        # a length without a policy: recording. Otherwise the operation of last time
        ({"options": None, "nodes": None}, "run", ("record", 1.5, 0)),
        ({"options": None, "nodes": None, "seconds": None}, "record", ("record", 9, 0)),
        # the last run's policy is off with the experiment's options: not `infer`
        ({"options": None, "nodes": None, "seconds": None}, "infer", ("run", 9, 0)),
        ({"seconds": None}, "run", ("infer", 9, 0)),
        ({"seconds": None, "steps": 50}, "run", ("infer", 0, 50)),
        # `infer` turns the policy on by itself, so a file for it may leave it out: its
        # nodes are there only with the policy, or its steps are a policy's
        ({"options": None}, "record", ("infer", 1.5, 0)),
        (
            {"options": None, "nodes": None, "seconds": None, "steps": 50},
            "run",
            ("infer", 0, 50),
        ),
    ],
)
def test_the_launchers_operation_and_length_follow_the_experiment(
    tmp_path, monkeypatch, changes, last, expected
):
    _project(tmp_path, monkeypatch, **changes)
    config = tmp_path / ".roboloom" / "rakuda2" / "config.yaml"
    save_last(
        config,
        LaunchPlan(last, ("policy",) if last == "infer" else ("digit",), seconds=9),
    )
    choose, _ = _launcher(monkeypatch)
    cli.main(["--experiment", "drawer"])
    shown = choose.call_args.args[1]
    assert (shown.mode, shown.seconds, shown.steps) == expected
    policy = expected[0] == "infer"
    assert shown.options == (("policy",) if policy else ())  # never last time's
    assert shown.policy_before_infer is (True if policy else None)
    if "options" in changes:  # what the command line turns off stays off
        cli.main(["--experiment", "drawer", "--without", "policy"])
        assert choose.call_args.args[1].options == ()
        # and what it turns on stays on, also when the policy cannot be used with it
        cli.main(["--experiment", "drawer", "--with", "gravity"])
        assert choose.call_args.args[1].options == ("gravity",)


def test_options_given_to_launch_win_over_the_last_launch(tmp_path, monkeypatch):
    _project(tmp_path, monkeypatch)
    config = tmp_path / ".roboloom" / "rakuda2" / "config.yaml"
    choose, started = _launcher(monkeypatch, None, None, None, None, "ok", None)
    cli.main(["launch", "rakuda2", "--with", "digit"])  # nothing remembered yet
    assert choose.call_args.args[1] == LaunchPlan(options=("digit",))
    last = LaunchPlan(
        mode="record",
        options=("gravity",),
        task="pick",
        seconds=9,
        episodes=3,
        sensors=["camera"],
        observe=[],
    )
    save_last(config, last)
    cli.main(["rakuda2"])
    assert choose.call_args.args[1] == last  # nothing said: exactly the last choice
    cli.main(["rakuda2", "--with", "digit"])
    # the sensors chosen last time belonged to other options
    assert choose.call_args.args[1] == LaunchPlan(
        mode="record", options=("digit",), task="pick", seconds=9, episodes=3
    )
    cli.main(["rakuda2", "--sensors", "", "--observe", "leader", "--mock"])
    shown = choose.call_args.args[1]
    assert (shown.options, shown.sensors, shown.observe, shown.mock) == (
        ("gravity",),
        [],
        ["leader"],
        True,
    )
    cli.main(["rakuda2", "--with", "digit"])
    ((cfg, plan),) = started
    assert cfg.options == plan.options == ("digit",)


def test_the_video_codec_given_to_launch_is_not_lost(tmp_path, monkeypatch):
    _project(tmp_path, monkeypatch)
    choose, _ = _launcher(monkeypatch)
    cli.main(["rakuda2", "--video-codec", "libsvtav1"])  # an alias: `av1` has a button
    assert choose.call_args.args[1].video_codec == "av1"
    choose.reset_mock()
    with pytest.raises(SystemExit, match="'bogus' is not a video codec"):
        cli.main(["rakuda2", "--with", "digit", "--video-codec", "bogus"])
    choose.assert_not_called()


@pytest.mark.parametrize("command", ["record", "infer", "run"])
def test_the_other_commands_still_start_an_experiment_directly(
    tmp_path, monkeypatch, command
):
    _project(tmp_path, monkeypatch)
    choose, started = _launcher(monkeypatch)
    cli.main([command, "--experiment", "drawer"])
    choose.assert_not_called()
    ((_, plan),) = started
    assert plan.mode == command


@pytest.mark.parametrize("experiment", [False, True])
def test_an_experiments_choice_is_not_the_next_plain_launchs(
    tmp_path, monkeypatch, experiment
):
    file = _project(tmp_path, monkeypatch)
    config = tmp_path / ".roboloom" / "rakuda2" / "config.yaml"
    chosen = LaunchPlan(mode="infer", options=("policy",), task="creep", seconds=1.5)
    monkeypatch.setattr(launcher.LauncherApp, "run", lambda self: chosen)
    run = load_experiment(file) if experiment else None
    assert launcher.choose(config, LaunchPlan(), experiment=run) == chosen
    remembered = load_last(config, declared_options(config))
    assert remembered == (None if experiment else chosen)


@pytest.mark.asyncio
async def test_the_launcher_shows_the_experiment_and_its_length(tmp_path, monkeypatch):
    from textual.widgets import Input, Static

    file = _project(tmp_path, monkeypatch, seconds=None, steps=50)
    config = tmp_path / ".roboloom" / "rakuda2" / "config.yaml"
    initial = LaunchPlan(
        "infer", ("policy",), task="creep", steps=50, policy_before_infer=True
    )
    app = launcher.LauncherApp(config, initial, experiment=load_experiment(file))
    async with app.run_test(size=(120, 50)) as pilot:
        summary = app.query_one("#summary", Static)
        lines = str(summary.render()).splitlines()
        assert "experiment: drawer" in lines
        assert "dataset: local/drawer" in lines  # not the robot's name and `-eval`
        steps = "length: 50 steps of the policy per episode, unless seconds are typed"
        assert steps in lines
        assert app._read().steps == 50

        app.query_one("#mode-record").value = True  # steps count a policy's actions
        await pilot.pause()
        plan = app._read()
        assert (plan.mode, plan.steps) == ("record", 0)
        assert "seconds > 0" in app._problem(plan)
        assert steps not in str(summary.render()).splitlines()
        app.query_one("#mode-infer").value = True
        await pilot.pause()
        assert app._read().steps == 50

        app.query_one("#seconds", Input).value = "4"
        await pilot.pause()
        assert steps not in str(summary.render()).splitlines()
        await pilot.press("ctrl+s")
    plan = app.return_value
    assert isinstance(plan, LaunchPlan)
    assert (plan.mode, plan.seconds, plan.steps) == ("infer", 4, 0)


def test_an_episode_may_be_given_in_steps_of_the_policy(tmp_path, monkeypatch):
    _project(tmp_path, monkeypatch, seconds=None, steps=50)
    started = _plans(monkeypatch)
    cli.main(["infer", "--plain", "--experiment", "drawer"])
    cli.main(["infer", "--plain", "--experiment", "drawer", "--seconds", "4"])
    cli.main(["infer", "--plain", "--experiment", "drawer", "--steps", "10"])
    plans = [plan for _, plan in started]
    assert [p.steps for p in plans] == [50, 0, 10]  # the command line wins
    assert plans[1].seconds == 4
    with pytest.raises(SystemExit, match="give --seconds or --steps, not both"):
        cli.main(["infer", "--plain", "--seconds", "4", "--steps", "10"])
    with pytest.raises(SystemExit, match="steps, which count a policy's actions"):
        cli.main(["record", "--plain", "--experiment", "drawer", "--task", "x"])
    # the time is only the episode's limit: 50 actions at 5 Hz, half as long again + 5 s
    assert steps_timeout(started[0][0], 50) == pytest.approx(50 / 5 * 1.5 + 5)
    with pytest.raises(ConfigError, match="no controller here is a policy"):
        steps_timeout(load_config("rakuda2", options=[]), 50)


def test_the_progress_line_counts_steps_or_time():
    from roboloom.ui.record import progress

    by_time = progress(0, 2, 5.0, 20.0)
    assert by_time == "episode 1/2  [█████░░░░░░░░░░░░░░░] 25%  15.0 s left"
    by_steps = progress(1, 10, 30.0, 155.0, 137, 500)
    assert by_steps.startswith("episode 2/10  step 137/500  [█████░░░░░░░░░░░░░░░] 27%")
    assert by_steps.endswith("at most 125.0 s left")
    assert progress(2, 2, 0.0, 9.0, 600, 500).startswith(
        "episode 3 (2 planned)  step 500/500  [████████████████████] 100%"
    )


def test_the_policy_server_reads_the_same_experiment_file(tmp_path, monkeypatch):
    server = {"address": "127.0.0.1:19002", "timeout_s": 5}
    policy = {**EXPERIMENT["nodes"]["controllers.policy"], "server": server}
    file = _project(tmp_path, monkeypatch, nodes={"controllers.policy": policy})
    assert remote.served_by_experiment(str(file)) == (
        "policies:creep",
        {"step": 5.0},
        server,
    )
    with pytest.raises(SystemExit, match="give one of"):
        remote.main(["policies:creep", "--experiment", str(file)])
    served: list[tuple] = []
    monkeypatch.setattr(
        remote, "serve", lambda *a, **k: served.append((a, k["kwargs"]))
    )
    cli.main(["serve-policy", "--experiment", str(file)])  # the command, not the module
    assert served == [(("policies:creep", server["address"]), {"step": 5.0})]
    file.write_text(yaml.safe_dump({"nodes": {"inputs.leader": "nodes/leader.yaml"}}))
    with pytest.raises(ConfigError, match="expected one policy under nodes"):
        remote.served_by_experiment(str(file))


def test_what_an_experiment_changes_is_not_blamed_on_an_option(tmp_path, monkeypatch):
    """An option without a dataset of its own must not change the recorded features;
    the comparison is made with the experiment on both sides."""
    camera = {"width": 320, "height": 240}
    _project(tmp_path, monkeypatch, nodes={"sensors.camera": camera})
    config = tmp_path / ".roboloom" / "rakuda2" / "config.yaml"
    tree = yaml.safe_load(config.read_text())
    tree["options"]["quiet"] = {"help": "changes nothing that is recorded"}
    config.write_text(yaml.safe_dump(tree, sort_keys=False))
    run = load_experiment("drawer")
    cfg = load_config(run.robot, options=["quiet"], mock=True, experiment=run)
    assert "quiet" in cfg.options  # loaded: the camera size is the experiment's doing


@pytest.mark.e2e
def test_an_episode_ends_when_the_policy_has_taken_its_steps(tmp_path, monkeypatch):
    policy = {**EXPERIMENT["nodes"]["controllers.policy"], "rate_hz": 15}
    _project(tmp_path, monkeypatch, nodes={"controllers.policy": policy})
    with Session.launch(experiment="drawer", mock=True) as s:  # robot and options: its
        s.wait_ready(30)
        seen: list[int] = []
        began = time.monotonic()
        s.record("creep", 30.0, steps=6, on_tick=lambda st: seen.append(steps_done(st)))
        (result,) = s.wait_saves()
        took = time.monotonic() - began
    assert result.saved
    assert max(seen) >= 6 and took < 10  # 6 actions at 15 Hz, not 30 s
    assert seen == sorted(seen)  # counted up from the start of the episode
    assert episodes.read(tmp_path / "data" / "drawer")[0]["task"] == "creep"


@pytest.mark.e2e
def test_an_experiment_runs_with_its_server_and_saves_where_it_says(
    tmp_path, monkeypatch, capsys
):
    """One file for both sides: the policy server reads the policy it loads from it,
    the policy node connects to it, and the episodes go to the experiment's dataset."""
    monkeypatch.setenv(remote.AUTHKEY_ENV, KEY)
    server = {"address": _free_address(), "timeout_s": 5}
    policy = {
        **EXPERIMENT["nodes"]["controllers.policy"],
        "backend": "server",
        "server": server,
    }
    file = _project(
        tmp_path, monkeypatch, nodes={"controllers.policy": policy}, seconds=0.6
    )
    command = [
        sys.executable,
        "-m",
        "roboloom.policy.remote",
        "--experiment",
        str(file),
    ]
    serving = subprocess.Popen(command, cwd=tmp_path)
    try:
        cli.main(["infer", "--plain", "--experiment", "drawer"])
    finally:
        serving.terminate()
        serving.wait(10)
    root = tmp_path / "data" / "drawer"
    records = episodes.read(root)
    assert [records[k]["task"] for k in (0, 1)] == ["creep"] * 2
    capsys.readouterr()
    cli.main(["check-dataset", "--experiment", "drawer"])
    assert f"dataset: {root}" in capsys.readouterr().out
    cli.main(["label", "--experiment", "drawer", "1", "success"])
    assert episodes.read(root)[1]["label"] == "success"
