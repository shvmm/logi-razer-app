"""Offline protocol regression checks. No hidapi import or USB access is needed."""
import argparse
from functools import reduce
import itertools
import json
import operator
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import sys
from pathlib import Path as _Path

# The app's modules are at the top of the repository.
sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))

import razer_cobra as rc


def reply(request, args=None, status=2, size=None):
    data = bytearray(request)
    data[0] = status
    if args is not None:
        data[8:88] = bytes(80)
        data[8:8 + len(args)] = bytes(args)
        data[5] = len(args) if size is None else size
    data[88] = reduce(operator.xor, data[2:88], 0)
    return bytes(data)


def stages_fixture(active=2):
    data = bytearray(38)
    data[:3] = bytes([1, active, 2])
    data[3:10] = bytes.fromhex("01 01 90 01 f4 12 34")   # 400 x 500
    data[10:17] = bytes.fromhex("02 06 40 04 b0 00 00")  # 1600 x 1200
    return data


class MemoryTransport:
    def __init__(self):
        self.requests = []
        self.closed = False
        self.trace = rc.TraceRecorder()
        self.selected = {"path": b"test", "serial_number": "SERIAL-PRIVATE"}
        self.interfaces = [self.selected]
        self.unsupported = set()

    def exchange(self, request):
        self.requests.append(request)
        key = tuple(request[6:8])
        if key in self.unsupported:
            return reply(request, status=5)
        values = {(0, 0x81): b"\1\2", (0, 0x87): b"\1\2\1\0\0\0\0\0",
                  (0, 0x82): b"SERIAL-PRIVATE".ljust(22, b"\0"),
                  (0, 0x85): b"\1", (4, 0x85): bytes.fromhex("00 06 40 04 b0 00 00"),
                  (4, 0x86): stages_fixture(), (15, 0x84): b"\1\4\x80",
                  (15, 0x82): b"\0\4\3" + bytes(9)}
        return reply(request, values.get(key))

    def close(self):
        self.closed = True


class FakeDevice:
    def __init__(self, frames=None, open_error=False):
        self.frames = iter(frames or [])
        self.open_error, self.closed = open_error, False
        self.writes, self.reads = [], 0

    def open_path(self, path):
        if self.open_error:
            raise OSError("Collection is not accessible")

    def send_feature_report(self, wire):
        self.writes.append(wire)
        return len(wire)

    def get_feature_report(self, report_id, length):
        self.reads += 1
        request = self.writes[-1][1:]
        item = next(self.frames, 2)
        if callable(item):
            return item(request)
        return b"\0" + reply(request, b"\1\2", status=item)

    def close(self):
        self.closed = True


class FakeHid:
    def __init__(self, devices):
        self.devices = iter(devices)

    def enumerate(self, vid, pid):
        return [{"path": b"a", "interface_number": 0},
                {"path": b"b", "interface_number": 1}]

    def device(self):
        return next(self.devices)


