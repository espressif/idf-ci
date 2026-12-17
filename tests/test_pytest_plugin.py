# SPDX-FileCopyrightText: 2025-2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0
import os

import pytest
from conftest import create_project

from idf_ci.cli import click_cli
from idf_ci.settings import CiSettings


class TestPytestPlugin:
    def test_skip_tests_with_apps_not_built(self, pytester, runner, monkeypatch):
        assert runner.invoke(click_cli, ['build', 'init', '--path', pytester.path]).exit_code == 0
        assert runner.invoke(click_cli, ['test', 'init', '--path', pytester.path]).exit_code == 0

        create_project('app1', pytester.path)
        create_project('app2', pytester.path)
        create_project('app3', pytester.path)

        pytester.maketxtfile(
            app_info_mock="""
            {"app_dir": "app1", "target": "esp32", "config_name": "default", "build_dir": "build_esp32_default", "build_system": "cmake", "build_status": "build success"}
            {"app_dir": "app2", "target": "esp32", "config_name": "default", "build_dir": "build_esp32_default", "build_system": "cmake", "build_status": "build success"}
            {"app_dir": "app3", "target": "esp32", "config_name": "default", "build_dir": "build_esp32_default", "build_system": "cmake", "build_status": "skipped"}
            """  # noqa: E501
        )

        pytester.makepyfile("""
                import pytest

                @pytest.mark.parametrize('target', ['esp32'], indirect=True)
                @pytest.mark.parametrize('app_path', ['app1', 'app2', 'app3'], indirect=True)
                def test_skip_tests(dut):
                    assert True
            """)
        # failed because of no real builds, and we don't check app collection files locally
        for env_key in CiSettings().ci_detection_envs:
            monkeypatch.delenv(env_key, raising=False)
        res = pytester.runpytest('--target', 'esp32', '--log-cli-level', 'DEBUG', '-s')
        res.assert_outcomes(errors=3)
        # failed because we have no builds for app3 according to the collection file when we're running in CI
        monkeypatch.setenv('CI', '1')
        res = pytester.runpytest('--target', 'esp32', '--log-cli-level', 'DEBUG', '-s')
        res.assert_outcomes(errors=2, deselected=1)

    def test_env_markers(self, pytester, runner):
        assert runner.invoke(click_cli, ['test', 'init', '--path', pytester.path]).exit_code == 0
        pytester.makepyfile("""
                import pytest
                from idf_ci.idf_pytest import PytestCase

                @pytest.mark.parametrize('target', ['esp32'], indirect=True)
                def test_env_markers(dut):
                    assert PytestCase.KNOWN_ENV_MARKERS == {'foo', 'bar'}
            """)

        os.makedirs(pytester.path / 'build')
        pytester.makefile(
            '.ini',
            pytest="""
                [pytest]
                env_markers =
                    foo: foo
                    bar: bar
            """,
        )

        res = pytester.runpytest()
        res.assert_outcomes(passed=1)


