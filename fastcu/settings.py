"""OpenDive's settings: one small file, ~/.config/fastcu/settings.toml, written by the Settings window.

    [handoff]                  # the reasoning model: DeepSeek V4.1 Flash
    mode = "online"            # "local": off
    provider = "vercel"
    thinking = "low"           # off (the fastest) | low | high | max
    ask_first = false          # ask before each request goes to it
    max_steps = 20
    max_seconds = 180

    [speech]
    scribe_model = "scribe_v3_live"

    [ui]
    mode = "act"               # "show": say what would be done, and do nothing
    shortcut = "ctrl-opt-space"   # listen on / off
    hold = "ctrl-opt"          # hold these to talk ("none": off)
    text = "ctrl-opt-t"        # text mode

The file never holds a secret: a setting that looks like one is refused. API keys are in the macOS Keychain
(fastcu/keychain.py) or the environment. What the file holds that this version doesn't know or allow stays in it and is not
used. Every setting can be overridden for one run: FASTCU_HANDOFF_MODE=local, or --set handoff.mode=local.
"""
from __future__ import annotations

import os
import sys
import tomllib
from dataclasses import dataclass, field

ENV_PATH = "FASTCU_SETTINGS"
LOCAL, ONLINE = "local", "online"
VERCEL = "vercel"
PROVIDERS = (VERCEL,)
OFF = "off"
THINKING = (OFF, "low", "high", "max")
SCRIBE_MODEL = "scribe_v3_live"
ACT, SHOW = "act", "show"
SHORTCUT, HOLD, TEXT_SHORTCUT = "ctrl-opt-space", "ctrl-opt", "ctrl-opt-t"

# key -> (default, kind, check)
SCHEMA: dict[str, tuple] = {
    "handoff.mode": (ONLINE, str, (LOCAL, ONLINE)),
    "handoff.provider": (VERCEL, str, PROVIDERS),
    "handoff.thinking": ("low", str, THINKING),
    "handoff.max_steps": (20, int, (1, 200)),
    "handoff.max_seconds": (180, float, (5, 3600)),
    "handoff.ask_first": (False, bool, None),
    "speech.scribe_model": (SCRIBE_MODEL, str, None),
    "ui.mode": (ACT, str, (ACT, SHOW)),
    "ui.shortcut": (SHORTCUT, str, None),
    "ui.hold": (HOLD, str, None),
    "ui.text": (TEXT_SHORTCUT, str, None),
}
SECRET_WORDS = ("key", "secret", "token", "password", "credential")


class SettingsError(ValueError):
    """A settings file, variable or flag that is not valid (the message says which and why)."""


def env_name(key: str) -> str:
    return "FASTCU_" + key.replace(".", "_").upper()


def default_path(env=None) -> str:
    env = os.environ if env is None else env
    if env.get(ENV_PATH):
        return os.path.expanduser(env[ENV_PATH])
    base = env.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "fastcu", "settings.toml")


def parse_value(key: str, value, where: str):
    """A value for `key` from a file / variable / flag (strings are converted), checked against SCHEMA."""
    if key not in SCHEMA:
        if any(w in key.lower() for w in SECRET_WORDS):
            raise SettingsError(f"{where}: {key!r} looks like a secret; settings never hold secrets "
                                "(add keys in Settings > Accounts)")
        raise SettingsError(f"{where}: unknown setting {key!r} (known: {', '.join(SCHEMA)})")
    _, kind, check = SCHEMA[key]
    try:
        if kind is bool:
            if isinstance(value, str) and value.strip().lower() in ("true", "1", "yes", "on"):
                v = True
            elif isinstance(value, str) and value.strip().lower() in ("false", "0", "no", "off"):
                v = False
            elif isinstance(value, bool):
                v = value
            else:
                raise ValueError
        elif kind is int:
            if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
                raise ValueError
            v = int(value)
        elif kind is float:
            if isinstance(value, bool):
                raise ValueError
            v = float(value)
        else:
            if not isinstance(value, str):
                raise ValueError
            v = value.strip()
    except (TypeError, ValueError):
        raise SettingsError(f"{where}: {key} must be {kind.__name__}, got {value!r}") from None
    if isinstance(check, tuple) and kind is str and v not in check:
        raise SettingsError(f"{where}: {key} must be one of {', '.join(check)}, got {v!r}")
    if isinstance(check, tuple) and kind in (int, float) and not (check[0] <= v <= check[1]):
        raise SettingsError(f"{where}: {key} must be between {check[0]} and {check[1]}, got {v!r}")
    if key in ("speech.scribe_model", "ui.shortcut", "ui.text") and not v:
        raise SettingsError(f"{where}: {key} must not be empty")
    return v


