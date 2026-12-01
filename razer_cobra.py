#!/usr/bin/env python3
"""Razer Cobra wired (USB 1532:00A3) and DeathAdder V2 Mini (1532:008C)
controller, revision 2.2.0.

Both mice speak the same configuration protocol: all 14 diagnostic getters
below were confirmed on a DeathAdder V2 Mini 1.02.01 on 2026-12-01. Choose the
mouse with --device (default: cobra).

Pinned to Python 3.14: hidapi does not install on Python 3.15.

Windows 11: py -3.14 -m pip install --upgrade hidapi
            py -3.14 razer_cobra.py
            py -3.14 razer_cobra.py diagnostics --output cobra-diagnostics.json

Diagnostics use a fixed list of configuration queries; they do not change DPI,
lighting, calibration, device mode, or firmware. HID SET_FEATURE carries query
requests as well as setting commands. No bootloader/flashing commands are used.

Protocol evidence: the supplied DeathAdder V2 Mini 1.02.01 firmware, especially
dispatch at 0x78D4, DPI at 0x68CC, lighting at 0x61CC, and sensor at 0x7AC0;
OpenRazer's Cobra-specific routes in driver/razermouse_driver.c and packet
definitions in driver/razerchromacommon.c, inspected 2026-10-21. All 14 diagnostic
getters were confirmed by a user's Cobra 1.00.04 capture on 2026-10-22. This
confirms these read protocols, not identical firmware or physical setter behavior.

Examples:
  py -3.14 razer_cobra.py info
  py -3.14 razer_cobra.py dpi 1600 1200
  py -3.14 razer_cobra.py stages 400 800 1600x1200 3200 --active 2
  py -3.14 razer_cobra.py poll 1000
  py -3.14 razer_cobra.py light static ff8800
  py -3.14 razer_cobra.py light breathing 00ffcc ff0066
  py -3.14 razer_cobra.py light breathing             # random colours
  py -3.14 razer_cobra.py light reactive ff8800 --speed 2
  py -3.14 razer_cobra.py brightness 60
  py -3.14 razer_cobra.py devices
  py -3.14 razer_cobra.py --device da-v2-mini info

Lighting defaults to zone 04 (logo/RGB), the zone exposed for the wired Cobra
by OpenRazer. --led scroll/all is an explicit hardware experiment. Wave remains
an advanced CLI option; the wired Cobra driver does not advertise it. --classic
is retired because class 03 is absent from the reference firmware dispatcher.
Use --temporary on a setting command to select live rather than stored data;
retention across unplugging must still be checked on the actual mouse.
"""

import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import math
import os
from pathlib import Path
import platform
import queue
import sys
import tempfile
import threading
import time

VERSION = "2.2.0"
VID, PID_COBRA, PID_DA_V2_MINI = 0x1532, 0x00A3, 0x008C
# Mice this controller can open. They share one protocol; only the USB product ID differs.
DEVICES = {
    "cobra": {"name": "Razer Cobra wired", "pid": PID_COBRA},
    "da-v2-mini": {"name": "Razer DeathAdder V2 Mini", "pid": PID_DA_V2_MINI},
}
DEFAULT_DEVICE = "cobra"
TRANSACTION_ID = 0xFF
REPORT_LEN = 90
VARSTORE, NOSTORE = 1, 0
# On the user's Cobra, setting DPI below 200 resets it to 1600.
MIN_DPI, MAX_DPI, DPI_STEP, MAX_STAGES = 200, 8500, 50, 5
POLL_TO_CODE = {1000: 1, 500: 2, 125: 8}
CODE_TO_POLL = {v: k for k, v in POLL_TO_CODE.items()}
LED_IDS = {"logo": 0x04, "scroll": 0x01}
STATUS_NAMES = {0: "new", 1: "busy", 2: "success", 3: "failure",
                4: "device timeout", 5: "unsupported"}
EFFECT_NAMES = {0: "off", 1: "static", 2: "breathing", 3: "spectrum",
                4: "wave", 5: "reactive", 8: "custom"}
REFERENCE_FIRMWARE_SHA256 = "46a87a6067df4e7dfc5c66c5e3885a3622fb3e3f2b9aa39b12c2e9ae61b7279e"


class DeviceError(RuntimeError):
    """Device, transport, or protocol error with a user-readable message."""


class ProtocolError(DeviceError):
    pass


class CommandError(DeviceError):
    def __init__(self, request, response):
        self.request, self.response, self.status = request, response, response[0]
        super().__init__(f"Command {request[6]:02X}/{request[7]:02X}: "
                         f"{STATUS_NAMES.get(self.status, 'unknown status')} "
                         f"(0x{self.status:02X}).")


class BusyError(CommandError):
    pass


def device_spec(key):
    """Return the DEVICES entry for a device key, or raise ValueError."""
    try:
        return DEVICES[key]
    except (KeyError, TypeError):
        raise ValueError(f"Unknown mouse {key!r}. Choose one of: {', '.join(DEVICES)}") from None


def usb_id(key):
    return f"{VID:04X}:{device_spec(key)['pid']:04X}"


def _byte(value, name):
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 255:
        raise ValueError(f"{name} must be an integer from 0 to 255")
    return value


def crc(report):
    value = 0
    for ch in report[2:88]:
        value ^= ch
    return value


def build_report(cmd_class, cmd_id, args=b"", size=None, transaction_id=TRANSACTION_ID):
    args = bytes(args)
    size = len(args) if size is None else size
    if not isinstance(size, int) or isinstance(size, bool) or not 0 <= size <= 80:
        raise ValueError("Report data size must be between 0 and 80")
    if len(args) > size:
        raise ValueError("Arguments exceed the declared report data size")
    report = bytearray(REPORT_LEN)
    report[1] = _byte(transaction_id, "Transaction ID")
    report[5] = size
    report[6] = _byte(cmd_class, "Command class")
    report[7] = _byte(cmd_id, "Command ID")
    report[8:8 + len(args)] = args
    report[88] = crc(report)
    return bytes(report)


def normalise_report(data):
    data = bytes(data)
    if len(data) == REPORT_LEN + 1:
        if data[0] != 0:
            raise ProtocolError(f"Unexpected HID report ID 0x{data[0]:02X}")
        data = data[1:]
    if len(data) != REPORT_LEN:
        raise ProtocolError(f"Expected 90 report bytes, received {len(data)}")
    return data


def validate_response(request, data):
    response = normalise_report(data)
    if response[5] > 80:
        raise ProtocolError("Response declares more than 80 argument bytes")
    if response[88] != crc(response):
        raise ProtocolError("Response checksum does not match")
    if response[1] != request[1]:
        raise ProtocolError("Response transaction ID does not match the request")
    if response[2:5] != request[2:5]:
        raise ProtocolError("Response packet number or protocol does not match")
    if response[6:8] != request[6:8]:
        raise ProtocolError("Response command does not match the request")
    return response


