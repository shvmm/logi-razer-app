# Mouse Control: app guide

[Back to the README](../README.md)

Mouse Control is a page in your browser plus a small helper program on your PC. It controls four mice, chosen from the dropdown at the top of the page:

| Mouse | Connection | USB ID | Protocol |
| --- | --- | --- | --- |
| Razer Cobra | wired | `1532:00A3` | Razer |
| Razer DeathAdder V2 Mini | wired | `1532:008C` | Razer |
| Logitech G304 LIGHTSPEED | LIGHTSPEED receiver | `046D:C53F` or `046D:C539` (mouse ID `4074`) | HID++ 2.0 |
| Logitech G502 HERO | wired | `046D:C08B` | HID++ 2.0 |

All four were checked on real mice:

- Razer: all 14 read-only queries on a DeathAdder V2 Mini running firmware 1.02.01.
- Logitech: everything the app does, on a G304 running firmware RQM 68.00 build 0011 and a G502 HERO running U1 27.03 build 0010.

The dropdown marks a mouse that isn't plugged in; for the G304 that means its receiver. The page remembers the mouse and tab you used last. You can also open a tab directly by adding `#performance`, `#lighting`, `#buttons` or `#info` to the address.

The version badge at the top right links to this repository. If it says **Restart the helper**, the helper that's running is older than the page: close its window and start it again.

## Contents

