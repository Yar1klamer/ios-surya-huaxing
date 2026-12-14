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

    def checked(self, extra, profile, cpus=8):
        raw = (b'SURYA OSM: online=8 mode=2 bench=1\r\n'
               b'SURYA BENCH: RAM test complete\n' + extra)
        with contextlib.redirect_stdout(io.StringIO()):
            return console['report'](raw, profile, cpus)

    def test_cpu_votes_are_not_implied_by_online_count(self):
        raw = b'SWEET CPU: 8/8 CPUs initialized, SGI1 verified\n'
        for cluster, target in ((b'A55', 1248000), (b'A76', 1555200)):
            raw += b'SURYA OSM %s: votes=1 target=%d kHz row=3\n' % (cluster, target)
            raw += b'SURYA OSM %s[0]: requested row 2 -> 3 (%d kHz)\n' % (cluster, target)
            raw += b'SURYA OSM %s: counter delta in ~1 ms = 1000000\n' % cluster
        self.assertIsNone(self.checked(raw, 'cpu'))
        self.assertTrue(self.checked(raw, 'cpu', 6))
        for bad in [raw.replace(b'row=3', b'row=-1'), raw.replace(b'-> 3', b'-> 2'),
                    raw.replace(b'1000000', b'0'), raw.replace(b'A76', b'A55'),
                    raw.replace(b'1555200', b'1248000'), raw.replace(b'-> 3', b'-> 40'),
                    raw.replace(b'row 2', b'row 4'), raw.replace(b'(1248000', b'(300000')]:
            self.assertTrue(self.checked(bad, 'cpu'))

    def test_probe_accepts_a_missing_lut_but_not_changed_mode(self):
        log = (b'SURYA OSM: online=1 mode=1 bench=1\nSURYA OSM A55: disabled\n'
               b'SURYA BENCH: RAM test complete\n')
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertIsNone(console['report'](log, 'probe', 1))
            self.assertTrue(console['report'](log, 'cpu', 1))
            self.assertTrue(console['report'](log.replace(b'mode=1', b'mode=2'), 'probe', 1))

    def test_gpu_needs_completed_worker_and_valid_readback(self):
        raw = (b'SURYA CORE: scratch readback=0x6180cafe expected=0x6180cafe\n'
               b'SURYA CORE: completion=3 stop=0 faults=0/0x0/0/0\r\n'
               b'SURYA BENCH: GPU diagnostic returned\n')
        self.assertIsNone(self.checked(raw, 'gpu'))
        for bad in (b'', raw[:-5], raw.replace(b'0/0x0', b'0/0x1'),
                    raw.replace(b'0x6180cafe', b'0'), raw + b'panic(cpu 0'):
            self.assertTrue(self.checked(bad, 'gpu'))

    def test_radio_requires_both_observations(self):
        raw = (b'SURYA RADIO BT: GENI SE3 protocol=2 fw=0x8 uart=1 status=0\n'
               b'SURYA RADIO WLAN: SMEM code=0 GLINK descriptor=32 tx=4096 rx=4096 SMP2P=0/0\n')
        self.assertIsNone(self.checked(raw, 'radio'))
        for bad in (raw.replace(b'uart=1', b'uart=0'), raw.replace(b'tx=4096', b'tx=0')):
            self.assertTrue(self.checked(bad, 'radio'))
        good = raw + b'SURYA RADIO WLAN: indices_valid=1 tx_used=0 rx_used=4088\r\n'
        self.assertIsNone(self.checked(good, 'radio'))
        for bad in (good.replace(b'descriptor=32', b'descriptor=16'),
                    good.replace(b'valid=1', b'valid=0'), good.replace(b'4088', b'4096'),
                    good.replace(b'4088', b'9'), good.replace(b'tx=4096', b'tx=33'),
                    good + b'SURYA OSM: online=8 mode=1 bench=1\n'):
            self.assertTrue(self.checked(bad, 'radio'))

    def test_sqe_fault_and_partial_batch_do_not_pass(self):
        boot = b'SURYA CORE: SQE startup irq=0 hw=0 cb=0 global=0 rptr=0 wptr=0 batch=1\n'
        phases = b''.join(b'SURYA CORE: phase %d rptr=%d target=%d retired=1\n' % (i, end, end)
                          for i, end in enumerate((9, 11, 15, 47)))
        batch = b'SURYA CORE: batch matches=8/8\n'
        good = (boot + phases + b'SURYA CORE: scratch readback=0x6180cafe expected=0x6180cafe\n' +
                batch + b'SURYA CORE: completion=3 stop=0 faults=0/0/0/0\nSURYA BENCH: GPU diagnostic returned\n')
        self.assertIsNone(self.checked(good, 'gpu'))
        for bad in (good.replace(boot, b''), good.replace(batch, b''), good + batch,
                    good.replace(b'irq=0', b'irq=0x80'), good.replace(b'8/8', b'7/8'),
                    good.replace(b'rptr=47', b'rptr=15'), good.replace(b'batch=1', b'batch=0')):
            self.assertTrue(self.checked(bad, 'gpu'))
