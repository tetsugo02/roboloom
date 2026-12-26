"""Experiment files built on another (`extends:`), and what an experiment may change
besides its nodes: the dataset's rate and the recorder's settings."""

from __future__ import annotations

import json
import sys
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml
from test_experiments import EXPERIMENT, _launcher, _project

from roboloom import cli
from roboloom.config import load_config, load_experiment, read_config, read_experiment
from roboloom.errors import ConfigError
from roboloom.policy import remote
from roboloom.recording.manifest import snapshot
from roboloom.recording.recorder import EpisodeRecorder
from roboloom.recording.schema import features
from roboloom.runtime.node import config_from_env
from roboloom.runtime.session import Session, config_env
from roboloom.ui.launcher import LauncherApp, LaunchPlan, save_last
from roboloom.ui.models import LogEvent

POLICY = "controllers.policy"


@pytest.fixture
def write(tmp_path, monkeypatch):
    """A mock project with `drawer.yaml`; writes other experiments next to it."""
    directory = _project(tmp_path, monkeypatch).parent

    def write(name: str = "child", **keys) -> Path:
        file = directory / f"{name}.yaml"
        file.write_text(yaml.safe_dump(keys))
        return file

    return write


def _load(name: str = "child", **given):
    run = load_experiment(name)
    return load_config("rakuda2", options=run.options, experiment=run, **given)


# -- extends -------------------------------------------------------------------------


def test_a_child_says_only_what_differs(write, tmp_path):
    """The issue: the same evaluation with another checkpoint."""
    file = write(
        extends="drawer.yaml", nodes={POLICY: {"kwargs": {"checkpoint": "b.ckpt"}}}
    )
    run, base = load_experiment("child"), load_experiment("drawer")
    assert run == load_experiment(file) and run.name == "child"
    assert run.extends == ("drawer.yaml",) and base.extends == ()
    assert run.nodes[POLICY] == {
        "factory": "policies:creep",
        "kwargs": {"step": 5.0, "checkpoint": "b.ckpt"},
        "rate_hz": 5,
    }
    for key in ("robot", "options", "dataset", "task", "seconds", "episodes"):
        assert getattr(run, key) == getattr(base, key)
    cfg = _load()
    assert cfg.repo_id == "local/drawer"  # the base's dataset
    assert cfg.controllers["policy"].cfg["kwargs"] == run.nodes[POLICY]["kwargs"]
    saved = snapshot(cfg)
    assert saved is not None
    assert (saved["experiment"], saved["experiment_extends"]) == (
        "child",
        ["drawer.yaml"],
    )
    # the nodes get the merged values, and a loaded experiment loads again
    child = config_from_env(cfg.path, config_env(cfg))
    again = load_config("rakuda2", options=cfg.options, experiment=cfg.experiment)
    for other in (child, again):
        assert other.experiment == cfg.experiment
        assert other.controllers["policy"].cfg == cfg.controllers["policy"].cfg


@pytest.mark.parametrize("name", ["drawer", "child"])
def test_a_loaded_experiment_with_another_dataset(write, tmp_path, name):
    """A script may change some keys of a loaded one: `{**asdict(run), ...}`."""
    write(extends="drawer.yaml", episodes=9)
    run = load_experiment(name)
    other = {"root": str(tmp_path / "other"), "repo_id": "local/other"}
    given = {**asdict(run), "options": ["policy"], "dataset": other}
    assert load_experiment(given) == replace(run, dataset=other, dataset_from="")


def test_a_chain_lists_its_files_nearest_first(write, tmp_path):
    write("middle", extends="drawer.yaml", task="fold", nodes={POLICY: {"rate_hz": 3}})
    write(extends="middle.yaml", episodes=9)
    run = load_experiment("child")
    assert run.extends == ("middle.yaml", "drawer.yaml")
    assert (run.task, run.seconds, run.episodes) == ("fold", 1.5, 9)
    assert run.nodes[POLICY]["rate_hz"] == 3
    # one of its files is read by its own name, whatever extends it
    assert load_experiment("middle").extends == ("drawer.yaml",)


def test_files_without_the_new_keys_give_what_they_gave(write):
    cfg = _load("drawer")
    assert cfg.experiment is not None
    assert cfg.experiment == {
        "name": "drawer",
        "nodes": EXPERIMENT["nodes"],
        "dataset": {"root": cfg.output, "repo_id": "local/drawer"},
    }
    assert list(cfg.experiment) == ["name", "nodes", "dataset"]
    saved = snapshot(cfg)
    assert saved is not None
    assert list(saved)[:4] == ["config", "options", "experiment", "settings"]


