"""`roboloom record` and `roboloom infer`: fixed-length episodes through a `Session`.

On a terminal the Session's screen (`ui.screen`) shows the nodes; this module adds the
keys: Enter starts each episode once the controller is ready, `h` moves to the saved home
pose before it (inactive without one), `q` (or Ctrl-C) discards the episode in progress
and stops, `e` latches the follower in ESTOP. With a policy that has `teleop:`, `t`
hands the followers to the leader (before an episode, or during one: an intervention) and
`p` hands them back to the policy during an episode. Without a terminal the episodes
start as soon as the controller is ready.
"""

from __future__ import annotations

import contextlib
import queue
import sys
import time
from collections import deque
from collections.abc import Callable

from rich.text import Text

from ..controllers.teleop import teleop_mode
from ..errors import Cancelled
from ..recording.episodes import (
    LABELS,
    Field,
    as_chosen,
    describe_fields,
    field_text,
    merge_fields,
    parse_save,
)
from ..runtime.node import next_episode_index, start_warning
from ..runtime.session import (
    EpisodeResult,
    Session,
    SessionError,
    Task,
    steps_done,
)
from .home import home_details
from .live import KeyReader
from .models import NOT_ASKED, NOT_SAVED
from .render import command_line

KEYS = ("Enter: start", "h: home", "q: discard and quit", "e: emergency stop")
PLAIN_PROGRESS_S = 5.0  # without a screen: one progress line this often


def describe(result: EpisodeResult) -> str:
    if result.pending:
        return f"queued '{result.task}' for save ({result.frames} frames)"
    if not result.saved:
        return f"discarded '{result.task}' ({result.frames} rows)"
    verdict = f", labelled {result.label}" if result.label else ""
    named = f", {describe_fields(result.fields)}" if result.fields else ""
    return (
        f"saved dataset episode {result.index}: '{result.task}', {result.frames} frames"
        f"{verdict}{named}"
    )


def describe_stopped(result: EpisodeResult) -> str:
    return f"stopped '{result.task}' ({result.frames} rows)"


def record(
    session: Session,
    task: Task,
    seconds: float,
    episodes: int = 1,
    keep: Callable[[EpisodeResult], bool] | None = None,
    home: bool | str = False,
    steps: int | None = None,
    *,
    confirm: bool = False,
    saves: bool = True,
) -> list[EpisodeResult]:
    """Run `episodes` episodes of `seconds`; `keep`, `home` and `steps` as in
    `Session.record`. In plain mode, `confirm` asks before each save. `saves=False`
    says at the start that the episodes are not saved; `keep` is what discards them, and
    a run that ends early leaves no record."""
    plain = session.screen is None or not sys.stdin.isatty()
    if not saves:
        print(NOT_SAVED, flush=True) if plain else session.note(NOT_SAVED, "warn")
    elif not confirm and (asked := session.cfg.field_choices):
        text = NOT_ASKED.format(", ".join(asked))
        print(text, flush=True) if plain else session.note(text, "warn")
    if plain:
        return _plain(
            session, task, seconds, episodes, keep, home, steps, confirm, saves
        )
    if confirm:
        raise ValueError("confirm is unavailable on the Session key screen")
    return _keys(session, task, seconds, episodes, keep, home, steps, saves)


BAR = 20  # characters of the progress bar


def dataset_index(session: Session) -> int | None:
    """The index the next episode gets in the dataset if it is saved, or None before the
    recorder has reported. A forecast: it counts the queued saves as done."""
    return next_episode_index(session.status().get("recorder", {}).get("fields", {}))


def episode_number(index: int, planned: int, dataset: int | None = None) -> str:
    """Which episode of the plan it is (`index` from 0) and, when known, its index in the
    dataset, which goes on from the episodes of earlier runs."""
    number = (
        f"episode {index + 1}/{planned}"
        if index < planned
        else f"episode {index + 1} ({planned} planned)"
    )
    return number if dataset is None else f"{number} (dataset episode {dataset})"


def progress(
    index: int,
    planned: int,
    elapsed: float,
    seconds: float,
    step: int | None = None,
    steps: int | None = None,
    dataset: int | None = None,
) -> str:
    """One line on how far episode `index` (from 0) of `planned` is: by the policy's
    actions when the episode has `steps`, else by time.

        episode 2/10 (dataset episode 41)  step 137/500  [█████░░░░░░░░░░░░░░░] 27%  72.6 s left
    """
    number = episode_number(index, planned, dataset)
    if steps:
        done = min(1.0, (step or 0) / steps)
        count = f"  step {min(step or 0, steps)}/{steps}"
    else:
        done = min(1.0, elapsed / seconds) if seconds > 0 else 1.0
        count = ""
    filled = int(done * BAR)
    bar = "█" * filled + "░" * (BAR - filled)
    left = max(0.0, seconds - elapsed)
    limit = "at most " if steps else ""
    return f"{number}{count}  [{bar}] {done:.0%}  {limit}{left:.1f} s left"


