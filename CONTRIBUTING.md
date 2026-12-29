# Contributing to idf-ci

Thanks for your interest in improving `idf-ci`.

This guide is intentionally short. For detailed usage, see the main `README.md` and the documentation in `docs/`.

## Supported ESP-IDF Versions

The following table shows the supported ESP-IDF versions and the corresponding Python versions.

| ESP-IDF Version | ESP-IDF Version EOL | ESP-IDF Minimum Python Version | idf-build-apps Releases | pytest-embedded Releases |
| --------------- | ------------------- | ------------------------------ | ----------------------- | ------------------------ |
| 5.2             | 2026.08.16          | 3.8                            | 2.x                     | 1.x                      |
| 5.3             | 2027.01.25          | 3.8                            | 2.x                     | 1.x                      |
| 5.4             | 2027.07.05          | 3.8                            | 2.x                     | 1.x                      |
| 5.5             | 2028.01.21          | 3.9                            | 2.x                     | 1.x                      |
| 6.0             | N/A                 | 3.10                           | 3.x                     | 2.x                      |
| 6.1 (master)    | N/A                 | 3.10                           | 3.x                     | 2.x                      |

To ensure all features work across supported ESP-IDF releases and CI runners, check `requires-python` in `pyproject.toml` and the matrix in `.github/workflows/test-python.yml` for the currently enforced minimum Python version (currently 3.7+).

## Set Up the Dev Environment

```
uv venv --python 3.10
uv pip install -e '.[test,dev]'
. ./.venv/bin/activate
```

## Run Tests

```
pytest
```

The S3 artifact tests in `tests/test_artifacts.py` require a local RustFS instance (`docker compose up -d`). Run offline non-S3 tests with `pytest -k 'not TestUploadDownloadArtifacts'`.

## Build Docs

```
sphinx-build docs/en docs/en/_build
```

For macOS users, you may open the built docs with:

```
open docs/en/_build/index.html
```

For Linux users, you may open the built docs with:

```
google-chrome docs/en/_build/index.html
```

or

```
firefox docs/en/_build/index.html
```
