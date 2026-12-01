# Mouse Control

A browser app for four mice, picked from a dropdown:

- Razer Cobra wired
- Razer DeathAdder V2 Mini
- Logitech G304 LIGHTSPEED
- Logitech G502 HERO

On Windows 11 with Python 3.14, double-click **Start Cobra Control.bat**. See [README_WEB.md](README_WEB.md) for setup, what each mouse supports and how saving works.

| File | Purpose |
| --- | --- |
| `cobra_web.py`, `cobra_web.html`, `Start Cobra Control.bat` | The web app: a local helper on 127.0.0.1 and its page |
| `razer_cobra.py` | Razer Cobra and DeathAdder V2 Mini protocol, command line and desktop GUI (revision 2.2.0) |
| `logitech_hidpp.py` | Logitech G304 and G502 HERO over HID++ 2.0, with a command line |
| `test_razer_cobra.py`, `test_logitech_hidpp.py` | Tests; the Logitech tests use simulated mice |
| `g304-backups/`, `g502-backups/` | Onboard-profile backups saved before each write; the oldest file in each folder is that mouse's original profile |

Revision 2.2.0 of `razer_cobra.py` is pinned to Python 3.14, because `hidapi` doesn't install on 3.15. It adds the DeathAdder V2 Mini (`--device da-v2-mini`). The notes below describe revision 2.1.1 and still apply to the Cobra.

---

**Razer Cobra wired controller, revision 2.1.1**

This updates the supplied `razer_cobra.py` using the extracted DeathAdder V2 Mini 1.02.01 firmware, the wired Cobra routes in OpenRazer source, and the supplied Windows 11 Cobra diagnostic capture. The two firmware implementations are treated as related. All 14 diagnostic getters succeeded on the user's Cobra, including the extra firmware-derived queries.

The controller is one Python file. It needs Python 3.9 or newer and the `hidapi` package. The GUI uses Python's bundled tkinter. The hardware capture verifies the read commands; setting changes and persistence across unplugging still need physical testing.

Revision 2.1.1 limits all DPI setting controls to **200–8500 DPI**, for each axis and each stage. The user observed that setting a value below 200 resets the Cobra to 1600 DPI. The GUI's DPI spinners now start at 200, and manually entered values below 200 are rejected before any setting command is sent. Readback still preserves the mouse's actual values, including the historical 100-DPI stage in the capture below.

The supplied capture, dated 22 October 2026 in the mouse host's local timezone, reports:

| Field | Captured result |
| --- | --- |
| Firmware | `1.00.04`, decoded from extended reply `01 00 04 00 00 00 00 00` |
| DPI | Live and stored values both `1000 × 1000` |
| DPI stages | `100 × 100`, `1000 × 1000`; stage 2 active, returned record IDs 1 and 2 |
| Polling | `1000 Hz` |
| Lighting | Spectrum, logo/RGB zone `04`, brightness `100%` |
| Queries | 14 of 14 successful, each on its first response |
| HID framing | 90-byte protocol reports inside 91-byte Windows HID replies, report ID `00` |

The handshake and 14 queries produced 15 valid request/reply pairs, with matching command IDs and checksums and no busy responses or retries. Reply latency was about 21–22 ms, so the default transport timing is retained. Equal live/stored values do not establish retention after a power cycle. These results confirm the queried protocol routes; they do not establish that Cobra and DeathAdder firmware binaries are interchangeable.

Revision 2.1 now displays the patch version using the verified extended firmware getter, with a fallback to the standard getter when the extended command is unsupported or rejected. It also reads the current lighting effect into the GUI and reports the effect after applying a lighting request. The firmware version and spectrum reply are covered by the actual captured bytes; decoding colours and reactive speed additionally follows the reference firmware's field layout.

On Windows 11, save `razer_cobra.py` in a folder, open PowerShell there, and run:

```powershell
py -3 -m pip install --upgrade hidapi
py -3 .\razer_cobra.py
```

To collect another diagnostic capture, exit other controller instances and Razer Synapse to avoid concurrent configuration commands, then run:

```powershell
py -3 .\razer_cobra.py diagnostics --output .\cobra-diagnostics.json
```

The resulting `cobra-diagnostics.json` records all HID collections, the selected collection, exact request/response bytes, checksums, timestamps, completed or unsupported commands, and decoding errors. The serial number is omitted by default. `--include-serial` adds it if needed later.

This command only queries configuration and capabilities. It does not set DPI, polling, lighting, calibration, device mode, or firmware. HID feature requests use `send_feature_report` to submit getter commands; that API name does not mean settings are being changed. There is no scan through unknown command IDs. A JSON report is still written if the dependency is missing or the mouse cannot be opened.

Fourteen fixed queries cover:

