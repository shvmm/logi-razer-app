#!/usr/bin/env python3
"""Logitech mice over HID++ 2.0, revision 1.1.0.

Two mice, chosen with --device:
  g304  Logitech G304 LIGHTSPEED, through its LIGHTSPEED receiver
        (USB 046D:C539 or 046D:C53F; the mouse's wireless product ID is 4074)
  g502  Logitech G502 HERO, wired (USB 046D:C08B)

Pinned to Python 3.14 like razer_cobra.py: hidapi does not install on 3.15.

Windows 11: py -3.14 -m pip install --upgrade hidapi
            py -3.14 logitech_hidpp.py --device g502 info
            py -3.14 logitech_hidpp.py --device g304 details
            py -3.14 logitech_hidpp.py --device g502 diagnostics --output g502-diagnostics.json
            py -3.14 logitech_hidpp.py --device g502 restore-profile g502-backups\\<file>.bin

What is changed, and where:
  * DPI and the active DPI stage can change live (HID++ 0x2201 and 0x8100).
  * DPI stages, the power-on stage, the DPI-shift (sniper) stage, polling rate
    and saved lighting live only in the active onboard profile (HID++ 0x8100).
    Changing them rewrites that one profile sector, the same way Logitech's
    software and libratbag do. Before every write the old sector is saved to
    <device>-backups/ next to this file, the new sector is read back and
    compared, and the old one is written back if the comparison fails. Each
    mouse also keeps factory profiles in read-only memory that it falls back
    to if a saved profile is unusable.
  * Both mice refuse live polling-rate changes while they use their onboard
    memory ("invalid argument").
  * G502 lighting can also change live (HID++ 0x8070), without saving.
  * G304 lighting is read-only: its LED is a status light that shows the DPI
    stage and the power-on glow; writing lighting entries changed nothing
    visible on a real G304.
Read-only diagnostics never write anything.
Checked on a G304 (firmware RQM 68.00 build 0011) and a G502 HERO (firmware
U1 27.03 build 0010) on 2026-12-01.
"""

import argparse
import json
import platform
import sys
import time
from datetime import datetime
from pathlib import Path

VERSION = "1.1.0"
VID = 0x046D
HERE = Path(__file__).resolve().parent
SW_ID = 0x0A                      # our software ID; 0 marks device notifications
RECEIVER = 0xFF                   # HID++ index of a receiver, and of a wired device
TIMEOUT_S = 2.0

RECEIVER_PIDS = {0xC539: "LIGHTSPEED receiver", 0xC53F: "LIGHTSPEED receiver"}
MODELS = {
    "g304": {
        "name": "Logitech G304 LIGHTSPEED", "transport": "receiver", "usb_pids": RECEIVER_PIDS,
        "wpids": {0x4074: "G304 / G305"}, "lighting": False, "remap": True,
        "button_names": ["Left button", "Right button", "Wheel click", "Back (side)", "Forward (side)",
                         "DPI button"],
        "led_note": "The G304's LED is a status light. It shows the DPI stage in a fixed colour "
                    "(1 yellow, 2 white, 3 red, 4 pink/purple, 5 blue, as seen on a real G304) and "
                    "glows blue for a while at power-on. The firmware still lists the lighting effects "
                    "below, but setting them changes nothing visible, so they are only read.",
    },
    "g502": {
        "name": "Logitech G502 HERO", "transport": "usb", "usb_pids": {0xC08B: "G502 HERO"},
        "lighting": True, "remap": True,
        # Profile button order, named by the label printed on the mouse. The
        # factory function of each (read from the mouse's factory profile) is
        # shown next to it, so each is easy to find.
        "button_names": ["Left button", "Right button", "Wheel click", "G4 (thumb)", "G5 (thumb)",
                         "G6 (thumb, sniper)", "G7 (next to the left button)",
                         "G8 (next to the left button)", "G9 (top)", "Wheel tilt right",
                         "Wheel tilt left"],
        # The mouse reports zone locations 1 "primary" and 2 "logo"; on a real
        # G502 HERO the primary zone is the DPI indicator lights.
        "zone_names": {1: "DPI lights", 2: "Logo"},
        # Which of the profile's two lighting entries (bytes 208 and 219) each
        # zone uses, by zone location. Measured on a real G502 HERO: the first
        # entry drives the logo and the second the DPI lights, the opposite of
        # the live zone numbers.
        "led_slots": {2: 0, 1: 1},
        "led_note": "Two RGB zones: the DPI indicator lights (which the mouse calls its primary zone) "
                    "and the G logo. The three DPI lights, parallel tilted slats from large to small, show the active stage: "
                    "1 large, 2 large and medium, 3 all three, 4 medium and small, 5 small (as seen "
                    "on a real G502 HERO). Saved lighting lives in the active onboard profile; live lighting "
                    "lasts until the mouse is unplugged or another program (such as Windows Dynamic "
                    "Lighting) changes it.",
    },
}
DEFAULT_DEVICE = "g304"

# HID++ 2.0 feature IDs used here
ROOT, FEATURE_SET, FW_INFO, NAME_TYPE = 0x0000, 0x0001, 0x0003, 0x0005
BATTERY, LED, ONBOARD, REPORT_RATE, MODE_STATUS, DPI = 0x1000, 0x8070, 0x8100, 0x8060, 0x8090, 0x2201

FEATURE_NAMES = {
    0x0000: "Root", 0x0001: "Feature set", 0x0003: "Device firmware information",
    0x0005: "Device name and type", 0x00C2: "Firmware update (signed DFU control)",
    0x1000: "Battery level status", 0x1300: "LED control", 0x1D4B: "Wireless device status",
    0x1801: "Manufacturing mode", 0x1802: "Device reset", 0x1803: "GPIO access",
    0x1805: "Out-of-box state", 0x1806: "Configurable device properties",
    0x1830: "Power modes", 0x1861: "Battery level calibration", 0x1890: "RF test",
    0x18A1: "LED test", 0x1DF3: "eQuad debug information", 0x1E00: "Enable hidden features",
    0x2201: "Adjustable DPI", 0x8060: "Adjustable report rate", 0x8070: "Colour LED effects",
    0x8090: "Mode status", 0x8100: "Onboard profiles", 0x8110: "Mouse button spy",
}
HIDPP20_ERRORS = {1: "unknown error", 2: "invalid argument", 3: "out of range", 4: "hardware error",
                  5: "internal error", 6: "invalid feature index", 7: "invalid function",
                  8: "busy", 9: "unsupported"}
HIDPP10_ERRORS = {1: "invalid sub-ID", 2: "invalid address", 3: "invalid value", 4: "connection failed",
                  5: "too many devices", 6: "already exists", 7: "busy", 8: "unknown device",
                  9: "resource error", 10: "request unavailable", 11: "invalid parameter value",
                  12: "wrong PIN code"}
BATTERY_STATUS = {0: "Discharging", 1: "Recharging", 2: "Almost full", 3: "Full",
                  4: "Slow recharge", 5: "Invalid battery", 6: "Thermal error"}
DEVICE_TYPES = {0: "Keyboard", 1: "Remote control", 2: "Numpad", 3: "Mouse", 4: "Touchpad",
                5: "Trackball", 6: "Presenter", 7: "Receiver"}
FW_TYPES = {0: "Application", 1: "Bootloader", 2: "Hardware", 3: "Touchpad", 4: "Optical sensor",
            5: "Soft device", 6: "RF companion", 7: "Factory application", 8: "RGB custom effect",
            9: "Motor drive"}
TRANSPORT_BITS = {0x01: "Bluetooth", 0x02: "Bluetooth Low Energy", 0x04: "LIGHTSPEED (eQuad)", 0x08: "USB"}
DEVICE_KINDS = {1: "Keyboard", 2: "Mouse", 3: "Numpad", 4: "Presenter", 8: "Trackball", 9: "Touchpad"}
POWER_SWITCH = {1: "Base (underneath)", 2: "Top case", 3: "Top right edge", 4: "Other",
                5: "Top left corner", 6: "Bottom left corner", 7: "Top right corner",
                8: "Bottom right corner", 9: "Top edge", 10: "Right edge", 11: "Left edge", 12: "Bottom edge"}
ONBOARD_MODES = {1: "Onboard memory (the mouse uses its saved profile)",
                 2: "Host mode (software on the computer controls the mouse)"}
ZONE_LOCATIONS = {1: "Primary", 2: "Logo", 3: "Left side", 4: "Right side", 5: "Combined"}
# Special button functions in onboard profiles (same table as libratbag).
SPECIALS = {1: "Scroll left", 2: "Scroll right", 3: "DPI up", 4: "DPI down", 5: "DPI cycle",
            6: "Default DPI", 7: "DPI shift (sniper)", 8: "Next profile", 9: "Previous profile",
            10: "Cycle profiles", 11: "G-Shift", 12: "Show battery level"}
MOUSE_BUTTONS = {0x0001: "Left click", 0x0002: "Right click", 0x0004: "Middle click",
                 0x0008: "Back", 0x0010: "Forward"}
MODIFIERS = [(0x01, "Ctrl"), (0x02, "Shift"), (0x04, "Alt"), (0x08, "Win"),
             (0x10, "Right Ctrl"), (0x20, "Right Shift"), (0x40, "Right Alt"), (0x80, "Right Win")]
KEYS = {**{0x04 + i: chr(ord("A") + i) for i in range(26)},
        **{0x1E + i: str(i + 1) for i in range(9)}, 0x27: "0",
        0x28: "Enter", 0x29: "Esc", 0x2A: "Backspace", 0x2B: "Tab", 0x2C: "Space", 0x2D: "-",
        0x2E: "=", 0x2F: "[", 0x30: "]", 0x31: "\\", 0x33: ";", 0x34: "'", 0x35: "`", 0x36: ",",
        0x37: ".", 0x38: "/", 0x39: "Caps Lock", **{0x3A + i: f"F{i + 1}" for i in range(12)},
        0x46: "Print Screen", 0x47: "Scroll Lock", 0x48: "Pause", 0x49: "Insert", 0x4A: "Home",
        0x4B: "Page Up", 0x4C: "Delete", 0x4D: "End", 0x4E: "Page Down", 0x4F: "Right arrow",
        0x50: "Left arrow", 0x51: "Down arrow", 0x52: "Up arrow", 0x53: "Num Lock",
        0x54: "Numpad /", 0x55: "Numpad *", 0x56: "Numpad -", 0x57: "Numpad +", 0x58: "Numpad Enter",
        **{0x59 + i: f"Numpad {i + 1}" for i in range(9)}, 0x62: "Numpad 0", 0x63: "Numpad .",
        0x64: "\\ (ISO)", 0x65: "Menu", **{0x68 + i: f"F{i + 13}" for i in range(12)}}
CONSUMER = {0x00E9: "Volume up", 0x00EA: "Volume down", 0x00E2: "Mute", 0x00CD: "Play/pause",
            0x00B5: "Next track", 0x00B6: "Previous track", 0x00B7: "Stop",
            0x0183: "Media player", 0x018A: "Email", 0x0192: "Calculator", 0x0194: "File explorer",
            0x0221: "Search", 0x0223: "Browser home", 0x0224: "Browser back",
            0x0225: "Browser forward", 0x0227: "Browser refresh", 0x022A: "Browser favourites",
            0x006F: "Screen brightness up", 0x0070: "Screen brightness down"}
