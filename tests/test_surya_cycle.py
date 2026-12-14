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


PROBE = (b'SURYA OSM: online=1 mode=1 bench=1\nSURYA LAB: PON and IMEM mapped\n'
         b'SURYA BENCH: RAM test complete, returning to Fastboot in 40 seconds\n')
GUI = (b'SWEET CPU: requested=6 selected=6\nSWEET CPU: 6/6 CPUs initialized, SGI1 verified\n'
       b'SURYA TOUCH: firmware ready, 1080x2400\nSURYA GUI: USB console enabled, disk logging off\n'
       b'SWEET SURF: SpringBoard sel 40\nSURYA FB: copies=1 missed_vsync=2 empty=0\n'
       b'SURYA USB: heartbeat=3 first_present=1\n')
LAB = GUI + b'SURYA LAB: ready seconds=0\n'
TIMED = GUI + b'SURYA LAB: ready seconds=180\nSURYA LAB: shutdown requested, syncing iOS\n'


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

    def test_stages(self):
        for name, data in [('stable', GUI), ('lab', LAB), ('cycle', TIMED), ('probe1', PROBE)]:
            self.assertIsNone(cycle.evaluate(name, data))
            self.assertTrue(cycle.evaluate(name, data + b'panic(cpu 0\n'))
        self.assertTrue(cycle.evaluate('lab', GUI))
        self.assertTrue(cycle.evaluate('cycle', LAB))
        self.assertTrue(cycle.evaluate('lab', LAB.replace(b'copies=1', b'copies=0')))
        self.assertTrue(cycle.evaluate('probe1', PROBE.replace(b'PON', b'???')))
        self.assertTrue(cycle.evaluate('probe6', PROBE))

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
            if clock[0] == 1:
                surya_log.request_return(self.folder, (session, 1))

        link = Console([LAB, b'', b''], request)
        surya_log.receive(self.folder, 2, session, lambda: [port()], lambda *a, **k: link,
                          lambda: clock[0], advance, lab_control=True)
        self.assertEqual(signal, [19200, 38400, 57600, 115200])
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