@pytest.mark.parametrize(
    ("keys", "problem"),
    [
        ({"extends": "child.yaml"}, "goes in a circle \\(child.yaml -> child.yaml\\)"),
        ({"extends": "loop.yaml"}, "circle \\(child.yaml -> loop.yaml -> child.yaml"),
        ({"extends": "../drawer.yaml"}, "an experiment file in the same directory"),
        ({"extends": "drawer"}, "names drawer, which is not there"),
        ({"extends": ["drawer.yaml"]}, "names an experiment file"),
        ({"extends": ""}, "names an experiment file"),
        ({"without": ["task"]}, "`without` needs `extends`"),
        ({"extends": "drawer.yaml", "without": "task"}, "`without` is a list of keys"),
        ({"extends": "drawer.yaml", "without": ["home"]}, "'home', which is not there"),
        ({"extend": "drawer.yaml"}, "unknown keys extend \\(did you mean extends"),
    ],
)
def test_a_bad_extends_is_named(write, keys, problem):
    write("loop", extends="child.yaml")
    file = write(**keys)
    with pytest.raises(ConfigError, match=problem) as refused:
        load_experiment("child")
    assert file.name in str(refused.value)


def test_only_a_file_extends_another(write):
    with pytest.raises(ConfigError, match="experiment.extends: only an experiment fil"):
        load_experiment({**EXPERIMENT, "extends": "drawer.yaml"})
    with pytest.raises(ConfigError, match="experiment.extends: only an experiment fil"):
        load_experiment({**EXPERIMENT, "extends": ["drawer.yaml"]})  # not merged either
    with pytest.raises(ConfigError, match="experiment: unknown keys without"):
        load_experiment({**EXPERIMENT, "without": ["task"]})


@pytest.mark.parametrize(
    ("base", "problem"),
    [
        ({"secnds": 3}, "unknown keys secnds \\(did you mean seconds"),
        ({"dataset": {"rooot": "x"}}, "dataset: unknown keys rooot"),
        ({"nodes": {"policy": {}}}, "nodes.policy: expected <role>.<node>"),
        ({"nodes": {POLICY: 3}}, "expected a node file of the robot"),
        ({"nodes": {"followers.follower": {"limits": []}}}, "does not change a follow"),
        ({"nodes": {"recorder": {"max_age_ms": {"camera": 900}}}}, "max_age_ms"),
        ({"nodes": [1]}, "nodes: expected mapping"),
        ({"dataset": 3}, "dataset: expected a mapping"),
    ],
)
def test_a_wrong_key_is_named_under_its_own_file(write, base, problem):
    write("base", **base)
    write(extends="base.yaml", task="x")
    with pytest.raises(ConfigError, match=problem) as no:
        load_experiment("child")
    assert "/base.yaml" in str(no.value) and "child.yaml" not in str(no.value)


def test_a_base_may_be_partial(write):
    write("base", dataset={"fps": 10}, nodes={POLICY: {"kwargs": {"step": 1.0}}})
    with pytest.raises(ConfigError, match="base.yaml.dataset.fps: .*root, repo_id"):
        load_experiment("base")
    write(extends="base.yaml", dataset={"root": "data/x", "repo_id": "local/x"})
    assert load_experiment("child").dataset["fps"] == 10
    write("base", seconds=0)  # a wrong value: both files are named
    with pytest.raises(ConfigError, match="child.yaml \\(extends base.yaml\\).seconds"):
        load_experiment("child")


