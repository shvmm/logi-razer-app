#!/usr/bin/env python3
"""Browser front end for four mice, chosen from a dropdown on the page:
Razer Cobra wired (USB 1532:00A3) and Razer DeathAdder V2 Mini (USB 1532:008C)
through razer_cobra.py, and Logitech G304 LIGHTSPEED (through its receiver,
USB 046D:C539 or 046D:C53F) and Logitech G502 HERO (USB 046D:C08B) through
logitech_hidpp.py.

Runs a small web server on this computer only (127.0.0.1) and opens the control
page in your browser. All USB work is done by those two modules in this folder,
so the protocol code, validation and DPI limits are exactly the same as their
command lines.

Pinned to Python 3.14: hidapi does not install on Python 3.15.

Windows 11:
    py -3.14 -m pip install --upgrade hidapi
    py -3.14 cobra_web.py                 # opens http://127.0.0.1:8765
    py -3.14 cobra_web.py --demo          # try the page without the mouse

Why not a pure in-browser (WebHID) page? Since Chrome 153 on Windows, Chrome
blocks the HID feature reports Razer mice use for settings, so the browser
cannot reach the mouse directly. This local helper does the USB part instead.

Safety: the server listens on 127.0.0.1 only, accepts requests only for its own
host name, and every API call must carry a random token that is embedded in the
page when it is served. Other websites cannot read that token, so they cannot
change your mouse settings through this server.
"""

import argparse
import json
import secrets
import sys
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

try:
    import razer_cobra as rc
    import logitech_hidpp as lg
except ImportError as exc:  # pragma: no cover - explained to the user at start-up
    sys.exit(f"razer_cobra.py and logitech_hidpp.py must be in the same folder as cobra_web.py ({exc})")

VERSION = "1.4"
REPO_URL = "https://github.com/shvmm/logi-razer-app"

# Every mouse the page offers. The Razer mice share razer_cobra.py; the G304
# speaks Logitech's HID++ through its receiver.
MICE = {key: {"name": spec["name"], "usb_id": rc.usb_id(key), "family": "razer"}
        for key, spec in rc.DEVICES.items()}
for _key, _spec in lg.MODELS.items():
    MICE[_key] = {"name": _spec["name"], "usb_id": f"{lg.VID:04X}:{max(_spec['usb_pids']):04X}",
                  "family": "hidpp"}
DEVICE_ERRORS = (rc.DeviceError, lg.DeviceError)


def check_device(key):
    if key not in MICE:
        raise ValueError(f"Unknown mouse: {key!r}")
    return key
PINNED_PYTHON = (3, 14)   # hidapi does not install on Python 3.15
PAGE = HERE / "cobra_web.html"
TOKEN_PLACEHOLDER = "__COBRA_TOKEN__"
MAX_BODY = 64 * 1024


