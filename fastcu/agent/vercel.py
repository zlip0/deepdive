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

    def usage(self, out: dict, thinking: str) -> dict:
        """Also what Vercel tells of the way (docs: observability-and-spend/response-metadata), for the log: its host, how long that
        took by Vercel's clock, and how long after the question left this Mac it began (as exact as the two clocks agree)."""
        used = super().usage(out, thinking)
        try:
            tries = [t for m in out["choices"][0]["message"]["provider_metadata"]["gateway"]["routing"]["modelAttempts"] for t in m["providerAttempts"]]
            last = tries[-1]
            used |= {"host": str(last["provider"]), "host_tries": len(tries), "host_ms": round(last["endTime"] - last["startTime"], 1)}
            used["to_host_ms"] = round(last["startTime"] - 1000 * out["_timing"]["sent_at"], 1)
        except (KeyError, IndexError, TypeError, AttributeError):
            pass                                     # it tells less, or nothing: the answer counts all the same
        return used

    def options(self, effort: str, most: int) -> dict:
        return {"max_tokens": most, "reasoning": {"effort": effort}, "providerOptions": {"gateway": {"zeroDataRetention": True}}}