class TraceRecorder:
    def __init__(self):
        self.events = deque(maxlen=2000)

    def record(self, direction, data=None, **details):
        entry = {"time": datetime.now().astimezone().isoformat(timespec="milliseconds"),
                 "direction": direction, **details}
        if data is not None:
            entry.update(length=len(data), raw_hex=bytes(data).hex(" "))
        self.events.append(entry)


def interface_info(info, include_serial=False):
    result = {}
    for key in ("path", "vendor_id", "product_id", "release_number", "interface_number",
                "usage_page", "usage", "manufacturer_string", "product_string"):
        value = info.get(key)
        result[key] = value.decode("utf-8", "replace") if isinstance(value, bytes) else value
    if include_serial:
        result["serial_number"] = info.get("serial_number")
    return result


class HidTransport:
    """Serialised HID feature transactions, with one write and bounded read polling."""
    def __init__(self, *, trace=None, delay_ms=20, timeout_ms=500, path=None,
                 transaction_id=None, connect=True, hid_module=None, device=DEFAULT_DEVICE):
        self.device = device or DEFAULT_DEVICE
        spec = device_spec(self.device)
        self.product_id, self.device_name = spec["pid"], spec["name"]
        self.dev = None
        self.interfaces, self.probe_errors, self.selected = [], [], None
        self.trace = trace or TraceRecorder()
        self.lock = threading.RLock()
        if not 1 <= delay_ms <= 1000 or not 50 <= timeout_ms <= 10000:
            raise ValueError("Delay must be 1-1000 ms and timeout 50-10000 ms")
        self.delay = delay_ms / 1000
        self.timeout = timeout_ms / 1000
        self.path, self.transaction_id = path, transaction_id
        if hid_module is None:
            try:
                import hid
            except ImportError as exc:
                raise DeviceError("Install the dependency: py -3.14 -m pip install hidapi") from exc
            hid_module = hid
        self.hid = hid_module
        if connect:
            self.connect()

    def _candidates(self):
        self.interfaces = list(self.hid.enumerate(VID, self.product_id))
        infos = self.interfaces
        if self.path:
            infos = [i for i in infos if interface_info(i)["path"] == self.path]
        return sorted(infos, key=lambda i: (i.get("interface_number") != 0,
                      (i.get("usage_page") or 0) < 0xFF00, i.get("interface_number") or 0))

    def _exchange_raw(self, dev, report):
        wire = b"\x00" + report
        self.trace.record("tx", report)
        try:
            sent = dev.send_feature_report(wire)
            if sent not in (REPORT_LEN, REPORT_LEN + 1):
                raise ProtocolError(f"HID backend reported a short write ({sent!r})")
            deadline = time.monotonic() + self.timeout
            time.sleep(self.delay)
            last_problem, last_busy = "No response", None
            # The read count also bounds this loop when a mocked/odd clock stands still.
            max_reads = max(2, math.ceil(self.timeout / 0.01) + 1)
            for _ in range(max_reads):
                raw = bytes(dev.get_feature_report(0, REPORT_LEN + 1))
                self.trace.record("rx", raw)
                try:
                    response = validate_response(report, raw)
                except ProtocolError as exc:
                    last_problem = str(exc)
                    self.trace.record("ignored", reason=last_problem)
                else:
                    if response[0] not in (0, 1):
                        return response
                    last_problem = STATUS_NAMES[response[0]]
                    if response[0] == 1:
                        last_busy = response
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.01)
        except OSError as exc:
            self.trace.record("io_error", reason=str(exc))
            raise DeviceError(f"HID I/O failed: {exc}. Try reconnecting the mouse.") from exc
        if last_busy is not None:
            raise BusyError(report, last_busy)
        raise ProtocolError(f"No complete matching response: {last_problem}. "
                            "Close other mouse-control applications and retry.")

    def connect(self):
        with self.lock:
            self.close()
            infos = self._candidates()
            if not infos:
                raise DeviceError(f"{self.device_name} ({usb_id(self.device)}) not found"
                                  f"{' on the selected HID path' if self.path else ''}. Is it plugged in?")
            for info in infos:
                dev = None
                try:
                    dev = self.hid.device()
                    dev.open_path(info["path"])
                    tid = TRANSACTION_ID if self.transaction_id is None else self.transaction_id
                    for cmd, size in ((0x81, 2), (0x87, 8)):
                        request = build_report(0, cmd, size=size, transaction_id=tid)
                        response = self._exchange_raw(dev, request)
                        if response[0] == 2 and response[5] >= 2:
                            self.dev, self.selected = dev, info
                            return
                        self.probe_errors.append(f"{cmd:02X}: {STATUS_NAMES.get(response[0], response[0])}")
                except (DeviceError, OSError, ValueError) as exc:
                    self.probe_errors.append(str(exc))
                finally:
                    if dev is not None and dev is not self.dev:
                        try:
                            dev.close()
                        except OSError:
                            pass
            raise DeviceError(f"Found the {self.device_name}, but no HID collection answered a valid configuration "
                              "query. " + "; ".join(self.probe_errors[-3:]))

    def exchange(self, report):
        with self.lock:
            if self.dev is None:
                raise DeviceError("Mouse is not connected")
            return self._exchange_raw(self.dev, report)

    def close(self):
        with self.lock:
            if self.dev is not None:
                dev, self.dev = self.dev, None
                try:
                    dev.close()
                except OSError:
                    pass


def parse_stage(value):
    if isinstance(value, int) and not isinstance(value, bool):
        return value, value
    if isinstance(value, (tuple, list)) and len(value) == 2:
        return tuple(value)
    if isinstance(value, str):
        parts = value.lower().replace("×", "x").split("x")
        if len(parts) == 1:
            return int(parts[0]), int(parts[0])
        if len(parts) == 2:
            return int(parts[0]), int(parts[1])
    raise ValueError("Use a DPI value or an XxY pair, such as 800 or 800x1200")


def parse_rgb(value):
    value = value.removeprefix("#")
    if len(value) != 6 or any(ch not in "0123456789abcdefABCDEF" for ch in value):
        raise argparse.ArgumentTypeError("Use six hex digits, such as ff8800")
    try:
        return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Colour contains invalid hexadecimal digits") from exc


def _rgb(value):
    if len(value) != 3:
        raise ValueError("An RGB colour must contain three bytes")
    return bytes(_byte(v, "Colour component") for v in value)


