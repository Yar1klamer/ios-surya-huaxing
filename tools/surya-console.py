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


def report(raw):
    for line in raw.decode('utf-8', 'replace').splitlines():
        if re.search(r'SURYA (?:OSM|BENCH|CORE|UNIXNU POWER|RADIO)|SGI1 verified', line):
            print(''.join(c for c in line if c.isprintable()))
    if not re.search(rb'SURYA OSM: online=[1-8] mode=[12] bench=1', raw):
        return 'missing CPU report'
    if b'SURYA BENCH: RAM test complete' not in raw:
        return 'incomplete RAM test'
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('log', type=Path, help='new private log file')
    parser.add_argument('--timeout', type=int, default=90, help='total seconds including enumeration')
    a = parser.parse_args()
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
        return report(a.log.read_bytes())
    return str(last_error) if last_error else 'SURYA console did not enumerate'


if __name__ == '__main__':
    raise SystemExit(main())
