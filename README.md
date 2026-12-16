# Swoopr

**The open-source alternative to OpenAI Skydive, for Linux.** **Talk to your Linux desktop.** Swoopr is an open-source, voice-first computer-use agent for **any Linux distro** and **any OpenAI-compatible model**. Say (or type) what you want; Swoopr reads the screen through the accessibility tree and does it — fast.

> Status: **early alpha (v0.1.0.dev0)**. Core pieces work and are tested; expect rough edges.

<!-- DEMO: 20-second video goes here -->

## Why Swoopr

- 🐧 **Any distro, any desktop** — GNOME, KDE, wlroots compositors, X11.
- 🔌 **Any model** — OpenRouter, OpenAI, Groq, Together, DeepSeek, Ollama, LM Studio, vLLM… anything that speaks the OpenAI API. Bring your own key.
- 🎙️ **Voice first, text too** — local speech recognition by default (Moonshine + Silero VAD, no cloud needed for English); any language through cloud speech models.
- ⚡ **Fast by design** — reads the accessibility tree as text instead of screenshots, plans several steps per model call, checks each step locally, and only re-plans when something changes.
- 🧩 **Plugs into your agent** — an MCP server for Claude Code, Codex, OpenCode, Cursor and more.
- 🛡️ **Safe by default** — asks before sending, deleting or paying; never types into a window it isn't targeting; treats on-screen text as data, not instructions.

## Measured speed (Ryzen 7 4700U laptop, no GPU)

| Stage | Time |
|---|---|
| Read the focused window (AT-SPI) | ~22 ms |
| Click / type (AT-SPI) | <1 ms / 1–2 ms |
| Speech → text after you stop talking (Moonshine, local) | 93 ms median |
| Voice activity detection per 32 ms chunk | 0.33 ms |
| Planner first step (`qwen/qwen3.7-flash` via OpenRouter) | ~1.0 s |
| Cost per planner call | ~$0.00004 |

## Install (alpha)

```bash
git clone <repo-url> swoopr && cd swoopr
uv venv --python /usr/bin/python3 --system-site-packages .venv
uv pip install -p .venv/bin/python -e '.[voice]'
```

System packages: PyGObject + AT-SPI (`python3-gi gir1.2-atspi-2.0` on Debian/Ubuntu, `python3-gobject at-spi2-core` on Fedora, `python-gobject at-spi2-core` on Arch). Run `swoopr doctor` — it checks everything and prints the exact fix commands for your distro.

On GNOME, enable accessibility for all apps once:

```bash
gsettings set org.gnome.desktop.interface toolkit-accessibility true
```

## Configure a model

Create `~/.config/swoopr/.env` (or `.env` in the working directory):

```ini
SWOOPR_BASE_URL=https://openrouter.ai/api/v1
OPENROUTER_API_KEY=sk-or-...
SWOOPR_PLANNER_MODEL=qwen/qwen3.7-flash
SWOOPR_EXECUTOR_MODEL=mistralai/mistral-nemo
SWOOPR_VISION_MODEL=qwen/qwen4-35b-a3b        # reads the screen in apps without accessibility
SWOOPR_STT_PREFER=cloud                        # speech via OpenRouter (Voxtral), more accurate
SWOOPR_STT_MODEL=mistralai/voxtral-small-24b-2507
```

Any OpenAI-compatible endpoint works: set `SWOOPR_BASE_URL`, `SWOOPR_API_KEY` and the model names.

## Talk to it (the app)

Swoopr runs in the background. All you see is a small strip, the **Horizon lip**, on the bottom
edge of the screen.

1. Press **Super + /** (or click the lip). Swoopr starts if it isn't running and starts listening.
2. Say what you want: *"open GitHub in Zen browser"*, *"show me where the export button is"*.
   Swoopr keeps listening and a small decision model ignores conversation that isn't for it;
   *"Swoopr, …"* always counts.
3. Before anything risky (send, delete, pay, create) the lip rises and asks; say **"yes"**.
4. Say **"stop listening"**, press Super + / again, or click the lip to stop.

`swoopr setup` adds the shortcut (GNOME) and an app-menu entry. Swoopr can also draw on the
screen (circles, arrows, labels) to point things out; clicks pass straight through.

## Use it from a terminal

```bash
swoopr app                                            # the always-on app (lip + voice)
swoopr "open the Files app and search for invoice"   # text
swoopr listen --lang en                               # voice (Ctrl+C to stop)
swoopr doctor                                         # check your setup
swoopr bench                                          # measure speed on your machine
```

## Use it from Claude Code, Codex, OpenCode, Cursor…

```bash
swoopr mcp install claude      # or: codex | opencode | cursor | gemini   (add --print to just show the config)
```

The MCP server exposes 9 tools: `observe`, `act`, `find`, `screenshot`, `windows`, `mark`, `do_task`, `replay`, `doctor`. See [docs/mcp.md](docs/mcp.md).

## How it works

```
voice/text → planner (several steps per call, streamed)
           → executor: exact element match → fast decision model → re-plan only on mismatch
           → verify each step against the accessibility tree (no model call)
           → remember successful tasks and replay them next time
```

## Documentation

See [docs/](docs/README.md): how it works, configuration, desktop support, the on-screen layer and
the MCP server.

## Not affiliated

Swoopr is an independent open-source project. It is not affiliated with or endorsed by OpenAI;
"Skydive" is mentioned only to describe what Swoopr is an alternative to.

## License

Apache-2.0
