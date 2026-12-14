# SPDX-FileCopyrightText: 2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0

import argparse
import re
from pathlib import Path

from coverage import Coverage, CoverageData, CoverageException


def main():
    parser = argparse.ArgumentParser(description='Combine pytest coverage artifacts from the same workflow run.')
    parser.add_argument('artifacts', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('config')
    parser.add_argument('shards')
    args = parser.parse_args()
    shards = args.shards.split()
    if (
        not shards
        or len(shards) != len(set(shards))
        or any(not re.fullmatch(r'test-results-[\w.-]+', shard) for shard in shards)
    ):
        parser.error('expected unique test-results-* artifact names')

    files = []
    for shard in shards:
        name = f'coverage-data-{shard.removeprefix("test-results-")}'
        data_file = args.artifacts / shard / name
        if not data_file.is_file():
            # download-artifact unwraps the directory when only one artifact matches.
            data_file = args.artifacts / name
        if data_file.is_file():
            try:
                data = CoverageData(basename=str(data_file))
                data.read()
                if data.measured_files():
                    files.append(str(data_file))
                    continue
            except CoverageException as error:
                print(f'{shard}: {error}')
        print(f'{shard}: missing usable coverage data')

    if not files:
        return

    args.output.mkdir(parents=True, exist_ok=True)
    cov = Coverage(config_file=args.config, data_file=str(args.output / '.coverage'), messages=True)
    cov.combine(data_paths=files, strict=True, keep=True)
    cov.xml_report(outfile=str(args.output / 'coverage-total.xml'))
    if len(files) == len(shards):
        (args.output / 'complete.txt').write_text('complete\n')


if __name__ == '__main__':
    main()
