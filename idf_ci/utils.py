# SPDX-FileCopyrightText: 2025-2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0
import logging
import subprocess
import typing as t
from contextlib import contextmanager
from pathlib import Path

from idf_build_apps.log import get_rich_log_handler

_T = t.TypeVar('_T')


@t.overload
def to_list(s: None) -> None: ...


@t.overload
def to_list(s: t.Iterable[_T]) -> t.List[_T]: ...


@t.overload
def to_list(s: _T) -> t.List[_T]: ...


def to_list(s):
    """Turn all objects to lists

    :param s: anything

    :returns: - ``None``, if ``s`` is None
        - itself, if ``s`` is a list
        - ``list(s)``, if ``s`` is a tuple or a set
        - ``[s]``, if ``s`` is other type
    """
    if s is None:
        return s

    if isinstance(s, list):
        return s

    if isinstance(s, set) or isinstance(s, tuple):
        return list(s)

    return [s]


def normalize_log_level(level: t.Union[int, str, None], default: int = logging.INFO) -> int:
    """Normalize a logging level value to an integer logging level.

    :param level: Logging level as an integer, level name, numeric string, or ``None``.
    :param default: Fallback logging level when ``level`` is ``None`` or unrecognized.

    :returns: Normalized integer logging level.
    """
    if level is None or isinstance(level, bool):
        return default

    if isinstance(level, int):
        return level

    if isinstance(level, str):
        stripped = level.strip()
        if not stripped:
            return default

        try:
            return int(stripped)
        except ValueError:
            pass

        upper = stripped.upper()
        name_to_level = getattr(logging, '_nameToLevel', None)
        if isinstance(name_to_level, dict) and upper in name_to_level:
            mapped = name_to_level[upper]
            if isinstance(mapped, int):
                return mapped

        resolved = logging.getLevelName(upper)
        if isinstance(resolved, int):
            return resolved

    return default


class DeduplicatingLogFilter(logging.Filter):
    """Logging filter that emits the first occurrence of a key and suppresses repeats."""

    def __init__(self, name: str = '') -> None:
        super().__init__(name)
        self.suppressed_counts: t.Dict[t.Tuple[int, str, str], int] = {}
        self._seen: t.Set[t.Tuple[int, str, str]] = set()

    def filter(self, record: logging.LogRecord) -> bool:
        """Emit the first occurrence of each record key and suppress duplicates.

        :param record: Log record being evaluated.

        :returns: True if the record should be emitted, False if suppressed.
        """
        if not super().filter(record):
            return False

        raw_dedup_key = getattr(record, 'dedup_key', None)
        dedup_key = record.getMessage() if raw_dedup_key is None else str(raw_dedup_key)
        key = (record.levelno, record.name, dedup_key)

        if key in self._seen:
            self.suppressed_counts[key] = self.suppressed_counts.get(key, 0) + 1
            return False

        self._seen.add(key)
        return True

    def reset(self) -> None:
        """Clear recorded keys and suppressed duplicate counts."""
        self._seen.clear()
        self.suppressed_counts.clear()

    @property
    def total_suppressed(self) -> int:
        """Return total count of suppressed duplicate log records."""
        return sum(self.suppressed_counts.values())

    def format_summary(self) -> t.Optional[str]:
        """Return a concise summary of suppressed duplicates, or ``None`` if none."""
        total = self.total_suppressed
        if total == 0:
            return None
        unique = len(self.suppressed_counts)
        return f'Suppressed {total} duplicate log message(s) across {unique} unique key(s)'


@contextmanager
def deduplicate_logs(logger: t.Optional[logging.Logger] = None) -> t.Iterator[DeduplicatingLogFilter]:
    """Attach a fresh :class:`DeduplicatingLogFilter` for the duration of a context block.

    :param logger: Target logger whose handlers receive the filter. Defaults to the
        ``idf_ci`` package logger.

    :returns: Active :class:`DeduplicatingLogFilter` instance.
    """
    target_logger = logger if logger is not None else logging.getLogger(__package__)
    dedup_filter = DeduplicatingLogFilter()
    handlers = list(target_logger.handlers)
    if handlers:
        for handler in handlers:
            handler.addFilter(dedup_filter)
    else:
        target_logger.addFilter(dedup_filter)

    try:
        yield dedup_filter
    finally:
        if handlers:
            for handler in handlers:
                handler.removeFilter(dedup_filter)
        else:
            target_logger.removeFilter(dedup_filter)


def setup_logging(level: t.Optional[int] = logging.INFO) -> None:
    """Setup logging

    :param level: logging level
    """
    normalized_level = normalize_log_level(level)

    package_logger = logging.getLogger(__package__)
    package_logger.setLevel(normalized_level)

    if package_logger.hasHandlers():
        package_logger.handlers.clear()

    handler = get_rich_log_handler(normalized_level)
    handler.addFilter(DeduplicatingLogFilter())
    package_logger.addHandler(handler)

    package_logger.propagate = False


def remove_subfolders(paths: t.List[str]) -> t.List[Path]:
    """Remove paths that are subfolders of other paths in the list.

    :param paths: List of directory paths as strings

    :returns: Filtered list of paths with no subfolder/parent folder relationships,
        absolute and sorted
    """
    result = set()

    for p in sorted([Path(p).resolve() for p in paths]):
        if not any(parent in result for parent in p.parents):
            result.add(p)

    return sorted([p for p in result if p.is_dir()])


def get_current_branch() -> str:
    """Get the current Git branch by running git command.

    :returns: The current Git ref (branch name or commit SHA)

    :raises RuntimeError: If not in a Git repository or git command fails
    """
    result = subprocess.run(
        ['git', 'rev-parse', '--abbrev-ref', 'HEAD'],
        check=True,
        capture_output=True,
        encoding='utf-8',
    )
    branch = result.stdout.strip()

    # If in detached HEAD state, rev-parse returns "HEAD"
    if branch == 'HEAD':
        raise RuntimeError('Failed to get current Git ref. Are you in a Git repository?')

    return branch
