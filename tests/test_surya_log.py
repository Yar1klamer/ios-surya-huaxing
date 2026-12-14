import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import surya_log as log


def port(name='COM7', vid=0x1209, pid=2, serial='SURYA01'):
    return SimpleNamespace(device=name, vid=vid, pid=pid, serial_number=serial)


class Link:
    def __init__(self, chunks, advance):
        self.chunks, self.advance = iter(chunks), advance
        self.dtr = self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.closed = True

    def read(self, size):
        assert self.dtr and size == 4096
        self.advance(.5)
        data = next(self.chunks, None)
        if data is None:
            raise OSError('unplugged')
        return data


class UsbLoggerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.t = 0
        self.phases = []

    def advance(self, delta):
        self.t += delta
        self.phases.append(log.read_status(self.folder)['phase'])

    def receive(self, ports, connect, duration=10):
        log.receive(self.folder, duration, 'a' * 32, ports, connect, lambda: self.t, self.advance)
        return log.read_status(self.folder)

    def test_select_exactly_one_console(self):
        other = [port(pid=1), port(vid=1), port(serial=None), port(serial='OTHER')]
        self.assertIsNone(log.select_port(other))
        self.assertEqual(log.select_port(other + [port()]), 'COM7')
        with self.assertRaises(ValueError):
            log.select_port([port(), port('COM8')])

    def test_does_not_open_ambiguous_or_unrelated_devices(self):
        choices = iter([[port(), port('COM8')], [port(serial=None)]])
        state = self.receive(lambda: next(choices), self.fail, 4)
        self.assertEqual(self.phases, ['ambiguous', 'waiting'])
        self.assertEqual(state['phase'], 'expired')
        self.assertEqual(state['connections'], 0)
        self.assertFalse(list(self.folder.glob('*.log')))

    def test_restart_after_failed_open_and_disconnect(self):
        first = Link([b'early\x00\n'], self.advance)
        second = Link([b'SURYA USB: heartbeat=1 first_present=0\nSURYA USB: heart',
                       b'beat=2 first_present=1\r\n'], self.advance)
        links = iter([None, first, second])

        def connect(name, baudrate, timeout):
            self.assertEqual((name, baudrate, timeout), ('COM7', 115200, .5))
            link = next(links)
            if not link:
                raise OSError('port busy')
            return link

        state = self.receive(lambda: [port()], connect, 7)
        self.assertTrue(first.closed and second.closed)
        self.assertIn('open_error', self.phases)
        self.assertEqual(state['connections'], 2)
        self.assertEqual(state['heartbeat'], 2)
        self.assertIs(state['first_present'], True)
        logs = [p.read_bytes() for p in self.folder.glob('*.log')]
        self.assertEqual(len(logs), 2)
        self.assertIn(b'early\x00\n', logs)
        self.assertEqual(sum(map(len, logs)), state['bytes'])
        self.assertIn(b'heartbeat=2', (self.folder / state['file']).read_bytes())

    def test_quiet_connected_port_is_reported(self):
        link = Link([b'boot'] + [b''] * 205, self.advance)
        state = self.receive(lambda: [port()], lambda *a, **k: link, 100)
        self.assertIn('silent', self.phases)
        self.assertEqual(state['connections'], 1)
        self.assertIsNone(state['heartbeat'])

    def test_absent_port_after_empty_reads(self):
        link = Link([b''] * 15, self.advance)
        state = self.receive(lambda: [port()] if self.t < 2 else [], lambda *a, **k: link)
        self.assertTrue(link.closed)
        self.assertIn('waiting', self.phases)
        self.assertEqual(state['bytes'], 0)

    def test_rotate_only_owned_files(self):
        other = self.folder / 'surya-my-notes.log'
        other.write_bytes(b'keep')
        logs = log.LogFiles(self.folder, limit=4, keep=2)
        try:
            logs.write(b'123456789')
        finally:
            logs.close()
        self.assertEqual(other.read_bytes(), b'keep')
        self.assertEqual(len(list(self.folder.glob('*.log'))), 3)
        self.assertEqual((self.folder / logs.name).read_bytes(), b'9')

    def test_stop_and_lock(self):
        with log.recorder_lock(self.folder):
            with self.assertRaises(RuntimeError):
                with log.recorder_lock(self.folder):
                    self.fail('double start')
        stop = self.folder / ('stop-' + 'a' * 32)
        stop.touch()
        state = self.receive(self.fail, self.fail)
        self.assertEqual(state['phase'], 'stopped')
        self.assertFalse(stop.exists())

    def test_stale_status(self):
        path = self.folder / 'status.json'
        path.write_text('{"phase":"recording","updated":"2000-01-01T10:00:00+00:00"}')
        self.assertEqual(log.read_status(self.folder)['phase'], 'stale')
        path.write_text('{"phase":"recording"}')
        self.assertEqual(log.read_status(self.folder), {})
