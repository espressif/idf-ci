# SPDX-FileCopyrightText: 2025-2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0

import io
import logging
import os.path
import sys
import time
import typing as t
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest
from idf_build_apps import log as idf_build_apps_log
from rich.console import Console
from rich.logging import RichHandler

from idf_ci._compat import UNDEF, UndefinedOr, is_undefined
from idf_ci.envs import get_env_vars
from idf_ci.settings import get_ci_settings

from ..utils import DeduplicatingLogFilter, remove_subfolders
from .models import PytestCase
from .plugin import IdfPytestPlugin

logger = logging.getLogger(__name__)


def _create_collection_log_handler(stream: t.TextIO, level: int, *, no_color: bool = False) -> RichHandler:
    console = Console(file=stream, stderr=False, soft_wrap=True, no_color=no_color)
    handler = RichHandler(
        level,
        console,
        show_level=True,
        show_path=False,
        omit_repeated_times=False,
    )
    one_line_log_render = getattr(idf_build_apps_log, '_OneLineLogRender', None)
    if one_line_log_render is not None:
        handler._log_render = one_line_log_render(
            show_level=True,
            show_path=False,
            omit_repeated_times=False,
        )
    handler.addFilter(DeduplicatingLogFilter())
    return handler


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

    plugin = IdfPytestPlugin(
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

    original_stderr = sys.stderr
    package_logger = logging.getLogger('idf_ci')
    original_handlers = package_logger.handlers[:]
    original_level = package_logger.level
    original_propagate = package_logger.propagate

    effective_level = original_level if original_level != logging.NOTSET else logging.INFO
    no_color = any(getattr(getattr(h, 'console', None), 'no_color', False) for h in original_handlers)
    collection_handler = _create_collection_log_handler(original_stderr, effective_level, no_color=no_color)

    package_logger.handlers[:] = [collection_handler]
    package_logger.setLevel(effective_level)
    package_logger.propagate = False

    start_time = time.monotonic()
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

    # args is modified by pytest.main
    if 'no:idf-ci' in args:
        logger.debug('Ignoring result from args `%s` because it contains no:idf-ci marker', args)
        return []

    if 'no:pytest-embedded' in args:
        logger.debug('Ignoring result from args `%s` because it contains no:pytest-embedded marker', args)
        return []

    if result == pytest.ExitCode.OK:
        elapsed = time.monotonic() - start_time
        logger.info('Collected %d pytest cases in %.2fs', len(plugin.cases), elapsed)
        return plugin.cases

    raise RuntimeError(f'pytest collection failed.\nArgs: {args}\nStdout: {stdout_content}\nStderr: {stderr_content}')
