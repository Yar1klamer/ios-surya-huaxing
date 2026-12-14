"""Replay the actual boot-reason mask and CDC state machine on the host."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class LabKernelTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which('cc'), 'host compiler required')
    def test_pshold_configuration_and_faults(self):
        source = (ROOT / 'xnu/patches/0123-surya-pshold-restart.patch').read_text(encoding='utf-8')
        added = '\n'.join(line[1:] for line in source.splitlines()
                          if line.startswith(('+', ' ')) and not line.startswith('+++'))
        code = added[added.index('static bool\nlab_put('):added.index('bool\nsurya_pon_restart(vm_offset_t pshold)\n{')]
        c = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
static unsigned lab_pon = 200, lab_chnl = 9, step, fail, nwrite, settle;
static uint8_t reg[256];
static void delay(unsigned us) { assert(us >= 500); settle++; }
static bool keys_read_unlocked(unsigned apid, unsigned addr, uint8_t *out) {
    assert(apid == 200 && (addr == 0x85a || addr == 0x85b || addr == 0x88f));
    if (++step == fail) return false;
    *out = reg[addr & 255]; return true;
}
static bool keys_put_locked(unsigned channel, unsigned addr, uint8_t val) {
    assert(channel == 9 && (addr == 0x5a || addr == 0x5b || addr == 0x8f));
    if (++step == fail) return false;
    if (addr == 0x5a) assert(!(reg[0x5b] & 128) && settle);
    if (addr == 0x5b) settle = 0;
    nwrite++; reg[addr] = val; return true;
}
''' + code + r'''
int main(void) {
    assert(!lab_put(0x10, 0) && !step);
    for (unsigned i = 0; i < 256; i++) {
        reg[0x5a] = i; reg[0x5b] = i ^ 0x80; reg[0x8f] = i;
        assert(lab_hard_reset());
        assert(reg[0x5a] == ((i & 240) | 7));
        assert(reg[0x5b] == (i | 128) && reg[0x8f] == (4 | (i & 1)));
        nwrite = 0; assert(lab_hard_reset() && !nwrite);
    }
    for (fail = 1; fail <= 11; fail++) {
        step = 0; reg[0x5a] = 0xb4; reg[0x5b] = 0x81; reg[0x8f] = 1;
        assert(!lab_hard_reset());
        assert(reg[0x5a] == 0xb4 && reg[0x5b] == 0x81 && reg[0x8f] == 1);
    }
    return 0;
}
'''
        with tempfile.TemporaryDirectory() as tmp:
            src, exe = Path(tmp) / 'pon.c', Path(tmp) / 'pon.exe'
            src.write_text(c, encoding='utf-8')
            subprocess.run(['cc', '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror', src,
                            '-o', exe], check=True)
            subprocess.run([exe], check=True, timeout=5)

    @unittest.skipUnless(shutil.which('cc'), 'host compiler required')
    def test_pon_and_line_coding(self):
        source = (ROOT / 'xnu/patches/0122-surya-fastboot-cycle.patch').read_text(encoding='utf-8')
        added = '\n'.join(line[1:] for line in source.splitlines()
                          if line.startswith(('+', ' ')) and not line.startswith('+++'))

        def function(header):
            pos = added.index(header)
            return added[pos:added.index('\n}', pos) + 2] + '\n'

        c = r'''
#include <assert.h>
#include <stdint.h>
#include <stdbool.h>
#include <string.h>
static unsigned lab_step, requests, writes;
static uint64_t lab_until, tick;
static struct { bool configured, dtr; } ud;
static uint8_t ud_coding[7] = {0,0,0,0,0,0,8};
static uint64_t mach_absolute_time(void) { return tick; }
#define NSEC_PER_SEC 1000000000
static void clock_interval_to_deadline(int n, int scale, uint64_t *d) {
    assert(scale == NSEC_PER_SEC); *d = tick + n;
}
static void surya_lab_request(void) { requests++; }
static unsigned lab_pon = 200, lab_chnl = 9, keys_spmi_lock;
static uint8_t reg;
static bool allowed, fail_write, fail_read, wrong_readback;
static bool lab_pon_matches(void) { return allowed; }
static void lck_mtx_lock(unsigned *p) { assert(!*p); *p = 1; }
static void lck_mtx_unlock(unsigned *p) { assert(*p); *p = 0; }
static bool keys_read_unlocked(unsigned apid, unsigned addr, uint8_t *out) {
    assert(keys_spmi_lock && apid == 200 && addr == 0x88f);
    *out = reg ^ ((writes && wrong_readback) ? 2 : 0);
    return !fail_read;
}
static bool keys_put_locked(unsigned channel, unsigned addr, uint8_t val) {
    assert(keys_spmi_lock && channel == 9 && addr == 0x8f);
    writes++;
    if (fail_write) return false;
    reg = val; return true;
}
''' + function('static void\nud_lab_coding(void)') + function('bool\nsurya_pon_bootloader(void)') + r'''
static void rate(uint32_t r) { memcpy(ud_coding, &r, 4); ud_lab_coding(); }
static void trigger(void) { rate(19200); rate(38400); rate(57600); rate(115200); }
int main(void) {
    assert(!surya_pon_bootloader() && !writes);
    allowed = true;
    for (unsigned i = 0; i < 256; ++i) {
        reg = (uint8_t)i; writes = 0;
        assert(surya_pon_bootloader());
        assert(reg == (4 | (i & 1)) && writes == (reg != i) && !keys_spmi_lock);
    }
    reg = 0; writes = 0; fail_read = true;
    assert(!surya_pon_bootloader() && !writes);
    fail_read = false; fail_write = true;
    assert(!surya_pon_bootloader() && !reg && !keys_spmi_lock);
    fail_write = false; wrong_readback = true;
    assert(!surya_pon_bootloader() && !keys_spmi_lock);
    trigger(); assert(!requests);
    ud.configured = true; trigger(); assert(!requests);
    ud.dtr = true;
    rate(115200); rate(57600); rate(115200); assert(!requests);
    rate(19200); tick += 4; rate(38400); rate(57600); rate(115200); assert(!requests);
    ud_coding[6] = 7; trigger(); assert(!requests);
    ud_coding[6] = 8; trigger(); assert(requests == 1 && !lab_step);
    rate(115200); assert(requests == 1);
    return 0;
}
'''
        with tempfile.TemporaryDirectory() as tmp:
            src, exe = Path(tmp) / 'lab.c', Path(tmp) / 'lab.exe'
            src.write_text(c, encoding='utf-8')
            subprocess.run(['cc', '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror', src,
                            '-o', exe], check=True)
            subprocess.run([exe], check=True, timeout=5)
