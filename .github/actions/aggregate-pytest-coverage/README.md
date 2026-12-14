# Aggregate pytest coverage

1. In each test job, set `COVERAGE_FILE: coverage-data-<shard>` when running pytest with coverage. Upload that file at the root of a unique `test-results-<shard>` artifact, even if the tests fail. Keep the job's coverage and JUnit XML for per-job reporting.
2. In a Linux job in the **same test workflow**, depend on all contributing jobs and check out the same sources. Run the aggregate job after failures too, but skip it if the workflow is cancelled. Give it only `contents: read`.
3. Set `shards` to an ordered multiline list of `shard-id: Display Title` entries. Configure `[tool.coverage.paths]` in the caller's Coverage.py configuration to map checkout and installed paths on all runners to source files in the aggregation checkout. Use the same line/branch measurement mode everywhere; collector versions can differ.
4. In the PR commenter, call `espressif/idf-ci/.github/workflows/reusable-pr-test-report.yml@main` from a `workflow_run` trigger. It reads `test-results-coverage-summary/report-manifest.json` from that exact workflow run, renders `coverage-total.xml` as `Total` or `Partial` per the manifest, and appends each shard's coverage and JUnit XML in the declared order.

```yaml
  aggregate-coverage:
    name: Aggregate coverage
    if: ${{ !cancelled() }}
    needs: [test-linux, test-windows]
    permissions:
      contents: read
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
        with:
          persist-credentials: false
      - uses: espressif/idf-ci/.github/actions/aggregate-pytest-coverage@main
        with:
          shards: |
            linux-3.15: Linux 3.15
            windows-3.7: Windows 3.7
```

The `coverage-config` input defaults to `pyproject.toml`. Do not run this action in the write-enabled PR commenter: it processes the caller's sources and coverage configuration.