# --------------------------------------------------------------------------
# Demo transport: a simulated Cobra so the page can be tried without hardware
# --------------------------------------------------------------------------
class DemoTransport:
    """Answers the same 90-byte reports as the real mouse, from memory."""

    def __init__(self, device=rc.DEFAULT_DEVICE):
        self.trace = rc.TraceRecorder()
        self.device = device
        spec = rc.device_spec(device)
        # Simulated descriptor data; the real values come from your mouse.
        base = {"vendor_id": rc.VID, "product_id": spec["pid"], "release_number": 0x0200,
                "manufacturer_string": "Razer", "product_string": f"{spec['name']} (simulated)",
                "serial_number": ""}
        self.interfaces = [
            dict(base, path=b"demo-if0", interface_number=0, usage_page=0x0001, usage=0x0002),
            dict(base, path=b"demo-if1", interface_number=1, usage_page=0x0001, usage=0x0006),
            dict(base, path=b"demo-if1c", interface_number=1, usage_page=0x000C, usage=0x0001),
        ]
        self.selected = self.interfaces[0]
        self.probe_errors = []
        self.poll_code = 1
        self.dpi = {0: [1000, 1000], 1: [1000, 1000]}
        self.stages = {0: (2, [(200, 200), (1000, 1000)]), 1: (2, [(200, 200), (1000, 1000)])}
        self.effect = {0: bytes([0, 4, 3]) + bytes(9), 1: bytes([0, 4, 3]) + bytes(9)}
        self.brightness = {0: 255, 1: 255}

    def exchange(self, request):
        cls, cmd, size = request[6], request[7], request[5]
        args = request[8:8 + size]
        out, status = None, 2
        if (cls, cmd) == (0x00, 0x81):
            out = b"\x01\x00"
        elif (cls, cmd) == (0x00, 0x87):
            out = bytes([1, 0, 4, 0, 0, 0, 0, 0])
        elif (cls, cmd) == (0x00, 0x82):
            out = b"DEMO00000000000".ljust(22, b"\0")
        # Device mode and the next four replies repeat the bytes captured from a
        # real Cobra 1.00.04 on 2026-10-22.
        elif (cls, cmd) == (0x00, 0x84):
            out = b"\0\0"
        elif (cls, cmd) == (0x0F, 0x80):
            out = bytes.fromhex("04 19 03 01 01")
        elif (cls, cmd) == (0x0B, 0x80):
            out = bytes.fromhex("01 04")
        elif (cls, cmd) == (0x0B, 0x83):
            out = bytes.fromhex("00 04 00")
        elif (cls, cmd) == (0x0B, 0x85):
            out = bytes(10)
        elif (cls, cmd) == (0x00, 0x85):
            out = bytes([self.poll_code])
        elif (cls, cmd) == (0x00, 0x05):
            self.poll_code, out = args[0], args
        elif (cls, cmd) == (0x04, 0x85):
            x, y = self.dpi[args[0]]
            out = bytes([args[0], x >> 8, x & 255, y >> 8, y & 255, 0, 0])
        elif (cls, cmd) == (0x04, 0x05):
            pair = [int.from_bytes(args[1:3], "big"), int.from_bytes(args[3:5], "big")]
            self.dpi[0] = list(pair)
            if args[0]:
                self.dpi[1] = list(pair)
            out = args
        elif (cls, cmd) == (0x04, 0x86):
            active, pairs = self.stages[args[0]]
            data = bytearray(38)
            data[:3] = bytes([args[0], active, len(pairs)])
            for i, (x, y) in enumerate(pairs):
                off = 3 + 7 * i
                # The real firmware reports one-based record IDs here.
                data[off:off + 7] = bytes([i + 1, x >> 8, x & 255, y >> 8, y & 255, 0, 0])
            out = bytes(data)
        elif (cls, cmd) == (0x04, 0x06):
            active, count = args[1], args[2]
            pairs = [(int.from_bytes(args[4 + 7 * i:6 + 7 * i], "big"),
                      int.from_bytes(args[6 + 7 * i:8 + 7 * i], "big")) for i in range(count)]
            self.stages[0] = (active, pairs)
            if args[0]:
                self.stages[1] = (active, pairs)
            out = args
        elif (cls, cmd) == (0x0F, 0x84):
            out = bytes([args[0], args[1], self.brightness[args[0]]])
        elif (cls, cmd) == (0x0F, 0x04):
            self.brightness[0] = args[2]
            if args[0]:
                self.brightness[1] = args[2]
            out = args
        elif (cls, cmd) == (0x0F, 0x82):
            out = self.effect[args[0]]
        elif (cls, cmd) == (0x0F, 0x02):
            stored = (bytes([0]) + bytes(args[1:])).ljust(12, b"\0")[:12]
            self.effect[0] = stored
            if args[0]:
                self.effect[1] = stored
            out = args
        else:
            status, out = 5, b""
        reply = bytearray(request)
        reply[0] = status
        reply[8:88] = bytes(80)
        reply[8:8 + len(out)] = out
        reply[5] = len(out) if out else size
        reply[88] = rc.crc(reply)
        return bytes(reply)

    def close(self):
        pass


class _SharedTransport:
    """Lets collect_diagnostics query the already-open mouse without
    reconnecting or closing it."""

    def __init__(self, transport):
        self._t = transport
        self.device = getattr(transport, "device", None)
        self.trace = rc.TraceRecorder()
        self.selected = getattr(transport, "selected", None)
        self.interfaces = list(getattr(transport, "interfaces", []))
        self.probe_errors = list(getattr(transport, "probe_errors", []))

    def exchange(self, request):
        return self._t.exchange(request)

    def close(self):
        pass


