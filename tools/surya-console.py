#!/usr/bin/env python3
"""Capture only the SURYA bench's output-only CDC ACM interface. Requires pyserial."""
import argparse
from pathlib import Path
import re
import time


def bench_port(ports):
    matches = [p.device for p in ports
               if (p.vid, p.pid, p.serial_number) == (0x1209, 2, 'SURYA01')]
    if len(matches) > 1:
        raise ValueError('multiple SURYA consoles connected')
    return matches[0] if matches else None


def check_votes(raw, online):
    """Confirm register readback and activity, without claiming a measured frequency."""
    for cluster, cores, target in [(b'A55', min(online, 6), 1248000),
                                   (b'A76', max(0, online - 6), 1555200)]:
        if not cores:
            continue
        prefix = rb'SURYA OSM ' + cluster
        m = re.search(prefix + rb': votes=(\d+) target=(\d+) kHz row=(\d+)\b', raw)
        if not m or int(m[1]) not in (1, cores) or int(m[2]) != target or int(m[3]) >= 40:
            return f'{cluster.decode()} missing LUT row or vote count'
        for i in range(int(m[1])):
            vote = re.search(prefix + rb'\[%d\]: requested row (\d+) -> (\d+) \((\d+) kHz\)' % i, raw)
            if (not vote or not max(int(vote[1]), int(m[3])) <= int(vote[2]) < 40
                    or int(vote[3]) < target):
                return f'{cluster.decode()}[{i}] missing vote readback'
        if not re.search(prefix + rb': counter delta in ~1 ms = [1-9]\d*', raw):
            return f'{cluster.decode()} missing cycle counter activity'
    return None


