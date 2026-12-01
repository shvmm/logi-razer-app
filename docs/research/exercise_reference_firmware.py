"""Exercise selected reference firmware handlers in an isolated ARM emulator.

This does not emulate USB, the optical sensor, timing, EEPROM, or the Cobra.
Only the report dispatcher and RAM-backed command/parser paths are exercised.
"""
from pathlib import Path
import json
import struct
import sys

from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE
from unicorn.arm_const import UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_XPSR

# razer_cobra.py lives at the top of the repository, two folders up.
module_dir = next((p for p in Path(__file__).resolve().parents if (p / 'razer_cobra.py').is_file()),
                  Path(__file__).resolve().parents[2])
sys.path.insert(0, str(module_dir))
import razer_cobra as rc

ROOT = Path(__file__).resolve().parent
FW = (ROOT / 'deathadder-v2-mini-1.02.01.bin').read_bytes()
REPORT, READY, RETURN = 0x1000095A, 0x1000074A, 0xFFFC


def machine():
    u = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
    u.mem_map(0, 0x10000)
    u.mem_write(0, FW)
    u.mem_map(0x10000000, 0x10000)
    u.reg_write(UC_ARM_REG_SP, 0x1000F000)
    u.reg_write(UC_ARM_REG_XPSR, 0x01000000)
    u.mem_write(0x10000796, struct.pack('<HH', 1600, 1200))
    u.mem_write(0x10000C8A, b'\1\2\1' + struct.pack('<HHH', 400, 500, 0) + struct.pack('<HHH', 1600, 1200, 0))
    # Active profile zero, stored profile selector one, logo zone mapping.
    u.mem_write(0x10000A09, b'\0\0\1\0')
    u.mem_write(0x10000A5D, struct.pack('<HH', 1600, 1200) + b'\1\2\1' +
                struct.pack('<HHH', 400, 500, 0) + struct.pack('<HHH', 1600, 1200, 0))
    u.mem_write(0x10000A09 + 0x27, b'\4\0\0\0\1\x80')
    # Stop at the LED output renderer: emulate its return, preserving parsing.
    def stub_renderer(uc, address, size, _):
        if address in (0x3FE4, 0x86BC):
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
    u.hook_add(UC_HOOK_CODE, stub_renderer)
    return u


def invoke(u, request):
    u.mem_write(REPORT, request)
    u.mem_write(READY, b'\1')
    u.reg_write(UC_ARM_REG_SP, 0x1000F000)
    u.reg_write(UC_ARM_REG_LR, RETURN | 1)
    u.emu_start(0x78D5, RETURN, count=100000)
    assert u.reg_read(UC_ARM_REG_PC) == RETURN, hex(u.reg_read(UC_ARM_REG_PC))
    return bytes(u.mem_read(REPORT, 90))


def main():
    results = []
    class FirmwareTransport:
        def __init__(self):
            self.u = machine()
            self.last_request = None
            self.last_response = None

        def exchange(self, request):
            self.last_request = request
            self.last_response = invoke(self.u, request)
            return self.last_response

        def close(self):
            pass

    def test(name, operation, assertion):
        t = FirmwareTransport()
        m = rc.Cobra(t)
        value = operation(m)
        assertion(value, t)
        results.append({'test': name, 'passed': True,
                        'request_hex': t.last_request.hex(' '),
                        'response_hex': t.last_response.hex(' ')})

    def equal(expected):
        def check(value, t):
            assert value == expected, (value, expected)
        return check

    test('full firmware version', lambda m: m.firmware(), equal('v1.02.01'))
    test('live separate X/Y DPI', lambda m: m.get_dpi(), equal((1600, 1200)))
    test('polling getter', lambda m: m.get_poll(), equal(1000))
    def check_stages(value, t):
        assert value['active'] == 2
        assert [(s['x'], s['y']) for s in value['stages']] == [(400, 500), (1600, 1200)]
        assert [s['record_id'] for s in value['stages']] == [1, 2]
    test('live DPI stages and firmware-returned IDs', lambda m: m.get_stage_details(stored=False), check_stages)
    test('extended firmware getter', lambda m: m._send(0, 0x87, size=8, read_only=True),
         lambda r,t: (r[8:12] == b'\1\2\1\0') or (_ for _ in ()).throw(AssertionError(r[8:12])))
    def check_breathing(value, t):
        # RAM lighting structure: effect at +4, colour count at +6, RGB at +7.
        state = bytes(t.u.mem_read(0x10000A09 + 0x27, 18))
        assert state[4] == 2, state.hex()
        assert state[6] == 2, state.hex()
        assert state[7:10] == bytes.fromhex('00 ff 00'), state.hex()
        assert state[11:14] == bytes.fromhex('ff 00 00'), state.hex()
    test('dual breathing colour parser (LED renderer stubbed)',
         lambda m: m.light_breathing((0, 255, 0), (255, 0, 0)), check_breathing)
    # A class not dispatched by the reference must produce unsupported, not success.
    def unsupported(value, t):
        assert value[0] == 5
    test('legacy class 03 is not dispatched',
         lambda m: m.t.exchange(rc.build_report(3, 3, b'\1\4\xff')), unsupported)
    for name, cls, cmd, data, size, minimum, source in rc.DIAGNOSTIC_QUERIES:
        test('diagnostic getter: ' + name,
             lambda m, cls=cls, cmd=cmd, data=data, size=size, minimum=minimum:
                 m._send(cls, cmd, data, size, retries=1, read_only=True, min_args=minimum),
             lambda value, t: None)
    (ROOT / 'firmware-handler-checks.json').write_text(json.dumps({
        'scope': __doc__, 'firmware_sha256': rc.REFERENCE_FIRMWARE_SHA256,
        'results': results}, indent=2))
    print(json.dumps({'passed': len(results), 'tests': [r['test'] for r in results]}, indent=2))


if __name__ == '__main__':
    main()
