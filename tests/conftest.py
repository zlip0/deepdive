"""Every test runs with an in-memory secret store: nothing reads or writes the real Keychain or a secrets file."""
import pytest

from fastcu import keychain, settings


@pytest.fixture(autouse=True)
def _own_settings(monkeypatch, tmp_path_factory):
    """Never the settings of the person who runs the tests (theirs may name a cloud model)."""
    monkeypatch.setenv(settings.ENV_PATH, str(tmp_path_factory.getbasetemp() / "no-settings.toml"))


@pytest.fixture(autouse=True)
def _memory_secrets():
    keychain.set_store(keychain.MemoryStore())
    yield
    keychain.set_store(None)