def decode_stages(response):
    count, active = response[10], response[9]
    if count > MAX_STAGES or active > count:
        raise ProtocolError(f"Invalid DPI stage header: active={active}, count={count}")
    if response[5] < 3 + 7 * count:
        raise ProtocolError("DPI stage response does not contain all declared records")
    stages = []
    for i in range(count):
        off = 11 + 7 * i
        stages.append({"record_id": response[off],
                       "x": int.from_bytes(response[off + 1:off + 3], "big"),
                       "y": int.from_bytes(response[off + 3:off + 5], "big"),
                       "reserved_hex": response[off + 5:off + 7].hex()})
    return {"active": active, "count": count, "stages": stages}


def decode_firmware(response, *, extended=False):
    required = 3 if extended else 2
    if response[5] < required:
        raise ProtocolError("Firmware response is missing version bytes")
    major, minor = response[8:10]
    patch = response[10] if extended else None
    version = f"v{major}.{minor:02d}"
    if patch is not None:
        version += f".{patch:02d}"
    return {"version": version, "major": major, "minor": minor, "patch": patch,
            "source": "extended" if extended else "standard",
            "raw_args_hex": response[8:8 + response[5]].hex(" ")}


def decode_effect(response):
    if response[5] < 12:
        raise ProtocolError("Lighting response needs 12 argument bytes")
    data = response[8:20]
    effect, count = data[2], data[5]
    # The first reply byte is zero in the firmware and captured Cobra reply.
    # It does not echo the requested live/stored selector. Preserve it as raw.
    result = {"zone_id": data[1], "effect_id": effect,
              "effect": EFFECT_NAMES.get(effect, f"unknown (0x{effect:02X})"),
              "parameter_1": data[3], "parameter_2": data[4], "colour_count": count,
              "colours": [], "reply_prefix": data[0], "raw_args_hex": data.hex(" ")}
    if effect in (1, 2, 5) and count in (1, 2):
        result["colours"] = ["#" + data[6 + i * 3:9 + i * 3].hex() for i in range(count)]
    if effect == 5:
        result["speed"] = data[4]
    elif effect == 4:
        result.update(direction=data[3], speed=data[4])
    return result


