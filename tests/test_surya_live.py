"""Build and run the actual RTC sample and framebuffer deadline code on a host."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def additions(name):
    patch, = (ROOT / 'xnu/patches').glob(name + '-*.patch')
    return '\n'.join(row[1:] for row in patch.read_text(encoding='utf-8').splitlines()
                     if row.startswith('+') and not row.startswith('+++'))


class LiveTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('cc'), 'host compiler required')
    def test_rtc_vsync(self):
        rtc = additions('0119')
        sample = rtc[rtc.index('static bool\nsurya_rtc_sample'):rtc.index('static void\nsurya_rtc_init')]
        timing = additions('0120')
        start = timing.index('static uint64_t\nsurya_next_vsync')
        pace = timing[start:timing.index('\n}', start) + 2]
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / 'live.c'
            exe = Path(tmp) / 'live.exe'
            src.write_text(r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
static uint32_t counter;
static unsigned reads, rollover, disabled, fail;
static bool keys_read(uint16_t apid, uint16_t addr, uint8_t *out) {
    assert(apid == 15);
    if (addr == 0x6046) { *out = disabled ? 0 : 128; return true; }
    assert(addr >= 0x6048 && addr <= 0x604b);
    ++reads;
    if (fail == reads) return false;
    *out = (uint8_t)(counter >> (8 * (addr - 0x6048)));
    if (rollover == reads || rollover == 99) ++counter;
    return true;
}
''' + sample + '\n' + pace + r'''
int main(void) {
    uint32_t seconds = 123;
    counter = 0;
    assert(!surya_rtc_sample(15, &seconds) && seconds == 123);
    counter = UINT32_MAX;
    assert(!surya_rtc_sample(15, &seconds) && seconds == 123);
    counter = 0x68ffffffu; reads = 0; rollover = 1;
    assert(surya_rtc_sample(15, &seconds) && seconds == 0x69000000u && reads == 10);
    disabled = 1; reads = 0;
    assert(!surya_rtc_sample(15, &seconds) && !reads);
    disabled = 0; rollover = 99;
    assert(!surya_rtc_sample(15, &seconds) && reads == 15);
    for (fail = 1; fail <= 5; ++fail) {
        reads = rollover = 0;
        assert(!surya_rtc_sample(15, &seconds) && seconds == 0x69000000u);
    }
    uint64_t d = 100;
    for (unsigned i = 0; i < 1000; ++i) {
        assert(surya_next_vsync(&d, d + 6, 10) == 1);
        assert(d == 110 + 10 * i);
    }
    assert(surya_next_vsync(&d, 10110, 10) == 2 && d == 10120);
    assert(surya_next_vsync(&d, 10156, 10) == 4 && d == 10160);
    return 0;
}
''', encoding='utf-8')
            subprocess.run(['cc', '-std=c11', '-Wall', '-Wextra', '-Werror', src, '-o', exe], check=True)
            subprocess.run([exe], check=True, timeout=5)
