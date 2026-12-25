"""Runs OpenDive's pages in the web view the app uses (WKWebView), in a window that is never shown. Started by test_pages.py:
reads {"checks": [[page, start script, script, picture or null, dark], ...]} from stdin, writes what each script returned."""
import json
import os
import sys

import AppKit
import WebKit
from Foundation import NSURL, NSDate, NSRunLoop


def wait(done, seconds=10.0):
    end = NSDate.dateWithTimeIntervalSinceNow_(seconds)
    while not done():
        if end.timeIntervalSinceNow() < 0:
            raise TimeoutError
        NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.005))


def call(start):
    """start(done) -> what was passed to done."""
    got = []
    start(lambda value, error: got.append((value, error)))
    wait(lambda: got)
    value, error = got[0]
    if error is not None:
        info = error.userInfo() or {}
        raise RuntimeError(str(info.get("WKJavaScriptExceptionMessage") or error))
    return value


def check(page, before, script, picture, dark):
    cfg = WebKit.WKWebViewConfiguration.alloc().init()
    cfg.userContentController().addUserScript_(
        WebKit.WKUserScript.alloc().initWithSource_injectionTime_forMainFrameOnly_(before, 0, True))
    size = AppKit.NSMakeRect(0, 0, 760, 560)
    win = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(size, 0, 2, False)
    win.setReleasedWhenClosed_(False)
    win.setAppearance_(AppKit.NSAppearance.appearanceNamed_("NSAppearanceNameDarkAqua" if dark else "NSAppearanceNameAqua"))
    wv = WebKit.WKWebView.alloc().initWithFrame_configuration_(size, cfg)
    win.setContentView_(wv)
    url = NSURL.fileURLWithPath_(page)
    wv.loadFileURL_allowingReadAccessToURL_(url, NSURL.fileURLWithPath_(os.path.dirname(page)))
    wait(lambda: not wv.isLoading() and wv.URL() is not None)
    out = call(lambda f: wv.evaluateJavaScript_completionHandler_("(function () {" + script + "})()", f))
    if picture:
        NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.7))       # its animations end
        image = call(lambda f: wv.takeSnapshotWithConfiguration_completionHandler_(None, f))
        rep = AppKit.NSBitmapImageRep.imageRepWithData_(image.TIFFRepresentation())
        rep.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, {}).writeToFile_atomically_(picture, True)
    return out


if __name__ == "__main__":
    app = AppKit.NSApplication.sharedApplication()
    app.setActivationPolicy_(2)                            # no Dock icon, never in front
    results = []
    for c in json.load(sys.stdin)["checks"]:
        try:
            results.append({"ok": check(*c)})
        except Exception as e:                             # noqa: BLE001 - reported per check
            results.append({"error": f"{type(e).__name__}: {e}"})
    print(json.dumps(results))
