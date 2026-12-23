"""The newest samples of a running robot, for `Session.latest`.

`Session.launch(latest=[...])` adds one node, `latest`, to the dataflow. It takes the
named streams as the viewer does (the newest sample only, so it never holds a source or
the recorder back), keeps them in memory and hands one over when the session asks for it
through a socket in the session's private directory. An image is copied to the script
only then.
"""

from __future__ import annotations

import os
import socket
import socketserver
import struct
import threading
import time
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from ..config import RobotConfig
from ..core.protocol import Envelope
from ..core.source import Recordable
from ..errors import ConfigError
from ..recording.schema import observation_frame
from .events import _events, _quit

NODE = "latest"  # the node's id
SOCKET_ENV = "ROBOLOOM_LATEST"  # set only for a dataflow that has the node
SOCKET_PATH_MAX = 100  # bytes; the system's own limit is 104 (macOS) or 108 (Linux)
TIMEOUT_S = 2.0
LENGTH = struct.Struct("<Q")  # before each answer; 0: no sample yet


@dataclass(frozen=True, eq=False)
class Latest:
    """The newest sample of one stream (`Session.latest`).

    Attributes:
        values: What the dataset would record of it, by feature name and in the
            dataset's dtypes and units (`observation.images.camera`: uint8 `[h, w, 3]`,
            RGB). `observation.state` holds this follower's joints only.
        payload: The sample as its node published it, e.g. a follower's `positions`,
            `target` and `mode`.
        capture_ns: When it was captured, in `time.monotonic_ns()` time.
    """

    values: dict[str, np.ndarray]
    payload: dict[str, Any]
    capture_ns: int

    @property
    def age_ms(self) -> float:
        """How long ago it was captured, now. A source that stopped sending shows here:
        its last sample stays the newest one."""
        return (time.monotonic_ns() - self.capture_ns) / 1e6


def check_names(cfg: RobotConfig, names: Iterable[str] | None) -> tuple[str, ...]:
    """The streams asked for, each once; ConfigError for one `cfg` does not record."""
    if names is None:
        return ()
    if isinstance(names, str):
        raise ConfigError(f"latest: expected a list of names, not {names!r}")
    chosen = tuple(dict.fromkeys(names))
    unknown = [name for name in chosen if name not in cfg.sources]
    if unknown:
        raise ConfigError(
            f"latest: unknown {unknown}; the recorded inputs, followers, sensors and "
            f"estimators are: {', '.join(cfg.sources)}"
        )
    roles = (cfg.trackers, cfg.controllers, cfg.estimators, cfg.sources)
    if chosen and any(NODE in nodes for nodes in roles):
        raise ConfigError(
            f"latest: the configuration has a node named {NODE!r}, the name of the node "
            "this argument adds; rename it"
        )
    return chosen


def socket_path(directory: str | Path) -> Path:
    """Where the node of a session with this private directory answers."""
    path = Path(directory) / "latest.sock"
    if len(os.fsencode(path)) > SOCKET_PATH_MAX:
        raise ConfigError(
            f"latest: {path} is too long for a socket; set TMPDIR to a shorter directory"
        )
    return path


def read(path: Path, name: str) -> Envelope | None:
    """Ask the node for the newest sample of `name`; None before the first one. Raises
    OSError when the node does not answer."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as asked:
        asked.settimeout(TIMEOUT_S)
        asked.connect(str(path))
        asked.sendall(f"{name}\n".encode())
        with asked.makefile("rb") as answer:
            (size,) = LENGTH.unpack(_exactly(answer, LENGTH.size))
            return Envelope.decode(_exactly(answer, size)) if size else None


def _exactly(stream, size: int) -> bytes:
    data = stream.read(size)
    if len(data) != size:
        raise ConnectionError("the answer was cut off")
    return data


def as_latest(cfg: RobotConfig, name: str, msg: Envelope) -> Latest:
    source: Recordable = cfg.sources[name]
    values = observation_frame({name: source}, {name: msg}, cfg.dataset_fps)
    return Latest(dict(values), msg.payload, msg.t_capture_ns)


class _Answers(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 128  # a full queue refuses a reader at once (default 5)

    def __init__(self, path: str, newest: dict[str, Envelope]):
        self.newest = newest
        super().__init__(path, _Answer)


class _Answer(socketserver.StreamRequestHandler):
    server: _Answers
    timeout = TIMEOUT_S

    def handle(self) -> None:
        with suppress(OSError):  # the script went away, or asked nothing
            name = self.rfile.readline().decode().strip()
            msg = self.server.newest.get(name)
            data = b"" if msg is None else msg.encode()
            self.connection.sendall(LENGTH.pack(len(data)) + data)


def run(node, cfg: RobotConfig) -> None:
    """The node's loop: keep the newest sample of each stream until the session quits."""
    newest: dict[str, Envelope] = {}
    with _Answers(os.environ[SOCKET_ENV], newest) as answers:
        threading.Thread(
            target=answers.serve_forever, args=(0.1,), name="latest", daemon=True
        ).start()
        try:
            while True:
                for event_id, msg in _events(node):
                    if _quit(event_id, msg):
                        return
                    if event_id in cfg.sources and msg is not None:
                        newest[event_id] = msg
        finally:
            answers.shutdown()