# Mouse button masks the page offers, and the special functions it offers
# (G-Shift and the profile functions are kept; "Show battery level" is for
# wireless mice).
BINDING_TYPES = ("key", "mouse", "media", "special", "disabled", "default")
LED_MODES = {0x00: "off", 0x01: "static", 0x03: "spectrum", 0x0A: "breathing"}
LED_EFFECT_IDS = {0x0000: "Off", 0x0001: "Static colour", 0x0002: "Pulse", 0x0003: "Colour cycle",
                  0x0008: "Boot", 0x0009: "Demo", 0x000A: "Breathing", 0x000B: "Ripple"}
EFFECT_IDS = {"off": 0x00, "static": 0x01, "spectrum": 0x03, "breathing": 0x0A}
PERIOD_MS = (1000, 20000)
LED_READ_ONLY = ("The G304's LED only shows the DPI stage and the power-on glow, so its lighting "
                 "can't be changed.")


class DeviceError(RuntimeError):
    """Connection or transport problem with a user-readable message."""


class HidppError(DeviceError):
    """The receiver or mouse answered a request with an error code."""

    def __init__(self, what, code, hidpp10=False):
        table = HIDPP10_ERRORS if hidpp10 else HIDPP20_ERRORS
        self.code, self.hidpp10 = code, hidpp10
        super().__init__(f"{what}: {table.get(code, 'unknown error')} (error {code})")


def crc_ccitt(data):
    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def hexs(data):
    return bytes(data).hex(" ")


def rgb_hex(rgb):
    return "#" + bytes(rgb).hex()


def model_spec(key):
    if key not in MODELS:
        raise ValueError(f"Unknown Logitech mouse: {key!r}")
    return MODELS[key]


def present(key):
    """Is the mouse (or, for the G304, its receiver) plugged in? USB descriptors only."""
    import hid
    return any(hid.enumerate(VID, pid) for pid in model_spec(key)["usb_pids"])


def _path_text(path):
    return path.decode(errors="replace") if isinstance(path, bytes) else path


# --------------------------------------------------------------------------
# Transport: the HID++ short (0x10) and long (0x11) report collections
# --------------------------------------------------------------------------
class HidTransport:
    """Opens the HID++ collections of a receiver or a wired mouse. Windows lists
    them as separate HID devices.

    All I/O runs on one long-lived worker thread. hidapi on Windows keeps an
    overlapped read pending between calls, and Windows cancels pending I/O
    when the thread that issued it exits. The web helper serves each request
    on a new thread, so without this the next read fails with "read error"."""

    def __init__(self, device=DEFAULT_DEVICE, path=None):
        from concurrent.futures import ThreadPoolExecutor
        self.device = device
        self.kind = model_spec(device)["transport"]
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="hidpp")
        self.handles = {}
        try:
            self._pool.submit(self._open, path).result()
        except BaseException:
            self._pool.shutdown(wait=False)
            raise

    def _open(self, path):
        try:
            import hid
        except ImportError as exc:
            raise DeviceError("hidapi is not installed. Run: py -3.14 -m pip install --upgrade hidapi") from exc
        spec = model_spec(self.device)
        entries = [d for pid in spec["usb_pids"] for d in hid.enumerate(VID, pid)]
        if not entries:
            ids = " or ".join(f"046D:{pid:04X}" for pid in spec["usb_pids"])
            what = "No Logitech LIGHTSPEED receiver" if self.kind == "receiver" else f"No {spec['name']}"
            raise DeviceError(f"{what} found (USB {ids}). Is it plugged in?")
        self.interfaces = [dict(d, path=_path_text(d["path"])) for d in entries]
        hidpp = [d for d in entries if d.get("usage_page") == 0xFF00]
        if path:
            hidpp = [d for d in hidpp if _path_text(d["path"]) == path] or hidpp
        short = next((d for d in hidpp if d.get("usage") == 1), None)
        long_ = next((d for d in hidpp if d.get("usage") == 2), None)
        if long_ is None and short is None:
            raise DeviceError("The device has no HID++ interface that Windows lets programs open.")
        self.product_id = (long_ or short)["product_id"]
        self.selected = dict(long_ or short, path=_path_text((long_ or short)["path"]))
        self.used_paths = []
        try:
            for kind, entry in (("short", short), ("long", long_)):
                if entry is None:
                    continue
                handle = hid.device()
                handle.open_path(entry["path"])
                handle.set_nonblocking(1)
                self.handles[kind] = handle
                self.used_paths.append(_path_text(entry["path"]))
        except OSError as exc:
            self._close_handles()
            raise DeviceError(f"Could not open the device ({exc}). Close Logitech G HUB and "
                              "other mouse software, then try again.") from exc
        self.handles.setdefault("short", self.handles.get("long"))
        self.handles.setdefault("long", self.handles.get("short"))
        self.trace = []

    def _drain(self):
        for handle in {id(h): h for h in self.handles.values()}.values():
            while handle.read(64):
                pass

    def request(self, report, match, timeout=TIMEOUT_S):
        """Send one report and return match(reply) for the first reply it accepts."""
        if not self.handles or self._pool is None:
            raise DeviceError("The connection is closed.")
        return self._pool.submit(self._request, report, match, timeout).result()

    def _request(self, report, match, timeout):
        report = bytes(report)
        handle = self.handles["long" if report[0] == 0x11 else "short"]
        try:
            self._drain()
            handle.write(report)
            end = time.monotonic() + timeout
            handles = list({id(h): h for h in self.handles.values()}.values())
            while time.monotonic() < end:
                got = False
                for h in handles:
                    data = h.read(64)
                    if data:
                        got = True
                        reply = bytes(data)
                        result = match(reply)
                        if result is not None:
                            self.trace.append({"request": hexs(report), "reply": hexs(reply)})
                            return result
                if not got:
                    time.sleep(0.002)
        except OSError as exc:
            raise DeviceError(f"The device stopped responding ({exc}). Was it unplugged?") from exc
        self.trace.append({"request": hexs(report), "reply": None})
        raise DeviceError("No reply within 2 seconds.")

    def _close_handles(self):
        for handle in {id(h): h for h in self.handles.values() if h}.values():
            try:
                handle.close()
            except OSError:
                pass
        self.handles = {}

    def close(self):
        if self._pool is None:
            return
        try:
            self._pool.submit(self._close_handles).result()
        finally:
            self._pool.shutdown(wait=False)
            self._pool = None


# --------------------------------------------------------------------------
# Onboard profile format (formats 2 and 3; 255- or 256-byte sectors)
# --------------------------------------------------------------------------
def describe_key(modifiers, usage):
    mods = [name for bit, name in MODIFIERS if modifiers & bit]
    key = KEYS.get(usage, f"key {usage:#04x}")
    return "+".join(mods + [key]) if usage else "+".join(mods) or "No key"


def decode_binding(b):
    b = bytes(b)
    raw = hexs(b)
    if b == b"\xff\xff\xff\xff":
        return {"text": "Not assigned", "raw": raw}
    if b[0] == 0x80 and b[1] == 0x01:
        mask = int.from_bytes(b[2:4], "big")
        names = [n for bit, n in MOUSE_BUTTONS.items() if mask & bit]
        return {"text": " + ".join(names) or f"Mouse buttons {mask:#06x}", "raw": raw}
    if b[0] == 0x80 and b[1] == 0x02:
        return {"text": f"Key {describe_key(b[2], b[3])}", "raw": raw}
    if b[0] == 0x80 and b[1] == 0x03:
        code = int.from_bytes(b[2:4], "big")
        return {"text": CONSUMER.get(code, f"Media key {code:#06x}"), "raw": raw}
    if b[0] == 0x90:
        return {"text": SPECIALS.get(b[1], f"Special function {b[1]:#04x}"), "raw": raw}
    if b[0] == 0x00:
        return {"text": f"Macro (memory page {b[1]}, offset {b[3]})", "raw": raw}
    if b[0] == 0x80 and b[1] == 0x00:
        return {"text": "Disabled", "raw": raw}
    return {"text": "Unknown binding", "raw": raw}


def encode_binding(spec):
    """The 4 profile bytes for a binding the page describes as a dict:
    {"type": "key", "modifiers": 0-255, "usage": HID key} (e.g. Ctrl+C is
    modifiers 1, usage 0x06), {"type": "mouse", "mask": 1}, {"type": "media",
    "usage": 0xE9}, {"type": "special", "code": 3} or {"type": "disabled"}."""
    if not isinstance(spec, dict):
        raise ValueError("binding must be an object")
    kind = spec.get("type")

    def num(key, low, high):
        value = spec.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
            raise ValueError(f"{key} must be a whole number from {low} to {high}")
        return value
    if kind == "key":
        mods, usage = num("modifiers", 0, 0xFF), num("usage", 0, 0xFF)
        if usage and usage not in KEYS:
            raise ValueError(f"Key {usage:#04x} isn't one this page knows.")
        if not mods and not usage:
            raise ValueError("Choose a key, a modifier, or both.")
        return bytes([0x80, 0x02, mods, usage])
    if kind == "mouse":
        mask = num("mask", 1, 0xFFFF)
        if mask not in MOUSE_BUTTONS:
            raise ValueError("Choose left, right, middle, back or forward.")
        return bytes([0x80, 0x01]) + mask.to_bytes(2, "big")
    if kind == "media":
        usage = num("usage", 1, 0xFFFF)
        if usage not in CONSUMER:
            raise ValueError("That media key isn't one this page knows.")
        return bytes([0x80, 0x03]) + usage.to_bytes(2, "big")
    if kind == "special":
        code = num("code", 1, 0xFF)
        if code not in SPECIALS:
            raise ValueError("That function isn't one this page knows.")
        return bytes([0x90, code, 0x00, 0x00])
    if kind == "disabled":
        # The same bytes the factory profile uses for buttons with no function.
        return b"\xff\xff\xff\xff"
    raise ValueError(f"binding type must be one of {', '.join(BINDING_TYPES)}")


def binding_spec(b):
    """The page's dict form of 4 profile bytes, when it is one the page can edit."""
    b = bytes(b)
    if b == b"\xff\xff\xff\xff":
        return {"type": "disabled"}
    if b[0] == 0x80 and b[1] == 0x01:
        return {"type": "mouse", "mask": int.from_bytes(b[2:4], "big")}
    if b[0] == 0x80 and b[1] == 0x02:
        return {"type": "key", "modifiers": b[2], "usage": b[3]}
    if b[0] == 0x80 and b[1] == 0x03:
        return {"type": "media", "usage": int.from_bytes(b[2:4], "big")}
    if b[0] == 0x90:
        return {"type": "special", "code": b[1]}
    return None


def decode_led(entry):
    e = bytes(entry)
    mode = e[0]
    out = {"effect": LED_MODES.get(mode, "unknown"), "mode": mode, "raw_hex": hexs(e),
           "colours": [], "colour_count": 0}
    if mode == 0x01:
        out.update(colours=[rgb_hex(e[1:4])], colour_count=1)
    elif mode == 0x03:
        out.update(period_ms=int.from_bytes(e[6:8], "big"), intensity=e[8] or 100)
    elif mode == 0x0A:
        out.update(colours=[rgb_hex(e[1:4])], colour_count=1, period_ms=int.from_bytes(e[4:6], "big"),
                   waveform=e[6], intensity=e[7] or 100)
    return out