class PacketTests(unittest.TestCase):
    def setUp(self):
        self.transport = MemoryTransport()
        self.mouse = rc.Cobra(self.transport)

    def test_dpi_packet_and_crc(self):
        self.assertEqual(self.mouse.set_dpi(1600, 1200), (1600, 1200))
        r = self.transport.requests[-1]
        self.assertEqual(r[:15], bytes.fromhex("00 ff 00 00 00 07 04 05 01 06 40 04 b0 00 00"))
        self.assertEqual(len(r), 90)
        self.assertEqual(r[88], reduce(operator.xor, r[2:88], 0))

    def test_breathing_known_wire_vectors(self):
        self.mouse.light_breathing((0, 255, 0))
        r = self.transport.requests[-1]
        self.assertEqual((r[1], r[5]), (0x3F, 9))
        self.assertEqual(r[8:17], bytes.fromhex("01 04 02 01 00 01 00 ff 00"))
        self.mouse.light_breathing((0, 255, 0), (255, 0, 0))
        r = self.transport.requests[-1]
        self.assertEqual(r[5], 12)
        self.assertEqual(r[8:20], bytes.fromhex("01 04 02 02 00 02 00 ff 00 ff 00 00"))
        self.mouse.light_breathing()
        self.assertEqual(self.transport.requests[-1][8:14], bytes.fromhex("01 04 02 00 00 00"))

    def test_static_spectrum_reactive_and_wave(self):
        self.mouse.light_static((0xFF, 0x88, 0))
        r = self.transport.requests[-1]
        self.assertEqual(r[1], 0x1F)
        self.assertEqual(r[8:17], bytes.fromhex("01 04 01 00 00 01 ff 88 00"))
        self.mouse.light_spectrum()
        self.assertEqual(self.transport.requests[-1][1], 0x1F)
        self.mouse.light_reactive((255, 255, 0), 3)
        self.assertEqual(self.transport.requests[-1][8:17], bytes.fromhex("01 04 05 00 03 01 ff ff 00"))
        self.mouse.light_wave(1)
        self.assertEqual(self.transport.requests[-1][8:14], bytes.fromhex("01 04 04 01 28 00"))

    def test_brightness_defaults_to_logo_and_correct_transaction(self):
        self.mouse.set_brightness(50)
        r = self.transport.requests[-1]
        self.assertEqual((r[1], r[6], r[7]), (0x1F, 15, 4))
        self.assertEqual(r[8:11], b"\1\4\x80")
        self.assertEqual(len(self.transport.requests), 1)

    def test_stage_wire_numbering_and_xy_are_preserved(self):
        self.mouse.set_stages([400, "1600x1200"], active=2)
        r = self.transport.requests[-1]
        self.assertEqual(r[5], 38)
        self.assertEqual(r[8:11], b"\1\2\2")
        self.assertEqual(r[11:18], bytes.fromhex("00 01 90 01 90 00 00"))
        self.assertEqual(r[18:25], bytes.fromhex("01 06 40 04 b0 00 00"))
        self.assertEqual(r[25:46], bytes(21))
        details = self.mouse.get_stage_details()
        self.assertEqual(details["active"], 2)
        self.assertEqual(details["stages"][0], {"record_id": 1, "x": 400, "y": 500, "reserved_hex": "1234"})
        self.assertEqual(self.mouse.get_stages(), ([(400, 500), (1600, 1200)], 2))

    def test_temporary_settings_use_live_storage(self):
        self.mouse.set_dpi(800, persist=False)
        self.assertEqual(self.transport.requests[-1][8], 0)
        self.mouse.set_stages([400, 800], persist=False)
        self.assertEqual(self.transport.requests[-1][8], 0)
        self.mouse.light_static((1, 2, 3), persist=False)
        self.assertEqual(self.transport.requests[-1][8], 0)

    def test_stage_count_and_truncation_are_rejected(self):
        request = rc.build_report(4, 0x86, size=38)
        data = stages_fixture()
        data[2] = 6
        with self.assertRaises(rc.ProtocolError):
            rc.decode_stages(reply(request, data))
        with self.assertRaises(rc.ProtocolError):
            rc.decode_stages(reply(request, stages_fixture()[:10]))

    def test_active_zero_can_be_reported_for_custom_dpi(self):
        request = rc.build_report(4, 0x86, size=38)
        self.assertEqual(rc.decode_stages(reply(request, stages_fixture(0)))["active"], 0)

    def test_validation_happens_before_usb_writes(self):
        for action in [lambda: self.mouse.set_brightness(101),
                       lambda: self.mouse.set_dpi(8501),
                       lambda: self.mouse.set_dpi(100),
                       lambda: self.mouse.set_dpi(199),
                       lambda: self.mouse.set_dpi(800, 199),
                       lambda: self.mouse.set_stages([800, 100]),
                       lambda: self.mouse.set_stages([800, "199x800"]),
                       lambda: self.mouse.set_stages([800, "800x150"]),
                       lambda: self.mouse.set_stages([800], active=0),
                       lambda: self.mouse.light_wave(3),
                       lambda: self.mouse.light_static((256, 0, 0)),
                       lambda: self.mouse.light_off(classic=True),
                       lambda: rc.apply_lighting(self.mouse, "static", []),
                       lambda: rc.build_report(0, 1, b"123", size=2)]:
            with self.assertRaises(ValueError):
                action()
        self.assertFalse(self.transport.requests)

    def test_dpi_quantisation_is_deterministic(self):
        self.assertEqual(self.mouse.set_dpi(200), (200, 200))
        self.assertEqual(self.mouse.set_dpi(225), (250, 250))

    def test_transaction_override(self):
        mouse = rc.Cobra(self.transport, transaction_id=0)
        mouse.light_static((1, 2, 3))
        self.assertEqual(self.transport.requests[-1][1], 0)

    def test_snapshot_isolates_unsupported_feature(self):
        self.transport.unsupported.add((15, 0x84))
        value = self.mouse.snapshot()
        self.assertEqual(value["dpi"], (1600, 1200))
        self.assertEqual(value["polling_hz"], 1000)
        self.assertIn("brightness_percent", value["errors"])


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.sleep = patch.object(rc.time, "sleep", return_value=None)
        self.clock = patch.object(rc.time, "monotonic", side_effect=itertools.count(0, 0.02))
        self.sleep.start()
        self.clock.start()
        self.addCleanup(self.sleep.stop)
        self.addCleanup(self.clock.stop)

    def transport(self, dev):
        t = rc.HidTransport(connect=False, hid_module=FakeHid([]), timeout_ms=50)
        t.dev = dev
        return t

    def test_busy_is_polled_without_replaying_the_write(self):
        dev = FakeDevice([1, 2])
        t = self.transport(dev)
        r = t.exchange(rc.build_report(0, 0x81, size=2))
        self.assertEqual(r[0], 2)
        self.assertEqual((len(dev.writes), dev.reads), (1, 2))

    def test_busy_timeout_is_not_reported_as_success(self):
        dev = FakeDevice([1] * 20)
        t = self.transport(dev)
        with self.assertRaises(rc.BusyError):
            t.exchange(rc.build_report(0, 0x81, size=2))
        self.assertEqual(len(dev.writes), 1)

    def test_stale_and_corrupt_frames_are_ignored(self):
        def stale(request):
            r = bytearray(reply(request))
            r[1] = 0
            return r
        def corrupt(request):
            r = bytearray(reply(request))
            r[88] ^= 1
            return r
        dev = FakeDevice([stale, corrupt, 2])
        t = self.transport(dev)
        # Give enough polling time for both bad frames, then a valid reply.
        t.timeout = 0.2
        self.assertEqual(t.exchange(rc.build_report(0, 0x81, size=2))[0], 2)
        self.assertEqual(len(dev.writes), 1)
        self.assertEqual(dev.reads, 3)

    def test_both_hidapi_response_lengths_are_supported(self):
        request = rc.build_report(0, 0x81, size=2)
        response = reply(request, b"\1\2")
        self.assertEqual(rc.validate_response(request, response), response)
        self.assertEqual(rc.validate_response(request, b"\0" + response), response)
        with self.assertRaises(rc.ProtocolError):
            rc.validate_response(request, b"\1" + response)
        with self.assertRaises(rc.ProtocolError):
            rc.validate_response(request, response[:8])

    def test_failed_interface_is_closed_and_next_collection_is_tried(self):
        bad, good = FakeDevice(open_error=True), FakeDevice()
        t = rc.HidTransport(hid_module=FakeHid([bad, good]), timeout_ms=50)
        self.assertTrue(bad.closed)
        self.assertIs(t.dev, good)
        t.close()
        self.assertTrue(good.closed)

    def test_handshake_fallback_contains_only_firmware_getters(self):
        dev = FakeDevice([5, 2])
        t = rc.HidTransport(hid_module=FakeHid([dev]), timeout_ms=50)
        self.assertEqual([r[8] for r in dev.writes], [0x81, 0x87])
        t.close()

    def test_writes_are_never_automatically_replayed(self):
        t = MemoryTransport()
        def busy(request):
            t.requests.append(request)
            return reply(request, status=1)
        t.exchange = busy
        with self.assertRaises(rc.BusyError):
            rc.Cobra(t).set_poll(1000)
        self.assertEqual(len(t.requests), 1)


