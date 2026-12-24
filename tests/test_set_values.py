"""`--set PATH=VALUE`: one value of a node changed on the command line, through the same
checks and to the same places as a value of the experiment file."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

import pytest
import yaml
from test_experiments import EXPERIMENT, _launcher, _plans, _project

from roboloom import cli
from roboloom.config import (
    declared_options,
    load_config,
    load_experiment,
    parse_change,
    with_changes,
)
from roboloom.errors import ConfigError
from roboloom.recording.manifest import snapshot
from roboloom.runtime.node import config_from_env
from roboloom.runtime.session import config_env
from roboloom.ui import launcher
from roboloom.ui.launcher import LaunchPlan, load_last, save_last

POLICY = "controllers.policy"
RATE = "controllers.policy.rate_hz"
CHECKPOINT = "controllers.policy.kwargs.checkpoint"


def _set(*changes: str) -> list[str]:
    return [word for change in changes for word in ("--set", change)]


def _changed(*changes: str, run=None):
    return with_changes(run, map(parse_change, changes))


def test_one_value_is_changed_without_a_file(tmp_path, monkeypatch):
    """The issue: another checkpoint kept the other kwargs only when all were repeated."""
    _project(tmp_path, monkeypatch)
    started = _plans(monkeypatch)
    words = _set(f"{RATE}=3", f"{CHECKPOINT}=/runs/a=1/step_20000.ckpt")
    cli.main(["infer", "--plain", "--experiment", "drawer", *words])
    cli.main(
        ["infer", "--plain", "--seconds", "2", *words]
    )  # and without an experiment
    (cfg, plan), (alone, short) = started
    checkpoint = "/runs/a=1/step_20000.ckpt"
    policy = cfg.controllers["policy"]
    assert policy.rate_hz == 3
    assert policy.cfg["kwargs"] == {"step": 5.0, "checkpoint": checkpoint}
    assert policy.cfg["factory"] == "policies:creep" and plan.task == "creep"
    policy = alone.controllers["policy"]
    assert policy.rate_hz == 3 and policy.cfg["kwargs"] == {"checkpoint": checkpoint}
    assert policy.cfg["factory"] == "roboloom.policy:hold" and short.seconds == 2


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("5", 5),
        ("1e-4", 1e-4),
        ("true", True),
        # as the experiment file reads them: the text "False" would count as true
        ("False", False),
        ("True", True),
        ("null", None),
        ("a=b", "a=b"),
        ("[camera, digit_left]", ["camera", "digit_left"]),
        ('"False"', "False"),
    ],
)
def test_how_a_value_is_read(text, value):
    run = _changed(f"{POLICY}.kwargs.x.y={text}")
    read = run.nodes[POLICY]["kwargs"]["x"]["y"]
    assert read == value and type(read) is type(value)


def test_what_wins(tmp_path, monkeypatch):
    _project(tmp_path, monkeypatch)
    started = _plans(monkeypatch)
    words = _set(
        f"{RATE}=3", f"{RATE}=4", f"{POLICY}.observe=[]", "recorder.video_codec=av1"
    )
    command = ["infer", "--plain", "--experiment", "drawer", *words]
    cli.main(command)
    cli.main([*command, "--observe", "camera", "--video-codec", "h264"])
    (cfg, _), (other, _) = started
    assert cfg.controllers["policy"].rate_hz == 4  # the later one
    assert cfg.controllers["policy"].observes() == []
    assert cfg.recorder["video_codec"] == "av1"
    # the options for one of these values win over a --set of it
    assert other.controllers["policy"].observes() == ["camera"]
    assert other.recorder["video_codec"] == "h264"


def test_a_change_is_laid_over_like_a_file(tmp_path, monkeypatch):
    _project(tmp_path, monkeypatch)
    run = load_experiment("drawer")
    changed = _changed(
        "recorder.quality.max_missing_rate=0.2",
        f'{POLICY}.kwargs={{"a": 1}}',
        f"{POLICY}.hooks=[]",
        run=run,
    )
    assert changed.nodes == {
        POLICY: {
            **EXPERIMENT["nodes"][POLICY],
            "kwargs": {"step": 5.0, "a": 1},
            "hooks": [],
        },
        "recorder": {"quality": {"max_missing_rate": 0.2}},
    }
    assert (changed.name, changed.task, changed.dataset) == (
        run.name,
        run.task,
        run.dataset,
    )
    assert run == load_experiment("drawer")  # not changed itself


@pytest.mark.parametrize(
    ("words", "problem"),
    [
        (
            _set("rate_hz=5"),
            "rate_hz: expected <role>.<node>.<key>.* or recorder.<key>",
        ),
        (
            _set(f"{POLICY}=nodes/x.yaml"),
            "controllers.policy: expected <role>.<node>.<k",
        ),
        (_set("recorder=1"), "recorder: expected <role>.<node>.<key>"),
        (_set("task=x"), "task: expected <role>.<node>.<key>"),
        (_set("dataset.fps=10"), "dataset.fps: expected <role>.<node>.<key>"),
        (_set("nodes.a.b=1"), "nodes.a.b: expected <role>.<node>.<key>"),
        # not a key of the file: `unknown_keys` would let it pass
        (_set(f"{POLICY}.__dir__=/x"), "__dir__: expected <role>.<node>.<key>"),
        (_set("recorder.__dir__=/x"), "__dir__: expected <role>.<node>.<key>"),
        # the nodes get the values as JSON, which has no date
        (_set(f"{POLICY}.kwargs.day=[2026-01-01]"), "date is not JSON serializable"),
        (_set("session.bell.x=1"), "session.bell.x: expected <role>.<node>.<key>"),
        (_set(RATE), "expected <key>\\[.<key>...\\]=<value>"),
        (_set("followers.follower.control_hz=5"), "does not change a follower"),
        (_set("recorder.max_age_ms.camera=900"), "recorder.max_age_ms: an experiment"),
        (_set("recorder.qualty={}"), "unknown keys qualty \\(did you mean quality"),
        # what only the robot's configuration can tell, as for an experiment file
        (_set("controllers.polcy.rate_hz=5"), "nodes.controllers.polcy is not a node"),
        (_set(f"{POLICY}.rate_hx=5"), "unknown keys rate_hx \\(did you mean rate_hz"),
        (_set(f"{RATE}=fast"), "rate_hz"),
        # an entry of a list has no name of its own
        (
            _set(f"{POLICY}.followers.0=x"),
            "followers.0: .*followers is a list; give the",
        ),
        # another option of the command replaces the same value
        (
            ["--policy", "m:f", *_set(f"{POLICY}.factory=a:b")],
            "--policy or --set controllers.policy.factory, not both",
        ),
        (
            ["--policy-kwargs", "{}", *_set(f"{CHECKPOINT}=x")],
            "--policy-kwargs or --set controllers.policy.kwargs.checkpoint, not both",
        ),
    ],
)
def test_what_cannot_be_set_is_refused_by_name(tmp_path, monkeypatch, words, problem):
    _project(tmp_path, monkeypatch)
    started = _plans(monkeypatch)
    with pytest.raises(SystemExit, match=f"^error: .*{problem}"):
        cli.main(["infer", "--plain", "--experiment", "drawer", *words])
    assert started == []
    # the other two go together
    words = ["--policy", "m:f", *_set(f"{CHECKPOINT}=x")]
    cli.main(["infer", "--plain", "--experiment", "drawer", *words])
    assert len(started) == 1


def test_a_node_given_as_a_file_is_not_changed(tmp_path, monkeypatch):
    hooks = [{"factory": "a:b"}]
    policy = {**EXPERIMENT["nodes"][POLICY], "hooks": hooks}
    nodes = {POLICY: policy, "inputs.leader": "nodes/leader_gravity.yaml"}
    _project(tmp_path, monkeypatch, nodes=nodes)
    run = load_experiment("drawer")
    with pytest.raises(
        ConfigError,
        match="nodes.inputs.leader is the file nodes/leader_gravity.yaml; give a node "
        "file that extends it instead",
    ):
        _changed("inputs.leader.poll_hz=50", run=run)
    with pytest.raises(ConfigError, match="hooks is a list; give the whole list"):
        _changed(f"{POLICY}.hooks.0.budget_ms=3", run=run)


@pytest.mark.parametrize("where", ["experiment", "robot", "set"])
@pytest.mark.parametrize("key", ["factory", "kwargs.checkpoint"])
def test_what_a_policy_server_loads_is_not_set_here(tmp_path, monkeypatch, where, key):
    """The policy node would not use it, and the server would not know of it."""
    policy = dict(EXPERIMENT["nodes"][POLICY])
    if where == "experiment":
        policy["backend"] = "server"
    _project(tmp_path, monkeypatch, nodes={POLICY: policy})
    node = tmp_path / ".roboloom" / "rakuda2" / "nodes" / "policy.yaml"
    if where == "robot":
        node.write_text(node.read_text() + "backend: server\n")
    started = _plans(monkeypatch)
    words = _set(f"{POLICY}.{key}=x:y")
    if where == "set":
        words += _set(f"{POLICY}.backend=server")
    command = ["infer", "--plain", "--experiment", "drawer"]
    with pytest.raises(
        SystemExit, match=f"{POLICY}.{key}: with backend: server the policy server"
    ):
        cli.main([*command, *words])
    server = _set(f"{POLICY}.backend=server", f"{POLICY}.server.address=h:1")
    cli.main([*command, *_set(f"{RATE}=3"), *server])  # what this side reads
    ((cfg, _),) = started
    assert cfg.controllers["policy"].cfg["server"] == {"address": "h:1"}


def test_the_nodes_and_the_dataset_get_the_values(tmp_path, monkeypatch):
    _project(tmp_path, monkeypatch)
    run = load_experiment("drawer")
    changes = {RATE: 3, CHECKPOINT: "x.ckpt", "recorder.min_free_gb": 0}
    for base, name in ((run, "drawer"), (None, "")):
        given = with_changes(base, changes.items())
        cfg = load_config("rakuda2", options=["policy"], experiment=given)
        child = config_from_env(cfg.path, config_env(cfg))
        again = load_config(
            "rakuda2",
            options=cfg.options,
            experiment=json.loads(json.dumps(cfg.experiment)),
        )
        for loaded in (cfg, child, again):
            assert loaded.controllers["policy"].rate_hz == 3
            assert loaded.controllers["policy"].cfg["kwargs"]["checkpoint"] == "x.ckpt"
            assert loaded.recorder["min_free_gb"] == 0
            assert loaded.experiment == cfg.experiment
        saved = snapshot(cfg)
        assert saved is not None and saved["set"] == changes
        assert saved["controllers"]["policy"]["rate_hz"] == 3
        assert saved.get("experiment", "") == name
        assert ("experiment" in saved) is bool(name)
    plain = load_config("rakuda2", options=["policy"], experiment=run)
    saved = snapshot(plain)
    assert plain.experiment is not None and saved is not None
    assert "set" not in plain.experiment and "set" not in saved


def test_the_record_gives_the_same_values_again(tmp_path, monkeypatch):
    """The order of the changes counts, also for one given twice."""
    _project(tmp_path, monkeypatch)
    run = _changed(f"{CHECKPOINT}=a", f'{POLICY}.kwargs={{"checkpoint": "b"}}')
    assert run.nodes[POLICY]["kwargs"] == {"checkpoint": "b"}
    run = _changed(f"{CHECKPOINT}=c", run=run)
    assert run.nodes[POLICY]["kwargs"] == {"checkpoint": "c"}
    assert load_experiment(run.settings()) == run
    assert load_experiment({**asdict(run), "options": ["policy"]}).set == run.set
    nested = f"{POLICY}.kwargs.x"  # a list given after a value that was below it
    for later in (f"{nested}=[1]", f'{nested}={{"a": [1]}}'):
        run = _changed(f"{nested}.a.b=2", later)
        assert load_experiment(run.settings()) == run
    with pytest.raises(ConfigError, match="x is a list; give the whole list"):
        nodes = {
            POLICY: {"kwargs": {"x": [1]}}
        }  # not a record: said for the first time
        load_experiment({"nodes": nodes, "set": {f"{nested}.a": 2}})
    with pytest.raises(ConfigError, match="experiment.set: expected a mapping"):
        load_experiment({"set": [f"{RATE}=3"]})


def test_an_extending_file_takes_it_too(tmp_path, monkeypatch):
    file = _project(tmp_path, monkeypatch).with_name("child.yaml")
    file.write_text(yaml.safe_dump({"extends": "drawer.yaml", "episodes": 9}))
    started = _plans(monkeypatch)
    cli.main(["infer", "--plain", "--experiment", "child", *_set(f"{RATE}=3")])
    ((cfg, plan),) = started
    assert cfg.controllers["policy"].rate_hz == 3 and plan.episodes == 9
    assert cfg.experiment is not None
    assert (cfg.experiment["extends"], cfg.experiment["set"]) == (
        ["drawer.yaml"],
        {RATE: 3},
    )


def test_validate_checks_the_values(tmp_path, monkeypatch, capsys):
    _project(tmp_path, monkeypatch)
    cli.main(["validate", "--experiment", "drawer", *_set(f"{RATE}=3")])
    assert capsys.readouterr().out.startswith("Valid: ")
    with pytest.raises(SystemExit, match="rate_hx"):
        cli.main(["validate", "--experiment", "drawer", *_set(f"{POLICY}.rate_hx=3")])


@pytest.mark.parametrize(
    "command",
    [
        ["commission", "follower"],
        ["check-hold", "follower"],
        ["label", "0"],
        ["session"],
    ],
)
def test_the_commands_that_write_or_only_read_do_not_take_it(command, capsys):
    with pytest.raises(SystemExit) as refused:
        cli.main([*command, *_set(f"{RATE}=3")])
    assert refused.value.code == 2
    capsys.readouterr()


# -- the launcher --------------------------------------------------------------------


def _config(tmp_path: Path) -> Path:
    return tmp_path / ".roboloom" / "rakuda2" / "config.yaml"


@pytest.mark.parametrize("command", [[], ["launch"], ["run"], ["launch", "rakuda2"]])
def test_set_alone_opens_the_launcher_as_it_was_left(tmp_path, monkeypatch, command):
    """It says nothing about the options: they are as last time."""
    _project(tmp_path, monkeypatch)
    last = LaunchPlan(mode="run", options=("digit",), sensors=["camera"], mock=True)
    save_last(_config(tmp_path), last)
    choose, started = _launcher(monkeypatch, "ok")
    monkeypatch.setattr(launcher, "choose_robot", lambda *_: "rakuda2")
    cli.main([*command, *_set("controllers.controller.max_speed=100")])
    assert choose.call_count == 1
    shown = choose.call_args.args[1]
    assert (shown.mode, shown.options) == ("run", ("digit",))
    if command != ["run"]:
        assert shown == last
    # what the launcher checks and starts has the value
    given = choose.call_args.kwargs["experiment"]
    assert given.set == {"controllers.controller.max_speed": 100}
    cfg = started[-1][0]
    assert cfg.controllers["controller"].cfg["max_speed"] == 100


@pytest.mark.parametrize(
    ("change", "observed", "codec"),
    [
        (f"{POLICY}.observe=[]", [], "h264"),
        ("recorder.video_codec=av1", ["camera"], "av1"),
        (f"{RATE}=3", ["camera"], "h264"),
    ],
)
def test_a_value_wins_over_the_last_choice_of_it(
    tmp_path, monkeypatch, change, observed, codec
):
    """The launcher's own choice of it is laid over the files, so it would win."""
    _project(tmp_path, monkeypatch)
    last = LaunchPlan(options=("policy",), observe=["camera"], video_codec="h264")
    save_last(_config(tmp_path), last)
    _, started = _launcher(monkeypatch, "ok")
    cli.main(["launch", "rakuda2", *_set(change)])
    cfg = started[-1][0]
    assert cfg.controllers["policy"].observes() == observed
    assert cfg.recorder["video_codec"] == codec