def _hidapi_version():
    try:
        import hid
    except ImportError:
        return None
    for name in ("__version__", "version_str", "version"):
        value = getattr(hid, name, None)
        try:
            value = value() if callable(value) else value
        except Exception:
            value = None
        if value:
            return str(value)
    return None


# --------------------------------------------------------------------------
# Device access, serialised behind one lock
# --------------------------------------------------------------------------
class Controller:
    def __init__(self, options, demo=False, device=rc.DEFAULT_DEVICE):
        self.options = options
        self.device_key = check_device(device)
        # One simulated mouse per model, so demo settings survive switching.
        if demo:
            self.demos = {key: DemoTransport(key) for key in rc.DEVICES}
            self.demos.update({key: lg.DemoDevice(key) for key in lg.MODELS})
        else:
            self.demos = None
        self.mouse = None
        self.lock = threading.Lock()

    @property
    def demo(self):
        return self.demos[self.device_key] if self.demos else None

    @property
    def family(self):
        return MICE[self.device_key]["family"]

    @property
    def connected(self):
        return self.mouse is not None

    def _open(self):
        if self.mouse is None:
            if self.family == "hidpp":
                self.mouse = lg.LogitechMouse(self.demo, device=self.device_key,
                                              backup_dir=None if self.demo else "default")
            else:
                self.mouse = (rc.Cobra(self.demo) if self.demo
                              else rc.Cobra(device=self.device_key, **self.options))
        return self.mouse

    def select_device(self, key):
        """Switch to another mouse model. The next request opens it."""
        check_device(key)
        with self.lock:
            if key != self.device_key:
                self._drop()
                self.device_key = key

    def list_devices(self):
        """Which supported mice are plugged in. Only reads USB descriptors;
        no configuration queries are sent."""
        present = {}
        if self.demos:
            present = {key: True for key in MICE}
        else:
            try:
                import hid
                for key, spec in rc.DEVICES.items():
                    present[key] = bool(hid.enumerate(rc.VID, spec["pid"]))
                # For the G304 this is its receiver; whether the mouse itself is
                # switched on shows when it is opened.
                for key in lg.MODELS:
                    present[key] = lg.present(key)
            except ImportError:
                pass
        return {"selected": self.device_key,
                "devices": [{"key": key, "name": spec["name"], "usb_id": spec["usb_id"],
                             "family": spec["family"], "present": present.get(key)}
                            for key, spec in MICE.items()]}

    def _drop(self):
        if self.mouse is not None:
            try:
                self.mouse.close()
            except Exception:
                pass
        self.mouse = None

    def run(self, action, *, reconnect=False):
        with self.lock:
            if reconnect:
                self._drop()
            try:
                return action(self._open())
            except Exception as exc:
                # Same rule as the desktop GUI: a plain DeviceError or OS error
                # means the handle is unusable, so the next request reconnects.
                if type(exc) in DEVICE_ERRORS or isinstance(exc, OSError):
                    self._drop()
                raise

    def details(self):
        """Everything readable without changing anything: the fixed diagnostic
        queries (stored and live values, device mode, capability and sensor
        bytes), live lighting, and the USB/HID descriptor data."""
        if self.family == "hidpp":
            def work_hidpp(m):
                report = m.details()
                report["hidapi_version"] = _hidapi_version()
                report["python"] = sys.version
                report["platform"] = __import__("platform").platform()
                return report
            return self.run(work_hidpp)

        def work(m):
            view = _SharedTransport(m.t)
            report = rc.collect_diagnostics(include_serial=True, transport=view)
            report.pop("trace", None)
            live = {}
            for name, getter in (("lighting_live", lambda: m.get_effect(stored=False)),
                                 ("brightness_live", lambda: m.get_brightness(stored=False))):
                try:
                    live[name] = {"ok": True, "decoded": getter()}
                except rc.DeviceError as exc:
                    live[name] = {"ok": False, "error": str(exc)}
            report["live_extra"] = live
            report["hidapi_version"] = _hidapi_version()
            return report
        return self.run(work)

    def diagnostics(self, include_serial=False):
        with self.lock:
            self._drop()
            if self.family == "hidpp":
                return lg.collect_diagnostics(include_serial=include_serial, transport=self.demo,
                                              device=self.device_key)
            if self.demo:
                return rc.collect_diagnostics(include_serial=include_serial, transport=self.demo)
            return rc.collect_diagnostics(include_serial=include_serial,
                                          device=self.device_key, **self.options)

    def close(self):
        with self.lock:
            self._drop()


