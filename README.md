# Mouse Control

Configure your mouse from the browser, without Razer Synapse or Logitech G HUB: DPI and DPI stages, polling rate, lighting, button assignments, and everything the mouse reports about itself.

Supported mice: **Razer Cobra** (wired), **Razer DeathAdder V2 Mini**, **Logitech G304 LIGHTSPEED** and **Logitech G502 HERO**.

<table>
  <tr>
    <td><img src="docs/screenshots/g502-performance.png" alt="G502 HERO: DPI and DPI stages, with the mouse's three-light DPI indicator next to each stage"><br><sub>DPI and stages (G502 HERO)</sub></td>
    <td><img src="docs/screenshots/g502-buttons.png" alt="G502 HERO: every button's assignment next to its factory function"><br><sub>Button assignments (G502 HERO)</sub></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/g502-lighting.png" alt="G502 HERO: lighting for the DPI lights and the logo, with brightness"><br><sub>Lighting (G502 HERO)</sub></td>
    <td><img src="docs/screenshots/g304-info.png" alt="G304: device details under sub-tabs, with the battery level beside the mouse"><br><sub>Device details (G304)</sub></td>
  </tr>
</table>

## Run it

You need Windows 11 and [Python 3.14](https://www.python.org/downloads/). Python 3.15 won't work, because `hidapi` doesn't install on it yet.

1. [Download this repository](https://github.com/shvmm/logi-razer-app/archive/refs/heads/main.zip) and unzip it, or clone it.
2. Close Razer Synapse and Logitech G HUB, so only one program talks to the mouse.
3. Double-click **Start Cobra Control.bat**. It installs `hidapi` if needed and opens the app at http://127.0.0.1:8765.
4. Pick your mouse from the dropdown at the top.

Keep the console window open while you use the app. Close it to stop.

From PowerShell instead:

```powershell
py -3.14 -m pip install --upgrade hidapi
py -3.14 .\cobra_web.py
```

To try the app without a mouse, add `--demo` for simulated mice.

## More

- [App guide](docs/web-app.md): what each mouse supports, how saving and profile backups work, the start-up options, the command-line tools and the tests.
- [Razer protocol notes](docs/razer-protocol.md): how the Razer protocol was worked out and verified, with the packet layouts and the `razer_cobra.py` command line.
