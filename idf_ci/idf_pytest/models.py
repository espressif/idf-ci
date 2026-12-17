# SPDX-FileCopyrightText: 2025-2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0
import json
import logging
import os
import typing as t
from collections import defaultdict
from functools import lru_cache
from typing import NamedTuple

import pytest
from pytest_embedded.plugin import parse_multi_dut_args

from idf_ci.utils import to_list

from .markers import DisableTestError, DisableTestRule, _base_nodeid, parse_disable_test_marker

logger = logging.getLogger(__name__)

#: Markers of test cases that run the firmware on a host emulator instead of
#: real hardware, mapped to the pytest-embedded services they require.
#:
#: Cases carrying one of these markers are host tests, and their emulator name
#: is appended to the target in :attr:`PytestCase.caseid` to keep them apart
#: from the real-target runs of the same test.
EMULATOR_MARKER_SERVICES: t.Dict[str, str] = {
    'espemu': 'idf,espemu',
    'qemu': 'idf,qemu',
}


def get_emulator_marker(markers: t.Iterable[str], *, name: t.Optional[str] = None) -> t.Optional[str]:
    """Get the emulator marker out of the given marker names.

    :param markers: Marker names to check
    :param name: Test case name, used in the error message

    :returns: The emulator marker name, or None if there is no emulator marker

    :raises ValueError: If more than one emulator marker is applied. A test case runs on
        one emulator or none, so this is always a mistake in the test file.
    """
    # sorted for a deterministic error message
    found = sorted(set(markers) & set(EMULATOR_MARKER_SERVICES))
    if len(found) > 1:
        raise ValueError(
            f'Test case {name or "<unknown>"} is marked with multiple emulator markers: '
            f'{", ".join(found)}. A test case can only run on one emulator.'
        )

    return found[0] if found else None


class PytestApp:
    """Represents a pytest app."""

    def __init__(self, path: str, target: str, config: str) -> None:
        self.path = os.path.abspath(path)
        self.target = target
        self.config = config or 'default'

    def __hash__(self) -> int:
        return hash((self.path, self.target, self.config))

    @property
    def build_dir(self) -> str:
        """Returns the build directory for the app.

        .. note::

            Matches the build_dir (by default build_@t_@w) in the idf-build-apps config
            file.

        :returns: The build directory for the app.
        """
        return os.path.join(self.path, f'build_{self.target}_{self.config}')