class Cobra:
    """Controller for any mouse in DEVICES (the name is kept for compatibility)."""

    def __init__(self, transport=None, *, transaction_id=None, device=None, **transport_options):
        if transport is None:
            transport = HidTransport(transaction_id=transaction_id,
                                     device=device or DEFAULT_DEVICE, **transport_options)
        self.t = transport
        self.device = getattr(transport, "device", None) or device or DEFAULT_DEVICE
        device_spec(self.device)
        self.transaction_id = transaction_id

    def close(self):
        self.t.close()

    def _tid(self, cls, cmd, args):
        if self.transaction_id is not None:
            return self.transaction_id
        if cls == 0x0F:
            return 0x3F if cmd == 2 and len(args) >= 3 and args[2] == 2 else 0x1F
        return TRANSACTION_ID

    def _send(self, cmd_class, cmd_id, args=b"", size=None, retries=3, *,
              read_only=False, min_args=0, transaction_id=None):
        tid = self._tid(cmd_class, cmd_id, args) if transaction_id is None else transaction_id
        request = build_report(cmd_class, cmd_id, args, size, tid)
        attempts = max(1, retries) if read_only else 1
        for attempt in range(attempts):
            try:
                response = validate_response(request, self.t.exchange(request))
                if response[0] != 2:
                    if response[0] == 1:
                        raise BusyError(request, response)
                    raise CommandError(request, response)
                if response[5] < min_args:
                    raise ProtocolError(f"Response has {response[5]} argument bytes; "
                                        f"at least {min_args} are needed")
                return response
            except (BusyError, ProtocolError):
                if attempt + 1 == attempts:
                    raise
                time.sleep(0.02)

    def firmware(self):
        return self.firmware_details()["version"]

    def firmware_details(self):
        try:
            r = self._send(0, 0x87, size=8, read_only=True, min_args=3)
        except CommandError as exc:
            if exc.status not in (3, 5):
                raise
            r = self._send(0, 0x81, size=2, read_only=True, min_args=2)
            return decode_firmware(r)
        return decode_firmware(r, extended=True)

    def serial(self):
        r = self._send(0, 0x82, size=22, read_only=True, min_args=22)
        return r[8:30].split(b"\0", 1)[0].decode("ascii", "replace")

    @staticmethod
    def _check_dpi(value):
        if not isinstance(value, int) or isinstance(value, bool) or not MIN_DPI <= value <= MAX_DPI:
            raise ValueError(f"DPI must be an integer from {MIN_DPI} to {MAX_DPI}")
        return ((value + DPI_STEP // 2) // DPI_STEP) * DPI_STEP

    def set_dpi(self, x, y=None, *, persist=True):
        x, y = self._check_dpi(x), self._check_dpi(x if y is None else y)
        data = bytes([int(persist), x >> 8, x & 255, y >> 8, y & 255, 0, 0])
        self._send(4, 5, data)
        return x, y

    def get_dpi(self, *, stored=False):
        r = self._send(4, 0x85, bytes([int(stored)]), size=7, read_only=True, min_args=5)
        return int.from_bytes(r[9:11], "big"), int.from_bytes(r[11:13], "big")

    def set_stages(self, dpis, active=1, *, persist=True):
        pairs = [(self._check_dpi(x), self._check_dpi(y)) for x, y in map(parse_stage, dpis)]
        if not 1 <= len(pairs) <= MAX_STAGES:
            raise ValueError("Use one to five DPI stages")
        if not isinstance(active, int) or isinstance(active, bool) or not 1 <= active <= len(pairs):
            raise ValueError("Active stage must be from 1 to the stage count")
        data = bytearray(38)
        data[:3] = bytes([int(persist), active, len(pairs)])
        for i, (x, y) in enumerate(pairs):
            off = 3 + i * 7
            # Wire record IDs are zero-based; active remains one-based.
            data[off:off + 7] = bytes([i, x >> 8, x & 255, y >> 8, y & 255, 0, 0])
        self._send(4, 6, data)
        return [x if x == y else (x, y) for x, y in pairs], active

    def get_stage_details(self, *, stored=True):
        return decode_stages(self._send(4, 0x86, bytes([int(stored)]), size=38,
                                        read_only=True, min_args=3))

    def get_stages(self):
        """Compatibility view; use get_stage_details to retain separate X/Y values."""
        data = self.get_stage_details()
        return [s["x"] if s["x"] == s["y"] else (s["x"], s["y"])
                for s in data["stages"]], data["active"]

    def set_poll(self, hz):
        if hz not in POLL_TO_CODE:
            raise ValueError("Polling rate must be 125, 500 or 1000 Hz")
        self._send(0, 5, bytes([POLL_TO_CODE[hz]]))

    def get_poll(self):
        r = self._send(0, 0x85, size=1, read_only=True, min_args=1)
        if r[8] not in CODE_TO_POLL:
            raise ProtocolError(f"Unrecognised polling code 0x{r[8]:02X}")
        return CODE_TO_POLL[r[8]]

    @staticmethod
    def _zones(led):
        if led == "all":
            return tuple(LED_IDS.values())
        if led not in LED_IDS:
            raise ValueError("LED must be logo, scroll, or all")
        return (LED_IDS[led],)

    @staticmethod
    def _no_classic(classic):
        if classic:
            raise ValueError("The old --classic route is retired. Use the default extended LED commands.")

    def _ext_effect(self, effect_id, size, extra=b"", led="logo", *, persist=True):
        if size < 3 or len(extra) > size - 3:
            raise ValueError("Lighting effect data exceeds its declared size")
        for zone in self._zones(led):
            data = bytes([int(persist), zone, effect_id]) + extra
            self._send(0x0F, 2, data, size=size)

    def light_off(self, classic=False, *, led="logo", persist=True):
        self._no_classic(classic)
        self._ext_effect(0, 6, led=led, persist=persist)

    def light_static(self, rgb, classic=False, *, led="logo", persist=True):
        self._no_classic(classic)
        self._ext_effect(1, 9, b"\0\0\1" + _rgb(rgb), led, persist=persist)

    def light_spectrum(self, classic=False, *, led="logo", persist=True):
        self._no_classic(classic)
        self._ext_effect(3, 6, led=led, persist=persist)

    def light_breathing(self, rgb1=None, rgb2=None, *, led="logo", persist=True):
        if rgb1 is None:
            if rgb2 is not None:
                raise ValueError("A second colour requires the first colour")
            self._ext_effect(2, 6, led=led, persist=persist)
        elif rgb2 is None:
            self._ext_effect(2, 9, b"\1\0\1" + _rgb(rgb1), led, persist=persist)
        else:
            self._ext_effect(2, 12, b"\2\0\2" + _rgb(rgb1) + _rgb(rgb2), led, persist=persist)

    def light_reactive(self, rgb, speed=2, *, led="logo", persist=True):
        if speed not in (1, 2, 3, 4):
            raise ValueError("Reactive speed must be 1-4")
        self._ext_effect(5, 9, bytes([0, speed, 1]) + _rgb(rgb), led, persist=persist)

    def light_wave(self, direction=1, *, led="logo", persist=True):
        if direction not in (0, 1, 2):
            raise ValueError("Wave direction must be 0, 1 or 2")
        self._ext_effect(4, 6, bytes([direction, 0x28, 0]), led, persist=persist)

    def set_brightness(self, percent=None, classic=False, *, led="logo", persist=True, level=None):
        """Set brightness in percent, or with level= in the mouse's own steps (0-255)."""
        self._no_classic(classic)
        if level is not None:
            value = _byte(level, "Brightness level")
        else:
            if not isinstance(percent, (int, float)) or isinstance(percent, bool) or not 0 <= percent <= 100:
                raise ValueError("Brightness must be 0-100 percent")
            value = int(percent * 255 / 100 + 0.5)
        for zone in self._zones(led):
            self._send(0x0F, 4, bytes([int(persist), zone, value]))
        return value

    def get_brightness(self, *, led="logo", stored=True, raw=False):
        """Brightness in percent, or with raw=True in the mouse's own steps (0-255)."""
        zones = self._zones(led)
        if len(zones) != 1:
            return {name: self.get_brightness(led=name, stored=stored, raw=raw) for name in LED_IDS}
        r = self._send(0x0F, 0x84, bytes([int(stored), zones[0]]), size=3,
                       read_only=True, min_args=3)
        return r[10] if raw else round(r[10] * 100 / 255)

    def get_effect(self, *, led="logo", stored=True):
        zones = self._zones(led)
        if len(zones) != 1:
            return {name: self.get_effect(led=name, stored=stored) for name in LED_IDS}
        r = self._send(0x0F, 0x82, bytes([int(stored), zones[0]]), size=12,
                       read_only=True, min_args=12)
        result = decode_effect(r)
        if result["zone_id"] != zones[0]:
            raise ProtocolError("Lighting response is for a different LED zone")
        return result

    def raw(self, cmd_class, cmd_id, args, *, size=None, transaction_id=None):
        # Advanced explicit command: never automatically resend it.
        return self._send(cmd_class, cmd_id, bytes(args), size,
                          transaction_id=transaction_id)

    def snapshot(self, *, include_serial=True):
        result = {"device": device_spec(self.device)["name"], "device_key": self.device,
                  "usb_id": usb_id(self.device), "errors": {}}
        getters = {"firmware": self.firmware, "dpi": self.get_dpi,
                   "polling_hz": self.get_poll, "dpi_stages": self.get_stage_details,
                   "brightness_percent": self.get_brightness,
                   "brightness_level": lambda: self.get_brightness(raw=True), "lighting": self.get_effect}
        if include_serial:
            getters["serial"] = self.serial
        for name, getter in getters.items():
            try:
                result[name] = getter()
            except DeviceError as exc:
                result["errors"][name] = str(exc)
        return result


# These getters were also observed succeeding on a wired Cobra 1.00.04.
# There is deliberately no scan over arbitrary command IDs.
DIAGNOSTIC_QUERIES = (
    ("firmware", 0, 0x81, b"", 2, 2, "Cobra driver"),
    ("firmware_extended", 0, 0x87, b"", 8, 4, "Reference firmware: 0x6624"),
    ("device_mode", 0, 0x84, b"", 2, 1, "Cobra driver / reference: 0x6666"),
    ("polling", 0, 0x85, b"", 1, 1, "Cobra driver"),
    ("dpi_live", 4, 0x85, b"\0", 7, 5, "Cobra driver"),
    ("dpi_stored", 4, 0x85, b"\1", 7, 5, "Reference firmware: 0x74B6"),
    ("stages_live", 4, 0x86, b"\0", 38, 3, "Reference firmware: 0x7020"),
    ("stages_stored", 4, 0x86, b"\1", 38, 3, "Cobra driver / reference: 0x6F2E"),
    ("brightness_logo", 0x0F, 0x84, b"\1\4", 3, 3, "Cobra driver"),
    ("effect_logo", 0x0F, 0x82, b"\1\4", 12, 12, "Reference firmware: 0x6296"),
    ("lighting_capabilities", 0x0F, 0x80, b"\4\0", 5, 0, "Reference firmware: 0x6262"),
    ("sensor_capabilities", 0x0B, 0x80, b"", 2, 2, "Reference firmware: 0x7AF0"),
    ("sensor_calibration_state", 0x0B, 0x83, b"\0\4", 3, 3, "Reference firmware: 0x7AFA"),
    ("sensor_data", 0x0B, 0x85, b"", 10, 10, "Reference firmware: 0x7B20"),
)


def collect_diagnostics(*, include_serial=False, transport=None, **transport_options):
    trace = getattr(transport, "trace", None) or TraceRecorder()
    result = {"schema": "razer-cobra-diagnostics/1", "script_version": VERSION,
              "timestamp": datetime.now().astimezone().isoformat(),
              "platform": platform.platform(), "python": sys.version,
              "configuration_read_only": True, "serial_included": include_serial,
              "reference_firmware_bin_sha256": REFERENCE_FIRMWARE_SHA256,
              "queries": {}, "interfaces": [], "connection_error": None}
    t = transport
    try:
        if t is None:
            t = HidTransport(trace=trace, connect=False, **transport_options)
        key = getattr(t, "device", None) or transport_options.get("device") or DEFAULT_DEVICE
        result["device"] = {"key": key, "name": device_spec(key)["name"], "usb_id": usb_id(key)}
        if isinstance(t, HidTransport):
            t.connect()
        result["connected"] = True
        result["selected_interface"] = interface_info(getattr(t, "selected", None) or {}, include_serial)
        mouse = Cobra(t, transaction_id=transport_options.get("transaction_id"), device=key)
        queries = list(DIAGNOSTIC_QUERIES)
        if include_serial:
            queries.append(("serial", 0, 0x82, b"", 22, 22, "Cobra driver"))
        for name, cls, cmd, data, size, minimum, source in queries:
            entry = {"class": cls, "command": cmd, "request_size": size, "source": source}
            try:
                r = mouse._send(cls, cmd, data, size, retries=1, read_only=True, min_args=minimum)
                entry.update(ok=True, status=r[0], transaction_id=r[1], data_size=r[5],
                             data_hex=r[8:8 + r[5]].hex(" "), report_hex=r.hex(" "))
                if name.startswith("stages_"):
                    entry["decoded"] = decode_stages(r)
                elif name.startswith("dpi_"):
                    entry["decoded"] = {"x": int.from_bytes(r[9:11], "big"),
                                        "y": int.from_bytes(r[11:13], "big")}
                elif name == "polling":
                    entry["decoded"] = {"code": r[8], "hz": CODE_TO_POLL.get(r[8])}
                elif name in ("firmware", "firmware_extended"):
                    entry["decoded"] = decode_firmware(r, extended=name == "firmware_extended")
                elif name == "brightness_logo":
                    entry["decoded"] = {"zone_id": r[9], "raw": r[10],
                                        "percent": round(r[10] * 100 / 255)}
                elif name == "effect_logo":
                    entry["decoded"] = decode_effect(r)
                elif name == "sensor_calibration_state":
                    entry["decoded"] = {"selector": r[9], "flag": r[10],
                                        "interpretation": "Raw flag; no lift-off distance inferred"}
                elif name in ("lighting_capabilities", "sensor_capabilities", "sensor_data"):
                    entry["decoded"] = {"raw_bytes": list(r[8:8 + r[5]])}
            except DeviceError as exc:
                entry.update(ok=False, error=str(exc))
                if isinstance(exc, CommandError):
                    entry.update(status=exc.status, report_hex=exc.response.hex(" "))
            result["queries"][name] = entry
    except (DeviceError, OSError, ValueError) as exc:
        result.update(connected=False, connection_error=str(exc))
    finally:
        if t is not None:
            result["interfaces"] = [interface_info(i, include_serial) for i in getattr(t, "interfaces", [])]
            result["probe_errors"] = list(getattr(t, "probe_errors", []))
            t.close()
        result["trace"] = list(trace.events)
    return result


def save_json(path, data):
    path = Path(path).expanduser().resolve()
    fd, temp_path = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(data, output, indent=2, ensure_ascii=True)
            output.write("\n")
        os.replace(temp_path, path)
    finally:
        if os.path.exists(temp_path):
            os.unlink(temp_path)
    return path


def _hex_byte(value):
    try:
        return _byte(int(value, 16), "Hexadecimal value")
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def build_parser():
    p = argparse.ArgumentParser(description="Razer Cobra wired / DeathAdder V2 Mini controller")
    p.add_argument("--version", action="version", version=VERSION)
    p.add_argument("--device", choices=list(DEVICES), default=DEFAULT_DEVICE,
                   help=f"Which mouse to control (default: {DEFAULT_DEVICE})")
    p.add_argument("--delay-ms", type=int, default=20, help="Delay before reading a response (default: 20)")
    p.add_argument("--timeout-ms", type=int, default=500, help="Response polling budget (default: 500)")
    p.add_argument("--path", help="Use one exact HID path shown by devices/diagnostics")
    p.add_argument("--transaction-id", type=_hex_byte, help="Override transaction ID for diagnostics (hex)")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("gui", help="Open the GUI (default)")
    i = sub.add_parser("info", help="Read current settings; individual errors do not hide other fields")
    i.add_argument("--json", action="store_true")
    sub.add_parser("devices", help="List Cobra HID collections without configuration queries")
    d = sub.add_parser("diagnostics", aliases=["diagnose"], help="Save a read-only diagnostic JSON")
    d.add_argument("--output", type=Path, default=Path("cobra-diagnostics.json"))
    d.add_argument("--include-serial", action="store_true", help="Also include the serial number")
    dp = sub.add_parser("dpi", help=f"Set DPI ({MIN_DPI}-{MAX_DPI}), optionally separate X and Y")
    dp.add_argument("x", type=int, help=f"X DPI, {MIN_DPI}-{MAX_DPI}")
    dp.add_argument("y", type=int, nargs="?", help=f"Y DPI, {MIN_DPI}-{MAX_DPI}; defaults to X")
    st = sub.add_parser("stages", help="Set 1-5 DPI values or XxY pairs")
    st.add_argument("values", nargs="+", help=f"Each axis must be {MIN_DPI}-{MAX_DPI} DPI")
    st.add_argument("--active", type=int, default=1)
    po = sub.add_parser("poll", help="Set polling rate")
    po.add_argument("hz", type=int, choices=sorted(POLL_TO_CODE))
    light = sub.add_parser("light", help="Set lighting; wave and non-logo zones need hardware confirmation")
    light.add_argument("effect", choices=["static", "spectrum", "breathing", "reactive", "wave", "off"])
    light.add_argument("colors", nargs="*", type=parse_rgb)
    light.add_argument("--direction", type=int, choices=[0, 1, 2], default=1)
    light.add_argument("--speed", type=int, choices=[1, 2, 3, 4], default=2)
    br = sub.add_parser("brightness", help="Set brightness in percent")
    br.add_argument("percent", type=int, choices=range(101), metavar="0-100")
    for setting in (dp, st, light, br):
        setting.add_argument("--temporary", action="store_true", help="Use live rather than stored settings")
    for lighting in (light, br):
        lighting.add_argument("--led", choices=["logo", "scroll", "all"], default="logo")
        lighting.add_argument("--classic", action="store_true", help=argparse.SUPPRESS)
    raw = sub.add_parser("raw", help="Advanced explicit command: class ID [arguments], all hexadecimal")
    raw.add_argument("bytes", type=_hex_byte, nargs="+")
    raw.add_argument("--size", type=int, help="Declared data size, 0-80 (allows padded getter requests)")
    return p


def transport_options(args):
    return dict(delay_ms=args.delay_ms, timeout_ms=args.timeout_ms,
                path=args.path, transaction_id=args.transaction_id,
                device=getattr(args, "device", DEFAULT_DEVICE))


def apply_lighting(mouse, effect, colors=(), *, speed=2, direction=1, led="logo", persist=True):
    expected = {"static": (1,), "reactive": (1,), "breathing": (0, 1, 2),
                "spectrum": (0,), "wave": (0,), "off": (0,)}
    if effect not in expected or len(colors) not in expected[effect]:
        raise ValueError(f"Invalid colour count for {effect}")
    kw = dict(led=led, persist=persist)
    if effect == "static":
        mouse.light_static(colors[0], **kw)
    elif effect == "reactive":
        mouse.light_reactive(colors[0], speed, **kw)
    elif effect == "breathing":
        mouse.light_breathing(*colors, **kw)
    elif effect == "spectrum":
        mouse.light_spectrum(**kw)
    elif effect == "wave":
        mouse.light_wave(direction, **kw)
    else:
        mouse.light_off(**kw)


def format_snapshot(data):
    lines = [f"Device: {data.get('device', DEVICES[DEFAULT_DEVICE]['name'])} "
             f"({data.get('usb_id', usb_id(DEFAULT_DEVICE))})"]
    for name, value in data.items():
        if name in ("errors", "device", "device_key", "usb_id"):
            continue
        lines.append(f"{name}: {json.dumps(value) if isinstance(value, (list, tuple, dict)) else value}")
    lines.extend(f"{name}: unavailable ({error})" for name, error in data["errors"].items())
    return "\n".join(lines)


def run_cli(args):
    options = transport_options(args)
    if args.cmd in ("diagnostics", "diagnose"):
        report = collect_diagnostics(include_serial=args.include_serial, **options)
        path = save_json(args.output, report)
        passed = sum(q["ok"] for q in report["queries"].values())
        print(f"Saved {path}\nConfiguration queries succeeded: {passed}/{len(report['queries'])}")
        if report["connection_error"]:
            print("Connection:", report["connection_error"])
        return 0 if report["connected"] else 1
    if args.cmd == "devices":
        t = HidTransport(connect=False, **options)
        try:
            print(json.dumps([interface_info(i) for i in t._candidates()], indent=2))
        finally:
            t.close()
        return 0
    if args.cmd == "raw" and len(args.bytes) < 2:
        raise ValueError("raw requires at least a command class and command ID")
    m = Cobra(**options)
    try:
        if args.cmd == "info":
            data = m.snapshot()
            print(json.dumps(data, indent=2) if args.json else format_snapshot(data))
        elif args.cmd == "dpi":
            target = m.set_dpi(args.x, args.y, persist=not args.temporary)
            print("DPI accepted: %d x %d" % target)
            print("DPI readback: %d x %d" % m.get_dpi())
        elif args.cmd == "stages":
            values, active = m.set_stages(args.values, args.active, persist=not args.temporary)
            print("Stages accepted:", values, "active", active)
            print("Readback:", json.dumps(m.get_stage_details(stored=not args.temporary)))
        elif args.cmd == "poll":
            m.set_poll(args.hz)
            print("Polling rate accepted:", args.hz, "Hz; readback:", m.get_poll(), "Hz")
        elif args.cmd == "light":
            m._no_classic(args.classic)
            apply_lighting(m, args.effect, args.colors, speed=args.speed,
                           direction=args.direction, led=args.led, persist=not args.temporary)
            print("Lighting request accepted:", args.effect, "zone:", args.led)
            print("Readback:", json.dumps(m.get_effect(led=args.led, stored=not args.temporary)))
        elif args.cmd == "brightness":
            m.set_brightness(args.percent, args.classic, led=args.led, persist=not args.temporary)
            print("Brightness accepted:", args.percent, "%; readback:",
                  m.get_brightness(led=args.led, stored=not args.temporary))
        elif args.cmd == "raw":
            r = m.raw(*args.bytes[:2], args.bytes[2:], size=args.size)
            print("Status:", STATUS_NAMES.get(r[0], r[0]), "data:", r[8:8 + r[5]].hex(" "))
    finally:
        m.close()
    return 0


def run_gui(args):
    import tkinter as tk
    from tkinter import colorchooser, filedialog, ttk

    root = tk.Tk()
    root.title(f"{device_spec(args.device)['name']} Control {VERSION}")
    root.geometry("550x670")
    root.minsize(500, 620)
    style = ttk.Style(root)
    style.configure("TLabel", font=("Segoe UI", 10))
    book = ttk.Notebook(root)
    book.pack(fill="both", expand=True, padx=10, pady=10)
    tabs = {}
    for title in ("Performance", "Lighting", "Info"):
        tabs[title] = ttk.Frame(book, padding=14)
        book.add(tabs[title], text=title)

    executor, results = ThreadPoolExecutor(max_workers=1), queue.Queue()
    state = {"mouse": None, "busy": False, "closing": False}
    status = tk.StringVar(value="Connecting…")
    saved = tk.BooleanVar(value=True)
    footer = ttk.Frame(root, padding=(10, 0, 10, 8))
    footer.pack(fill="x")
    ttk.Checkbutton(footer, text="Save DPI and lighting on mouse", variable=saved).pack(anchor="w")
    status_label = ttk.Label(footer, textvariable=status, wraplength=510)
    status_label.pack(fill="x", pady=6)
    buttons = []

    def submit(label, action, callback=None, needs_mouse=True):
        if state["busy"] or state["closing"]:
            return
        state["busy"] = True
        status.set(label + "…")
        for button in buttons:
            button.state(["disabled"])

        def work():
            try:
                if needs_mouse and state["mouse"] is None:
                    state["mouse"] = Cobra(**transport_options(args))
                result = action(state["mouse"])
                results.put((result, None, callback, label))
            except Exception as exc:
                if type(exc) is DeviceError or isinstance(exc, OSError):
                    if state["mouse"] is not None:
                        state["mouse"].close()
                        state["mouse"] = None
                results.put((None, exc, callback, label))
        executor.submit(work)

    def poll_results():
        if state["closing"]:
            return
        try:
            value, error, callback, label = results.get_nowait()
        except queue.Empty:
            pass
        else:
            state["busy"] = False
            for button in buttons:
                button.state(["!disabled"])
            if error:
                status.set("Error: " + str(error))
            else:
                status.set(label + " completed")
                if callback:
                    try:
                        callback(value)
                    except Exception as exc:
                        status.set("Display error: " + str(exc))
        root.after(50, poll_results)

    def guarded(fn):
        def call():
            try:
                fn()
            except (ValueError, DeviceError, tk.TclError, argparse.ArgumentTypeError) as exc:
                status.set("Error: " + str(exc))
        return call

    def button(parent, title, action, **grid):
        widget = ttk.Button(parent, text=title, command=guarded(action))
        widget.grid(**grid)
        buttons.append(widget)
        return widget

    perf = tabs["Performance"]
    perf.columnconfigure(1, weight=1)
    x_var, y_var = tk.StringVar(value="800"), tk.StringVar(value="800")
    linked = tk.BooleanVar(value=True)
    ttk.Label(perf, text="DPI X").grid(row=0, column=0, sticky="w")
    ttk.Spinbox(perf, from_=MIN_DPI, to=MAX_DPI, increment=50, textvariable=x_var,
                width=10).grid(row=0, column=1, sticky="w", pady=4)
    ttk.Label(perf, text="DPI Y").grid(row=1, column=0, sticky="w")
    y_box = ttk.Spinbox(perf, from_=MIN_DPI, to=MAX_DPI, increment=50,
                        textvariable=y_var, width=10)
    y_box.grid(row=1, column=1, sticky="w", pady=4)

    def link_axes():
        y_box.state(["disabled"] if linked.get() else ["!disabled"])
    ttk.Checkbutton(perf, text="Use X for both axes", variable=linked,
                    command=link_axes).grid(row=2, column=1, sticky="w")
    link_axes()

    def show_dpi(pair):
        x_var.set(str(pair[0]))
        y_var.set(str(pair[1]))
        linked.set(pair[0] == pair[1])
        link_axes()

    def apply_dpi():
        x, y, persist = int(x_var.get()), None if linked.get() else int(y_var.get()), saved.get()
        def work(mouse):
            target = mouse.set_dpi(x, y, persist=persist)
            return target, mouse.get_dpi()
        def done(value):
            target, actual = value
            show_dpi(actual)
            status.set(f"DPI readback: {actual[0]} × {actual[1]}" +
                       (f" (requested {target[0]} × {target[1]})" if target != actual else ""))
        submit("Applying DPI", work, done)
    button(perf, "Apply DPI", apply_dpi, row=3, column=1, sticky="w", pady=8)
    ttk.Separator(perf).grid(row=4, column=0, columnspan=2, sticky="ew", pady=10)
    ttk.Label(perf, text="DPI stages (comma separated, up to 5)").grid(
        row=5, column=0, columnspan=2, sticky="w")
    stage_var = tk.StringVar(value="400, 800, 1600, 3200")
    ttk.Entry(perf, textvariable=stage_var, width=43).grid(
        row=6, column=0, columnspan=2, sticky="ew", pady=6)
    ttk.Label(perf, text="Use 800x1200 for separate axes.").grid(
        row=7, column=0, columnspan=2, sticky="w")
    ttk.Label(perf, text="Active stage").grid(row=8, column=0, sticky="w", pady=6)
    active_var = tk.StringVar(value="1")
    ttk.Spinbox(perf, from_=1, to=5, textvariable=active_var, width=5).grid(
        row=8, column=1, sticky="w")

    def show_stages(value):
        stage_var.set(", ".join(str(s["x"]) if s["x"] == s["y"] else
                                f"{s['x']}x{s['y']}" for s in value["stages"]))
        active_var.set(str(value["active"]))

    def apply_stages():
        stages = [v.strip() for v in stage_var.get().split(",") if v.strip()]
        active, persist = int(active_var.get()), saved.get()
        def work(mouse):
            mouse.set_stages(stages, active, persist=persist)
            return mouse.get_stage_details(stored=persist)
        submit("Applying stages", work, show_stages)
    button(perf, "Apply stages", apply_stages, row=9, column=1, sticky="w", pady=6)
    ttk.Separator(perf).grid(row=10, column=0, columnspan=2, sticky="ew", pady=10)
    ttk.Label(perf, text="Polling rate (Hz)").grid(row=11, column=0, sticky="w")
    poll_var = tk.StringVar(value="1000")
    ttk.Combobox(perf, textvariable=poll_var, values=[125, 500, 1000], state="readonly",
                 width=8).grid(row=11, column=1, sticky="w")

    def apply_poll():
        hz = int(poll_var.get())
        def work(mouse):
            mouse.set_poll(hz)
            return mouse.get_poll()
        submit("Applying polling rate", work,
               lambda value: (poll_var.set(str(value)), status.set(f"Polling readback: {value} Hz")))
    button(perf, "Apply polling rate", apply_poll, row=12, column=1, sticky="w", pady=8)

    light = tabs["Lighting"]
    light.columnconfigure(1, weight=1)
    ttk.Label(light, text="Logo / RGB lighting").grid(row=0, column=0, columnspan=2, sticky="w", pady=6)
    effect_var = tk.StringVar(value="static")
    ttk.Label(light, text="Effect").grid(row=1, column=0, sticky="w")
    ttk.Combobox(light, textvariable=effect_var, state="readonly", width=15,
                 values=["static", "spectrum", "breathing", "reactive", "off"]).grid(
        row=1, column=1, sticky="w", pady=6)
    colours = ["#00ff88", "#ff0066"]
    colour_buttons = []
    for index in (0, 1):
        ttk.Label(light, text=f"Colour {index + 1}").grid(row=2 + index, column=0, sticky="w")
        choose = ttk.Button(light, text=colours[index])
        def pick(i=index, widget=choose):
            result = colorchooser.askcolor(color=colours[i], parent=root)[1]
            if result:
                colours[i] = result
                widget.config(text=result)
        choose.config(command=pick)
        choose.grid(row=2 + index, column=1, sticky="w", pady=6)
        colour_buttons.append(choose)
    breathing_var = tk.StringVar(value="one colour")
    ttk.Label(light, text="Breathing").grid(row=4, column=0, sticky="w")
    ttk.Combobox(light, textvariable=breathing_var, state="readonly", width=15,
                 values=["random", "one colour", "two colours"]).grid(row=4, column=1, sticky="w", pady=6)
    speed_var = tk.StringVar(value="2")
    ttk.Label(light, text="Reactive speed").grid(row=5, column=0, sticky="w")
    ttk.Spinbox(light, from_=1, to=4, textvariable=speed_var, width=5).grid(row=5, column=1, sticky="w", pady=6)

    def apply_light():
        effect, persist, speed = effect_var.get(), saved.get(), int(speed_var.get())
        colors = [parse_rgb(c) for c in colours]
        if effect == "breathing":
            colors = colors[:{"random": 0, "one colour": 1, "two colours": 2}[breathing_var.get()]]
        elif effect in ("static", "reactive"):
            colors = colors[:1]
        else:
            colors = []
        def work(mouse):
            apply_lighting(mouse, effect, colors, speed=speed, persist=persist)
            return mouse.get_effect(stored=persist)
        def done(value):
            show_lighting(value)
            status.set("Lighting readback: " + value["effect"] +
                       (f" (requested {effect})" if value["effect"] != effect else ""))
        submit("Applying lighting", work, done)
    button(light, "Apply lighting", apply_light, row=6, column=1, sticky="w", pady=10)
    ttk.Separator(light).grid(row=7, column=0, columnspan=2, sticky="ew", pady=12)
    brightness_var = tk.DoubleVar(value=100)
    brightness_label = tk.StringVar(value="100%")
    ttk.Label(light, text="Brightness").grid(row=8, column=0, sticky="w")
    ttk.Scale(light, from_=0, to=100, variable=brightness_var, length=240,
              command=lambda v: brightness_label.set(f"{round(float(v))}%")).grid(row=8, column=1, sticky="w")
    ttk.Label(light, textvariable=brightness_label).grid(row=9, column=1, sticky="w")

    def show_brightness(value):
        brightness_var.set(value)
        brightness_label.set(f"{value}%")

    def show_lighting(value):
        if value["effect"] in ("static", "spectrum", "breathing", "reactive", "off"):
            effect_var.set(value["effect"])
        for i, colour in enumerate(value["colours"][:2]):
            colours[i] = colour
            colour_buttons[i].config(text=colour)
        if value["effect"] == "breathing" and value["colour_count"] in (0, 1, 2):
            breathing_var.set({0: "random", 1: "one colour", 2: "two colours"}[value["colour_count"]])
        if value["effect"] == "reactive" and value.get("speed") in (1, 2, 3, 4):
            speed_var.set(str(value["speed"]))

    def apply_brightness():
        value, persist = round(brightness_var.get()), saved.get()
        def work(mouse):
            mouse.set_brightness(value, persist=persist)
            return mouse.get_brightness(stored=persist)
        submit("Applying brightness", work, show_brightness)
    button(light, "Apply brightness", apply_brightness, row=10, column=1, sticky="w", pady=10)

    info = tabs["Info"]
    info.columnconfigure(0, weight=1)
    info.rowconfigure(0, weight=1)
    text_frame = ttk.Frame(info)
    text_frame.grid(row=0, column=0, sticky="nsew")
    text_box = tk.Text(text_frame, wrap="word", width=54, height=20, state="disabled")
    scrollbar = ttk.Scrollbar(text_frame, orient="vertical", command=text_box.yview)
    text_box.config(yscrollcommand=scrollbar.set)
    scrollbar.pack(side="right", fill="y")
    text_box.pack(side="left", fill="both", expand=True)

    def display_snapshot(value):
        text_box.config(state="normal")
        text_box.delete("1.0", "end")
        text_box.insert("end", format_snapshot(value))
        text_box.config(state="disabled")
        if "dpi" in value:
            show_dpi(value["dpi"])
        if "dpi_stages" in value:
            show_stages(value["dpi_stages"])
        if "polling_hz" in value:
            poll_var.set(str(value["polling_hz"]))
        if "brightness_percent" in value:
            show_brightness(value["brightness_percent"])
        if "lighting" in value:
            show_lighting(value["lighting"])
        status.set("Settings read" + ("; some fields unavailable (see Info)" if value["errors"] else ""))

    def refresh():
        submit("Reading settings", lambda m: m.snapshot(), display_snapshot)
    button(info, "Read current settings", refresh, row=1, column=0, sticky="w", pady=8)

    def save_diagnostics():
        path = filedialog.asksaveasfilename(parent=root, title="Save mouse diagnostics",
                                           initialfile=f"{args.device}-diagnostics.json",
                                           defaultextension=".json", filetypes=[("JSON", "*.json")])
        if not path:
            return
        def work(_):
            if state["mouse"] is not None:
                state["mouse"].close()
                state["mouse"] = None
            report = collect_diagnostics(**transport_options(args))
            return save_json(path, report), report
        def done(value):
            path, report = value
            count = sum(q["ok"] for q in report["queries"].values())
            status.set(f"Saved {path.name}: {count}/{len(report['queries'])} queries succeeded")
        submit("Collecting diagnostics", work, done, needs_mouse=False)
    button(info, "Save diagnostic JSON", save_diagnostics, row=2, column=0, sticky="w", pady=4)
    ttk.Label(info, text="Diagnostics query settings and capabilities. Extra firmware-derived "
              "queries may be unsupported; their replies help refine this controller.",
              wraplength=450).grid(row=3, column=0, sticky="w", pady=8)

    def reconnect():
        def work(_):
            if state["mouse"] is not None:
                state["mouse"].close()
                state["mouse"] = None
            state["mouse"] = Cobra(**transport_options(args))
            return state["mouse"].snapshot()
        submit("Reconnecting", work, display_snapshot, needs_mouse=False)
    reconnect_button = ttk.Button(footer, text="Reconnect / read settings", command=reconnect)
    reconnect_button.pack(anchor="w")
    buttons.append(reconnect_button)

    def close():
        state["closing"] = True
        def release():
            if state["mouse"] is not None:
                state["mouse"].close()
        executor.submit(release)
        executor.shutdown(wait=False)
        root.destroy()
    root.protocol("WM_DELETE_WINDOW", close)
    root.after(50, poll_results)
    refresh()
    root.mainloop()
    return 0


PINNED_PYTHON = (3, 14)   # hidapi does not install on Python 3.15


def main():
    parser = build_parser()
    args = parser.parse_args()
    if sys.version_info[:2] != PINNED_PYTHON:
        print("Error: this controller is pinned to Python 3.14 because hidapi doesn't install "
              f"on Python 3.15. This is Python {platform.python_version()}. "
              "Run it with: py -3.14 razer_cobra.py", file=sys.stderr)
        return 1
    try:
        return run_gui(args) if args.cmd in (None, "gui") else run_cli(args)
    except (DeviceError, ValueError, OSError) as exc:
        print("Error:", exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

