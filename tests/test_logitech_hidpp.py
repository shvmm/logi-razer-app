"""Tests for logitech_hidpp.py and the Logitech paths of cobra_web.py.

They use simulated mice (values captured from a real G304 and G502 HERO), so
they never touch a real mouse.   py -3.14 -m unittest test_logitech_hidpp
"""
import json
import unittest

import sys
from pathlib import Path as _Path

# The app's modules are at the top of the repository.
sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))

import logitech_hidpp as lg


def mouse():
    return lg.LogitechMouse(lg.DemoDevice("g304"), backup_dir=None)


class ProfileFormat(unittest.TestCase):
    def test_demo_profile_decodes_like_the_real_one(self):
        p = lg.decode_profile(lg._demo_data("g304")["sectors"][1])
        self.assertTrue(p["crc_ok"])
        self.assertEqual(p["stages"], [200, 1000])
        self.assertEqual((p["polling_hz"], p["default_stage"]), (1000, 2))
        self.assertEqual([b["text"] for b in p["buttons"][:6]],
                         ["Left click", "Right click", "Middle click", "Back", "Forward", "DPI cycle"])
        self.assertEqual(p["leds"][0]["effect"], "off")

    def test_factory_profile(self):
        self.assertEqual(lg.decode_profile(lg._demo_data("g304")["sectors"][0x0101])["stages"], [400, 800, 1600, 3200])

    def test_led_entries_decode(self):
        self.assertEqual(lg.decode_led(bytes.fromhex("01ff0040000000000000 00".replace(" ", "")))["colours"], ["#ff0040"])
        d = lg.decode_led(bytes.fromhex("0a00aaff0bb8003200 0000".replace(" ", "")))
        self.assertEqual((d["effect"], d["period_ms"], d["intensity"]), ("breathing", 3000, 50))
        self.assertEqual(lg.decode_led(bytes.fromhex("0000000000001f40000000"))["effect"], "off")


class Mouse(unittest.TestCase):
    def setUp(self):
        self.m = mouse()

    def test_set_button_g304(self):
        names = [b["name"] for b in self.m.snapshot()["buttons"]]
        self.assertEqual(names[5], "DPI button")
        buttons = self.m.set_button(5, {"type": "key", "modifiers": 1, "usage": 0x06})
        self.assertEqual(buttons[5]["normal"]["text"], "Key Ctrl+C")
        self.assertEqual(buttons[5]["factory"]["text"], "DPI cycle")
        # Special functions copy the filler of the mouse's factory profile:
        # 00 00 on a real G304.
        buttons = self.m.set_button(3, {"type": "special", "code": 3})
        self.assertEqual(buttons[3]["normal"]["raw"], "90 03 00 00")
        self.assertIn([12, "Show battery level"], self.m.snapshot()["binding_tables"]["specials"])
        self.m.set_button(5, {"type": "default"})
        self.assertEqual(self.m.get_buttons()[5]["normal"]["raw"], "90 05 00 00")

    def test_snapshot(self):
        s = self.m.snapshot()
        self.assertEqual(s["errors"], {})
        self.assertEqual(s["dpi"], [1000, 1000])
        self.assertEqual(s["dpi_stages"]["stages"], [{"x": 200, "y": 200}, {"x": 1000, "y": 1000}])
        self.assertEqual(s["polling_options"], [125, 250, 500, 1000])
        self.assertEqual(s["dpi_range"]["min"], 200)
        self.assertEqual(s["dpi_range"]["max"], 12000)
        self.assertEqual(s["battery"]["percent"], 90)

    def test_live_dpi_leaves_profile_alone(self):
        before = self.m.read_profile()[1]
        self.assertEqual(self.m.set_dpi(1600, persist=False), (1600, 1600))
        self.assertEqual(self.m.get_dpi(), [1600, 1600])
        self.assertEqual(self.m.read_profile()[1], before)

    def test_saved_dpi_replaces_active_stage(self):
        self.m.set_dpi(1500, persist=True)
        self.assertEqual(self.m.get_stage_details()["stages"][1]["x"], 1500)
        self.assertEqual(self.m.get_dpi(), [1500, 1500])

    def test_dpi_validation(self):
        for bad in (100, 12050, 1025):
            with self.assertRaises(ValueError):
                self.m.set_dpi(bad, persist=False)
        with self.assertRaises(ValueError):
            self.m.set_dpi(800, 1600, persist=False)

    def test_saved_stages(self):
        self.m.set_stages([400, 800, 1600], active=3, persist=True)
        d = self.m.get_stage_details()
        self.assertEqual([s["x"] for s in d["stages"]], [400, 800, 1600])
        self.assertEqual((d["active"], d["default"]), (3, 3))
        self.assertEqual(self.m.get_dpi(), [1600, 1600])
        self.assertTrue(lg.decode_profile(self.m.read_profile()[1])["crc_ok"])

    def test_unsaved_stages(self):
        self.m.set_stages([200, 1000], active=1, persist=False)       # same values: switch only
        self.assertEqual(self.m.get_dpi(), [200, 200])
        with self.assertRaises(ValueError):
            self.m.set_stages([300, 1000], active=1, persist=False)

    def test_polling(self):
        self.m.set_poll(500)
        self.assertEqual(self.m.get_poll(), 500)
        with self.assertRaises(ValueError):
            self.m.set_poll(250, persist=False)
        with self.assertRaises(ValueError):
            self.m.set_poll(2000)

    def test_lighting_is_read_only(self):
        before = self.m.read_profile()[1]
        with self.assertRaises(ValueError):
            self.m.apply_lighting("static", [(255, 0, 0)])
        with self.assertRaises(ValueError):
            self.m.set_brightness(50)
        self.assertEqual(self.m.read_profile()[1], before)
        self.assertEqual(self.m.get_effect()["effect"], "off")
        self.assertNotIn("lighting", self.m.snapshot())

    def test_restore_profile(self):
        original = self.m.read_profile()[1]
        self.m.set_stages([400, 800], active=1)
        self.m.restore_profile(original)
        self.assertEqual(self.m.read_profile()[1], original)
        with self.assertRaises(ValueError):
            self.m.restore_profile(original[:-1] + b"\x00")

    def test_details_sections(self):
        d = self.m.details()
        self.assertEqual(d["errors"], {})
        titles = [s["title"] for s in d["sections"]]
        for title in ("Mouse", "Battery", "Firmware", "Saved onboard profile", "Factory profile 1 (read-only)",
                      "Receiver", "HID++ features"):
            self.assertIn(title, titles)
        features = next(s for s in d["sections"] if s["title"] == "HID++ features")["rows"]
        self.assertEqual(len(features), 27)


