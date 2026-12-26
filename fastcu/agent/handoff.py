"""Where the reasoning model is asked, and whether it can be. (Its settings are called handoff.* in the settings file.)"""
from __future__ import annotations

import os

from .. import keychain as K
from ..settings import FIREWORKS, OFF, ONLINE, VERCEL, Settings
from .fireworks import FireworksClient
from .vercel import VercelClient

CLIENTS = {VERCEL: VercelClient, FIREWORKS: FireworksClient}
KEYS = {VERCEL: K.VERCEL_KEY, FIREWORKS: K.FIREWORKS_KEY}


def make_client(provider: str, env=None, thinking: str = OFF):
    return CLIENTS[provider](lambda: K.key(KEYS[provider], env)[0] or "", thinking)


class Handoff:
    def __init__(self, settings: Settings | dict, *, env=None, factory=make_client):
        self.values = dict(settings.values if isinstance(settings, Settings) else settings)
        self.env = os.environ if env is None else env
        self.factory, self.client = factory, None

    @property
    def on(self) -> bool:
        return self.values.get("handoff.mode") == ONLINE

    @property
    def provider(self) -> str:
        return self.values["handoff.provider"]

    def name(self) -> str:
        return CLIENTS[self.provider].NAME

    def available(self) -> tuple[bool, str]:
        """(can it be used, plain reason when not). Looks for a key; asks nothing online."""
        if not self.on:
            return False, "It is off. Turn it on in Settings > Models."
        if not K.key(KEYS[self.provider], self.env)[0]:
            return False, f"Add your {self.name()} key in Settings > Accounts."
        return True, ""

    def status(self) -> dict:
        ok, why = self.available()
        return {"on": self.on, "available": ok, "why": why, "name": self.name(), "model": CLIENTS[self.provider].MODEL}

    def reconfigure(self, values: dict) -> dict:
        """New settings from the Settings window. The next request uses them."""
        self.values.update({k: v for k, v in values.items() if k.startswith("handoff.")})
        self.client = None
        return self.status()

    def _client(self):
        if self.client is None:
            self.client = self.factory(self.provider, self.env, self.values.get("handoff.thinking", OFF))
        return self.client

    @property
    def used(self) -> dict | None:
        """What the last answer took, for the log."""
        return getattr(self.client, "used", None)

    def warm(self) -> None:
        if self.available()[0]:
            self._client().warm()

    @property
    def thinks(self) -> bool:
        return self.values.get("handoff.thinking", OFF) != OFF

    def complete(self, system: str, user: str, image=None, quick: bool = False) -> str:
        """The model's answer, or ModelError. As Client.complete."""
        return self._client().complete(system, user, image, quick)
