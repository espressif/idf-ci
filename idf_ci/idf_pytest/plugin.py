# SPDX-FileCopyrightText: 2025-2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0

import logging
import os
import re
import sys
import typing as t
from unittest.mock import MagicMock

import pytest
from _pytest.python import Metafunc
from pytest_embedded.plugin import multi_dut_argument, multi_dut_fixture

from ..envs import get_env_vars
from ..settings import get_ci_settings
from ..utils import normalize_log_level, setup_logging
from .markers import _base_nodeid
from .models import EMULATOR_MARKER_SERVICES, PytestCase, get_emulator_marker

_MODULE_NOT_FOUND_REGEX = re.compile(r"No module named '(.+?)'")
IDF_CI_PYTEST_CASE_KEY = pytest.StashKey[t.Optional[PytestCase]]()
IDF_CI_PYTEST_DEBUG_INFO_KEY = pytest.StashKey[t.Dict[str, t.Any]]()
IDF_CI_PLUGIN_KEY = pytest.StashKey['IdfPytestPlugin']()

logger = logging.getLogger(__name__)


##########
# Plugin #
##########
class IdfPytestPlugin:
    def __init__(
        self,
        *,
        cli_target: str,
        sdkconfig_name: t.Optional[str] = None,
    ) -> None:
        """Initialize the IDF pytest plugin.

        :param cli_target: Target passed from command line - single target, comma
            separated targets, or 'all'
        :param sdkconfig_name: Filter tests whose apps are built with this sdkconfig
            name
        """
        self.cli_target = cli_target
        self.sdkconfig_name = sdkconfig_name

        settings = get_ci_settings()
        if settings.is_in_ci:
            self.apps = settings.get_built_apps_list()
        else:
            self.apps = None

        self.cases: t.List[PytestCase] = []
        self._mocked_packages: t.Set[str] = set()
        self._warned_mocked_top_packages: t.Set[str] = set()
        self._warned_missing_target: t.Set[t.Tuple[str, str]] = set()
        self._warned_missing_disable_reason: t.Set[t.Tuple[str, str]] = set()

    @staticmethod
    def get_case_by_item(item: pytest.Item) -> t.Optional[PytestCase]:
        """Get the test case associated with a pytest item.

        :param item: The pytest test item

        :returns: PytestCase object or None if not found
        """
        return item.stash.get(IDF_CI_PYTEST_CASE_KEY, None)

    @staticmethod
    def _has_parametrized_arg(metafunc: Metafunc, arg_name: str) -> bool:
        for marker in metafunc.definition.iter_markers(name='parametrize'):
            if not marker.args:
                continue

            argnames = marker.args[0]
            if isinstance(argnames, str):
                names = [name.strip() for name in argnames.split(',')]
            else:
                names = list(argnames)

            if arg_name in names:
                return True

        # Other plugins may have already parametrized the argument via
        # pytest_generate_tests, which updates metafunc._calls but does not add
        # a parametrize marker to the definition.
        for callspec in getattr(metafunc, '_calls', []):
            if arg_name in callspec.params:
                return True

        return False

    @staticmethod
    def _is_linux_target_run(config: pytest.Config) -> bool:
        target = config.getoption('target')
        if not target:
            return False

        if isinstance(target, str):
            targets = [_t.strip() for _t in target.split(',')]
        else:
            targets = [str(_t).strip() for _t in target]

        return 'linux' in targets

    @pytest.fixture
    @multi_dut_argument
    def target(
        self,
        request: pytest.FixtureRequest,
    ) -> str:
        """Fixture that provides the target for tests.

        :param request: Pytest fixture request

        :returns: Target string

        :raises ValueError: If target parameter is not defined
        """
        target_value = getattr(request, 'param', None)
        if not target_value:
            raise ValueError('"target" must be defined in pytest.mark.parametrize')
        return target_value

    @pytest.fixture
    @multi_dut_argument
    def config(self, request: pytest.FixtureRequest) -> str:
        """Fixture that provides the configuration for tests.

        :param request: Pytest fixture request

        :returns: Configuration string, defaults to 'default' if not specified
        """
        return getattr(request, 'param', None) or 'default'

    @pytest.fixture
    @multi_dut_fixture
    def build_dir(
        self,
        request: pytest.FixtureRequest,
        app_path: str,
        target: t.Optional[str],
        config: t.Optional[str],
    ) -> str:
        """Find a valid build directory based on priority rules.

        Checks local build directories in the following order:

        1. build_<target>_<config>
        2. build_<target>
        3. build_<config>
        4. build

        :param request: Pytest fixture request
        :param app_path: Path to the application
        :param target: Target being used
        :param config: Configuration being used

        :returns: Valid build directory name

        :raises ValueError: If no valid build directory is found
        """
        check_dirs = []
        build_dir_arg = request.config.getoption('build_dir')

        if build_dir_arg:
            check_dirs.append(build_dir_arg)
        if target is not None and config is not None:
            check_dirs.append(f'build_{target}_{config}')
        if target is not None:
            check_dirs.append(f'build_{target}')
        if config is not None:
            check_dirs.append(f'build_{config}')
        check_dirs.append('build')

        for check_dir in check_dirs:
            binary_path = os.path.join(app_path, check_dir)
            if os.path.isdir(binary_path):
                logger.info(f'Found valid binary path: {binary_path}')
                return check_dir

            logger.warning('Checking binary path: %s... missing... trying another location', binary_path)

        raise ValueError(
            'No valid build directory found. '
            f'Please build the binary via "idf.py -B {check_dirs[0]} build" and run pytest again'
        )

    @pytest.hookimpl(trylast=True)
    def pytest_generate_tests(self, metafunc) -> None:
        if 'embedded_services' not in metafunc.fixturenames:
            return

        if self._has_parametrized_arg(metafunc, 'embedded_services'):
            return

        emulator_marker = get_emulator_marker(
            (m.name for m in metafunc.definition.iter_markers()),
            name=metafunc.definition.name,
        )
        if emulator_marker is not None:
            metafunc.parametrize('embedded_services', [EMULATOR_MARKER_SERVICES[emulator_marker]], indirect=True)
            return

        if self._is_linux_target_run(metafunc.config):
            metafunc.parametrize('embedded_services', ['idf'], indirect=True)

    @pytest.hookimpl(wrapper=True)
    def pytest_pycollect_makemodule(self):
        """Wrap module collection to mock any missing modules during import.

        :returns: Collected pytest module node
        """
        mod = yield
        if mod is not None and hasattr(mod, '_getobj'):
            orig_getobj = mod._getobj

            def _getobj_with_mock() -> t.Any:
                seen_in_module: t.Set[str] = set()
                while True:
                    try:
                        return orig_getobj()
                    except (pytest.Collector.CollectError, ModuleNotFoundError) as exc:
                        cause = exc.__cause__ if isinstance(exc, pytest.Collector.CollectError) else exc
                        if not isinstance(cause, ModuleNotFoundError):
                            raise exc

                        pkg = getattr(cause, 'name', None)
                        if not pkg:
                            match = _MODULE_NOT_FOUND_REGEX.search(str(cause))
                            pkg = match.group(1) if match else None

                        if not pkg or pkg in seen_in_module:
                            raise exc

                        seen_in_module.add(pkg)
                        sys.modules[pkg] = MagicMock()
                        self._mocked_packages.add(pkg)

                        top_pkg = pkg.split('.', 1)[0]
                        if top_pkg not in self._warned_mocked_top_packages:
                            self._warned_mocked_top_packages.add(top_pkg)
                            logger.warning('Mocking missing package during collection: %s', pkg)
                        else:
                            logger.debug('Mocking missing submodule during collection: %s', pkg)

            mod._getobj = _getobj_with_mock

        return mod

    @pytest.hookimpl(wrapper=True)
    def pytest_collection_modifyitems(self, config: pytest.Config, items: t.List[pytest.Function]):
        """Filter test cases based on target, sdkconfig, and available apps.

        :param config: Pytest configuration
        :param items: Collected test items
        """
        # Create PytestCase objects for all items
        for item in items:
            item_key = (str(item.path), _base_nodeid(item))
            case = PytestCase.from_item(
                item,
                warn_missing_target=item_key not in self._warned_missing_target,
            )
            if case is None:
                self._warned_missing_target.add(item_key)
            item.stash[IDF_CI_PYTEST_CASE_KEY] = case
            item.stash[IDF_CI_PYTEST_DEBUG_INFO_KEY] = dict()

        # Add markers to items
        for item in items:
            case = self.get_case_by_item(item)
            if case is None:
                continue

            # Add 'host_test' marker to host test cases
            if case.emulator_marker or 'linux' in case.targets:
                item.add_marker(pytest.mark.host_test)

        yield

        deselected_items: t.List[pytest.Function] = []

        # Filter by `disable_test` marker
        # While collecting (`--collect-only`), the disabled items are kept.
        collect_only = bool(config.getoption('collectonly', False))
        filtered_items = []
        for item in items:
            case = self.get_case_by_item(item)
            if case is None:
                continue

            if not case._disable_rule_parsed:
                item_key = (str(item.path), _base_nodeid(item))
                rule = case.get_disable_rule(
                    warn_missing_reason=item_key not in self._warned_missing_disable_reason,
                )
                if rule is not None and not rule.reason:
                    self._warned_missing_disable_reason.add(item_key)

            is_disabled = case.is_disabled
            if is_disabled is None or collect_only:
                filtered_items.append(item)
                continue

            # If the test is disabled and we are not in CI, keep it
            if not get_ci_settings().is_in_ci:
                filtered_items.append(item)
                continue

            logger.info('Deselecting %s: %s', item.nodeid, is_disabled)
            item.stash[IDF_CI_PYTEST_DEBUG_INFO_KEY]['skip_reason'] = is_disabled
            deselected_items.append(item)
        items[:] = filtered_items

        # Filter by nightly_run marker
        envs = get_env_vars()
        if envs.INCLUDE_NIGHTLY_RUN == '1':
            # Include both nightly_run and non-nightly_run cases
            pass
        else:  # Determine if we should select nightly_run tests or non-nightly_run tests
            nightly_or_not = envs.NIGHTLY_RUN == '1'
            filtered_items = []
            for item in items:
                case = self.get_case_by_item(item)
                if case is None:
                    continue

                if ('nightly_run' in case.all_markers) == nightly_or_not:
                    filtered_items.append(item)
                else:
                    deselected_items.append(item)
            items[:] = filtered_items

        # Filter by target
        if self.cli_target != 'all':
            filtered_items = []
            for item in items:
                case = self.get_case_by_item(item)
                if case is None:
                    continue

                if case.target_selector != self.cli_target:
                    item.add_marker(pytest.mark.skip(reason=f'Target mismatch: {self.cli_target}'))
                    deselected_items.append(item)
                else:
                    filtered_items.append(item)
            items[:] = filtered_items

        # Filter by sdkconfig_name
        if self.sdkconfig_name:
            filtered_items = []
            for item in items:
                case = self.get_case_by_item(item)
                if case is None:
                    continue

                if self.sdkconfig_name not in set(app.config for app in case.apps):
                    item.stash[IDF_CI_PYTEST_DEBUG_INFO_KEY]['skip_reason'] = (
                        f'sdkconfig name mismatch. '
                        f'app sdkconfigs: {case.configs}, but CLI specified: {self.sdkconfig_name}'
                    )
                    deselected_items.append(item)
                else:
                    filtered_items.append(item)
            items[:] = filtered_items

        # Filter by app list
        if self.apps is not None:
            app_dirs = {os.path.abspath(app.build_path) for app in self.apps}
            filtered_items = []
            for item in items:
                case = self.get_case_by_item(item)
                if case is None:
                    continue

                skip_reason = case.get_skip_reason_if_not_built(app_dirs)
                if skip_reason:
                    item.stash[IDF_CI_PYTEST_DEBUG_INFO_KEY]['skip_reason'] = skip_reason
                    deselected_items.append(item)
                else:
                    filtered_items.append(item)
            items[:] = filtered_items

        # Report deselected items
        config.hook.pytest_deselected(items=deselected_items)

    def pytest_report_collectionfinish(self, items: t.List[pytest.Function]) -> None:
        for item in items:
            case = self.get_case_by_item(item)
            if case is None:
                continue

            self.cases.append(case)


