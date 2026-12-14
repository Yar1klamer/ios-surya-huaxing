#!/usr/bin/env python3
"""Finite Huaxing lab queue. Temporary boot only, one known device, local evidence."""
import argparse
from contextlib import redirect_stdout
from hashlib import sha256
import io
import json
from pathlib import Path
import re
import runpy
import shutil
import struct
import subprocess
import sys
import time

import surya
import surya_log as recorder
from surya_report import summarize, render

bench_report = runpy.run_path(str(Path(__file__).with_name('surya-console.py')))['report']
PROFILES = {
    'probe1': (surya.CPU_PROBE_CMDLINE, 1, 'probe'),
    'probe6': (surya.CPU_PROBE_CMDLINE, 6, 'probe'),
    'radio': (surya.RADIO_BENCH_CMDLINE, 6, 'radio'),
    'gpu': (surya.GPU_BENCH_CMDLINE, 6, 'gpu'),
    'cycle': (surya.APPLE_CYCLE_CMDLINE, 6, None),
    'lab': (surya.APPLE_LAB_CMDLINE, 6, None),
    'stable': (surya.APPLE_USB_CMDLINE, 6, None),
}
STABLE = '1ff5fd739e477d99910a4bc272f8d5f50f8577c46a79402661b767e04474bb4e'

PHASES = {
    'waiting_for_fastboot': 'Ожидание POCO в Fastboot. Оставь USB подключённым.',
    'fastboot_verified': 'Проверены модель и идентификатор POCO.',
    'wait_expired': 'Срок ожидания истёк. Образы не отправлялись.',
    'sending': 'ПК отправляет временный образ.',
    'accepted': 'Fastboot принял образ. Запуск ещё не подтверждён.',
    'connected': 'Открыт новый порт USB.',
    'progress': 'Идёт запись журнала.',
    'passed': 'Этап прошёл проверку.',
    'failed': 'Этап не прошёл проверку.',
    'fallback': 'Выполняется один переход на проверенную 0118.',
    'restart_failed': 'Перезагрузка не удалась. Требуется ручной вход в Fastboot.',
    'timeout': 'Нет подтверждения загрузки или возврата. Очередь остановлена.',
    'fastboot_returned': 'POCO снова обнаружен в Fastboot.',
    'checking_usb_return': 'Проверяется однократный возврат по USB.',
    'return_requested': 'ПК запросил завершение iOS.',
    'unconfirmed_return': 'Появился Fastboot без подтверждения завершения iOS.',
    'return_timeout': 'POCO не вернулся в Fastboot за отведённое время.',
    'usb_round_trip_verified': 'Проверены запрос по USB, возврат в Fastboot и повторная загрузка iOS.',
    'diagnostics': 'Начинается одна серия проверок Adreno, Bluetooth и Wi-Fi с возвратом в iOS.',
    'aborted': 'Очередь остановлена. Подробности в журнале контроллера.',
}


def describe(event):
    rows = [f"POCO X3 NFC   /   {event['time']}   /   {event['profile']}",
            PHASES[event['phase']]]
    if 'minutes' in event:
        rows.append(f"Предел ожидания в минутах  {event['minutes']}")
    if event.get('heartbeat'):
        rows.append(f"Номер сигнала ядра  {event['heartbeat']}")
    if event.get('reason'):
        rows.append('Причина  ' + event['reason'])
    if event.get('summary'):
        rows.extend(['', render(event['summary'])])
    return '\n'.join(rows) + '\n'


def plan(names):
    if not names or names[-1] not in ('lab', 'stable'):
        raise ValueError('end the queue with lab or stable')
    if len(set(names)) != len(names) or any(x not in PROFILES for x in names):
        raise ValueError('unknown or repeated test')
    if any(n in ('lab', 'stable') for n in names[:-1]):
        raise ValueError('a non-timed GUI must be last')
    return tuple(names)