# --------------------------------------------------------------------------
# Request decoding
# --------------------------------------------------------------------------
def _int(value, name):
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a whole number")
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        value = int(value.strip())
    if not isinstance(value, int):
        raise ValueError(f"{name} must be a whole number")
    return value


def _persist(body):
    value = body.get("persist", True)
    if not isinstance(value, bool):
        raise ValueError("persist must be true or false")
    return value


def _zone(body):
    """Lighting zone for the Logitech mice: "all" or a zone index."""
    value = body.get("zone", "all")
    return "all" if value in (None, "all") else _int(value, "Lighting zone")


def action_for(path, body):
    """Return a function(mouse) for a POST endpoint."""
    if path == "/api/dpi":
        x = _int(body.get("x"), "DPI X")
        y = None if body.get("y") is None else _int(body.get("y"), "DPI Y")
        persist = _persist(body)

        def work(m):
            target = m.set_dpi(x, y, persist=persist)
            return {"requested": list(target), "readback": list(m.get_dpi())}
        return work

    if path == "/api/stages":
        raw = body.get("stages")
        if not isinstance(raw, list):
            raise ValueError("stages must be a list")
        stages = []
        for i, item in enumerate(raw, 1):
            if isinstance(item, list) and len(item) == 2:
                stages.append((_int(item[0], f"Stage {i} X"), _int(item[1], f"Stage {i} Y")))
            else:
                value = _int(item, f"Stage {i}")
                stages.append((value, value))
        active = _int(body.get("active", 1), "Active stage")
        shift = None if body.get("shift") is None else _int(body.get("shift"), "DPI-shift stage")
        persist = _persist(body)

        def work(m):
            if getattr(m, "family", "razer") == "hidpp":
                m.set_stages(stages, active, persist=persist, shift=shift)
            else:
                m.set_stages(stages, active, persist=persist)
            return m.get_stage_details(stored=persist)
        return work

    if path == "/api/poll":
        hz = _int(body.get("hz"), "Polling rate")
        persist = _persist(body)

        def work(m):
            # The Razer mice have no live/stored choice for polling; the G304
            # stores it in its onboard profile only.
            if getattr(m, "family", "razer") == "hidpp":
                m.set_poll(hz, persist=persist)
            else:
                m.set_poll(hz)
            return {"readback": m.get_poll()}
        return work

    if path == "/api/lighting":
        effect = body.get("effect")
        if not isinstance(effect, str):
            raise ValueError("effect must be a name")
        colours = body.get("colors", [])
        if not isinstance(colours, list) or not all(isinstance(c, str) for c in colours):
            raise ValueError("colors must be a list of hex colours")
        rgb = [rc.parse_rgb(c) for c in colours]
        speed = _int(body.get("speed", 2), "Reactive speed")
        period = None if body.get("period_ms") is None else _int(body.get("period_ms"), "Period")
        zone = _zone(body)
        persist = _persist(body)

        def work(m):
            if getattr(m, "family", "razer") == "hidpp":
                # The G502 has two zones; the G304 refuses (its LED is a status light).
                m.apply_lighting(effect, rgb, zone=zone, period_ms=period, persist=persist)
                out = m.get_effect(stored=False, zone=None if zone == "all" else zone)
                # Every zone's live and saved lighting, so the page shows what
                # the mouse now reports for both.
                out["zones"] = m.lighting_zones()
                return out
            rc.apply_lighting(m, effect, rgb, speed=speed, persist=persist)
            return m.get_effect(stored=persist)
        return work

    if path == "/api/brightness":
        # "level" is in the mouse's own steps (Razer 0-255, Logitech 1-100);
        # "percent" is kept for older pages and scripts.
        level = None if body.get("level") is None else _int(body.get("level"), "Brightness level")
        percent = None if level is not None else _int(body.get("percent"), "Brightness")
        zone = _zone(body)
        persist = _persist(body)

        def work(m):
            if getattr(m, "family", "razer") == "hidpp":
                m.set_brightness(level if level is not None else percent, zone=zone, persist=persist)
                zones = m.lighting_zones()
                # Read back from a zone the brightness applies to; with "all",
                # the logo may be static or off while the DPI lights breathe.
                hit = [z["live"] for z in zones if (zone == "all" or z["index"] == zone)
                       and z["live"]["effect"] in ("breathing", "spectrum")]
                value = hit[0]["intensity"] if hit else None
                return {"readback": value, "level": value, "zones": zones}
            if level is not None:
                m.set_brightness(level=level, persist=persist)
            else:
                m.set_brightness(percent, persist=persist)
            return {"readback": m.get_brightness(stored=persist),
                    "level": m.get_brightness(stored=persist, raw=True)}
        return work

    if path == "/api/button":
        index = _int(body.get("index"), "Button")
        layer = body.get("layer", "normal")
        binding = body.get("binding")
        if not isinstance(binding, dict):
            raise ValueError("binding must be an object")
        persist = _persist(body)
        allow = body.get("allow_no_left_click") is True

        def work(m):
            if not hasattr(m, "set_button"):
                raise ValueError("This page doesn't change this mouse's buttons.")
            return {"buttons": m.set_button(index, binding, layer=layer, persist=persist,
                                            allow_no_left_click=allow)}
        return work

    if path in ("/api/state", "/api/reconnect"):
        return lambda m: m.snapshot()

    return None


