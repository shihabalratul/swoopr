# How Swoopr works

```
voice / text
   → planner model: plans several steps per call, streamed one step at a time
   → executor: finds each step's target, acts, and checks the result locally
   → re-plans only when the screen does not look as expected
   → remembers tasks that worked and replays them next time
```

## Reading the screen: text first

Swoopr reads the focused window through the **accessibility tree** (AT-SPI), the same interface
screen readers use. That gives the model a short text list of buttons, fields and labels instead
of a screenshot, which is much faster and cheaper.

## Planning and acting

- The **planner** (any OpenAI-compatible model) turns your request into a short list of steps,
  such as "press Ctrl+L", "type the address", "click Save". Steps start running as soon as the
  first one arrives.
- The **executor** matches each step to the right element. If the name matches exactly, no model
  is needed; otherwise a small, fast model picks between candidates.
- After each step Swoopr checks the tree locally (did the dialog open, did the text appear?). Only
  when something is off does it ask the planner again.
- Simple commands such as opening an app or a URL skip the model entirely.

## Apps without an accessibility tree: vision mode

Some apps (games, video editors, custom-drawn canvases) expose no usable tree. Swoopr then
switches to **vision mode**: it takes a screenshot, a vision-capable model plans clicks and drags
by pixel, and Swoopr checks locally that the screen changed. On Wayland the screenshot comes from
a silent screen-share stream you approve once, so there is no flash or shutter sound.

## Remember and replay

When a task succeeds, Swoopr stores its steps. The next time you ask for the same thing in the
same app, it replays them without calling a model. A replay in vision mode only runs when the
screen looks the same as the first time, and Swoopr checks that the end result looks the same
too. If anything differs, it falls back to planning.

## Warm start

At launch Swoopr opens the screen stream, its input devices and the model connection in advance,
so your first command does not wait for them. While you are still talking, it reopens anything
that has gone idle.

## Safety

- Swoopr asks before steps that send, delete, pay, submit or can't be undone.
- Text on the screen is treated as data, never as instructions to Swoopr.
- When a window is named in your request, input is refused unless that window has focus.
- Swoopr stops and asks you when it meets a CAPTCHA, a password or a verification code. It never
  types passwords.
