"""Start OpenDive.

  python -m opendive                       the app: microphone and interface (the same as --ui --voice here)
  python -m fastcu.live < commands.txt     one command per line; says what it would do and does nothing
  python -m fastcu.live --execute          the same, and does it
  python -m fastcu.live --voice-file x.wav --execute      a recording instead of the microphone

Keys are entered in the interface (Settings > Accounts) or come from the environment: AI_GATEWAY_API_KEY (Vercel, for
DeepSeek) and ELEVENLABS_API_KEY (Scribe, for voice).
"""
from __future__ import annotations

import argparse
import os
import queue
import sys
import threading

NEEDS_ACCESSIBILITY = "Accessibility permission is missing"          # opendive/app.py looks for it
EXIT_CONFIG, EXIT_NOT_MAC, EXIT_ACCESSIBILITY = 2, 2, 2


def say(text: str) -> None:
    print(text, file=sys.stderr)


def build_parser(prog: str = "python -m fastcu.live", description: str | None = None) -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog=prog, description=description or __doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--execute", action="store_true", help="without --ui: really act (default: only say what would be done)")
    ap.add_argument("--show-me", action="store_true", help="with --ui: point at what would be done, and do nothing")
    ap.add_argument("--apps", default="", help="the only apps it may act on, comma-separated ('web': opening websites). Default: all")
    ap.add_argument("--trace-dir", default="live_traces", help="folder of the session logs (they stay on this Mac)")
    ap.add_argument("--no-trace", action="store_true", help="write no session log")
    ap.add_argument("--stop-word", default="stop")
    ap.add_argument("--wps", type=float, default=0.0, help="piped text: words per second (0: at once)")
    ap.add_argument("--settings", default=None, metavar="FILE", help="settings file (default ~/.config/fastcu/settings.toml)")
    ap.add_argument("--set", dest="set_", action="append", default=[], metavar="KEY=VALUE", help="a setting for this run")
    v = ap.add_argument_group("voice")
    v.add_argument("--voice", action="store_true", help="listen to the microphone")
    v.add_argument("--voice-file", metavar="WAV", default=None, help="a recording instead of the microphone")
    v.add_argument("--voice-fast", action="store_true", help="--voice-file: do not pace it like speech")
    v.add_argument("--mic-device", default=None, help="index or name ('list' prints them; 'default': the system's, also "
                                                      "when that is a headset)")
    v.add_argument("--eos-ms", type=int, default=500, help="the silence that ends a command (ms)")
    u = ap.add_argument_group("interface")
    u.add_argument("--ui", action="store_true", help="the interface on the screen (macOS)")
    u.add_argument("--ui-listen", action="store_true", help="start listening at once")
    u.add_argument("--ui-shortcut", default=None, help="listen on and off, such as ctrl-opt-space")
    u.add_argument("--ui-hold", default=None, help="hold to talk, such as ctrl-opt ('none': off)")
    return ap


def make_voice_source(a, values: dict):
    """The microphone (or a recording) heard by Scribe; None after --mic-device list."""
    from .. import keychain as K
    from . import scribe as SC
    from . import voice as V
    from .words import drop_hesitations
    if a.mic_device == "list":
        print(V.list_devices())
        return None
    if a.voice_file:
        if not os.path.exists(a.voice_file):
            raise V.VoiceUnavailable(f"no such file: {a.voice_file}")
        audio = V.WavInput(a.voice_file, realtime=not a.voice_fast)
    else:
        V.MicInput.check()
        audio = V.MicInput(device=a.mic_device, log=say)

    def listening() -> bool:                 # nothing is sent to Scribe while the interface is not listening
        return src.listening is None or bool(src.listening())

    def failed(why: str) -> None:
        if src.warn is not None:
            src.warn("Scribe can't be used.", why)
        else:
            say(f"voice: Scribe can't be used: {why}")
    rec = SC.ScribeRecognizer(lambda: K.key(K.ELEVENLABS_KEY)[0], listening, on_fail=failed,
                              model=values["speech.scribe_model"], log=say)
    src = V.VoiceSource(audio, rec, eos_ms=a.eos_ms, log=say)
    src.listener.rewrite = drop_hesitations
    return src


