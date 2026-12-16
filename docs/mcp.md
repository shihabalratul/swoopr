# Using Swoopr from other agents (MCP)

Swoopr includes an MCP server, so coding agents and assistants can operate your desktop through
it.

## Install

```bash
swoopr mcp install claude    # or: codex | opencode | cursor | gemini
swoopr mcp install claude --print   # only show the config, change nothing
```

To run the server yourself: `swoopr mcp` (stdio) or `swoopr mcp --http --port 8765`.

## Tools

| Tool | What it does |
|---|---|
| `observe` | Read the focused window (or a named one) as a compact list of elements |
| `act` | Run one or more actions: click, type, key, scroll, set a value |
| `find` | Find elements by text without reading the whole window |
| `screenshot` | Take a screenshot, for when the element list is not enough |
| `windows` | List open windows |
| `mark` | Draw a circle, box, underline, arrow or label on screen to show the user something |
| `do_task` | Hand a whole goal to Swoopr's own planner and executor |
| `replay` | Re-run a task Swoopr has done successfully before |
| `doctor` | Check the setup and print fixes |

## Safety

Text read from the screen is untrusted data. Actions that send, delete, pay, purchase or submit
are refused unless the user approved them and the call passes `confirm=true`.