class G502(unittest.TestCase):
    def setUp(self):
        self.m = lg.LogitechMouse(lg.DemoDevice("g502"), backup_dir=None)

    def test_snapshot(self):
        s = self.m.snapshot()
        self.assertEqual(s["errors"], {})
        self.assertEqual(s["transport"], "usb")
        self.assertEqual(s["dpi"], [2000, 2000])
        self.assertEqual(s["dpi_range"]["min"], 100)
        self.assertEqual(s["dpi_range"]["max"], 25600)
        self.assertEqual((s["dpi_stages"]["active"], s["dpi_stages"]["default"], s["dpi_stages"]["shift"]), (3, 2, 1))
        self.assertNotIn("battery", s)
        self.assertEqual([z["name"] for z in s["lighting_zones"]], ["DPI lights", "Logo"])
        self.assertEqual(s["lighting"]["colours"], ["#0078d4"])

    def test_buttons_decode(self):
        p = lg.decode_profile(self.m.read_profile()[1])
        self.assertEqual([b["text"] for b in p["buttons"][5:9]],
                         ["DPI shift (sniper)", "Key Ctrl+V", "Key Ctrl+C", "DPI cycle"])
        self.assertEqual(p["name"], "PROFILE_NAME_DEFAULT")
        self.assertEqual(lg.describe_key(0x03, 0x17), "Ctrl+Shift+T")

    def test_sniper_stage(self):
        self.m.set_stages([400, 800, 1600], active=2, shift=1)
        d = self.m.get_stage_details()
        self.assertEqual((d["active"], d["default"], d["shift"]), (2, 2, 1))
        with self.assertRaises(ValueError):
            self.m.set_stages([400, 800], active=1, shift=3)

    def test_live_lighting_leaves_profile_alone(self):
        before = self.m.read_profile()[1]
        self.m.apply_lighting("static", [(255, 0, 0)], zone=0, persist=False)
        self.assertEqual(self.m.live_effect(0)["colours"], ["#ff0000"])
        self.assertEqual(self.m.live_effect(1)["colours"], ["#0078d4"])
        self.assertEqual(self.m.read_profile()[1], before)

    def test_saved_lighting_both_zones(self):
        self.m.apply_lighting("breathing", [(0, 170, 255)], zone="all", period_ms=3000, persist=True)
        self.m.set_brightness(40, zone="all")
        p = lg.decode_profile(self.m.read_profile()[1])
        for led in p["leds"]:
            self.assertEqual((led["effect"], led["colours"], led["period_ms"], led["intensity"]),
                             ("breathing", ["#00aaff"], 3000, 40))
        self.assertEqual(self.m.live_effect(1)["intensity"], 40)
        self.assertTrue(p["crc_ok"])

    def test_saving_one_zone_leaves_the_other(self):
        # On a real G502 HERO the profile's first lighting entry drives the logo
        # (zone 1) and the second the DPI lights (zone 0), and a profile write
        # loads both into the zones.
        self.m.apply_lighting("static", [(255, 0, 0)], zone=0, persist=False)
        self.m.apply_lighting("off", [], zone=1, persist=True)
        p = lg.decode_profile(self.m.read_profile()[1])
        self.assertEqual(p["leds"][0]["effect"], "off")
        self.assertEqual(p["leds"][1]["effect"], "spectrum")
        self.assertEqual(self.m.live_effect(0)["colours"], ["#ff0000"])
        self.assertEqual(self.m.live_effect(1)["effect"], "off")
        saved = {z["name"]: z["saved"]["effect"] for z in self.m.lighting_zones()}
        self.assertEqual(saved, {"DPI lights": "spectrum", "Logo": "off"})

    def test_other_saves_keep_live_lighting(self):
        self.m.apply_lighting("static", [(0, 255, 0)], zone="all", persist=False)
        self.m.set_dpi(1600, persist=True)
        for z in (0, 1):
            self.assertEqual(self.m.live_effect(z)["colours"], ["#00ff00"])

    def test_button_bindings_encode_and_decode(self):
        cases = [({"type": "key", "modifiers": 1, "usage": 0x06}, "80020106", "Key Ctrl+C"),
                 ({"type": "key", "modifiers": 0x12, "usage": 0}, "80021200", "Key Shift+Right Ctrl"),
                 ({"type": "mouse", "mask": 8}, "80010008", "Back"),
                 ({"type": "media", "usage": 0xE9}, "800300e9", "Volume up"),
                 ({"type": "special", "code": 3}, "90030000", "DPI up"),
                 ({"type": "disabled"}, "ffffffff", "Not assigned")]
        for spec, raw, text in cases:
            b = lg.encode_binding(spec)
            self.assertEqual(b.hex(), raw)
            self.assertEqual(lg.decode_binding(b)["text"], text)
            self.assertEqual(lg.binding_spec(b), spec)
        for bad in ({"type": "key", "modifiers": 0, "usage": 0}, {"type": "mouse", "mask": 3},
                    {"type": "media", "usage": 1}, {"type": "special", "code": 99}, {"type": "macro"},
                    {"type": "key", "modifiers": 1, "usage": True}):
            with self.assertRaises(ValueError):
                lg.encode_binding(bad)

    def test_set_button(self):
        names = [b["name"] for b in self.m.get_buttons()]
        self.assertEqual(len(names), 11)
        self.assertEqual(names[7], "G8 (next to the left button)")
        before = self.m.read_profile()[1]
        buttons = self.m.set_button(3, {"type": "key", "modifiers": 1, "usage": 0x06})
        self.assertEqual(buttons[3]["normal"]["text"], "Key Ctrl+C")
        self.assertEqual(buttons[3]["factory"]["text"], "Back")
        after = self.m.read_profile()[1]
        # Only that button's 4 bytes and the checksum changed.
        diff = [i for i in range(len(after)) if after[i] != before[i]]
        self.assertTrue(set(diff) <= {32 + 12, 33 + 12, 34 + 12, 35 + 12, len(after) - 2, len(after) - 1})
        self.assertTrue(lg.decode_profile(after)["crc_ok"])
        # Special functions get ff ff after the code, as in a real G502's factory profile.
        self.assertEqual(self.m.set_button(9, {"type": "special", "code": 4})[9]["normal"]["raw"], "90 04 ff ff")
        # G-Shift layer, then back to factory on both.
        buttons = self.m.set_button(3, {"type": "media", "usage": 0xCD}, layer="gshift")
        self.assertEqual(buttons[3]["gshift"]["text"], "Play/pause")
        self.m.set_button(3, {"type": "default"})
        self.assertEqual(self.m.get_buttons()[3]["normal"]["text"], "Back")
        with self.assertRaises(ValueError):
            self.m.set_button(3, {"type": "disabled"}, persist=False)
        with self.assertRaises(ValueError):
            self.m.set_button(11, {"type": "disabled"})

    def test_set_button_keeps_a_left_click(self):
        with self.assertRaises(ValueError):
            self.m.set_button(0, {"type": "mouse", "mask": 2})
        self.m.set_button(3, {"type": "mouse", "mask": 1})
        self.assertEqual(self.m.set_button(0, {"type": "mouse", "mask": 2})[0]["normal"]["text"], "Right click")
        self.m.set_button(3, {"type": "disabled"}, allow_no_left_click=True)
        self.assertFalse(any(b["normal"]["text"] == "Left click" for b in self.m.get_buttons()))

    def test_lighting_validation(self):
        with self.assertRaises(ValueError):
            self.m.apply_lighting("reactive", [(1, 2, 3)])
        with self.assertRaises(ValueError):
            self.m.apply_lighting("spectrum", [], period_ms=500)
        self.m.apply_lighting("static", [(9, 9, 9)], zone=1, persist=False)
        with self.assertRaises(ValueError):
            self.m.set_brightness(50, zone=1, persist=False)

    def test_details(self):
        d = self.m.details()
        self.assertEqual(d["errors"], {})
        titles = [s["title"] for s in d["sections"]]
        for title in ("Mouse", "Active onboard profile", "Other saved profiles", "Lighting", "USB and HID"):
            self.assertIn(title, titles)
        self.assertNotIn("Battery", titles)
        self.assertNotIn("Receiver", titles)