class DiagnosticsTests(unittest.TestCase):
    def test_queries_are_allowlisted_getters_and_failures_are_retained(self):
        t = MemoryTransport()
        t.unsupported.add((11, 0x80))
        result = rc.collect_diagnostics(transport=t)
        self.assertTrue(result["connected"])
        self.assertTrue(result["configuration_read_only"])
        self.assertFalse(result["queries"]["sensor_capabilities"]["ok"])
        self.assertTrue(result["queries"]["firmware"]["ok"])
        self.assertTrue(all(r[7] >= 0x80 for r in t.requests))
        self.assertNotIn((0, 0x82), [tuple(r[6:8]) for r in t.requests])
        self.assertNotIn("SERIAL-PRIVATE", json.dumps(result))
        self.assertTrue(t.closed)

    def test_serial_can_be_explicitly_included(self):
        result = rc.collect_diagnostics(transport=MemoryTransport(), include_serial=True)
        self.assertIn("serial", result["queries"])
        self.assertIn("SERIAL-PRIVATE", json.dumps(result))

    def test_atomic_diagnostic_save(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "report.json"
            rc.save_json(path, {"ok": True})
            self.assertEqual(json.loads(path.read_text()), {"ok": True})
            with patch.object(rc.os, "replace", side_effect=OSError("test failure")):
                with self.assertRaises(OSError):
                    rc.save_json(path, {"ok": False})
            self.assertEqual(json.loads(path.read_text()), {"ok": True})
            self.assertEqual([p.name for p in Path(folder).iterdir()], ["report.json"])

    def test_cli_parses_diagnostics_and_axis_pairs(self):
        p = rc.build_parser()
        args = p.parse_args(["diagnostics", "--output", "result.json"])
        self.assertEqual(args.output, Path("result.json"))
        args = p.parse_args(["stages", "400", "1600x1200", "--active", "2"])
        self.assertEqual(rc.parse_stage(args.values[1]), (1600, 1200))
        with self.assertRaises(argparse.ArgumentTypeError):
            rc.parse_rgb("zz0000")


class HardwareCaptureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.capture = json.loads(Path(__file__).with_name("cobra_capture_fixture.json").read_text())

    def replay_transport(self):
        frames = {bytes.fromhex(t["request_hex"]): bytes.fromhex(t["response_wire_hex"])
                  for t in self.capture["transactions"]}
        class ReplayTransport:
            def __init__(self):
                self.requests = []

            def exchange(self, request):
                self.requests.append(request)
                return frames[request]

            def close(self):
                pass
        return ReplayTransport()

    def test_full_version_from_actual_cobra_reply(self):
        self.assertEqual(rc.Cobra(self.replay_transport()).firmware(), "v1.00.04")

    def test_actual_lighting_reply_decodes_spectrum_and_retains_raw_data(self):
        m = rc.Cobra(self.replay_transport())
        data = m.get_effect()
        self.assertEqual(data["effect"], "spectrum")
        self.assertEqual(data["zone_id"], 4)
        self.assertEqual(data["reply_prefix"], 0)
        self.assertEqual(data["raw_args_hex"], "00 04 03 00 00 00 00 00 00 00 00 00")
        self.assertEqual(m.get_brightness(), 100)

    def test_snapshot_matches_actual_cobra_settings(self):
        t = self.replay_transport()
        value = rc.Cobra(t).snapshot(include_serial=False)
        self.assertEqual(value["errors"], {})
        self.assertEqual(value["firmware"], "v1.00.04")
        self.assertEqual(value["dpi"], (1000, 1000))
        self.assertEqual(value["polling_hz"], 1000)
        self.assertEqual([s["x"] for s in value["dpi_stages"]["stages"]], [100, 1000])
        self.assertEqual(value["dpi_stages"]["active"], 2)
        self.assertEqual(value["lighting"]["effect"], "spectrum")
        self.assertTrue(all(r[7] >= 128 for r in t.requests))

    def test_real_transport_replays_every_recorded_windows_transaction(self):
        fixture = self.capture["transactions"]
        class CaptureDevice:
            def __init__(self):
                self.index = 0
                self.closed = False

            def open_path(self, path):
                pass

            def send_feature_report(self, wire):
                expected = b"\0" + bytes.fromhex(fixture[self.index]["request_hex"])
                if wire != expected:
                    raise AssertionError(f"Wire request differs at captured transaction {self.index}")
                return len(wire)

            def get_feature_report(self, report_id, length):
                value = bytes.fromhex(fixture[self.index]["response_wire_hex"])
                self.index += 1
                return value

            def close(self):
                self.closed = True
        dev = CaptureDevice()
        with patch.object(rc.time, "sleep", return_value=None):
            t = rc.HidTransport(connect=False, hid_module=FakeHid([dev]))
            data = rc.collect_diagnostics(transport=t)
        self.assertTrue(data["connected"])
        self.assertEqual(dev.index, 15)
        self.assertTrue(dev.closed)
        self.assertTrue(all(q["ok"] for q in data["queries"].values()))
        self.assertEqual(data["queries"]["firmware_extended"]["decoded"]["version"], "v1.00.04")
        self.assertEqual(data["queries"]["sensor_calibration_state"]["decoded"]["flag"], 0)

    def test_older_firmware_getter_fallback(self):
        t = MemoryTransport()
        t.unsupported.add((0, 0x87))
        self.assertEqual(rc.Cobra(t).firmware(), "v1.02")
        self.assertEqual([r[7] for r in t.requests], [0x87, 0x81])

    def test_wrong_lighting_zone_is_rejected(self):
        with self.assertRaises(rc.ProtocolError):
            rc.Cobra(MemoryTransport()).get_effect(led="scroll")

    def test_colour_layout_decoding_matches_reference_fields(self):
        request = rc.build_report(15, 0x82, b"\1\4", size=12, transaction_id=31)
        response = reply(request, bytes.fromhex("00 04 02 02 00 02 00 ff 00 ff 00 00"))
        data = rc.decode_effect(response)
        self.assertEqual(data["effect"], "breathing")
        self.assertEqual(data["colours"], ["#00ff00", "#ff0000"])


if __name__ == "__main__":
    unittest.main()
