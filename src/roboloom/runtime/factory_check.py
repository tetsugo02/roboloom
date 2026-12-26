"""Check that the policy and hook factories a configuration names can be imported.

Loading a configuration does not import them, so a misspelled one used to show only once
the policy node loaded it. `roboloom validate` calls `check_factories`, which imports them
as that node does (this file runs next to `node.py`, with the same interpreter, search
path, choices in the environment and a temporary working directory), but in a process of
its own: what they import stays out of the calling process. No factory is called, so a
wrong `kwargs` still shows only when the node loads the policy.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path
from typing import TYPE_CHECKING

from roboloom.core.registry import load_reference
from roboloom.errors import ConfigError

if TYPE_CHECKING:
    from roboloom.config import RobotConfig


def named_factories(cfg: RobotConfig) -> list[tuple[str, str, str]]:
    """(place in the configuration, `module:callable`, the robot's directory) of every
    factory the policy node imports, in its order, and then of the episode hooks. With
    `backend: server` the policy's own is left out: only the server's environment has to
    have it."""
    from roboloom.controllers.policy import PolicyController

    out = []
    for name, controller in cfg.controllers.items():
        if not isinstance(controller, PolicyController):
            continue
        where = f"controllers.{name}"
        directory = str(controller.cfg.get("__robot_dir__") or "")
        if controller.backend != "server":
            out.append((f"{where}.factory", controller.cfg["factory"], directory))
        for i, entry in enumerate(controller.hook_entries):
            if entry.factory is not None:
                out.append((f"{where}.hooks[{i}].factory", entry.factory, directory))
    for i, hook in enumerate(cfg.hooks or ()):
        directory = str(Path(cfg.path).parent)
        out.append((f"hooks[{i}].factory", hook["factory"], directory))
    return out


def check_factories(cfg: RobotConfig) -> None:
    """Import every factory `cfg` names; ConfigError lists those that cannot be."""
    from roboloom.runtime.session import config_env

    wanted = named_factories(cfg)
    if not wanted:
        return
    with tempfile.TemporaryDirectory(prefix="roboloom-factories-") as directory:
        answers = Path(directory) / "answers.jsonl"
        answers.touch()
        printed = Path(directory) / "output"  # not a pipe: a process that a module
        with printed.open("wb") as output:  # started would hold it open
            done = subprocess.run(
                [sys.executable, __file__, str(answers), json.dumps(wanted)],
                cwd=directory,  # as the dataflow: a relative path does not find anything
                env={**os.environ, **config_env(cfg)},
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
                check=False,
            )
        said = printed.read_text(errors="replace").strip()
        problems = [json.loads(line) for line in answers.read_text().splitlines()]
    if len(problems) < len(wanted):  # the import of the next one ended the process
        where, reference, _ = wanted[len(problems)]
        problems.append(
            f"{where} {reference!r}: importing it ended the process (exit status "
            f"{done.returncode}): {said[-1000:] or 'no output'}"
        )
    wrong = [problem for problem in problems if problem]
    if wrong:
        raise ConfigError(f"{cfg.path}:\n  " + "\n  ".join(wrong))


def _problem(where: str, reference: str, directory: str) -> str:
    """Why this factory cannot be used, or ''."""
    try:
        factory = load_reference(reference, [directory], where)
    except ConfigError as exc:
        return str(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - whatever the module raises
        at = traceback.extract_tb(exc.__traceback__)[-1]
        return (
            f"{where} {reference!r}: {type(exc).__name__}: {exc} "
            f"({at.filename}:{at.lineno})"
        )
    if not callable(factory):
        return f"{where} {reference!r}: {type(factory).__name__} is not callable"
    return ""


def main() -> None:
    answers, wanted = sys.argv[1:3]
    for where, reference, directory in json.loads(wanted):
        problem = _problem(where, reference, directory)
        with open(answers, "a") as out:
            out.write(json.dumps(problem) + "\n")
    os._exit(0)  # do not wait for threads the modules started


if __name__ == "__main__":
    main()
