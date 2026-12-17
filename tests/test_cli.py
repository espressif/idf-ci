# SPDX-FileCopyrightText: 2025-2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0

import json
import logging
import os
import textwrap
from pathlib import Path
from types import SimpleNamespace
from typing import Union

import pytest
from conftest import create_project

from idf_ci.cli import click_cli, config_group
from idf_ci.settings import CiSettings, DeprecatedConfigWarning


@pytest.mark.parametrize(
    'command, default_file, specific_file',
    [
        (['build', 'init'], '.idf_build_apps.toml', 'custom_build.toml'),
        (['init'], '.idf_ci.toml', 'custom_ci.toml'),
        (['test', 'init'], 'pytest.ini', 'custom_test.ini'),
    ],
)
def test_init_commands(runner, tmp_dir, command, default_file, specific_file):
    # Test init command with default path
    with runner.isolated_filesystem():
        result = runner.invoke(click_cli, [*command, '--path', tmp_dir])
        assert result.exit_code == 0
        assert f'Created {os.path.join(tmp_dir, default_file)}' in result.output
        assert os.path.exists(os.path.join(tmp_dir, default_file))

    # Test init command with specific file path
    specific_path = os.path.join(tmp_dir, specific_file)
    result = runner.invoke(click_cli, [*command, '--path', specific_path])
    assert result.exit_code == 0
    assert f'Created {specific_path}' in result.output
    assert os.path.exists(specific_path)


def test_completions(runner):
    result = runner.invoke(click_cli, ['completions'])
    assert result.exit_code == 0
    assert 'To enable autocomplete run the following command:' in result.output
    assert 'Bash:' in result.output
    assert 'Zsh:' in result.output
    assert 'Fish:' in result.output


def test_init_but_already_exists(runner, tmp_dir):
    build_profile_path = Path(tmp_dir) / '.idf_build_apps.toml'
    ci_profile_path = Path(tmp_dir) / '.idf_ci.toml'
    pytest_ini_path = Path(tmp_dir) / 'pytest.ini'

    build_profile_path.write_text('# custom build config\n')
    ci_profile_path.write_text('# custom ci config\n')
    pytest_ini_path.write_text('# custom pytest config\n')

    result = runner.invoke(click_cli, ['build', 'init', '--path', tmp_dir])
    assert result.exit_code == 0
    assert 'already exists' in result.output
    assert build_profile_path.read_text() == '# custom build config\n'

    result = runner.invoke(click_cli, ['init', '--path', tmp_dir])
    assert result.exit_code == 0
    assert 'already exists' in result.output
    assert ci_profile_path.read_text() == '# custom ci config\n'

    result = runner.invoke(click_cli, ['test', 'init', '--path', tmp_dir])
    assert result.exit_code == 0
    assert 'already exists' in result.output
    assert pytest_ini_path.read_text() == '# custom pytest config\n'


def test_config_explain_without_python_38_typing_attributes(monkeypatch, runner):
    # Python 3.7 lacks typing.Literal, get_origin, and get_args.
    monkeypatch.setattr(config_group, 't', SimpleNamespace(Union=Union))

    result = runner.invoke(click_cli, ['config', 'explain', 'gitlab.build_pipeline.job_tags'])
    assert result.exit_code == 0, result.output
    assert 'Type: list[str]' in result.output


class TestConfig:
    def test_config_nested_assignment_with_spaces(self, runner):
        result = runner.invoke(
            click_cli,
            ['--config', 'gitlab.build_pipeline.runs_per_job = 10', 'completions'],
        )
        assert result.exit_code == 0

        settings = CiSettings()
        assert settings.gitlab.build_pipeline.runs_per_job == 10

    def test_config_multiple_overrides_merged(self, runner):
        result = runner.invoke(
            click_cli,
            [
                '--config',
                'gitlab.build_pipeline.runs_per_job=10',
                '--config',
                'gitlab.build_pipeline.workflow_name="A"',
                'completions',
            ],
        )
        assert result.exit_code == 0

        settings = CiSettings()
        assert settings.gitlab.build_pipeline.runs_per_job == 10
        assert settings.gitlab.build_pipeline.workflow_name == 'A'

    def test_config_legacy_artifact_native_override_still_works(self, runner):
        with pytest.warns(DeprecatedConfigWarning, match='gitlab\\.artifacts\\.build_job_filepatterns'):
            result = runner.invoke(
                click_cli,
                [
                    '--config',
                    'gitlab.artifacts.build_job_filepatterns = ["legacy-build/**"]',
                    'completions',
                ],
            )
        assert result.exit_code == 0

        settings = CiSettings()
        assert settings.gitlab.artifacts.native.build_job_filepatterns == ['legacy-build/**']

    def test_config_invalid_value_errors(self, runner):
        result = runner.invoke(
            click_cli,
            ['--config', 'gitlab.build_pipeline.runs_per_job = not_a_literal', 'completions'],
        )
        assert result.exit_code != 0
        assert 'Failed to parse value in --config `gitlab.build_pipeline.runs_per_job = not_a_literal`' in result.output

    def test_config_invalid_format_errors(self, runner):
        result = runner.invoke(click_cli, ['--config', 'abc', 'completions'])
        assert result.exit_code != 0
        assert 'Invalid --config entry `abc`' in result.output

    def test_config_empty_key_errors(self, runner):
        result = runner.invoke(click_cli, ['--config', ' = 1', 'completions'])
        assert result.exit_code != 0
        assert 'Empty key in --config assignment' in result.output


