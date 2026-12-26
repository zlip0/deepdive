"""DeepDive.app (packaging/macos): the app entry point, where it keeps its files, and the bundle's settings."""
import os
import plistlib
import re
import sys
import tomllib

import pytest

import deepdive
from deepdive import app as A
from deepdive import permissions as PP

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAC = os.path.join(REPO, "packaging", "macos")


def _config() -> dict[str, str]:
    """The defaults in packaging/macos/config.sh (`: "${NAME:=value}"` lines)."""
    with open(os.path.join(MAC, "config.sh")) as f:
        return dict(re.findall(r':\s*"\$\{(\w+):=([^}]*)\}"', f.read()))


def test_the_version_is_the_same_in_the_package_and_pyproject():
    with open(os.path.join(REPO, "pyproject.toml"), "rb") as f:
        assert tomllib.load(f)["project"]["version"] == deepdive.__version__


def test_info_plist_is_valid_and_asks_for_what_deepdive_uses():
    cfg = _config()
    with open(os.path.join(MAC, "Info.plist.in")) as f:
        text = f.read()
    assert set(re.findall(r"@(\w+)@", text)) == {"BUNDLE_ID", "VERSION", "BUILD", "MIN_MACOS"}   # what build.sh fills
    filled = (text.replace("@BUNDLE_ID@", cfg["DEEPDIVE_BUNDLE_ID"]).replace("@VERSION@", deepdive.__version__)
              .replace("@BUILD@", "7").replace("@MIN_MACOS@", cfg["DEEPDIVE_MIN_MACOS"]))
    p = plistlib.loads(filled.encode())
    assert p["CFBundleExecutable"] == "DeepDive" and p["CFBundleIconFile"] == "DeepDive"   # MacOS/DeepDive, DeepDive.icns
    assert p["CFBundleIdentifier"] == "com.zlip0.deepdive"
    assert p["LSUIElement"] is True                    # a menu-bar app, like the interface's accessory policy
    assert p["NSMicrophoneUsageDescription"] and "NSAppleEventsUsageDescription" not in p     # it drives no app by Apple events
    assert p["LSMinimumSystemVersion"] == "14.0"


def test_entitlements_allow_the_microphone_but_no_apple_events_and_no_sandbox():
    with open(os.path.join(MAC, "entitlements.plist"), "rb") as f:
        e = plistlib.load(f)
    assert e["com.apple.security.device.audio-input"] and "com.apple.security.automation.apple-events" not in e
    assert "com.apple.security.app-sandbox" not in e   # Accessibility control of other apps needs no sandbox


def test_the_app_pins_every_requirement_and_leaves_the_test_tools_out():
    def names(path):
        with open(path) as f:
            return {re.split(r"[<>=!~\[ ;]", line.strip())[0].lower().replace("_", "-")
                    for line in f if line.strip() and not line.startswith(("#", "-"))}
    with open(os.path.join(MAC, "requirements-app.txt")) as f:
        pinned = {m.group(1).lower(): m.group(2) for m in re.finditer(r"^([\w.-]+)==(\S+)", f.read(), re.M)}
    wanted = names(os.path.join(REPO, "requirements.txt")) - {"pytest"}
    assert wanted <= set(pinned), wanted - set(pinned)
    assert "pytest" not in pinned and not {"torch", "transformers", "anthropic", "boto3"} & set(pinned)


def test_the_bundled_python_is_pinned_by_sha256():
    cfg = _config()
    assert re.fullmatch(r"[0-9a-f]{64}", cfg["PBS_SHA256"]) and re.fullmatch(r"3\.\d+\.\d+", cfg["PBS_PYTHON"])


def test_the_data_folder_and_log_default_to_the_mac_places_and_follow_the_environment(tmp_path):
    home = os.path.expanduser("~")
    assert A.data_dir({}) == os.path.join(home, "Library", "Application Support", "DeepDive")
    assert A.log_path({}) == os.path.join(home, "Library", "Logs", "DeepDive", "deepdive.log")
    assert A.data_dir({"FASTCU_HOME": str(tmp_path)}) == str(tmp_path)
    assert A.log_path({"DEEPDIVE_LOG": str(tmp_path / "x.log")}) == str(tmp_path / "x.log")


