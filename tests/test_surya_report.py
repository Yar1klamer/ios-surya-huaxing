import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from surya_report import read_capture, render, summarize


BOOT = (b'SWEET CPU: requested=6 selected=6 (limit=8)\r\n'
        b'SWEET CPU: 6/6 CPUs initialized, SGI1 verified\r\n'
        b'SURYA GUI: USB console enabled, disk logging off\r\n'
        b'SURYA TOUCH: firmware ready, 1080x2400, polling every 10 ms\r\n')


class ReportTest(unittest.TestCase):
    def test_cpu_on_does_not_count_as_sgi(self):
        data = (b'SWEET CPU: cpu=1 CPU_ON target=0x1234 entry_pa=0x1234 context=1\n'
                b'SWEET CPU: cpu=1 PSCI CPU_ON rc=0\r\n'
                b'SWEET CPU: cpu=2 PSCI CPU_ON rc=-3\n'
                b'SWEET CPU: cpu=3 mpidr=0x1234 NOT alive after 5s\n'
                b'SWEET CPU: cpu=4 NOT registered (IOKit matching timeout)\n')
        self.assertEqual(summarize(data)['cpu_progress']['1'], {'stage': 'accepted', 'rc': 0})
        state = summarize(data + b'SWEET CPU: cpu=1 mpidr=0x1234 came alive; SGI1 OK\r\n')
        self.assertEqual([x['stage'] for x in state['cpu_progress'].values()],
                         ['sgi1', 'rejected', 'timeout', 'unregistered'])
        self.assertNotIn('1234', json.dumps(state) + render(state))
        self.assertIn('отказ PSCI, PSCI rc=-3', render(state))
        self.assertFalse(summarize(data + BOOT)['cpu_progress'])

    def test_numeric_only(self):
        private = b'personal-value'
        log = (BOOT + b'|SpringBoard| 1969-12-31 16:01:00 ' + private + b'\n'
               b'|bluetoothd| No bluetooth on this device.\n'
               b'|bluetoothd| bluetooth: Not a valid MAC address (all 00s).\n'
               b'IOK backboardd: matching <string>IOAcceleratorES</string>\n'
               b'SURYA USB: heartbeat=1 first_present=0\r\n'
               b'SURYA USB: heartbeat=2 first_present=1\n')
        report = summarize(log)
        self.assertNotIn(private.decode(), json.dumps(report) + render(report))
        self.assertEqual(report['cpu_sgi1'], [6, 6])
        self.assertTrue(report['touch_driver_ready'] and report['first_present'])
        self.assertEqual(report['accelerator_queries'], 1)
        self.assertTrue(report['bluetooth_address_missing'] and report['epoch_date_seen'])
        self.assertEqual(report['bluetooth_no_device'], 1)
        self.assertEqual(report['wifid_lines'], 0)
        self.assertIsNone(report['glink'])

    def test_0121_and_replay(self):
        report = summarize(BOOT + b'panic(cpu 1 ...\n|wifid| old\n' + BOOT +
                           b'SURYA FB: copies=8 missed_vsync=3 empty=0\n'
                           b'SURYA RADIO WLAN: indices_valid=1 tx_used=16 rx_used=0\r\n'
                           b'SURYA USB: heartbeat=4 first_present=1\r\n'
                           b'SURYA USB: heartbeat=5 first_present=')
        self.assertFalse(report['panic_marker'])
        self.assertEqual(report['heartbeat'], 4)
        self.assertEqual(report['wifid_lines'], 0)
        self.assertEqual(report['frame_counters']['missed_vsync'], 3)
        self.assertEqual(report['glink']['tx_used'], 16)
        self.assertTrue(summarize(b'panic(cpu 0 caller ...\n')['panic_marker'])
        self.assertIsNone(summarize(b'')['first_present'])

    def test_select_current_file_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for name in (None, '../unrelated', 'private.txt'):
                (folder / 'status.json').write_text(json.dumps({'phase': 'stopped', 'file': name}))
                with self.assertRaises(ValueError):
                    read_capture(folder)
            name = 'surya-20261214-120000-0123456789ab.log'
            (folder / 'status.json').write_text(json.dumps({'phase': 'stopped', 'file': name}))
            (folder / name).write_bytes(BOOT)
            self.assertEqual(read_capture(folder), BOOT)

    def test_lab_observations(self):
        state = summarize(BOOT + b'SURYA LAB: ready seconds=180\n'
            b'SURYA OSM A55[0]: requested row 2 -> 2 (460800 kHz)\n'
            b'SURYA OSM A55: counter delta in ~1 ms = 123456\n'
            b'SURYA RADIO BT: GENI SE3 protocol=2 fw=0xcc uart=1 status=0\n'
            b'SURYA RADIO WLAN: SMEM code=0 GLINK descriptor=32 tx=16384 rx=8192 SMP2P=0/0\n'
            b'SURYA LAB: shutdown requested, syncing iOS\n')
        self.assertEqual(state['cpu_votes_khz'], {'A55': [460800]})
        self.assertEqual(state['counter_delta'], {'A55': 123456})
        self.assertEqual(state['smem']['rx'], 8192)
        self.assertTrue(state['bluetooth_uart'])
        self.assertEqual(state['lab_seconds'], 180)
        self.assertTrue(state['shutdown_requested'])
        self.assertNotIn('460800 MHz', render(state))
        self.assertIn('TX 16384, RX 8192', render(state))
        self.assertIn('GENI SE3', render(state))

    def test_accelerator_completion_separate_from_display(self):
        state = summarize(BOOT + b'SURYA FB: copies=1 missed_vsync=0 empty=0\n')
        self.assertIsNone(state['gpu_result'])
        self.assertFalse(state['gpu_scratch'])
        data = (b'SURYA CORE: scratch readback=0x6180cafe expected=0x6180cafe\n'
                b'SURYA CORE: completion=3 stop=0 faults=0/0x0/0/0\r\n'
                b'SURYA BENCH: GPU diagnostic returned\n')
        state = summarize(data)
        self.assertTrue(state['gpu_returned'] and state['gpu_scratch'])
        self.assertEqual(state['gpu_result'], dict(completion=3, stop=0, faults=False))
        self.assertIn('GPU вернул тестовое значение  да', render(state))
        state = summarize(data.replace(b'0x0/', b'0x12/'))
        self.assertTrue(state['gpu_result']['faults'])
        self.assertNotIn('0x12', render(state))

    def test_sqe_startup_and_short_readback(self):
        state = summarize(b'SURYA CORE: SQE startup irq=0x80 hw=0 cb=0 global=0 rptr=0 wptr=0 batch=1\n'
                          b'SURYA CORE: completion=1 stop=14 faults=0x80/0/0/0\n')
        self.assertEqual(state['gpu_sqe_irq'], 128)
        self.assertEqual(state['gpu_result']['stop'], 14)
        self.assertIsNone(state['gpu_batch_matches'])
        self.assertIn('0x80', render(state))
        self.assertIn('7 из 8', render(summarize(b'SURYA CORE: batch matches=7/8\r\n')))