def describe_led(l):
    if l["effect"] == "off":
        return "Off"
    if l["effect"] == "static":
        return f"Static {l['colours'][0]}"
    if l["effect"] == "breathing":
        return f"Breathing {l['colours'][0]}, {l['period_ms'] / 1000:g} s period, {l['intensity']}% brightness"
    if l["effect"] == "spectrum":
        return f"Colour cycle, {l['period_ms'] / 1000:g} s period, {l['intensity']}% brightness"
    return f"Unknown lighting mode {l['mode']:#04x}"


def led_entry(effect, colour=(0, 0, 0), period_ms=8000, intensity=100, previous=None):
    """An 11-byte lighting entry: the mode byte, then the same 10 parameter bytes
    that HID++ 0x8070 setZoneEffect takes."""
    period = int(period_ms).to_bytes(2, "big")
    if effect == "off":
        base = bytearray(previous if previous is not None else bytes(11))
        base[0] = 0x00
        return bytes(base)
    if effect == "static":
        return bytes([0x01, *colour, 0x00]) + bytes(6)
    if effect == "breathing":
        return bytes([0x0A, *colour, *period, 0x00, intensity]) + bytes(3)
    if effect == "spectrum":
        return bytes([0x03, 0, 0, 0, 0, 0, *period, intensity]) + bytes(2)
    raise ValueError(f"Choose static, breathing, colour cycle or off, not {effect}.")


def decode_profile(data):
    d = bytes(data)
    size = len(d)
    slots = [int.from_bytes(d[3 + 2 * i:5 + 2 * i], "little") for i in range(5)]
    stages = []
    for value in slots:
        if value in (0, 0xFFFF):
            break
        stages.append(value)
    stored_crc = int.from_bytes(d[size - 2:size], "big")
    name_raw = d[160:208]
    if all(b == 0xFF for b in name_raw) or all(b == 0 for b in name_raw):
        name = None
    else:
        name = name_raw.decode("utf-16-le", errors="replace").split("\0")[0] or None
    return {
        "report_rate_ms": d[0],
        "polling_hz": 1000 // d[0] if d[0] in (1, 2, 4, 8) else None,
        "default_stage": d[1] + 1,
        "shift_stage": d[2] + 1 if d[2] != 0xFF else None,
        "dpi_slots": slots,
        "stages": stages,
        "profile_colour_hex": hexs(d[13:16]),
        "power_mode_byte": d[16],
        "angle_snapping_byte": d[17],
        "powersave_timeout_raw": hexs(d[28:30]),
        "poweroff_timeout_raw": hexs(d[30:32]),
        "buttons": [decode_binding(d[32 + 4 * i:36 + 4 * i]) for i in range(16)],
        "alternate_buttons": [decode_binding(d[96 + 4 * i:100 + 4 * i]) for i in range(16)],
        "name": name,
        "leds": [decode_led(d[208:219]), decode_led(d[219:230])],
        "alternate_leds_raw": [hexs(d[230:241]), hexs(d[241:252])],
        "crc_stored": stored_crc,
        "crc_ok": crc_ccitt(d[:size - 2]) == stored_crc,
        "size": size,
    }