def inspect_image(name, image, digest):
    if sha256(image).hexdigest() != digest or (name == 'stable' and digest != STABLE):
        raise ValueError('unexpected image digest for ' + name)
    if len(image) < 4096 or image[:8] != b'ANDROID!':
        raise ValueError('not an Android boot image')
    ks, _, size, _, second, _, _, page, version = struct.unpack_from('<9I', image, 8)
    if page != 4096 or version != 2 or not ks or second or size < 4096:
        raise ValueError('unexpected boot image layout')
    off = page + ((ks + page - 1) // page) * page
    data = image[off:off+size]
    if len(data) != size:
        raise ValueError('truncated payload')
    cmd, cpus, kind = PROFILES[name]
    meta = surya.validate_payload(data, target='phone')
    if meta['stage'] != ('ramdisk' if kind else 'apple-root') or meta['cmdline'] != surya.with_cpus(cmd, cpus):
        raise ValueError('profile mismatch for ' + name)
    if kind and b'SURYA LAB: PON and IMEM mapped' not in data:
        raise ValueError('old RAM kernel without verified PON return')
    if name != 'stable' and surya.PSHOLD_MARKER not in data:
        raise ValueError('profile needs 0123 PS_HOLD restart')


def evaluate(name, raw, *, require_batch=False):
    _, cpus, kind = PROFILES[name]
    r = summarize(raw)
    if r['restart_error']:
        return 'restart failed at ' + r['restart_error']
    if any(v['stage'] in ('rejected', 'timeout', 'unregistered') for v in r['cpu_progress'].values()):
        return 'secondary CPU startup failed'
    if name != 'stable' and not r['pshold_mapped']:
        return 'missing PS_HOLD marker'
    if kind:
        if kind in ('gpu', 'radio') and r['cpu_sgi1'] != [cpus, cpus]:
            return 'missing RAM bench SMP acknowledgment'
        if kind == 'radio' and not r['glink']:
            return 'missing GLINK index snapshot'
        if kind == 'gpu' and require_batch and r['gpu_batch_matches'] != 8:
            return 'missing complete 0124 GPU batch'
        with redirect_stdout(io.StringIO()):
            failure = bench_report(raw, kind, cpus)
        if not failure and b'SURYA LAB: PON and IMEM mapped' not in raw:
            failure = 'missing lab marker'
        return failure
    if r['panic_marker']:
        return 'panic marker'
    if not (r['gui_usb_banner'] and r['cpu_sgi1'] == [cpus, cpus] and r['touch_driver_ready']
            and r['first_present'] and r['springboard_seen']):
        return 'incomplete GUI boot'
    if name != 'stable':
        seconds = 180 if name == 'cycle' else 0
        if (b'SURYA LAB: ready seconds=%d\n' % seconds) not in raw.replace(b'\r\n', b'\n'):
            return 'missing lab return support'
        if not r['frame_counters'] or not r['frame_counters']['copies']:
            return 'no panel copies'
    if name == 'cycle' and b'SURYA LAB: shutdown requested, syncing iOS' not in raw:
        return 'shutdown not observed'
    return None


def identify(lines, device_hash):
    devices = [line.split()[0] for line in lines.splitlines() if re.fullmatch(r'\S+\s+fastboot\s*', line)]
    if not devices:
        return None
    if len(devices) != 1 or sha256(devices[0].encode()).hexdigest() != device_hash:
        raise RuntimeError('wrong or ambiguous Fastboot device')
    return devices[0]


class Lab:
    def __init__(self, manifest, directory):
        self.root, self.folder = manifest.resolve().parent, directory.resolve()
        self.spec = json.loads(manifest.read_text(encoding='utf-8'))
        self.tool = shutil.which('fastboot')
        self.events = self.folder / 'lab-history.jsonl'
        self.session = None
        self.gpu_batch = False

    def event(self, name, phase, **fields):
        record = dict(time=recorder.now(), profile=name, phase=phase, **fields)
        line = json.dumps(record)
        with self.events.open('a', encoding='utf-8') as stream:
            stream.write(line + '\n')
        # A text viewer may hold the file open on Windows. The JSONL
        # history is authoritative and survives this optional display.
        try:
            path = self.folder / 'lab-result.tmp'
            path.write_text(describe(record), encoding='utf-8-sig')
            path.replace(self.folder / 'lab-result.txt')
        except OSError:
            pass
        print(line, flush=True)

    def image(self, name):
        spec = self.spec['images'][name]
        path = self.root / spec['file']
        if path.resolve().parent != self.root or path.suffix != '.img' or path.is_symlink():
            raise ValueError('invalid lab image path')
        image = path.read_bytes()
        inspect_image(name, image, spec['sha256'])
        if name == 'gpu':
            self.gpu_batch = b'SURYA CORE: batch matches=' in image
        return path

    def fastboot(self, *args, timeout=10):
        if not self.tool:
            raise RuntimeError('fastboot unavailable')
        try:
            cp = subprocess.run([self.tool, *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, errors='replace', timeout=timeout)
        except subprocess.TimeoutExpired:
            raise RuntimeError('Fastboot timeout') from None
        if cp.returncode:
            raise RuntimeError('Fastboot operation failed')
        return cp.stdout

    def device(self):
        serial = identify(self.fastboot('devices'), self.spec['device_hash'])
        if serial is None:
            return None
        reply = self.fastboot('-s', serial, 'getvar', 'product')
        if not re.search(r'(?m)^\s*(?:\(bootloader\)\s*)?product:\s*surya\s*$', reply):
            raise RuntimeError('unexpected product')
        return serial

    def status(self):
        st = recorder.read_status(self.folder)
        if not st or st.get('phase') in (*recorder.INACTIVE, 'stale', 'ambiguous', 'enumeration_error'):
            raise RuntimeError('recorder inactive, stale or ambiguous')
        if not st.get('lab_control') or (self.session and st['session'] != self.session):
            raise RuntimeError('use a single lab recorder for this queue')
        self.session = st['session']
        return st

    def ensure_receiver(self):
        state = recorder.read_status(self.folder)
        if state and state['phase'] not in (*recorder.INACTIVE, 'stale'):
            if not state.get('lab_control'):
                if state['phase'] != 'waiting':
                    raise RuntimeError('another recorder has a live device')
                with redirect_stdout(io.StringIO()):
                    recorder.main(['stop', '--dir', str(self.folder)])
            else:
                return
        recorder.main(['start', '--dir', str(self.folder), '--lab', '--hours', '24'])

    def wait_idle(self):
        for _ in range(10):
            state = self.status()
            if state['phase'] in ('waiting', 'disconnected'):
                return state['connections']
            time.sleep(1)
        raise RuntimeError('console still active')

    def wait_fastboot(self, minutes):
        """One bounded wait for this POCO only. Stopping the receiver cancels."""
        if not 1 <= minutes <= 1440:
            raise ValueError('wait must be 1..1440 minutes')
        deadline = time.monotonic() + 60 * minutes
        self.event('queue', 'waiting_for_fastboot', minutes=minutes)
        seen = False
        while time.monotonic() < deadline:
            try:
                st = self.status()
            except RuntimeError:
                self.event('queue', 'aborted')
                raise
            if st['phase'] in ('waiting', 'disconnected') and self.device():
                if seen and time.monotonic() < deadline:
                    self.event('queue', 'fastboot_verified')
                    return
                seen = True
            else:
                seen = False
            time.sleep(2 if seen else 4)
        self.event('queue', 'wait_expired')
        raise RuntimeError('Fastboot wait expired, nothing sent')

    def capture(self, name, before):
        final = name in ('stable', 'lab')
        deadline = time.monotonic() + (380 if name == 'cycle' else 240 if final else 180)
        connected = False
        departed = False
        raw = b''
        file = None
        last_size = -1
        previous = None
        while time.monotonic() < deadline:
            time.sleep(2)
            st = self.status()
            if st['connections'] > before + 1:
                raise RuntimeError('unexpected console reconnect during test')
            if st['connections'] == before + 1:
                if not connected:
                    self.event(name, 'connected')
                connected = True
                if st.get('file'):
                    if not recorder.LOG_NAME.fullmatch(st['file']) or (file and file != st['file']):
                        raise RuntimeError('capture file changed')
                    file = st['file']
                    path = self.folder / file
                    if path.is_symlink():
                        raise RuntimeError('invalid capture path')
                    if path.stat().st_size != last_size:
                        raw = path.read_bytes()
                        last_size = len(raw)
                        if name != 'stable' and b'SURYA LAB: ' in raw:
                            report = summarize(raw)
                            if report['restart_error']:
                                self.event(name, 'restart_failed', summary=report, connection=before + 1)
                                raise RuntimeError('restart failed at ' + report['restart_error'] +
                                                   ', no further boot')
                        beat = st.get('heartbeat')
                        if beat and beat != previous:
                            previous = beat
                            self.event(name, 'progress', heartbeat=beat, first_present=st['first_present'],
                                       bytes=last_size, shutdown=bool(st.get('shutdown')))
                if final and st['phase'] == 'recording' and not evaluate(name, raw):
                    return raw, False
            if st['phase'] in ('waiting', 'disconnected', 'open_error'):
                if not self.device():
                    departed = True
                elif departed or connected:
                    self.event(name, 'fastboot_returned')
                    return raw, True
        self.event(name, 'timeout', summary=summarize(raw))
        raise RuntimeError('no verified return or complete GUI, no further boot')

    def run(self, names, from_lab=False):
        names = plan(names)
        for name in set(names) | {'stable'}:
            self.image(name)
        if from_lab:
            self.return_from_lab()
        for name in names:
            before = self.wait_idle()
            path = self.image(name)
            serial = self.device()
            if not serial:
                raise RuntimeError('expected Fastboot')
            self.event(name, 'sending', sha256=self.spec['images'][name]['sha256'])
            self.fastboot('-s', serial, 'boot', str(path), timeout=90)
            self.event(name, 'accepted')
            raw, returned = self.capture(name, before)
            failure = evaluate(name, raw, require_batch=self.gpu_batch)
            if returned == (name in ('lab', 'stable')):
                failure = 'unexpected terminal mode'
            self.event(name, 'failed' if failure else 'passed', reason=failure,
                       bytes=len(raw), summary=summarize(raw), connection=before + 1)
            if failure:
                if returned and name != 'stable':
                    self.event('stable', 'fallback')
                    self.run(('stable',))
                return False
            if name == 'lab':
                binding = dict(session=self.session, connections=before+1, device=self.spec['device_hash'])
                (self.folder / 'active-lab.json').write_text(json.dumps(binding), encoding='utf-8')
        return True

    def verify_usb(self):
        """One additional round trip. Never retry a failed or ambiguous return."""
        self.event('lab', 'checking_usb_return')
        self.return_from_lab()
        ok = self.run(('lab',))
        if ok:
            self.event('lab', 'usb_round_trip_verified')
        return ok

    def verified_tests(self):
        """One continuation of a completed verify_usb(), under the same queue lock."""
        for name in ('gpu', 'radio', 'lab', 'stable'):
            self.image(name)
        if not self.gpu_batch:
            raise RuntimeError('diagnostics require a batch-capable GPU image')
        # A previous success from a different session or a partially written
        # result cannot arm this run. return_from_lab also verifies the binding
        # to the manifest and live recorder immediately before sending.
        with self.events.open('rb') as stream:
            size = stream.seek(0, 2)
            stream.seek(max(0, size - 32768))
            tail = [json.loads(line) for line in stream.readlines()[-2:]]
        if (len(tail) != 2 or [e['profile'] for e in tail] != ['lab', 'lab'] or
                [e['phase'] for e in tail] != ['passed', 'usb_round_trip_verified']):
            raise RuntimeError('no unused verified USB round trip')
        connection = tail[0]['connection']
        previous = tail[0]['summary']['heartbeat']
        if not previous or not tail[0]['summary']['first_present']:
            raise RuntimeError('incomplete previous GUI evidence')
        # Allow another heartbeat on the same connection before interrupting
        # a freshly started GUI. Abort on a disconnect or a stale capture.
        for _ in range(45):
            st = self.status()
            if (st['phase'] != 'recording' or st['connections'] != connection
                    or st['lab_seconds'] != 0 or not st.get('first_present')
                    or st.get('shutdown') or st.get('return_sent')):
                raise RuntimeError('verified lab console is no longer active')
            if (st.get('heartbeat') or 0) > previous:
                self.event('lab', 'diagnostics')
                return self.run(('gpu', 'radio', 'lab'), from_lab=True)
            time.sleep(2)
        raise RuntimeError('no new GUI heartbeat')

    def return_from_lab(self):
        st = self.status()
        expected = dict(session=st['session'], connections=st['connections'], device=self.spec['device_hash'])
        saved = json.loads((self.folder / 'active-lab.json').read_text(encoding='utf-8'))
        if saved != expected or st['lab_seconds'] != 0:
            raise RuntimeError('active console was not booted by this lab')
        recorder.request_return(self.folder, (st['session'], st['connections']))
        self.event('lab', 'return_requested')
        for _ in range(90):
            time.sleep(2)
            state = self.status()
            if state['connections'] != st['connections'] or state['session'] != st['session']:
                raise RuntimeError('console changed during return')
            if state.get('phase') == 'control_error':
                raise RuntimeError('USB control request failed')
            if state.get('phase') in ('waiting', 'disconnected') and self.device():
                if not state.get('return_sent') or not state.get('shutdown'):
                    self.event('lab', 'unconfirmed_return')
                    raise RuntimeError('Fastboot without confirmed USB shutdown')
                self.event('lab', 'fastboot_returned')
                return
        self.event('lab', 'return_timeout')
        raise RuntimeError('no verified Fastboot return')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('check', 'run', 'return', 'verified-tests'))
    parser.add_argument('steps', nargs='*')
    parser.add_argument('--manifest', type=Path, default=Path(__file__).resolve().with_name('lab.json'))
    parser.add_argument('--dir', type=Path)
    parser.add_argument('--from-lab', action='store_true')
    parser.add_argument('--verify-usb', action='store_true',
                        help='after lab boots, verify exactly one USB return and reload lab')
    parser.add_argument('--wait-fastboot', type=int, metavar='MINUTES',
                        help='wait once for a verified Fastboot device before starting')
    args = parser.parse_args()
    if args.action == 'verified-tests' and (args.steps or args.from_lab):
        parser.error('verified-tests uses a fixed queue from a verified lab')
    if args.verify_usb and (args.action != 'run' or args.steps[-1:] != ['lab'] or args.from_lab):
        parser.error('--verify-usb needs a run from Fastboot ending in lab')
    if args.wait_fastboot is not None and (args.action != 'run' or args.from_lab or
                                           not 1 <= args.wait_fastboot <= 1440):
        parser.error('--wait-fastboot needs run without --from-lab and 1..1440 minutes')
    lab = Lab(args.manifest, args.dir or args.manifest.parent / 'surya-logs')
    if args.action == 'check':
        for name in args.steps or lab.spec['images']:
            print(name, lab.image(name).name, 'OK')
        return 0
    with recorder.recorder_lock(lab.folder / 'queue'):
        if args.action == 'verified-tests':
            return 0 if lab.verified_tests() else 1
        if args.action == 'return':
            lab.return_from_lab()
        else:
            names = plan(args.steps)
            if not args.from_lab:
                for name in set(names) | {'stable'}:
                    lab.image(name)
                if args.wait_fastboot is None and not lab.device():
                    raise RuntimeError('expected Fastboot')
                lab.ensure_receiver()
                if args.wait_fastboot is not None:
                    lab.wait_fastboot(args.wait_fastboot)
            ok = lab.run(names, args.from_lab)
            if ok and args.verify_usb:
                ok = lab.verify_usb()
            return 0 if ok else 1
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, KeyError, ValueError, RuntimeError) as error:
        raise SystemExit(str(error))
