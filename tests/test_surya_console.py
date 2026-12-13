import contextlib
import io
from pathlib import Path
import runpy
from types import SimpleNamespace
import unittest

console = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'tools' / 'surya-console.py'))


class BenchConsoleTest(unittest.TestCase):
    def test_reject_ambiguous_or_unrelated_interfaces(self):
        pick = console['bench_port']
        wrong = SimpleNamespace(vid=0x1209, pid=2, serial_number=None, device='unrelated')
        bench = SimpleNamespace(vid=0x1209, pid=2, serial_number='SURYA01', device='bench')
        self.assertIsNone(pick([wrong]))
        self.assertEqual(pick([wrong, bench]), 'bench')
        with self.assertRaises(ValueError):
            pick([bench, bench])

    def test_incomplete_capture_is_an_error(self):
        report = console['report']
        cpu = b'SURYA OSM: online=8 mode=2 bench=1\r\n'
        end = b'SURYA BENCH: RAM test complete\n'
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(report(end))
            self.assertTrue(report(cpu))
            self.assertIsNone(report(cpu + end))
