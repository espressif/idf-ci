# SPDX-FileCopyrightText: 2025-2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0
import os
import shutil
import tempfile
import typing as t
from pathlib import Path

import pytest
from click.testing import CliRunner

_FAKE_IDF_PATH: t.Optional[str] = None


def pytest_configure() -> None:
    global _FAKE_IDF_PATH
    if os.getenv('IDF_PATH'):
        return

    fake_idf = tempfile.mkdtemp(prefix='idf-ci-fake-idf-')
    constants = Path(fake_idf) / 'tools' / 'idf_py_actions' / 'constants.py'
    constants.parent.mkdir(parents=True, exist_ok=True)
    constants.write_text(
        "SUPPORTED_TARGETS = ['esp32', 'esp32s2', 'esp32c3', 'esp32s3', 'esp32c2', 'esp32c6', 'esp32h2', 'esp32p4']\n"
        "PREVIEW_TARGETS = ['linux', 'esp32c5', 'esp32c61', 'esp32h21']\n",
        encoding='utf-8',
    )
    os.environ['IDF_PATH'] = fake_idf
    _FAKE_IDF_PATH = fake_idf


def pytest_unconfigure() -> None:
    global _FAKE_IDF_PATH
    if _FAKE_IDF_PATH is None:
        return

    if os.environ.get('IDF_PATH') == _FAKE_IDF_PATH:
        os.environ.pop('IDF_PATH', None)
    shutil.rmtree(_FAKE_IDF_PATH, ignore_errors=True)
    _FAKE_IDF_PATH = None


@pytest.fixture
def runner():
    return CliRunner()


@pytest.fixture
def tmp_dir(tmp_path: Path) -> str:
    return str(tmp_path)


@pytest.fixture(autouse=True)
def reset_settings(tmp_path):
    from idf_ci.settings import CiSettings, _ci_settings_context

    _ci_settings_context.set(None)
    CiSettings.CONFIG_FILE_PATH = None
    CiSettings.CLI_OVERRIDES = {}

    curdir = os.getcwd()
    os.chdir(tmp_path)

    yield

    os.chdir(curdir)


def create_project(name: str, folder: Path) -> Path:
    p = folder / name
    p.mkdir(parents=True, exist_ok=True)
    (p / 'main').mkdir(parents=True, exist_ok=True)

    with open(p / 'CMakeLists.txt', 'w') as fw:
        fw.write(
            f"""cmake_minimum_required(VERSION 3.16)
include($ENV{{IDF_PATH}}/tools/cmake/project.cmake)
project({name})
"""
        )

    with open(p / 'main' / 'CMakeLists.txt', 'w') as fw:
        fw.write(
            f"""idf_component_register(SRCS "{name}.c"
INCLUDE_DIRS ".")
"""
        )

    with open(p / 'main' / f'{name}.c', 'w') as fw:
        fw.write(
            """#include <stdio.h>
void app_main(void) {}
"""
        )

    return p