def test_how_the_values_are_laid_over(write):
    write(
        "base",
        **{
            **EXPERIMENT,
            "home": True,
            "nodes": {
                POLICY: {
                    "hooks": [{"factory": "a:b"}],
                    "observe": ["camera"],
                    "kwargs": {"overrides": ["a=1", "b=2"], "model": {"n": 1, "m": 2}},
                },
                "inputs.leader": "nodes/leader.yaml",
                "sensors.camera": {"fps": 30},
            },
        },
    )
    write(
        extends="base.yaml",
        options=["digit"],
        task=None,
        home=False,
        dataset={"repo_id": "local/other"},
        nodes={
            POLICY: {
                "hooks": [],
                "observe": [],
                "kwargs": {"overrides": ["c=3"], "model": {"n": 5}},
            },
            "inputs.leader": "nodes/leader_gravity.yaml",
            "sensors.camera": "nodes/other_camera.yaml",
        },
    )
    run = load_experiment("child")
    assert (run.options, run.task, run.home) == (("digit",), None, False)
    assert run.dataset == {
        "root": load_experiment("base").dataset["root"],
        "repo_id": "local/other",
    }
    assert run.nodes == {
        POLICY: {
            "hooks": [],  # a plain list is replaced
            "observe": [],
            "kwargs": {"overrides": ["c=3"], "model": {"n": 5, "m": 2}},
        },
        "inputs.leader": "nodes/leader_gravity.yaml",
        "sensors.camera": "nodes/other_camera.yaml",
    }


def test_a_length_replaces_the_bases_in_either_unit(write):
    write("timed", seconds=20)
    write("counted", steps=50)
    for name, keys, expected in (
        ("a", {"extends": "timed.yaml", "steps": 7}, (None, 7)),
        ("b", {"extends": "counted.yaml", "seconds": 4}, (4, None)),
        ("c", {"extends": "counted.yaml", "seconds": None}, (None, 50)),
        ("d", {"extends": "counted.yaml", "seconds": 4, "steps": None}, (4, None)),
    ):
        write(name, **keys)
        run = load_experiment(name)
        assert (run.seconds, run.steps) == expected, name
    write("e", extends="timed.yaml", seconds=3, steps=4)
    with pytest.raises(ConfigError, match="write seconds or steps"):
        load_experiment("e")


def test_an_empty_section_keeps_the_bases(write):
    """`nodes:` with every line below it commented out must not drop the policy."""
    write(extends="drawer.yaml", nodes=None, dataset=None)
    run, base = load_experiment("child"), load_experiment("drawer")
    assert (run.nodes, run.dataset) == (base.nodes, base.dataset)


def test_settings_over_a_node_file_are_refused(write):
    write("base", nodes={"inputs.leader": "nodes/leader_gravity.yaml"})
    leader = {"inputs.leader": {"poll_hz": 50}}
    write(extends="base.yaml", nodes=leader)
    with pytest.raises(
        ConfigError,
        match="child.yaml: nodes.inputs.leader is the file nodes/leader_gravity.yaml; "
        "give a node file that extends it instead",
    ):
        load_experiment("child")
    write(extends="base.yaml", without=["inputs.leader"], nodes=leader)
    assert load_experiment("child").nodes == leader


def test_without_drops_what_the_base_says(write):
    write("base", **{**EXPERIMENT, "home": True})
    nodes = {
        POLICY: {**EXPERIMENT["nodes"][POLICY], "hooks": [{"factory": "a:b"}]},
        "recorder": {"quality": {"max_missing_rate": 0.2}, "queue_s": 1},
        "sensors.camera": {"fps": 30},
    }
    write("base", **{**EXPERIMENT, "home": True, "nodes": nodes})
    write(
        extends="base.yaml",
        without=[
            *("controllers.policy.hooks", "controllers.policy.kwargs.step"),
            *("sensors.camera", "recorder.quality", "dataset.root", "home"),
        ],
        nodes={POLICY: {"kwargs": {"other": 1}}},
    )
    run = load_experiment("child")
    assert run.nodes == {
        POLICY: {"factory": "policies:creep", "kwargs": {"other": 1}, "rate_hz": 5},
        "recorder": {"queue_s": 1},
    }
    assert run.dataset == {"repo_id": "local/drawer"} and run.home is None
    write(extends="base.yaml", without=["dataset", "nodes"])
    run = load_experiment("child")
    assert (run.nodes, run.dataset, run.task) == ({}, {}, "creep")


# -- the dataset's rate --------------------------------------------------------------


def test_an_experiment_records_at_its_own_rate(write):
    dataset = {"root": "data/slow", "repo_id": "local/slow", "fps": 10.0}
    write(**{**EXPERIMENT, "dataset": dataset})
    run, cfg = load_experiment("child"), _load()
    assert run.dataset["fps"] == 10 and type(run.dataset["fps"]) is int
    child = config_from_env(cfg.path, config_env(cfg))
    again = load_config("rakuda2", options=cfg.options, experiment=cfg.experiment)
    for loaded in (cfg, child, again):
        assert loaded.dataset_fps == 10 and type(loaded.dataset_fps) is int
    saved = snapshot(cfg)
    assert saved is not None and saved["settings"]["dataset_fps"] == 10


