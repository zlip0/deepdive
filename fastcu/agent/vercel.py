"""Vercel AI Gateway (vercel.com/docs/ai-gateway, read 2026-12-25). Every request demands a host that keeps nothing (zero data
retention): without one it is refused instead of sent on.
"""
from __future__ import annotations

from .client import Client, ModelError

NO_CREDIT = "the Vercel account has no paid AI Gateway credit, which this model needs"


class VercelClient(Client):
    NAME, HOST, PREFIX = "Vercel", "ai-gateway.vercel.sh", "/v1"
    MODEL = "deepseek/deepseek-v4.1-flash-1214-ultrafast"
    WHY = {400: "Vercel did not accept the request", 401: "the Vercel key was refused", 402: NO_CREDIT, 403: NO_CREDIT,
           404: "Vercel doesn't have that model any more", 413: "Vercel did not accept the request",
           429: "Vercel is rate limiting this account; try again in a moment", 500: "Vercel had an internal error",
           502: "the model's host did not answer; try again in a moment", 503: "the model is overloaded; try again in a moment"}

    def check(self) -> None:
        """Is the key good, and is there credit? (A free request; the list of models needs no key.)"""
        left = self.send("GET", "/credits", None, 12.0).get("balance")
        try:
            empty = float(left) <= 0
        except (TypeError, ValueError):
            return
        if empty:
            raise ModelError(NO_CREDIT)

    def options(self, effort: str, most: int) -> dict:
        return {"max_tokens": most, "reasoning": {"effort": effort}, "providerOptions": {"gateway": {"zeroDataRetention": True}}}
