"""fastcu.settings: defaults < file < environment < flags; the file never holds a secret."""
import os

import pytest

from fastcu import settings as S


def write(p, text):
    p.write_text(text, encoding="utf-8")
    return str(p)


def test_defaults(tmp_path):
    s = S.load(str(tmp_path / "none.toml"), env={})
    assert (s["handoff.mode"], s["handoff.provider"]) == ("online", "vercel")
    assert s["handoff.thinking"] == "low" and s["handoff.max_steps"] == 20 and s["handoff.max_seconds"] == 180.0
    assert s["speech.scribe_model"] == "scribe_v3_live"
    assert (s["ui.mode"], s["ui.shortcut"], s["ui.hold"]) == ("act", "ctrl-opt-space", "ctrl-opt")
    assert set(s.sources.values()) == {"default"}


def test_precedence_defaults_file_env_cli(tmp_path):
    f = write(tmp_path / "s.toml", '[handoff]\nmode = "online"\nmax_steps = 5\nmax_seconds = 60\nthinking = "off"\n')
    env = {"FASTCU_HANDOFF_MAX_STEPS": "7", "FASTCU_HANDOFF_THINKING": "high"}
    s = S.load(f, env=env, cli={"handoff.thinking": "max"})
    assert s["handoff.mode"] == "online" and s.sources["handoff.mode"] == "file"
    assert s["handoff.max_steps"] == 7 and s.sources["handoff.max_steps"] == "env"
    assert s["handoff.thinking"] == "max" and s.sources["handoff.thinking"] == "cli"
    assert s["handoff.max_seconds"] == 60.0 and isinstance(s["handoff.max_seconds"], float)
    assert s["handoff.provider"] == "vercel" and s.sources["handoff.provider"] == "default"


def test_path_from_environment_and_xdg(tmp_path):
    f = write(tmp_path / "x.toml", '[handoff]\nmode = "online"\n')
    assert S.default_path({"FASTCU_SETTINGS": f}) == f
    assert S.load(env={"FASTCU_SETTINGS": f})["handoff.mode"] == "online"
    assert S.default_path({"XDG_CONFIG_HOME": str(tmp_path)}) == str(tmp_path / "fastcu" / "settings.toml")
    assert S.default_path({}).endswith(os.path.join(".config", "fastcu", "settings.toml"))


@pytest.mark.parametrize("text, msg", [
    ('[handoff]\napi_key = "sk-not-a-real-key"\n', "looks like a secret"),
    ('[handoff\n', "not valid TOML"),
])
def test_bad_files_are_refused(tmp_path, text, msg):
    with pytest.raises(S.SettingsError, match=msg):
        S.load(write(tmp_path / "s.toml", text), env={})


@pytest.mark.parametrize("line", ['mode = "cloud"', "max_steps = 0", 'max_steps = "many"'])
def test_a_value_that_makes_no_sense_never_stops_the_start(tmp_path, line, capsys):
    s = S.load(write(tmp_path / "s.toml", f"[handoff]\n{line}\n"), env={})
    assert s.values == S.load(str(tmp_path / "none.toml"), env={}).values and len(s.notes) == 1


@pytest.mark.parametrize("change, why", [({"handoff.mode": "cloud"}, "must be one of"), ({"handoff.max_steps": 0}, "between"),
                                         ({"handoff.max_steps": "many"}, "must be int"), ({"ui.shortcut": " "}, "must not be empty"),
                                         ({"nope": 1}, "unknown setting")])
def test_what_is_written_is_checked(tmp_path, change, why):
    with pytest.raises(S.SettingsError, match=why):
        S.set_values(change, str(tmp_path / "s.toml"))
    assert not (tmp_path / "s.toml").exists()


def test_secret_never_echoed(tmp_path):
    secret = "sk-ant-THIS-MUST-NOT-APPEAR"
    with pytest.raises(S.SettingsError) as e:
        S.load(write(tmp_path / "s.toml", f'[handoff]\ntoken = "{secret}"\n'), env={})
    assert secret not in str(e.value)


