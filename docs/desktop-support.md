# Desktop support

Swoopr is built for every Linux desktop. This page lists what works where and what each
permission is for.

## Permissions

`swoopr setup` offers each permission as a toggle and asks for your system password at most once.
You can change them later with `swoopr settings`.

| Permission | Why Swoopr needs it |
|---|---|
| Accessibility | To read buttons, fields and labels as text |
| Input | Swoopr's own virtual mouse and keyboard, so it can type and click in any app without extensions |
| Screen capture | Only for vision mode. On Wayland you approve screen sharing once; after that it starts silently |
| Microphone | Voice commands (speech recognition runs locally by default) |
| Window helper (GNOME only) | To see every open window, know which one is in front and bring the right one forward at once |

## By desktop

| | GNOME (Wayland) | KDE Plasma | wlroots (Hyprland, Sway…) | X11 |
|---|---|---|---|---|
| Read and act through accessibility | ✅ | ✅ | ✅ | ✅ |
| Vision mode (screenshots + pixel actions) | ✅ tested | expected | expected | expected |
| On-screen strip and marks | ✅ tested (via XWayland) | planned: layer-shell | planned: layer-shell | expected |

"Tested" means checked on a real desktop; "expected" means the same code paths should work but
have not been tried yet.

## Notes for GNOME on Wayland

- GNOME on Wayland does not tell other programs which windows are open or which one is in
  front, and does not let them bring a window forward. Swoopr's setup therefore installs a small
  GNOME Shell extension (the window helper) into your own extensions folder and turns it on; no
  password is needed. GNOME only loads a newly installed extension when you log in, so it starts
  working after you log out and back in once. You can turn it off in Swoopr's settings.
- Without the helper Swoopr still works: it switches windows through the overview, like a person
  would, but apps that do not report focus (Chrome, Electron apps) are slower to switch to.
- On Wayland, apps report element positions relative to their own window, and GNOME does not
  say where windows are. To mark something on screen precisely, Swoopr takes a screenshot first.
- The on-screen layer runs through XWayland, which GNOME includes by default. It stays above
  normal and fullscreen windows, and clicks pass through it.
- Swoopr's virtual keyboard currently assumes a US keyboard layout. With another layout it falls
  back to slower typing.

## Multiple monitors

Single-monitor setups are tested. Support for several monitors (capturing every screen and moving
the pointer across all of them) is in progress.