- [Razer Cobra and DeathAdder V2 Mini](#razer-cobra-and-deathadder-v2-mini)
- [Logitech G304 and G502 HERO](#logitech-g304-and-g502-hero)
- [How saving works](#how-saving-works)
- [Start-up options](#start-up-options)
- [Command-line tools](#command-line-tools)
- [Tests](#tests)
- [Files](#files)
- [Why a local helper](#why-a-local-helper)
- [Safety](#safety)

## Razer Cobra and DeathAdder V2 Mini

The two Razer mice share one configuration protocol. See the [Razer protocol notes](razer-protocol.md) for how it was worked out.

- **DPI** with separate X and Y values, 200–8500. The Cobra resets to 1600 DPI below 200, so lower values are blocked.
- **DPI stages**: up to 5, with the active stage selectable.
- **Polling rate**: 125, 500 or 1000 Hz.
- **Logo lighting**: static, breathing (random, one or two colours), spectrum, reactive and off.
- **Brightness** in the mouse's own 256 steps, shown as `level/255` with the rounded percentage.
- **Info**: saved and active copies of each setting, both firmware getters, the device mode, the USB descriptors and every HID collection, the raw capability and sensor replies, the published specifications, and what can't be read at all.
- **Diagnostics**: saves a read-only JSON report.

## Logitech G304 and G502 HERO

| | G304 | G502 HERO |
| --- | --- | --- |
| DPI (one value for both axes) | 200–12000, steps of 50 | 100–25600, steps of 50 |
| DPI stages | up to 5 | up to 5, plus a **sniper stage** used while a button set to DPI shift is held |
| Polling rate | 125, 250, 500, 1000 Hz | 125, 250, 500, 1000 Hz |
| Lighting | none (status LED, see below) | two RGB zones, the **DPI lights** and the **G logo** |
| Programmable buttons | 6 | 11 |
| Onboard profiles | 1 | 5 (only the active one is changed) |
| Battery | 1 AA, level shown beside the mouse picture | wired |

### DPI indicators

- **G304:** its single LED shows the DPI stage in a fixed colour: 1 yellow, 2 white, 3 red, 4 pink/purple, 5 blue. It glows blue for a while at power-on. The page shows each stage's colour next to it, and the mouse picture glows in the active stage's colour.
- **G502:** three tilted slats, small to large from left to right, show the active stage. Stage 1 lights the large one, 2 the large and medium, 3 all three, 4 the medium and small, 5 only the small one. The firmware sets the pattern; the DPI lights' zone only sets its colour. The DPI stages list shows each stage's pattern in the current colour.

### G502 lighting

- Choose **Both**, **DPI lights** or **Logo**, then static, breathing, colour cycle or off.
- Breathing and colour cycle take a period of 1–20 s in 0.5 s steps, and a brightness in the mouse's own 100 steps, shown as `level/100`. Static and off have no brightness, so the slider shows `–/100` for them.
- Without saving, a change lasts until the mouse is unplugged. With saving, it's also stored in the active profile.
- Windows Dynamic Lighting (`logi_lamparray_service`) can take the G502's lights over. If your settings don't stick, turn the G502 off under Settings > Personalization > Dynamic Lighting.

The G304's firmware lists colour effects and its profile has lighting entries, but writing them changed nothing visible, so it has no Lighting tab. The Info tab shows those entries read-only.

### Buttons

The **Buttons** tab lists what each button does in the active profile, next to its factory function, on the normal layer and the G-Shift layer. A • marks a button that no longer does its factory function. **Change** loads a button into the editor, where you can assign:

- **A key combination.** Click the box and press it, for example Ctrl+C. For combinations that Windows or the browser keep for themselves, such as Win+L or Alt+Tab, tick the modifiers and pick the key instead. Left and right Ctrl, Shift, Alt and Win are all available.
- **A mouse button**: left, right, middle, back or forward.
- **A media key**: volume, play/pause, track controls, calculator, browser keys and more.
- **A DPI or profile function**: DPI up, down, cycle or shift, G-Shift, profile switching, and on the G304 "Show battery level".
- **Disabled**, or **Factory** to put the original assignment back.

A change that would leave no button doing a left click asks for confirmation first. Macros are shown but can't be created or edited.

### Info tab

The Info tab has one sub-tab per section, and each section scrolls on its own. It lists everything the mouse (and, for the G304, its receiver) reports:

- Name, IDs and firmware, and the battery (G304).
- Live DPI, stage and polling rate, and the sensor's range.
- The active onboard profile in full: stages, power-on and sniper stages, polling, lighting, every button binding, the G-Shift layer, the checksum and the raw bytes.
- A summary of the other saved profiles and the factory profile.
- The onboard memory layout and the lighting zones.
- The receiver's records (G304).
- Every HID collection, and every HID++ feature the mouse lists.

**Copy all details** copies every section, not only the one showing.

## How saving works

**Save changes to the mouse's memory**, at the bottom of the page, decides whether a change is also stored in the mouse.

On the Razer mice, turning it off sends DPI, stage, lighting and brightness changes as live-only. Polling rate has no live or stored choice.

On the Logitech mice:

- **DPI, the active stage and G502 lighting** change live. With saving on, they're also stored in the active onboard profile.
- **Stages, the sniper stage, button assignments and polling rate** exist only in the onboard profile, so they need saving on. Without it, the page explains and changes nothing. Both mice refuse live polling-rate changes while they use their onboard memory.
- **Every save rewrites the active profile** (255 bytes on the G304, 256 on the G502). The old profile is first copied to `g304-backups\` or `g502-backups\` next to the app. The new one is then read back and compared, and the old one is written back if they differ. Each mouse also keeps read-only factory profiles that it falls back to if the saved one is unusable.
- **Saving makes the mouse reload its profile**, which also reloads the G502's saved lighting into both zones. The app then puts back the lighting you had, so a save never changes what you see.
- **To undo a save**, close the app first, then write a backup back from PowerShell:

  ```powershell
  py -3.14 .\logitech_hidpp.py --device g502 restore-profile .\g502-backups\<file>.bin
  ```

The backup folders stay on your PC; they aren't part of this repository.

After every change, the page shows what the mouse reports back, not just what was asked for. The picture on the left is an approximation drawn in the browser, not a photo of the mouse.

## Start-up options

The app is pinned to **Python 3.14** (`py -3.14`, 64-bit preferred), because `hidapi` doesn't install on Python 3.15. `cobra_web.py` refuses to talk to the mouse on any other version, and **Start Cobra Control.bat** looks for 3.14 specifically, even if a newer Python is your default. Run only one copy at a time.

```powershell
py -3.14 .\cobra_web.py [options]
```

| Option | Effect |
| --- | --- |
| `--demo` | Simulated mice, no USB access. Useful for trying the page. |
| `--device g502` | Mouse selected at start-up: `cobra` (default), `da-v2-mini`, `g304` or `g502`. The dropdown can switch at any time. |
| `--port 8766` | Use another port if 8765 is taken. |
| `--no-browser` | Don't open the browser automatically. |
| `--delay-ms`, `--timeout-ms`, `--path` | Transport options for the Razer mice, as in `razer_cobra.py`. |

## Command-line tools

The app's protocol code also works on its own.

`logitech_hidpp.py`, with `--device g304` (default) or `--device g502`:

- `info`: current settings.
- `details`: everything the Info tab shows.
- `diagnostics`: a read-only report saved as `<device>-diagnostics.json`. Serial numbers are left out unless you add `--include-serial`.
- `restore-profile FILE`: writes a backup back.
- `--demo`: uses a simulated mouse.

`razer_cobra.py`, with `--device cobra` (default) or `--device da-v2-mini`, has its own command line and a small desktop window. See the [Razer protocol notes](razer-protocol.md#command-line).

## Tests

```powershell
py -3.14 -m unittest discover -s tests
```

The Logitech tests use simulated mice, and the Razer tests replay captured traffic, so neither touches a real mouse.

## Files

| File | Purpose |
| --- | --- |
| `Start Cobra Control.bat` | Starts the app with Python 3.14 and opens it in your browser |
| `cobra_web.py`, `cobra_web.html` | The local helper and its page |
| `razer_cobra.py` | Razer Cobra and DeathAdder V2 Mini protocol, command line and desktop window |
| `logitech_hidpp.py` | Logitech G304 and G502 HERO over HID++ 2.0, with a command line |
| `tests/` | Tests, and the captured Cobra traffic the Razer tests replay |
| `docs/` | This guide, the Razer protocol notes, screenshots, and the Razer research files in `docs/research/` |

## Why a local helper

Chrome's WebHID API can talk to some USB devices directly. Since Chrome 153, though, Chrome on Windows blocks the HID feature reports that Razer mice use for their settings, and other Razer web configurators broke the same way. Firefox and Safari don't support WebHID at all.

So the page talks to a small helper on your own PC, which does the USB work with `hidapi`. This works in any browser, and one helper serves all four mice.

## Safety

- The helper listens on `127.0.0.1` only, so other devices on your network can't reach it.
- It answers only requests addressed to `127.0.0.1:<port>` or `localhost:<port>`, which blocks DNS-rebinding tricks.
- Every request must carry a random token that's generated at start-up and written into the page. Other websites open in your browser can't read it, so they can't change your mouse.
- Diagnostics are read-only for all four mice, and leave out serial numbers unless you tick the box.