class _Progress:
    """Prints the progress line of an episode every PLAIN_PROGRESS_S (`on_tick`)."""

    def __init__(
        self,
        session: Session,
        index: int,
        planned: int,
        seconds: float,
        steps: int | None,
        dataset: int | None,
    ):
        self.session = session
        self.dataset = dataset
        self.index, self.planned, self.seconds, self.steps = (
            index,
            planned,
            seconds,
            steps,
        )
        self.began: float | None = None  # the first tick: the episode has started
        self.shown = 0.0
        self.step = 0

    def __call__(self, status: dict) -> None:
        self.step = steps_done(status, episode=self.session.episode_id)
        now = time.monotonic()
        if self.began is None:  # not while moving home or waiting to be ready
            self.began = self.shown = now
        if now - self.shown >= PLAIN_PROGRESS_S:
            self.shown = now
            elapsed = now - self.began
            print(
                progress(
                    self.index,
                    self.planned,
                    elapsed,
                    self.seconds,
                    self.step,
                    self.steps,
                    self.dataset,
                ),
                flush=True,
            )


def _collect_saves(
    session: Session, results: list[EpisodeResult], show: Callable[[str], None]
) -> list[EpisodeResult]:
    try:
        saved = session.wait_saves()
    except SessionError as exc:
        for result in exc.report.get("results", []):
            show(describe(result))
        raise
    for result in saved:
        show(describe(result))
    pending = sum(result.pending for result in results)
    completed = iter(saved[len(saved) - pending :])
    return [next(completed) if result.pending else result for result in results]


def _confirm_first_home(session: Session, home: bool | str) -> bool:
    options, _ = home_details(session.cfg, session.status())
    if isinstance(home, str):
        option = next((o for o in options if o.name == home), None)
        pose = home
    else:
        option = next((o for o in options if o.default), None)
        pose = option.name if option and option.name else "configured defaults"
    estimate = "estimate unavailable"
    if (
        option
        and option.worst_joint
        and option.dist is not None
        and option.eta_s is not None
    ):
        estimate = (
            f"worst joint: {option.worst_joint}, distance: {option.dist:.3g}, "
            f"ETA: {option.eta_s:.1f} s"
        )
    print(f"Move home to {pose} ({estimate})", flush=True)
    try:
        while True:
            choice = (
                input("Enter moves home, 'skip' starts without moving: ")
                .strip()
                .lower()
            )
            if choice in ("", "skip"):
                return not choice
    except (EOFError, KeyboardInterrupt) as exc:
        raise Cancelled("stopped by the operator") from exc


def _plain(
    session: Session,
    task: Task,
    seconds: float,
    episodes: int,
    keep: Callable[[EpisodeResult], bool] | None,
    home: bool | str,
    steps: int | None = None,
    confirm: bool = False,
    saves: bool = True,
) -> list[EpisodeResult]:
    def show_wait(warning: str) -> None:
        print(f"waiting: {warning}", flush=True)

    print("waiting until the controller is ready ...", flush=True)
    session.wait_ready(timeout=120, on_wait=show_wait)
    episode_home = home
    if home and sys.stdin.isatty() and not _confirm_first_home(session, home):
        episode_home = False
    results = []
    k = 0
    dataset: int | None = None  # the index of episode k in the dataset, once saved
    verdict: str | None = None
    fields: dict[str, Field | None] = {}
    choices = session.cfg.field_choices

    def decide(stopped: EpisodeResult) -> bool:
        nonlocal verdict, fields
        try:
            if keep is not None and not keep(stopped):
                return False
            print(describe_stopped(stopped), flush=True)
            for warning in stopped.warnings:
                print(f"  quality: {warning}", flush=True)
            for name, values in choices.items():
                print(f"  {name}: {', '.join(map(field_text, values))}", flush=True)
            prompt = (
                f"{episode_number(k, episodes, dataset)}: "
                "save [success|failure] [name=value ...] or discard? "
            )
            while True:
                choice, _, rest = input(prompt).strip().partition(" ")
                if choice.lower() in ("d", "discard") and not rest:
                    return False
                if choice.lower() not in ("s", "save"):
                    continue
                word, _, others = rest.strip().partition(" ")
                if word.lower() in LABELS:  # the values keep their case
                    rest = f"{word.lower()} {others}"
                try:
                    verdict, given = parse_save(rest)
                    fields = as_chosen(given, choices)
                    # too long with the experiment's: refused later, it would be lost
                    merge_fields(session.cfg.episode_fields, fields)
                    return True
                except ValueError as exc:
                    print(f"  {exc}", flush=True)
        except EOFError as exc:
            session.discard()
            raise Cancelled("stopped by the operator") from exc
        except KeyboardInterrupt as exc:
            # The CLI aborts the session and sends ESTOP before discarding.
            raise Cancelled("stopped by the operator") from exc

    while k < episodes:
        if episode_home:
            print("moving home ...", flush=True)
        length = (
            f"{steps} steps (at most {seconds:.0f} s)" if steps else f"{seconds:g} s"
        )
        dataset = dataset_index(session) if saves else None
        number = episode_number(k, episodes, dataset)
        print(f"{number}: recording {length}", flush=True)
        watch = _Progress(session, k, episodes, seconds, steps, dataset)
        result = session.record(
            task,
            seconds,
            keep=decide if confirm else keep,
            label=(lambda _: verdict) if confirm else None,
            fields=(lambda _: fields) if confirm else None,
            home=episode_home,
            steps=steps,
            on_tick=watch,
            on_wait=show_wait,
            saves=saves,
        )
        episode_home = home
        results.append(result)
        if steps and watch.step < steps and session.stop_request is None:
            print(f"ended by time at {watch.step}/{steps} steps", flush=True)
        print(describe(result), flush=True)
        if not confirm:
            for warning in result.warnings:
                print(f"  quality: {warning}", flush=True)
        if not confirm or result.saved or result.pending:
            k += 1
    return _collect_saves(session, results, lambda text: print(text, flush=True))