class Diagnostics(unittest.TestCase):
    def test_serials_hidden_unless_asked(self):
        hidden = json.dumps(lg.collect_diagnostics(False, lg.DemoDevice("g304")))
        for secret in ("76FE01FE", "76 fe 01 fe", "1AE08FC7", "1a e0 8f c7", "d6 f9 91 c2"):
            self.assertNotIn(secret, hidden)
        shown = lg.collect_diagnostics(True, lg.DemoDevice("g304"))
        self.assertTrue(shown["connected"])
        self.assertTrue(all(q["ok"] for q in shown["queries"].values()))
        self.assertEqual(shown["queries"]["serial"]["decoded"], "76FE01FE")


class WebHelper(unittest.TestCase):
    def test_controller_routes_g304(self):
        import cobra_web as web
        c = web.Controller({}, demo=True, device="cobra")
        c.select_device("g304")
        self.assertEqual(c.run(lambda m: m.snapshot())["device_key"], "g304")
        c.run(web.action_for("/api/stages", {"stages": [400, 1600], "active": 2, "persist": True}))
        self.assertEqual(c.run(web.action_for("/api/poll", {"hz": 250}))["readback"], 250)
        with self.assertRaises(ValueError):
            c.run(web.action_for("/api/lighting", {"effect": "spectrum", "colors": []}))
        with self.assertRaises(ValueError):
            c.run(web.action_for("/api/brightness", {"percent": 30}))
        self.assertIn("sections", c.details())
        self.assertTrue(c.diagnostics()["connected"])
        listing = c.list_devices()
        self.assertEqual([d["key"] for d in listing["devices"]], ["cobra", "da-v2-mini", "g304", "g502"])
        c.select_device("g502")
        led = c.run(web.action_for("/api/lighting", {"effect": "spectrum", "colors": [], "zone": 0,
                                                       "period_ms": 5000, "persist": False}))
        self.assertEqual((led["effect"], led["period_ms"]), ("spectrum", 5000))
        self.assertEqual([z["live"]["effect"] for z in led["zones"]], ["spectrum", "static"])
        # Brightness on both zones reads back from the one it applies to, even
        # when the logo is static.
        bright = c.run(web.action_for("/api/brightness", {"percent": 30, "zone": "all", "persist": False}))
        self.assertEqual(bright["readback"], 30)
        self.assertEqual([z["live"].get("intensity") for z in bright["zones"]], [30, None])
        state = c.run(lambda m: m.snapshot())
        self.assertEqual(len(state["buttons"]), 11)
        self.assertIn([6, "C"], state["binding_tables"]["keys"])
        out = c.run(web.action_for("/api/button", {"index": 4, "binding": {"type": "key", "modifiers": 1,
                                                                             "usage": 6}}))
        self.assertEqual(out["buttons"][4]["normal"]["text"], "Key Ctrl+C")
        with self.assertRaises(ValueError):
            c.run(web.action_for("/api/button", {"index": 4, "binding": {"type": "disabled"}, "persist": False}))
        stages = c.run(web.action_for("/api/stages", {"stages": [800, 1600], "active": 1, "shift": 2}))
        self.assertEqual(stages["shift"], 2)
        self.assertEqual(c.diagnostics()["device"]["key"], "g502")
        c.select_device("cobra")
        self.assertEqual(c.run(lambda m: m.snapshot())["device_key"], "cobra")
        with self.assertRaises(ValueError):
            c.select_device("g903")


if __name__ == "__main__":
    unittest.main()
