"""Default pooling must include small studies without weakening other filters."""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

class CaseFilterTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node is required for the table renderer')
    def test_default_selection_and_case_editing(self):
        result = subprocess.run(['node', 'tests/minimum_case_filter_runtime.cjs'],
                                cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

if __name__ == '__main__':
    unittest.main()
