# SPDX-FileCopyrightText: 2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

from coverage import Coverage, CoverageData, CoverageException

SHARD_ID_RE = re.compile(r'^[a-zA-Z0-9._-]+$')
TITLE_RE = re.compile(r'^[A-Za-z0-9 .()/_+-]{1,64}$')


def parse_shards(shards_spec: str, expected_shards: str) -> list[dict[str, str]]:
    entries: list[dict[str, str]] = []
    seen: set[str] = set()

    if shards_spec.strip():
        raw_items = [line.strip() for line in shards_spec.splitlines() if line.strip()]
    else:
        raw_items = expected_shards.split()

    for raw in raw_items:
        if ':' in raw:
            shard_part, title_part = raw.split(':', 1)
            shard_id = shard_part.strip().removeprefix('test-results-')
            title = title_part.strip()
        else:
            shard_id = raw.strip().removeprefix('test-results-')
            title = shard_id

        if not shard_id or shard_id == 'coverage-summary' or not SHARD_ID_RE.fullmatch(shard_id):
            raise ValueError(f'invalid shard id: {raw!r}')
        if shard_id in seen:
            raise ValueError(f'duplicate shard id: {shard_id!r}')
        if not TITLE_RE.fullmatch(title):
            raise ValueError(f'invalid title for shard {shard_id!r}: {title!r}')

        seen.add(shard_id)
        entries.append({'id': shard_id, 'title': title})

    if not entries:
        raise ValueError('expected at least one shard')
    return entries


def main() -> None:
    parser = argparse.ArgumentParser(description='Combine pytest coverage artifacts from the same workflow run.')
    parser.add_argument('artifacts', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('config')
    parser.add_argument('--shards', default='')
    parser.add_argument('--expected-shards', default='')
    args = parser.parse_args()

    try:
        entries = parse_shards(args.shards, args.expected_shards)
    except ValueError as error:
        parser.error(str(error))

    files: list[str] = []
    for entry in entries:
        shard_id = entry['id']
        artifact_name = f'test-results-{shard_id}'
        name = f'coverage-data-{shard_id}'
        data_file = args.artifacts / artifact_name / name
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
                print(f'{artifact_name}: {error}')
        print(f'{artifact_name}: missing usable coverage data')

    args.output.mkdir(parents=True, exist_ok=True)
    summary: str | None = None
    if files:
        cov = Coverage(config_file=args.config, data_file=str(args.output / '.coverage'), messages=True)
        cov.combine(data_paths=files, strict=True, keep=True)
        cov.xml_report(outfile=str(args.output / 'coverage-total.xml'))
        summary = 'Total' if len(files) == len(entries) else 'Partial'

    manifest = {
        'summary': summary,
        'shards': entries,
    }
    (args.output / 'report-manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')


if __name__ == '__main__':
    main()