# --------------------------------------------------------------------------
# The mouse
# --------------------------------------------------------------------------
class LogitechMouse:
    family = "hidpp"

    def __init__(self, transport=None, *, device=None, path=None, backup_dir="default"):
        device = device or getattr(transport, "device", None) or DEFAULT_DEVICE
        self.spec = model_spec(device)
        self.t = transport or HidTransport(device, path)
        self.device = device
        self.backup_dir = HERE / f"{device}-backups" if backup_dir == "default" else backup_dir
        self._index_cache = {}
        self._onboard = None
        self._zone_effects = {}
        self.last_backup = None
        try:
            if self.spec["transport"] == "receiver":
                self.slot, self.pairing = self._find_slot()
                self.index = self.slot + 1
            else:
                self.slot, self.pairing, self.index = None, None, RECEIVER
            self.protocol = self._ping()
        except Exception:
            self.t.close()
            raise

    @property
    def name_text(self):
        return self.spec["name"]

    # ---- low level ----
    def register(self, address, params=b"", long=False):
        """Read a receiver register (HID++ 1.0)."""
        sub = 0x83 if long else 0x81
        report = bytes([0x10, RECEIVER, sub, address]) + bytes(params).ljust(3, b"\0")

        def match(r):
            if len(r) < 6 or r[1] != RECEIVER:
                return None
            if r[2] == 0x8F and r[3] == sub and r[4] == address:
                return ("err", r[5])
            if r[2] == sub and r[3] == address:
                return ("ok", r[4:])
            return None
        kind, data = self.t.request(report, match)
        if kind == "err":
            raise HidppError(f"Receiver register {address:#04x}", data, hidpp10=True)
        return bytes(data)

    def _raw_call(self, feature_index, function, params=b"", what=None):
        fs = (function << 4) | SW_ID
        report = bytes([0x11, self.index, feature_index, fs]) + bytes(params).ljust(16, b"\0")[:16]

        def match(r):
            if len(r) < 6 or r[1] != self.index:
                return None
            if r[2] == 0xFF and r[3] == feature_index and r[4] == fs:
                return ("err20", r[5])
            if r[2] == 0x8F and r[3] == feature_index:
                return ("err10", r[5])
            if r[2] == feature_index and r[3] == fs:
                return ("ok", r[4:20])
            return None
        for attempt in range(3):
            kind, data = self.t.request(report, match)
            if kind == "ok":
                return bytes(data).ljust(16, b"\0")
            if kind == "err20" and data == 8 and attempt < 2:      # busy: try again
                time.sleep(0.05)
                continue
            label = what or f"Feature {feature_index} function {function}"
            if kind == "err10" and data in (8, 9, 4):
                raise DeviceError(self._offline_message())
            raise HidppError(label, data, hidpp10=kind == "err10")
        raise HidppError(what or "Request", 8)

    def _offline_message(self):
        if self.spec["transport"] == "receiver":
            return ("The receiver is plugged in, but the mouse isn't answering. Switch it on "
                    "(the switch is underneath) or put in a fresh AA battery.")
        return f"The {self.spec['name']} isn't answering. Unplug it and plug it in again."

    def feature_info(self, feature_id):
        if feature_id not in self._index_cache:
            r = self._raw_call(0, 0, feature_id.to_bytes(2, "big"), "Feature lookup")
            self._index_cache[feature_id] = (r[0], r[1], r[2])
        return self._index_cache[feature_id]

    def has(self, feature_id):
        return feature_id == ROOT or self.feature_info(feature_id)[0] != 0

    def call(self, feature_id, function, params=b""):
        index = 0 if feature_id == ROOT else self.feature_info(feature_id)[0]
        if index == 0 and feature_id != ROOT:
            raise HidppError(FEATURE_NAMES.get(feature_id, f"Feature {feature_id:#06x}"), 9)
        return self._raw_call(index, function, params,
                              f"{FEATURE_NAMES.get(feature_id, f'Feature {feature_id:#06x}')} function {function}")

    def _find_slot(self):
        for slot in range(6):
            try:
                info = self.register(0xB5, bytes([0x20 + slot]), long=True)
            except HidppError:
                continue
            wpid = int.from_bytes(info[3:5], "big")
            if wpid in self.spec["wpids"]:
                return slot, info
        raise DeviceError(f"The receiver is plugged in, but no {self.spec['name'].split()[-2]} is paired "
                          "with it. Pair the mouse with Logitech's Connection Utility, then try again.")

    def _ping(self):
        try:
            r = self._raw_call(0, 1, b"\x00\x00\x5A", "Ping")
        except DeviceError as exc:
            if isinstance(exc, HidppError):
                raise
            raise DeviceError(self._offline_message()) from exc
        return f"{r[0]}.{r[1]}"

    def close(self):
        self.t.close()

    # ---- getters ----
    def features(self):
        index = self.feature_info(FEATURE_SET)[0]
        count = self._raw_call(index, 0, b"", "Feature count")[0]
        out = []
        for i in range(count + 1):
            r = self._raw_call(index, 1, bytes([i]), "Feature list")
            fid = int.from_bytes(r[0:2], "big")
            flags = [name for bit, name in ((0x80, "obsolete"), (0x40, "hidden"), (0x20, "engineering"),
                                            (0x10, "manufacturing"), (0x08, "compliance")) if r[2] & bit]
            out.append({"index": i, "id": fid, "type": r[2], "version": r[3], "flags": flags,
                        "name": FEATURE_NAMES.get(fid)})
        return out

    def name(self):
        length = self.call(NAME_TYPE, 0)[0]
        text = b""
        while len(text) < length:
            chunk = self.call(NAME_TYPE, 1, bytes([len(text)]))
            text += chunk[:length - len(text)]
        return text.decode("utf-8", errors="replace")

    def device_type(self):
        return DEVICE_TYPES.get(self.call(NAME_TYPE, 2)[0], "Unknown")

    def firmware_info(self):
        r = self.call(FW_INFO, 0)
        info = {"entity_count": r[0], "unit_id": r[1:5].hex().upper(),
                "transport_bits": int.from_bytes(r[5:7], "big"), "model_ids": r[7:13].hex().upper(),
                "extended_model_id": r[13], "capabilities": r[14], "entities": []}
        for i in range(r[0]):
            e = self.call(FW_INFO, 1, bytes([i]))
            prefix = e[1:4].decode("ascii", errors="replace").strip("\0 ")
            info["entities"].append({
                "type": FW_TYPES.get(e[0], f"Type {e[0]}"), "prefix": prefix,
                "version": f"{prefix} {e[4]:02X}.{e[5]:02X}, build {int.from_bytes(e[6:8], 'big'):04X}",
                "active": bool(e[8]), "transport_pid": f"{int.from_bytes(e[9:11], 'big'):04X}",
                "extra_hex": hexs(e[11:16])})
        return info

    def firmware(self):
        info = self.firmware_info()
        app = next((e for e in info["entities"] if e["type"] == "Application"), None)
        return app["version"] if app else "unknown"

    def serial(self):
        """The receiver's pairing serial for a wireless mouse; the unit ID for a wired one."""
        if self.spec["transport"] == "receiver":
            return self.register(0xB5, bytes([0x30 + self.slot]), long=True)[1:5].hex().upper()
        return self.firmware_info()["unit_id"]

    def battery(self):
        r = self.call(BATTERY, 0)
        return {"percent": r[0], "next_percent": r[1], "status": BATTERY_STATUS.get(r[2], f"code {r[2]}")}

    def battery_capability(self):
        r = self.call(BATTERY, 1)
        return {"levels": r[0], "raw_hex": hexs(r[:5])}

    def dpi_range(self):
        r = self.call(DPI, 1, b"\x00")
        values = []
        for i in range(1, 15, 2):
            v = int.from_bytes(r[i:i + 2], "big")
            if v == 0:
                break
            values.append(v)
        out = {"raw_hex": hexs(r[:15])}
        steps = [v & 0x1FFF for v in values if v >> 13 == 0b111]
        plain = [v for v in values if v >> 13 != 0b111]
        out.update(min=min(plain) if plain else 200, max=max(plain) if plain else 12000,
                   step=steps[0] if steps else 50)
        return out

    def get_dpi(self):
        r = self.call(DPI, 2, b"\x00")
        value = int.from_bytes(r[1:3], "big")
        return [value, value]

    def sensor_default_dpi(self):
        return int.from_bytes(self.call(DPI, 2, b"\x00")[3:5], "big")

    def poll_options(self):
        mask = self.call(REPORT_RATE, 0)[0]
        return sorted((1000 // (bit + 1) for bit in range(8) if mask & (1 << bit) and 1000 % (bit + 1) == 0))

    def get_poll(self):
        ms = self.call(REPORT_RATE, 1)[0]
        return 1000 // ms if ms else None

    def mode_status(self):
        return self.call(MODE_STATUS, 0)[:2]

    def onboard_info(self):
        if self._onboard:
            return dict(self._onboard)
        r = self.call(ONBOARD, 0)
        self._onboard = {
            "memory_model": r[0], "profile_format": r[1], "macro_format": r[2], "profiles": r[3],
            "profiles_oob": r[4], "buttons": r[5], "sectors": r[6],
            "sector_size": int.from_bytes(r[7:9], "big"), "mechanical_layout": r[9],
            "various_info": r[10], "raw_hex": hexs(r[:16])}
        return dict(self._onboard)

    def onboard_mode(self):
        return self.call(ONBOARD, 2)[0]

    def current_profile(self):
        return int.from_bytes(self.call(ONBOARD, 4)[0:2], "big")

    def current_stage_index(self):
        return self.call(ONBOARD, 11)[0]

    def read_sector(self, sector, size=None):
        size = size or self.onboard_info()["sector_size"]
        data = bytearray(size)
        offset = 0
        while offset < size:
            at = min(offset, size - 16)
            chunk = self.call(ONBOARD, 5, sector.to_bytes(2, "big") + at.to_bytes(2, "big"))
            data[at:at + 16] = chunk[:16]
            offset = at + 16
        return bytes(data)

    def profile_directory(self, size=None):
        d = self.read_sector(0x0000, size)
        entries = []
        for i in range(0, len(d) - 2, 4):
            sector = int.from_bytes(d[i:i + 2], "big")
            if sector == 0xFFFF:
                break
            entries.append({"sector": sector, "enabled": bool(d[i + 2]), "raw": hexs(d[i:i + 4])})
        return {"entries": entries, "crc_ok": crc_ccitt(d[:-2]) == int.from_bytes(d[-2:], "big")}

    def profile_sector(self):
        number = self.current_profile()
        if number >= 0x0100:
            return number
        directory = self.profile_directory()
        if 1 <= number <= len(directory["entries"]):
            return directory["entries"][number - 1]["sector"]
        raise DeviceError("The onboard profile directory doesn't list the current profile.")

    def read_profile(self):
        sector = self.profile_sector()
        return sector, self.read_sector(sector)

    def get_stage_details(self, stored=True):
        _, data = self.read_profile()
        p = decode_profile(data)
        current = self.current_stage_index() + 1
        count = len(p["stages"])
        return {"active": current if 1 <= current <= count else None, "default": p["default_stage"],
                "shift": p["shift_stage"] if p["shift_stage"] and p["shift_stage"] <= count else None,
                "count": count, "stages": [{"x": v, "y": v} for v in p["stages"]]}

    # ---- lighting ----
    def zones(self):
        """LED zones as the mouse reports them: index, location and effects."""
        if not self.has(LED):
            return []
        out = []
        for z in range(self.call(LED, 0)[0]):
            zi = self.call(LED, 1, bytes([z]))
            location = int.from_bytes(zi[1:3], "big")
            names = self.spec.get("zone_names") or ZONE_LOCATIONS
            out.append({"index": z, "location": location,
                        "name": names.get(location, ZONE_LOCATIONS.get(location, f"Zone {z + 1}")),
                        "effects": self._effects(z, zi[3])})
        return out

    def _effects(self, zone, count=None):
        if zone not in self._zone_effects:
            if count is None:
                count = self.call(LED, 1, bytes([zone]))[3]
            effects = []
            for k in range(count):
                e = self.call(LED, 2, bytes([zone, k]))
                effects.append({"index": k, "id": int.from_bytes(e[2:4], "big"),
                                "capabilities_hex": hexs(e[4:6]), "period_field": int.from_bytes(e[6:8], "big")})
            self._zone_effects[zone] = effects
        return self._zone_effects[zone]

    def live_effect(self, zone):
        r = self.call(LED, 14, bytes([zone]))
        effect = next((e for e in self._effects(zone) if e["index"] == r[1]), None)
        mode = effect["id"] & 0xFF if effect else 0xFF
        out = decode_led(bytes([mode]) + r[2:12])
        out["reply_hex"] = hexs(r[:12])
        return out

    def get_effect(self, stored=True, zone=None):
        """Saved (profile) or live lighting of one zone; by default the logo
        zone, else the first."""
        zones = self.zones()
        if zone is None:
            zone = next((z["index"] for z in zones if z["location"] == 2), zones[0]["index"] if zones else 0)
        if stored or not self.spec["lighting"]:
            return decode_profile(self.read_profile()[1])["leds"][self._led_slot(zone)]
        return self.live_effect(zone)

    def get_brightness(self, stored=True, zone=None):
        led = self.get_effect(stored, zone)
        return led.get("intensity") if led["effect"] in ("breathing", "spectrum") else \
            (100 if led["effect"] == "static" else 0)

    def lighting_zones(self):
        out = []
        p = decode_profile(self.read_profile()[1])
        for z in self.zones():
            item = {"index": z["index"], "name": z["name"], "location": z["location"],
                    "saved": p["leds"][self._led_slot(z["index"])]}
            if self.spec["lighting"]:
                item["live"] = self.live_effect(z["index"])
            out.append(item)
        return out

    def _led_slot(self, zone):
        """The profile lighting entry (0 or 1) that a zone index uses."""
        z = next((x for x in self.zones() if x["index"] == zone), None)
        slots = self.spec.get("led_slots") or {}
        if z is not None and z["location"] in slots:
            return slots[z["location"]]
        return min(zone, 1)

    def _live_entries(self):
        """Every zone's live lighting as profile entries, so it can be put back."""
        if not self.spec["lighting"] or not self.has(LED):
            return {}
        out = {}
        for z in self.zones():
            try:
                out[z["index"]] = bytes.fromhex(self.live_effect(z["index"])["raw_hex"])
            except (HidppError, DeviceError, ValueError):
                pass
        return out

    def _set_live(self, zone, entry):
        effect = next((e for e in self._effects(zone) if e["id"] & 0xFF == entry[0]), None)
        if effect is None:
            raise ValueError("That zone doesn't support this effect.")
        self.call(LED, 3, bytes([zone, effect["index"]]) + bytes(entry[1:11]) + b"\x00")

    def _zone_list(self, zone):
        zones = [z["index"] for z in self.zones()]
        if zone in (None, "all"):
            return zones
        zone = int(zone)
        if zone not in zones:
            raise ValueError("Unknown lighting zone.")
        return [zone]

    def apply_lighting(self, effect=None, colours=(), *, zone="all", period_ms=None, persist=True):
        if not self.spec["lighting"]:
            raise ValueError(LED_READ_ONLY)
        need = {"static": 1, "breathing": 1, "spectrum": 0, "off": 0}
        if effect not in need:
            raise ValueError("Choose static, breathing, colour cycle or off.")
        if len(colours) != need[effect]:
            raise ValueError(f"{effect} takes {need[effect]} colour(s).")
        zones = self._zone_list(zone)
        entries = {}
        for z in zones:
            current = self.live_effect(z)
            period = period_ms if period_ms is not None else current.get("period_ms") or 8000
            if not PERIOD_MS[0] <= period <= PERIOD_MS[1]:
                raise ValueError("The period must be from 1 to 20 seconds.")
            entries[z] = led_entry(effect, tuple(colours[0]) if colours else (0, 0, 0), period,
                                   current.get("intensity") or 100, bytes.fromhex(current["raw_hex"]))
        if persist:
            def mutate(d):
                for z, entry in entries.items():
                    at = 208 + 11 * self._led_slot(z)
                    d[at:at + 11] = entry
            self.write_profile(mutate)
        for z, entry in entries.items():
            self._set_live(z, entry)

    def set_brightness(self, percent, *, zone="all", persist=True):
        if not self.spec["lighting"]:
            raise ValueError(LED_READ_ONLY)
        if not isinstance(percent, int) or not 1 <= percent <= 100:
            raise ValueError("Brightness must be from 1 to 100%. Choose Off to turn the light off.")
        entries = {}
        for z in self._zone_list(zone):
            led = self.live_effect(z)
            if led["effect"] not in ("breathing", "spectrum"):
                continue
            entry = bytearray.fromhex(led["raw_hex"])
            entry[7 if led["effect"] == "breathing" else 8] = percent
            entries[z] = bytes(entry)
        if not entries:
            raise ValueError("Brightness applies to breathing and colour cycle. For static lighting, "
                             "choose a darker colour instead.")
        if persist:
            def mutate(d):
                for z, entry in entries.items():
                    at = 208 + 11 * self._led_slot(z)
                    d[at:at + 11] = entry
            self.write_profile(mutate)
        for z, entry in entries.items():
            self._set_live(z, entry)

    # ---- writing the onboard profile ----
    def _write_sector(self, sector, data):
        size = len(data)
        self.call(ONBOARD, 6, sector.to_bytes(2, "big") + b"\x00\x00" + size.to_bytes(2, "big"))
        for offset in range(0, size, 16):
            self.call(ONBOARD, 7, bytes(data[offset:offset + 16]).ljust(16, b"\xff"))
        self.call(ONBOARD, 8)

    def _save_backup(self, sector, data):
        if self.backup_dir is None:
            return None
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        path = self.backup_dir / f"{self.device}-profile-sector{sector:04X}-{stamp}.bin"
        path.write_bytes(bytes(data))
        return path

    def write_profile(self, mutate):
        """Apply mutate(bytearray) to the current onboard profile and store it."""
        if self.onboard_mode() != 1:
            raise ValueError("The mouse is in host mode, so its onboard profile isn't in use. "
                             "Logitech G HUB can switch it back to onboard memory.")
        sector, old = self.read_profile()
        if sector >= 0x0100:
            raise ValueError("The mouse is running a read-only factory profile, so there is no saved "
                             "profile to change. Logitech G HUB can create one.")
        if crc_ccitt(old[:-2]) != int.from_bytes(old[-2:], "big"):
            raise DeviceError("The saved profile's checksum is wrong, so it wasn't changed.")
        data = bytearray(old)
        mutate(data)
        data[-2:] = crc_ccitt(data[:-2]).to_bytes(2, "big")
        if bytes(data) == old:
            return False
        stage = self.current_stage_index()
        # Writing the profile makes the mouse load the saved lighting into every
        # zone. Note the live lighting first so a save doesn't change it.
        live = self._live_entries()
        self.last_backup = self._save_backup(sector, old)
        self._write_sector(sector, data)
        check = self.read_sector(sector, len(data))
        if check != bytes(data):
            self._write_sector(sector, old)
            raise DeviceError("The profile didn't read back as written, so the previous profile was "
                              "written back.")
        self._reload(stage)
        for zone, entry in live.items():
            try:
                self._set_live(zone, entry)
            except (HidppError, ValueError):
                pass
        return True

    def _reload(self, stage=None):
        # Selecting the current profile again makes the mouse load the new data.
        number = self.current_profile()
        try:
            self.call(ONBOARD, 3, number.to_bytes(2, "big"))
        except HidppError:
            pass
        if stage is not None:
            p = decode_profile(self.read_profile()[1])
            if stage < len(p["stages"]):
                try:
                    self.call(ONBOARD, 12, bytes([stage]))
                except HidppError:
                    pass

    def restore_profile(self, data):
        data = bytes(data)
        sector = self.profile_sector()
        if sector >= 0x0100 or len(data) != self.onboard_info()["sector_size"]:
            raise ValueError("That backup doesn't fit this mouse's profile memory.")
        if crc_ccitt(data[:-2]) != int.from_bytes(data[-2:], "big"):
            raise ValueError("That backup's checksum is wrong.")
        self.write_profile(lambda d: d.__setitem__(slice(None), data))

    # ---- setters with the same names the web helper uses for the Razer mice ----
    def _check_dpi(self, value, label="DPI"):
        r = self.dpi_range()
        if not isinstance(value, int) or not r["min"] <= value <= r["max"] or (value - r["min"]) % r["step"]:
            raise ValueError(f"{label} must be from {r['min']} to {r['max']} in steps of {r['step']}.")

    def set_dpi(self, x, y=None, *, persist=True):
        if y is not None and y != x:
            raise ValueError("This mouse uses one DPI value for both axes.")
        self._check_dpi(x)
        if persist:
            stage = self.current_stage_index()

            def mutate(d):
                p = decode_profile(d)
                if stage >= len(p["stages"]):
                    raise ValueError("The active DPI stage isn't one of the saved stages.")
                d[3 + 2 * stage:5 + 2 * stage] = x.to_bytes(2, "little")
            self.write_profile(mutate)
        self.call(DPI, 3, b"\x00" + x.to_bytes(2, "big"))
        return (x, x)

    def set_stages(self, stages, active=1, *, persist=True, shift=None):
        values = []
        for i, item in enumerate(stages, 1):
            x, y = item if isinstance(item, (tuple, list)) else (item, item)
            if x != y:
                raise ValueError("This mouse uses one DPI value for both axes.")
            self._check_dpi(x, f"Stage {i}")
            values.append(x)
        if not 1 <= len(values) <= 5:
            raise ValueError("Choose 1 to 5 DPI stages.")
        if not 1 <= active <= len(values):
            raise ValueError("The active stage must be one of the stages.")
        if shift is not None and not 1 <= shift <= len(values):
            raise ValueError("The DPI-shift stage must be one of the stages.")
        if persist:
            def mutate(d):
                d[1] = active - 1
                if shift is not None:
                    d[2] = shift - 1
                elif d[2] != 0xFF and d[2] >= len(values):
                    d[2] = 0
                for i in range(5):
                    d[3 + 2 * i:5 + 2 * i] = (values[i] if i < len(values) else 0).to_bytes(2, "little")
            self.write_profile(mutate)
        else:
            p = decode_profile(self.read_profile()[1])
            if p["stages"] != values or (shift is not None and shift != p["shift_stage"]):
                raise ValueError("DPI stages exist only in the mouse's onboard memory. Tick \"Save changes "
                                 "to the mouse's memory\" to change them. Without it, only the active "
                                 "stage can be switched.")
        self.call(ONBOARD, 12, bytes([active - 1]))

    def set_poll(self, hz, *, persist=True):
        if hz not in (125, 250, 500, 1000) or hz not in self.poll_options():
            raise ValueError(f"This mouse supports {', '.join(map(str, self.poll_options()))} Hz.")
        if not persist:
            raise ValueError("This mouse keeps its polling rate only in its onboard memory. Tick \"Save "
                             "changes to the mouse's memory\" to change it.")
        self.write_profile(lambda d: d.__setitem__(0, 1000 // hz))

    # ---- button assignments ----
    def _rom_profile(self, size):
        current = self.current_profile()
        return self.read_sector(0x0100 + (current if current and current < 0x0100 else 1), size)

    def get_buttons(self):
        """Every button's assignment in the active profile, normal and G-Shift
        layers, next to the factory assignment."""
        count = self.onboard_info()["buttons"]
        _, raw = self.read_profile()
        try:
            rom = self._rom_profile(len(raw))
        except (HidppError, DeviceError):
            rom = None
        names = self.spec.get("button_names") or []
        out = []
        for i in range(count):
            normal, shifted = raw[32 + 4 * i:36 + 4 * i], raw[96 + 4 * i:100 + 4 * i]
            item = {"index": i, "name": names[i] if i < len(names) else f"Button {i + 1}",
                    "normal": dict(decode_binding(normal), spec=binding_spec(normal)),
                    "gshift": dict(decode_binding(shifted), spec=binding_spec(shifted))}
            if rom:
                item["factory"] = decode_binding(rom[32 + 4 * i:36 + 4 * i])
                item["factory_gshift"] = decode_binding(rom[96 + 4 * i:100 + 4 * i])
            out.append(item)
        return out

    def set_button(self, index, binding, *, layer="normal", persist=True, allow_no_left_click=False):
        """Assign a button in the active onboard profile. binding is a dict for
        encode_binding, or {"type": "default"} for the factory assignment."""
        if not self.spec.get("remap"):
            raise ValueError("This page doesn't change this mouse's buttons.")
        if not persist:
            raise ValueError("Button assignments exist only in the mouse's onboard memory. Tick "
                             "\"Save changes to the mouse's memory\" to change them.")
        count = self.onboard_info()["buttons"]
        if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < count:
            raise ValueError(f"Button must be 0 to {count - 1}.")
        if layer not in ("normal", "gshift"):
            raise ValueError("layer must be normal or gshift")
        at = (32 if layer == "normal" else 96) + 4 * index
        _, raw = self.read_profile()
        try:
            rom = bytes(self._rom_profile(len(raw)))
        except (HidppError, DeviceError):
            rom = None
        if isinstance(binding, dict) and binding.get("type") == "default":
            if rom is None:
                raise DeviceError("The factory profile couldn't be read.")
            entry = rom[at:at + 4]
        else:
            entry = encode_binding(binding)
            if entry[0] == 0x90 and rom:
                # Special functions: use the filler bytes the mouse's own factory
                # profile uses after the code (00 00 on some mice, ff ff on others).
                pads = {rom[32 + 4 * i + 2:32 + 4 * i + 4] for i in range(count) if rom[32 + 4 * i] == 0x90}
                if len(pads) == 1:
                    entry = entry[:2] + pads.pop()
        if layer == "normal" and not allow_no_left_click:
            _, raw = self.read_profile()
            after = bytearray(raw)
            after[at:at + 4] = entry
            if not any(after[32 + 4 * i:34 + 4 * i] == b"\x80\x01"
                       and int.from_bytes(after[34 + 4 * i:36 + 4 * i], "big") & 1 for i in range(count)):
                raise ValueError("No button would do a left click any more. Confirm to do it anyway.")
        self.write_profile(lambda d: d.__setitem__(slice(at, at + 4), entry))
        return self.get_buttons()

    # ---- summaries ----
    def snapshot(self, *, include_serial=True):
        usb = f"{VID:04X}:{self.t.product_id:04X}"
        result = {"device": self.spec["name"], "device_key": self.device, "usb_id": usb,
                  "family": "hidpp", "transport": self.spec["transport"], "errors": {}}
        getters = {"firmware": self.firmware, "dpi": self.get_dpi, "polling_hz": self.get_poll,
                   "polling_options": self.poll_options, "dpi_range": self.dpi_range,
                   "dpi_stages": self.get_stage_details, "onboard_mode": self.onboard_mode,
                   "profile_number": self.current_profile}
        if self.has(BATTERY):
            getters["battery"] = self.battery
        if self.spec["lighting"]:
            getters["lighting_zones"] = self.lighting_zones
        if self.spec.get("remap"):
            getters["buttons"] = self.get_buttons
            # The names the page offers when assigning a button.
            result["binding_tables"] = {
                "keys": [[k, v] for k, v in KEYS.items()],
                "media": [[k, v] for k, v in CONSUMER.items()],
                "specials": [[k, v] for k, v in SPECIALS.items() if k != 12 or self.has(BATTERY)],
                "mouse": [[k, v] for k, v in MOUSE_BUTTONS.items()],
                "modifiers": [[k, v] for k, v in MODIFIERS]}
        if include_serial:
            getters["serial"] = self.serial
        for key, getter in getters.items():
            try:
                result[key] = getter()
            except DeviceError as exc:
                result["errors"][key] = str(exc)
        zones = result.get("lighting_zones")
        if zones:
            logo = next((z for z in zones if z["location"] == 2), zones[0])
            result["lighting"] = logo["live"]
            led = logo["live"]
            result["brightness_percent"] = led.get("intensity") if led["effect"] in ("breathing", "spectrum") \
                else (100 if led["effect"] == "static" else 0)
        return result

    def details(self, *, include_serial=True):
        """Everything the mouse (and receiver) report, as titled sections of rows."""
        errors = {}
        wireless = self.spec["transport"] == "receiver"

        def get(key, fn):
            try:
                return fn()
            except DeviceError as exc:
                errors[key] = str(exc)
                return None

        def row(label, value, mono=False):
            return [label, value if value is not None else "unavailable", mono]

        fw = get("firmware", self.firmware_info)
        battery = get("battery", self.battery) if self.has(BATTERY) else None
        cap = get("battery_capability", self.battery_capability) if self.has(BATTERY) else None
        dpi = get("dpi", self.get_dpi)
        default_dpi = get("sensor_default_dpi", self.sensor_default_dpi)
        drange = get("dpi_range", self.dpi_range)
        poll = get("poll", self.get_poll)
        poll_opts = get("poll_options", self.poll_options)
        mode_status = get("mode_status", self.mode_status) if self.has(MODE_STATUS) else None
        info = get("onboard_info", self.onboard_info)
        size = info["sector_size"] if info else 255
        omode = get("onboard_mode", self.onboard_mode)
        current = get("current_profile", self.current_profile)
        stage_index = get("current_stage", self.current_stage_index)
        directory = get("directory", lambda: self.profile_directory(size))
        sector = get("profile_sector", self.profile_sector)
        profile_raw = get("profile", lambda: self.read_sector(sector, size)) if sector is not None else None
        rom_sector = 0x0100 + (current if current and current < 0x0100 else 1)
        rom_raw = get("rom_profile", lambda: self.read_sector(rom_sector, size))
        features = get("features", self.features)
        name = get("name", self.name)
        dtype = get("device_type", self.device_type)
        zones = get("zones", self.zones)

        sections = []
        if wireless:
            ext = get("pairing_ext", lambda: self.register(0xB5, bytes([0x30 + self.slot]), long=True))
            rinfo = get("receiver_info", lambda: self.register(0xB5, b"\x03", long=True))
            serial = ext[1:5].hex().upper() if ext else None
        else:
            ext = rinfo = None
            serial = None
        hidden = "(hidden)"
        mouse_rows = [row("Name", name), row("Device type", dtype)]
        if wireless:
            wpid = int.from_bytes(self.pairing[3:5], "big")
            mouse_rows += [
                row("Wireless product ID", f"{wpid:04X} ({self.spec['wpids'].get(wpid, 'unknown')})"),
                row("Serial number", serial if include_serial else hidden)]
        else:
            mouse_rows.append(row("USB product ID", f"{self.t.product_id:04X}"))
        mouse_rows += [
            row("Unit ID", (fw["unit_id"] if include_serial else hidden) if fw else None),
            row("HID++ protocol", self.protocol)]
        if fw:
            bits = [n for b, n in TRANSPORT_BITS.items() if fw["transport_bits"] & b]
            mouse_rows.append(row("Connection", ", ".join(bits) or f"{fw['transport_bits']:#06x}"))
        if wireless:
            mouse_rows += [
                row("Receiver slot", f"{self.index} of {rinfo[6] if rinfo else '?'}"),
                row("Power switch", POWER_SWITCH.get(ext[9] & 0x0F, f"code {ext[9] & 0x0F}") if ext else None),
                row("Kind in pairing record", DEVICE_KINDS.get(self.pairing[7], f"code {self.pairing[7]}"))]
        if fw:
            mouse_rows.append(row("Model IDs", f"{fw['model_ids']} (transport bits {fw['transport_bits']:#06x}; "
                                  f"extended model {fw['extended_model_id']})", True))
        sections.append({"title": "Mouse", "rows": mouse_rows})

        if self.has(BATTERY):
            sections.append({"title": "Battery", "hint": "The mouse runs on one AA battery and reports its "
                             "level in a few coarse steps.", "rows": [
                                 row("Level", f"{battery['percent']}%" if battery else None),
                                 row("Status", battery["status"] if battery else None),
                                 row("Next reported level", f"{battery['next_percent']}%" if battery else None),
                                 row("Reporting", f"{cap['levels']} levels (coarse steps, not a percentage gauge)"
                                     if cap else None),
                                 row("Capability reply", cap["raw_hex"] if cap else None, True)]})

        fw_rows = []
        for e in (fw or {}).get("entities", []):
            fw_rows.append(row(e["type"] + (" (running)" if e["active"] else ""),
                               f"{e['version']} (for product {e['transport_pid']})"))
        receiver = {}
        if wireless:
            for key, args in {"fw": (0xF1, b"\x01"), "build": (0xF1, b"\x02"), "boot": (0xF1, b"\x04"),
                              "fw3": (0xF1, b"\x03"), "conn": (0x02, b""), "notif": (0x00, b"")}.items():
                receiver[key] = get("receiver_" + key, lambda a=args: self.register(*a))
            if receiver.get("fw") and receiver.get("build"):
                fw_rows.append(row("Receiver firmware", f"{receiver['fw'][1]:02X}.{receiver['fw'][2]:02X}, "
                                   f"build {receiver['build'][1]:02X}{receiver['build'][2]:02X}"))
            if receiver.get("boot"):
                fw_rows.append(row("Receiver bootloader", f"{receiver['boot'][1]:02X}.{receiver['boot'][2]:02X}"))
        sections.append({"title": "Firmware", "rows": fw_rows or [row("Firmware", None)]})

        prof = decode_profile(profile_raw) if profile_raw else None
        rom = decode_profile(rom_raw) if rom_raw else None
        live_rows = [
            row("DPI now", f"{dpi[0]}" if dpi else None),
            row("Active DPI stage", f"{stage_index + 1}" + (f" of {len(prof['stages'])}" if prof else "")
                if stage_index is not None else None),
            row("Sensor's own default DPI", f"{default_dpi}" if default_dpi else None),
            row("DPI range", f"{drange['min']} to {drange['max']} in steps of {drange['step']}" if drange else None),
            row("Polling rate now", f"{poll} Hz" if poll else None),
            row("Supported polling rates", ", ".join(f"{h} Hz" for h in poll_opts) if poll_opts else None)]
        if mode_status is not None:
            note = hexs(mode_status)
            if poll == 1000:
                note += " (probably Performance: the mouse is at 1000 Hz, which Endurance mode doesn't allow)"
            elif poll == 125:
                note += " (125 Hz is what Endurance mode uses)"
            live_rows.append(row("Power mode (feature 0x8090)", note))
        live_rows += [row("Profile mode", ONBOARD_MODES.get(omode, f"code {omode}") if omode else None),
                      row("Active profile", f"{current}" if current is not None else None)]
        sections.append({"title": "Sensor and polling, live", "rows": live_rows})

        rom_names = [b["text"] for b in rom["buttons"]] if rom else []
        count = info["buttons"] if info else 6

        def button_label(i):
            names = self.spec["button_names"]
            if names and i < len(names):
                return names[i]
            return f"Button {i + 1}" + (f" (factory: {rom_names[i]})" if i < len(rom_names) else "")

        def profile_rows(p, raw, with_crc=True):
            if not p:
                return [row("Profile", None)]
            led_label = "Lighting entry (not shown by the LED)" if not self.spec["lighting"] else "Lighting"
            rows = [
                row("Profile name", p["name"] or "(none)"),
                row("Polling rate", f"{p['polling_hz']} Hz" if p["polling_hz"] else f"{p['report_rate_ms']} ms"),
                row("DPI stages", ", ".join(map(str, p["stages"])) or "(none)"),
                row("Power-on stage", f"{p['default_stage']}"),
                row("DPI shift (sniper) stage", f"{p['shift_stage']}" if p["shift_stage"] else "(none)"),
            ]
            for i, led in enumerate(p["leds"]):
                zone = next((z for z in zones or [] if self._led_slot(z["index"]) == i), None)
                if zone or i == 0:
                    label = f"{led_label}: {zone['name']}" if zone and self.spec["lighting"] else \
                        (led_label if i == 0 else f"Second {led_label.lower()}")
                    rows.append(row(label, describe_led(led)))
                    rows.append(row(label + " bytes", led["raw_hex"], True))
            rows += [
                row("Profile colour bytes", p["profile_colour_hex"], True),
                row("Power mode byte", f"{p['power_mode_byte']:#04x}", True),
                row("Angle snapping byte", f"{p['angle_snapping_byte']:#04x}", True),
                row("Power-save / power-off timeout bytes", f"{p['powersave_timeout_raw']} / {p['poweroff_timeout_raw']}", True),
            ]
            for i in range(count):
                b = p["buttons"][i]
                rows.append(row(button_label(i), f"{b['text']} ({b['raw']})"))
            shifted = [(i, b) for i, b in enumerate(p["alternate_buttons"][:count])
                       if b["text"] not in ("Not assigned",)]
            uses_gshift = any(b["text"] == "G-Shift" for b in p["buttons"][:count])
            if shifted and uses_gshift:
                for i, b in shifted:
                    rows.append(row(f"G-Shift + {button_label(i)}", f"{b['text']} ({b['raw']})"))
            else:
                rows.append(row("G-Shift layer", "Not used" if not shifted else
                                f"{len(shifted)} entries stored, but no button is set to G-Shift"))
            if with_crc:
                rows.append(row("Checksum", f"{p['crc_stored']:04X} ({'valid' if p['crc_ok'] else 'not valid'})"))
            rows.append(row("All bytes", hexs(raw), True))
            return rows

        sections.append({"title": "Active onboard profile" if (info or {}).get("profiles", 1) > 1
                         else "Saved onboard profile", "hint":
                         f"Profile {current}, memory sector {sector:#06x}. DPI stages, the power-on and "
                         "DPI-shift stages, polling rate" + (" and saved lighting" if self.spec["lighting"] else "") +
                         " changed on this page are stored here." if sector is not None else None,
                         "rows": profile_rows(prof, profile_raw)})

        if directory and len(directory["entries"]) > 1:
            other_rows = []
            for n, e in enumerate(directory["entries"], 1):
                if n == current:
                    continue
                raw = get(f"profile{n}", lambda s=e["sector"]: self.read_sector(s, size))
                if not raw:
                    other_rows.append(row(f"Profile {n}", None))
                    continue
                p = decode_profile(raw)
                text = (f"{'enabled' if e['enabled'] else 'disabled'}; {', '.join(map(str, p['stages']))} DPI "
                        f"(power-on {p['default_stage']}, shift {p['shift_stage'] or '-'}); "
                        f"{p['polling_hz'] or '?'} Hz; lighting {describe_led(p['leds'][0]).lower()}; "
                        f"checksum {'valid' if p['crc_ok'] else 'not valid'}")
                if p["name"]:
                    text = f"\"{p['name']}\": " + text
                other_rows.append(row(f"Profile {n} (sector {e['sector']:#06x})", text))
                other_rows.append(row(f"Profile {n} buttons", "; ".join(
                    f"{i + 1} {b['text']}" for i, b in enumerate(p["buttons"][:count]))))
            sections.append({"title": "Other saved profiles", "hint": "Disabled profiles are skipped when the "
                             "mouse's profile button cycles. This page changes only the active profile.",
                             "rows": other_rows})

        rom_rows = profile_rows(rom, rom_raw, with_crc=False)
        sections.append({"title": f"Factory profile {rom_sector - 0x0100} (read-only)", "hint":
                         f"Sector {rom_sector:#06x}. The mouse falls back to this if the saved profile is "
                         "missing or damaged.", "rows": rom_rows})

        mem_rows = []
        if info:
            mem_rows += [row("Profiles", f"{info['profiles']} saved, {info['profiles_oob']} factory"),
                         row("Programmable buttons", f"{info['buttons']}"),
                         row("Memory", f"{info['sectors']} sectors of {info['sector_size']} bytes"),
                         row("Formats", f"memory model {info['memory_model']}, profile format "
                             f"{info['profile_format']}, macro format {info['macro_format']}"),
                         row("Layout bytes", f"mechanical {info['mechanical_layout']:#04x}, "
                             f"various {info['various_info']:#04x}", True),
                         row("Information reply", info["raw_hex"], True)]
        if directory:
            mem_rows.append(row("Profile directory", "; ".join(
                f"{n}: sector {e['sector']:#06x} {'enabled' if e['enabled'] else 'disabled'}"
                for n, e in enumerate(directory["entries"], 1)) +
                f" (checksum {'valid' if directory['crc_ok'] else 'not valid'})"))
        sections.append({"title": "Onboard memory", "rows": mem_rows or [row("Onboard memory", None)]})

        light_rows = []
        for z in zones or []:
            effects = ", ".join(LED_EFFECT_IDS.get(e["id"], f"effect {e['id']:#06x}") for e in z["effects"])
            light_rows.append(row(f"Zone {z['index'] + 1}", f"{z['name']} (location {z['location']:#06x}): {effects}"))
            if self.spec["lighting"]:
                live = get(f"zone{z['index']}live", lambda i=z["index"]: self.live_effect(i))
                if live:
                    light_rows.append(row(f"Zone {z['index'] + 1} now", describe_led(live)))
                    light_rows.append(row(f"Zone {z['index'] + 1} live reply", live["reply_hex"], True))
            else:
                ze = get(f"zone{z['index']}current", lambda i=z["index"]: self.call(LED, 14, bytes([i])))
                if ze:
                    light_rows.append(row(f"Zone {z['index'] + 1} live effect reply", hexs(ze[:12]), True))
        sections.append({"title": "LED" if not self.spec["lighting"] else "Lighting",
                         "hint": self.spec["led_note"], "rows": light_rows or [row("Lighting", None)]})

        if wireless:
            usb = self.t.selected
            rname = get("pairing_name", lambda: self.register(0xB5, bytes([0x40 + self.slot]), long=True))
            sections.append({"title": "Receiver", "rows": [
                row("USB ID", f"{VID:04X}:{self.t.product_id:04X} ({RECEIVER_PIDS.get(self.t.product_id, 'receiver')})"),
                row("Product name", usb.get("product_string") or "(not reported)"),
                row("Manufacturer", usb.get("manufacturer_string") or "(not reported)"),
                row("Device release", f"{usb.get('release_number', 0) >> 8:x}.{usb.get('release_number', 0) & 255:02x}"
                    if usb.get("release_number") is not None else None),
                row("Receiver serial", (rinfo[1:5].hex().upper() if include_serial else hidden) if rinfo else None),
                row("Paired devices allowed", f"{rinfo[6]}" if rinfo else None),
                row("Devices connected now", f"{receiver['conn'][1]}" if receiver.get("conn") else None),
                row("Notification flags", f"{hexs(receiver['notif'][:3])} (wireless notifications "
                    f"{'on' if receiver['notif'][1] & 0x01 else 'off'})" if receiver.get("notif") else None, True),
                row("Name in pairing record", rname[2:2 + rname[1]].decode(errors="replace") if rname else None),
                row("Pairing record", hexs(self.pairing[:16]), True),
                row("Extended pairing record", (hexs(ext[:16]) if include_serial else hidden) if ext else None, True),
                row("Firmware register, entry 3", hexs(receiver["fw3"][:3]) if receiver.get("fw3") else None, True)]})

        usb = self.t.selected
        collections = []
        for i in self.t.interfaces:
            page, usage = i.get("usage_page"), i.get("usage")
            kind = {(1, 2): "mouse", (1, 6): "keyboard", (1, 0x80): "system control", (0xC, 1): "consumer control",
                    (0xFF00, 1): "HID++ short reports", (0xFF00, 2): "HID++ long reports",
                    (0xFF00, 4): "HID++ very long reports", (0x59, 1): "lighting (Windows LampArray)"
                    }.get((page, usage), f"page {page:#06x}, usage {usage:#06x}")
            used = " (used)" if i["path"] in self.t.used_paths else ""
            number = i.get("interface_number")
            collections.append(f"{'Interface ' + str(number) if number is not None and number >= 0 else 'Virtual'}: "
                               f"{kind}{used}")
        usb_rows = []
        if not wireless:
            usb_rows += [
                row("USB ID", f"{VID:04X}:{self.t.product_id:04X}"),
                row("Product name", usb.get("product_string") or "(not reported)"),
                row("Manufacturer", usb.get("manufacturer_string") or "(not reported)"),
                row("Device release", f"{usb.get('release_number', 0) >> 8:x}.{usb.get('release_number', 0) & 255:02x}"
                    if usb.get("release_number") is not None else None),
                row("USB serial string", (usb.get("serial_number") or "(empty)") if include_serial else hidden)]
        usb_rows += [row("HID collections", "; ".join(collections)),
                     row("HID paths used", "; ".join(self.t.used_paths), True)]
        sections.append({"title": "USB and HID", "rows": usb_rows})

        feat_rows = []
        for f in features or []:
            text = (f["name"] or "Not documented") + f", index {f['index']}, version {f['version']}"
            if f["flags"]:
                text += " (" + ", ".join(f["flags"]) + ")"
            feat_rows.append(row(f"{f['id']:#06x}", text))
        sections.append({"title": "HID++ features", "hint": "Every feature the mouse lists. Hidden and "
                         "engineering features are for Logitech's own tools; this app only uses the "
                         "documented ones and never calls the others.", "rows": feat_rows or [row("Features", None)]})
        return {"sections": sections, "errors": errors,
                "profile_hex": hexs(profile_raw) if profile_raw else None,
                "rom_profile_hex": hexs(rom_raw) if rom_raw else None}


# --------------------------------------------------------------------------
# Simulated mice for --demo and the tests (values captured from a real G304,
# firmware RQM 68.00 build 0011, and a real G502 HERO, firmware U1 27.03
# build 0010, on 2026-12-01)
# --------------------------------------------------------------------------
def build_profile(size, rate, default, shift, stages, buttons, alt=(), leds=(), name=None, crc=True):
    d = bytearray(b"\xff" * size)
    d[0:3] = bytes([rate, default, shift])
    for i in range(5):
        d[3 + 2 * i:5 + 2 * i] = (stages[i] if i < len(stages) else 0).to_bytes(2, "little")
    d[17] = 0
    for i, b in enumerate(buttons):
        d[32 + 4 * i:36 + 4 * i] = bytes.fromhex(b)
    for i, b in enumerate(alt):
        d[96 + 4 * i:100 + 4 * i] = bytes.fromhex(b)
    if name:
        d[160:208] = name.encode("utf-16-le").ljust(48, b"\0")
    for i, led in enumerate(leds):
        d[208 + 11 * i:219 + 11 * i] = bytes.fromhex(led)
    if crc:
        d[-2:] = crc_ccitt(d[:-2]).to_bytes(2, "big")
    return d


def _directory(size, enabled):
    d = bytearray(b"\xff" * size)
    for i, on in enumerate(enabled):
        d[4 * i:4 * i + 4] = bytes([0, i + 1, 1 if on else 0, 0])
    d[-2:] = crc_ccitt(d[:-2]).to_bytes(2, "big")
    return d


G304_BUTTONS = ["80010001", "80010002", "80010004", "80010008", "80010010"]
G502_FACTORY = ["80010001", "80010002", "80010004", "80010008", "80010010", "9007ffff", "9004ffff",
                "9003ffff", "900affff", "9002ffff", "9001ffff"]
G502_GSHIFT = ["80010001", "80010002", "80010004", "80010008", "80010010", "900bffff", "80020106",
               "80020119", "900affff", "9002ffff", "9001ffff"]
G502_GSHIFT_ALT = ["80010001", "80010002", "80020117", "8002013d", "80020317", "ffffffff", "8002011b",
                   "8002011d", "80020127", "8002012b", "8002032b"]
CYCLE_LED = "0300000000001f40000000"


def _demo_data(device):
    if device == "g304":
        off = "0000000000001f40000000"
        return {
            "features": [0x0000, 0x0001, 0x0003, 0x0005, 0x1D4B, 0x1000, 0x8070, 0x8100, 0x8110, 0x8060,
                         0x8090, 0x00C2, 0x1802, 0x1803, 0x1806, 0x1811, 0x1805, 0x1830, 0x1890, 0x1DF3,
                         0x1E00, 0x1EB0, 0x1861, 0x18B1, 0x1E22, 0x1801, 0x2201],
            "versions": {0x0003: 2, 0x8070: 6, 0x8090: 1, 0x2201: 1},
            "fw": ["021ae08fc70004407400000000010000", "01424f54690000110040749ef475cb00",
                   "0052514d680000110140749ef475cb00"],
            "name": b"G304 Lightspeed Wireless Gaming Mouse", "index": 1, "pid": 0xC53F, "release": 0x4401,
            "product": "USB Receiver", "onboard": "0103010101060600ff0a02", "size": 255,
            "led": ("0100000014", [("00000104", ["0000000000", "0001000100", "00020003c00503e8",
                                                 "0003000ac105003c"])]),
            "dpi_list": "0000c8e0322ee0", "dpi": 1000, "default_dpi": 800, "stage": 1,
            "sectors": {0x0000: _directory(255, [True]),
                        0x0001: build_profile(255, 1, 1, 1, [200, 1000], G304_BUTTONS + ["9005ffff"],
                                              leds=[off, off]),
                        0x0002: bytearray(b"\xff" * 255),
                        0x0101: build_profile(255, 1, 1, 0, [400, 800, 1600, 3200],
                                              G304_BUTTONS + ["90050000"], leds=[off, off], crc=False)},
            "live_leds": {0: "000000000000000000000000"},
        }
    name_alt = [f"0006{2 * i:04x}" for i in range(11)]
    p1 = build_profile(256, 1, 1, 0, [100, 1000, 2000],
                       G502_FACTORY[:5] + ["90070000", "80020119", "80020106", "90050000", "90020000",
                                           "90010000"],
                       alt=name_alt, leds=["0300000000004e20320000"] * 2, name="PROFILE_NAME_DEFAULT")
    p2 = build_profile(256, 1, 1, 0, [1200, 2400, 3200, 6400], G502_FACTORY, leds=[CYCLE_LED] * 2)
    p3 = build_profile(256, 2, 0, 0, [2400], G502_GSHIFT, alt=G502_GSHIFT_ALT, leds=["01ffffff00000000000000"] * 2)
    p4 = build_profile(256, 1, 0, 0, [3200], G502_FACTORY, leds=[CYCLE_LED] * 2)
    rom = lambda p: bytearray(bytes(p[:-2]) + b"\xff\xff")
    return {
        "features": [0x0000, 0x0001, 0x8070, 0x0003, 0x0005, 0x1300, 0x18A1, 0x1E00, 0x1E22, 0x1EB0,
                     0x2201, 0x8060, 0x8100, 0x8110, 0x00C2, 0x1801, 0x1802, 0x1806, 0x18B1],
        "versions": {0x0003: 2, 0x8070: 3, 0x2201: 1, 0x1806: 5},
        "fw": ["023238471000 08c08b000000000000".replace(" ", ""), "00553120270300100 1c08b0000000000".replace(" ", ""),
               "01424f54810000020 0aae60000000000".replace(" ", "")],
        "name": b"G502 HERO Gaming Mouse", "index": 0xFF, "pid": 0xC08B, "release": 0x2703,
        "product": "G502 HERO Gaming Mouse", "onboard": "0102010505 0b10 0100 0a01".replace(" ", ""), "size": 256,
        "led": ("020003", [("00000104", ["0000000000", "000100010005", "0002000ac00503e0",
                                         "00030003c00503e0"]),
                           ("01000204", ["0100000000", "010100010005", "0102000ac00503e0",
                                         "01030003c00503e0"])]),
        "dpi_list": "00006 4e032 6400".replace(" ", ""), "dpi": 2000, "default_dpi": 1000, "stage": 2,
        "sectors": {0x0000: _directory(256, [True, False, False, False, False]), 0x0001: p1, 0x0002: p2,
                    0x0003: p3, 0x0004: p4, 0x0005: bytearray(p2), 0x0006: bytearray(b"\xff" * 256),
                    0x0101: rom(p2), 0x0102: rom(build_profile(256, 1, 2, 0, [400, 800, 1600, 2400], G502_FACTORY)),
                    0x0103: rom(p3), 0x0104: rom(p4),
                    0x0105: rom(build_profile(256, 1, 0, 0, [6400], G502_FACTORY))},
        "live_leds": {0: "00010078d402000000000000", 1: "01010078d402000000000000"},
    }


class DemoDevice:
    """A simulated receiver+G304 or wired G502 that answers like the real ones."""

    def __init__(self, device=DEFAULT_DEVICE):
        self.device = device
        self.kind = model_spec(device)["transport"]
        self.data = data = _demo_data(device)
        self.product_id = data["pid"]
        base = {"vendor_id": VID, "product_id": data["pid"], "release_number": data["release"],
                "manufacturer_string": "Logitech", "product_string": data["product"] + " (simulated)",
                "serial_number": ""}
        self.interfaces = [dict(base, path="demo-0", interface_number=0, usage_page=1, usage=2),
                           dict(base, path="demo-1", interface_number=1, usage_page=1, usage=6),
                           dict(base, path="demo-2a", interface_number=2, usage_page=0xFF00, usage=1),
                           dict(base, path="demo-2b", interface_number=2, usage_page=0xFF00, usage=2)]
        self.selected = self.interfaces[3]
        self.used_paths = ["demo-2a", "demo-2b"]
        self.trace = []
        self.sectors = {k: bytearray(v) for k, v in data["sectors"].items()}
        self.features = data["features"]
        self.dpi, self.stage, self.rate = data["dpi"], data["stage"], 1
        self.live = {z: bytes.fromhex(v) for z, v in data["live_leds"].items()}
        self.write = None

    def _profile(self):
        return decode_profile(self.sectors[1])

    def _reload(self):
        p = self._profile()
        self.rate = p["report_rate_ms"]
        self.stage = min(p["default_stage"] - 1, len(p["stages"]) - 1)
        self.dpi = p["stages"][self.stage]

    def _load_saved_leds(self):
        # The real G502 loads both saved lighting entries into the zones when a
        # profile write ends, the first entry into the logo.
        info, zones = self.data["led"]
        slots = model_spec(self.device).get("led_slots") or {}
        raw = self.sectors[1]
        for z, (zone_hex, effects) in enumerate(zones):
            location = int.from_bytes(bytes.fromhex(zone_hex)[1:3], "big")
            at = 208 + 11 * slots.get(location, min(z, 1))
            entry = raw[at:at + 11]
            index = next((k for k, e in enumerate(effects)
                          if int.from_bytes(bytes.fromhex(e)[2:4], "big") & 0xFF == entry[0]), 0)
            self.live[z] = bytes([z, index]) + bytes(entry[1:11])

    def _feature(self, idx, fn, a):
        d = self.data
        fid = self.features[idx] if idx < len(self.features) else None
        if fid == ROOT:
            if fn == 0:
                want = int.from_bytes(a[0:2], "big")
                return bytes([self.features.index(want), 0, 0]) if want in self.features else bytes(3)
            return bytes([4, 2, a[2]])
        if fid == FEATURE_SET:
            if fn == 0:
                return bytes([len(self.features) - 1])
            f = self.features[a[0]]
            flags = 0x40 if f == 0x1E00 else (0x60 if 0x1800 <= f < 0x1F00 else 0)
            return f.to_bytes(2, "big") + bytes([flags, d["versions"].get(f, 0)])
        if fid == FW_INFO:
            if fn == 0:
                return bytes.fromhex(d["fw"][0])
            if fn == 1:
                return bytes.fromhex(d["fw"][1 + a[0]])
            raise HidppError("demo", 7)
        if fid == NAME_TYPE:
            name = d["name"]
            return bytes([len(name)]) if fn == 0 else (name[a[0]:a[0] + 16] if fn == 1 else b"\x03")
        if fid == BATTERY:
            return b"\x5a\x32\x00" if fn == 0 else bytes.fromhex("0400a0fa0f")
        if fid == LED:
            info, zones = d["led"]
            if fn == 0:
                return bytes.fromhex(info)
            if fn == 1:
                return bytes.fromhex(zones[a[0]][0])
            if fn == 2:
                return bytes.fromhex(zones[a[0]][1][a[1]])
            if fn == 3:
                zone, index = a[0], a[1]
                if self.device == "g502":
                    self.live[zone] = bytes([zone, index]) + bytes(a[2:12])
                return b""
            if fn == 14:
                return self.live.get(a[0], bytes([a[0]]))
            return b""
        if fid == ONBOARD:
            if fn == 0:
                return bytes.fromhex(d["onboard"])
            if fn == 2:
                return b"\x01"
            if fn == 3:
                self._reload()
                return b""
            if fn == 4:
                return b"\x00\x01"
            if fn == 5:
                sector, off = int.from_bytes(a[0:2], "big"), int.from_bytes(a[2:4], "big")
                if sector not in self.sectors:
                    raise HidppError("demo", 2)
                return bytes(self.sectors[sector][off:off + 16])
            if fn == 6:
                self.write = [int.from_bytes(a[0:2], "big"), int.from_bytes(a[4:6], "big"), bytearray()]
                return b""
            if fn == 7:
                self.write[2] += a[:16]
                return b""
            if fn == 8:
                sector, size, data = self.write
                self.sectors[sector] = bytearray(data[:size])
                self.write = None
                if self.device == "g502" and sector == 1:
                    self._load_saved_leds()
                return b""
            if fn == 11:
                return bytes([self.stage])
            if fn == 12:
                self.stage = a[0]
                self.dpi = self._profile()["stages"][self.stage]
                return b""
        if fid == REPORT_RATE:
            if fn == 0:
                return b"\x8b"
            if fn == 1:
                return bytes([self.rate])
            raise HidppError("demo", 2)
        if fid == MODE_STATUS:
            return b"\x01" if fn == 0 else b"\x02"
        if fid == DPI:
            if fn == 0:
                return b"\x01"
            if fn == 1:
                return bytes.fromhex(d["dpi_list"])
            if fn == 2:
                return b"\x00" + self.dpi.to_bytes(2, "big") + d["default_dpi"].to_bytes(2, "big")
            if fn == 3:
                self.dpi = int.from_bytes(a[1:3], "big")
                return b""
        raise HidppError("demo", 7)

    def request(self, report, match, timeout=TIMEOUT_S):
        r = bytes(report)
        index = self.data["index"]
        if r[1] == RECEIVER and self.kind == "receiver":
            sub, reg, p = r[2], r[3], r[4]
            table = {(0x00, 0): "000100", (0x02, 0): "000100", (0xF1, 1): "014401", (0xF1, 2): "020005",
                     (0xF1, 4): "040002", (0xF1, 3): "03aade",
                     (0xB5, 0x03): "03d6f991c208010d", (0xB5, 0x20): "200d0840740d0002b3",
                     (0xB5, 0x30): "3076fe01fe0e00200001", (0xB5, 0x40): "400447333034"}
            data = table.get((reg, p if reg in (0xF1, 0xB5) else 0))
            reply = (bytes([0x11 if sub == 0x83 else 0x10, RECEIVER, sub, reg]) + bytes.fromhex(data)
                     if data else bytes([0x10, RECEIVER, 0x8F, sub, reg, 3, 0]))
        elif r[1] != index:
            reply = bytes([0x10, r[1], 0x8F, r[2], r[3], 8, 0])
        else:
            try:
                out = self._feature(r[2], r[3] >> 4, r[4:20])
                reply = bytes([0x11, index, r[2], r[3]]) + bytes(out)
            except HidppError as exc:
                reply = bytes([0x11, index, 0xFF, r[2], r[3], exc.code])
        reply = reply.ljust(20 if reply[0] == 0x11 else 7, b"\0")
        self.trace.append({"request": hexs(r), "reply": hexs(reply)})
        result = match(reply)
        if result is None:
            raise DeviceError("demo: reply not matched")
        return result

    def close(self):
        pass


# --------------------------------------------------------------------------
# Diagnostics (read-only)
# --------------------------------------------------------------------------
def collect_diagnostics(include_serial=False, transport=None, device=None, path=None):
    device = device or getattr(transport, "device", None) or DEFAULT_DEVICE
    spec = model_spec(device)
    result = {"tool": f"logitech_hidpp.py {VERSION}", "device": {"key": device, "name": spec["name"]},
              "python": sys.version, "platform": platform.platform(), "time": datetime.now().isoformat(),
              "connected": False, "queries": {}}
    try:
        mouse = LogitechMouse(transport, device=device, path=path, backup_dir=None)
    except DeviceError as exc:
        result["connection_error"] = str(exc)
        return result
    result["connected"] = True
    try:
        getters = {"name": mouse.name, "device_type": mouse.device_type, "firmware": mouse.firmware_info,
                   "dpi": mouse.get_dpi, "dpi_range": mouse.dpi_range, "sensor_default_dpi": mouse.sensor_default_dpi,
                   "polling_hz": mouse.get_poll, "polling_options": mouse.poll_options,
                   "onboard_info": mouse.onboard_info, "onboard_mode": mouse.onboard_mode,
                   "current_profile": mouse.current_profile, "current_stage_index": mouse.current_stage_index,
                   "profile_directory": mouse.profile_directory,
                   "profile": lambda: decode_profile(mouse.read_profile()[1]),
                   "factory_profile": lambda: decode_profile(mouse.read_sector(0x0101)),
                   "zones": mouse.zones, "features": mouse.features}
        if mouse.has(BATTERY):
            getters.update(battery=mouse.battery, battery_capability=mouse.battery_capability)
        if mouse.has(MODE_STATUS):
            getters["mode_status"] = lambda: hexs(mouse.mode_status())
        if spec["lighting"]:
            getters["lighting_zones"] = mouse.lighting_zones
        if include_serial:
            getters["serial"] = mouse.serial
        for name, getter in getters.items():
            try:
                result["queries"][name] = {"ok": True, "decoded": getter()}
            except DeviceError as exc:
                result["queries"][name] = {"ok": False, "error": str(exc)}
        result["interfaces"] = [{k: v for k, v in i.items() if include_serial or k != "serial_number"}
                                for i in mouse.t.interfaces]
        trace = [dict(e) for e in mouse.t.trace]
        if not include_serial:
            # Serial numbers and the unit ID appear in a few replies; blank them
            # wherever they occur.
            hidden = []
            fns = [lambda: bytes.fromhex(mouse.firmware_info()["unit_id"])]
            if spec["transport"] == "receiver":
                fns += [lambda: mouse.register(0xB5, bytes([0x30 + mouse.slot]), long=True)[1:5],
                        lambda: mouse.register(0xB5, b"\x03", long=True)[1:5]]
            for fn in fns:
                try:
                    hidden.append(hexs(fn()))
                except DeviceError:
                    pass
            fw = result["queries"].get("firmware", {}).get("decoded")
            if fw:
                fw["unit_id"] = "(hidden)"
            for entry in trace:
                for secret in hidden:
                    for key in ("request", "reply"):
                        if entry.get(key):
                            entry[key] = entry[key].replace(secret, "xx xx xx xx")
        result["trace"] = trace
    finally:
        mouse.close()
    return result


# --------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------
def main(argv=None):
    p = argparse.ArgumentParser(description="Logitech G304 / G502 HERO controller over HID++")
    p.add_argument("--version", action="version", version=f"logitech_hidpp {VERSION}")
    p.add_argument("--device", choices=list(MODELS), default=DEFAULT_DEVICE)
    p.add_argument("--demo", action="store_true", help="Use a simulated mouse")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("info", help="Show the current settings")
    d = sub.add_parser("details", help="Show everything the mouse reports")
    d.add_argument("--json", action="store_true")
    g = sub.add_parser("diagnostics", help="Save a read-only JSON report")
    g.add_argument("--output", default=None)
    g.add_argument("--include-serial", action="store_true")
    r = sub.add_parser("restore-profile", help="Write a saved profile backup back to the mouse")
    r.add_argument("file")
    args = p.parse_args(argv)
    transport = DemoDevice(args.device) if args.demo else None
    try:
        if args.command == "diagnostics":
            output = args.output or f"{args.device}-diagnostics.json"
            report = collect_diagnostics(args.include_serial, transport, args.device)
            Path(output).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
            print(f"Saved {output}")
            return 0 if report["connected"] else 1
        mouse = LogitechMouse(transport, device=args.device)
        try:
            if args.command == "info":
                for key, value in mouse.snapshot().items():
                    print(f"{key}: {json.dumps(value) if isinstance(value, (dict, list)) else value}")
            elif args.command == "details":
                data = mouse.details()
                if args.json:
                    print(json.dumps(data, indent=2))
                else:
                    for s in data["sections"]:
                        print(f"\n== {s['title']} ==")
                        for label, value, _ in s["rows"]:
                            print(f"  {label}: {value}")
            elif args.command == "restore-profile":
                mouse.restore_profile(Path(args.file).read_bytes())
                print(f"Profile restored from {args.file}. Previous profile saved as {mouse.last_backup}")
        finally:
            mouse.close()
    except (DeviceError, ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
