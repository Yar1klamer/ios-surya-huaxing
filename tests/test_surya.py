"""Host checks for board separation and payload rejection before RAM writes."""
import struct
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import adt
import mkadt
import mkpayload
import surya


def props(n):
    return dict((k, v) for k, f, v in n.props)


def payload(apple=False):
    base, virt = 0x100000000, 0xfffffe0007000000
    tree = surya.build(base, 0xfc000000 if apple else 0x20000000, seed=b'0' * 64)
    if apple:
        surya.setprop(surya.child(tree, 'chosen'), 'surya-apple-root', mkadt.u32(1))
        surya.setprop(surya.child(tree, 'chosen'), 'surya-ufs-probe', mkadt.u32(1))
        tree.children.append(mkadt.node('sweet-ufs', [
            ('reg', mkadt.u64(0x1d84000, 0x3000)), ('surya-read-only', mkadt.u32(0)),
            ('surya-root-contract', mkadt.u64(3688984, 26430947, 4194304))]))
        tree.children.append(mkadt.node('product', []))
    tree_blob = adt.serialize(tree) if apple else mkpayload.add_ramdisk_to_adt(adt.serialize(tree), base + 0x4000, 0x4000)
    off = mkpayload.SEG_TABLE + 64
    dt_off = off + 0x8000
    b = bytearray(dt_off)
    struct.pack_into('<8sII7Q', b, 0, b'SWEETXNU', 1, 2, virt,
                     virt + 0x100, dt_off, len(tree_blob), virt + 0x8000,
                     base, 0xfc000000 if apple else 0x20000000)
    cmd = (surya.APPLE_CMDLINE if apple else surya.CMDLINE).encode()
    b[0x48:0x48 + len(cmd)] = cmd
    struct.pack_into('<4Q', b, mkpayload.SEG_TABLE, virt, 0x4000, off, 0x4000)
    struct.pack_into('<4Q', b, mkpayload.SEG_TABLE + 32, virt + 0x4000, 0x4000, off + 0x4000, 0x4000)
    b += tree_blob
    return b


