# Configuration

Swoopr reads settings from `~/.config/swoopr/.env`, or from a `.env` file in the working
directory. `.env.example` in the repository lists every key.

## Models

Swoopr works with any OpenAI-compatible API: OpenRouter, OpenAI, Groq, Together, DeepSeek,
Ollama, LM Studio, vLLM and others.

| Setting | Meaning |
|---|---|
| `SWOOPR_BASE_URL` | API endpoint, e.g. `https://openrouter.ai/api/v1` or `http://localhost:11434/v1` |
| `SWOOPR_API_KEY` | API key (or a provider key such as `OPENROUTER_API_KEY`) |
| `SWOOPR_PLANNER_MODEL` | Plans the steps. A fast model works best |
| `SWOOPR_EXECUTOR_MODEL` | Small, fast model that picks between similar elements |
| `SWOOPR_VISION_MODEL` | Model that accepts images, used for apps without an accessibility tree. Unset = the planner model |
| `SWOOPR_VISION_BASE_URL`, `SWOOPR_VISION_API_KEY` | Optional separate endpoint for the vision model |
| `SWOOPR_REASONING` | Hidden "thinking" tokens: `off` (default, fastest), `low`, `medium`, `high` |

## Screen, input and overlay

| Setting | Values | Default |
|---|---|---|
| `SWOOPR_CAPTURE` | `auto`, `screencast` (silent stream, Wayland), `portal` (one screenshot at a time) | `auto` |
| `SWOOPR_POINTER` | `auto` (Swoopr's own virtual pointer), `cul` | `auto` |
| `SWOOPR_KEYBOARD` | `auto` (Swoopr's own virtual keyboard, US layout), `cul` | `auto` |
| `SWOOPR_OVERLAY` | `1` shows the Horizon strip and marks, `0` turns them off | `1` |
| `SWOOPR_SEE_FIRST` | `1` shows the model the screen in its first call (fastest), `0` starts from the element list only | `1` |
| `SWOOPR_SPLIT` | `1` splits a request with several parts ("open Chrome and search for X") into steps done one after another; the first starts while the rest is still being split | `1` |
| `SWOOPR_BACKUP_MODEL` | A second model that is also asked when the main one has not started answering after `SWOOPR_BACKUP_AFTER_S` seconds; the first answer wins | unset |
| `SWOOPR_BACKUP_AFTER_S` | How long to wait for the main model before asking the backup | `1.2` |
| `SWOOPR_CONFIG_DIR` | Where settings and the screen-share approval are stored | `~/.config/swoopr` |

## Settings from the command line

```bash
swoopr settings                      # show settings and permissions
swoopr settings set KEY VALUE        # change a setting
swoopr settings permission ID on|off # turn a permission on or off
swoopr setup                         # one-time setup with a single system prompt
swoopr doctor                        # check everything and print fixes for your distro
```