@pytest.mark.parametrize(
    ("dataset", "problem"),
    [
        ({"fps": 12.5}, "dataset.fps: expected a whole number .*, not 12.5"),
        ({"fps": "10"}, "dataset.fps: expected positive finite number"),
        ({"fps": None}, "dataset.fps: expected positive finite number"),
        ({"fps": 10, "root": None}, "dataset.root: expected text"),
    ],
)
def test_a_wrong_rate_is_refused(write, dataset, problem):
    given = {**EXPERIMENT["dataset"], **dataset}
    with pytest.raises(ConfigError, match=problem):
        load_experiment({**EXPERIMENT, "dataset": given})


def test_a_rate_needs_a_dataset_of_its_own(write):
    for dataset in ({"fps": 10}, {"fps": 10, "repo_id": "a/b"}):
        with pytest.raises(ConfigError, match="dataset.fps: .*root"):
            load_experiment({**EXPERIMENT, "dataset": dataset})
    write(extends="drawer.yaml", dataset={"fps": 500})
    with pytest.raises(ConfigError, match="control_hz must be >= dataset_fps"):
        _load()


def test_another_rate_does_not_go_into_an_existing_dataset(write):
    recorded = _load("drawer")
    meta = Path(recorded.output) / "meta"
    meta.mkdir(parents=True)
    info = {"fps": 15, "robot_type": "rakuda2", "features": features(recorded)}
    (meta / "info.json").write_text(json.dumps(info))
    write(extends="drawer.yaml", dataset={"fps": 10})
    cfg = _load()
    with pytest.raises(ValueError, match="schema differs(.|\n)*fps: 15 -> 10"):
        EpisodeRecorder(cfg, **cfg.recorder).open_dataset()


# -- the recorder --------------------------------------------------------------------


def test_an_experiment_changes_the_recorders_settings(write):
    settings = {
        "video_codec": "av1",
        "quality": {"max_missing_rate": 0.2},
        "min_free_gb": 1,
        "grace_ms": 100,
    }
    write(extends="drawer.yaml", nodes={"recorder": settings})
    plain, cfg = _load("drawer"), _load()
    child = config_from_env(cfg.path, config_env(cfg))
    again = load_config("rakuda2", options=cfg.options, experiment=cfg.experiment)
    for loaded in (cfg, child, again):
        assert loaded.recorder == {
            **plain.recorder,
            "video_codec": "av1",
            "min_free_gb": 1,
            "grace_ms": 100,
        }
        assert loaded.quality == {**plain.quality, "max_missing_rate": 0.2}
        assert loaded.max_age_ms == plain.max_age_ms
        assert loaded.controllers["policy"].cfg == plain.controllers["policy"].cfg
    assert _load(video_codec="h264").recorder["video_codec"] == "h264"  # it wins
    saved = snapshot(cfg)
    assert saved is not None and saved["recorder"]["min_free_gb"] == 1
    assert saved["recorder"]["file"] == "nodes/recorder.yaml"


@pytest.mark.parametrize(
    ("settings", "problem"),
    [
        ("nodes/recorder.yaml", "nodes.recorder: expected a mapping"),
        ({"max_age_ms": {"camera": 900}}, "nodes.recorder.max_age_ms: .*policy"),
        ({"qualty": {}}, "nodes.recorder: unknown keys qualty \\(did you mean quality"),
    ],
)
def test_what_an_experiment_may_not_say_of_the_recorder(write, settings, problem):
    with pytest.raises(ConfigError, match=problem):
        load_experiment({**EXPERIMENT, "nodes": {"recorder": settings}})
    with pytest.raises(ConfigError, match="expected <role>.<node>.* or recorder"):
        load_experiment({**EXPERIMENT, "nodes": {"session": {"bell": True}}})


def test_the_limits_are_guarded_where_the_nodes_load_them_too(write, tmp_path):
    config = tmp_path / ".roboloom" / "rakuda2" / "config.yaml"
    for nodes, problem in (
        ({"recorder": {"max_age_ms": {"camera": 900}}}, "max_age_ms"),
        ({"followers.follower": {"limits": []}}, "a follower is not changed"),
    ):
        with pytest.raises(ConfigError, match=problem):
            read_config(config, experiment={"name": "x", "nodes": nodes})


