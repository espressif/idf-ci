# SPDX-FileCopyrightText: 2025-2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0

import io
import logging
import os.path
import sys
import typing as t
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest
from idf_build_apps.log import get_rich_log_handler
from rich.console import Console

from idf_ci._compat import UNDEF, UndefinedOr, is_undefined
from idf_ci.envs import get_env_vars
from idf_ci.settings import get_ci_settings

from ..utils import remove_subfolders
from .models import PytestCase
from .plugin import IdfPytestPlugin

logger = logging.getLogger(__name__)


class _CollectionLogFilter(logging.Filter):
    def __init__(self) -> None:
        super().__init__()
        self._seen: t.Set[t.Tuple[str, int, str]] = set()

    def filter(self, record: logging.LogRecord) -> bool:
        diagnostic = getattr(record, 'collection_key', None)
        if diagnostic is None:
            return True

        key = (record.name, record.levelno, diagnostic)
        if key in self._seen:
            return False
        self._seen.add(key)
        return True


class _CollectionPlugin(IdfPytestPlugin):
    @pytest.hookimpl(wrapper=True, trylast=True)
    def pytest_collection(self, session: pytest.Session):
        # Avoid repeated cwd lookups when pytest checks relative ignores for each path.
        original_options = []
        try:
            for name in ('ignore', 'ignore_glob'):
                values = session.config.getoption(name)
                if values:
                    original_options.append((values, values[:]))
                    values[:] = [os.path.abspath(value) for value in values]
            return (yield)
        finally:
            for values, original in original_options:
                values[:] = original


def get_pytest_cases(
    *,
    paths: t.Optional[t.List[str]] = None,
    target: str = 'all',
    sdkconfig_name: t.Optional[str] = None,
    marker_expr: UndefinedOr[t.Optional[str]] = UNDEF,
    filter_expr: t.Optional[str] = None,
    additional_args: t.Optional[t.List[str]] = None,
) -> t.List[PytestCase]:
    """Collect pytest test cases from specified paths.

    :param paths: List of file system paths to collect test cases from
    :param target: Filter by targets
    :param sdkconfig_name: Filter tests whose apps are built with this sdkconfig name
    :param marker_expr: Filter by pytest marker expression -m
    :param filter_expr: Filter by pytest filter expression -k
    :param additional_args: Additional arguments to pass to pytest

    :returns: List of collected PytestCase objects

    :raises RuntimeError: If pytest collection fails
    """
    paths = paths or ['.']

    if is_undefined(marker_expr):
        marker_expr = 'host_test' if 'linux' in target else 'not host_test'

    if filter_expr is None:
        filter_expr = get_env_vars().select_by_filter_expr

    plugin = _CollectionPlugin(
        cli_target=target,
        sdkconfig_name=sdkconfig_name,
    )

    check_dirs = []
    not_in_folders = [Path(f).resolve() for f in get_ci_settings().exclude_dirs]
    for folder in remove_subfolders(paths):
        for not_in_folder in not_in_folders:
            if not_in_folder == folder or not_in_folder in folder.parents:
                logger.debug(
                    'Skipping folder %s because it was excluded by %s',
                    folder,
                    not_in_folder,
                )
                break
        else:
            check_dirs.append(str(folder))

    if check_dirs == []:
        logger.info('No valid folders to check after applying exclusions. Skipping pytest collection.')
        return []

    args = [
        # remove sub folders if parent folder is already in the list
        # https://github.com/pytest-dev/pytest/issues/13319
        *check_dirs,
        '--collect-only',
        '--rootdir',
        os.getcwd(),
        '--target',
        target,
    ]

    if marker_expr:
        args.extend(['-m', f'{marker_expr}'])
    if filter_expr:
        args.extend(['-k', f'{filter_expr}'])

    if additional_args is not None:
        args.extend(additional_args)

    logger.debug('Collecting pytest test cases with args: %s', args)

    package_logger = logging.getLogger('idf_ci')
    original_handlers = package_logger.handlers[:]
    original_level = package_logger.level
    original_propagate = package_logger.propagate
    handler = get_rich_log_handler(original_level or logging.INFO)
    # Keep IDF diagnostics visible while pytest's own output is captured for errors.
    handler.console = Console(file=sys.stderr, soft_wrap=True, no_color=handler.console.no_color)
    handler.addFilter(_CollectionLogFilter())
    package_logger.handlers[:] = [handler]
    package_logger.setLevel(handler.level)
    package_logger.propagate = False
    try:
        with io.StringIO() as stdout_buffer, io.StringIO() as stderr_buffer:
            with redirect_stdout(stdout_buffer), redirect_stderr(stderr_buffer):
                result = pytest.main(args, plugins=[plugin])
            stdout_content = stdout_buffer.getvalue()
            stderr_content = stderr_buffer.getvalue()
    finally:
        package_logger.handlers[:] = original_handlers
        package_logger.setLevel(original_level)
        package_logger.propagate = original_propagate
        handler.close()

    # args is modified by pytest.main
    if 'no:idf-ci' in args:
        logger.debug('Ignoring result from args `%s` because it contains no:idf-ci marker', args)
        return []

    if 'no:pytest-embedded' in args:
        logger.debug('Ignoring result from args `%s` because it contains no:pytest-embedded marker', args)
        return []

    if result == pytest.ExitCode.OK:
        return plugin.cases

    raise RuntimeError(f'pytest collection failed.\nArgs: {args}\nStdout: {stdout_content}\nStderr: {stderr_content}')