##################
# Hook Functions #
##################
def pytest_addoption(parser: pytest.Parser):
    """Add custom command line options for IDF pytest plugin.

    :param parser: Pytest command line parser
    """
    # CLI values
    idf_ci_group = parser.getgroup('idf_ci')
    idf_ci_group.addoption(
        '--sdkconfig',
        help='Run only tests whose apps are built with this sdkconfig name',
    )

    # INI values
    parser.addini(
        'env_markers',
        help='Markers that indicate the running environment of the test case. '
        'Each line is a `<marker_name>: <marker_description>` pair',
        type='linelist',
    )


def pytest_configure(config: pytest.Config):
    """Configure the pytest environment for IDF tests.

    :param config: Pytest configuration object
    """
    package_logger = logging.getLogger('idf_ci')
    requested_level = normalize_log_level(config.getoption('log_cli_level'))
    if package_logger.handlers:
        if package_logger.level == logging.NOTSET or requested_level < package_logger.level:
            package_logger.setLevel(requested_level)
            for handler in package_logger.handlers:
                if handler.level == logging.NOTSET or requested_level < handler.level:
                    handler.setLevel(requested_level)
    else:
        setup_logging(requested_level)

    cli_target = config.getoption('target') or 'all'
    sdkconfig_name = config.getoption('sdkconfig')

    env_markers: t.Set[str] = set()
    for line in config.getini('env_markers'):
        name, _ = line.split(':', maxsplit=1)
        config.addinivalue_line('markers', line)
        env_markers.add(name)

    PytestCase.KNOWN_ENV_MARKERS = env_markers

    plugin = IdfPytestPlugin(cli_target=cli_target, sdkconfig_name=sdkconfig_name)
    config.stash[IDF_CI_PLUGIN_KEY] = plugin
    config.pluginmanager.register(plugin)

    # Add markers definitions
    config.addinivalue_line('markers', 'host_test: this test case runs on host machines')
    config.addinivalue_line('markers', 'nightly_run: this test case is a nightly run')
    config.addinivalue_line(
        'markers',
        'disable_test(expression, targets=None, configs=None, reason=""): '
        'disable this test case when the esp-bool-parser expression evaluates to true, '
        'and/or when the test case runs on one of the given targets or sdkconfig names. '
        'At least one of expression, targets, configs must be provided',
    )


def pytest_unconfigure(config: pytest.Config):
    """Clean up the IDF pytest plugin when pytest is shutting down.

    :param config: Pytest configuration object
    """
    plugin = config.stash.get(IDF_CI_PLUGIN_KEY, None)
    if plugin:
        del config.stash[IDF_CI_PLUGIN_KEY]
        config.pluginmanager.unregister(plugin)