def test_the_app_works_in_its_own_folder(tmp_path, monkeypatch):
    monkeypatch.chdir(REPO)
    env = {"FASTCU_HOME": str(tmp_path / "data")}
    assert A.prepare(env) == str(tmp_path / "data") and os.path.samefile(os.getcwd(), tmp_path / "data")
    pytest.importorskip("certifi")
    assert os.path.isfile(env["SSL_CERT_FILE"])


def test_the_log_keeps_its_last_lines_and_rotates(tmp_path):
    path = str(tmp_path / "logs" / "deepdive.log")
    log = A.TailLog(path, keep=3)
    log.write("one\ntwo\n")
    log.write("three\nfour\nfi")
    assert log.tail() == ["two", "three", "four", "fi"]      # 3 whole lines + the unfinished one
    log.write("ve\n")
    assert log.tail() == ["three", "four", "five"]
    log.flush()
    assert open(path).read() == "one\ntwo\nthree\nfour\nfive\n"
    A.TailLog(path, max_bytes=10)                       # over the limit: the old log moves aside
    assert os.path.exists(path + ".1") and os.path.getsize(path) == 0


def test_why_not_started_names_the_known_causes():
    from fastcu.live.__main__ import NEEDS_ACCESSIBILITY
    assert "Accessibility" in A.why_not_started([NEEDS_ACCESSIBILITY + ". Turn on DeepDive"])
    assert "microphone" in A.why_not_started(["voice: no input device"])
    wall = ["Traceback (most recent call last):", '  File "x.py", line 1', "FileNotFoundError: x.json"]
    assert A.why_not_started(wall) == A.why_not_started([]) == "Something went wrong while starting. Try opening it again."