def shortcuts(a, values: dict) -> dict:
    """The interface's shortcuts: the flags, else the settings."""
    def off(v):
        return "" if str(v or "").lower() in ("", "none", "off") else str(v)
    from ..settings import SHORTCUT, TEXT_SHORTCUT
    return {"shortcut": off(a.ui_shortcut or values["ui.shortcut"]) or SHORTCUT,
            "hold": off(a.ui_hold if a.ui_hold is not None else values["ui.hold"]), "text": off(values["ui.text"]) or TEXT_SHORTCUT}


def main(argv=None, prog: str | None = None, description: str | None = None) -> int:
    a = (build_parser(prog, description) if prog else build_parser()).parse_args(argv)
    from .. import settings as ST
    from ..agent import Handoff
    try:
        handoff = Handoff(ST.load(a.settings, cli=ST.parse_assignments(a.set_)))
    except ST.SettingsError as e:
        say(f"settings: {e}")
        return EXIT_CONFIG
    voice = None
    if a.voice or a.voice_file:
        from .voice import VoiceUnavailable
        try:
            voice = make_voice_source(a, handoff.values)
        except (VoiceUnavailable, ValueError, OSError) as e:
            say(f"voice: {e}")
            return EXIT_CONFIG
        if voice is None:
            return 0
    from ..mac.ax import MacReader, MacUnavailable
    try:
        reader = MacReader()
    except MacUnavailable as e:
        say(f"OpenDive can't run here: {e}")
        return EXIT_NOT_MAC
    if not reader.trusted():
        reader.prompt_trust()
        say(f"{NEEDS_ACCESSIBILITY}. Turn on OpenDive (or the terminal it was started from) in System Settings > Privacy & "
            "Security > Accessibility, then start it again.")
        return EXIT_ACCESSIBILITY
    return run(a, handoff, voice, reader)


def run(a, handoff, voice, reader) -> int:
    from . import sight as S
    from .hands import Hands
    from .macos import MacOps, screen_off
    from .picture import Display
    from .session import Session
    from .speech import LineSource
    from .trace import Trace
    values = handoff.values
    dry_run = a.show_me if a.ui else not a.execute
    trace = Trace(None if a.no_trace else a.trace_dir)
    trace.log("session", dry_run=dry_run, reasoning=handoff.status())
    apps = S.Apps()
    threading.Thread(target=apps, name="fastcu-apps", daemon=True).start()
    hands = Hands(MacOps(reader), allow_apps={x.strip() for x in a.apps.split(",") if x.strip()} or None)
    ui, ui_out = None, queue.Queue()
    if a.ui:
        from ..ui.engine import Translator
        ui = Translator(ui_out.put, mode="show" if dry_run else "act")
        if voice is not None:
            voice.warn = ui.problem
    sess = Session(S.Pilot(Display(), S.reasoner_of(handoff), apps, handoff=handoff), hands, trace=trace, dry_run=dry_run,
                   stop_words=(a.stop_word,), observer=ui, handoff=handoff, out=say if a.ui else print)
    say(f"OpenDive: {'shows what it would do' if dry_run else 'acts'}; "
        f"reasoning: {handoff.name() if handoff.on else 'off'}" + (f"; log: {trace.path}" if trace.path else ""))
    if ui is not None:
        from opendive import __version__
        from ..ui import mac as UI
        from ..ui.engine import Engine
        from ..ui.prefs import Prefs
        engine = Engine(sess, ui, voice=voice, screen_off=screen_off)
        engine.listen_at_start = a.ui_listen
        prefs = Prefs(path=a.settings, handoff=handoff, engine=engine, speech=getattr(voice, "rec", None), version=__version__)
        return UI.run(engine, ui_out, prefs=prefs, **shortcuts(a, values))
    try:
        sess.run(voice or LineSource(sys.stdin, wps=a.wps))
    except KeyboardInterrupt:
        sess.drop("ctrl-c")
    return 0


if __name__ == "__main__":
    sys.exit(main())
