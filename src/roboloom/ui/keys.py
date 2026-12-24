"""The settings of the operator screen in `nodes/session.yaml`: which key asks for what,
and the bell.

Checked while the configuration is loaded, which every node does: nothing here needs
Textual or the configuration.
"""

from __future__ import annotations

from collections.abc import Mapping

from ..core.checks import unknown_keys
from ..errors import ConfigError

type KeyMap = Mapping[str, tuple[str, ...]]

# what a key can be given to, with its keys when `keys` does not name it
DEFAULTS: dict[str, tuple[str, ...]] = {
    "primary": (),  # start and stop; Space does it whatever is given here
    "success": ("y",),
    "failure": ("n",),
    # stop and save at once: one press ends an episode for good, so none by default
    "finish_success": (),
    "finish_failure": (),
    "save": ("s",),
    "discard": ("d",),
    "home": ("h",),
    "teleop": ("t",),
    "policy": ("p",),
    "release": ("r",),
    "quit": ("q",),
}
# the states of the screen (`models.OperatorState`) in which these mean something; the
# others count in every state. One key can have two of them that never meet.
STATES: dict[str, tuple[str, ...]] = {
    "primary": ("hold", "teleop", "complete", "recording"),
    "success": ("stopped",),
    "failure": ("stopped",),
    "save": ("stopped",),
    "finish_success": ("recording",),
    "finish_failure": ("recording",),
}
# besides one printing character
NAMED = tuple(f"f{n}" for n in range(1, 25) if n not in (2, 6, 12)) + (
    "pageup",
    "pagedown",
)
# F13 to F24 as Textual names them, by key and character, when the terminal does not speak
# the kitty keyboard protocol: the number in a VT220's `CSI 25 ~` is read as a character,
# and xterm counts on from F12 with Shift (Shift-F6 stays the key that changes the pane).
_F13_TO_F24: dict[tuple[str, str | None], str] = {
    ("\x19", "\x19"): "f13",
    ("\x1a", "\x1a"): "f14",
    ("\x1c", "\x1c"): "f15",
    ("\x1d", "\x1d"): "f16",
    ("\x1f", "\x1f"): "f17",
    ("space", None): "f18",  # typed, it has its character
    ("exclamation_mark", None): "f19",
    ("quotation_mark", None): "f20",
    **{(f"shift+f{n}", None): f"f{n + 12}" for n in range(1, 13) if n != 6},
}
# ESTOP, the focused button, moving about and the dialogs
FIXED = (
    *("e", " ", "space", "enter", "tab", "escape", "esc", "f2", "f6", "f12"),
    *("up", "down", "left", "right", "home", "end"),
)


def parse_session(session: Mapping, where: str) -> dict:
    """The settings of `nodes/session.yaml` with their defaults: `RobotConfig.session`.
    `session` itself stays as it is, because a dataset keeps the configuration as given."""
    bell = session.get("bell", False)
    if not isinstance(bell, bool):
        raise ConfigError(f"{where}: bell must be true or false")
    return {"keys": parse_keys(session.get("keys"), where), "bell": bell}


def parse_keys(given: object, where: str) -> dict[str, tuple[str, ...]]:
    """The keys of every operation: `given` (a key or a list of keys for an operation) in
    place of its defaults. Raises ConfigError for a key that is fixed or unknown, and for
    one given to two operations of the same state."""
    if given is None:  # `keys:` with nothing below
        return dict(DEFAULTS)
    if not isinstance(given, Mapping):
        raise ConfigError(f"{where}: keys must be a mapping such as {{primary: f13}}")
    unknown_keys(given, DEFAULTS, f"{where}: keys")
    keys: dict[str, tuple[str, ...]] = {}
    for action, default in DEFAULTS.items():
        if action in given:
            bound = given[action]
            bound = bound if isinstance(bound, list | tuple) else [bound]
            named = (_key(key, f"{where}: keys.{action}") for key in bound)
            keys[action] = tuple(dict.fromkeys(named))
        else:
            keys[action] = default
    actions = list(keys)
    for i, first in enumerate(actions):
        for second in actions[i + 1 :]:
            shared = [key for key in keys[first] if key in keys[second]]
            if shared and _meet(first, second):
                raise ConfigError(
                    f"{where}: keys: {shared[0]!r} is given to {first} and {second}, "
                    "which can be asked for in the same state; give one of them another "
                    "key, or [] for none"
                )
    return keys


def _key(key: object, where: str) -> str:
    if type(key) is int:  # a digit without quotes
        key = str(key)
    if isinstance(key, str):
        name = key.lower() if len(key) > 1 else key
        if name in FIXED or name.startswith(("ctrl", "shift")):
            raise ConfigError(
                f"{where}: {key!r} is fixed on the operator screen; give another key"
            )
        if name in NAMED or (len(name) == 1 and name.isprintable()):
            return name
    raise ConfigError(
        f"{where}: {key!r} is not a key it can have: one character (in quotes when YAML "
        "reads it as something else), f1, f3-f5, f7-f11, f13-f24, pageup or pagedown; "
        "[] for none"
    )


def _meet(first: str, second: str) -> bool:
    """Whether some state has both operations."""
    if first not in STATES or second not in STATES:
        return True
    return not set(STATES[first]).isdisjoint(STATES[second])


def pressed(key: str, character: str | None) -> str:
    """The name that `keys` has for a key event of Textual."""
    return _F13_TO_F24.get((key, character), key)


def in_state(keys: KeyMap, state: str) -> dict[str, str]:
    """What each key asks for in `state`. A key with one operation keeps it where that
    means nothing, for the screen to say why it is refused."""
    out: dict[str, str] = {}
    for key in dict.fromkeys(key for bound in keys.values() for key in bound):
        actions = [action for action, bound in keys.items() if key in bound]
        here = [a for a in actions if a not in STATES or state in STATES[a]]
        if here or len(actions) == 1:
            out[key] = (here or actions)[0]
    return out


def labelled(keys: KeyMap, action: str, text: str) -> str:
    """`text` with the first key of `action` before it: `[y] Save success`."""
    bound = keys[action] or (("Space",) if action == "primary" else ())
    if not bound:
        return text
    key = {"pageup": "PgUp", "pagedown": "PgDn"}.get(bound[0], bound[0])
    return f"[{key.upper() if key in NAMED else key}] {text}"