class PytestCase:
    """Represents a pytest test case."""

    KNOWN_ENV_MARKERS: t.ClassVar[t.Set[str]] = set()

    def __init__(self, apps: t.List[PytestApp], item: pytest.Function) -> None:
        self.apps = apps
        self.item = item

        # `None` is a valid parse result, so a separate flag identifies whether disable rule has been parsed
        self._disable_rule: t.Optional[DisableTestRule] = None
        self._disable_rule_parsed = False

        # Cache marker-derived attributes keyed by the marker chain lengths so
        # external plugins calling `item.add_marker(...)` invalidate automatically.
        self._marker_cache_sig: t.Optional[t.Tuple[int, ...]] = None
        self._cached_all_markers: t.Optional[t.Set[str]] = None
        self._cached_emulator_marker: t.Optional[str] = None
        self._cached_emulator_marker_set = False
        self._cached_env_markers: t.Optional[t.Set[str]] = None
        self._cached_runner_tags: t.Optional[t.Tuple[str, ...]] = None
        self._cached_caseid: t.Optional[str] = None

    @classmethod
    def get_param(cls, item: pytest.Function, key: str, default: t.Any = None) -> t.Any:
        """Get parameter value from pytest item.

        :param item: Pytest function item
        :param key: Parameter key to retrieve
        :param default: Default value if key not found

        :returns: Parameter value or default
        """
        # funcargs is not calculated while collection
        # callspec is something defined in parametrize
        if not hasattr(item, 'callspec'):
            return default

        return item.callspec.params.get(key, default) or default

    @classmethod
    def from_item(
        cls,
        item: pytest.Function,
        *,
        warn_missing_target: bool = True,
    ) -> t.Optional['PytestCase']:
        """Create a PytestCase from a pytest item.

        :param item: Pytest function item
        :param warn_missing_target: Whether to log a critical error when ``target`` is
            missing

        :returns: PytestCase instance or None if targets not defined
        """
        count = cls.get_param(item, 'count', 1)

        # default app_path is where the test script locates
        app_paths = to_list(parse_multi_dut_args(count, cls.get_param(item, 'app_path', os.path.dirname(item.path))))
        configs = to_list(parse_multi_dut_args(count, cls.get_param(item, 'config', 'default')))
        targets = to_list(parse_multi_dut_args(count, cls.get_param(item, 'target', None)))  # defined fixture

        if targets is None or targets == [None] * count:
            if warn_missing_target:
                logger.critical(
                    'No "target" defined in `@pytest.mark.parametrize` for test function "%s" in file "%s". '
                    'Skipping...',
                    item.name,
                    item.path,
                    extra={'dedup_key': f'missing_target:{item.path}:{_base_nodeid(item)}'},
                )
            return None

        return PytestCase(
            apps=[PytestApp(app_paths[i], targets[i], configs[i]) for i in range(count)],
            item=item,
        )

    def _invalidate_marker_cache_if_needed(self) -> None:
        sig = tuple(len(node.own_markers) for node in self.item.listchain())
        if sig != self._marker_cache_sig:
            self._marker_cache_sig = sig
            self._cached_all_markers = None
            self._cached_emulator_marker = None
            self._cached_emulator_marker_set = False
            self._cached_env_markers = None
            self._cached_runner_tags = None
            self._cached_caseid = None

    def _get_all_markers(self) -> t.Set[str]:
        self._invalidate_marker_cache_if_needed()
        if self._cached_all_markers is None:
            self._cached_all_markers = {marker.name for marker in self.item.iter_markers()}
        return self._cached_all_markers

    def _get_env_markers(self) -> t.Set[str]:
        self._invalidate_marker_cache_if_needed()
        if self._cached_env_markers is None:
            known = self.KNOWN_ENV_MARKERS
            self._cached_env_markers = {marker for marker in self._get_all_markers() if marker in known}
        return self._cached_env_markers

    def __hash__(self) -> int:
        return hash((self.path, self.name, self.apps, self.all_markers))

    @property
    def path(self) -> str:
        return str(self.item.path)

    @property
    def name(self) -> str:
        return self.item.originalname

    @property
    def targets(self) -> t.List[str]:
        # sequence matters
        return [app.target for app in self.apps]

    @property
    def target_selector(self) -> str:
        return ','.join(self.targets)

    @property
    def env_markers(self) -> t.Set[str]:
        return set(self._get_env_markers())

    @property
    def env_selector(self) -> str:
        # sequence not matters, sorted for consistency
        return ','.join(sorted(self._get_env_markers()))

    @property
    def runner_tags(self) -> t.Tuple[str, ...]:
        self._invalidate_marker_cache_if_needed()
        if self._cached_runner_tags is None:
            t_amount: t.Dict[str, int] = defaultdict(int)
            for target in sorted(self.targets):
                t_amount[target] += 1

            tags: t.Set[str] = set()
            for target in t_amount:
                if t_amount[target] > 1:
                    tags.add(f'{target}_{t_amount[target]}')
                else:
                    tags.add(target)

            tags.update(self._get_env_markers())

            self._cached_runner_tags = tuple(sorted(tags))

        return self._cached_runner_tags

    @property
    def configs(self) -> t.List[str]:
        return [app.config for app in self.apps]

    @property
    def caseid(self) -> str:
        self._invalidate_marker_cache_if_needed()
        if self._cached_caseid is None:
            target_str = self.targets[0] if self.is_single_dut else str(tuple(self.targets))
            if self.emulator_marker:
                target_str += f'_{self.emulator_marker}'
            configs = self.configs[0] if self.is_single_dut else tuple(self.configs)
            self._cached_caseid = f'{target_str}.{configs}.{self.name}'

        return self._cached_caseid

    @property
    def is_single_dut(self) -> bool:
        return len(self.apps) == 1

    @property
    def is_host_test(self) -> bool:
        return 'host_test' in self._get_all_markers() or 'linux' in self.targets

    @property
    def emulator_marker(self) -> t.Optional[str]:
        """Get the emulator the test case runs on, if any.

        :returns: The emulator marker name, or None if the case runs on real hardware or
            on linux

        :raises ValueError: If the case is marked with more than one emulator marker
        """
        self._invalidate_marker_cache_if_needed()
        if not self._cached_emulator_marker_set:
            self._cached_emulator_marker = get_emulator_marker(self._get_all_markers(), name=self.name)
            self._cached_emulator_marker_set = True

        return self._cached_emulator_marker

    @property
    def all_markers(self) -> t.Set[str]:
        return set(self._get_all_markers())

    def get_disable_rule(self, *, warn_missing_reason: bool = True) -> t.Optional[DisableTestRule]:
        """Get and cache the closest ``disable_test`` marker of this test case.

        :param warn_missing_reason: Whether to emit a warning when ``reason`` is empty

        :returns: The rule, or None if the test case has no ``disable_test`` marker

        :raises pytest.UsageError: If the ``disable_test`` marker is invalid
        """
        if not self._disable_rule_parsed:
            self._disable_rule = parse_disable_test_marker(
                self.item,
                warn_missing_reason=warn_missing_reason,
            )
            self._disable_rule_parsed = True

        return self._disable_rule

    @property
    def disable_rule(self) -> t.Optional[DisableTestRule]:
        """The closest ``disable_test`` marker of this test case, validated and parsed.

        :returns: The rule, or None if the test case has no ``disable_test`` marker

        :raises pytest.UsageError: If the ``disable_test`` marker is invalid
        """
        return self.get_disable_rule()

    @property
    def is_disabled(self) -> t.Optional[str]:
        """Get the reason why this test case is disabled.

        A test case is already fully parametrized, so this covers all its apps. A
        multi-DUT test case cannot run partially, so it is disabled as a whole as soon
        as the ``disable_test`` marker matches.

        :returns: Reason of the matching ``disable_test`` marker, or None if the test
            case is not disabled

        :raises pytest.UsageError: If the ``disable_test`` marker is invalid or cannot
            be evaluated
        """
        rule = self.disable_rule
        if rule is None:
            return None

        try:
            matched = rule.matches(self.targets, self.configs)
        except DisableTestError as e:
            raise pytest.UsageError(f'{self.item.nodeid}: `disable_test` marker is invalid, {e}') from e

        return rule.report_reason if matched else None

    def get_skip_reason_if_not_built(self, app_dirs: t.Optional[t.Collection[str]] = None) -> t.Optional[str]:
        """Check if all binaries of the test case are built in the app lists.

        :param app_dirs: App folder paths to check

        :returns: Skip reason string if not all binaries are built, None otherwise
        """
        if app_dirs is None:
            # ignore this feature
            return None

        app_dir_set = app_dirs if isinstance(app_dirs, (set, frozenset)) else set(app_dirs)
        bin_found = [0] * len(self.apps)
        for i, app in enumerate(self.apps):
            if app.build_dir in app_dir_set:
                bin_found[i] = 1

        if sum(bin_found) == 0:
            msg = f'Skip test case {self.name} because all following binaries are not listed in the app lists: '
            for app in self.apps:
                msg += f'\n - {app.build_dir}'

            return msg

        if sum(bin_found) == len(self.apps):
            return None

        # some found, some not, looks suspicious
        msg = f'Found some binaries of test case {self.name} are not listed in the app lists.'
        for i, app in enumerate(self.apps):
            if bin_found[i] == 0:
                msg += f'\n - {app.build_dir}'

        msg += '\nMight be an issue with .build-test-rules.yml files'
        return msg