# --------------------------------------------------------------------------
# HTTP handler
# --------------------------------------------------------------------------
def make_handler(controller, token, port, verbose=False):
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class Handler(BaseHTTPRequestHandler):
        server_version = f"CobraWeb/{VERSION}"

        def log_message(self, fmt, *args):
            if verbose:
                super().log_message(fmt, *args)

        # ---- helpers ----
        def _send(self, status, body, content_type="application/json; charset=utf-8",
                  extra_headers=None):
            data = body if isinstance(body, bytes) else body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            for key, value in (extra_headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(data)

        def _json(self, status, payload):
            payload.setdefault("demo", controller.demo is not None)
            payload.setdefault("connected", controller.connected)
            payload.setdefault("device", controller.device_key)
            self._send(status, json.dumps(payload))

        def _host_ok(self):
            if self.headers.get("Host", "") not in allowed_hosts:
                self._send(HTTPStatus.FORBIDDEN, "Unknown host", "text/plain; charset=utf-8")
                return False
            return True

        def _token_ok(self):
            if not secrets.compare_digest(self.headers.get("X-Cobra-Token", ""), token):
                self._json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "Missing or wrong page token. Reload the page."})
                return False
            return True

        def _run(self, work, reconnect=False):
            try:
                data = controller.run(work, reconnect=reconnect)
            except (ValueError, TypeError, KeyError) as exc:
                self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            except DEVICE_ERRORS as exc:
                self._json(HTTPStatus.BAD_GATEWAY, {"ok": False, "error": str(exc)})
            except Exception as exc:  # argparse.ArgumentTypeError from colour parsing, etc.
                self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            else:
                self._json(HTTPStatus.OK, {"ok": True, "data": data})

        # ---- routes ----
        def do_GET(self):
            if not self._host_ok():
                return
            url = urlparse(self.path)
            if url.path in ("/", "/index.html"):
                try:
                    html = (PAGE.read_text(encoding="utf-8").replace(TOKEN_PLACEHOLDER, token)
                            .replace("__COBRA_VERSION__", VERSION).replace("__COBRA_REPO__", REPO_URL))
                except OSError:
                    self._send(HTTPStatus.INTERNAL_SERVER_ERROR,
                               "cobra_web.html must be in the same folder as cobra_web.py",
                               "text/plain; charset=utf-8")
                    return
                self._send(HTTPStatus.OK, html, "text/html; charset=utf-8", {
                    "Content-Security-Policy": "default-src 'none'; script-src 'unsafe-inline'; "
                    "style-src 'unsafe-inline'; img-src data:; connect-src 'self'; "
                    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"})
                return
            if url.path == "/favicon.ico":
                self._send(HTTPStatus.NO_CONTENT, b"", "image/x-icon")
                return
            if not url.path.startswith("/api/"):
                self._send(HTTPStatus.NOT_FOUND, "Not found", "text/plain; charset=utf-8")
                return
            if not self._token_ok():
                return
            if url.path == "/api/state":
                self._run(action_for("/api/state", {}))
            elif url.path == "/api/devices":
                try:
                    data = controller.list_devices()
                except Exception as exc:
                    self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
                else:
                    self._json(HTTPStatus.OK, {"ok": True, "data": data})
            elif url.path == "/api/details":
                try:
                    data = controller.details()
                except DEVICE_ERRORS as exc:
                    self._json(HTTPStatus.BAD_GATEWAY, {"ok": False, "error": str(exc)})
                except Exception as exc:
                    self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
                else:
                    self._json(HTTPStatus.OK, {"ok": True, "data": data})
            elif url.path == "/api/diagnostics":
                include_serial = parse_qs(url.query).get("include_serial", ["0"])[0] == "1"
                try:
                    report = controller.diagnostics(include_serial)
                except Exception as exc:
                    self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
                    return
                self._json(HTTPStatus.OK, {"ok": True, "data": report})
            else:
                self._json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Unknown API path"})

        def do_POST(self):
            if not self._host_ok() or not self._token_ok():
                return
            path = urlparse(self.path).path
            if not self.headers.get("Content-Type", "").startswith("application/json"):
                self._json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"ok": False, "error": "Send JSON"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1
            if not 0 <= length <= MAX_BODY:
                self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"ok": False, "error": "Request too large"})
                return
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("Send a JSON object")
                if path == "/api/device":
                    # Switch mouse model, then read the new mouse's settings.
                    controller.select_device(body.get("device"))
                    self._run(lambda m: m.snapshot())
                    return
                work = action_for(path, body)
            except (ValueError, TypeError) as exc:
                self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                return
            except Exception as exc:
                self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                return
            if work is None:
                self._json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Unknown API path"})
                return
            self._run(work, reconnect=path == "/api/reconnect")

    return Handler


