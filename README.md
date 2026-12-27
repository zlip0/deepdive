<h1 align="center">DeepDive</h1>

<p align="center"><b>Talk to your Mac, and it does it.</b><br>
Open source voice and text control for macOS.</p>

<p align="center"><sub>Built on <a href="https://github.com/sahilmahendrakar/opendive">OpenDive</a> by <a href="https://github.com/sahilmahendrakar">Sahil Mahendrakar</a>.</sub></p>

Click the manta ray in the menu bar, choose **Start Listening**, and speak—or press **⌃⌥ T** for text mode. DeepDive sees your screen and acts directly (including sending, deleting, buying, and replacing text without asking first). Say **"undo that"** to restore text from before your last edit.

## How it works

```
voice ──► Scribe v3 Live ──► DeepSeek V4.1 Flash Ultrafast ──► macOS actions
          (speech to text)   (sees screen, plans 1–4 steps)    (menus, keys, clicks, typing)
```

| Role | Model | Sent to the cloud |
|---|---|---|
| Speech | **Scribe v3 Live** (ElevenLabs) | Audio while you speak |
| Vision & actions | **DeepSeek V4.1 Flash Ultrafast** (Vercel or Fireworks direct, chosen in Settings) | Current and before screenshots, front-app menu commands, window button/field names & coordinates (never field contents), app/window state changes, and the current session's transcript & steps (cleared on Stop) |

- **Fast & direct:** Prefers native menu commands and shortcuts over clicking; pre-captures the screen while Scribe finalizes speech; uses a quick non-thinking first pass for simple actions.
- **What stays local:** No file lists, browser tabs, page text, window titles, or history/bookmark menus are sent. There is no silent fallback if a model fails.
- **Session logs:** Text-only traces (no screenshots) are kept locally in `~/Library/Application Support/DeepDive/live_traces/` and auto-deleted after 7 days.

## Install

Requires **macOS 14+ on Apple Silicon** and your own API keys for **ElevenLabs** plus **Vercel** or **Fireworks** (added in **Settings › Accounts**, stored in macOS Keychain).

1. Download the DMG from [Releases](https://github.com/zlip0/deepdive/releases), drag **DeepDive** to Applications, and open it.
2. Because the app is ad-hoc signed (not notarized by Apple), click **Done** on the warning, then go to **System Settings › Privacy & Security → Open Anyway**.
3. Grant **Accessibility**, **Screen Recording**, and **Microphone** when prompted.

*Updating?* Quit DeepDive, replace the app in Applications, and re-toggle its permissions in Privacy & Security (remove with **−** and re-add if macOS ignores an already-on switch). Your API keys stay saved.

## Run from source

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/):

```bash
uv venv --python 3.12 && uv pip install -r requirements.txt
.venv/bin/python -m deepdive
```

To build a standalone `.app`, run `packaging/macos/build.sh` (see [packaging/macos/README.md](packaging/macos/README.md)).

## Shortcuts

| Key | Action |
|---|---|
| **⌃⌥ T** | Open or focus text mode |
| **Esc Esc** | Stop current task (keeps text-mode memory; use **Stop Listening** to clear) |

## Code layout

| Path | Responsibility |
|---|---|
| `fastcu/live/` | Voice (`scribe`, `voice`, `speech`), screen capture (`picture`), planning (`sight`), actions (`hands`, `macos`), session loop (`session`) |
| `fastcu/agent/` | DeepSeek client (Vercel AI Gateway & Fireworks direct) |
| `fastcu/ui/` | Orb HUD, text box, confirmation cards, and Settings |
| `fastcu/mac/` | Accessibility reader, windows, menus, and installed apps |
| `deepdive/` | App entry point and permissions UI |

## Credits & License

Heavily inspired by and built on [OpenDive](https://github.com/sahilmahendrakar/opendive) by [Sahil Mahendrakar](https://github.com/sahilmahendrakar). Please report DeepDive issues in this repository.

MIT License — see [LICENSE](LICENSE).
