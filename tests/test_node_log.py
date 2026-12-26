"""The log file each dora node keeps: what it prints and logs, and its tracebacks."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest
from conftest import mock_project

from roboloom.config import load_config
from roboloom.core import node_log
from roboloom.core.protocol import Envelope
from roboloom.runtime import node as runtime
from roboloom.runtime.session import EpisodeFailed, Session, SessionError
from roboloom.ui.render import RENDERERS

S = 1_000_000_000


def _run(code: str, log_dir: Path | None, name: str = "policy"):
    """Run `code` as a node would: the log is installed first, logging after Node()."""
    env = {k: v for k, v in os.environ.items() if k != "ROBOLOOM_LOG_DIR"}
    if log_dir is not None:
        env["ROBOLOOM_LOG_DIR"] = str(log_dir)
    head = f"""
        import logging, sys, threading, time
        from roboloom.core import node_log
        log = node_log.install({name!r})
    """
    return subprocess.run(
        [sys.executable, "-c", textwrap.dedent(head) + textwrap.dedent(code)],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_prints_logging_and_a_crash_reach_the_file_and_the_old_streams(tmp_path):
    done = _run(
        """
        log.capture_logging()
        print("printed", 1)
        print("to stderr", file=sys.stderr)
        logging.getLogger("my.policy").info("weights %s", "abc")
        logging.getLogger("my.policy").warning("slow")
        sys.stdout.writelines(["two ", "pieces\\n"])
        assert not sys.stdout.isatty() and sys.stdout.fileno() == 1
        try:
            {}["missing_key"]
        except KeyError:
            logging.getLogger("my.policy").exception("infer")
        thread = threading.Thread(target=lambda: 1 / 0)
        thread.start()
        thread.join()
        raise ValueError("the node dies here")
        """,
        tmp_path,
    )
    text = (tmp_path / "policy.log").read_text()
    assert " printed 1\n" in text and " to stderr\n" in text
    assert " two pieces\n" in text  # one line, however it was written
    assert " INFO my.policy: weights abc\n" in text
    assert text.count("slow") == 1  # not again through the stderr it is echoed to
    assert " ERROR my.policy: infer\n" in text and "KeyError: 'missing_key'" in text
    assert "ZeroDivisionError" in text  # a thread's uncaught exception
    assert "ValueError: the node dies here" in text  # written before the process ended
    # dora still gets what it got without the file: a crash report needs stderr
    assert done.returncode == 1
    assert done.stdout == "printed 1\ntwo pieces\n"
    for part in ("to stderr", "slow", "infer", "KeyError: 'missing_key'"):
        assert done.stderr.count(part) == 1, (part, done.stderr)
    assert "weights" not in done.stderr
    assert done.stderr.rstrip().endswith("ValueError: the node dies here")


def test_handlers_that_are_already_there_stay_alone(tmp_path):
    done = _run(
        """
        logging.basicConfig(level=logging.DEBUG, format="OWN %(message)s", stream=sys.stdout)
        log.capture_logging()
        logging.debug("detail")
        logging.warning("slow")
        """,
        tmp_path,
    )
    assert done.stdout == "OWN detail\nOWN slow\n" and done.stderr == ""
    text = (tmp_path / "policy.log").read_text()
    assert " DEBUG root: detail\n" in text and " WARNING root: slow\n" in text


@pytest.mark.parametrize(
    "setup",
    [
        "logging.basicConfig(force=True, stream=sys.stdout, format='OWN %(message)s')",
        "logging.getLogger().handlers.clear()",
        "logging.config.dictConfig({'version': 1, 'root': {'level': 'WARNING'}})",
    ],
)
def test_a_policy_that_sets_up_logging_does_not_end_the_copy(tmp_path, setup):
    done = _run(
        f"""
        import logging.config
        from roboloom.runtime import node
        log.capture_logging()
        node._events = lambda _: []
        def load():
            {setup}
            raise KeyError("weights")
        for _ in range(2):  # added again once, not twice
            try:
                node._prepare(None, load)
            except KeyError:
                node.log.exception("loading the policy failed")
        """,
        tmp_path,
    )
    assert done.returncode == 0, done.stderr
    text = (tmp_path / "policy.log").read_text()
    head = " ERROR roboloom.runtime.node: loading the policy failed\nTraceback"
    assert text.count(head) == 2 and "KeyError: 'weights'" in text
    if "OWN" in setup:  # and the policy's own setup stays
        assert done.stdout.count("OWN loading the policy failed\n") == 2


def test_without_a_log_directory_nothing_changes():
    done = _run(
        """
        assert log is None and type(sys.stdout).__module__ == "_io"
        print("printed")
        """,
        None,
    )
    assert (done.returncode, done.stdout, done.stderr) == (0, "printed\n", "")


def test_a_progress_bar_leaves_its_last_state(tmp_path):
    done = _run(
        """
        for k in range(100):
            sys.stderr.write(f"\\rloading {k}%")
        print("asked for more", end="")  # no line end, then the node hangs
        time.sleep(3)
        import os
        os._exit(0)  # as a kill would: no exit handlers
        """,
        tmp_path,
    )
    assert done.returncode == 0
    text = (tmp_path / "policy.log").read_text()
    assert text.count("loading") == 1 and "loading 99%" in text
    assert "asked for more" in text


def test_the_files_of_other_writers_keep_their_names(tmp_path, monkeypatch):
    monkeypatch.setenv("ROBOLOOM_LOG_DIR", str(tmp_path))
    assert node_log.path_for("policy") == tmp_path / "policy.log"
    for name in ("dora", "digit", "rerun-server"):  # valid node names
        assert node_log.path_for(name) == tmp_path / f"{name}-node.log"
    monkeypatch.delenv("ROBOLOOM_LOG_DIR")
    assert node_log.path_for("policy") is None


def test_the_file_has_a_size_limit(tmp_path):
    path = tmp_path / "policy.log"
    log = node_log.NodeLog(path, max_bytes=2000)
    for k in range(200):
        log.feed(f"line {k} {'x' * 30}\n")
        if k % 20 == 0:
            time.sleep(0.01)
    log.close()
    assert path.stat().st_size <= 2000
    assert (tmp_path / "policy.log.1").stat().st_size <= 2000
    assert "line 199 " in path.read_text()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["policy.log", "policy.log.1"]
    # one write is limited too
    log = node_log.NodeLog(tmp_path / "one.log")
    log.feed("y" * 10_000_000 + "\n")
    log.close()
    text = (tmp_path / "one.log").read_text()
    assert len(text) < 100_000 and "more characters" in text


def test_a_blocked_disk_never_blocks_the_node(tmp_path):
    path = tmp_path / "policy.log"
    os.mkfifo(path)  # opening it for writing blocks until somebody reads
    log = node_log.NodeLog(path, max_queued=100)

    def feed():
        for k in range(10_000):
            log.feed(f"line {k}\n")

    began = time.monotonic()
    feeding = threading.Thread(target=feed, daemon=True)  # must not hold up this test
    feeding.start()
    feeding.join(5)
    assert time.monotonic() - began < 1.0
    assert log.dropped >= 9_000
    # the end of the node does not wait for it either
    closing = threading.Thread(target=log.close, args=(0.05,), daemon=True)
    closing.start()
    closing.join(5)
    assert time.monotonic() - began < 2.0
    with open(path) as reader:
        text = reader.read()
    assert "line 0\n" in text and "line 9999" not in text
    # told where the lines are missing: after the ones that found a place
    assert text.splitlines()[-1].startswith(f"... {log.dropped} writes are missing")
    # an unwritable file costs the lines, never an exception
    log = node_log.NodeLog(tmp_path / "missing" / "policy.log")
    log.feed("lost\n")
    log.close()
    assert log.dropped == 1


def test_failures_name_the_log_file(tmp_path):
    from conftest import make_fake_session

    cfg = load_config(mock_project(tmp_path / ".roboloom"), options=["policy"])
    fields = {
        "state": "failed",
        "running": False,
        "episode": 1,
        "ended": "failed",
        "error": "KeyError: 'missing_key'",
        "log": "/logs/policy.log",
    }
    latest = {"policy": {"t_ns": S, "fields": fields}}
    warning = runtime.controller_warning(cfg, latest, S)
    assert warning == (
        "policy: controller failed: KeyError: 'missing_key'; log /logs/policy.log"
    )
    session = make_fake_session(tmp_path, cfg, _episode_id=1)
    session.client.status.return_value = {"nodes": latest}
    with pytest.raises(EpisodeFailed, match="missing_key'; log /logs/policy.log"):
        session._check_running()
    fields |= {"hook_errors": 2, "hook_error": "gate: RuntimeError: broke"}
    _, detail = RENDERERS["controller"](fields)
    assert "hook error: gate: RuntimeError: broke" in detail.plain
    assert detail.plain.count("/logs/policy.log") == 1


@pytest.mark.parametrize("fault", ["load", "reset", "stale"])
def test_the_policy_node_logs_what_its_status_says_in_one_line(
    tmp_path, monkeypatch, caplog, fault
):
    cfg = load_config(mock_project(tmp_path / ".roboloom"), options=["policy"])
    policy = cfg.controllers["policy"]

    class OutOfMemory:
        def reset(self):
            raise RuntimeError("out of memory")  # as torch does: not a refusal of ours

    def load(*args):
        if fault == "load":
            raise KeyError("weights")
        policy.policy, policy.state = OutOfMemory(), "ready"
        if fault == "stale":
            policy.state, policy.error = "stale_observation", "camera is stale"

    def request(command):
        return "session", Envelope("session", "session", "b", 0, 0, 0, command)

    start = {"command": "start", "id": 4, "task": "pick"}
    events = iter(
        [
            *([(None, None), request(start)] if fault == "reset" else [(None, None)]),
            request({"command": "quit"}),
        ]
    )
    statuses = []

    class Node:
        def send_output(self, output, value):
            statuses.append(Envelope.decode(value).payload["fields"])

    def prepare(node, work, on_event=None):
        work()
        return True

    monkeypatch.setattr(policy, "load", load)
    monkeypatch.setattr(runtime, "_prepare", prepare)
    monkeypatch.setattr(runtime, "_event", lambda node: next(events))
    monkeypatch.setenv("ROBOLOOM_LOG_DIR", str(tmp_path))
    runtime._policy(Node(), policy)
    if fault == "stale":  # the reason is complete, and the log has no more
        assert "log" not in statuses[-1] and "Traceback" not in caplog.text
        return
    assert statuses[-1]["log"] == str(tmp_path / "policy.log")
    where = {"load": 'raise KeyError("weights")', "reset": "raise RuntimeError("}
    assert "Traceback" in caplog.text and where[fault] in caplog.text


@pytest.mark.e2e
def test_a_policy_that_raises_or_crashes_leaves_its_traceback(
    tmp_path, tests_pythonpath
):
    import yaml

    project = mock_project(tmp_path / ".roboloom")
    path = project / "nodes" / "policy.yaml"
    node = yaml.safe_load(path.read_text())
    node["hooks"] = [{"factory": "policies:bad_events", "name": "events"}]
    path.write_text(yaml.safe_dump(node))
    logs = tmp_path / "logs"
    written = logs / "policy.log"
    with Session.launch(
        project / "config.yaml",
        options=["policy"],
        sensors=["camera"],
        policy="policies:loud",
        log_dir=logs,
    ) as s:
        s.wait_ready(60)
        with pytest.raises(EpisodeFailed, match="KeyError") as failed:
            s.record("creep", 8.0)
        assert str(failed.value).endswith(f"; log {written}")
        fields = s.status()["policy"]["fields"]
        assert fields["log"] == str(written)
        assert fields["hook_errors"] >= 1
        assert "events: RuntimeError: no handler for" in fields["hook_error"]
        text = written.read_text()
        assert "loud: printed 1" in text and " INFO loud: logged 1" in text
        assert 'policies.py", line' in text and 'raise KeyError("model server' in text
        assert "no handler for episode_started" in text
        assert s.failed_nodes() == []  # its text is not a node failure in dora.log
        s.wait_ready(10)
        with pytest.raises(SessionError, match="policy failed: restart required"):
            s.record("creep", 8.0)
        assert any("CrashError: gone in the second" in e for e in s.node_errors())
        assert s.failed_nodes() == ["policy"]
    assert "CrashError: gone in the second" in (logs / "dora.log").read_text()
    assert "CrashError: gone in the second" in written.read_text()
    assert "'command': 'start'" in (logs / "session.log").read_text()
