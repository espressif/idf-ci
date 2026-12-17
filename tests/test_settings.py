# SPDX-FileCopyrightText: 2025-2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0

import logging
import os
import re

import pytest
from esp_bool_parser.constants import ALL_TARGETS

from idf_ci.cli import click_cli
from idf_ci.envs import get_env_vars
from idf_ci.settings import CiSettings, DeprecatedConfigWarning


def test_env_vars_follow_runtime_changes(monkeypatch):
    monkeypatch.delenv('PIPELINE_COMMIT_SHA', raising=False)
    assert get_env_vars().PIPELINE_COMMIT_SHA is None

    monkeypatch.setenv('PIPELINE_COMMIT_SHA', 'abc123')
    assert get_env_vars().PIPELINE_COMMIT_SHA == 'abc123'

    monkeypatch.setenv('PIPELINE_COMMIT_SHA', 'def456')
    assert get_env_vars().PIPELINE_COMMIT_SHA == 'def456'


def test_artifact_namespace_must_be_nonempty_when_set(monkeypatch):
    monkeypatch.delenv('IDF_CI_ARTIFACT_NAMESPACE', raising=False)
    assert get_env_vars().IDF_CI_ARTIFACT_NAMESPACE is None

    monkeypatch.setenv('IDF_CI_ARTIFACT_NAMESPACE', 'buildv2')
    assert get_env_vars().IDF_CI_ARTIFACT_NAMESPACE == 'buildv2'

    monkeypatch.setenv('IDF_CI_ARTIFACT_NAMESPACE', '')
    with pytest.raises(ValueError, match='IDF_CI_ARTIFACT_NAMESPACE'):
        get_env_vars()