def _keys(
    session: Session,
    task: Task,
    seconds: float,
    episodes: int,
    keep: Callable[[EpisodeResult], bool] | None,
    home: bool | str,
    steps: int | None = None,
    saves: bool = True,
) -> list[EpisodeResult]:
    screen = session.screen
    assert screen is not None
    has_home = any(c.homes for c in session.cfg.controllers.values())
    mode = teleop_mode(session.cfg.controllers)
    teleop = mode is not None
    handback = mode is not None and mode.handback
    screen.keys = command_line(
        has_home,
        (
            *KEYS,
            *(("t: teleop",) if teleop else ()),
            *(("p: policy",) if handback else ()),
        ),
    )
    results: list[EpisodeResult] = []

    def prompt(text: str, style: str = "bold") -> None:
        screen.prompt = Text(text, style=style)

    with KeyReader() as keys:
        later: deque[str] = deque()  # typed, but not acted on yet

        def check_quit(ch: str) -> None:
            if ch in ("q", "\x03", "\x04"):
                raise Cancelled("stopped by the operator")
            if ch == "e":
                session.estop()
                raise Cancelled("emergency stop: the follower is latched in ESTOP")

        def quit_keys() -> None:
            """q and e act at once, also behind the repetitions of a key held down. The
            other keys keep their order and act one per call of `key`: none of them while
            the followers confirm a stop, before `home` or `teleop` is sent."""
            with contextlib.suppress(queue.Empty):
                for _ in range(1000):
                    ch = keys.keys.get_nowait()
                    check_quit(ch)
                    later.append(ch)

        def key() -> str | None:
            quit_keys()
            if not later:
                return None
            ch = later.popleft()
            if (teleop and ch == "t") or (handback and ch == "p"):
                try:
                    if ch == "t":
                        session._wait_stopped(quit_keys)
                        session.teleop()
                    else:
                        session.policy()
                    session.note(
                        "the policy drives"
                        if ch == "p"
                        else "teleop: the leader drives"
                        if handback
                        else "teleop: the input drives (nothing recorded)"
                    )
                except SessionError as exc:  # refused: say why, go on
                    session.note(str(exc), "warn")
                return None
            return ch

        def following() -> int | None:
            return dataset_index(session) if saves else None

        def go_home(pose: str | None = None) -> None:
            """Move home; keys stay live (q, e) while the arms move."""
            if teleop and not handback:
                # as `stop_teleop()`, which also waits up to 2 s, but not for the keys
                session.wait_report(session.send("stop_teleop"))
                session._wait_stopped(quit_keys, 2.0)
            session._wait_stopped(quit_keys)
            sent_ns, limit = session.begin_home(pose)
            deadline = time.monotonic() + limit
            while waiting := session.home_waiting(sent_ns):
                key()
                if time.monotonic() > deadline:
                    raise Cancelled(f"home not reached: {', '.join(waiting)}")
                prompt(f"moving home: {', '.join(waiting)}", "yellow")
                time.sleep(0.1)

        for k in range(episodes):
            if home:
                go_home(home if isinstance(home, str) else None)
            while True:  # ready and Enter
                warning = start_warning(
                    session.cfg, session.status(), time.monotonic_ns()
                )
                if warning:
                    prompt(f"not ready: {warning}", "yellow")
                else:
                    number = episode_number(k, episodes, following())
                    prompt(f"{number}: press Enter to record {seconds:g} s")
                pressed = key()
                if pressed == "h" and has_home:
                    go_home()
                    continue
                if pressed in ("\r", "\n") and warning is None:
                    break
                time.sleep(0.1)
            began, dataset = time.monotonic(), following()

            def tick(
                status: dict,
                k: int = k,
                began: float = began,
                dataset: int | None = dataset,
            ) -> None:
                key()
                elapsed = time.monotonic() - began
                done = steps_done(status, episode=session.episode_id)
                prompt(progress(k, episodes, elapsed, seconds, done, steps, dataset))

            prompt(progress(k, episodes, 0.0, seconds, 0, steps, dataset))
            results.append(
                session.record(
                    task, seconds, keep=keep, on_tick=tick, steps=steps, saves=saves
                )
            )
            result = results[-1]
            session.note(
                describe(result), "info" if result.saved or result.pending else "warn"
            )
        if session.pending_saves:
            prompt("saving queued episodes ...")
        results = _collect_saves(session, results, session.note)
        prompt("done")
    return results