class TestCollectCliStdoutStderrSeparation:
    @pytest.fixture(autouse=True)
    def _enable_logging(self):
        prev_disable = logging.root.manager.disable
        logging.disable(logging.NOTSET)
        try:
            yield
        finally:
            logging.disable(prev_disable)

    def test_test_collect_stdout_purity_and_debug_preserved(self, tmp_path: Path, runner):
        create_project('app1', tmp_path)
        (tmp_path / 'pytest.ini').write_text(
            '[pytest]\nlog_cli = True\nlog_cli_level = INFO\n',
            encoding='utf-8',
        )
        (tmp_path / 'test_cli_tc_sample.py').write_text(
            'import pytest\n'
            'import missing_cli_pkg_xyz\n'
            '\n'
            "@pytest.mark.parametrize('target', ['esp32'], indirect=True)\n"
            'def test_ok(dut):\n'
            '    pass\n'
            '\n'
            "@pytest.mark.parametrize('x', [1, 2])\n"
            'def test_no_target(x):\n'
            '    pass\n',
            encoding='utf-8',
        )

        # Default (INFO): stdout is strictly grouped output; diagnostics/summary go to stderr
        res_raw = runner.invoke(click_cli, ['test', 'collect'])
        assert res_raw.exit_code == 0, res_raw.stderr
        assert res_raw.stdout.strip() == 'esp32: 1 cases\n\tesp32.default.test_ok'
        assert 'Mocking missing package during collection: missing_cli_pkg_xyz' in res_raw.stderr
        assert res_raw.stderr.count('No "target" defined') == 1
        assert 'Collected 1 pytest cases in' in res_raw.stderr
        assert 'Collected 1 test cases across 1 groups in' in res_raw.stderr
        assert 'Mocking missing package' not in res_raw.stdout
        assert 'Collected ' not in res_raw.stdout

        # --format github: stdout is strictly valid JSON
        res_gh = runner.invoke(click_cli, ['test', 'collect', '--format', 'github'])
        assert res_gh.exit_code == 0, res_gh.stderr
        parsed_gh = json.loads(res_gh.stdout)
        assert len(parsed_gh['include']) == 1

        # --debug: preserves DEBUG level despite pytest.ini log_cli_level = INFO
        res_dbg = runner.invoke(click_cli, ['--debug', 'test', 'collect'])
        assert res_dbg.exit_code == 0, res_dbg.stderr
        assert 'Collecting pytest test cases with args:' in res_dbg.stderr
        assert res_dbg.stdout.strip() == 'esp32: 1 cases\n\tesp32.default.test_ok'

    def test_build_collect_stdout_purity_json_and_html(self, tmp_path: Path, runner):
        app_dir = create_project('app1', tmp_path)
        (tmp_path / '.idf_build_apps.toml').write_text(
            textwrap.dedent("""
                config = ["=default"]
            """),
            encoding='utf-8',
        )
        (tmp_path / 'pytest.ini').write_text('[pytest]\nlog_cli_level = INFO\n', encoding='utf-8')
        (app_dir / 'test_cli_bc_sample.py').write_text(
            'import pytest\n'
            "@pytest.mark.parametrize('target', ['esp32'], indirect=True)\n"
            'def test_ok(dut):\n'
            '    pass\n',
            encoding='utf-8',
        )

        res_json = runner.invoke(click_cli, ['build', 'collect', '-p', str(tmp_path)])
        assert res_json.exit_code == 0, res_json.stderr
        payload = json.loads(res_json.stdout)
        assert payload['summary']['total_projects'] == 1
        assert payload['summary']['total_test_cases'] == 1
        assert 'Collected 1 projects,' in res_json.stderr
        assert 'Collected 1 projects,' not in res_json.stdout

        res_html = runner.invoke(click_cli, ['build', 'collect', '-p', str(tmp_path), '--format', 'html'])
        assert res_html.exit_code == 0, res_html.stderr
        assert '<html' in res_html.stdout.lower()
        assert 'Collected 1 projects,' in res_html.stderr
        assert 'Collected 1 projects,' not in res_html.stdout