class TestDisableTestMarker:
    @pytest.fixture(autouse=True)
    def setup(self, pytester, runner, monkeypatch):
        assert runner.invoke(click_cli, ['test', 'init', '--path', pytester.path]).exit_code == 0
        os.makedirs(pytester.path / 'build', exist_ok=True)
        # the marker only deselects test cases in CI
        monkeypatch.setenv('CI', '1')

    def test_not_disabled_locally(self, pytester, monkeypatch):
        pytester.makepyfile("""
                import pytest

                @pytest.mark.parametrize('target', ['esp32'], indirect=True)
                @pytest.mark.disable_test(targets=['esp32'], reason='IDF-1234')
                def test_foo(dut):
                    pass
            """)

        res = pytester.runpytest('--target', 'esp32')
        res.assert_outcomes(deselected=1)

        for env_key in CiSettings().ci_detection_envs:
            monkeypatch.delenv(env_key, raising=False)
        res = pytester.runpytest('--target', 'esp32')
        # selected, then fails because there is no build
        res.assert_outcomes(errors=1, deselected=0)

    def test_disabled_by_targets(self, pytester):
        pytester.makepyfile("""
                import pytest

                @pytest.mark.parametrize('target', ['esp32', 'esp32c3'], indirect=True)
                @pytest.mark.disable_test(targets=['esp32c3'], reason='IDF-1234')
                def test_foo(dut):
                    pass
            """)

        res = pytester.runpytest('--target', 'all', '--collect-only', '-q')
        # while collecting, disabled cases are kept so that the reports can list them
        res.assert_outcomes()
        assert res.ret == 0

        # 1 deselected by the marker, 1 by the target filter
        res = pytester.runpytest('--target', 'esp32c3')
        res.assert_outcomes(deselected=2)

        res = pytester.runpytest('--target', 'esp32')
        # selected, then fails because there is no build
        res.assert_outcomes(errors=1, deselected=1)

    def test_disabled_by_expression_and_configs(self, pytester):
        pytester.makepyfile("""
                import pytest

                @pytest.mark.parametrize('target', ['esp32'], indirect=True)
                @pytest.mark.parametrize('config', ['default', 'iram'], indirect=True)
                @pytest.mark.disable_test('IDF_TARGET == "esp32"', configs=['iram'], reason='IDF-1234')
                def test_foo(dut):
                    pass
            """)

        res = pytester.runpytest('--target', 'esp32')
        res.assert_outcomes(errors=1, deselected=1)

    def test_multi_dut_selector(self, pytester):
        pytester.makepyfile("""
                import pytest

                @pytest.mark.parametrize('count', [2], indirect=True)
                @pytest.mark.parametrize('target', ['esp32|esp32c3', 'esp32|esp32'], indirect=True)
                @pytest.mark.disable_test(targets=['esp32,esp32c3'], reason='IDF-1234')
                def test_foo(dut):
                    pass
            """)

        # only the esp32+esp32c3 pair is disabled
        res = pytester.runpytest('--target', 'esp32,esp32c3')
        res.assert_outcomes(deselected=2)

        res = pytester.runpytest('--target', 'esp32,esp32')
        res.assert_outcomes(errors=1, deselected=1)

    def test_invalid_marker_fails_collection(self, pytester):
        pytester.makepyfile("""
                import pytest

                @pytest.mark.parametrize('target', ['esp32'], indirect=True)
                @pytest.mark.disable_test(reason='no condition at all')
                def test_foo(dut):
                    pass
            """)

        res = pytester.runpytest('--target', 'esp32')
        assert res.ret != 0
        res.stderr.fnmatch_lines(['*`disable_test` marker is invalid*', '*at least one of*'])

    def test_invalid_marker_fails_collect_only(self, pytester):
        pytester.makepyfile("""
                import pytest

                @pytest.mark.parametrize('target', ['esp32'], indirect=True)
                @pytest.mark.disable_test('IDF_TARGET ==', reason='broken expression')
                def test_foo(dut):
                    pass
            """)

        res = pytester.runpytest('--target', 'esp32', '--collect-only')
        assert res.ret != 0
        res.stderr.fnmatch_lines(['*`disable_test` marker is invalid*failed to evaluate expression*'])

    def test_all_markers_cache_invalidates_when_external_plugin_adds_marker(self, pytester):
        pytester.makefile(
            '.ini',
            pytest="""
                [pytest]
                env_markers =
                    generic: generic runner
                    custom_env: custom runner
                markers =
                    custom_tag: custom marker
            """,
        )
        pytester.makeconftest(
            """
            import pytest
            from idf_ci.idf_pytest import IdfPytestPlugin

            def pytest_collection_modifyitems(items):
                for item in items:
                    case = IdfPytestPlugin.get_case_by_item(item)
                    assert case is not None
                    # Populate marker caches before adding new markers
                    assert 'generic' in case.all_markers
                    assert case.env_markers == {'generic'}
                    assert case.caseid == 'esp32.default.test_cache_invalidation'

                    item.add_marker(pytest.mark.custom_env)
                    item.add_marker(pytest.mark.qemu)

                    assert 'custom_env' in case.all_markers
                    assert 'qemu' in case.all_markers
                    assert case.env_markers == {'generic', 'custom_env'}
                    assert case.emulator_marker == 'qemu'
                    assert 'custom_env' in case.runner_tags
                    assert case.caseid == 'esp32_qemu.default.test_cache_invalidation'
            """
        )
        pytester.makepyfile(
            """
            import pytest

            @pytest.mark.parametrize('target', ['esp32'], indirect=True)
            @pytest.mark.generic
            def test_cache_invalidation(dut):
                pass
            """
        )
        res = pytester.runpytest('--target', 'esp32', '--collect-only')
        assert res.ret == 0

    def test_collect_error_wrapping_module_not_found_is_mocked(self, pytester):
        pytester.makepyfile(
            """
            import sys
            import pytest
            from idf_ci.idf_pytest.plugin import IdfPytestPlugin

            def test_collect_error_wrapper():
                plugin = IdfPytestPlugin(cli_target='all')

                class FakeMod:
                    def __init__(self):
                        self.calls = 0

                    def _getobj(self):
                        self.calls += 1
                        if self.calls == 1:
                            cause = ModuleNotFoundError("No module named 'wrapped_missing_pkg_xyz'")
                            raise pytest.Collector.CollectError('collection failed') from cause
                        return 'ok'

                gen = plugin.pytest_pycollect_makemodule()
                next(gen)
                try:
                    gen.send(FakeMod())
                except StopIteration as stop:
                    wrapped = stop.value

                sys.modules.pop('wrapped_missing_pkg_xyz', None)
                try:
                    assert wrapped._getobj() == 'ok'
                    assert wrapped.calls == 2
                    assert 'wrapped_missing_pkg_xyz' in sys.modules
                finally:
                    sys.modules.pop('wrapped_missing_pkg_xyz', None)
            """
        )
        res = pytester.runpytest('-p', 'no:idf-ci')
        res.assert_outcomes(passed=1)
