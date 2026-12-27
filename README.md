<h1 align="center">DeepDive</h1>

<p align="center"><b>Talk to your Mac, and it does it.</b><br>
Open source voice control for macOS.</p>

<p align="center"><sub>Heavily inspired by, and built on the code of, <a href="https://github.com/sahilmahendrakar/opendive">OpenDive</a> by <a href="https://github.com/sahilmahendrakar">Sahil Mahendrakar</a>.</sub></p>

Click the manta ray in the menu bar, choose **Start Listening** and say what you want. DeepDive acts when you pause: it looks at the screen and does it. An orb at the top of
the screen comes alive when it hears you; words appear below it only when it is unsure, can't do it, or you asked it something. It deletes, sends, buys and
replaces text without asking first.
Say "undo that" and the text is as it was before your last request: DeepDive keeps it in memory until you stop it, and
sends or saves it nowhere.

Rather type? **Control-Option-T** is text mode: the orb becomes a small text box and the microphone stays off. Return sends, and
you can write more while it works. It remembers everything you asked until you click **Stop**; Escape twice only ends what it is doing.

## How it works

```
your voice ──► Scribe ──► DeepSeek ─────────────► your Mac
              words       looks at the screen,     clicks, keys, typing
                          up to four steps at a time
```

| Job | Model | What it is sent |
|---|---|---|
| Hearing | Scribe v3 Live (ElevenLabs) | the audio while you are speaking |
| Looking, deciding, talking back | DeepSeek V4.1 Flash Ultrafast (through Vercel, which has Fireworks run it, or straight from Fireworks: you choose in Settings) | a picture of the display and the one before its last steps, the names of the commands in the menus of the app in front, the names and places of the buttons and fields in its window (never what a field holds), the steps so far, the name of an app that came to the front or quit after one of them, whether a window closed and whether Mission Control is open, or that is open and sounds like a word you said, and all that was heard or typed since listening or text mode began, also talk that wasn't meant for it, with what it did and said (also the text it typed); forgotten when listening stops or you click Stop |

- It looks again after its steps, unless it is certain that they were all it took and the screen changed.
- It picks a button or field from that list by its name and number when it is there, and points at the picture for all else.
- A click that misses goes to the button right beside it when there is only one. Outside the window in front, it looks again first.
- It chooses a command from the app's own menus by name when one does what you want, else a shortcut it is sure of, else it clicks.
  Menus that list what is yours (recent files, history, bookmarks, windows) are never read; they are told by their English names.
  Only Zoom, Maximize ("Fill" on the Mac) and Minimize are taken from the Window menu, by the marks macOS gives them: no title of a window is read.
- When a step closed a window, it doesn't close the next one behind it, unless you asked for that. In Mission Control, "go back" only leaves it.

The question to DeepSeek already goes out at a short pause (0.24 s), before it is certain that you have finished: the answer is there sooner. ElevenLabs is asked for its final words then, too. When you
go on talking, or the words are read differently in the end, it is not used and the question is asked again. So a picture of the display can be sent in
the middle of a sentence, up to three times in one. Not when DeepDive is set to ask before each request.

Both are in the cloud. With each question to DeepSeek goes a random number, a new one each time DeepDive starts or its settings change, so that the host finds what it has seen a moment before. Nothing else is sent: no lists of apps, page text, links, file names, browser tabs or window titles (what is on the screen is in the picture). There is no fallback: when a
model can't be used, DeepDive says so and does nothing.

**What stays on your Mac:** DeepDive.app keeps a log of each session in `~/Library/Application Support/DeepDive/live_traces/`: what was heard or typed,
what the model answered, and each step with the text it typed. Pictures of the screen are never saved. The logs are sent nowhere, and those older than 7 days are deleted
when DeepDive next starts. You can delete them any time.

## Install

Download the DMG from [Releases](https://github.com/zlip0/deepdive/releases). It needs macOS 14 or later on Apple Silicon. Then add your own API keys for
**ElevenLabs** (hearing) and either **Vercel** or **Fireworks** (DeepSeek) in **Settings › Accounts**; they are kept in your Keychain, and what you use is billed by them.

### Opening it the first time

DeepDive.app is not notarized by Apple (that needs a paid developer account), so macOS stops a downloaded copy once:

1. Drag DeepDive to Applications and open it. macOS says it can't check the app. Choose **Done**, not **Move to Trash**.
2. Open **System Settings › Privacy & Security**, scroll down, and choose **Open Anyway** next to DeepDive.
3. Choose **Open Anyway** once more; macOS may ask for your password. From then on it opens normally.

The button is there for about an hour after you tried to open the app. If it is gone, open DeepDive again.

Then DeepDive asks for its permissions. **After an update** macOS sees another app and may not count them any more, although the switches are still on: in
**Privacy & Security**, under Accessibility and under Screen Recording, take DeepDive off the list with **−**, open it again and allow it anew.

Only do this for a copy you got from this repository. Or run it from the source.

## Run it from the source

This needs Python 3.11 or newer and [uv](https://docs.astral.sh/uv/):

```bash
uv venv --python 3.12 && uv pip install -r requirements.txt
.venv/bin/python -m deepdive
```

macOS asks for **Microphone**, **Accessibility** and **Screen Recording**, here for the terminal you start it from. The session logs are then in `live_traces/` in this folder.

To build **DeepDive.app** (its own Python inside), run `packaging/macos/build.sh`; see
[packaging/macos](packaging/macos/README.md).

## Shortcuts

| Key | |
|---|---|
| **⌃⌥ T** | text mode, or back into its box |
| **Esc Esc** | stop |

Listening is switched on and off in the menu. **Stop Listening** ends everything at once, also what DeepDive is in the middle of.

## The code

| | |
|---|---|
| `fastcu/live/` | hearing (`scribe`, `voice`, `speech`), looking (`picture`), deciding (`sight`), acting (`hands`, `macos`), your own text (`texts`), the loop (`session`) |
| `fastcu/agent/` | DeepSeek, through Vercel or Fireworks |
| `fastcu/ui/` | the orb, the text box, the bubble, the confirmation card, Settings |
| `fastcu/mac/` | the focused field, the windows, the menu commands and the installed apps |
| `deepdive/` | the app: start, permissions |

## Credits

DeepDive is heavily inspired by [OpenDive](https://github.com/sahilmahendrakar/opendive) by [Sahil Mahendrakar](https://github.com/sahilmahendrakar).
It began as a copy of that project, and much of its code comes from there. Thank you, Sahil. DeepDive is a separate project: please report its problems here, not there.

## License

MIT, as the original. The copyright notice in [LICENSE](LICENSE) stays with every copy.
