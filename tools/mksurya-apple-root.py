#!/usr/bin/env python3
"""Prepare an Apple launchd boot payload; never installs or boots it on a phone."""
import argparse
from pathlib import Path
import mkpayload
import surya
import adt
import surya_touch_firmware

p = argparse.ArgumentParser(description=__doc__)
p.add_argument('kernel', type=Path)
p.add_argument('adt', type=Path)
p.add_argument('out', type=Path)
p.add_argument('--diagnostic', action='store_true', help='tee selected daemon stderr from /dev/null to console')
p.add_argument('--gui', action='store_true', help='clean GUI boot: mute console on first frame present and set sweetfb_hz=30')
p.add_argument('--gui-usb', action='store_true', help='GUI plus an output-only USB console (0118)')
p.add_argument('--gui-observe', action='store_true', help='GUI USB plus read-only radio and CPU reports (0121)')
p.add_argument('--gui-lab', action='store_true', help='USB lab with host-requested return to Fastboot')
p.add_argument('--gui-cycle', action='store_true', help='USB lab with one timed return to Fastboot')
p.add_argument('--osm', action='store_true', help='GUI with SM7150 cluster frequency votes (patch 0112)')
p.add_argument('--touch-diagnostic', action='store_true', help='enable touch with visible console diagnostics')

p.add_argument('--touch-firmware', type=Path, help='pinned Poco touch controller RAM firmware (Tianma or Huaxing image; the panel is taken from its hash)')
p.add_argument('--gmu-firmware', type=Path, help='pinned Adreno 618 GMU firmware')

p.add_argument('--gpu-table-diagnostic', action='store_true', help='pause before launchd for offline XNU GPU table allocation checks')

p.add_argument('--cpus', type=int, default=1, help='boot CPU count (1..8); must equal the ADT CPU node count (surya.py --cpus)')

p.add_argument('--gpu-zap-diagnostic', action='store_true', help='GPU page-table diagnostic that also hands the pinned zap shader to TrustZone (needs --zap-dir)')
p.add_argument('--gpu-core-stage', type=int, default=0, help='G3: run the 3D core up to this stage (needs --zap-dir; implies the zap profile)')
p.add_argument('--zap-dir', type=Path, help='directory with the pinned a615_zap.mdt and a615_zap.b02')

a = p.parse_args()
if a.gui_lab or a.gui_cycle:
    if a.gui_observe or (a.gui_lab and a.gui_cycle):
        p.error('choose exactly one lab profile')
    a.gui_observe = True
if a.gui_observe:
    if a.gui_usb:
        p.error('--gui-observe includes the USB console')
    a.gui_usb = True
if a.gui_usb and (a.osm or a.gui):
    p.error('--gui-usb is a separate profile')
if a.osm or a.gui_usb:
    a.gui = True
if a.gpu_core_stage:
    if a.gpu_core_stage not in surya.GPU_CORE_STAGES:
        raise SystemExit('--gpu-core-stage must be one of %s' % (surya.GPU_CORE_STAGES,))
    a.gpu_zap_diagnostic = True
if sum((a.diagnostic, a.gui, a.touch_diagnostic, a.gpu_table_diagnostic, a.gpu_zap_diagnostic)) > 1:
    raise SystemExit('select only one boot profile')
if a.gpu_zap_diagnostic != bool(a.zap_dir):
    raise SystemExit('--gpu-zap-diagnostic and --zap-dir go together')
kernel = a.kernel.read_bytes()
if b'SURYA: bounded Apple root writes armed' not in kernel:
    raise SystemExit('kernel lacks bounded SURYA Apple-root support')
m = mkpayload.parse_macho(kernel)
if m['cputype'] != 0x100000c or m['cpusub'] != 0:
    raise SystemExit('SURYA requires plain arm64')
if a.gpu_core_stage:
    cmdline = surya.gpu_core_cmdline(a.gpu_core_stage)
elif a.gpu_zap_diagnostic:
    cmdline = surya.APPLE_GPU_ZAP_CMDLINE
elif a.gpu_table_diagnostic:
    cmdline = surya.APPLE_GPU_PT_CMDLINE
elif a.touch_diagnostic:
    cmdline = surya.APPLE_TOUCH_CMDLINE
