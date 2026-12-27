"""Pictures of the screen for the models, made in memory and never written to disk or to the trace.

The whole display the front window is on, as the person sees it, without DeepDive's own windows. It needs the Screen
Recording permission and never asks for it.
"""
from __future__ import annotations

import io
import os
import time
from dataclasses import dataclass

MIN_SIDE, QUALITY = 280, 80
SCREEN_SIDE = 1280        # pixels on the longer side: a third fewer tokens than 1568, and text of 11 points is read as well
                          # (with BICUBIC and this quality; at 1120 it is not. Measured on 26 December 2026)
PRIOR_SIDE, PRIOR_QUALITY = 640, 70   # the "before" comparison picture only shows what changed (~4x fewer tokens/bytes)
STEP_PX = 3               # the screen is compared at every 3rd pixel
SMALL = 16                # more points than this differ: something small happened, such as a typed word or a tick in a box
                          # (a word of 7 letters: 35, a box: 20; a caret: 6, the clock's next minute: at most 14)
PANE, PANE_MOVED = (300.0, 400.0), 0.3   # around the pointer (points), this share of the lines differs: it scrolled
MOVED = 0.002             # this share of them differs: something happened (a caret or a clock is less)


@dataclass
class Picture:
    jpeg: bytes
    size: tuple                       # pixels (width, height)
    frame: tuple                      # the window in screen points (x, y, width, height)
    ms: float = 0.0
    _thumb: bytes | None = None

    def thumb(self) -> bytes:
        """A smaller copy of this picture for use as the `before` comparison image (~640 px, ~4x fewer tokens)."""
        if self._thumb is None:
            self._thumb = shrink(self.jpeg)
        return self._thumb


def shrink(jpeg: bytes, max_side: int = PRIOR_SIDE, quality: int = PRIOR_QUALITY) -> bytes:
    """Downscale an encoded image to at most `max_side` on its longer side; returns `jpeg` unchanged if small or not an image."""
    if not jpeg:
        return jpeg
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(jpeg))
        w, h = im.size
        k = max_side / max(w, h)
        if k >= 1:
            return jpeg
        im = im.resize((max(1, round(w * k)), max(1, round(h * k))), Image.Resampling.BILINEAR)
        out = io.BytesIO()
        im.save(out, "JPEG", quality=quality)
        return out.getvalue()
    except Exception:                          # noqa: BLE001 - fake bytes in tests pass through untouched
        return jpeg


def encode(px, max_side: int = SCREEN_SIDE, quality: int = QUALITY) -> tuple[bytes, tuple] | None:
    """(JPEG, its size) of a (height, width, 4) array of B, G, R, A bytes; None when it is too small or thin."""
    import numpy as np
    from PIL import Image
    h, w = px.shape[:2]
    if w < 8 or h < 8:
        return None
    buf = px if px.flags.c_contiguous else np.ascontiguousarray(px)
    im = Image.frombuffer("RGB", (w, h), memoryview(buf), "raw", "BGRX", 0, 1)
    k = max_side / max(w, h)
    if k < 1:
        im = im.resize((max(1, round(w * k)), max(1, round(h * k))), Image.Resampling.BICUBIC)
    if min(im.size) < MIN_SIDE:
        return None
    out = io.BytesIO()
    im.save(out, "JPEG", quality=quality)
    return out.getvalue(), im.size


