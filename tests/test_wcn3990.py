from hashlib import sha256
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'xnu' / 'wcn3990'


class Wcn3990Tests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('cc'), 'host C compiler required')
    def test_snoc_reference_packet(self):
        # Transaction 12, reconstructed separately from Linux ath10k/snoc.c
        # and htc.h via the qmi_wlfw_v01.c tables (see SURYA-RADIO.md).
        with tempfile.TemporaryDirectory() as tmp:
            src, exe = Path(tmp) / 'config.c', Path(tmp) / 'config.exe'
            src.write_text(r'''
#include "transport.h"
#include <stdio.h>
int main(void) {
    struct sr_wifi s = {.step = SR_WLAN_CONFIG};
    uint8_t out[SR_WLAN_CONFIG_PACKET];
    size_t n = sr_wifi_request(&s, 12, out, sizeof(out));
    for (size_t i = 0; i < n; ++i) printf("%02x", (unsigned)out[i]);
    return n == sizeof(out) ? 0 : 1;
}
''', encoding='ascii')
            subprocess.run(['cc', '-std=c11', '-Wall', '-Wextra', '-Werror', '-I', SRC,
                            SRC / 'transport.c', src, '-o', exe], check=True)
            packet = bytes.fromhex(subprocess.check_output([exe], text=True, timeout=5))
            self.assertEqual(len(packet), 559)
            self.assertEqual(sha256(packet).hexdigest(),
                             '30e166249aeb305761972b6695d82ea63312bfe73fec0f57a857e883f33a3df4')

    @unittest.skipUnless(shutil.which('cc'), 'host C compiler required')
    def test_wire_protocol(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / 'wcn3990.exe'
            subprocess.run(['cc', '-std=c11', '-Wall', '-Wextra', '-Werror', '-I', SRC,
                            SRC / 'transport.c', ROOT / 'tests/wcn3990_protocol.c',
                            '-o', exe], check=True)
            blobs = ROOT / 'research/live/radio'
            fixture = [blobs / 'response.hex', blobs / 'image/crbtfw21.tlv',
                       blobs / 'image/crnv21.bin', blobs / 'bdwlan.bin', blobs / 'bdf_j20g.bin']
            commands = [[exe]]
            if all(p.is_file() for p in fixture):
                commands.append([exe, *fixture, *(sha256(p.read_bytes()).hexdigest() for p in fixture[-2:])])
            for command in commands:
                result = subprocess.run(command, check=True, timeout=20, capture_output=True)
                self.assertIn(b'protocol checks passed', result.stdout)

    @unittest.skipUnless(shutil.which('clang'), 'Clang required for the Darwin object')
    def test_arm64_object(self):
        with tempfile.TemporaryDirectory() as tmp:
            obj = Path(tmp) / 'transport.o'
            subprocess.run(['clang', '--target=arm64-apple-darwin', '-std=c11', '-ffreestanding',
                            '-Wall', '-Wextra', '-Werror', '-c', SRC / 'transport.c',
                            '-o', obj], check=True)
            self.assertEqual(obj.read_bytes()[:8], bytes.fromhex('cf fa ed fe 0c 00 00 01'))
