# How Swoopr works

```
voice / text
   → planner model: plans several steps per call, streamed one step at a time
   → executor: finds each step's target, acts, and checks the result locally
   → re-plans only when the screen does not look as expected
   → remembers tasks that worked and replays them next time
```

## Seeing and acting like a person

Swoopr works the way you do: it **looks at the screen** and uses a **real mouse and keyboard**.
It moves, clicks, double-clicks, drags, scrolls (a little, a lot, slowly), hovers, holds keys,
types and presses shortcuts in any app: browsers, editors, chat apps, games, video editors,
anything you can use yourself. Nothing is written for one particular app.

- **What it sees:** frames from a silent screen stream (approved once on Wayland, no flash or
  shutter sound). When an app also describes itself to screen readers (the accessibility tree),
  Swoopr reads that text too, because it is a quick way to find a button by its name.
- **What it does:** every action goes to the screen with Swoopr's own virtual mouse and keyboard.
  The accessibility tree only helps it find things; Swoopr never relies on it to act. If a step
  does not change the screen the way it should, Swoopr looks again and does it by hand.
- **One look, then act:** the model gets the screen and the element list together in its first
  call, so it can act right away instead of asking for a screenshot first.
- **Another way at once:** risky steps come with a second way to do them. If the first way
  changes nothing on screen, Swoopr switches to the second one immediately, without asking the
  model again. If a whole plan changes nothing, the model is told so and tries something else.
- **Switching windows:** Swoopr always knows which windows are open and switches to the one you
  name directly, instead of cycling through windows.

## Planning

- The **planner** (any OpenAI-compatible model) turns your request into a few steps, such as
  "click the address bar", "type the address", "press Enter". The first step starts as soon as
  it arrives, and planning already begins while Swoopr is still deciding whether you were talking
  to it.
- A request with several parts ("open Chrome, go to wikipedia.org and search for Linux") is
  first split into small parts done one after another, each on the screen the last one left.
  The first part starts while the rest is still being split, and a simple part ("open Chrome")
  happens at once without the planner.
- The planner knows which windows are open and which apps are installed (and what they are
  for), so "open a 3D design app" or "tell Claude hi" go straight to the right one.
- After each step Swoopr checks the screen. Only when something looks wrong does it ask the
  planner again.
- The parts of each request that never change (the instructions, the list of apps) come first,
  so the model provider can serve them from its cache: cheaper and quicker.
- Model providers are sometimes slow for a few minutes. With a backup model set, Swoopr also
  asks the backup when the main model has not started answering after about a second, and uses
  whichever answers first.
- Simple commands (open an app or a website, scroll, go back) skip the model entirely and happen
  at once.
- Swoopr remembers what you asked during the session: the last two hours word for word, anything
  older as a short summary. So "now send it", "not that one" or "the same file as before" make
  sense. It is cleared when Swoopr quits.
- On every step the planner sees every step of the task so far and the whole window it works in
  (up to `SWOOPR_SCREEN_NODES` elements, 800 by default), not just the top of a long page.
- Long jobs (filling in a form, registering for an event) start with a short to-do list of the
  parts of the job. Every planning call sees the list with the finished parts ticked off, so
  Swoopr knows where it is.
- Swoopr keeps going as long as it makes progress. It gives up only when several tries in a row
  fail without finishing any part of the job (or, as a safety net, after 150 actions or 15
  minutes).
- When it needs something only you know (which ticket type, a phone number), it shows the
  question on the strip and waits about 30 seconds for your spoken answer, then carries on. With
  no answer it stops and leaves the rest to you.
- If you pause mid-sentence ("go to the..."), Swoopr waits for the rest instead of acting on
  half a sentence. A correction while it works ("no, the other one") changes the current task;
  a new request ("also open my mail") waits until the current one is done, and "okay" or "yes"
  while it works changes nothing.

## Remember and replay

When a task succeeds, Swoopr stores its steps. The next time you ask for the same thing in the
same app, it replays them without calling a model. A replay in vision mode only runs when the
screen looks the same as the first time, and Swoopr checks that the end result looks the same
too. If anything differs, it falls back to planning.

"The same thing" means the same words, give or take punctuation and openers like "okay",
"now" or "please". What Swoopr remembers about the session doesn't count, so "open the
terminal" said again an hour later still matches. Two kinds of runs are never stored:
corrections ("no, the other one"), which only mean something at that moment, and jobs where
you answered a question partway, so a replay never reuses your answer without asking.

## Warm start

At launch Swoopr opens the screen stream, its input devices and the model connection in advance,
so your first command does not wait for them. While you are still talking, it reopens anything
that has gone idle.

## Safety

- Swoopr asks before steps that send, delete, pay, submit or can't be undone.
- Text on the screen is treated as data, never as instructions to Swoopr.
- Before typing or clicking, Swoopr makes sure the window you meant is in front, so your words
  never land in the wrong app.
- Swoopr stops and asks you when it meets a CAPTCHA, a password or a verification code. It never
  types passwords.