class SuryaTests(unittest.TestCase):
    def test_board_identity_and_ramdisk_only(self):
        tree = surya.build(0x100000000, 0x20000000, seed=b'0' * 64)
        compat = props(tree)['compatible'].split(b'\0')
        self.assertIn(b'xiaomi,surya', compat)
        self.assertNotIn(b'xiaomi,sweet', compat)
        self.assertEqual(len(surya.child(tree, 'cpus').children), 1)
        self.assertNotIn(b'sweet-ufs\0', [props(n)['name'] for n in tree.children])
        self.assertEqual(mkpayload.adt_dram(adt.serialize(tree)), (0x100000000, 0x20000000))

    def test_qemu_uses_virtual_interrupt_map(self):
        tree = surya.build(0xb0000000, 0x20000000, qemu=True, seed=b'0' * 64)
        gic = surya.child(surya.child(tree, 'arm-io'), 'gic')
        self.assertEqual(props(gic)['virtual-timer-intid'], mkadt.u32(27))

    def test_smp_conduit_and_affinity_follow_gic(self):
        for count in (1, 2, 6, 8):
            for virtual in (True, False):
                tree = surya.build(0xb0000000, 0x20000000, qemu=virtual, cpus=count)
                board = 'qemu' if virtual else 'phone'
                self.assertEqual(surya.validate_topology(tree, count, target=board), board)
                with self.assertRaisesRegex(ValueError, 'expected'):
                    surya.validate_topology(tree, count, target='phone' if virtual else 'qemu')
                nodes = surya.child(tree, 'cpus').children
                self.assertEqual(len(nodes), count)
                for i, cpu in enumerate(nodes):
                    self.assertEqual(cpu.prop('reg'), mkadt.u32(i if virtual else i << 8))
                surya.setprop(nodes[-1], 'surya-qemu-psci', mkadt.u32(2))
                with self.assertRaisesRegex(ValueError, 'PSCI'):
                    surya.validate_topology(tree, count)

    def test_storage_probe_requires_measured_controller_and_no_writes(self):
        evidence = dict(board='surya', soc_id=365, disk_writes_allowed=False,
                        controller=dict(base=0x1d84000, size=0x3000,
                                        compatible='qcom,ufshc', status='ok'))
        tree = surya.build(0x100000000, 0x20000000, seed=b'0' * 64, storage=evidence)
        self.assertEqual(props(surya.child(tree, 'chosen'))['surya-ufs-probe'], mkadt.u32(1))
        self.assertEqual(props(surya.child(tree, 'sweet-ufs'))['surya-read-only'], mkadt.u32(1))
        for key, value in [('base', 0x1234000), ('size', 0x8000), ('status', 'disabled')]:
            bad = {**evidence, 'controller': {**evidence['controller'], key: value}}
            with self.subTest(key=key), self.assertRaises(ValueError):
                surya.build(0x100000000, 0x20000000, storage=bad)
        with self.assertRaises(ValueError):
            surya.build(0x100000000, 0x20000000, storage={**evidence, 'disk_writes_allowed': True})

    def test_virtual_smc_preserves_phone_mpidrs_only(self):
        tree = surya.build(0xa0000000, 0x20000000, qemu_smc=True, cpus=8)
        self.assertEqual(surya.validate_topology(tree, 8, target='qemu'), 'qemu')
        with self.assertRaisesRegex(ValueError, 'expected phone'):
            surya.validate_topology(tree, 8, target='phone')
        for i, cpu in enumerate(surya.child(tree, 'cpus').children):
            self.assertEqual(cpu.prop('reg'), mkadt.u32(i << 8))
            self.assertIsNone(cpu.prop('surya-qemu-psci'))
        gic = surya.child(surya.child(tree, 'arm-io'), 'gic')
        self.assertEqual(gic.prop('reg')[-8:], mkadt.u64(0xf60000))
        surya.setprop(gic, 'reg', gic.prop('reg')[:-8] + mkadt.u64(0x100000))
        with self.assertRaisesRegex(ValueError, 'interrupt controller'):
            surya.validate_topology(tree, 8)

    def test_memory_rejects_unaligned_or_framebuffer_overlap(self):
        for base, size in [(0x100000001, 0x20000000), (0x100000000, 1),
                           (0x9c000000, 0x20000000), (1 << 40, 0x20000000)]:
            with self.subTest(base=base, size=size), self.assertRaises(ValueError):
                surya.build(base, size)

    def test_apple_root_payload_is_separate_from_test_ramdisk(self):
        b = payload(apple=True)
        self.assertEqual(surya.validate_payload(b)['stage'], 'apple-root')
        cmd = surya.CMDLINE.encode()
        b[0x48:mkpayload.SEG_TABLE] = bytes(mkpayload.SEG_TABLE - 0x48)
        b[0x48:0x48 + len(cmd)] = cmd
        with self.assertRaises(ValueError):
            surya.validate_payload(b)

    def test_apple_diagnostic_payload_keeps_exact_storage_policy(self):
        b = payload(apple=True)
        cmd = surya.APPLE_DIAGNOSTIC_CMDLINE.encode()
        self.assertLess(len(cmd), mkpayload.BOOT_LINE_LENGTH)
        b[0x48:mkpayload.SEG_TABLE] = bytes(mkpayload.SEG_TABLE - 0x48)
        b[0x48:0x48 + len(cmd)] = cmd
        self.assertEqual(surya.validate_payload(b)['stage'], 'apple-root')
        bad = b.replace(b'sweetusb=0', b'sweetusb=1')
        with self.assertRaises(ValueError):
            surya.validate_payload(bad)

    def test_apple_gui_payload_keeps_exact_storage_policy(self):
        b = payload(apple=True)
        cmd = surya.APPLE_GUI_CMDLINE.encode()
        self.assertLess(len(cmd), mkpayload.BOOT_LINE_LENGTH)
        b[0x48:mkpayload.SEG_TABLE] = bytes(mkpayload.SEG_TABLE - 0x48)
        b[0x48:0x48 + len(cmd)] = cmd
        self.assertEqual(surya.validate_payload(b)['stage'], 'apple-root')
        bad = b.replace(b'sweetusb=0', b'sweetusb=1')
        with self.assertRaises(ValueError):
            surya.validate_payload(bad)

    def test_gui_usb_explicitly_requires_live_console_kernel(self):
        blob = payload(apple=True)
        cmd = surya.APPLE_USB_CMDLINE.encode()
        self.assertLess(len(cmd), mkpayload.BOOT_LINE_LENGTH)
        blob[mkpayload.CMDLINE:mkpayload.SEG_TABLE] = cmd.ljust(mkpayload.BOOT_LINE_LENGTH, b'\0')
        with self.assertRaisesRegex(ValueError, '0118'):
            surya.validate_payload(blob)
        off = mkpayload.SEG_TABLE + 64
        blob[off:off + len(surya.USB_GUI_MARKER)] = surya.USB_GUI_MARKER
        self.assertEqual(surya.validate_payload(blob, target='phone')['stage'], 'apple-root')
        self.assertIn(b'sweetusb=3', cmd)
        self.assertIn(b'sweetlog=0', cmd)
        self.assertNotIn(b'suryabench', cmd)
        self.assertNotIn(b'suryaosm', cmd)
        self.assertIn('sweetusb=0', surya.APPLE_GUI_CMDLINE)
        for old, new in ((b'sweetusb=3', b'sweetusb=2'), (b'sweetlog=0', b'sweetlog=1'),
                         (b'suryaconsole=1', b'suryaconsole=0')):
            with self.assertRaises(ValueError):
                surya.validate_payload(blob.replace(old, new))

    def test_lab_requires_return_capable_kernel(self):
        for mode, line in enumerate((surya.APPLE_LAB_CMDLINE, surya.APPLE_CYCLE_CMDLINE), 1):
            blob = payload(apple=True)
            cmd = line.encode()
            self.assertLess(len(cmd), mkpayload.BOOT_LINE_LENGTH)
            self.assertIn(b'suryacycle=%d' % mode, cmd)
            self.assertNotIn(b'suryabench=', cmd)
            blob[mkpayload.CMDLINE:mkpayload.SEG_TABLE] = cmd.ljust(mkpayload.BOOT_LINE_LENGTH, b'\0')
            off = mkpayload.SEG_TABLE + 64
            for marker in (surya.USB_GUI_MARKER, surya.OBSERVE_MARKER):
                blob[off:off+len(marker)] = marker
                off += len(marker)
            with self.assertRaisesRegex(ValueError, '0122'):
                surya.validate_payload(blob, target='phone')
            blob[off:off+len(surya.LAB_MARKER)] = surya.LAB_MARKER
            with self.assertRaisesRegex(ValueError, '0123'):
                surya.validate_payload(blob, target='phone')
            off += len(surya.LAB_MARKER)
            blob[off:off+len(surya.PSHOLD_MARKER)] = surya.PSHOLD_MARKER
            self.assertEqual(surya.validate_payload(blob, target='phone')['stage'], 'apple-root')
            for bad in (cmd[:-1] + b'3', cmd.replace(b'sweetusb=3', b'sweetusb=0'),
                        cmd.replace(b'suryaosm=1', b'suryaosm=2')):
                with self.assertRaises(ValueError):
                    surya.validate_payload(blob.replace(cmd, bad), target='phone')

    def test_passive_observation_profile(self):
        blob = payload(apple=True)
        cmd = surya.APPLE_OBSERVE_CMDLINE.encode()
        self.assertLess(len(cmd), mkpayload.BOOT_LINE_LENGTH)
        blob[mkpayload.CMDLINE:mkpayload.SEG_TABLE] = cmd.ljust(mkpayload.BOOT_LINE_LENGTH, b'\0')
        off = mkpayload.SEG_TABLE + 64
        blob[off:off + len(surya.USB_GUI_MARKER)] = surya.USB_GUI_MARKER
        with self.assertRaisesRegex(ValueError, '0121'):
            surya.validate_payload(blob, target='phone')
        off += len(surya.USB_GUI_MARKER)
        blob[off:off + len(surya.OBSERVE_MARKER)] = surya.OBSERVE_MARKER
        self.assertEqual(surya.validate_payload(blob, target='phone')['stage'], 'apple-root')
        self.assertNotIn(b'suryabench', cmd)
        self.assertIn(b'suryaosm=1', cmd)
        for old, new in ((b'suryaosm=1', b'suryaosm=2'), (b'sweetlog=0', b'sweetlog=1'),
                         (b'suryaobserve=1', b'suryaobserve=0')):
            with self.assertRaises(ValueError):
                surya.validate_payload(blob.replace(old, new))

    def test_touch_diagnostic_enables_only_touch_and_visible_console(self):
        b = payload(apple=True)
        cmd = surya.APPLE_TOUCH_CMDLINE.encode()
        self.assertLess(len(cmd), mkpayload.BOOT_LINE_LENGTH)
        b[0x48:mkpayload.SEG_TABLE] = bytes(mkpayload.SEG_TABLE - 0x48)
        b[0x48:0x48 + len(cmd)] = cmd
        self.assertEqual(surya.validate_payload(b)['stage'], 'apple-root')
        self.assertIn(b'sweettouch=1', cmd)
        self.assertIn(b'sweetfb_noconsole=0', cmd)
        self.assertIn(b'suryatouchreport=1', cmd)
        self.assertNotIn('suryatouchreport', surya.APPLE_GUI_CMDLINE)
        for gated in (b'sweetusb=0', b'sweetbattery=0', b'sweetlog=0'):
            self.assertIn(gated, cmd)
        with self.assertRaises(ValueError):
            surya.validate_payload(b.replace(b'sweetusb=0', b'sweetusb=1'))

    def test_gui_profiles_enable_pmic_keys_only_with_touch(self):
        # patch 0094: the read-only PMIC key poller runs in the touch-enabled profiles
        for cmd in (surya.APPLE_GUI_CMDLINE, surya.APPLE_TOUCH_CMDLINE, surya.APPLE_GPU_PT_CMDLINE):
            self.assertIn('sweetkeys=1', cmd)
            self.assertIn('sweettouch=1', cmd)
        for cmd in (surya.CMDLINE, surya.APPLE_CMDLINE, surya.APPLE_DIAGNOSTIC_CMDLINE):
            self.assertIn('sweetkeys=0', cmd)
        self.assertIn('SURYA: PMIC key map matches live DT',
                      (ROOT / 'xnu/patches/0094-surya-pmic-keys.patch').read_text())
        # the SURYA storage path (patch 0088) never reached sweet_keys_init(); 0094 starts it, explicit sweetkeys=1 only
        patch = (ROOT / 'xnu/patches/0094-surya-pmic-keys.patch').read_text()
        self.assertIn('keys_enabled == 1', patch)
        self.assertIn('sweet_keys_init();', patch)

    def test_wled_readout_patch_is_read_only(self):
        # patch 0095 only reads the backlight's WLED registers; any write needs its own reviewed patch
        added = [l[1:] for l in (ROOT / 'xnu/patches/0095-surya-wled-readout.patch').read_text().splitlines()
                 if l.startswith('+') and not l.startswith('+++')]
        body = chr(10).join(added)
        self.assertIn('keys_read(apid', body)
        for forbidden in ('keys_write', '*(volatile uint32_t *)(keys_obs', 'keys_chnl'):
            self.assertNotIn(forbidden, body)

    def test_backlight_switch_writes_one_register_and_reads_back(self):
        # patch 0097: the only PMIC write is MOD_EN of the WLED control module, read back, after a probe
        text = (ROOT / 'xnu/patches/0097-surya-backlight-switch.patch').read_text()
        added = chr(10).join(l[1:] for l in text.splitlines() if l.startswith('+') and not l.startswith('+++'))
        self.assertIn('#define KEYS_WLED_MOD_EN    0x46u', added)
        self.assertIn('back != want', added)
        self.assertIn('keys_wled.broken = true', added)
        writes = [l for l in added.splitlines() if 'keys_wled_put(' in l and 'uint8_t reg' not in l]
        self.assertTrue(writes)
        for line in writes:
            self.assertIn('KEYS_WLED_MOD_EN', line)
        self.assertEqual(added.count('keys_wled.ready = true'), 1)
        self.assertIn('sweet_surya_backlight(off ? 0 : 1)', text)

    def test_tz_probe_only_asks_questions(self):
        # patch 0098: TrustZone is only asked "is this call available" and "is this image supported";
        # nothing that takes memory or changes state (init-image, auth-and-reset, mem-setup, shutdown) is ever the call itself
        text = (ROOT / 'xnu/patches/0098-surya-tz-probe.patch').read_text()
        added = chr(10).join(l[1:] for l in text.splitlines() if l.startswith('+') and not l.startswith('+++'))
        import re
        calls = re.findall(r'tz_call\(([^;]*?&answer)', added, re.S)
        self.assertGreaterEqual(len(calls), 5)
        for call in calls:
            self.assertTrue('TZ_IS_CALL_AVAILABLE' in call or 'TZ_PAS_IS_SUPPORTED' in call, call)
        for forbidden in ('TZ_PAS_MEM_SETUP', 'TZ_PAS_SHUTDOWN', 'how | TZ_PAS_INIT_IMAGE', 'how | TZ_PAS_AUTH_AND_RESET'):
            self.assertNotIn(forbidden, added)
        self.assertIn('x3 __asm__("x3") = 0', added)   # no memory address ever passed

    def test_gpu_table_profile_preserves_root_and_other_gates(self):
        b = payload(apple=True)
        cmd = surya.APPLE_GPU_PT_CMDLINE.encode()
        b[0x48:mkpayload.SEG_TABLE] = bytes(mkpayload.SEG_TABLE - 0x48)
        b[0x48:0x48 + len(cmd)] = cmd
        self.assertEqual(surya.validate_payload(b)['stage'], 'apple-root')
        self.assertIn(b'suryagpummu=1', cmd)
        self.assertNotIn('suryagpummu', surya.APPLE_GUI_CMDLINE)
        self.assertNotIn(b'suryatouchreport', cmd)
        self.assertIn(b'sweetusb=0', cmd)
        with self.assertRaises(ValueError):
            surya.validate_payload(b.replace(b'sweetusb=0', b'sweetusb=1'))

    def test_valid_ramdisk_payload(self):
        self.assertEqual(surya.validate_payload(payload())['board'], 'surya')

    def test_cpu_bench_never_selects_writable_storage(self):
        blob = payload()
        cmd = surya.CPU_BENCH_CMDLINE.encode()
        blob[mkpayload.CMDLINE:mkpayload.SEG_TABLE] = cmd.ljust(mkpayload.BOOT_LINE_LENGTH, b'\0')
        self.assertEqual(surya.validate_payload(blob)['stage'], 'ramdisk')
        for arg in (b'ufsrw', b'rootrw', b'sweetlog'):
            with self.subTest(arg=arg), self.assertRaises(ValueError):
                surya.validate_payload(blob.replace(arg + b'=0', arg + b'=1'))
        with self.assertRaises(ValueError):
            surya.validate_payload(blob.replace(b'sweetusb=3', b'sweetusb=2'))

    def test_isolate_cpu_clock_changes_from_other_benches(self):
        blob = payload()
        for profile in (surya.CPU_PROBE_CMDLINE, surya.GPU_BENCH_CMDLINE, surya.RADIO_BENCH_CMDLINE):
            self.assertIn('suryaosm=1', profile.split())
            self.assertNotIn('suryaosm=2', profile.split())
        cmd = surya.CPU_PROBE_CMDLINE.encode()
        blob[mkpayload.CMDLINE:mkpayload.SEG_TABLE] = cmd.ljust(mkpayload.BOOT_LINE_LENGTH, b'\0')
        self.assertEqual(surya.validate_payload(blob)['stage'], 'ramdisk')
        with self.assertRaises(ValueError):
            surya.validate_payload(blob.replace(b'ufsrw=0', b'ufsrw=1'))

    def test_gpu_bench_needs_pinned_firmware_and_ram_root(self):
        cmd = surya.GPU_BENCH_CMDLINE.encode()
        for apple, error in ((False, 'GMU'), (True, 'command line')):
            with self.subTest(apple=apple):
                blob = payload(apple)
                blob[mkpayload.CMDLINE:mkpayload.SEG_TABLE] = cmd.ljust(mkpayload.BOOT_LINE_LENGTH, b'\0')
                with self.assertRaisesRegex(ValueError, error):
                    surya.validate_payload(blob)

    def test_osm_gui_excludes_bench_reset_and_serial(self):
        blob = payload(apple=True)
        cmd = surya.APPLE_OSM_CMDLINE.encode()
        blob[mkpayload.CMDLINE:mkpayload.SEG_TABLE] = cmd.ljust(mkpayload.BOOT_LINE_LENGTH, b'\0')
        self.assertEqual(surya.validate_payload(blob)['stage'], 'apple-root')
        self.assertNotIn(b'suryabench', cmd)
        with self.assertRaises(ValueError):
            surya.validate_payload(blob.replace(b'sweetusb=0', b'sweetusb=3'))

    def test_truncated_header_and_segment_table(self):
        b = payload()
        for length in (0, 8, mkpayload.SEG_TABLE - 1, mkpayload.SEG_TABLE + 32):
            with self.subTest(length=length), self.assertRaises(ValueError):
                surya.validate_payload(b[:length])

    def test_writable_command_line_rejected(self):
        b = payload()
        start = b.index(b'ufsrw=0')
        b[start:start + 7] = b'ufsrw=1'
        with self.assertRaisesRegex(ValueError, 'command line'):
            surya.validate_payload(b)

    def test_wrong_board_rejected(self):
        b = payload().replace(b'xiaomi,surya', b'xiaomi,sweet')
        with self.assertRaisesRegex(ValueError, 'not for surya'):
            surya.validate_payload(b)

    def test_outside_ram_entry_and_overlapping_segments(self):
        for offset, value in [(0x18, 0), (mkpayload.SEG_TABLE, 0xfffffe0107000000),
                              (mkpayload.SEG_TABLE + 32, 0xfffffe0007000000),
                              (mkpayload.SEG_TABLE + 16, 0), (0x20, 1 << 63)]:
            b = payload()
            struct.pack_into('<Q', b, offset, value)
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                surya.validate_payload(b)

    def test_sweet_panic_region_is_not_inherited(self):
        tree = surya.build(0x100000000, 0x20000000, seed=b'0' * 64)
        self.assertNotIn(b'pram\0', [props(n)['name'] for n in tree.children])
        self.assertNotIn('embedded-panic-log-size', [k for k, f, v in surya.child(tree, 'chosen').props])

    def test_smp_cpu_count_matches_cmdline(self):
        for n in (1, 6, 8):
            tree = surya.build(0x100000000, 0x20000000, seed=b'0' * 64, cpus=n)
            self.assertEqual(len(surya.child(tree, 'cpus').children), n)
        with self.assertRaises(ValueError):
            surya.build(0x100000000, 0x20000000, seed=b'0' * 64, cpus=9)
        self.assertIn('cpus=6', surya.with_cpus(surya.CMDLINE, 6))
        self.assertEqual(surya.with_cpus(surya.CMDLINE, 1), surya.CMDLINE)

    def test_upstream_sweet_still_selects_sweet(self):
        root = mkadt.build(seed=b'0' * 64, product_path=None)
        self.assertIn(b'xiaomi,sweet', props(root)['compatible'].split(b'\0'))
        self.assertEqual(len(surya.child(root, 'cpus').children), 8)


if __name__ == '__main__':
    unittest.main()
