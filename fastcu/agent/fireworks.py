"""Fireworks, the host that runs the model for Vercel too, asked directly (docs.fireworks.ai, read 2026-12-26). It says it stores no
prompts or answers of open models unless told to; its cache holds a prompt in memory for minutes, at most hours.
"""
from __future__ import annotations

from .client import Client

NO_CREDIT = "the Fireworks account has no credit left, or is suspended"


class FireworksClient(Client):
    NAME, HOST, PREFIX = "Fireworks", "api.fireworks.ai", "/inference/v1"
    MODEL = "accounts/fireworks/routers/deepseek-v4p1-flash-1214-ultrafast"
    WHY = {400: "Fireworks did not accept the request", 401: "the Fireworks key was refused", 402: NO_CREDIT, 403: "the Fireworks key was refused",
           404: "Fireworks doesn't have that model any more, or not for this account", 412: NO_CREDIT, 413: "Fireworks did not accept the request",
           429: "Fireworks is rate limiting this account; try again in a moment", 500: "Fireworks had an internal error",
           502: "Fireworks did not answer; try again in a moment", 503: "the model is overloaded; try again in a moment",
           504: "Fireworks did not answer; try again in a moment"}

    def check(self) -> None:
        """Is the key good? (A free request; it does not tell whether there is credit.)"""
        self.send("GET", "/models", None, 12.0)

    def usage(self, out: dict, thinking: str) -> dict:
        """Also how long it took by Fireworks' own clock, for the log."""
        used = super().usage(out, thinking)
        told = out.get("perf_metrics")
        for name, key in (("host_ms", "server-processing-time"), ("host_first_ms", "server-time-to-first-token")):
            try:
                used[name] = round(1000 * float(told[key]), 1)
            except (KeyError, TypeError, ValueError):
                pass                                 # it tells less, or nothing: the answer counts all the same
        return used | ({"host": "fireworks"} if "host_ms" in used else {})

    def options(self, effort: str, most: int) -> dict:
        return {"max_tokens": most, "reasoning_effort": effort, "perf_metrics_in_response": True}
