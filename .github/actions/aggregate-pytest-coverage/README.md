# Aggregate pytest coverage

1. In each test job, set `COVERAGE_FILE: coverage-data-<shard>` when running pytest with coverage. Upload that file at the root of a unique `test-results-<shard>` artifact, even if the tests fail. Keep the job's coverage and JUnit XML for per-job reporting.
2. In a Linux job in the **same test workflow**, depend on all contributing jobs and check out the same sources. Run the aggregate job after failures too, but skip it if the workflow is cancelled. Give it only `contents: read`.
3. Set `expected-shards` to the artifact names for this run. Configure `[tool.coverage.paths]` in the caller's Coverage.py configuration to map checkout and installed paths on all runners to source files in the aggregation checkout. Use the same line/branch measurement mode everywhere; collector versions can differ.
4. In the PR commenter, read `test-results-coverage-summary` from that exact workflow run. Display `coverage-total.xml` as `Total` only if `complete.txt` is present; otherwise label it `Partial`. No usable data produces no summary. Keep JUnit statistics per job, rather than counting a test once per matrix entry in the total.

```yaml
  aggregate-coverage:
    if: ${{ !cancelled() }}
    needs: [linux, windows]
    permissions:
      contents: read
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
        with:
          persist-credentials: false
      - uses: espressif/idf-ci/.github/actions/aggregate-pytest-coverage@main
        with:
          expected-shards: test-results-linux test-results-windows
```

The `coverage-config` input defaults to `pyproject.toml`. Do not run this action in the write-enabled PR commenter: it processes the caller's sources and coverage configuration.
