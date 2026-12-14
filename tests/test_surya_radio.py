from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import surya_radio as radio


class RadioTests(unittest.TestCase):
    def test_controller_event(self):
        blob = bytes.fromhex('04 ff 0e 00 02 0a 00 00 00 01 00 01 02 14 02 01 40')
        self.assertEqual(radio.version(blob)['rom'], 0x201)
        self.assertEqual(radio.version(blob + bytes.fromhex('04 0e 04 01 00 00 00'))['patch'], 1)
        for bad in (blob[:-1], blob + b'\0', blob[:11] + b'\0' + blob[12:], b'\0' + blob[1:]):
            with self.assertRaises(ValueError):
                radio.version(bad)

    def test_patch_layout_and_compatibility(self):
        header = bytearray(284)
        struct.pack_into('<III', header, 0, (280 << 8) | 1, 24, 0)
        struct.pack_into('<HHH', header, 16, 10, 0x201, 2)
        nvm = b'\x04\x18' + bytes(26)
        controller = dict(product=10, rom=0x201)
        self.assertEqual(radio.validate_bt(controller, header, nvm), 2)
        with self.assertRaises(ValueError):
            radio.validate_bt(controller, header, nvm[:-1])
        with self.assertRaises(ValueError):
            radio.validate_bt(dict(product=10, rom=0x200), header, nvm)

    def test_dsp_file_and_address_bounds(self):
        image = bytearray(88)
        image[:7] = b'\x7fELF\x01\x01\x01'
        struct.pack_into('<H', image, 18, 164)
        struct.pack_into('<I', image, 28, 52)
        struct.pack_into('<HH', image, 42, 32, 1)
        struct.pack_into('<6I', image, 52, 1, 84, 0, 0, 4, 8)
        self.assertEqual(radio.validate_wlan(image), 1)
        with self.assertRaises(ValueError):
            radio.validate_wlan(image[:-1])
        struct.pack_into('<I', image, 64, 0xfffffffc)
        with self.assertRaises(ValueError):
            radio.validate_wlan(image)

    @unittest.skipUnless(shutil.which('cc'), 'host C compiler required')
    def test_smem_bounds(self):
        patches = [p for p in sorted((ROOT / 'xnu/patches').glob('*.patch'))
                   if b'+++ b/bsd/dev/surya_radio.h' in p.read_bytes()]
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(['git', 'apply', '--include=bsd/dev/surya_radio.h', *patches],
                           cwd=tmp, check=True)
            header = (Path(tmp) / 'bsd/dev/surya_radio.h').read_text(encoding='utf-8')
            src = Path(tmp) / 'smem.c'
            exe = Path(tmp) / 'smem.exe'
            src.write_text(header + r'''
#include <assert.h>
static uint32_t mem[SR_SMEM_SIZE / 4];
int main(void) {
    struct sr_link r;
    assert(sr_inspect(mem, &r) == 1);
    uint32_t *toc = mem + SR_TOC/4;
    toc[0] = 0x434f5424; toc[1] = 1; toc[2] = 1;
    toc[8] = 0x1000; toc[9] = 256; toc[11] = 0x10000;
    uint32_t *h = mem + 0x1000/4;
    h[0] = 0x54525024; h[1] = toc[11]; h[2] = 256; h[3] = 64; h[4] = 256;
    h[8] = (478u << 16) | 0xa5a5; h[9] = 16;
    assert(!sr_inspect(mem, &r) && r.descriptor == 16 && !r.tx);
    h[9] = 32; h[3] = 240;
    h[12] = 56; h[13] = 8; h[14] = 0; h[15] = 48;
    h[20] = (479u << 16) | 0xa5a5; h[21] = 64;
    h[40] = (480u << 16) | 0xa5a5; h[41] = 64;
    assert(!sr_inspect(mem, &r) && r.ring_valid && r.tx_used == 16 && r.rx_used == 48);
    h[15] = 64;
    assert(!sr_inspect(mem, &r) && !r.ring_valid && !r.tx_used && !r.rx_used);
    h[15] = 1;
    assert(!sr_inspect(mem, &r) && !r.ring_valid);
    h[40] = h[20];
    assert(sr_inspect(mem, &r) == 10 && !r.descriptor);
    h[9] = 0xfffffffc;
    assert(sr_inspect(mem, &r) == 8 && !r.descriptor);
    h[3] = 260;
    assert(sr_inspect(mem, &r) == 6);
    toc[8] = 0xfffffffc;
    assert(sr_inspect(mem, &r) == 3);
    return 0;
}
''')
            subprocess.run(['cc', '-std=c11', '-Wall', '-Wextra', '-Werror', str(src), '-o', str(exe)], check=True)
            subprocess.run([str(exe)], check=True)
