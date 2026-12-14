import contextlib
import io
import runpy
import struct
import unittest
from pathlib import Path
from unittest.mock import patch


q = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'tools' / 'qemu-sweet.py'))


class QemuConsoleTests(unittest.TestCase):
    def test_instruction_counting_rejects_unsupported_shifts(self):
        for value in ('-1', '7', 'auto'):
            errors = io.StringIO()
            with patch('sys.argv', ['qemu-sweet.py', '--icount-shift', value, '--check-env']), \
                    contextlib.redirect_stderr(errors), self.assertRaises(SystemExit) as exc:
                q['main']()
            self.assertEqual(exc.exception.code, 2)
            self.assertIn('--icount-shift', errors.getvalue())

    def test_incomplete_frame_does_not_override_panic(self):
        self.assertEqual(q['screen_result']('SWEET init: still alive', 17)['status'], 'incomplete_decode')
        self.assertEqual(q['screen_result']('panic(cpu 1 caller ...', 17)['status'], 'panic')

    def test_ring_position(self):
        unwrap = q['unwrap_console']
        self.assertEqual(unwrap(0, b'data'), b'')
        self.assertEqual(unwrap(3, b'data'), b'dat')
        self.assertEqual(unwrap(4, b'data'), b'data')
        self.assertEqual(unwrap(10, b'ijgh'), b'ghij')

    def test_boot_evidence_needs_individual_targets(self):
        log = ('SWEET CPU: 3/3 CPUs initialized, SGI1 verified\n'
               'SWEET CPU: cpu=1 mpidr=0x1 came alive; SGI1 OK\n'
               'SWEET CPU: cpu=2 mpidr=0x200 came alive; SGI1 OK\n'
               'BSD root: md0, major 1, minor 0\n')
        ev = q['boot_evidence'](log, 3)
        self.assertTrue(ev['sgi_verified'] and ev['md0'])
        self.assertEqual(ev['secondary_cpus'], [1])
        self.assertFalse(ev['pid1'])
        self.assertEqual(ev['heartbeats'], 0)

    def test_only_bss_console_symbols(self):
        blob = bytearray(0x300)
        struct.pack_into('<I7Q', blob, 12, 1, 0x10000, 0, 0, 0, 0, 0xa0000000, 0x500000)
        struct.pack_into('<4Q', blob, 0x2a8, 0x10000, 0x500000, 0, 0x1000)
        read = q['console_ranges']
        symbols = '11000 b _sweet_log_total\n11008 b _sweet_log_ring'
        self.assertEqual(read(blob, symbols, 'out')[1][:2], (0xa0001008, 4 << 20))
        self.assertEqual(read(blob, '', 'out'), [])
        for bad in [symbols.replace('11000', '10000'), symbols.replace('11008', '500000')]:
            with self.assertRaises(ValueError):
                read(blob, bad, 'out')

    def test_smc_uses_phone_mpidrs_and_el2_entry(self):
        code = q['el2_stub'](0x106000000, 0x102000000)
        self.assertEqual(len(code), 112)
        self.assertEqual(struct.unpack_from('<QQ', code, 96), (0x106000000, 0x102000000))
        self.assertEqual(struct.unpack_from('<I', code, 88)[0], 0xd69f03e0)  # eret
        log = '\n'.join(f'SWEET CPU: cpu={i} mpidr=0x{i << 8:x} came alive; SGI1 OK'
                        for i in range(8))
        self.assertEqual(q['boot_evidence'](log, 8, True)['secondary_cpus'], list(range(1, 8)))
        self.assertEqual(q['boot_evidence'](log, 8, False)['secondary_cpus'], [])