class GroupKey(NamedTuple):
    target_selector: str
    env_selector: str
    runner_tags: t.Tuple[str, ...]

    @classmethod
    def from_case(cls, case: PytestCase):
        return cls(case.target_selector, case.env_selector, case.runner_tags)


class GroupedPytestCases:
    """Groups pytest cases by target and environment markers."""

    def __init__(
        self, cases: t.List[PytestCase], *, additional_dict: t.Optional[t.Dict[GroupKey, t.Dict[str, t.Any]]] = None
    ) -> None:
        self.cases = cases

        self.additional_dict: t.Dict[GroupKey, t.Dict[str, t.Any]] = additional_dict or dict()

    @property
    @lru_cache()
    def grouped_cases(self) -> t.Dict[GroupKey, t.List[PytestCase]]:
        """Groups test cases by target and environment markers.

        :returns: Dictionary of GroupKey to list of PytestCases
        """
        grouped: t.Dict[GroupKey, t.List[PytestCase]] = defaultdict(list)
        for case in self.cases:
            grouped[GroupKey.from_case(case)].append(case)
        return grouped

    def output_as_string(self) -> str:
        """Generates a human-readable string representation of grouped test cases.

        :returns: String representation of grouped test cases
        """
        lines: t.List[str] = []
        for key, cases in self.grouped_cases.items():
            if not key.env_selector:
                lines.append(f'{key.target_selector}: {len(cases)} cases')
            else:
                lines.append(f'{key.target_selector} - {key.env_selector}: {len(cases)} cases')

            for c in cases:
                lines.append(f'\t{c.caseid}')

        return '\n'.join(lines)

    def output_as_github_ci(self) -> str:
        """Generates a JSON string for GitHub Actions CI matrix strategy.

        Example output:

        .. code-block:: json

            {
                "include": [
                    {
                        "targets": "esp32,esp32",
                        "env_markers": "generic and flash_4mb",
                        "runner_tags": ["self-hosted", "esp32_2", "generic", "flash_4mb"],
                        "nodes": "nodeid1 nodeid2"
                    },
                    {
                        "targets": "esp32,esp32s2",
                        "env_markers": "generic and two_duts",
                        "runner_tags": ["self-hosted", "esp32", "esp32s2", "generic", "two_duts"],
                        "nodes": "nodeid1 nodeid2"
                    },
                    {
                        "targets": "esp32",
                        "env_markers": "generic",
                        "runner_tags": ["self-hosted", "esp32", "generic"],
                        "nodes": "nodeid1"
                    }
                ]
            }

        Example usage:

        .. code-block:: yaml

            strategy:
                matrix: ${{fromJson( this_output_as_env_var )}}

        :returns: JSON string suitable for GitHub Actions matrix strategy
        """
        include_list = []
        for key, cases in self.grouped_cases.items():
            include_list.append(
                {
                    'targets': key.target_selector,
                    'env_markers': key.env_selector,
                    'runner_tags': ['self-hosted', *key.runner_tags],  # self-hosted is required in github
                    'nodes': ' '.join([c.item.nodeid for c in cases]),
                }
            )

        return json.dumps({'include': include_list})
