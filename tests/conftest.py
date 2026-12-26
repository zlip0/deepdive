"""Every test runs with an in-memory secret store: nothing reads or writes the real Keychain or a secrets file. And none can press a
key, click, or open anything on the Mac it runs on, also when a thread outlives its test and the made-up Mac of fake_macos with it."""
import os
import subprocess

import pytest

from fastcu import keychain, settings

ESCAPED: list[str] = []                    # what would have reached the real Mac


def _refuse(name):
    def refused(*a, **k):
        ESCAPED.append(name)
        raise RuntimeError(f"a test tried to reach the real Mac: {name}")
    return refused


def _guard() -> None:
    """The real modules are loaded here, once: an import that ends late would take the place of the made-up ones."""
    try:
        import AppKit  # noqa: F401
        import ApplicationServices
        import Quartz
    except ImportError:                    # not on a Mac
        return
    for mod, names in ((Quartz, ("CGEventPost", "CGEventPostToPid", "CGWarpMouseCursorPosition")),
                       (ApplicationServices, ("CGEventPost", "CGEventPostToPid", "AXUIElementPerformAction", "AXUIElementSetAttributeValue"))):
        for name in names:
            setattr(mod, name, _refuse(name))

    class Popen(subprocess.Popen):
        def __init__(self, args, *a, **k):
            tool = os.path.basename(str(args if isinstance(args, (str, bytes)) else args[0]))
            if tool in ("open", "osascript"):
                _refuse(tool)()
            super().__init__(args, *a, **k)
    subprocess.Popen = Popen


_guard()


@pytest.fixture(autouse=True)
def _nothing_escapes():
    ESCAPED.clear()
    yield
    assert ESCAPED == []


@pytest.fixture(autouse=True)
def _own_settings(monkeypatch, tmp_path_factory):
    """Never the settings of the person who runs the tests (theirs may name a cloud model)."""
    monkeypatch.setenv(settings.ENV_PATH, str(tmp_path_factory.getbasetemp() / "no-settings.toml"))


@pytest.fixture(autouse=True)
def _memory_secrets():
    keychain.set_store(keychain.MemoryStore())
    yield
    keychain.set_store(None)
