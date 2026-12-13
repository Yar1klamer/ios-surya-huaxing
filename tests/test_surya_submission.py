"""Compile the applied G3 driver against a host register model, without an XNU checkout."""
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SMMU = ROOT / 'graphics/vendor/unixnu/ArmSmmu4K'


class SubmissionTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('git') and shutil.which('cc'), 'git and host compiler required')
    def test_driver_on_model(self):
        patches = [p for p in sorted((ROOT / 'xnu/patches').glob('*.patch'))
                   if b'+++ b/bsd/dev/surya_gpu_core.' in p.read_bytes()]
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(['git', 'apply', '--include=bsd/dev/surya_gpu_core.*', *patches],
                           cwd=tmp, check=True)
            dev = Path(tmp) / 'bsd/dev'
            source = (dev / 'surya_gpu_core.c').read_text(encoding='utf-8')
            # Use the driver's own ring setup, tables, fault handling and completion.
            # The host provides register I/O and the power-on state after stage 1.
            stage = source[source.index('#define G3_IOVA'):source.rindex('#endif')]
            stage = re.sub(r'__asm__ volatile\("[^"]*".*?\);', '(void)0;', stage)
            (dev / 'stage.inc').write_text(stage, encoding='utf-8')
            exe = Path(tmp) / 'submit.exe'
            subprocess.run(['cc', '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror',
                            '-I', dev, '-I', SMMU, ROOT / 'tests/surya_submission.c',
                            SMMU / 'ArmSmmu4K.c', SMMU / 'ArmSmmu4KContext.c',
                            SMMU / 'ArmSmmu4KProgram.c', '-o', exe], check=True)
            result = subprocess.run([exe], capture_output=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
            self.assertIn(b'PASS', result.stdout)