@pytest.mark.parametrize(
    'ci_source, passed_source, expected',
    [
        (None, None, None),
        ('merge_request_event', None, None),
        ('schedule', None, 'schedule'),
        ('parent_pipeline', 'schedule', 'schedule'),
        ('parent_pipeline', 'merge_request_event', None),
        ('parent_pipeline', None, None),
    ],
)
def test_s3_prefix_pipeline_source(monkeypatch, ci_source, passed_source, expected):
    for name, value in (('CI_PIPELINE_SOURCE', ci_source), ('IDF_CI_ARTIFACT_PIPELINE_SOURCE', passed_source)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    assert get_env_vars().s3_prefix_pipeline_source == expected


@pytest.mark.parametrize(
    'ci_source, passed_source, expected',
    [
        (None, None, None),
        ('merge_request_event', None, 'merge_request_event'),
        ('schedule', None, 'schedule'),
        ('parent_pipeline', 'schedule', 'schedule'),
        ('parent_pipeline', 'merge_request_event', 'merge_request_event'),
        ('parent_pipeline', None, None),
    ],
)
def test_artifact_pipeline_source(monkeypatch, ci_source, passed_source, expected):
    for name, value in (('CI_PIPELINE_SOURCE', ci_source), ('IDF_CI_ARTIFACT_PIPELINE_SOURCE', passed_source)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    assert get_env_vars().artifact_pipeline_source == expected


@pytest.mark.parametrize(
    'ci_source, tag, passed_source, expected',
    [
        ('push', 'v1.0', None, 'tag'),
        ('web', 'v1.0', None, 'tag'),
        (None, 'v1.0', None, 'tag'),
        ('push', None, None, 'push'),
        ('parent_pipeline', 'v1.0', 'schedule', 'schedule'),
    ],
)
def test_pipeline_source_tag(monkeypatch, ci_source, tag, passed_source, expected):
    for name, value in (
        ('CI_PIPELINE_SOURCE', ci_source),
        ('CI_COMMIT_TAG', tag),
        ('IDF_CI_ARTIFACT_PIPELINE_SOURCE', passed_source),
    ):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    assert get_env_vars().artifact_pipeline_source == expected
    assert get_env_vars().s3_prefix_pipeline_source == expected


@pytest.mark.parametrize(
    'source, tag, namespace, expected',
    [
        (None, None, None, 'espressif/esp-idf/abc/'),
        ('merge_request_event', None, 'buildv2', 'espressif/esp-idf/abc_buildv2/'),
        ('push', None, 'buildv2', 'espressif/esp-idf/abc_push_buildv2/'),
        ('push', 'v1.0', 'buildv2', 'espressif/esp-idf/abc_tag_buildv2/'),
        ('schedule', None, None, 'espressif/esp-idf/abc_schedule/'),
        ('web', None, 'clang', 'espressif/esp-idf/abc_web_clang/'),
        ('parent_pipeline', None, 'clang', 'espressif/esp-idf/abc_clang/'),
    ],
)
def test_s3_prefix_includes_pipeline_source(monkeypatch, source, tag, namespace, expected):
    from idf_ci.idf_gitlab.api import ArtifactManager

    monkeypatch.delenv('IDF_CI_ARTIFACT_PIPELINE_SOURCE', raising=False)
    for name, value in (
        ('CI_PIPELINE_SOURCE', source),
        ('CI_COMMIT_TAG', tag),
        ('IDF_CI_ARTIFACT_NAMESPACE', namespace),
    ):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    manager = ArtifactManager.__new__(ArtifactManager)
    manager.settings = CiSettings()
    assert manager._build_s3_prefix('abc') == expected


def test_cli_uses_each_config_file_without_leaking_previous_values(runner, tmp_path):
    first = tmp_path / 'first.toml'
    second = tmp_path / 'second.toml'
    first.write_text('exclude_dirs = ["from-first"]\n')
    second.write_text('exclude_dirs = ["from-second"]\n')

    result = runner.invoke(click_cli, ['--config-file', str(first), 'config', 'show', 'exclude_dirs'])
    assert result.exit_code == 0, result.output
    assert 'from-first' in result.output

    result = runner.invoke(click_cli, ['--config-file', str(second), 'config', 'show', 'exclude_dirs'])
    assert result.exit_code == 0, result.output
    assert 'from-second' in result.output
    assert 'from-first' not in result.output


def test_test_pipeline_job_before_script_extra_default():
    """job_before_script_extra defaults to empty list."""
    assert CiSettings().gitlab.test_pipeline.job_before_script_extra == []


def test_test_pipeline_job_before_script_extra_from_config():
    """job_before_script_extra is loadable from config."""
    settings = CiSettings.model_validate(
        {
            'gitlab': {
                'test_pipeline': {
                    'job_before_script_extra': [
                        'apt-get update',
                        'pip install some-dep',
                    ],
                },
            },
        }
    )
    assert settings.gitlab.test_pipeline.job_before_script_extra == [
        'apt-get update',
        'pip install some-dep',
    ]


def test_default_component_mapping_regexes():
    expected_regexes = [
        '/components/(.+?)/',
        '/common_components/(.+?)/',
    ]
    assert CiSettings().component_mapping_regexes == expected_regexes


def test_default_component_target_regexes():
    expected_regexes = [
        r'(?<![a-z0-9])(' + '|'.join(sorted(ALL_TARGETS, key=len, reverse=True)) + r')(?![a-z0-9])',
    ]
    assert CiSettings().component_target_regexes == expected_regexes


def test_default_component_ignored_file_extensions():
    expected_extensions = [
        '.md',
        '.rst',
        '.yaml',
        '.yml',
        '.py',
    ]
    assert CiSettings().component_ignored_file_extensions == expected_extensions


def test_get_modified_components():
    test_files = [
        'components/wifi/wifi.c',
        'components/bt/bt_main.c',
        'common_components/esp_common/test.c',
        'docs/example.md',  # should be ignored
        'random/file.txt',  # should not match any component
        'components/esp_system/deep/nested/path/file.c',
        'components/what/ever/test_apps/main.c',  # should not match any test_apps
    ]

    expected_components = {'wifi', 'bt', 'esp_common', 'esp_system'}
    assert CiSettings().get_modified_components(test_files) == expected_components


def test_ignored_file_extensions():
    test_files = [
        'components/wifi/README.md',
        'components/bt/docs.rst',
        'components/esp_common/config.yaml',
        'components/test/test.yml',
        'components/utils/util.py',
    ]

    assert CiSettings().get_modified_components(test_files) == set()


def test_extended_component_mapping_regexes():
    settings = CiSettings(
        extend_component_mapping_regexes=[
            '/custom/path/(.+?)/',
        ]
    )

    test_files = [
        'custom/path/my_component/test.c',
        'components/wifi/wifi.c',
    ]

    expected_components = {'my_component', 'wifi'}
    assert settings.get_modified_components(test_files) == expected_components


def test_extended_ignored_extensions():
    settings = CiSettings(
        extend_component_ignored_file_extensions=[
            '.txt',
            '.json',
        ]
    )

    test_files = [
        'components/wifi/test.txt',
        'components/bt/config.json',
        'components/esp_common/main.c',
    ]

    expected_components = {'esp_common'}
    assert settings.get_modified_components(test_files) == expected_components


def test_all_component_mapping_regexes():
    patterns = CiSettings().all_component_mapping_regexes
    assert len(patterns) == 2

    components_pattern = next(pattern for pattern in patterns if pattern.pattern == '/components/(.+?)/')
    match = components_pattern.search('/components/test_component/test.c')
    assert match is not None
    assert match.group(1) == 'test_component'

    common_pattern = next(pattern for pattern in patterns if pattern.pattern == '/common_components/(.+?)/')
    common_match = common_pattern.search('/common_components/esp_common/test.c')
    assert common_match is not None
    assert common_match.group(1) == 'esp_common'


def test_all_component_target_regexes():
    settings = CiSettings(
        extend_component_target_regexes=[
            r'(?<![a-z0-9])(linux)(?![a-z0-9])',
        ]
    )
    patterns = settings.all_component_target_regexes
    assert len(patterns) == 2

    default_pattern = next(pattern for pattern in patterns if 'esp32' in pattern.pattern)
    assert default_pattern.search('/components/test/esp32/main.c')

    extended_pattern = next(pattern for pattern in patterns if 'linux' in pattern.pattern)
    match = extended_pattern.search('/components/test/linux/main.c')
    assert match is not None
    assert match.group(1) == 'linux'


def test_component_mapping_with_absolute_paths():
    abs_path = os.path.abspath('components/wifi/wifi.c')
    components = CiSettings().get_modified_components([abs_path])
    assert components == {'wifi'}


def test_ci_config_file_option(tmp_path, runner):
    custom_config = tmp_path / 'custom_ci_config.toml'
    with open(custom_config, 'w') as f:
        f.write("""
extend_component_mapping_regexes = [
    '/custom/path/(.+?)/'
]

component_ignored_file_extensions = [
    '.custom'
]
""")
    runner.invoke(click_cli, ['--config-file', custom_config, 'build', 'init'])
    runner.invoke(click_cli, ['--config-file', custom_config, 'test', 'init'])

    result = runner.invoke(click_cli, ['--config-file', custom_config, 'build', 'run'])
    assert result.exit_code == 0
    assert CiSettings.CONFIG_FILE_PATH == custom_config
    assert len(CiSettings().all_component_mapping_regexes) == 3  # default got 2

    CiSettings.CONFIG_FILE_PATH = None  # reset

    # Test with non-existent config file
    non_existent = os.path.join(tmp_path, 'non_existent.toml')
    result = runner.invoke(click_cli, ['--config-file', non_existent])
    assert result.exit_code == 2  # Click returns 2 for parameter validation errors
    assert re.search(r"Error: Invalid value for '-c' / '--config-file': File .* does not exist.", result.output)
    assert len(CiSettings().all_component_mapping_regexes) == 2  # default got 2


def test_toml_bool_is_native_bool_not_tomlkit_bool(tmp_path, runner):
    """Regression test: tomlkit's `Bool` wrapper must be unwrapped to a native bool.

    Without unwrapping, pydantic's strict bool validation rejects tomlkit's `Bool` item
    type (even though it prints/behaves like `True`/`False`), raising: `Input should be
    a valid boolean [type=bool_type, input_value=True, input_type=Bool]`
    """
    custom_config = tmp_path / 'custom_ci_config.toml'
    with open(custom_config, 'w') as f:
        f.write("""
[gitlab.artifacts.s3.configs.debug]
bucket = "test-bucket"
zip_first = true

[gitlab.artifacts.s3.configs.flash]
bucket = "test-bucket"
zip_first = true
""")

    result = runner.invoke(click_cli, ['--config-file', custom_config, 'completions'])
    assert result.exit_code == 0

    settings = CiSettings()
    debug_zip_first = settings.gitlab.artifacts.s3.configs['debug'].zip_first
    flash_zip_first = settings.gitlab.artifacts.s3.configs['flash'].zip_first

    assert debug_zip_first is True
    assert flash_zip_first is True
    assert type(debug_zip_first) is bool
    assert type(flash_zip_first) is bool


def test_ci_profile_not_specified(runner):
    original_config_path = CiSettings.CONFIG_FILE_PATH
    with runner.isolated_filesystem() as tmp_d:
        result = runner.invoke(click_cli, ['build', 'init'])
        assert result.exit_code == 0
        assert CiSettings.CONFIG_FILE_PATH == original_config_path
        assert os.path.exists(tmp_d + os.sep + '.idf_build_apps.toml')


def test_legacy_gitlab_artifact_native_keys_still_work_and_warn(tmp_path, runner):
    custom_config = tmp_path / 'custom_ci_config.toml'
    custom_config.write_text(
        """
[gitlab.artifacts]
build_job_filepatterns = ["legacy-build/**"]
test_job_filepatterns = ["legacy-test/**"]
"""
    )

    with pytest.warns(DeprecatedConfigWarning) as record:
        result = runner.invoke(click_cli, ['--config-file', custom_config, 'completions'])
        settings = CiSettings()

    assert result.exit_code == 0
    assert settings.gitlab.artifacts.native.build_job_filepatterns == ['legacy-build/**']
    assert settings.gitlab.artifacts.native.test_job_filepatterns == ['legacy-test/**']

    messages = [str(w.message) for w in record]
    assert any(
        'Config key `gitlab.artifacts.build_job_filepatterns` is deprecated; '
        'use `gitlab.artifacts.native.build_job_filepatterns` instead.' in msg
        for msg in messages
    )
    assert any(
        'Config key `gitlab.artifacts.test_job_filepatterns` is deprecated; '
        'use `gitlab.artifacts.native.test_job_filepatterns` instead.' in msg
        for msg in messages
    )


def test_new_gitlab_artifact_native_keys_take_precedence_over_legacy():
    with pytest.warns(DeprecatedConfigWarning) as record:
        settings = CiSettings.model_validate(
            {
                'gitlab': {
                    'artifacts': {
                        'build_job_filepatterns': ['legacy-build/**'],
                        'test_job_filepatterns': ['legacy-test/**'],
                        'native': {
                            'build_job_filepatterns': ['native-build/**'],
                            'test_job_filepatterns': ['native-test/**'],
                        },
                    }
                }
            }
        )

    assert (
        'Config key `gitlab.artifacts.build_job_filepatterns` is deprecated and ignored because '
        '`gitlab.artifacts.native.build_job_filepatterns` is also set. '
        'Please use `gitlab.artifacts.native.build_job_filepatterns` only.'
    ) in str(record[0].message)
    assert (
        'Config key `gitlab.artifacts.test_job_filepatterns` is deprecated and ignored because '
        '`gitlab.artifacts.native.test_job_filepatterns` is also set. '
        'Please use `gitlab.artifacts.native.test_job_filepatterns` only.'
    ) in str(record[1].message)

    assert settings.gitlab.artifacts.native.build_job_filepatterns == ['native-build/**']
    assert settings.gitlab.artifacts.native.test_job_filepatterns == ['native-test/**']


class TestEnvVars:
    @pytest.fixture(autouse=True)
    def _cleanup_envs(self):
        yield
        for key in list(os.environ.keys()):
            if key.startswith('TEST_VAR_'):
                del os.environ[key]

    def test_local_runtime_set_by_ci_settings(self, monkeypatch):
        CiSettings(
            local_runtime_envs={
                'TEST_VAR_BOOL': True,  # bool, but env var is always str
                'TEST_VAR_STR': 'test_local_value',
            },
            ci_runtime_envs={
                'TEST_VAR_BOOL': False,
                'TEST_VAR_STR': 'test_ci_value',
            },
            ci_detection_envs=['NON_EXIST_CI'],
        )
        assert os.getenv('TEST_VAR_BOOL') == 'True'
        assert os.getenv('TEST_VAR_STR') == 'test_local_value'

        monkeypatch.setenv('NON_EXIST_CI', '1')
        CiSettings(
            local_runtime_envs={
                'TEST_VAR_BOOL': True,  # bool, but env var is always str
                'TEST_VAR_STR': 'test_local_value',
            },
            ci_runtime_envs={
                'TEST_VAR_BOOL': False,
                'TEST_VAR_STR': 'test_ci_value',
            },
            ci_detection_envs=['NON_EXIST_CI'],
        )
        assert os.getenv('TEST_VAR_BOOL') == 'False'
        assert os.getenv('TEST_VAR_STR') == 'test_ci_value'

    def test_set_by_ci_config_file(self, tmp_path, monkeypatch):
        with open(tmp_path / '.idf_ci.toml', 'w') as f:
            f.write("""
ci_detection_envs=[
    'NON_EXIST_CI'
]

[local_runtime_envs]
TEST_VAR_BOOL = true  # bool, but env var is always str
TEST_VAR_STR = "test_local_value"

[ci_runtime_envs]
TEST_VAR_BOOL = false
TEST_VAR_STR = "test_ci_value"
""")

        CiSettings()
        assert os.getenv('TEST_VAR_BOOL') == 'True'
        assert os.getenv('TEST_VAR_STR') == 'test_local_value'

        monkeypatch.setenv('NON_EXIST_CI', '1')
        CiSettings()
        assert os.getenv('TEST_VAR_BOOL') == 'False'
        assert os.getenv('TEST_VAR_STR') == 'test_ci_value'


class TestEnvLoggingAndSettingsCaching:
    def test_gitlab_env_vars_log_once_per_snapshot_and_reemit_on_change(self, monkeypatch, caplog):
        from idf_ci.envs import get_env_vars

        for key in (
            'IDF_CI_SELECT_ALL_PYTEST_CASES',
            'IDF_CI_SELECT_BY_FILTER_EXPR',
            'IDF_CI_SELECT_BY_TARGETS',
        ):
            monkeypatch.delenv(key, raising=False)

        monkeypatch.setenv('IDF_CI_SELECT_BY_FILTER_EXPR', 'test_alpha')
        monkeypatch.setenv('IDF_CI_SELECT_BY_TARGETS', 'esp32, esp32c3')

        with caplog.at_level(logging.INFO, logger='idf_ci.envs'):
            envs = get_env_vars()
            assert envs.select_by_filter_expr == 'test_alpha'
            assert envs.select_by_filter_expr == 'test_alpha'
            assert envs.select_by_targets == ['esp32', 'esp32c3']
            assert envs.select_by_targets == ['esp32', 'esp32c3']

        msgs = [r.getMessage() for r in caplog.records if r.name == 'idf_ci.envs']
        assert msgs.count('Selecting pytest cases with filter expression: test_alpha') == 1
        assert msgs.count("Selecting targets: ['esp32', 'esp32c3']. ONLY build and test these targets!!!") == 1

        caplog.clear()
        monkeypatch.setenv('IDF_CI_SELECT_ALL_PYTEST_CASES', '1')
        with caplog.at_level(logging.INFO, logger='idf_ci.envs'):
            envs2 = get_env_vars()
            assert envs2.select_all_pytest_cases is True
            assert envs2.select_all_pytest_cases is True
            assert envs2.select_by_filter_expr is None
            assert envs2.select_by_filter_expr is None

        msgs2 = [r.getMessage() for r in caplog.records if r.name == 'idf_ci.envs']
        assert msgs2.count('Selecting all pytest cases since `IDF_CI_SELECT_ALL_PYTEST_CASES=1`') == 1
        assert msgs2.count('Ignoring `IDF_CI_SELECT_BY_FILTER_EXPR` because `IDF_CI_SELECT_ALL_PYTEST_CASES=1`') == 1

    def test_project_root_does_not_spam_debug_log_and_pick_toml_reflects_chdir(self, tmp_path, monkeypatch, caplog):
        from idf_ci.settings import pick_toml_file

        dir_a = tmp_path / 'dir_a'
        dir_b = tmp_path / 'dir_b'
        dir_a.mkdir()
        dir_b.mkdir()
        toml_a = dir_a / '.idf_ci.toml'
        toml_a.write_text('extend_component_mapping_regexes = []\n', encoding='utf-8')

        monkeypatch.chdir(dir_a)
        settings = CiSettings()
        caplog.clear()

        with caplog.at_level(logging.DEBUG, logger='idf_ci.settings'):
            for _ in range(5):
                assert settings.project_root == dir_a.resolve()

        loading_logs = [r for r in caplog.records if 'Loading config file:' in r.getMessage()]
        assert loading_logs == []

        # pick_toml_file reflects newly created .idf_ci.toml and os.chdir()
        assert pick_toml_file(None) == toml_a.resolve()
        monkeypatch.chdir(dir_b)
        assert pick_toml_file(None) is None
        toml_b = dir_b / '.idf_ci.toml'
        toml_b.write_text('', encoding='utf-8')
        assert pick_toml_file(None) == toml_b.resolve()

    def test_regex_caches_invalidate_on_in_place_mutation(self):
        settings = CiSettings()

        mapping_1 = settings.all_component_mapping_regexes
        assert settings.all_component_mapping_regexes is mapping_1
        settings.component_mapping_regexes.append(r'/custom_component/(.+?)/')
        mapping_2 = settings.all_component_mapping_regexes
        assert mapping_2 is not mapping_1
        assert any(p.pattern == r'/custom_component/(.+?)/' for p in mapping_2)

        exclude_1 = settings.all_component_mapping_exclude_regexes
        assert settings.all_component_mapping_exclude_regexes is exclude_1
        settings.component_mapping_exclude_regexes.append(r'^custom_exclude/')
        exclude_2 = settings.all_component_mapping_exclude_regexes
        assert exclude_2 is not exclude_1
        assert any(p.pattern == r'^custom_exclude/' for p in exclude_2)

        target_1 = settings.all_component_target_regexes
        assert settings.all_component_target_regexes is target_1
        settings.component_target_regexes.append(r'custom_target_(\w+)')
        target_2 = settings.all_component_target_regexes
        assert target_2 is not target_1
        assert any(p.pattern == r'custom_target_(\w+)' for p in target_2)