def build_parser():
    p = argparse.ArgumentParser(description="Razer Cobra wired / DeathAdder V2 Mini / Logitech G304 "
                                "controller in your browser")
    p.add_argument("--version", action="version",
                   version=f"cobra_web {VERSION} / razer_cobra {rc.VERSION} / logitech_hidpp {lg.VERSION}")
    p.add_argument("--port", type=int, default=8765, help="Port on 127.0.0.1 (default 8765)")
    p.add_argument("--no-browser", action="store_true", help="Do not open the browser automatically")
    p.add_argument("--demo", action="store_true", help="Use a simulated mouse; no USB access")
    p.add_argument("--device", choices=list(MICE), default=rc.DEFAULT_DEVICE,
                   help="Mouse to select at start-up; the page can switch (default: cobra)")
    p.add_argument("--verbose", action="store_true", help="Log each HTTP request")
    p.add_argument("--delay-ms", type=int, default=20, help="Delay before reading a response (default 20)")
    p.add_argument("--timeout-ms", type=int, default=500, help="Response polling budget (default 500)")
    p.add_argument("--path", help="Razer mice only: use one exact HID path shown by razer_cobra.py devices")
    return p


def main():
    args = build_parser().parse_args()
    running = ".".join(map(str, sys.version_info[:3]))
    if sys.version_info[:2] != PINNED_PYTHON:
        message = (f"Cobra Control is pinned to Python 3.14 because hidapi doesn't install on "
                   f"Python 3.15. This is Python {running}. Start it with: py -3.14 cobra_web.py")
        if not args.demo:
            sys.exit(message)
        print("Note: " + message + " (continuing because --demo needs no USB access)")
    if not 1024 <= args.port <= 65535:
        sys.exit("Choose a port from 1024 to 65535")
    if not PAGE.exists():
        sys.exit("cobra_web.html must be in the same folder as cobra_web.py")
    options = dict(delay_ms=args.delay_ms, timeout_ms=args.timeout_ms,
                   path=args.path, transaction_id=None)
    controller = Controller(options, demo=args.demo, device=args.device)
    token = secrets.token_urlsafe(24)
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port),
                                     make_handler(controller, token, args.port, args.verbose))
    except OSError as exc:
        sys.exit(f"Could not start on port {args.port} ({exc}). "
                 f"Another copy may be running; try --port {args.port + 1}")
    server.daemon_threads = True
    url = f"http://127.0.0.1:{args.port}/"
    print(f"Cobra Control {VERSION}{' (demo mode)' if args.demo else ''} running at {url}")
    print("Keep this window open while you use the page. Press Ctrl+C to stop.")
    if not args.no_browser:
        threading.Timer(0.6, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping.")
    finally:
        server.server_close()
        controller.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
