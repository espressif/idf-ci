# SPDX-FileCopyrightText: 2025-2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0

import os
from pathlib import Path
from types import SimpleNamespace
from typing import Union

import pytest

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