def test_set_with_an_experiment_reaches_the_launcher(tmp_path, monkeypatch):
    _project(tmp_path, monkeypatch)
    choose, started = _launcher(monkeypatch, "ok")
    cli.main(["--experiment", "drawer", *_set(f"{RATE}=3")])
    assert choose.call_args.args[1].mode == "infer"
    ((cfg, plan),) = [entry for entry in started if entry[1] is not None]
    assert cfg.controllers["policy"].rate_hz == 3 and plan.task == "creep"
    cli.main(["infer", "--experiment", "drawer", *_set(f"{RATE}=3")])
    assert choose.call_count == 1  # an experiment says the options: started directly


def test_a_choice_made_with_set_alone_is_remembered(tmp_path, monkeypatch):
    _project(tmp_path, monkeypatch)
    config = _config(tmp_path)
    chosen = LaunchPlan(mode="run", options=("digit",))
    monkeypatch.setattr(launcher.LauncherApp, "run", lambda self: chosen)
    run = _changed("controllers.controller.max_speed=100")
    assert launcher.choose(config, LaunchPlan(), experiment=run) == chosen
    assert load_last(config, declared_options(config)) == chosen


@pytest.mark.asyncio
async def test_the_launcher_shows_what_was_set(tmp_path, monkeypatch):
    from textual.widgets import Button, Static

    _project(tmp_path, monkeypatch)
    app = launcher.LauncherApp(
        _config(tmp_path),
        LaunchPlan("infer", ("policy",), seconds=1, task="x"),
        experiment=_changed(f"{RATE}=3", f"{POLICY}.observe=[camera]"),
    )
    async with app.run_test(size=(120, 50)) as pilot:
        lines = str(app.query_one("#summary", Static).render()).splitlines()
        assert f"set: {RATE} = 3" in lines
        assert f'set: {POLICY}.observe = ["camera"]' in lines
        assert not any(line.startswith("experiment:") for line in lines)
        app.query_one("#mode-run").value = True
        await pilot.pause()  # without the policy the value has no node
        text = str(app.query_one("#summary", Static).render())
        assert "cannot launch" in text and "controllers.policy is not a node" in text
        assert app.query_one("#launch", Button).disabled


