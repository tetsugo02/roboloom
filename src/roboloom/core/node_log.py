"""`<node>.log` in the run's log directory: what a dora node prints and logs, and its
tracebacks.

dora keeps the output of a node in the run's temporary directory, which is removed at
the end; `dora.log` has it only for a node that died. Each node therefore writes its own
copy. The original streams still get every line, so dora's crash reports stay complete.

Only Python-level output is copied: `sys.stdout`, `sys.stderr` and the root logger. What
a C library or a child process writes to the file descriptors goes to dora alone.
"""

from __future__ import annotations

import atexit
import contextlib
import logging
import os
import sys
import threading
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from queue import Empty, SimpleQueue
from typing import Any, BinaryIO, TextIO

MAX_BYTES = 10_000_000  # then the file becomes <node>.log.1, and one of those is kept
MAX_QUEUED = 5_000  # writes waiting for the disk; further ones are dropped and counted
MAX_CHARS = 20_000  # of one write
UNFINISHED_S = 1.0  # a line whose end does not come is written after this
CLOSE_S = 1.0  # the longest the end of the process waits for the disk
# Files other parts write into the same directory: a node of that name gets another one.
TAKEN = ("dora", "digit", "rerun-server")
_installed: NodeLog | None = None  # this process's


def path_for(name: str) -> Path | None:
    """The log file of node `name`, or None outside a run (no `ROBOLOOM_LOG_DIR`)."""
    directory = os.environ.get("ROBOLOOM_LOG_DIR")
    if not directory:
        return None
    return Path(directory) / f"{name}{'-node' if name in TAKEN else ''}.log"


def with_log(text: str, fields: Mapping[str, Any]) -> str:
    """A failure's `text`, with the log file its node's status fields name (`log`)."""
    return f"{text}; log {fields['log']}" if fields.get("log") else text


def install(name: str) -> NodeLog | None:
    """Copy what this process prints into the log file of node `name`. Call it first in
    the process, and `capture_logging` on the result after dora's `Node()`."""
    path = path_for(name)
    if path is None:
        return None
    global _installed
    log = _installed = NodeLog(path)
    log.capture_output()
    atexit.register(log.close)
    return log


def recapture() -> None:
    """Call after code of the user ran: its own logging setup may have ended the capture
    of `logging` (see `NodeLog.recapture`)."""
    if _installed is not None:
        _installed.recapture()


