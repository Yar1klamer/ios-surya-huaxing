from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'xnu' / 'wcn3990'


class Wcn3990Tests(unittest.TestCase):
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
                commands.append([exe, *fixture])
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
