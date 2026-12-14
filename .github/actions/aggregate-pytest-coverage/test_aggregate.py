# SPDX-FileCopyrightText: 2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0

import json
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
        self.add_shard('windows-3.7', r'D:\a\repo\repo\demo\calc.py', {1, 2, 3})

    def add_shard(self, name, filename, lines):
        data_file = self.inputs / f'test-results-{name}' / f'coverage-data-{name}'
        data_file.parent.mkdir(parents=True)
        data = CoverageData(basename=str(data_file))
        data.add_lines({filename: lines})
        data.write()

    def aggregate(self, shards='linux-3.15: Linux 3.15\nwindows-3.7: Windows 3.7', expected_shards=''):
        result = subprocess.run(
            [
                sys.executable,
                '-P',
                str(ACTION),
                str(self.inputs),
                str(self.output),
                'pyproject.toml',
                '--shards',
                shards,
                '--expected-shards',
                expected_shards,
            ],
            cwd=self.root,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def test_combines_coverage_from_windows_and_linux(self):
        self.add_shard('linux-3.15', '/home/runner/work/repo/repo/demo/calc.py', {1, 2, 4})
        self.aggregate()
        xml = ET.parse(self.output / 'coverage-total.xml').getroot()
        self.assertEqual([node.get('filename') for node in xml.findall('.//class')], ['demo/calc.py'])
        self.assertEqual((xml.get('lines-covered'), xml.get('lines-valid')), ('4', '4'))
        manifest = json.loads((self.output / 'report-manifest.json').read_text())
        self.assertEqual(
            manifest,
            {
                'summary': 'Total',
                'shards': [
                    {'id': 'linux-3.15', 'title': 'Linux 3.15'},
                    {'id': 'windows-3.7', 'title': 'Windows 3.7'},
                ],
            },
        )

    def test_publishes_partial_coverage_when_a_shard_is_missing_or_invalid(self):
        windows = self.inputs / 'test-results-windows-3.7' / 'coverage-data-windows-3.7'
        windows.rename(self.inputs / windows.name)
        windows.parent.rmdir()
        broken = self.inputs / 'test-results-linux-3.15' / 'coverage-data-linux-3.15'
        for invalid in (False, True):
            with self.subTest(invalid=invalid):
                if invalid:
                    windows.parent.mkdir()
                    (self.inputs / windows.name).rename(windows)
                    broken.parent.mkdir()
                    broken.write_text('not coverage data')
                self.assertIn('test-results-linux-3.15: missing usable coverage data', self.aggregate())
                xml = ET.parse(self.output / 'coverage-total.xml').getroot()
                self.assertEqual((xml.get('lines-covered'), xml.get('lines-valid')), ('3', '4'))
                manifest = json.loads((self.output / 'report-manifest.json').read_text())
                self.assertEqual(manifest['summary'], 'Partial')

    def test_writes_manifest_without_summary_when_no_raw_coverage_exists(self):
        (self.inputs / 'test-results-windows-3.7' / 'coverage-data-windows-3.7').unlink()
        self.aggregate()
        self.assertFalse((self.output / 'coverage-total.xml').exists())
        manifest = json.loads((self.output / 'report-manifest.json').read_text())
        self.assertEqual(
            manifest,
            {
                'summary': None,
                'shards': [
                    {'id': 'linux-3.15', 'title': 'Linux 3.15'},
                    {'id': 'windows-3.7', 'title': 'Windows 3.7'},
                ],
            },
        )

    def test_accepts_legacy_expected_shards_and_rejects_unsafe_titles(self):
        self.add_shard('linux-3.15', '/home/runner/work/repo/repo/demo/calc.py', {1, 2, 4})
        self.aggregate(shards='', expected_shards='test-results-linux-3.15 test-results-windows-3.7')
        manifest = json.loads((self.output / 'report-manifest.json').read_text())
        self.assertEqual(
            manifest['shards'],
            [
                {'id': 'linux-3.15', 'title': 'linux-3.15'},
                {'id': 'windows-3.7', 'title': 'windows-3.7'},
            ],
        )

        bad = subprocess.run(
            [
                sys.executable,
                '-P',
                str(ACTION),
                str(self.inputs),
                str(self.output),
                'pyproject.toml',
                '--shards',
                'linux-3.15: Bad, Title',
            ],
            cwd=self.root,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(bad.returncode, 0)