@pytest.fixture
def app_env(tmp_path, monkeypatch):
    monkeypatch.chdir(REPO)
    monkeypatch.setenv("FASTCU_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("DEEPDIVE_LOG", str(tmp_path / "deepdive.log"))
    monkeypatch.delenv("DEEPDIVE_NO_DIALOGS", raising=False)
    alerts = []
    monkeypatch.setattr(A, "alert", lambda title, text, critical=False, buttons=("OK",):
                        alerts.append((title, text, critical)) and 0)
    monkeypatch.setattr(A, "permissions_ok", lambda args: True)
    return tmp_path, alerts


def test_main_runs_deepdive_with_the_arguments_and_says_why_it_stopped(app_env, monkeypatch):
    tmp_path, alerts = app_env
    import deepdive.__main__ as M
    seen = []

    def run(args):
        seen.append(args)
        print("voice: no input device", file=sys.stderr)
        return 2
    monkeypatch.setattr(M, "run", run)
    monkeypatch.setattr(sys, "stdout", sys.stdout)                   # main() replaces both: put them back after
    monkeypatch.setattr(sys, "stderr", open(os.devnull, "w"))        # not a terminal: output goes to the log
    assert A.main(["-psn_0_42", "--no-voice"]) == 2
    assert seen == [["--no-voice"]]
    assert alerts[-1][0] == "DeepDive couldn't start" and "microphone" in alerts[-1][1] and alerts[-1][2]
    assert "no input device" in open(tmp_path / "deepdive.log").read()
    alerts.clear()
    monkeypatch.setattr(M, "run", lambda args: 0)
    assert A.main([]) == 0 and alerts == []                          # it started: no dialog
    monkeypatch.setattr(M, "run", lambda args: 3)
    monkeypatch.setenv("DEEPDIVE_NO_DIALOGS", "1")
    assert A.main([]) == 3 and alerts == []                          # scripted check: no dialog


def test_main_waits_for_permissions_and_starts_again_when_accessibility_is_off(app_env, monkeypatch):
    tmp_path, alerts = app_env
    import deepdive.__main__ as M
    monkeypatch.setattr(sys, "stdout", sys.stdout)
    monkeypatch.setattr(sys, "stderr", open(os.devnull, "w"))
    asked = []
    monkeypatch.setattr(A, "permissions_ok", lambda args: asked.append(args) or False)
    monkeypatch.setattr(M, "run", lambda args: pytest.fail("quit in the permissions window: DeepDive must not start"))
    assert A.main([]) == 0
    runs = []

    def run(args):
        runs.append(args)
        if len(runs) == 1:                                           # switched off between the window and the start
            print(A.NEEDS_ACCESSIBILITY, file=sys.stderr)
            return 2
        return 0
    monkeypatch.setattr(A, "permissions_ok", lambda args: True)
    monkeypatch.setattr(M, "run", run)
    assert A.main([]) == 0 and len(runs) == 2 and alerts == []       # the window again, then a second start


def test_permissions_asked_for_follow_the_voice_flags():
    assert PP.needed([]) == [PP.ACCESSIBILITY, PP.MICROPHONE, PP.SCREEN]
    assert PP.needed(["--no-voice"]) == PP.needed(["--voice-file", "x.wav"]) == [PP.ACCESSIBILITY, PP.SCREEN]
    assert PP.title(2) == "DeepDive needs two permissions" and PP.title(1) == "DeepDive needs one permission"
    assert PP.ACCESSIBILITY.url.endswith("?Privacy_Accessibility") and PP.MICROPHONE.url.endswith("?Privacy_Microphone")
    assert PP.SCREEN.url.endswith("?Privacy_ScreenCapture")
    assert all(len(p.why) <= 48 for p in (PP.ACCESSIBILITY, PP.MICROPHONE, PP.SCREEN))   # one short line each


def test_help_prints_and_exits_without_windows(app_env, monkeypatch, capsys):
    tmp_path, alerts = app_env
    monkeypatch.setattr(A, "permissions_ok", lambda args: pytest.fail("--help must not show the permissions window"))
    with pytest.raises(SystemExit) as e:
        A.main(["--help"])
    assert e.value.code == 0 and alerts == []
    assert "DeepDive" in capsys.readouterr().out
    assert not os.path.exists(tmp_path / "data")                    # nothing written either


def test_every_objective_c_class_has_its_own_name():
    """Objective-C class names are global in the process: two windows defining `_Target` made the second fail to
    load in the app (12-16), and the start fell back to the old text error. PyObjC can't run here, so read the code."""
    names = []
    from pathlib import Path
    root = Path(REPO)
    for f in sorted((root / "deepdive").glob("*.py")) + sorted((root / "fastcu").rglob("*.py")):
        names += re.findall(r"^class (\w+)\((?:Foundation|AppKit|objc)\.NS\w+\)", f.read_text(), re.M)
    assert len(names) == len(set(names)), sorted(n for n in names if names.count(n) > 1)
    assert "DeepDivePermissionsTarget" in names


def test_the_menu_bar_shows_the_logo():
    """The menu-bar item uses DeepDive's manta ray (a template image), shipped next to the app icon."""
    from pathlib import Path
    root = Path(REPO)
    assert (root / "assets/icon/MenuBarIconTemplate.png").is_file() and (root / "assets/icon/MenuBarIconTemplate@2x.png").is_file()
    assert "MenuBarIconTemplate" in (root / "packaging/macos/build.sh").read_text()
    assert "MenuBarIconTemplate.png" in (root / "fastcu/ui/mac.py").read_text()


def test_opening_the_app_again_shows_settings():
    src = open(os.path.join(REPO, "fastcu", "ui", "mac.py")).read()
    assert "applicationShouldHandleReopen_hasVisibleWindows_" in src


def test_everything_the_app_starts_is_in_the_folders_it_ships():
    """build.sh copies fastcu/ and deepdive/: nothing may import from elsewhere in the repository."""
    import ast
    from pathlib import Path
    ours = {"tests", "scripts", "packaging", "assets"}
    for f in [*Path(REPO, "fastcu").rglob("*.py"), *Path(REPO, "deepdive").rglob("*.py")]:
        for n in ast.walk(ast.parse(f.read_text())):
            names = [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module or ""] if isinstance(n, ast.ImportFrom) else []
            assert not {x.split(".")[0] for x in names} & ours, f
