#!/usr/bin/env python3
"""SURYA console recorder. Optional local Fastboot request for lab images only."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid


LOG_NAME = re.compile(r'surya-\d{8}-\d{6}-[a-f0-9]{12}\.log')
BEAT = re.compile(rb'SURYA USB: heartbeat=(\d{1,10}) first_present=([01])\r?\n')
LAB_READY = re.compile(rb'(?m)^SURYA LAB: ready seconds=(0|180)\r?\n')
INACTIVE = ('expired', 'stopped', 'error')


def now():
    return datetime.now().astimezone().isoformat(timespec='seconds')


def select_port(ports):
    found = [p.device for p in ports if (p.vid, p.pid, p.serial_number) ==
             (0x1209, 0x0002, 'SURYA01')]
    if len(found) > 1:
        raise ValueError('multiple matching USB consoles')
    return found[0] if found else None


@contextmanager
def recorder_lock(folder):
    """Keep the lock while recording. A process exit releases it on either OS."""
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (folder / 'recorder.lock').open('a+b') as f:
        if not f.tell():
            f.write(b'0')
            f.flush()
        f.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError('recorder already active or folder locked') from exc
        yield


class LogFiles:
    """Rotate only this recorder's files. Reconnection starts a fresh file."""
    def __init__(self, folder, limit=8 << 20, keep=8):
        if limit < 1 or keep < 1:
            raise ValueError('invalid retention')
        self.folder, self.limit, self.keep = folder, limit, keep
        self.stream = None
        self.name = None

    def close(self):
        if self.stream:
            self.stream.close()
            self.stream = None

    def _rotate(self):
        self.close()
        stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
        self.name = f'surya-{stamp}-{uuid.uuid4().hex[:12]}.log'
        path = self.folder / self.name
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, 'O_BINARY', 0), 0o600)
        self.stream = os.fdopen(fd, 'wb', buffering=0)
        old = [p for p in self.folder.iterdir() if p != path and LOG_NAME.fullmatch(p.name)
               and not p.is_symlink() and p.is_file()]
        old.sort(key=lambda p: p.stat().st_mtime_ns, reverse=True)
        for item in old[self.keep - 1:]:
            item.unlink()

    def write(self, data):
        while data:
            if self.stream is None or self.stream.tell() >= self.limit:
                self._rotate()
            n = self.stream.write(data[:self.limit - self.stream.tell()])
            if not n:
                raise OSError('incomplete local log write')
            data = data[n:]


def read_status(folder):
    try:
        result = json.loads((folder / 'status.json').read_text(encoding='utf-8'))
        if not isinstance(result, dict):
            return {}
        if result.get('phase') not in INACTIVE:
            updated = datetime.fromisoformat(result['updated'])
            if abs(datetime.now().astimezone() - updated) > timedelta(seconds=20):
                result['phase'] = 'stale'
        return result
    except (OSError, ValueError, TypeError, KeyError):
        return {}


def snapshot(folder, state):
    tmp = folder / 'status.tmp'
    tmp.write_text(json.dumps(dict(state, updated=now()), indent=2) + '\n', encoding='utf-8')
    for attempt in range(6):
        try:
            tmp.replace(folder / 'status.json')
            return
        except PermissionError:  # Windows may have a reader holding the old file.
            if attempt == 5:
                raise
            time.sleep(.05)


def lab_path(folder, state):
    session = state.get('session')
    number = state.get('connections')
    if not isinstance(session, str) or not re.fullmatch('[a-f0-9]{32}', session):
        raise ValueError('invalid session')
    if type(number) is not int or number < 1:
        raise ValueError('invalid connection')
    return folder / f'return-{session}-{number}'


def request_return(folder, expected=None):
    state = read_status(folder)
    if (state.get('phase') != 'recording' or state.get('lab_control') is not True
            or state.get('lab_seconds') not in (0, 180) or state.get('return_sent')
            or not state.get('heartbeat') or state.get('shutdown')):
        raise RuntimeError('no active lab console or request already sent')
    if expected and (state['session'], state['connections']) != expected:
        raise RuntimeError('connection changed before return request')
    lab_path(folder, state).touch(exist_ok=False)


def lab_signal(link, sleep):
    # SET_LINE_CODING only. No shell, arbitrary serial data or bulk writes.
    for speed in (19200, 38400, 57600, 115200):
        link.baudrate = speed
        sleep(.12)


def start_capture(link, lab_control, sleep):
    # Windows usbser can assert DTR and then purge the first read during
    # open. The SURYA CDC driver rewinds its RAM log on a rising edge.
    # Pulse exactly once before collecting data, never during a test.
    if lab_control:
        link.dtr = False
        sleep(.3)
        link.reset_input_buffer()
    link.dtr = True