def test_bad_env_and_cli(tmp_path):
    with pytest.raises(S.SettingsError, match="FASTCU_HANDOFF_MODE"):
        S.load(str(tmp_path / "n.toml"), env={"FASTCU_HANDOFF_MODE": "sometimes"})
    with pytest.raises(S.SettingsError, match="KEY=VALUE"):
        S.parse_assignments(["handoff.mode"])
    assert S.parse_assignments(["handoff.mode=online", " handoff.max_steps = 3"]) == \
        {"handoff.mode": "online", "handoff.max_steps": "3"}


def test_writing_keeps_the_other_settings_and_checks_everything_first(tmp_path):
    f = str(tmp_path / "d" / "s.toml")
    S.set_values({"handoff.mode": "local"}, f)
    S.set_values({"handoff.max_seconds": "90", "ui.hold": "none"}, f)
    s = S.load(f, env={})
    assert (s["handoff.mode"], s["handoff.max_seconds"], s["ui.hold"]) == ("local", 90.0, "none")
    before = open(f).read()
    for bad in ({"handoff.mode": "online", "handoff.secret_key": "x"}, {"ui.hold": "none", "handoff.max_steps": 0}):
        with pytest.raises(S.SettingsError):
            S.set_values(bad, f)
    assert open(f).read() == before


def test_a_thinking_level_chosen_for_a_model_that_is_gone_does_not_count(tmp_path, capsys):
    f = write(tmp_path / "s.toml", '[handoff]\nprovider = "deepseek"\nmodel = "deepseek-flash"\nthinking = "off"\n')
    s = S.load(f, env={})
    assert (s["handoff.provider"], s["handoff.thinking"]) == ("vercel", "low") and 'thinking = "off"' in open(f).read()
    S.set_values({"handoff.provider": "vercel", "handoff.thinking": "off"}, f)
    assert S.load(f, env={})["handoff.thinking"] == "off"


def test_a_file_of_the_app_before_the_overhaul_still_opens(tmp_path, capsys):
    """Its providers, speech model and memory are gone: those lines are left alone and the defaults count."""
    f = write(tmp_path / "s.toml", '[handoff]\nprovider = "anthropic"\nmodel = "claude-opus-5-5"\nmode = "online"\n'
              '[speech]\nmodel = "parakeet"\n[ui]\nwelcomed = true\ntype_shortcut = "ctrl-opt-t"\n')
    s = S.load(f, env={})
    assert (s["handoff.provider"], s["handoff.thinking"]) == ("vercel", "low") and len(s.notes) == 5
    S.set_values({"ui.hold": "none"}, f, env={})
    assert 'model = "parakeet"' in open(f).read() and "welcomed = true" in open(f).read()


def test_a_file_that_still_has_venice_and_jev_opens(tmp_path, capsys):
    f = write(tmp_path / "s.toml", '[handoff]\nprovider = "venice"\nthinking = "high"\n[actions]\nuse_jev = true\njev_model = "jev-latest"\n')
    s = S.load(f, env={})
    assert (s["handoff.provider"], s["handoff.thinking"]) == ("vercel", "low") and "actions.use_jev" not in s.values


def test_settings_of_another_version_are_left_alone(tmp_path, capsys):
    """The app and a development copy share the file: a key this version doesn't know must not stop the start
    (seen 12-17: actions.model from a newer branch), and writing a setting keeps it in the file."""
    f = write(tmp_path / "s.toml", '[future]\nthing = "x"\n[handoff]\nmode = "online"\n')
    st = S.load(f, env={})
    assert st["handoff.mode"] == "online" and "future.thing" not in st.values
    assert any("future.thing" in n for n in st.notes) and "future.thing" in capsys.readouterr().err
    S.set_values({"handoff.mode": "local"}, f, env={})
    text = open(f).read()
    assert 'thing = "x"' in text and 'mode = "local"' in text