def report(raw, expect=None, cpus=None):
    # A host reconnect can replay the ring. Do not combine a previous
    # success with a later, incomplete boot or a replayed partial test.
    starts = list(re.finditer(rb'(?m)^SURYA OSM: online=', raw))
    if len(starts) > 1:
        return 'multiple CPU reports, use a single complete capture'
    for line in raw.decode('utf-8', 'replace').splitlines():
        if re.search(r'SURYA (?:OSM|BENCH|CORE|UNIXNU POWER|RADIO)|SGI1 verified', line):
            print(''.join(c for c in line if c.isprintable()))
    if b'panic(cpu ' in raw or b'SWEET EARLY PANIC:' in raw:
        return 'kernel panic'
    m = re.search(rb'SURYA OSM: online=([1-8]) mode=([12]) bench=1', raw)
    if not m:
        return 'missing CPU report'
    online = int(m[1])
    if cpus is not None and cpus != online:
        return f'expected {cpus} CPUs, observed {online}'
    if b'SURYA BENCH: RAM test complete' not in raw:
        return 'incomplete RAM test'
    if expect == 'probe':
        if m[2] != b'1':
            return 'expected OSM in read-only mode'
        if online > 1 and (b'%d/%d CPUs initialized, SGI1 verified' % (online, online)) not in raw:
            return 'missing SMP acknowledgment'
        return None
    if expect == 'cpu':
        if m[2] != b'2':
            return 'read-only CPU probe'
        if online > 1 and (b'%d/%d CPUs initialized, SGI1 verified' % (online, online)) not in raw:
            return 'missing SMP acknowledgment'
        return check_votes(raw, online)
    if expect == 'gpu':
        # Older captures have only the original single scratch marker.
        # A partial or contradictory 0124 capture must never pass as 0123.
        if b'SURYA CORE: SQE startup' in raw or b'SURYA CORE: batch' in raw:
            zero = rb'(?:0|0x0)'
            startup = (rb'(?m)^SURYA CORE: SQE startup irq=' + zero + rb' hw=' + zero +
                       rb' cb=' + zero + rb' global=' + zero + rb' rptr=0 wptr=0 batch=1\r?$')
            if raw.count(b'SURYA CORE: SQE startup') != 1 or not re.search(startup, raw):
                return 'invalid SQE startup or ring state'
            if (raw.count(b'SURYA CORE: batch') != 1 or
                    not re.search(rb'(?m)^SURYA CORE: batch matches=8/8\r?$', raw)):
                return 'incomplete GPU batch readback'
            phases = re.findall(rb'(?m)^SURYA CORE: phase (\d+) rptr=(\d+) target=(\d+) retired=(\d+)\r?$', raw)
            if phases != [(str(i).encode(), v, v, b'1') for i, v in enumerate((b'9', b'11', b'15', b'47'))]:
                return 'GPU did not retire the four expected ring segments'
        if b'SURYA BENCH: GPU diagnostic returned' not in raw:
            return 'GPU worker did not finish'
        if b'SURYA CORE: scratch readback=0x6180cafe expected=0x6180cafe' not in raw:
            return 'missing GPU scratch marker'
        if not re.search(rb'SURYA CORE: completion=3 stop=0 faults=(?:0(?:x0)?/){3}0(?:x0)?(?:\s|$)', raw):
            return 'missing fault-free GPU completion'
    if expect == 'radio':
        if not re.search(rb'SURYA RADIO BT: GENI SE3 protocol=2 fw=\S+ uart=1\b', raw):
            return 'missing Bluetooth UART configuration'
        sizes = re.search(rb'SURYA RADIO WLAN: SMEM code=0 GLINK descriptor=32 tx=([1-9]\d{0,6}) rx=([1-9]\d{0,6})\b', raw)
        if not sizes:
            return 'missing WLAN transport metadata'
        tx, rx = map(int, sizes.groups())
        if (tx | rx) & 7 or tx + rx > 0x200000:
            return 'invalid WLAN FIFO lengths'
        # Older RAM probes printed sizes only. When the kernel did check
        # indices, a failed or incomplete sample must not count as success.
        if b'SURYA RADIO WLAN: indices_valid=' in raw:
            snapshots = re.findall(rb'(?m)^SURYA RADIO WLAN: indices_valid=1 tx_used=(\d{1,7}) rx_used=(\d{1,7})\r?$', raw)
            if len(snapshots) != 1 or raw.count(b'SURYA RADIO WLAN: indices_valid=') != 1:
                return 'invalid GLINK index snapshot'
            used_tx, used_rx = map(int, snapshots[0])
            if used_tx >= tx or used_rx >= rx or (used_tx | used_rx) & 7:
                return 'GLINK data exceeds FIFO capacity or alignment'
        print('UART and GLINK metadata only. HCI and Wi-Fi connectivity remain untested.')
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('log', type=Path, help='new private log file')
    parser.add_argument('--timeout', type=int, default=90, help='total seconds including enumeration')
    parser.add_argument('--expect', choices=['probe', 'cpu', 'gpu', 'radio'], help='check the selected bench result')
    parser.add_argument('--cpus', type=int, choices=range(1, 9), help='required online count')
    parser.add_argument('--replay', action='store_true', help='check an existing log without opening USB')
    a = parser.parse_args()
    if a.replay:
        return report(a.log.read_bytes(), a.expect, a.cpus)
    if a.timeout < 1 or a.log.exists():
        parser.error('specify a positive timeout and an unused log path')
    import serial
    from serial.tools.list_ports import comports
    deadline = time.monotonic() + a.timeout
    a.log.parent.mkdir(parents=True, exist_ok=True)
    print('Waiting for SURYA USB console', flush=True)
    last_error = None
    while time.monotonic() < deadline:
        port = bench_port(comports())
        if port is None:
            time.sleep(.25)
            continue
        try:
            link = serial.Serial(port, baudrate=115200, timeout=.25)
        except serial.SerialException as exc:
            last_error = exc
            time.sleep(.25)
            continue
        print('Console opened', flush=True)
        with link, a.log.open('xb') as log:
            try:
                link.dtr = True
                while time.monotonic() < deadline and log.tell() < 4 * 1024 * 1024:
                    chunk = link.read(4096)
                    if chunk:
                        log.write(chunk)
                        log.flush()
            except (serial.SerialException, OSError) as exc:
                print('Console disconnected', exc)
        return report(a.log.read_bytes(), a.expect, a.cpus)
    return str(last_error) if last_error else 'SURYA console did not enumerate'


if __name__ == '__main__':
    raise SystemExit(main())
