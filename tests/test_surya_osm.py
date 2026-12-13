"""Replay the XNU vote code on memory backed by a synthetic OSM frequency table."""
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
console = runpy.run_path(str(ROOT / 'tools/surya-console.py'))


class ClockVotes(unittest.TestCase):
    @unittest.skipUnless(shutil.which('git') and shutil.which('cc'), 'git and host compiler required')
    def test_vote_registers_and_console(self):
        patches = [p for p in sorted((ROOT / 'xnu/patches').glob('*.patch'))
                   if b'+++ b/bsd/dev/surya_osm.' in p.read_bytes()]
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(['git', 'apply', '--include=bsd/dev/surya_osm.*', *patches],
                           cwd=tmp, check=True)
            dev = Path(tmp) / 'bsd/dev'
            src = (dev / 'surya_osm.c').read_text(encoding='utf-8')
            fn = src[src.index('static void\nosm_cluster('):src.index('\nvoid\nsurya_osm_start(')]
            fn = fn.replace('__asm__ volatile("dsb sy" ::: "memory");', '(void)0;')
            (dev / 'vote.inc').write_text(fn, encoding='utf-8')
            exe = Path(tmp) / 'votes.exe'
            subprocess.run(['cc', '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror',
                            '-I', dev, ROOT / 'tests/surya_votes.c', '-o', exe], check=True)
            result = subprocess.run([exe], capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
            _, marker, log = result.stdout.replace(b'\r\n', b'\n').partition(b'BEGIN\n')
            self.assertTrue(marker)
            self.assertIsNone(console['check_votes'](log, 8))
