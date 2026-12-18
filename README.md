<div align="center">

# Swoopr

### Talk to your Linux desktop. It does the rest.

**The open-source alternative to OpenAI Skydive, for Linux.**
A voice-first AI agent that sees your screen and operates any app, on any distro, with any model.

[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](https://www.apache.org/licenses/LICENSE-2.0)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB.svg)
![Linux](https://img.shields.io/badge/platform-Linux-FCC624.svg)
![Wayland and X11](https://img.shields.io/badge/Wayland%20%2B%20X11-supported-success.svg)
![MCP](https://img.shields.io/badge/MCP-server-8A2BE2.svg)
![Status: alpha](https://img.shields.io/badge/status-alpha-orange.svg)

<!-- DEMO: 20-second GIF goes here: press Super+/, say "open GitHub in Zen and create a repository", watch it happen -->

</div>

---

Press **Super + /** and say *"open GitHub in my browser and create a repository called demo"*.
Swoopr finds the window, types, clicks, and asks you before the final, irreversible click.
No chat window, no screenshots flashing, no extensions: a thin strip on the bottom edge of
your screen, your voice, and your desktop doing what you said.

## Why Swoopr

| | |
|---|---|
| 🐧 **Any distro, any desktop** | GNOME, KDE Plasma, Hyprland, Sway and other wlroots compositors, X11. Tested daily on Fedora + GNOME 50 (Wayland). |
| 🔌 **Any model, your key** | OpenRouter, OpenAI, Anthropic via OpenRouter, Groq, Together, DeepSeek, **Ollama, LM Studio, vLLM** (fully local). Anything that speaks the OpenAI API. |
| 🎙️ **Voice first, text too** | Press a shortcut and talk; it keeps listening and ignores what isn't for it: talk with people, or with another assistant. Typing works too. |
| 👁️ **Works in any app** | Sees the screen and uses a real mouse and keyboard, like a person: click, drag, scroll slowly or fast, hover, hold keys, type, shortcuts. Works in browsers, chat apps, editors, games, anything. The accessibility tree, when an app has one, only helps it find things faster. |
| ⚡ **Fast by design** | Text instead of screenshots where possible, several steps per model call, local checks after every step, re-plans only when something changes, and **replays tasks it has done before with no model call at all**. |
| ✏️ **Shows you things** | "Where is the export button?" Swoopr circles it on your screen. Marks fade away and clicks pass through them. |
| 🧩 **Plugs into your agent** | An MCP server for Claude Code, Codex, OpenCode, Cursor, Gemini CLI and more. |
| 🤝 **Checks with you on the big stuff** | Does everything on its own, and asks once before sending, deleting or paying. Makes sure the right window is in front before typing. Never types your passwords. |
| 🔒 **Private** | The microphone is only open while Swoopr is listening. Screen frames are taken from a silent stream you approve once and are never saved. |

## Swoopr vs OpenAI Skydive

| | Swoopr | OpenAI Skydive |
|---|---|---|
| Platform | **Linux** (any distro, Wayland + X11) | macOS |
| Models | **Any OpenAI-compatible model**, cloud or fully local | OpenAI's |
| Code | **Open source** (Apache-2.0), hack on it | |
| Use from other agents | **MCP server** built in | |
| Cost | Free; you pay only your model provider (typically well under a cent per command) | |

Swoopr is an independent project, not affiliated with OpenAI.

## Quick start

```bash
git clone https://github.com/shihabalratul/swoopr && cd swoopr
uv venv --python /usr/bin/python3 --system-site-packages .venv
uv pip install -p .venv/bin/python -e '.[voice]'
.venv/bin/swoopr setup      # one password prompt at most: app icon, shortcut, permissions
```

Put a model in `~/.config/swoopr/.env` (one OpenRouter key is enough to start):

```ini
OPENROUTER_API_KEY=sk-or-...
SWOOPR_BASE_URL=https://openrouter.ai/api/v1
SWOOPR_PLANNER_MODEL=~openai/gpt-luna-latest
SWOOPR_VISION_MODEL=~openai/gpt-luna-latest
SWOOPR_EXECUTOR_MODEL=mistralai/mistral-nemo
```

Then press **Super + /** and talk. Run `swoopr doctor` if anything is missing; it prints the
exact fix for your distro.

System packages: PyGObject + AT-SPI (`python3-gi gir1.2-atspi-2.0` on Debian/Ubuntu,
`python3-gobject at-spi2-core` on Fedora, `python-gobject at-spi2-core` on Arch).

## Talk to it

1. Open **Swoopr** from your app list (it never starts on its own; right-click the icon to quit).
   Then press **Super + /** (or click the strip on the bottom edge). The strip opens: Swoopr is listening.
2. Say what you want. Swoopr keeps listening until you say **"stop listening"**, press the
   shortcut again, or click the strip. Conversation with other people is ignored;
   *"Swoopr, …"* always counts.
3. Before anything risky the strip rises and asks, e.g. *"Delete 14 files?"*. Say **"yes"**.

Things to try:

- *"Open GitHub in Zen browser"*
- *"Create a folder called Reports in Downloads and open it"*
- *"Show me where the settings button is"*
- *"Minimize this window"*
- *"Set the volume slider to 75 percent"*

## Configuration

Every setting lives in `~/.config/swoopr/.env` (or `.env` in the working directory).
[`.env.example`](.env.example) lists them all.

### Models

| Setting | What it does | Example |
|---|---|---|
| `SWOOPR_BASE_URL` | Any OpenAI-compatible endpoint | `https://openrouter.ai/api/v1`, `http://localhost:11434/v1` |
| `SWOOPR_API_KEY` / `OPENROUTER_API_KEY` / `GROQ_API_KEY` / `OPENAI_API_KEY` | API key | |
| `SWOOPR_PLANNER_MODEL` | Plans the steps | `~openai/gpt-luna-latest` |
| `SWOOPR_VISION_MODEL` | Reads the screen and decides where to click (needs image input) | `~openai/gpt-luna-latest` |
| `SWOOPR_EXECUTOR_MODEL` | Small fast model: picks between similar buttons, filters speech | `mistralai/mistral-nemo` |
| `SWOOPR_VISION_BASE_URL`, `SWOOPR_VISION_API_KEY` | Separate endpoint for the vision model | |
| `SWOOPR_REASONING` | Hidden "thinking": `off` (default, fastest), `low`, `medium`, `high` | `off` |

### Voice

| Setting | What it does | Default |
|---|---|---|
| `SWOOPR_STT_PREFER` | `local` (offline, Moonshine), `cloud` (more accurate), `auto` | `auto` |
| `SWOOPR_STT_LOCAL` | Offline engine: `moonshine` (small, fast) or `parakeet` (far more accurate in 25 European languages; 3 GB download, ~3 GB RAM; needs `.[parakeet]`) | `moonshine` |
| `SWOOPR_STT_MODEL` | Cloud speech model. Names on screen (apps, windows) are sent along so it spells them right | `mistralai/voxtral-mini-transcribe-3-0` via OpenRouter |
| `SWOOPR_STT_MODE`, `SWOOPR_STT_BASE_URL`, `SWOOPR_STT_API_KEY` | Use any transcription API: `transcriptions` (OpenAI-style `/audio/transcriptions`), `chat` (an audio-capable chat model), `deepgram` | `transcriptions` |
| `SWOOPR_LANG` | Language code; other languages download their model on first use | `en` |

### Screen, input and the strip

| Setting | What it does | Default |
|---|---|---|
| `SWOOPR_CAPTURE` | `auto`, `screencast` (silent stream, approve once), `portal` | `auto` |
| `SWOOPR_POINTER` / `SWOOPR_KEYBOARD` | `auto` (Swoopr's own virtual mouse + keyboard, no extensions) or `cul` | `auto` |
| `SWOOPR_OVERLAY` | `1` shows the strip and marks, `0` hides them | `1` |
| `SWOOPR_SCREEN_NODES` | How many screen elements Swoopr reads each time it looks. More = sees more of long pages and forms, but each look is slower (~1 ms per element: 400 ≈ 0.5 s, 800 ≈ 0.9 s, 2000 ≈ 2.1 s) | `800` |
| `SWOOPR_HOTKEY` | Talk shortcut (GNOME) | `<Super>slash` |
| `SWOOPR_CONFIG_DIR` | Where settings and the one-time screen-share approval live | `~/.config/swoopr` |

Model choice matters most for apps without accessibility. On our screen-only test task
(press a button 3 times, set a slider to 75 %), measured on a laptop:

| Planner + vision model | Correct | Time | Cost per task |
|---|---|---|---|
| `~openai/gpt-luna-latest` | **4 / 4** | 9.5–13 s | ~$0.001 |
| `qwen/qwen3.7-flash` + `qwen/qwen4-35b-a3b` | 1 / 4 | 13–16 s | ~$0.0003 |
| `google/gemini-3.1-flash-lite` | 0 / 2 | 9 s | ~$0.0014 |

## Use it from Claude Code, Codex, OpenCode, Cursor…

```bash
swoopr mcp install claude      # or: codex | opencode | cursor | gemini   (--print to only show the config)
```

Tools: `observe`, `act`, `find`, `screenshot`, `windows`, `mark`, `do_task`, `replay`, `doctor`.
See [docs/mcp.md](docs/mcp.md).

## Command line

```bash
swoopr app                                            # the always-on app (strip + voice)
swoopr wake                                           # wake Swoopr, starting it if needed
swoopr "open the Files app and search for invoice"   # one typed command
swoopr listen --lang en                               # voice loop in the terminal
swoopr setup | settings | doctor | bench              # setup, settings, health check, speed test
```

## How it works

```
your voice ──► speech to text ──► "is this for me?" (small model)
                                        │
                                        ▼
            planner: several steps per call, streamed one step at a time
                                        │
              ┌─────────────────────────┴─────────────────────────┐
              ▼                                                   ▼
  sees the screen (frames) + reads text      real mouse + keyboard, like a person
  where apps expose it (faster lookup)       (click, drag, scroll, hover, type, keys)
              └─────────────────────────┬─────────────────────────┘
                                        ▼
            check each step locally; re-plan only when the screen disagrees
                                        ▼
            remember what worked; replay it next time with no model call
```

Measured on a Ryzen 7 4700U laptop without a GPU: reading a window takes ~22 ms, a click
under 1 ms, local speech recognition ~93 ms after you stop talking, and the first planned step
arrives ~1 s after a request.

## Documentation

[docs/](docs/README.md): using the app, how it works, configuration, desktop support, the
on-screen strip and marks, and the MCP server.

## Roadmap

- [x] Voice app with shortcut, continuous listening and spoken "yes" confirmations
- [x] Any app: sees the screen, acts with a real mouse and keyboard
- [x] On-screen strip and marks (GNOME Wayland, no extension)
- [x] Record and replay
- [ ] Spoken replies
- [ ] Multiple monitors
- [ ] KDE / wlroots layer-shell strip, non-US keyboard layouts
- [ ] One-click installer and packages (Flatpak, AUR, deb, rpm)

## Contributing

Issues and pull requests are welcome. Run the tests with `pytest tests/unit` and lint with
`ruff check src tests`. Please include a short description of the desktop and distro you
tested on.

## Not affiliated

Swoopr is an independent open-source project. It is not affiliated with or endorsed by OpenAI;
"Skydive" is mentioned only to describe what Swoopr is an alternative to.

## License

Apache-2.0