# -- the same result everywhere ------------------------------------------------------


def test_the_policy_server_loads_what_the_launch_would(write):
    server = {"address": "127.0.0.1:19002"}
    file = write(
        extends="drawer.yaml",
        nodes={
            POLICY: {
                "kwargs": {"checkpoint": "b.ckpt"},
                "backend": "server",
                "server": server,
            }
        },
    )
    policy = _load().controllers["policy"].cfg
    assert remote.served_by_experiment(str(file)) == (
        policy["factory"],
        policy["kwargs"],
        server,
    )
    assert policy["kwargs"] == {"step": 5.0, "checkpoint": "b.ckpt"}
    file = write(extends="none.yaml")
    with pytest.raises(ConfigError, match="names none.yaml, which is not there"):
        remote.served_by_experiment(str(file))
    with pytest.raises(ConfigError, match="No such file"):
        remote.served_by_experiment("nowhere.yaml")


def test_read_experiment_needs_no_robot(write, monkeypatch, tmp_path):
    file = write(extends="drawer.yaml", task="x")
    monkeypatch.chdir(tmp_path / "configs")
    raw = read_experiment(file)
    assert raw["task"] == "x" and raw["dataset"] == EXPERIMENT["dataset"]


def test_validate_says_whose_dataset_a_child_records_into(write, tmp_path, capsys):
    def notes(name: str) -> list[str]:
        cli.main(["validate", "--experiment", name])
        lines = capsys.readouterr().out.splitlines()
        assert lines[0].startswith("Valid: ")
        return [line for line in lines if line.startswith("note: dataset")]

    root = tmp_path / "data" / "drawer"
    write(extends="drawer.yaml", seconds=2)
    inherited = f"note: dataset local/drawer ({root}) comes from drawer.yaml"
    assert notes("drawer") == [] and notes("child") == [inherited]
    write("grandchild", extends="child.yaml", dataset={"repo_id": "local/other"})
    note = f"note: dataset local/other ({root}) comes from drawer.yaml"
    assert notes("grandchild") == [note]  # the same directory
    write(extends="drawer.yaml", dataset={"root": "data/own"})
    assert notes("child") == notes("grandchild")[1:] == []
    write(extends="drawer.yaml", without=["dataset"])
    assert notes("child") == []  # the robot's
    # the robot's directory, too: only the name is the base's
    write(extends="drawer.yaml", without=["dataset.root"])
    assert notes("child") == []
    robots = tmp_path / ".roboloom" / "rakuda2" / "datasets" / "rakuda2-eval"
    write("grandchild", extends="child.yaml", seconds=3)
    note = f"note: dataset local/drawer ({robots}) comes from child.yaml"
    assert notes("grandchild") == [note]  # where the child's episodes go


COMMANDS = [["run"], ["record"], ["infer"], ["infer", "--task", ""]]


@pytest.mark.parametrize("words", COMMANDS, ids=" ".join)
def test_a_plain_run_says_whose_dataset_it_records_into(
    write, tmp_path, monkeypatch, capsys, words
):
    from roboloom.ui import record

    session = Mock(save_failures=[])
    session.process.returncode = 0
    said: list[list[str]] = []

    def launch(*_, **__):
        out = capsys.readouterr().out  # before a node starts
        said.append([line for line in out.splitlines() if "comes from" in line])
        return session

    monkeypatch.setattr(Session, "launch", launch)
    monkeypatch.setattr(record, "record", Mock())
    monkeypatch.setattr(cli, "_plain_loop", Mock())
    command, *more = words
    write(extends="drawer.yaml", dataset={"repo_id": "local/other"})
    for name in ("child", "drawer"):
        cli.main([command, "--plain", "--mock", "--experiment", name, *more])
    root = tmp_path / "data" / "drawer"
    note = f"note: dataset local/other ({root}) comes from drawer.yaml"
    # without a task `infer` saves nothing
    assert said == [[] if more else [note], []]