@pytest.mark.asyncio
async def test_a_value_of_a_sensor_keeps_what_the_policy_observes(
    tmp_path, monkeypatch
):
    from textual.widgets import Checkbox

    _project(tmp_path, monkeypatch)
    app = launcher.LauncherApp(
        _config(tmp_path),
        LaunchPlan("run", ()),
        experiment=_changed("sensors.camera.fps=15"),
    )
    async with app.run_test(size=(120, 50)) as pilot:
        app.query_one("#opt-policy", Checkbox).value = True
        await pilot.pause()
        assert app.observation_selection == ["camera"]  # as policy.yaml says


@pytest.mark.asyncio
async def test_a_value_for_an_option_that_is_off_keeps_the_sensors(
    tmp_path, monkeypatch
):
    from textual.widgets import Checkbox

    _project(tmp_path, monkeypatch)
    app = launcher.LauncherApp(
        _config(tmp_path),
        LaunchPlan("run", ()),
        experiment=_changed(f"{RATE}=3"),  # no such node before the option is on
    )
    assert app.sensor_selection == ["camera"]
    async with app.run_test(size=(120, 50)) as pilot:
        app.query_one("#opt-policy", Checkbox).value = True
        await pilot.pause()
        assert app.sensor_selection == ["camera"]
        assert app.observation_selection == ["camera"]


@pytest.mark.e2e
def test_a_run_with_set_values_keeps_them_in_the_dataset(tmp_path, monkeypatch):
    _project(tmp_path, monkeypatch, episodes=1)
    words = _set(f"{RATE}=10", f"{POLICY}.kwargs.step=2.0", "recorder.min_free_gb=0")
    cli.main(["infer", "--plain", "--mock", "--experiment", "drawer", *words])
    meta = tmp_path / "data" / "drawer" / "meta"
    (saved,) = (meta / "roboloom_config").glob("*.json")
    kept = json.loads(saved.read_text())
    assert kept["set"] == {
        RATE: 10,
        f"{POLICY}.kwargs.step": 2.0,
        "recorder.min_free_gb": 0,
    }
    assert kept["controllers"]["policy"]["rate_hz"] == 10
    (line,) = (meta / "roboloom_episodes.jsonl").read_text().splitlines()
    ran = json.loads(line)["controllers"]["policy"]["policy"]
    assert ran["kwargs"] == {"step": 2.0}  # what the policy node loaded