class NodeLog:
    """One log file, written by a thread of its own.

    `feed` only puts the text on a queue, so a slow, full or missing disk never delays
    or breaks the caller: what cannot be written is dropped and counted.
    """

    def __init__(
        self, path: Path, *, max_bytes: int = MAX_BYTES, max_queued: int = MAX_QUEUED
    ):
        self.path = path
        self.max_bytes, self.max_queued = max_bytes, max_queued
        self._refused = 0  # writes that found the queue full
        self._failed = 0  # writes the disk did not take
        self._told = (0, 0)  # of both, what the file already says
        self._stderr: TextIO = sys.stderr
        self._handler: _Handler | None = None
        # (time, line key, text, refused before it); a key joins the pieces of one line,
        # None: whole lines
        self._queue: SimpleQueue[tuple[float, object, str, int] | None] = SimpleQueue()
        self._unfinished: dict[object, str] = {}
        self._file: BinaryIO | None = None
        self._size = 0
        self._thread = threading.Thread(target=self._run, name="node-log", daemon=True)
        self._thread.start()

    @property
    def dropped(self) -> int:
        return self._refused + self._failed

    # -- the node's threads -----------------------------------------------------

    def capture_output(self) -> None:
        self._stderr = sys.stderr
        sys.stdout = _Tee(sys.stdout, self, "stdout")
        sys.stderr = _Tee(sys.stderr, self, "stderr")

    def capture_logging(self) -> None:
        """Write the root logger's records from INFO up; a logger set to DEBUG adds its
        own. Python prints warnings to stderr only while the root logger has no handler,
        so the first handler here keeps doing that."""
        root = logging.getLogger()
        self._handler = _Handler(self)
        self._attach(root, self._handler)
        if root.level > logging.INFO:
            root.setLevel(logging.INFO)

    def _attach(self, root: logging.Logger, handler: logging.Handler) -> None:
        if not root.handlers:
            echo = logging.StreamHandler(self._stderr)  # not the copy: written once
            echo.setLevel(logging.WARNING)
            root.addHandler(echo)
        root.addHandler(handler)

    def recapture(self) -> None:
        """Undo what ends the capture of `logging`: `basicConfig(force=True)` and some
        libraries remove the root logger's handlers, and `dictConfig` disables the
        loggers that exist, so our tracebacks too. Levels and handlers set since stay."""
        if self._handler is None:  # not captured yet
            return
        root = logging.getLogger()
        if self._handler not in root.handlers:
            self._attach(root, self._handler)
        for name, logger in list(root.manager.loggerDict.items()):
            if name.startswith("roboloom.") and isinstance(logger, logging.Logger):
                logger.disabled = False

    def feed(self, text: str, line: object = None) -> None:
        """Queue `text`, never blocking. Texts with the same `line` key are pieces that
        end at a line break; without one, `text` is whole lines."""
        if self._queue.qsize() >= self.max_queued:
            self._refused += 1
            return
        if (more := len(text) - MAX_CHARS) > 0:
            end = "\n" if text.endswith("\n") else ""
            text = f"{text[:MAX_CHARS]}... ({more} more characters){end}"
        self._queue.put((time.time(), line, text, self._refused))

    def close(self, timeout: float = CLOSE_S) -> None:
        """Write what is queued, waiting at most `timeout` seconds."""
        self._queue.put(None)
        self._thread.join(timeout)

    # -- the writing thread -----------------------------------------------------

    def _run(self) -> None:
        while True:
            try:
                item = self._queue.get(
                    timeout=UNFINISHED_S if self._unfinished else None
                )
            except Empty:  # a prompt, a progress bar, or a call that hangs
                self._finish_lines()
                continue
            if item is None:
                self._finish_lines()
                self._close_file()
                return
            at, line, text, refused = item
            if line is not None:
                text = self._whole_lines(at, line, text)
            self._write(text, refused)
            if self._queue.empty():
                self._write("", self._refused)
                self._flush()

    def _whole_lines(self, at: float, key: object, text: str) -> str:
        *lines, rest = (self._unfinished.pop(key, "") + text).split("\n")
        rest = _shown(rest)
        if len(rest) > MAX_CHARS:
            lines.append(rest)
        elif rest:
            self._unfinished[key] = rest
        return "".join(_stamped(at, line) for line in lines)

    def _finish_lines(self) -> None:
        now = time.time()
        for line in self._unfinished.values():
            self._write(_stamped(now, line), self._refused)
        self._unfinished.clear()
        self._write("", self._refused)
        self._flush()

    def _write(self, text: str, refused: int) -> None:
        """Write `text`; `refused`: how many writes the queue had refused before it."""
        told_refused, told_failed = self._told
        refused = max(refused, told_refused)
        if not text and refused == told_refused:
            return
        if missing := refused - told_refused + self._failed - told_failed:
            text = f"... {missing} writes are missing here (disk slow or full)\n{text}"
        data = text.encode("utf-8", "backslashreplace")
        try:
            if self._file is None:
                self._open()
            if self._size and self._size + len(data) > self.max_bytes:
                self._close_file()
                os.replace(self.path, self.path.with_name(f"{self.path.name}.1"))
                self._open()
            assert self._file is not None
            self._file.write(data)
        except OSError:
            self._failed += 1
            self._close_file()
        else:
            self._size += len(data)
            self._told = (refused, self._failed)

    def _open(self) -> None:
        self._file = open(self.path, "ab")  # noqa: SIM115 - open for the node's life
        self._size = os.fstat(self._file.fileno()).st_size

    def _flush(self) -> None:
        if self._file is not None:
            try:
                self._file.flush()
            except OSError:
                self._failed += 1
                self._close_file()

    def _close_file(self) -> None:
        file, self._file = self._file, None
        if file is not None:
            with contextlib.suppress(OSError):
                file.close()


class _Tee:
    """A text stream that also feeds the log. All else is the original stream's."""

    def __init__(self, stream: TextIO, log: NodeLog, name: str):
        self._stream, self._log, self._name = stream, log, name

    def write(self, text: str) -> int:
        if isinstance(text, str):
            # threads that print at the same time do not share a line
            self._log.feed(text, (self._name, threading.get_ident()))
        return self._stream.write(text)

    def writelines(self, lines: Iterable[str]) -> None:
        for line in lines:
            self.write(line)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)


class _Handler(logging.Handler):
    def __init__(self, log: NodeLog):
        super().__init__()
        self._log = log
        self.setFormatter(
            logging.Formatter(
                "%(asctime)s.%(msecs)03d %(levelname)s %(name)s: %(message)s",
                "%Y-%m-%d %H:%M:%S",
            )
        )

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._log.feed(self.format(record) + "\n")
        except Exception:  # noqa: BLE001 - as every logging handler: reported, not raised
            self.handleError(record)


def _shown(line: str) -> str:
    """What a terminal shows of `line`: a progress bar rewrites it after every \\r."""
    return line[line.rfind("\r", 0, -1) + 1 :]


def _stamped(at: float, line: str) -> str:
    day = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(at))
    return f"{day}.{int(at % 1 * 1000):03d} {_shown(line)}".rstrip() + "\n"
