"""`roboloom results`: the runs of an evaluation counted by task, policy and field, from
the records in the dataset's metadata."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest
from test_experiments import _project

from roboloom.cli import _with_config, main
from roboloom.config import load_config, load_experiment
from roboloom.recording import episodes, results
from roboloom.recording.check import check_dataset

FACTORY = "my_lab.policies:load"
SAME = {"device": "cuda", "options": {"horizon": 8}}


def _policy(checkpoint: str, **extra) -> dict:
    """What a policy node reported when the episode was saved."""
    policy = {
        "backend": "local",
        "factory": FACTORY,
        "kwargs": {"checkpoint": checkpoint, **SAME},
        "source": {"factory": "config", "kwargs": "config"},
        "files": [],
        **extra,
    }
    return {"policy": {"state": "ready", "queued": 0, "policy": policy}}


A, B, C = _policy("a.ckpt"), _policy("b.ckpt"), _policy("c.ckpt")
# the same policy: given on the command line, and its file was copied in between
B_AGAIN = _policy("b.ckpt", source={"kwargs": "override"}, files=[{"mtime": "later"}])


def _dataset(root: Path, count: int) -> Path:
    (root / "meta").mkdir(parents=True)
    info = {"total_episodes": count, "total_frames": 0, "fps": 30, "features": {}}
    (root / "meta" / "info.json").write_text(json.dumps(info))
    return root


@pytest.fixture
def evaluated(tmp_path) -> Path:
    root = _dataset(tmp_path / "data", 8)

    def saved(index, task, label=None, controllers=None, note=None, **fields):
        episodes.saved(
            root, index, task, 100 + index, {}, label, note, controllers, fields
        )

    saved(0, "pick", "success", A, object="cup", distance_cm=3)
    saved(1, "pick", "failure", A, object="cup", distance_cm="3")
    saved(2, "place", "failure", B, "late,\nthen slipped", object="mug")
    saved(3, "place", "success", B)
    saved(4, "place", None, B_AGAIN)
    # saved by a version that did not record the policy
    saved(5, "place", "success", {"policy": {"state": "ready", "queued": 0}})
    saved(6, "pick", None, {"controller": {"state": "following"}})  # teleoperated
    # episode 7 has no record; 8 is of a save that was undone
    saved(8, "pick", "success", A)
    episodes.label(root, 1, "success", "seen again")
    with open(root / episodes.EPISODES, "a") as out:
        out.write('{"episode": 0, "label": "fail')
    episodes.aborted(
        root,
        "estop",
        "place",
        41,
        node="follower",
        reason="follower is ESTOP",
        controllers=B,
        fields={"object": "cup"},
    )
    episodes.aborted(root, "policy", "stack", 7, reason="boom", controllers=C)
    return root


def _counts(rows, by=None) -> dict:
    return {
        (g.value, *(g.policy_kwargs or {}).values())[: 2 if by == "policy" else 1]: (
            g.success,
            g.failure,
            g.unlabelled,
            g.aborted,
        )
        for g in results.tally(rows, by)
    }


# -- the rows ---------------------------------------------------------------------------


def test_the_table_has_every_episode_then_the_aborted_runs(evaluated):
    rows = results.table(evaluated)
    assert [r["episode"] for r in rows] == [*range(8), None, None]
    assert [r["result"] for r in rows] == [
        *("success", "success", "failure", "success", "unlabelled"),
        *("success", "unlabelled", "unlabelled", "aborted", "aborted"),
    ]
    first, again, late, old = rows[0], rows[1], rows[2], rows[5]
    assert first["task"] == "pick" and first["frames"] == 100 and first["saved"]
    assert first["policy"] == FACTORY
    assert first["policy_kwargs"] == {"checkpoint": "a.ckpt", **SAME}
    assert first["fields"] == {"object": "cup", "distance_cm": 3}
    assert again["note"] == "seen again" and again["fields"]["distance_cm"] == "3"
    assert late["note"] == "late,\nthen slipped" and late["ended"] == ""
    assert (old["policy"], old["policy_kwargs"]) == ("unknown", None)
    assert rows[6]["policy"] == ""  # no policy drove it
    assert (rows[7]["policy"], rows[7]["task"]) == ("unknown", "")
    estop = rows[8]
    assert (estop["ended"], estop["task"], estop["frames"]) == ("estop", "place", 41)
    assert estop["note"] == "follower is ESTOP" and estop["saved"]
    assert estop["fields"] == {"object": "cup"}


def test_the_groups_count_successes_and_aborted_runs(evaluated):
    rows = results.table(evaluated)
    assert _counts(rows) == {("",): (4, 1, 3, 2)}
    assert _counts(rows, "task") == {
        ("pick",): (2, 0, 1, 0),
        ("place",): (2, 1, 1, 1),
        ("",): (0, 0, 1, 0),
        ("stack",): (0, 0, 0, 1),
    }
    assert _counts(rows, "policy") == {
        (FACTORY, "a.ckpt"): (2, 0, 0, 0),
        (FACTORY, "b.ckpt"): (1, 1, 1, 1),  # with the source and files that differ
        ("unknown",): (1, 0, 1, 0),
        ("",): (0, 0, 1, 0),
        (FACTORY, "c.ckpt"): (0, 0, 0, 1),
    }
    # 3 given from Python and "3" typed are the same condition
    assert _counts(rows, "distance_cm")[("3",)] == (2, 0, 0, 0)
    assert _counts(rows, "object") == {
        ("cup",): (2, 0, 0, 1),
        ("mug",): (0, 1, 0, 0),
        ("",): (2, 0, 3, 1),
    }
    with pytest.raises(ValueError, match="no run has the field 'colour'; .* object"):
        results.tally(rows, "colour")


def test_both_rates_are_shown_with_their_counts():
    group = results.Tally("place", success=7, failure=3)
    assert group.rate == 0.7 and group.rate_with_aborted == 0.7
    assert group.describe() == "success 7/10 (70%)"
    group = results.Tally("place", success=7, failure=3, unlabelled=1, aborted=2)
    assert group.rate == 0.7 and group.rate_with_aborted == 7 / 12
    assert group.describe() == (
        "success 7/10 (70%), 7/12 (58%) counting 2 aborted, 1 unlabelled"
    )
    assert results.Tally("", aborted=2).describe() == (
        "success 0/2 (0%) counting 2 aborted"
    )
    # rounded as the `labels:` line of check-dataset: 0.575 is 57.49... as a percentage
    assert results.Tally("", success=23, failure=17).describe() == "success 23/40 (58%)"
    none = results.Tally("", unlabelled=4)
    assert none.rate is None and none.rate_with_aborted is None
    assert none.describe() == "4 unlabelled"


def test_the_whole_agrees_with_the_line_of_check_dataset(evaluated):
    (whole,) = results.tally(results.table(evaluated))
    assert episodes.summary(evaluated, 8) == (
        f"labels: {whole.success} success, {whole.failure} failure, "
        f"{whole.unlabelled} not labelled ({100 * whole.rate:.0f}% of the labelled)"
    )
    assert "labels: 4 success, 1 failure, 3 not labelled (80% of the labelled)" in (
        check_dataset(evaluated).summary
    )


def test_a_served_policy_is_told_by_its_address_and_description(tmp_path):
    root = _dataset(tmp_path / "data", 3)
    for k, step in enumerate((100, 200, 100)):
        server = {"address": "127.0.0.1:18765", "timeout_s": 5 + k}
        policy = {"backend": "server", "server": server, "describe": {"step": step}}
        status = {"policy": {"queued": 0, "policy": policy}}
        episodes.saved(root, k, "pick", 9, {}, "success", None, status)
    rows = results.table(root)
    assert rows[0]["policy"] == "server 127.0.0.1:18765"
    groups = results.tally(rows, "policy")
    assert [(g.policy_kwargs, g.success) for g in groups] == [
        ({"step": 100}, 2),
        ({"step": 200}, 1),
    ]


# -- the file ---------------------------------------------------------------------------


def test_the_csv_holds_every_row_and_field(evaluated, tmp_path):
    rows = results.table(evaluated)
    path = tmp_path / "results.csv"
    results.write_csv(rows, path)
    with open(path, newline="", encoding="utf-8") as text:
        read = list(csv.DictReader(text))
    assert list(read[0]) == [
        *("episode", "result", "ended", "saved", "task", "frames"),
        *("policy", "policy_kwargs", "note", "fields.object", "fields.distance_cm"),
    ]
    assert len(read) == len(rows)
    for line, row in zip(read, rows, strict=True):
        assert line["episode"] == (
            "" if row["episode"] is None else str(row["episode"])
        )
        assert line["frames"] == ("" if row["frames"] is None else str(row["frames"]))
        for key in ("result", "ended", "saved", "task", "policy", "note"):
            assert line[key] == row[key]
        kwargs = line["policy_kwargs"]
        assert (json.loads(kwargs) if kwargs else None) == row["policy_kwargs"]
        assert line["fields.object"] == row["fields"].get("object", "")
    assert [line["fields.distance_cm"] for line in read[:3]] == ["3", "3", ""]


# -- the command ------------------------------------------------------------------------


def test_the_command_prints_the_episodes_and_the_groups(evaluated, capsys, tmp_path):
    main(["results", str(evaluated), "--csv", str(tmp_path / "out.csv")])
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[0] == f"dataset: {evaluated}"
    late = next(line for line in lines if "late, then slipped" in line)
    assert late.split()[:5] == ["2", "failure", "102", "B", "place"]
    assert "object=mug" in late
    estop = next(line for line in lines if "follower is ESTOP" in line)
    assert estop.split()[:5] == ["-", "aborted", "41", "B", "place"]
    assert "estop" in estop
    # only what tells the policies apart
    assert f"  A  {FACTORY}  checkpoint=a.ckpt" in lines
    assert f"  C  {FACTORY}  checkpoint=c.ckpt" in lines and "cuda" not in out
    total = "success 4/5 (80%), 4/7 (57%) counting 2 aborted, 3 unlabelled"
    assert f"all runs: {total}" in lines
    for title in ("by task:", "by policy:", "by object:", "by distance_cm:"):
        assert title in lines
    group = lines[lines.index("by policy:") + 2].split(maxsplit=1)
    counted = "success 1/2 (50%), 1/3 (33%) counting 1 aborted, 1 unlabelled"
    assert group == ["B", counted]
    assert lines[-1] == f"wrote {tmp_path / 'out.csv'}"
    assert (tmp_path / "out.csv").read_text().startswith("episode,result,ended,")


def test_the_command_groups_by_what_was_asked(evaluated, capsys):
    main(["results", str(evaluated), "--by", "object", "task", "--by", "policy"])
    lines = capsys.readouterr().out.splitlines()
    shown = [line for line in lines if line.startswith("by ")]
    assert shown == ["by object:", "by task:", "by policy:"]
    with pytest.raises(SystemExit, match="error: no run has the field 'colour'"):
        main(["results", str(evaluated), "--by", "colour"])
    with pytest.raises(SystemExit, match="error: .*not a LeRobot dataset"):
        main(["results", "examples/mock/config.yaml"])
    with pytest.raises(SystemExit, match="error: .*missing"):
        main(["results", str(evaluated), "--csv", str(evaluated / "missing" / "x.csv")])


def test_a_field_may_be_called_task(tmp_path, capsys):
    root = _dataset(tmp_path / "data", 2)
    for k, task in enumerate(("easy", "hard")):
        fields = {"task": task, "fields.x": k}
        episodes.saved(root, k, "pick", 9, {}, "success", fields=fields)
    rows = results.table(root)
    assert [g.value for g in results.tally(rows, "task")] == ["pick"]
    assert [g.value for g in results.tally(rows, "fields.task")] == ["easy", "hard"]
    main(["results", str(root)])
    out = capsys.readouterr().out
    assert "by task:" in out and "by fields.task:" in out
    assert "by fields.fields.x:\n  0  success 1/1 (100%)\n  1  success" in out


def test_one_policy_is_shown_with_all_its_arguments(tmp_path, capsys):
    root = _dataset(tmp_path / "data", 1)
    episodes.saved(root, 0, "pick", 9, {}, "success", None, A)
    main(["results", str(root)])
    out = capsys.readouterr().out
    assert f"  A  {FACTORY}  checkpoint=a.ckpt, device=cuda, options.horizon=8\n" in out


def test_an_argument_only_one_policy_has_is_named_for_both(tmp_path, capsys):
    root = _dataset(tmp_path / "data", 2)
    more = _policy("a.ckpt")
    more["policy"]["policy"]["kwargs"]["margin"] = 30
    for k, status in enumerate((A, more)):
        episodes.saved(root, k, "pick", 9, {}, "success", None, status)
    main(["results", str(root)])
    out = capsys.readouterr().out
    assert f"  A  {FACTORY}  margin not given\n" in out
    assert f"  B  {FACTORY}  margin=30\n" in out


def test_demonstrations_and_an_empty_dataset(tmp_path, capsys):
    root = _dataset(tmp_path / "data", 0)
    main(["results", str(root)])
    assert capsys.readouterr().out == f"dataset: {root}\nno episodes\n"
    root = _dataset(tmp_path / "teleop", 1)
    status = {"controller": {"state": "following", "tolerance": 100}}
    episodes.saved(root, 0, "pick", 9, {}, None, None, status)
    main(["results", str(root)])
    out = capsys.readouterr().out
    assert "all runs: 1 unlabelled" in out and "policy" not in out  # none to tell of


def test_a_name_past_z_and_wide_text_stay_in_line(tmp_path, capsys):
    root = _dataset(tmp_path / "data", 28)
    for k in range(28):
        status = _policy(f"{k}.ckpt")
        episodes.saved(
            root, k, "カップ" if k else "cup", 9, {}, "success", None, status
        )
    main(["results", str(root), "--by", "task"])
    out = capsys.readouterr().out
    assert f"  Z   {FACTORY}  checkpoint=25.ckpt" in out
    assert f"  AB  {FACTORY}  checkpoint=27.ckpt" in out
    # a Japanese character is two columns wide
    assert "  cup     success 1/1 (100%)\n  カップ  success 27/27 (100%)\n" in out


def test_the_command_finds_an_experiments_dataset(tmp_path, monkeypatch, capsys):
    assert _with_config(["results", "rakuda2", "--by", "task"]) == [
        *("results", "--config", "rakuda2", "--by", "task")
    ]
    file = str(_project(tmp_path, monkeypatch))
    run = load_experiment(file)
    cfg = load_config(run.robot, options=run.options, experiment=run)
    root = _dataset(Path(cfg.output), 1)
    episodes.saved(root, 0, "pick", 9, {}, "success")
    main(["results", "--experiment", file])
    assert "all runs: success 1/1 (100%)" in capsys.readouterr().out