@pytest.mark.parametrize("words", COMMANDS, ids=" ".join)
def test_the_operator_screen_says_whose_dataset_it_records_into(
    write, tmp_path, monkeypatch, words
):
    from roboloom.ui import app

    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    screen = Mock(return_value="quit")
    monkeypatch.setattr(app, "run_backend", screen)
    command, *more = words
    write(extends="drawer.yaml", dataset={"repo_id": "local/other"})
    root = tmp_path / "data" / "drawer"
    note = f"note: dataset local/other ({root}) comes from drawer.yaml"
    for name, expected in (("child", [] if more else [note]), ("drawer", [])):
        cli.main([command, "--mock", "--experiment", name, *more])
        backend = screen.call_args.args[0]
        backend.launch = Mock(side_effect=ConfigError("nothing is launched here"))
        notices: list = []
        backend.start(notices.append)
        backend.shutdown()
        logs = [n.text for n in notices if isinstance(n, LogEvent)]
        assert [text for text in logs if "comes from" in text] == expected


@pytest.mark.asyncio
async def test_the_launcher_says_whose_dataset_a_child_records_into(write, tmp_path):
    from textual.widgets import Static

    write(extends="drawer.yaml", dataset={"repo_id": "local/other"})
    config = tmp_path / ".roboloom" / "rakuda2" / "config.yaml"
    plan = LaunchPlan("infer", ("policy",), task="creep", seconds=1)
    root = tmp_path / "data" / "drawer"
    note = f"note: dataset local/other ({root}) comes from drawer.yaml"
    for name, repo_id, notes in (
        ("child", "local/other", [note]),
        ("drawer", "local/drawer", []),
    ):
        app = LauncherApp(config, plan, experiment=load_experiment(name))
        async with app.run_test(size=(120, 50)):
            lines = str(app.query_one("#summary", Static).render()).splitlines()
        assert f"dataset: {repo_id}" in lines
        assert [line for line in lines if line.startswith("note:")] == notes


def test_an_extending_experiment_runs_like_any_other(write, monkeypatch):
    started: list = []
    monkeypatch.setattr(
        cli, "_start", lambda args, cfg, plan, **kw: started.append((cfg, plan))
    )
    write(extends="drawer.yaml", steps=30, nodes={"recorder": {"min_free_gb": 0}})
    cli.main(["infer", "--plain", "--experiment", "child"])
    ((cfg, plan),) = started
    assert (plan.task, plan.seconds, plan.steps, plan.episodes) == ("creep", 0, 30, 2)
    assert cfg.recorder["min_free_gb"] == 0 and cfg.controllers["policy"].rate_hz == 5


@pytest.mark.parametrize(
    ("given", "words", "codec"),
    [
        ({"video_codec": "av1"}, [], "av1"),
        ({"video_codec": "av1"}, ["--video-codec", "h264"], "h264"),
        ({"min_free_gb": 0}, [], "h264"),  # it says nothing of it: as last time
    ],
)
def test_the_launcher_opens_with_the_files_codec(
    write, tmp_path, monkeypatch, given, words, codec
):
    """Not with the one chosen last time, which would win over the file's."""
    write(extends="drawer.yaml", nodes={"recorder": given})
    config = tmp_path / ".roboloom" / "rakuda2" / "config.yaml"
    save_last(config, LaunchPlan(options=("digit",), video_codec="h264"))
    _, started = _launcher(monkeypatch, "ok")
    cli.main(["launch", "--experiment", "child", *words])
    assert started[-1][0].recorder["video_codec"] == codec


@pytest.mark.e2e
def test_the_dataflow_records_as_the_merged_file_says(write, tmp_path):
    root = tmp_path / "data" / "slow"
    write(
        extends="drawer.yaml",
        dataset={"root": "data/slow", "repo_id": "local/slow", "fps": 10},
        nodes={
            POLICY: {"kwargs": {"step": 2.0}},
            "recorder": {"background_save": False, "video_codec": "av1"},
        },
    )
    with Session.launch(experiment="child", mock=True) as s:
        s.wait_ready(30)
        policy = s.status()["policy"]["fields"]["policy"]
        result = s.record("creep", 1.5)  # saved at once: no background save
    assert result.saved and policy["kwargs"] == {"step": 2.0}
    info = json.loads((root / "meta" / "info.json").read_text())
    assert info["fps"] == 10 and 12 <= info["total_frames"] <= 18
    camera = info["features"]["observation.images.camera"]
    assert camera["info"]["video.codec"] == "av1"
    (saved,) = (root / "meta" / "roboloom_config").glob("*.json")
    kept = json.loads(saved.read_text())
    assert (kept["experiment"], kept["experiment_extends"]) == (
        "child",
        ["drawer.yaml"],
    )
    assert kept["recorder"]["background_save"] is False