def receive(folder, seconds, session, ports, connect, monotonic=time.monotonic, sleep=time.sleep,
            lab_control=False):
    """Keep waiting across disconnects. Send no serial bytes to the device."""
    end = monotonic() + seconds
    deadline = datetime.now().astimezone() + timedelta(seconds=seconds)
    state = dict(session=session, started=now(), expires=deadline.isoformat(timespec='seconds'),
                 phase='waiting', connections=0, bytes=0,
                 file=None, last_data=None, heartbeat=None, first_present=None,
                 lab_control=lab_control, lab_seconds=None, return_sent=False, shutdown=False)
    logs = LogFiles(folder)
    stop = folder / ('stop-' + session)

    def active():
        return monotonic() < end and not stop.exists()

    with recorder_lock(folder):
        snapshot(folder, state)
        try:
            while active():
                try:
                    port = select_port(ports())
                except ValueError:
                    state['phase'] = 'ambiguous'
                    port = None
                except OSError:
                    state['phase'] = 'enumeration_error'
                    port = None
                else:
                    state['phase'] = 'waiting'
                if not port:
                    snapshot(folder, state)
                    sleep(2)
                    continue
                try:
                    link = connect(port, baudrate=115200, timeout=.5)
                except OSError:
                    state['phase'] = 'open_error'
                    snapshot(folder, state)
                    sleep(3)
                    continue
                tail = b''
                state.update(phase='connected', connections=state['connections'] + 1,
                             heartbeat=None, first_present=None, last_data=None, file=None,
                             lab_seconds=None, return_sent=False, shutdown=False)
                signal = lab_path(folder, state) if lab_control else None
                snapshot(folder, state)
                tick = last_byte = monotonic()
                check_port = tick + 5
                try:
                    with link:
                        try:
                            start_capture(link, lab_control, sleep)
                        except OSError:
                            state['phase'] = 'control_error'
                        while active() and state['phase'] != 'control_error':
                            try:
                                chunk = link.read(4096)
                            except OSError:
                                state['phase'] = 'disconnected'
                                break
                            if chunk:
                                last_byte = monotonic()
                                logs.write(chunk)
                                state.update(bytes=state['bytes'] + len(chunk), file=logs.name,
                                             last_data=now(), phase='recording')
                                block = tail + chunk
                                for beat in BEAT.finditer(block):
                                    state.update(heartbeat=int(beat[1]), first_present=beat[2] == b'1')
                                if lab_control:
                                    marker = LAB_READY.search(block)
                                    if marker:
                                        state['lab_seconds'] = int(marker[1])
                                    if b'SURYA LAB: shutdown requested, syncing iOS' in block:
                                        state['shutdown'] = True
                                tail = block[-128:]
                            elif monotonic() >= check_port:
                                check_port = monotonic() + 5
                                try:
                                    if select_port(ports()) != port:
                                        state['phase'] = 'disconnected'
                                        break
                                except (OSError, ValueError):
                                    state['phase'] = 'disconnected'
                                    break
                                if monotonic() - last_byte >= 90:
                                    state['phase'] = 'silent'
                            if signal and signal.exists():
                                signal.unlink(missing_ok=True)
                                if (state['phase'] == 'recording' and state['heartbeat'] and
                                        state['lab_seconds'] in (0, 180) and not state['shutdown']
                                        and not state['return_sent'] and active()):
                                    state['return_sent'] = True
                                    snapshot(folder, state)
                                    try:
                                        lab_signal(link, sleep)
                                    except OSError:
                                        state['phase'] = 'control_error'
                                        break
                            if monotonic() >= tick:
                                snapshot(folder, state)
                                tick = monotonic() + 2
                finally:
                    logs.close()
                    if signal:
                        signal.unlink(missing_ok=True)
                snapshot(folder, state)
                if active():
                    sleep(1)
        except KeyboardInterrupt:
            state['phase'] = 'stopped'
        except Exception as exc:
            state.update(phase='error', error=type(exc).__name__)
            raise
        finally:
            logs.close()
            if state['phase'] not in ('error', 'stopped'):
                state['phase'] = 'stopped' if stop.exists() else 'expired'
            stop.unlink(missing_ok=True)
            snapshot(folder, state)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['run', 'start', 'stop', 'status'])
    parser.add_argument('--lab', action='store_true', help='replay the console and allow local lab Fastboot requests')
    parser.add_argument('--dir', type=Path, default=Path(__file__).resolve().parent / 'surya-logs')
    parser.add_argument('--hours', type=int, default=24, choices=range(1, 169), metavar='1..168')
    parser.add_argument('--session', help=argparse.SUPPRESS)
    a = parser.parse_args(argv)
    folder = a.dir.resolve()
    session = a.session or uuid.uuid4().hex
    if not re.fullmatch('[a-f0-9]{32}', session):
        parser.error('invalid session')
    if a.action in ('stop', 'status'):
        state = read_status(folder)
        if not state:
            print('No recorder status in', folder)
            return 1
        if a.action == 'stop' and state.get('phase') not in INACTIVE:
            token = state.get('session', '')
            if not re.fullmatch('[a-f0-9]{32}', token):
                parser.error('invalid recorder status')
            (folder / ('stop-' + token)).touch()
            for _ in range(60):
                time.sleep(.1)
                state = read_status(folder)
                if state.get('phase') in INACTIVE:
                    break
            else:
                parser.error('no stop acknowledgment, check the last status time')
        print(json.dumps(state, indent=2))
        return 0
    try:
        import serial
        from serial.tools.list_ports import comports
    except ImportError:
        parser.error('install pyserial with python -m pip install pyserial')
    if a.action == 'run':
        receive(folder, a.hours * 3600, session, comports, serial.Serial, lab_control=a.lab)
        return 0
    cmd = [sys.executable, str(Path(__file__).resolve()), 'run', '--dir', str(folder),
           '--hours', str(a.hours), '--session', session]
    if a.lab:
        cmd.append('--lab')
    with recorder_lock(folder):
        pass
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=os.name != 'nt',
                            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
    for _ in range(60):
        if proc.poll() is not None:
            parser.error('recorder did not start, check folder permissions and status.json')
        state = read_status(folder)
        if state.get('session') == session:
            print('Recorder active:', folder, 'for', a.hours, 'hours')
            return 0
        time.sleep(.1)
    parser.error('recorder startup timed out, check status.json')


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (RuntimeError, OSError) as exc:
        raise SystemExit(str(exc))
