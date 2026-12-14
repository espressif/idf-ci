# SPDX-FileCopyrightText: 2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0

import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from coverage import CoverageData

ACTION = Path(__file__).with_name('aggregate.py').resolve()


class AggregateCoverageTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.output = self.root / 'summary'
        self.inputs = self.root / 'artifacts'
        (self.root / 'demo').mkdir()
        (self.root / 'demo/calc.py').write_text('def run(flag):\n    if flag:\n        return 1\n    return 0\n')
        (self.root / 'pyproject.toml').write_text('[tool.coverage.paths]\ndemo = ["demo/", "**/demo/"]\n')
        self.add_shard('windows', r'D:\a\repo\repo\demo\calc.py', {1, 2, 3})

    def add_shard(self, name, filename, lines):
        data_file = self.inputs / f'test-results-{name}' / f'coverage-data-{name}'
        data_file.parent.mkdir(parents=True)
        data = CoverageData(basename=str(data_file))
        data.add_lines({filename: lines})
        data.write()

    def aggregate(self):
        result = subprocess.run(
            [
                sys.executable,
                '-P',
                str(ACTION),
                str(self.inputs),
                str(self.output),
                'pyproject.toml',
                'test-results-windows test-results-linux',
            ],
            cwd=self.root,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def test_combines_coverage_from_windows_and_linux(self):
        self.add_shard('linux', '/home/runner/work/repo/repo/demo/calc.py', {1, 2, 4})
        self.aggregate()
        xml = ET.parse(self.output / 'coverage-total.xml').getroot()
        self.assertEqual([node.get('filename') for node in xml.findall('.//class')], ['demo/calc.py'])
        self.assertEqual((xml.get('lines-covered'), xml.get('lines-valid')), ('4', '4'))
        self.assertTrue((self.output / 'complete.txt').is_file())

    def test_publishes_partial_coverage_when_a_shard_is_missing_or_invalid(self):
        windows = self.inputs / 'test-results-windows' / 'coverage-data-windows'
        windows.rename(self.inputs / windows.name)
        windows.parent.rmdir()
        broken = self.inputs / 'test-results-linux' / 'coverage-data-linux'
        for invalid in (False, True):
            with self.subTest(invalid=invalid):
                if invalid:
                    windows.parent.mkdir()
                    (self.inputs / windows.name).rename(windows)
                    broken.parent.mkdir()
                    broken.write_text('not coverage data')
                self.assertIn('test-results-linux: missing usable coverage data', self.aggregate())
                xml = ET.parse(self.output / 'coverage-total.xml').getroot()
                self.assertEqual((xml.get('lines-covered'), xml.get('lines-valid')), ('3', '4'))
                self.assertFalse((self.output / 'complete.txt').exists())
