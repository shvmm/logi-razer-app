# Cobra Control: web app

A browser interface for `razer_cobra.py` (revision 2.2.0) and `logitech_hidpp.py` (revision 1.1.0). It controls four mice, chosen from the dropdown at the top of the page:

- **Razer Cobra wired** (USB `1532:00A3`)
- **Razer DeathAdder V2 Mini** (USB `1532:008C`)
- **Logitech G304 LIGHTSPEED**, through its LIGHTSPEED receiver (USB `046D:C53F` or `046D:C539`; the mouse's wireless ID is `4074`)
- **Logitech G502 HERO**, wired (USB `046D:C08B`)

The two Razer mice speak the same configuration protocol. All 14 read-only queries were confirmed on a DeathAdder V2 Mini running firmware 1.02.01. The two Logitech mice speak Logitech's HID++ 2.0, handled by `logitech_hidpp.py`. Everything it does was checked on these mice:

- a G304 running firmware RQM 68.00 build 0011;
- a G502 HERO running firmware U1 27.03 build 0010.

The dropdown marks a mouse that isn't plugged in; for the G304 that means its receiver. The page remembers which mouse you used last, and start-up picks that mouse if it's plugged in.

For the Razer mice it has the same controls as the desktop GUI:

- DPI with separate X/Y values, limited to 200–8500.
- DPI stages (up to 5, with the active stage selectable).
- Polling rate.
- Logo lighting: static, breathing (random, one or two colours), spectrum, reactive and off.
- Brightness in the mouse's own 256 steps, shown as `level/255` with the rounded percentage.
- An Info tab with everything the mouse and its USB descriptors report, and a **Copy all details** button:
  - Saved and active copies of DPI, stages, lighting and brightness.
  - Both firmware getters and the device mode.
  - USB IDs, names, device release, serial string and every HID collection.
  - The raw capability and sensor replies.
  - The published specifications.
  - What can't be read at all.
- Saving the read-only diagnostics JSON.

The protocol code is not duplicated. `cobra_web.py` imports `razer_cobra.py` and `logitech_hidpp.py` from the same folder and calls the same tested methods.

## Logitech G304 and G502 HERO

Both Logitech mice get the same tabs, adjusted to what each can do:

| | G304 | G502 HERO |
| --- | --- | --- |
| DPI (one value for both axes) | 200–12000, steps of 50 | 100–25600, steps of 50 |
| DPI stages | up to 5 | up to 5, plus a **sniper stage** used while a button set to DPI shift is held |
| Polling rate | 125, 250, 500, 1000 Hz | 125, 250, 500, 1000 Hz |
| Lighting | none (status LED, see below) | two RGB zones, the **DPI lights** and the **G logo**: static, breathing, colour cycle or off, with a 1–20 s period and brightness (100 steps, shown as `level/100`) for breathing and colour cycle |
| Onboard profiles | 1 | 5 (only the active one is changed here) |
| Programmable buttons | 6 | 11 |
| Battery | 1 AA, level shown on the left panel | wired |

**G304 lighting.** The G304's LED is a status light. It shows the DPI stage in a fixed colour (1 yellow, 2 white, 3 red, 4 pink/purple, 5 blue) and glows blue for a while at power-on. The page shows each stage's colour next to it, and the mouse picture on the left glows in the active stage's colour. The firmware lists colour effects and the profile has lighting entries, but writing them changed nothing visible, so the G304 has no Lighting tab and the Info tab shows those entries read-only.

**G502 lighting.** Choose **Both**, **DPI lights** or **Logo** above the effect. The three DPI lights, parallel tilted slats from large to small, show the active stage: stage 1 lights the large one, 2 large and medium, 3 all three, 4 medium and small, 5 only the small one. The firmware sets this pattern; the zone's lighting only sets the colour. The Stages tab shows each stage's pattern next to it, in the DPI lights' current colour. The mouse calls the DPI-light zone "primary"; which zone is which was confirmed by eye on a real G502 HERO. Without saving, a change lasts until the mouse is unplugged. With saving, it's also stored in the active profile. Writing a profile makes the G502 reload both zones' saved lighting, so after every save (lighting, DPI, stages or polling rate) the app puts back the lighting you had. A zone's lighting is stored in its own slot. On the G502 the profile's first lighting entry is the logo's and the second is the DPI lights', the opposite of the mouse's zone numbers. Windows Dynamic Lighting (`logi_lamparray_service`) can take the G502's lights over. If your settings don't stick, turn the G502 off under Settings > Personalization > Dynamic Lighting.

**Buttons (G304 and G502).** The **Buttons** tab lists what each button (6 on the G304, 11 on the G502) does in the active profile, next to its factory function, for the normal layer and the G-Shift layer. **Change** loads a button into the editor. You can assign a key combination: click the box and press it (for example Ctrl+C), or tick the modifiers and pick the key for combinations Windows keeps to itself, such as Win+L. You can also assign a mouse button, a media key, a DPI or profile function, Disabled or the factory assignment. Assignments live only in the onboard profile, so saving must be on, and the old profile is copied to `g304-backups` or `g502-backups` first. DPI and profile functions are written with the same filler bytes the mouse's own factory profile uses. A change that would leave no button doing a left click asks for confirmation. Macros are shown but not edited.

**Info tab.** It lists everything the mouse (and, for the G304, its receiver) reports:

- Name, IDs and firmware.
- Battery (G304).
- Live DPI, stage and polling rate, and the sensor's range.
- The active onboard profile in full: stages, power-on and sniper stages, polling, lighting, every button binding (keys shown as, for example, `Ctrl+V`), the G-Shift layer, the checksum and the raw bytes.
- A summary of the other saved profiles and the factory profile.
- The onboard memory layout.
- The lighting zones and their effects.
- The receiver's records (G304).
- Every HID collection, and every HID++ feature the mouse lists.

How saving works on both:

- **DPI and the active stage** change live. With **Save changes to the mouse's memory** ticked, a DPI change also replaces the active stage's value in the onboard profile.
- **Stages, the sniper stage and polling rate** exist only in the onboard profile, so they need saving ticked. Without it, the page explains and changes nothing. (Both mice refuse live polling-rate changes while they use their onboard memory.)
- **Every save rewrites the active profile's sector** (255 bytes on the G304, 256 on the G502). Before writing, the old sector is copied to `g304-backups\` or `g502-backups\`. Afterwards the new sector is read back and compared, and the old one is written back if they differ. Each mouse also keeps read-only factory profiles that it falls back to if the saved one is unusable.
- **Saving makes the mouse reload its profile**, so the G502's lights switch to the profile's saved lighting.
- **To undo a save**, close the web app first, then write a backup back from PowerShell:

  ```powershell
  py -3.14 .\logitech_hidpp.py --device g502 restore-profile .\g502-backups\<file>.bin
  ```

- The page shows button assignments, macros and the other profiles but doesn't change them.
- The G304's power-mode reply (HID++ feature `0x8090`, Performance or Endurance) isn't documented, so it's shown as raw bytes and not changed.

`logitech_hidpp.py` also works on its own, with `--device g304` (default) or `--device g502`:

- `info`: current settings.
- `details`: everything the Info tab shows.
- `diagnostics`: a read-only report saved as `<device>-diagnostics.json`, with serial numbers hidden unless you add `--include-serial`.
- `restore-profile`: writes a backup back.
- `--demo`: uses a simulated mouse.

The tests in `test_logitech_hidpp.py` use the simulated mice, so they never touch your real ones:

```powershell
py -3.14 -m unittest test_logitech_hidpp
```

## Start it (Windows 11)

**Python version:** the app is pinned to **Python 3.14** (`py -3.14`, 64-bit preferred), because `hidapi` doesn't install on Python 3.15. `cobra_web.py` refuses to talk to the mouse on any other version, and the launcher looks for 3.14 specifically, even if a newer Python is your default.

Keep these files together in one folder:

- `razer_cobra.py`
- `logitech_hidpp.py`
- `cobra_web.py`
- `cobra_web.html`
- `Start Cobra Control.bat`

Close Razer Synapse and Logitech G HUB first, then double-click **Start Cobra Control.bat**. It installs `hidapi` if needed, starts the helper and opens `http://127.0.0.1:8765` in your browser. Keep the console window open while you use the page. Close the window or press Ctrl+C to stop. Run only one copy at a time.

From PowerShell instead:

```powershell
py -3.14 -m pip install --upgrade hidapi
py -3.14 .\cobra_web.py
```

Options:

| Option | Effect |
| --- | --- |
| `--demo` | Simulated mice, no USB access. Useful for trying the page. |
| `--device g502` | Mouse selected when the helper starts: `cobra` (default), `da-v2-mini`, `g304` or `g502`. The page's dropdown can switch at any time. |
| `--port 8766` | Use another port if 8765 is taken. |
| `--no-browser` | Don't open the browser automatically. |
| `--delay-ms`, `--timeout-ms`, `--path` | Same transport options as `razer_cobra.py` (Razer mice only). |

## Why a local helper and not a pure browser page

Chrome's WebHID API can talk to some USB devices directly. Since Chrome 153, though, Chrome on Windows blocks the HID feature reports that Razer mice use for their settings. Other Razer web configurators broke the same way. Firefox and Safari don't support WebHID at all.

So the page talks to a small server on your own computer, and that server does the USB work with `hidapi`, exactly as the desktop GUI does. This works in any browser. The same helper serves the Logitech mice, so you only run one program.

## Safety

- The server listens on `127.0.0.1` only, so other devices on your network can't reach it.
- It answers only requests addressed to `127.0.0.1:<port>` or `localhost:<port>`. This blocks DNS-rebinding tricks.
- Every API call must carry a random token that is generated at start-up and written into the page. Other websites open in your browser can't read that token, so they can't change your mouse settings.
- Diagnostics are read-only for all four mice, and leave out serial numbers unless you tick the box.

## Notes

- **Save changes to the mouse's memory** matches the GUI checkbox. For the Razer mice, turning it off sends DPI, stage, lighting and brightness changes as live-only (`--temporary`); polling rate has no live/stored option.
- After each change, the page shows what the mouse reports back, not just what was requested.
- The preview on the left shows the lighting the mouse reports, as an approximation drawn in the browser. It isn't a photo of the mouse.
- The Razer command line takes the same choice: `py -3.14 razer_cobra.py --device da-v2-mini info`. Without `--device` it controls the Cobra, as before.
- Only one program should talk to a mouse at a time. Close the desktop GUI, Synapse and G HUB while the web app is running.
