# SPDX-FileCopyrightText: 2025-2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0

import logging

import pytest

from idf_ci.utils import (
    DeduplicatingLogFilter,
    deduplicate_logs,
    normalize_log_level,
    remove_subfolders,
    setup_logging,
)


@pytest.mark.parametrize(
    'relpaths,expected_relpaths',
    [
        (['a/b/c', 'a/b', 'a', 'a/b/c/d'], ['a']),
        (['b', 'a/b', 'a', 'c/d'], ['a', 'b', 'c/d']),
    ],
)
def test_remove_subfolders(tmp_path, relpaths, expected_relpaths):
    paths = []
    for rel in relpaths:
        dir_path = tmp_path / rel
        dir_path.mkdir(parents=True, exist_ok=True)
        paths.append(str(dir_path))
    expected = [(tmp_path / rel) for rel in expected_relpaths]
    assert remove_subfolders(paths) == expected


@pytest.mark.parametrize(
    'level,default,expected',
    [
        (None, logging.INFO, logging.INFO),
        (None, logging.WARNING, logging.WARNING),
        (True, logging.INFO, logging.INFO),
        (False, logging.WARNING, logging.WARNING),
        (logging.DEBUG, logging.INFO, logging.DEBUG),
        (15, logging.INFO, 15),
        ('debug', logging.INFO, logging.DEBUG),
        ('INFO', logging.WARNING, logging.INFO),
        (' warning ', logging.INFO, logging.WARNING),
        ('10', logging.INFO, 10),
        ('', logging.WARNING, logging.WARNING),
        ('   ', logging.ERROR, logging.ERROR),
        ('NOT_A_VALID_LEVEL', logging.WARNING, logging.WARNING),
    ],
)
def test_normalize_log_level(level, default, expected):
    assert normalize_log_level(level, default=default) == expected


def test_deduplicating_log_filter():
    log_filter = DeduplicatingLogFilter()
    assert log_filter.total_suppressed == 0
    assert log_filter.format_summary() is None

    def make_record(level: int, name: str, msg: str, dedup_key=None) -> logging.LogRecord:
        record = logging.LogRecord(name, level, __file__, 1, msg, (), None)
        if dedup_key is not None:
            record.dedup_key = dedup_key
        return record

    assert log_filter.filter(make_record(logging.WARNING, 'idf_ci.test', 'msg a')) is True
    assert log_filter.filter(make_record(logging.WARNING, 'idf_ci.test', 'msg a')) is False
    # Different level or logger name is not treated as duplicate
    assert log_filter.filter(make_record(logging.INFO, 'idf_ci.test', 'msg a')) is True
    assert log_filter.filter(make_record(logging.WARNING, 'idf_ci.other', 'msg a')) is True
    # Explicit dedup_key overrides message text
    assert log_filter.filter(make_record(logging.CRITICAL, 'idf_ci.test', 'first text', dedup_key='k1')) is True
    assert log_filter.filter(make_record(logging.CRITICAL, 'idf_ci.test', 'second text', dedup_key='k1')) is False

    assert log_filter.total_suppressed == 2
    assert log_filter.suppressed_counts == {
        (logging.WARNING, 'idf_ci.test', 'msg a'): 1,
        (logging.CRITICAL, 'idf_ci.test', 'k1'): 1,
    }
    assert log_filter.format_summary() == 'Suppressed 2 duplicate log message(s) across 2 unique key(s)'

    log_filter.reset()
    assert log_filter.total_suppressed == 0
    assert log_filter.format_summary() is None
    assert log_filter.filter(make_record(logging.WARNING, 'idf_ci.test', 'msg a')) is True


def test_deduplicate_logs_context_manager():
    test_logger = logging.getLogger('idf_ci.tests.dedup_ctx')
    test_logger.setLevel(logging.DEBUG)
    test_logger.propagate = False
    records = []

    class ListHandler(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    handler = ListHandler(logging.DEBUG)
    test_logger.addHandler(handler)
    prev_disable = logging.root.manager.disable
    logging.disable(logging.NOTSET)
    try:
        with deduplicate_logs(test_logger) as active_filter:
            test_logger.warning('repeated warning')
            test_logger.warning('repeated warning')
            test_logger.warning('unique warning')
            assert active_filter.total_suppressed == 1

        # Filter is detached after exiting context
        test_logger.warning('repeated warning')
        assert records == ['repeated warning', 'unique warning', 'repeated warning']
    finally:
        logging.disable(prev_disable)
        test_logger.removeHandler(handler)


def test_setup_logging_preserves_propagate_and_attaches_filter():
    pkg_logger = logging.getLogger('idf_ci')
    orig_handlers = pkg_logger.handlers[:]
    orig_level = pkg_logger.level
    orig_propagate = pkg_logger.propagate
    try:
        setup_logging('debug')
        assert pkg_logger.level == logging.DEBUG
        assert pkg_logger.propagate is False
        assert len(pkg_logger.handlers) == 1
        assert any(isinstance(f, DeduplicatingLogFilter) for f in pkg_logger.handlers[0].filters)
    finally:
        pkg_logger.handlers[:] = orig_handlers
        pkg_logger.setLevel(orig_level)
        pkg_logger.propagate = orig_propagate
