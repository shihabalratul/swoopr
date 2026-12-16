# The on-screen layer

Swoopr stays out of the way. Most of the time all you see is a small strip, the **Horizon lip**,
in the middle of the bottom edge of the screen. Replies are spoken, so there are no chat bubbles.

## The lip

The lip's height shows how much Swoopr needs from you.

| State | What you see |
|---|---|
| Idle | A small dark lip with a lime dash |
| Listening | The lip opens into a shelf while you speak |
| Working | The lip closes and a thin lime light runs along the bottom edge |
| Speaking | A single line traces the voice reply |
| Confirm | The shelf rises with a lime top edge and asks before a risky step, e.g. "Delete 14 files?" |

## Marks

Swoopr can draw on the screen to show you something: "show me where the export button is".

- Shapes: circle, box, underline, arrow, and short labels.
- They draw on in about a quarter of a second, stay a few seconds, then fade.
- Clicks pass straight through them to the app underneath.
- At most a few are shown at once, and labels are placed so they do not cover nearby text.
- Swoopr hides its own marks whenever it looks at the screen, so they never confuse it.

## Look

The colours are Ink `#0D1014`, Slate `#1D2329`, Stone `#E7E8E3` and one accent, Signal lime
`#C6F36B`. Text uses Space Grotesk, with JetBrains Mono for keys. Both fonts ship with Swoopr under
the SIL Open Font License; their licence files are in `src/swoopr/ui/fonts/`.

Set `SWOOPR_OVERLAY=0` to turn the layer off.