def _flatten(d: dict, where: str, prefix: str = "") -> dict:
    out = {}
    for k, v in d.items():
        name = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(_flatten(v, where, name + "."))
        else:
            out[name] = v
    return out


def read_file(path: str, unknown: dict | None = None) -> dict:
    """The file's settings, flat and checked ({} when there is no file).
    A setting this version doesn't know, or a value it doesn't allow (another version wrote it), is left out and put in
    `unknown` instead of stopping the start; a secret-looking one is still refused."""
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "rb") as f:
            raw = tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise SettingsError(f"{path}: not valid TOML ({e})") from None
    out = {}
    for k, v in _flatten(raw, path).items():
        if k not in SCHEMA and not any(w in k.lower() for w in SECRET_WORDS):
            if unknown is not None:
                unknown[k] = v
            continue
        try:
            out[k] = parse_value(k, v, path)
        except SettingsError:
            if k not in SCHEMA or unknown is None:
                raise
            unknown[k] = v
    return out


@dataclass
class Settings:
    values: dict
    sources: dict                       # key -> "default" | "file" | "env" | "cli"
    path: str
    notes: list = field(default_factory=list)

    def __getitem__(self, key: str):
        return self.values[key]

    def get(self, key: str, default=None):
        return self.values.get(key, default)


def load(path: str | None = None, env=None, cli: dict | None = None) -> Settings:
    """defaults < file < environment < cli (a {key: value} dict, e.g. from `--set KEY=VALUE`)."""
    env = os.environ if env is None else env
    path = os.path.expanduser(path) if path else default_path(env)
    values = {k: spec[0] for k, spec in SCHEMA.items()}
    sources = {k: "default" for k in SCHEMA}
    unknown: dict = {}
    found = read_file(path, unknown)
    if "handoff.provider" not in found and unknown.keys() & {"handoff.provider", "handoff.model"}:
        found.pop("handoff.thinking", None)               # it was chosen for a model that is gone
    for k, v in found.items():
        values[k], sources[k] = v, "file"
    notes = [f"{path}: {k} = {unknown[k]!r} is not used by this version (left as it is)" for k in sorted(unknown)]
    for n in notes:
        print(f"settings: {n}", file=sys.stderr)
    for k in SCHEMA:
        if env.get(env_name(k)) not in (None, ""):
            values[k], sources[k] = parse_value(k, env[env_name(k)], f"${env_name(k)}"), "env"
    for k, v in (cli or {}).items():
        values[k], sources[k] = parse_value(k, v, "command line"), "cli"
    return Settings(values, sources, path, notes)


def parse_assignments(items: list[str]) -> dict:
    """["handoff.mode=online", ...] (the --set flag) -> {key: value as given}."""
    out = {}
    for it in items or []:
        if "=" not in it:
            raise SettingsError(f"--set {it!r}: expected KEY=VALUE")
        k, v = it.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def _toml_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, str):
        return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def dumps(values: dict) -> str:
    """Flat {key: value} -> TOML, one table per prefix (only the keys given)."""
    tables: dict[str, list[str]] = {}
    for k in sorted(values):
        t, name = k.rsplit(".", 1)
        tables.setdefault(t, []).append(f"{name} = {_toml_value(values[k])}")
    return "# fastcu settings (python -m fastcu.settings). Never put a secret here.\n" + "".join(
        f"\n[{t}]\n" + "\n".join(lines) + "\n" for t, lines in tables.items())


def set_values(changes: dict, path: str | None = None, env=None) -> str:
    """Write several settings at once. Every value is checked before anything is written. Returns the path."""
    path = os.path.expanduser(path) if path else default_path(env)
    checked = {k: parse_value(k, v, "set") for k, v in changes.items()}
    current = read_file(path, keep := {})
    current = {**keep, **current, **checked}            # other versions' settings stay in the file
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(dumps(current))
    os.replace(tmp, path)
    return path
