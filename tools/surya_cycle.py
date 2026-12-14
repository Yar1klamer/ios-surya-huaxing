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
from surya_report import summarize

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


def evaluate(name, raw):
    _, cpus, kind = PROFILES[name]
    if kind:
        with redirect_stdout(io.StringIO()):
            failure = bench_report(raw, kind, cpus)
        if not failure and b'SURYA LAB: PON and IMEM mapped' not in raw:
            failure = 'missing lab marker'
        return failure
    r = summarize(raw)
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

    def event(self, name, phase, **fields):
        line = json.dumps(dict(time=recorder.now(), profile=name, phase=phase, **fields))
        with self.events.open('a', encoding='utf-8') as stream:
            stream.write(line + '\n')
        print(line, flush=True)

    def image(self, name):
        spec = self.spec['images'][name]
        path = self.root / spec['file']
        if path.resolve().parent != self.root or path.suffix != '.img' or path.is_symlink():
            raise ValueError('invalid lab image path')
        inspect_image(name, path.read_bytes(), spec['sha256'])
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
            failure = evaluate(name, raw)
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
            if self.device():
                self.event('lab', 'fastboot_returned')
                return
        raise RuntimeError('no verified Fastboot return')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('check', 'run', 'return'))
    parser.add_argument('steps', nargs='*')
    parser.add_argument('--manifest', type=Path, default=Path(__file__).resolve().with_name('lab.json'))
    parser.add_argument('--dir', type=Path)
    parser.add_argument('--from-lab', action='store_true')
    args = parser.parse_args()
    lab = Lab(args.manifest, args.dir or args.manifest.parent / 'surya-logs')
    if args.action == 'check':
        for name in args.steps or lab.spec['images']:
            print(name, lab.image(name).name, 'OK')
        return 0
    with recorder.recorder_lock(lab.folder / 'queue'):
        if args.action == 'return':
            lab.return_from_lab()
        else:
            names = plan(args.steps)
            if not args.from_lab:
                for name in set(names) | {'stable'}:
                    lab.image(name)
                if not lab.device():
                    raise RuntimeError('expected Fastboot')
                lab.ensure_receiver()
            return 0 if lab.run(names, args.from_lab) else 1
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, KeyError, ValueError, RuntimeError) as error:
        raise SystemExit(str(error))