- Standard firmware version and an extended firmware version getter found in the reference image.
- Device mode and polling rate.
- Live and stored DPI, with separate X/Y values.
- Live and stored DPI stage arrays.
- Logo/RGB brightness, effect state, and lighting capabilities.
- Sensor capabilities, calibration state, and a sensor data getter from the reference firmware.

These queries all succeeded in the supplied capture, although other firmware revisions may reject some of them. Sensor and capability bytes remain raw where their meaning is unverified. In particular, calibration reply `00 04 00` contains a zero flag; it does not establish a lift-off distance of zero millimetres. No lift-off-distance setter or button-remapping command has been inferred from these bytes.

The main changes are:

| Area | Change |
| --- | --- |
| Breathing lighting | Removed an extra byte that shifted the mode and RGB fields. Single-colour requests now have exactly 9 argument bytes and dual-colour requests 12. |
| Wave request | Fixed the direction/speed field positions. It remains an advanced CLI option because the wired Cobra driver does not expose a wave control. |
| Lighting transaction IDs | Regular controls use `FF`; normal lighting/brightness uses `1F`; breathing uses `3F`, matching the Cobra-specific routes. |
| Lighting zone | Defaults to zone `04`, exposed as logo/RGB lighting for the wired Cobra. It no longer broadcasts every operation to guessed zones. |
| Reactive lighting | Added the documented effect with a colour and speed 1–4. |
| Classic fallback | Retired class `03` fallback. The inspected firmware dispatcher has no class `03` route. An old `--classic` invocation now gives a clear message instead of sending that command set. |
| Packet validation | Checks exact report length, response checksum, transaction ID, packet number, protocol, command, and declared data size. Accepts 90-byte replies and 91-byte replies containing report ID zero. |
| Busy handling | Polls after a single send. A pending/busy reply is not presented as completed data. Setting commands are not automatically replayed. |
| Interface selection | Tries each HID collection and closes unsuccessful handles; accepts a collection only after a valid firmware reply. |
| DPI stages | Preserves the original correct numbering: one-based active stage, zero-based transmitted record IDs. Adds separate X/Y values and retains returned record IDs and reserved bytes. |
| Firmware version | Uses extended command `00 / 87` to show the patch version; the Cobra capture decodes to `v1.00.04`. Falls back to the standard two-component getter on failure/unsupported status. |
| Input validation | Rejects malformed colours, invalid brightness, oversized arguments, invalid stage counts, and DPI outside 200–8500 on either axis or in any stage. DPI rounding uses deterministic nearest-50, with halfway values rounded upward. |
| Readback | CLI performance, brightness, and lighting setters display readback values. Lighting decoding retains the raw bytes and verifies the returned LED zone. Individual unavailable fields no longer stop the entire info display. |
| GUI | USB work runs on a single background worker. Current DPI, stages, polling, brightness, and lighting populate the controls, separate axes are available, and diagnostics can be saved from Info. |

The firmware-backed packet examples below show the argument fields within the 90-byte Razer report; the USB HID report-ID byte is separate:

| Operation | Class / command | Arguments |
| --- | --- | --- |
| DPI 1600 × 1200, stored | `04 / 05` | `01 06 40 04 B0 00 00` |
| Logo static green | `0F / 02` | `01 04 01 00 00 01 00 FF 00` |
| Logo single-colour breathing | `0F / 02` | `01 04 02 01 00 01 00 FF 00` |
| Logo dual-colour breathing | `0F / 02` | `01 04 02 02 00 02 00 FF 00 FF 00 00` |
| Logo reactive yellow, speed 3 | `0F / 02` | `01 04 05 00 03 01 FF FF 00` |
| Logo 50% brightness | `0F / 04` | `01 04 80` |

In the original script, the single-colour breathing helper appended seven bytes after a three-byte header while declaring nine bytes. The desired suffix is `01 00 01 RGB`, six bytes. Dual-colour breathing had the same one-byte displacement. The revised builder also prevents an arguments slice from silently exceeding its declared size.

The reference firmware's dispatcher at `0x78D4` checks the report XOR checksum and routes class `00` to `0x65A4`, class `04` to `0x68CC`, class `0B` to `0x7AC0`, and class `0F` to `0x61CC`. Unsupported classes return status `05`. The lighting copy routine at `0x7F48` consumes the fixed field positions shown above. Its checksum covers report bytes 2 through 87 and is stored at byte 88.

The reference DPI-stage getter emits one-based record IDs even though the setter accepts zero-based record IDs; this is why readback retains the returned IDs rather than demanding that they equal the transmitted ones. The active-stage field remains one-based, with zero also allowed in diagnostic decoding for devices that report a custom DPI selection that way.

Some OpenRazer paths accept a `BUSY` reply as success for compatibility. This controller first polls for a completed response. If the Cobra keeps returning busy, the diagnostic captures that behavior; it should be resolved from those bytes instead of interpreting an unfinished or echoed getter as real settings. The timeout controls polling loops; an operating-system HID call can itself take longer.