elif a.gui_usb:
    if surya.USB_GUI_MARKER not in kernel:
        raise SystemExit('GUI USB logging needs patch 0118 in the kernel')
    if a.gui_observe and surya.OBSERVE_MARKER not in kernel:
        raise SystemExit('passive radio observation needs patch 0121 in the kernel')
    cmdline = surya.APPLE_OBSERVE_CMDLINE if a.gui_observe else surya.APPLE_USB_CMDLINE
    if a.gui_lab or a.gui_cycle:
        if surya.LAB_MARKER not in kernel:
            raise SystemExit('lab boot needs patch 0122 in the kernel')
        if surya.PSHOLD_MARKER not in kernel:
            raise SystemExit('lab boot needs patch 0123 for PS_HOLD restart')
        cmdline = surya.APPLE_LAB_CMDLINE if a.gui_lab else surya.APPLE_CYCLE_CMDLINE
elif a.osm:
    if b'SURYA OSM: online=' not in kernel:
        raise SystemExit('kernel lacks SURYA OSM support')
    cmdline = surya.APPLE_OSM_CMDLINE
elif a.gui:
    cmdline = surya.APPLE_GUI_CMDLINE
else:
    cmdline = surya.APPLE_DIAGNOSTIC_CMDLINE if a.diagnostic else surya.APPLE_CMDLINE
cmdline = surya.with_cpus(cmdline, a.cpus)
if (a.gpu_table_diagnostic or a.gpu_zap_diagnostic) and b'SURYA GPU PAGE TABLE DIAGNOSTIC' not in kernel:
    raise SystemExit('kernel lacks SURYA GPU table diagnostic')
adt_path = a.adt
if a.touch_firmware or a.gmu_firmware or a.zap_dir:
    tree, end = adt.parse(a.adt.read_bytes())
    if end != a.adt.stat().st_size:
        raise SystemExit('unexpected trailing ADT bytes')
    chosen = surya.child(tree, 'chosen')
    if a.touch_firmware:
        if not (a.gui or a.touch_diagnostic or a.gpu_table_diagnostic or a.gpu_zap_diagnostic):
            raise SystemExit('touch firmware requires a touch-enabled boot profile')
        fw_bytes = a.touch_firmware.read_bytes()
        panel = surya_touch_firmware.panel_of(fw_bytes)
        if panel is None:
            raise SystemExit('touch firmware is not one of the pinned Tianma/Huaxing images')
        if ('SURYA TOUCH: loading verified %s image' % panel.capitalize()).encode() not in kernel:
            raise SystemExit('kernel lacks the bounded %s SRAM loader' % panel.capitalize())
        fw = surya_touch_firmware.validate(fw_bytes, panel)
        surya.setprop(chosen, 'surya-touch-panel', panel.encode() + b'\0')
        surya.setprop(chosen, 'surya-touch-firmware', fw)
    if a.gmu_firmware:
        gmu_fw = a.gmu_firmware.read_bytes()
        if len(gmu_fw) != 32768:
            raise SystemExit(f'invalid GMU firmware size: {len(gmu_fw)}')
        surya.setprop(chosen, 'surya-gmu-firmware', gmu_fw)
    if a.gpu_core_stage and b'SURYA CORE: writing' not in kernel:
        raise SystemExit('kernel lacks the SURYA 3D core stage')
    if a.zap_dir:
        import surya_zap_firmware
        if b'SURYA ZAP: asking' not in kernel:
            raise SystemExit('kernel lacks the SURYA zap shader loader')
        zap_mdt, zap_code = surya_zap_firmware.validate((a.zap_dir / 'a615_zap.mdt').read_bytes(),
                                                        (a.zap_dir / 'a615_zap.b02').read_bytes())
        surya.setprop(chosen, 'surya-zap-mdt', zap_mdt)
        surya.setprop(chosen, 'surya-zap-code', zap_code)
        if a.gpu_core_stage >= 2:
            import surya_sqe_firmware
            if b'SURYA CORE: programming SMMU' not in kernel:
                raise SystemExit('kernel lacks the SURYA 3D core stage 2')
            surya.setprop(chosen, 'surya-gpu-sqe', surya_sqe_firmware.validate((a.zap_dir / 'a630_sqe.fw').read_bytes()))
    adt_path = a.out.with_suffix('.adt')
    adt_path.parent.mkdir(parents=True, exist_ok=True)
    adt_path.write_bytes(adt.serialize(tree))
blob, info = mkpayload.build(str(a.kernel), str(adt_path), cmdline)
result = surya.validate_payload(blob)
if result['stage'] != 'apple-root':
    raise SystemExit('expected an explicit Apple-root ADT')
a.out.parent.mkdir(parents=True, exist_ok=True)
a.out.write_bytes(blob)
print(a.out, info['size'], 'bytes; bounded Apple-root profile')
print('Do not boot before the root filesystem is installed with owner approval.')
