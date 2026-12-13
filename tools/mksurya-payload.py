#!/usr/bin/env python3
"""Package a SURYA-target XNU and a mandatory test RAM-disk root."""
import argparse
from pathlib import Path
import tempfile
import adt
import mkpayload
import surya

if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('kernel', type=Path)
    p.add_argument('adt', type=Path)
    p.add_argument('ramdisk', type=Path)
    p.add_argument('out', type=Path)
    p.add_argument('--cpus', type=int, default=1, choices=range(1, 9))
    mode = p.add_mutually_exclusive_group()
    mode.add_argument('--cpu-probe', action='store_true',
                      help='read OSM state and collect a USB log without changing CPU votes')
    mode.add_argument('--cpu-bench', action='store_true',
                   help='measure SM7150 OSM votes, stream USB serial output and return to Fastboot')
    mode.add_argument('--gpu-bench', type=Path, metavar='FW',
                      help='also submit a scratch write on the Adreno 618 using the pinned firmware directory')
    mode.add_argument('--radio-bench', action='store_true',
                      help='check GENI UART and SMEM metadata without starting radios')
    a = p.parse_args()
    kernel = a.kernel.read_bytes()
    if b'SURYA: RAM-disk bring-up; board peripherals withheld' not in kernel:
        raise SystemExit('kernel lacks the SURYA target marker; build machine_config=SURYA')
    m = mkpayload.parse_macho(kernel)
    if m['cputype'] != 0x100000c or m['cpusub'] != 0:
        raise SystemExit('SURYA requires plain arm64, not arm64e')
    if (a.cpu_probe or a.cpu_bench or a.gpu_bench or a.radio_bench) and b'SURYA BENCH: RAM test complete' not in kernel:
        p.error('CPU diagnostic requires a SURYA kernel with patch 0112')
    cmd = surya.CPU_BENCH_CMDLINE if a.cpu_bench else surya.CMDLINE
    if a.cpu_probe:
        cmd = surya.CPU_PROBE_CMDLINE
    if a.radio_bench:
        if b'SURYA RADIO WLAN: SMEM code=' not in kernel:
            p.error('radio bench requires patch 0115')
        cmd = surya.RADIO_BENCH_CMDLINE
    with tempfile.TemporaryDirectory() as work:
        tree_path = a.adt
        if a.gpu_bench:
            if b'SURYA BENCH: GPU diagnostic returned' not in kernel:
                p.error('GPU bench requires patch 0113')
            cmd = surya.GPU_BENCH_CMDLINE
            tree, end = adt.parse(a.adt.read_bytes())
            if end != a.adt.stat().st_size:
                p.error('trailing ADT bytes')
            chosen = surya.child(tree, 'chosen')
            for key, name in [('gmu-firmware', 'a618_gmu.bin'), ('zap-mdt', 'a615_zap.mdt'),
                              ('zap-code', 'a615_zap.b02'), ('gpu-sqe', 'a630_sqe.fw')]:
                surya.setprop(chosen, 'surya-' + key, (a.gpu_bench / name).read_bytes())
            tree_path = Path(work) / 'gpu.adt'
            tree_path.write_bytes(adt.serialize(tree))
        blob, info = mkpayload.build(str(a.kernel), str(tree_path), surya.with_cpus(cmd, a.cpus), str(a.ramdisk))
    surya.validate_payload(blob)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_bytes(blob)
    print(a.out, info['size'], 'bytes; validated SURYA RAM-disk payload')