class Display:
    """Pictures of the display the front window is on, as the person sees it, without DeepDive's own windows."""

    def __init__(self, quartz=None, side: int = SCREEN_SIDE, clock=time.monotonic, sleep=time.sleep):
        if quartz is None:
            import Quartz as quartz
        self.Q, self.side, self.clock, self.sleep = quartz, side, clock, sleep
        self.seen = None                             # the display the last sample was of

    def allowed(self) -> bool:
        """Is Screen Recording on for DeepDive? (Asks nothing.)"""
        try:
            return bool(self.Q.CGPreflightScreenCaptureAccess())
        except AttributeError:
            return False

    def _pixels(self, image):
        """The image as a (height, width, 4) array of B, G, R, A bytes."""
        import numpy as np
        Q = self.Q
        w, h, row = Q.CGImageGetWidth(image), Q.CGImageGetHeight(image), Q.CGImageGetBytesPerRow(image)
        data = Q.CGDataProviderCopyData(Q.CGImageGetDataProvider(image))
        return np.frombuffer(bytes(data), np.uint8)[: h * row].reshape(h, row)[:, : w * 4].reshape(h, w, 4)

    def _windows(self):
        Q = self.Q
        return Q.CGWindowListCopyWindowInfo(Q.kCGWindowListOptionOnScreenOnly, Q.kCGNullWindowID) or []

    def _bounds(self, pid, windows) -> tuple:
        """The frame of the display that holds the middle of the app's front window; else the main display's."""
        Q = self.Q
        for w in windows:                            # front to back
            b = w.get(Q.kCGWindowBounds) or {}
            if pid and w.get(Q.kCGWindowOwnerPID) == pid and w.get(Q.kCGWindowLayer, 0) == 0 and b.get("Height", 0) > 50:
                at = (float(b["X"]) + float(b["Width"]) / 2, float(b["Y"]) + float(b["Height"]) / 2)
                err, ids, n = Q.CGGetDisplaysWithPoint(at, 1, None, None)
                if err == 0 and n:
                    return self._frame(ids[0])
                break
        return self._frame(Q.CGMainDisplayID())

    def _frame(self, display) -> tuple:
        b = self.Q.CGDisplayBounds(display)
        return float(b.origin.x), float(b.origin.y), float(b.size.width), float(b.size.height)

    def grab(self, pid=None, sharp: bool = True):
        """(pixels, the display's frame) or None."""
        Q = self.Q
        windows = self._windows()
        frame = self._bounds(pid, windows)
        mine = [w for w in windows if w.get(Q.kCGWindowOwnerPID) == os.getpid()]
        opts = Q.kCGWindowImageBestResolution if sharp else Q.kCGWindowImageNominalResolution
        rect, image = Q.CGRectMake(*frame), None
        if mine:
            ids = [int(w[Q.kCGWindowNumber]) for w in windows if w.get(Q.kCGWindowOwnerPID) != os.getpid()]
            image = Q.CGWindowListCreateImageFromArray(rect, ids, opts)
        if image is None:
            image = Q.CGWindowListCreateImage(rect, Q.kCGWindowListOptionOnScreenOnly, Q.kCGNullWindowID, opts)
        return None if image is None else (self._pixels(image), frame)

    def take(self, pid=None) -> Picture | None:
        t = time.perf_counter()
        got = self.grab(pid)
        made = encode(got[0], self.side) if got is not None else None
        return None if made is None else Picture(made[0], made[1], got[1], round((time.perf_counter() - t) * 1000, 1))

    def place(self, pid=None) -> Picture:
        """Only which display it is and where: a Picture without a picture."""
        return Picture(b"", (0, 0), self._bounds(pid, self._windows()))

    def sample(self, pid=None):
        """A coarse copy of the screen, to tell whether it changed."""
        got = self.grab(pid, sharp=False)
        self.seen = got[1] if got is not None else None
        return None if got is None else got[0][::STEP_PX, ::STEP_PX, :3].astype("int16")

    @staticmethod
    def _points(a, b):
        return abs(a - b).max(axis=2) > 24

    @classmethod
    def differ(cls, a, b) -> bool:
        """A good part of the screen is another one: a page, a window, a menu."""
        if a is None or b is None or a.shape != b.shape:
            return True
        return float(cls._points(a, b).mean()) > MOVED

    @classmethod
    def touched(cls, a, b) -> bool:
        """Anything at all is different, more than a blinking caret or the clock."""
        if a is None or b is None or a.shape != b.shape:
            return True
        return int(cls._points(a, b).sum()) > SMALL

    def scrolled(self, a, b, at) -> bool:
        """Did what is around this point move? A row that only lights up under the pointer is not that."""
        if a is None or b is None or a.shape != b.shape or self.seen is None:
            return True
        (x, y, w, h), (high, wide) = self.seen, a.shape[:2]
        l, r = (int(min(max((v - x) / w, 0), 1) * wide) for v in (at[0] - PANE[0] / 2, at[0] + PANE[0] / 2))
        t, u = (int(min(max((v - y) / h, 0), 1) * high) for v in (at[1] - PANE[1] / 2, at[1] + PANE[1] / 2))
        lines = self._points(a[t:u, l:r], b[t:u, l:r]).any(axis=1)
        return float(lines.mean()) > PANE_MOVED if lines.size else True

    def settle(self, before, pid=None, start: float = 0.8, most: float = 2.0, stop=lambda: False, small: bool = False) -> bool:
        """Wait until the screen changed (at most `start` seconds) and then stands still (at most `most`). Did it change?
        A small change also counts, but the whole of `start` is waited for: a page may still be on its way.
        small: such a change is all that is expected, so it ends the wait like any other."""
        t0, last, changed, now = self.clock(), None, False, None
        while not stop():
            self.sleep(0.05)
            now = self.sample(pid)
            changed = changed or self.differ(before, now) or small and last is not None and self.touched(before, now) and not self.touched(last, now)
            if changed and last is not None and not self.differ(last, now):
                return True
            last = now
            if self.clock() - t0 > (most if changed else start):
                break
        return changed or (now is not None and self.touched(before, now))
