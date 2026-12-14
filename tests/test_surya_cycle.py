import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import surya_cycle as cycle
import surya_log
from test_surya_log import Link, port


PSHOLD = b'SURYA LAB: PS_HOLD mapped\n'
PROBE = PSHOLD + (b'SURYA OSM: online=1 mode=1 bench=1\nSURYA LAB: PON and IMEM mapped\n'
         b'SURYA BENCH: RAM test complete, returning to Fastboot in 40 seconds\n')
GUI = (b'SWEET CPU: requested=6 selected=6\nSWEET CPU: 6/6 CPUs initialized, SGI1 verified\n'
       b'SURYA TOUCH: firmware ready, 1080x2400\nSURYA GUI: USB console enabled, disk logging off\n'
       b'SWEET SURF: SpringBoard sel 40\nSURYA FB: copies=1 missed_vsync=2 empty=0\n'
       b'SURYA USB: heartbeat=3 first_present=1\n')
LAB = GUI + PSHOLD + b'SURYA LAB: ready seconds=0\n'
TIMED = GUI + PSHOLD + b'SURYA LAB: ready seconds=180\nSURYA LAB: shutdown requested, syncing iOS\n'


class CycleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.manifest = self.folder / 'lab.json'
        self.manifest.write_text(json.dumps({'device_hash': 'mock', 'images': {
            n: {'sha256': 'demo'} for n in cycle.PROFILES}}))

    def test_device_binding(self):
        data = 'one\tfastboot\n'
        digest = hashlib.sha256(b'one').hexdigest()
        self.assertEqual(cycle.identify(data, digest), 'one')
        self.assertIsNone(cycle.identify('', digest))
        for bad in (data * 2, data + 'two fastboot', 'two fastboot'):
            with self.assertRaises(RuntimeError):
                cycle.identify(bad, digest)

    def test_finite_queue(self):
        self.assertEqual(cycle.plan(['probe1', 'cycle', 'lab']), ('probe1', 'cycle', 'lab'))
        for bad in ([], ['unknown', 'stable'], ['cycle'], ['radio', 'radio', 'stable'],
                    ['stable', 'lab'], ['lab', 'probe1']):
            with self.assertRaises(ValueError):
                cycle.plan(bad)

    def test_lab_round_trip_after_ram_and_timed_gui(self):
        lab = cycle.Lab(self.manifest, self.folder)
        lab.session = 'd'*32
        sent = []
        with patch.object(lab, 'image', side_effect=lambda name: name), \
                patch.object(lab, 'wait_idle', side_effect=[0, 1, 2, 3]), \
                patch.object(lab, 'device', return_value='mock'), \
                patch.object(lab, 'fastboot', side_effect=lambda *a, **k: sent.append(a)), \
                patch.object(lab, 'capture', side_effect=[(PROBE, True), (TIMED, True),
                                                         (LAB, False), (LAB, False)]), \
                patch.object(lab, 'status', side_effect=[
                    dict(session=lab.session, connections=3, lab_seconds=0),
                    dict(session=lab.session, connections=3, phase='waiting', return_sent=True, shutdown=True)]), \
                patch.object(surya_log, 'request_return') as request, patch('time.sleep'):
            self.assertTrue(lab.run(['probe1', 'cycle', 'lab']))
            self.assertTrue(lab.verify_usb())
        self.assertEqual(sent, [('-s', 'mock', 'boot', n) for n in ('probe1', 'cycle', 'lab', 'lab')])
        request.assert_called_once_with(self.folder, (lab.session, 3))
        self.assertEqual(json.loads((self.folder / 'active-lab.json').read_text())['connections'], 4)

    def test_stages(self):
        for name, data in [('stable', GUI), ('lab', LAB), ('cycle', TIMED), ('probe1', PROBE)]:
            self.assertIsNone(cycle.evaluate(name, data))
            self.assertTrue(cycle.evaluate(name, data + b'panic(cpu 0\n'))
        self.assertTrue(cycle.evaluate('lab', GUI))
        self.assertTrue(cycle.evaluate('cycle', LAB))
        self.assertTrue(cycle.evaluate('lab', LAB.replace(b'copies=1', b'copies=0')))
        self.assertTrue(cycle.evaluate('probe1', PROBE.replace(b'PON', b'???')))
        self.assertTrue(cycle.evaluate('probe6', PROBE))
        self.assertTrue(cycle.evaluate('probe1', PROBE.replace(PSHOLD, b'')))
        self.assertTrue(cycle.evaluate('lab', LAB.replace(PSHOLD, b'')))
        self.assertTrue(cycle.evaluate('lab', LAB + b'SWEET CPU: cpu=1 PSCI CPU_ON rc=-3\n'))

    def test_followup_requires_unused_round_trip_and_live_frame(self):
        lab = cycle.Lab(self.manifest, self.folder)
        active = dict(phase='recording', connections=7, lab_seconds=0,
                      heartbeat=4, first_present=True)
        last = dict(profile='lab', phase='passed', connection=7,
                    summary=dict(heartbeat=3, first_present=True))
        done = dict(profile='lab', phase='usb_round_trip_verified')
        def history(*events):
            lab.events.write_text(''.join(json.dumps(e) + '\n' for e in events))

        with patch.object(lab, 'image'), patch.object(lab, 'run', return_value=True) as run, \
                patch.object(lab, 'status', return_value=active) as status, patch('time.sleep'):
            history(last, done)
            with self.assertRaisesRegex(RuntimeError, 'batch'):
                lab.verified_tests()
            lab.gpu_batch = True
            for entries in [[], [last], [last, done, done], [dict(last, profile='stable'), done]]:
                history(*entries)
                with self.assertRaisesRegex(RuntimeError, 'unused'):
                    lab.verified_tests()
            history(last, done)
            for change in (dict(phase='waiting'), dict(connections=8), dict(shutdown=True),
                           dict(heartbeat=3), dict(first_present=False), dict(lab_seconds=180)):
                status.return_value = dict(active, **change)
                with self.assertRaises(RuntimeError):
                    lab.verified_tests()
            run.assert_not_called()
            status.return_value = active
            self.assertTrue(lab.verified_tests())
            with self.assertRaisesRegex(RuntimeError, 'unused'):
                lab.verified_tests()
            run.assert_called_once_with(('gpu', 'radio', 'lab'), from_lab=True)

    def test_batch_capable_image_cannot_pass_on_old_marker(self):
        old = PROBE.replace(b'online=1', b'online=6') + (
            b'SWEET CPU: 6/6 CPUs initialized, SGI1 verified\n'
            b'SURYA CORE: scratch readback=0x6180cafe expected=0x6180cafe\n'
            b'SURYA CORE: completion=3 stop=0 faults=0/0/0/0\n'
            b'SURYA BENCH: GPU diagnostic returned\n')
        self.assertIsNone(cycle.evaluate('gpu', old))
        self.assertTrue(cycle.evaluate('gpu', old, require_batch=True))
        self.assertTrue(cycle.evaluate('gpu', old + b'SURYA CORE: batch matches=8/8\n',
                                       require_batch=True))

    def test_lab_radio_requires_indices_and_smp(self):
        raw = PROBE.replace(b'online=1', b'online=6') + (
            b'SWEET CPU: 6/6 CPUs initialized, SGI1 verified\n'
            b'SURYA RADIO BT: GENI SE3 protocol=2 fw=0xcc uart=1 status=0\n'
            b'SURYA RADIO WLAN: SMEM code=0 GLINK descriptor=32 tx=4096 rx=4096 SMP2P=0/0\n')
        self.assertTrue(cycle.evaluate('radio', raw))
        raw += b'SURYA RADIO WLAN: indices_valid=1 tx_used=0 rx_used=8\n'
        self.assertIsNone(cycle.evaluate('radio', raw))
        self.assertTrue(cycle.evaluate('radio', raw.replace(b'6/6', b'5/6')))

    def test_waits_for_matching_device_twice_with_idle_recorder(self):
        lab = cycle.Lab(self.manifest, self.folder)
        states = [dict(phase=p) for p in ['recording', 'waiting', 'waiting', 'disconnected', 'waiting']]
        with patch.object(lab, 'status', side_effect=states), patch('time.sleep'), \
                patch.object(lab, 'device', side_effect=['mock', None, 'mock', 'mock']) as seen:
            lab.wait_fastboot(2)
            self.assertEqual(seen.call_count, 4)
        with patch.object(lab, 'device') as check, patch.object(lab, 'status', side_effect=RuntimeError('stopped')):
            with self.assertRaisesRegex(RuntimeError, 'stopped'):
                lab.wait_fastboot(1)
            check.assert_not_called()
        with patch('time.monotonic', side_effect=[1, 62]), self.assertRaisesRegex(RuntimeError, 'expired'):
            lab.wait_fastboot(1)
        for minutes in (0, -1, 1441):
            with self.assertRaises(ValueError):
                lab.wait_fastboot(minutes)

    def test_restart_failure_ends_queue_while_console_remains_up(self):
        lab = cycle.Lab(self.manifest, self.folder)
        name = 'surya-20261214-040000-0123456789ab.log'
        st = dict(phase='recording', connections=1, file=name)
        for msg, stage in ((b'reset returned without restarting', 'PSCI'),
                           (b'PS_HOLD returned without restarting', 'PS_HOLD'),
                           (b'final UFS sync failed, reset withheld', 'UFS')):
            raw = PROBE + b'SURYA LAB: ' + msg + b'\n'
            self.assertIn(stage, cycle.evaluate('probe1', raw))
            (self.folder / name).write_bytes(raw)
            with patch.object(lab, 'status', return_value=st), patch('time.sleep'), \
                    patch.object(lab, 'device') as check, self.assertRaisesRegex(RuntimeError, stage):
                lab.capture('probe1', 0)
            check.assert_not_called()
            status = (self.folder / 'lab-result.txt').read_text(encoding='utf-8-sig')
            self.assertIn('Перезагрузка не удалась', status)
            self.assertIn(stage, status)
            self.assertNotIn('SURYA LAB:', status)

    def test_preflight_and_fallback(self):
        attempts = []
        class Fake(cycle.Lab):
            def wait_idle(self):
                return 0

            def image(self, name):
                return name

            def device(self):
                return 'dummy'

            def fastboot(self, *args, **kwargs):
                attempts.append(args)

            def event(self, *args, **kwargs):
                pass

            def capture(self, name, before):
                return (GUI, False) if name == 'stable' else (b'bad', True)

        obj = Fake(self.manifest, self.folder)
        self.assertFalse(obj.run(['probe1', 'cycle', 'lab']))
        self.assertEqual(attempts, [('-s', 'dummy', 'boot', 'probe1'), ('-s', 'dummy', 'boot', 'stable')])
        attempts.clear()
        with patch.object(obj, 'capture', side_effect=RuntimeError('timeout')):
            with self.assertRaises(RuntimeError):
                obj.run(['probe1', 'lab'])
        self.assertEqual(len(attempts), 1)

    def test_recorder_is_one_shot(self):
        signal = []
        session = '8' * 32
        class Console(Link):
            def reset_input_buffer(inner):
                self.assertFalse(inner.dtr)
                signal.append('replay')

            @property
            def baudrate(self):
                return 115200

            @baudrate.setter
            def baudrate(self, value):
                signal.append(value)

        clock = [0]
        def advance(dt):
            clock[0] += dt

        def request(dt):
            advance(dt)
            if clock[0] == 1.3:
                surya_log.request_return(self.folder, (session, 1))

        link = Console([LAB, b'', b''], request)
        surya_log.receive(self.folder, 2, session, lambda: [port()], lambda *a, **k: link,
                          lambda: clock[0], advance, lab_control=True)
        self.assertEqual(signal, ['replay', 19200, 38400, 57600, 115200])
        self.assertTrue(surya_log.read_status(self.folder)['return_sent'])

    def test_return_needs_same_connection(self):
        state = dict(session='9'*32, connections=1, phase='recording', heartbeat=4,
                     lab_control=True, lab_seconds=0)
        for change in (dict(phase='waiting'), dict(lab_control=False), dict(connections=2),
                       dict(lab_seconds=None), dict(heartbeat=None), dict(return_sent=True),
                       dict(shutdown=True)):
            surya_log.snapshot(self.folder, dict(state, **change))
            with self.assertRaises(RuntimeError):
                surya_log.request_return(self.folder, ('9'*32, 1))
        self.assertFalse(list(self.folder.glob('return-*')))

    def test_capture_ignores_previous_log_and_requires_return(self):
        old = 'surya-20261214-040000-0123456789ab.log'
        new = 'surya-20261214-050000-0123456789ab.log'
        (self.folder / old).write_bytes(GUI)
        (self.folder / new).write_bytes(PROBE)
        lab = cycle.Lab(self.manifest, self.folder)
        statuses = [
            dict(phase='waiting', connections=1, file=old),
            dict(phase='recording', connections=2, file=new),
            dict(phase='disconnected', connections=2, file=new)]
        with patch.object(lab, 'status', side_effect=statuses), patch.object(lab, 'event'), \
                patch.object(lab, 'device', side_effect=[None, 'mock']), patch('time.sleep'):
            self.assertEqual(lab.capture('probe1', 1), (PROBE, True))
        with patch.object(lab, 'status', return_value=dict(phase='recording', connections=3)), \
                patch('time.sleep'), self.assertRaises(RuntimeError):
            lab.capture('probe1', 1)

    def test_automatic_return_cannot_switch_connection(self):
        lab = cycle.Lab(self.manifest, self.folder)
        binding = dict(device='mock', session='a'*32, connections=2)
        (self.folder / 'active-lab.json').write_text(json.dumps(binding))
        state = dict(session='a'*32, connections=3, lab_seconds=0)
        with patch.object(lab, 'status', return_value=state), patch.object(surya_log, 'request_return') as signal:
            with self.assertRaises(RuntimeError):
                lab.return_from_lab()
            signal.assert_not_called()

    def test_return_requires_same_recorder_and_observed_shutdown(self):
        lab = cycle.Lab(self.manifest, self.folder)
        binding = dict(device='mock', session='a'*32, connections=2)
        (self.folder / 'active-lab.json').write_text(json.dumps(binding))
        state = dict(session='a'*32, connections=2, lab_seconds=0, phase='recording')
        done = dict(state, phase='waiting', return_sent=True, shutdown=True)
        for variant in (dict(shutdown=False), dict(return_sent=False), dict(connections=3),
                        dict(session='b'*32), dict(phase='control_error'), {}):
            with patch.object(lab, 'status', side_effect=[state, dict(done, **variant)]), \
                    patch.object(surya_log, 'request_return') as signal, patch('time.sleep'), \
                    patch.object(lab, 'device', return_value='mock'), patch.object(lab, 'run') as boot:
                if variant:
                    with self.assertRaises(RuntimeError):
                        lab.verify_usb()
                    boot.assert_not_called()
                else:
                    self.assertTrue(lab.verify_usb())
                    boot.assert_called_once_with(('lab',))
                signal.assert_called_once_with(self.folder, (state['session'], 2))