Useful commands:

```powershell
py -3 .\razer_cobra.py info
py -3 .\razer_cobra.py info --json
py -3 .\razer_cobra.py dpi 1600
py -3 .\razer_cobra.py dpi 1600 1200
py -3 .\razer_cobra.py stages 400 800 1600x1200 3200 --active 2
py -3 .\razer_cobra.py poll 1000
py -3 .\razer_cobra.py light static ff8800
py -3 .\razer_cobra.py light breathing 00ffcc
py -3 .\razer_cobra.py light breathing 00ffcc ff0066
py -3 .\razer_cobra.py light breathing
py -3 .\razer_cobra.py light spectrum
py -3 .\razer_cobra.py light reactive ff8800 --speed 2
py -3 .\razer_cobra.py light off
py -3 .\razer_cobra.py brightness 60
py -3 .\razer_cobra.py dpi 800 --temporary
py -3 .\razer_cobra.py devices
```

`--temporary` selects live rather than stored data for DPI, DPI stages, or lighting. The default retains the existing script's stored-setting behavior. Actual retention after unplugging needs a hardware check; an acknowledgement alone does not prove persistence.

The default lighting zone is `logo`. Other zones are explicit experiments:

```powershell
py -3 .\razer_cobra.py brightness 50 --led scroll
py -3 .\razer_cobra.py light static 00ff00 --led all
```

Those commands are not part of diagnostics and change lighting settings. The wired Cobra driver exposes the logo/RGB zone only. A shared handler accepting another zone ID does not establish a separately controllable LED on the Cobra.

Global transport options go before the command:

```powershell
py -3 .\razer_cobra.py --delay-ms 40 --timeout-ms 1000 diagnostics --output .\cobra-diagnostics.json
```

`--path` selects one exact collection path from diagnostics. `--transaction-id` overrides transaction IDs for a focused comparison. Keep the defaults for the first capture. The existing advanced `raw` command is retained, with argument-count validation and an optional declared size for getter requests:

```powershell
py -3 .\razer_cobra.py raw 04 85 00 --size 7
```

Validation completed for this revision:

- 30 offline Python regression tests passed. They cover fixed packet vectors, X/Y stage data, invalid inputs, corrupt/stale replies, busy polling, write replay prevention, HID interface cleanup, partial feature support, read-only diagnostic selection, serial omission, atomic JSON saving, full firmware-version decoding, lighting readback, and a byte-for-byte replay of all 15 captured Windows HID transactions through the real transport code with a fake device.
- 21 checks passed against an ARM emulation of the extracted firmware's report dispatcher, including all 14 diagnostic getters. A revised dual-colour breathing packet populated the expected colour fields in the emulated firmware's lighting structure.
- The emulator uses seeded RAM values. The LED renderer is stubbed, and it does not emulate USB enumeration, physical LEDs, the optical sensor, timing, or flash storage. These are reference-firmware parser checks, not Cobra hardware tests.
- The command-line diagnostic path was run without hidapi installed and correctly saved a useful failure report.
- The supplied Windows/HID capture confirms all 14 query paths, framing, checksums, transaction IDs, and the selected interface. No timing or transport adjustment was needed.
- The GUI compiles, but no display was available for visual GUI testing. The capture contains no setting commands, so physical control behavior and retention remain untested.

The standard-library regression suite can be run from the extracted bundle folder, without hidapi:

```powershell
py -3 -m unittest -v test_razer_cobra.py
```

`cobra_capture_fixture.json` contains the supplied capture's 15 request/reply pairs for offline regression testing, with host paths and identifiers removed. `evidence/reference-firmware-handler-checks.json` contains actual emulated request/reply pairs. `source-checksums.json` identifies the exact OpenRazer source texts inspected. The original firmware is unchanged and this controller contains no firmware flashing implementation.

For optional reproduction of the reference-firmware parser checks, the bundle includes the normalized firmware BIN and the isolated emulator exercise. This adds an analysis-only dependency, not a controller dependency:

```powershell
py -3 -m pip install unicorn
py -3 .\evidence\exercise_reference_firmware.py
```

That exercise writes a new `evidence/firmware-handler-checks.json`. It never opens a USB device.

Sources inspected on 21 October 2026:

- Supplied DeathAdder V2 Mini firmware, normalized BIN SHA-256 `46a87a6067df4e7dfc5c66c5e3885a3622fb3e3f2b9aa39b12c2e9ae61b7279e`.
- [OpenRazer wired Cobra routing](https://github.com/openrazer/openrazer/blob/master/driver/razermouse_driver.c).
- [OpenRazer protocol constructors](https://github.com/openrazer/openrazer/blob/master/driver/razerchromacommon.c).
- [OpenRazer report definitions](https://github.com/openrazer/openrazer/blob/master/driver/razercommon.h).
