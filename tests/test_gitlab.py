# SPDX-FileCopyrightText: 2025-2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0

import os

import pytest
import yaml
from jinja2 import Environment

from idf_ci.cli import click_cli
from idf_ci.idf_gitlab import ArtifactManager
from idf_ci.idf_gitlab.pipeline import _parallel_count
from idf_ci.idf_gitlab.pipeline import test_child_pipeline as generate_test_child_pipeline
from idf_ci.idf_gitlab.scripts import pipeline_variables
from idf_ci.idf_pytest.models import GroupedPytestCases
from idf_ci.settings import CiSettings, _refresh_ci_settings


class TestPipelineVariables:
    @pytest.fixture(autouse=True)
    def setup_clean_env(self, monkeypatch):
        for env_var in [var for var in os.environ if var.startswith(('CI_', 'IDF_CI_'))]:
            monkeypatch.delenv(env_var, raising=False)

    def test_non_mr_pipeline(self, monkeypatch):
        monkeypatch.setenv('CI_COMMIT_SHA', '12345abcde')

        assert pipeline_variables() == {
            'IDF_CI_SELECT_ALL_PYTEST_CASES': '1',
            'PIPELINE_COMMIT_SHA': '12345abcde',
        }

    def test_mr_python_constraint(self, monkeypatch):
        monkeypatch.setenv('CI_MERGE_REQUEST_IID', '123')
        monkeypatch.setenv('CI_COMMIT_SHA', 'bcdefa54321')
        monkeypatch.setenv('CI_MERGE_REQUEST_SOURCE_BRANCH_SHA', 'abcdef12345')
        monkeypatch.setenv('CI_PYTHON_CONSTRAINT_BRANCH', 'some-branch')

        assert pipeline_variables() == {
            'IDF_CI_SELECT_ALL_PYTEST_CASES': '1',
            'PIPELINE_COMMIT_SHA': 'abcdef12345',
        }

    def test_mr_build_all_apps(self, monkeypatch):
        monkeypatch.setenv('CI_MERGE_REQUEST_IID', '123')
        monkeypatch.setenv('CI_COMMIT_SHA', 'bcdefa54321')
        monkeypatch.setenv('CI_MERGE_REQUEST_SOURCE_BRANCH_SHA', 'abcdef12345')
        monkeypatch.setenv('CI_MERGE_REQUEST_LABELS', 'BUILD_AND_TEST_ALL_APPS,some-other-label')

        assert pipeline_variables() == {
            'IDF_CI_SELECT_ALL_PYTEST_CASES': '1',
            'PIPELINE_COMMIT_SHA': 'abcdef12345',
        }

    def test_mr_test_filters(self, monkeypatch):
        monkeypatch.setenv('CI_MERGE_REQUEST_IID', '123')
        monkeypatch.setenv('CI_COMMIT_SHA', 'bcdefa54321')
        monkeypatch.setenv('CI_MERGE_REQUEST_SOURCE_BRANCH_SHA', 'abcdef12345')
        monkeypatch.setenv(
            'CI_MERGE_REQUEST_DESCRIPTION',
            '## Dynamic Pipeline Configuration\n\n'
            '```yaml\n'
            'Test Case Filters:\n'
            '  - filter1\n'
            '  - filter2\n'
            '```\n\n'
            'Some other text',
        )

        assert pipeline_variables() == {
            'IDF_CI_SELECT_BY_FILTER_EXPR': 'filter1 or filter2',
            'IDF_CI_IS_DEBUG_PIPELINE': '1',
            'PIPELINE_COMMIT_SHA': 'abcdef12345',
        }

    def test_mr_no_special_conditions(self, monkeypatch):
        monkeypatch.setenv('CI_MERGE_REQUEST_IID', '123')
        monkeypatch.setenv('CI_COMMIT_SHA', 'bcdefa54321')
        monkeypatch.setenv('CI_MERGE_REQUEST_SOURCE_BRANCH_SHA', 'abcdef12345')

        assert pipeline_variables() == {'PIPELINE_COMMIT_SHA': 'abcdef12345'}

    def test_no_env_vars(self):
        assert pipeline_variables() == {'IDF_CI_SELECT_ALL_PYTEST_CASES': '1'}

    def test_explicit_selection_controls_are_forwarded_to_dotenv(self, monkeypatch, runner):
        monkeypatch.setenv('CI_MERGE_REQUEST_IID', '123')
        monkeypatch.setenv('IDF_CI_SELECT_BY_FILTER_EXPR', 'wifi or ethernet')
        monkeypatch.setenv('IDF_CI_SELECT_ALL_PYTEST_CASES', '0')
        monkeypatch.setenv('IDF_CI_SKIP_TARGET_TEST_JOBS', '1')
        monkeypatch.setenv('IDF_CI_SELECT_BY_TARGETS', 'esp32,esp32s3')

        result = runner.invoke(click_cli, ['gitlab', 'pipeline-variables'])

        assert result.exit_code == 0, result.output
        assert set(result.output.splitlines()) == {
            'IDF_CI_SELECT_BY_FILTER_EXPR=wifi or ethernet',
            'IDF_CI_SELECT_ALL_PYTEST_CASES=0',
            'IDF_CI_SKIP_TARGET_TEST_JOBS=1',
            'IDF_CI_SELECT_BY_TARGETS=esp32,esp32s3',
        }

    def test_non_mr_default_overrides_forwarded_selection(self, monkeypatch):
        monkeypatch.delenv('CI_MERGE_REQUEST_IID', False)
        monkeypatch.setenv('IDF_CI_SELECT_ALL_PYTEST_CASES', '0')
        monkeypatch.setenv('IDF_CI_SKIP_TARGET_TEST_JOBS', '0')

        assert pipeline_variables() == {
            'IDF_CI_SELECT_ALL_PYTEST_CASES': '1',  # since it's non-MR pipeline
            'IDF_CI_SKIP_TARGET_TEST_JOBS': '0',
        }

    def test_non_mr_preserves_explicit_filter_expr(self, monkeypatch):
        monkeypatch.setenv('CI_COMMIT_SHA', '12345abcde')
        monkeypatch.setenv('IDF_CI_SELECT_BY_FILTER_EXPR', 'jtag')

        assert pipeline_variables() == {
            'IDF_CI_SELECT_BY_FILTER_EXPR': 'jtag',
            'PIPELINE_COMMIT_SHA': '12345abcde',
        }

    def test_non_mr_forwards_explicit_select_all_with_filter_expr(self, monkeypatch):
        monkeypatch.setenv('CI_COMMIT_SHA', '12345abcde')
        monkeypatch.setenv('IDF_CI_SELECT_BY_FILTER_EXPR', 'jtag')
        monkeypatch.setenv('IDF_CI_SELECT_ALL_PYTEST_CASES', '1')

        assert pipeline_variables() == {
            'IDF_CI_SELECT_BY_FILTER_EXPR': 'jtag',
            'IDF_CI_SELECT_ALL_PYTEST_CASES': '1',
            'PIPELINE_COMMIT_SHA': '12345abcde',
        }

    def test_mr_description_overrides_forwarded_filters(self, monkeypatch):
        monkeypatch.setenv('CI_MERGE_REQUEST_IID', '123')
        monkeypatch.setenv('IDF_CI_SELECT_BY_FILTER_EXPR', 'old_filter')
        monkeypatch.setenv('IDF_CI_SELECT_BY_TARGETS', 'esp32')
        monkeypatch.setenv(
            'CI_MERGE_REQUEST_DESCRIPTION',
            '## Dynamic Pipeline Configuration\n\n'
            '```yaml\n'
            'Test Case Filters:\n'
            '  - new_filter\n'
            'Select by Targets:\n'
            '  - esp32s3\n'
            '```',
        )

        assert pipeline_variables() == {
            'IDF_CI_SELECT_BY_FILTER_EXPR': 'new_filter',
            'IDF_CI_SELECT_BY_TARGETS': 'esp32s3',
            'IDF_CI_IS_DEBUG_PIPELINE': '1',
        }


def test_get_s3_path_preserves_nested_relative_path_from_config_root(tmp_path, monkeypatch):
    repo_root = tmp_path
    nested_cwd = repo_root / 'examples' / 'get-started'
    build_dir = nested_cwd / 'hello_world' / 'build_esp32_default'
    build_dir.mkdir(parents=True)
    (repo_root / '.idf_ci.toml').write_text(
        """
[gitlab]
project = "espressif/esp-idf"

[gitlab.artifacts.s3]
enable = true
"""
    )

    monkeypatch.chdir(nested_cwd)
    monkeypatch.delenv('IDF_PATH', raising=False)
    _refresh_ci_settings()

    s3_path = ArtifactManager()._get_s3_path('espressif/esp-idf/1/', build_dir / 'flash.zip')

    assert s3_path == 'espressif/esp-idf/1/examples/get-started/hello_world/build_esp32_default/flash.zip'


class TestTestPipelineJobTemplate:
    """Test job template rendering for the test child pipeline."""

    def test_job_before_script_extra_rendered_in_template(self):
        """Extra before_script commands are appended in the rendered test job template."""
        settings = CiSettings.model_validate(
            {
                'gitlab': {
                    'test_pipeline': {
                        'job_before_script_extra': [
                            'apt-get update',
                            'pip install some-test-dep',
                        ],
                    },
                },
            }
        )
        env = Environment()
        template = env.from_string(settings.gitlab.test_pipeline.job_template_jinja)
        rendered = template.render(settings=settings)

        assert 'before_script:' in rendered
        assert '- pip install -U idf-ci' in rendered
        assert '- apt-get update' in rendered
        assert '- pip install some-test-dep' in rendered

    def test_job_before_script_extra_empty_keeps_only_default(self):
        """With no extra commands, before_script contains only the default pip install."""
        settings = CiSettings()
        env = Environment()
        template = env.from_string(settings.gitlab.test_pipeline.job_template_jinja)
        rendered = template.render(settings=settings)

        parsed = yaml.safe_load(rendered)
        job_template = parsed[settings.gitlab.test_pipeline.job_template_name]
        assert job_template['before_script'] == ['pip install -U idf-ci']


def test_rendered_gitlab_pipelines_include_job_name_suffixes_and_artifacts():
    """Rendered build and test pipeline YAMLs keep suffix references and artifact wiring consistent."""
    settings = CiSettings.model_validate(
        {
            'gitlab': {
                'build_pipeline': {
                    'job_name_suffix': ':build-sfx',
                    'job_image': 'custom-build:1',
                },
                'test_pipeline': {
                    'job_name_suffix': ':test-sfx',
                    'job_image': 'custom-test:2',
                },
            },
        }
    )
    env = Environment()

    build_jobs = env.from_string(settings.gitlab.build_pipeline.jobs_jinja).render(
        settings=settings,
        test_related_apps_count=1,
        test_related_parallel_count=1,
        non_test_related_apps_count=1,
        non_test_related_parallel_count=1,
    )
    build_rendered = env.from_string(settings.gitlab.build_pipeline.yaml_jinja).render(
        settings=settings,
        job_template='',
        jobs=build_jobs,
        test_related_apps_count=1,
    )
    build_pipeline = yaml.safe_load(build_rendered)
    assert build_pipeline['workflow']['name'] == settings.gitlab.build_pipeline.workflow_name

    build_test_job = build_pipeline['build_test_related_apps:build-sfx']
    build_non_test_job = build_pipeline['build_non_test_related_apps:build-sfx']
    generate_test_pipeline_job = build_pipeline['generate_test_child_pipeline:build-sfx']
    trigger_test_pipeline_job = build_pipeline['test-child-pipeline:build-sfx']

    assert build_test_job['extends'] == settings.gitlab.build_pipeline.job_template_name
    assert 'after_script' not in build_test_job
    assert build_test_job['needs'] == [
        {
            'pipeline': '$PARENT_PIPELINE_ID',
            'job': 'generate_build_child_pipeline',
        },
        {
            'pipeline': '$PARENT_PIPELINE_ID',
            'job': 'pipeline_variables',
        },
    ]
    assert build_non_test_job['extends'] == settings.gitlab.build_pipeline.job_template_name
    assert 'after_script' not in build_non_test_job
    assert generate_test_pipeline_job['needs'] == [
        'build_test_related_apps:build-sfx',
        {'pipeline': '$PARENT_PIPELINE_ID', 'job': 'pipeline_variables'},
    ]
    assert generate_test_pipeline_job['artifacts']['paths'] == [
        *settings.gitlab.artifacts.native.build_job_filepatterns,
        settings.gitlab.test_pipeline.yaml_filename,
    ]
    gate = build_pipeline['all_build_succeeded:build-sfx']
    assert gate['extends'] == settings.gitlab.build_pipeline.job_template_name
    assert gate['stage'] == '.post'
    assert gate['when'] == 'on_success'
    assert gate['dependencies'] == []
    assert gate['artifacts'] is None
    assert gate['before_script'] == []
    assert gate['after_script'] == []
    assert gate['script'] == ['echo "all build jobs succeeded"']
    assert 'needs' not in gate
    assert trigger_test_pipeline_job['needs'] == [
        'generate_test_child_pipeline:build-sfx',
        {'job': 'all_build_succeeded:build-sfx', 'artifacts': False},
    ]
    assert 'after_script' not in trigger_test_pipeline_job
    assert trigger_test_pipeline_job['trigger']['include'] == [
        {
            'artifact': settings.gitlab.test_pipeline.yaml_filename,
            'job': 'generate_test_child_pipeline:build-sfx',
        }
    ]
    generate_script = '\n'.join(generate_test_pipeline_job['script'])
    assert """--config 'gitlab.build_pipeline.job_name_suffix=":build-sfx"'""" in generate_script
    assert """--config 'gitlab.build_pipeline.job_image="custom-build:1"'""" in generate_script
    assert """--config 'gitlab.test_pipeline.job_name_suffix=":test-sfx"'""" in generate_script
    assert """--config 'gitlab.test_pipeline.job_image="custom-test:2"'""" in generate_script

    test_jobs = env.from_string(settings.gitlab.test_pipeline.jobs_jinja).render(
        settings=settings,
        jobs=[
            {
                'name': 'esp32 - generic',
                'tags': ['esp32', 'generic'],
                'parallel_count': 1,
                'nodes': '"\'tests/test_example.py::test_case\'"',
            }
        ],
    )
    test_rendered = env.from_string(settings.gitlab.test_pipeline.yaml_jinja).render(
        settings=settings,
        default_template=env.from_string(settings.gitlab.test_pipeline.job_template_jinja).render(settings=settings),
        jobs=test_jobs,
        extra_jobs='',
    )
    test_pipeline = yaml.safe_load(test_rendered)
    assert test_pipeline['workflow']['name'] == settings.gitlab.test_pipeline.workflow_name

    default_test_template = test_pipeline[settings.gitlab.test_pipeline.job_template_name]
    test_job = test_pipeline['esp32 - generic:test-sfx']

    assert default_test_template['image'] == 'custom-test:2'
    assert default_test_template['needs'] == [
        {
            'pipeline': '$PARENT_PIPELINE_ID',
            'job': 'generate_test_child_pipeline:build-sfx',
        }
    ]
    assert default_test_template['artifacts']['paths'] == settings.gitlab.artifacts.native.test_job_filepatterns
    assert test_job['extends'] == [settings.gitlab.test_pipeline.job_template_name]
    assert test_job['tags'] == ['esp32', 'generic']
    assert test_job['variables']['nodes'] == "'tests/test_example.py::test_case'"


def test_generate_test_child_pipeline_forwards_empty_suffixes():
    """Empty suffixes are forwarded with the same quoting and leave job names unsuffixed."""
    settings = CiSettings()
    env = Environment()
    build_rendered = env.from_string(settings.gitlab.build_pipeline.yaml_jinja).render(
        settings=settings,
        job_template='',
        jobs='',
        test_related_apps_count=1,
    )
    generate_script = '\n'.join(yaml.safe_load(build_rendered)['generate_test_child_pipeline']['script'])

    assert """--config 'gitlab.build_pipeline.job_name_suffix=""'""" in generate_script
    assert """--config 'gitlab.build_pipeline.job_image="espressif/idf:latest"'""" in generate_script
    assert """--config 'gitlab.test_pipeline.job_name_suffix=""'""" in generate_script
    assert """--config 'gitlab.test_pipeline.job_image="python:3-slim"'""" in generate_script


class _FakeItem:
    def __init__(self, nodeid: str):
        self.nodeid = nodeid


class _FakeCase:
    def __init__(self, target_selector, env_selector, runner_tags, nodeid):
        self.target_selector = target_selector
        self.env_selector = env_selector
        self.runner_tags = tuple(runner_tags)
        self.item = _FakeItem(nodeid)


def _grouped_cases(*cases):
    return GroupedPytestCases(list(cases))


def _write_test_pipeline(monkeypatch, settings, tmp_path, cases):
    monkeypatch.setattr('idf_ci.idf_gitlab.pipeline.get_ci_settings', lambda: settings)
    yaml_output = tmp_path / 'test_child_pipeline.yml'
    generate_test_child_pipeline(str(yaml_output), cases=cases)
    return yaml.safe_load(yaml_output.read_text())


def test_clang_test_jobs_use_matching_toolchain_and_artifact_namespace(monkeypatch, tmp_path):
    monkeypatch.setattr('idf_ci.idf_gitlab.pipeline.FindArguments', lambda: 1 / 0)
    settings = CiSettings.model_validate(
        {
            'gitlab': {
                'build_enabled_toolchains': ['gcc', 'clang'],
                'test_enabled_toolchains': ['gcc', 'clang'],
            }
        }
    )
    monkeypatch.setattr('idf_ci.idf_gitlab.pipeline.get_ci_settings', lambda: settings)
    output = tmp_path / 'test_child_pipeline_clang.yml'
    generate_test_child_pipeline(
        str(output),
        toolchain='clang',
        cases=_grouped_cases(_FakeCase('esp32', 'generic', ['esp32', 'generic'], 'tests/test_example.py::test_case')),
    )
    pipeline = yaml.safe_load(output.read_text())
    assert pipeline['workflow']['name'] == 'Test Child Pipeline (clang)'
    assert pipeline['variables'] == {'IDF_TOOLCHAIN': 'clang', 'IDF_CI_ARTIFACT_NAMESPACE': 'clang'}
    assert pipeline['esp32 - generic']['variables']['nodes'] == "'tests/test_example.py::test_case'"


def test_clang_test_jobs_keep_effective_variant_namespace(monkeypatch, tmp_path):
    monkeypatch.setenv('IDF_CI_ARTIFACT_NAMESPACE', 'buildv2_clang')
    output = tmp_path / 'test_child_pipeline_clang.yml'
    generate_test_child_pipeline(
        str(output),
        toolchain='clang',
        cases=_grouped_cases(_FakeCase('esp32', 'generic', ['esp32', 'generic'], 'tests/test_example.py::test_case')),
    )
    pipeline = yaml.safe_load(output.read_text())
    assert pipeline['workflow']['name'] == 'Test Child Pipeline (clang / buildv2_clang)'
    assert pipeline['variables'] == {'IDF_TOOLCHAIN': 'clang', 'IDF_CI_ARTIFACT_NAMESPACE': 'buildv2_clang'}
    assert pipeline['esp32 - generic']['variables']['IDF_CI_ARTIFACT_NAMESPACE'] == 'buildv2_clang'


@pytest.mark.parametrize(
    'ci_source, passed_source, expected',
    [
        ('parent_pipeline', 'schedule', 'schedule'),
        # no suffix in the S3 prefix, but must still be passed down
        ('merge_request_event', None, 'merge_request_event'),
        ('tag', None, 'tag'),
    ],
)
def test_test_child_pipeline_passes_pipeline_source(monkeypatch, tmp_path, ci_source, passed_source, expected):
    if ci_source == 'tag':
        monkeypatch.setenv('CI_PIPELINE_SOURCE', 'push')
        monkeypatch.setenv('CI_COMMIT_TAG', 'v1.0')
    else:
        monkeypatch.setenv('CI_PIPELINE_SOURCE', ci_source)
        monkeypatch.delenv('CI_COMMIT_TAG', raising=False)
    if passed_source:
        monkeypatch.setenv('IDF_CI_ARTIFACT_PIPELINE_SOURCE', passed_source)
    else:
        monkeypatch.delenv('IDF_CI_ARTIFACT_PIPELINE_SOURCE', raising=False)
    output = tmp_path / 'test_child_pipeline.yml'
    generate_test_child_pipeline(
        str(output),
        cases=_grouped_cases(_FakeCase('esp32', 'generic', ['esp32', 'generic'], 'tests/test_example.py::test_case')),
    )
    pipeline = yaml.safe_load(output.read_text())
    assert pipeline['variables']['IDF_CI_ARTIFACT_PIPELINE_SOURCE'] == expected
    assert pipeline['esp32 - generic']['variables']['IDF_CI_ARTIFACT_PIPELINE_SOURCE'] == expected


def test_test_jobs_extend_templates_for_environment_markers(monkeypatch, tmp_path):
    settings = CiSettings.model_validate(
        {'gitlab': {'test_pipeline': {'extra_extends_by_env_marker': {'ethernet_stress': ['.timeout_4h_template']}}}}
    )
    pipeline = _write_test_pipeline(
        monkeypatch,
        settings,
        tmp_path,
        _grouped_cases(
            _FakeCase('esp32', 'ethernet_stress', ['esp32', 'ethernet_stress'], 'test_ethernet.py::test_stress'),
            _FakeCase('esp32', 'generic', ['esp32', 'generic'], 'test_ethernet.py::test_generic'),
        ),
    )

    assert pipeline['esp32 - ethernet_stress']['extends'] == ['.default_test_settings', '.timeout_4h_template']
    assert pipeline['esp32 - generic']['extends'] == ['.default_test_settings']


class TestExtraJobsJinja:
    def test_empty_fragment_keeps_generated_jobs_only(self, monkeypatch, tmp_path):
        settings = CiSettings()
        pipeline = _write_test_pipeline(
            monkeypatch,
            settings,
            tmp_path,
            _grouped_cases(_FakeCase('esp32', 'generic', ['esp32', 'generic'], 'tests/test_example.py::test_case')),
        )

        assert 'esp32 - generic' in pipeline
        assert list(pipeline) == [
            'workflow',
            'variables',
            settings.gitlab.test_pipeline.job_template_name,
            'esp32 - generic',
        ]

    def test_rendered_conditional_fragment_appends_job(self, monkeypatch, tmp_path):
        settings = CiSettings.model_validate(
            {
                'gitlab': {
                    'test_pipeline': {
                        'job_name_suffix': ':idf-latest',
                        'extra_jobs_jinja': """
{% if settings.gitlab.test_pipeline.job_name_suffix == ":idf-latest" %}
coverage{{ settings.gitlab.test_pipeline.job_name_suffix }}:
  needs:
    - job: "esp32 - generic{{ settings.gitlab.test_pipeline.job_name_suffix }}"
  image: "{{ settings.gitlab.test_pipeline.job_image }}"
  script:
    - generate-coverage
{% endif %}
""",
                    },
                },
            }
        )
        pipeline = _write_test_pipeline(
            monkeypatch,
            settings,
            tmp_path,
            _grouped_cases(_FakeCase('esp32', 'generic', ['esp32', 'generic'], 'tests/test_example.py::test_case')),
        )

        assert list(pipeline)[-1] == 'coverage:idf-latest'
        assert pipeline['coverage:idf-latest']['needs'] == [{'job': 'esp32 - generic:idf-latest'}]
        assert pipeline['coverage:idf-latest']['image'] == settings.gitlab.test_pipeline.job_image
        assert pipeline['coverage:idf-latest']['script'] == ['generate-coverage']

    def test_fake_pass_skips_extra_jobs(self, monkeypatch, tmp_path):
        settings = CiSettings.model_validate(
            {
                'gitlab': {
                    'test_pipeline': {
                        'extra_jobs_jinja': """
coverage:
  script:
    - generate-coverage
""",
                    },
                },
            }
        )
        pipeline = _write_test_pipeline(monkeypatch, settings, tmp_path, GroupedPytestCases([]))

        assert pipeline['fake_pass']['script'] == ['echo "skip the entire child pipeline"']
        assert 'coverage' not in pipeline


class TestJobVariablesJinja:
    def test_empty_output_keeps_only_nodes(self, monkeypatch, tmp_path):
        settings = CiSettings()
        pipeline = _write_test_pipeline(
            monkeypatch,
            settings,
            tmp_path,
            _grouped_cases(_FakeCase('esp32', 'generic', ['esp32', 'generic'], 'tests/test_example.py::test_case')),
        )

        assert list(pipeline['esp32 - generic']['variables']) == ['nodes']

    def test_one_variable_applied_to_every_job(self, monkeypatch, tmp_path):
        settings = CiSettings.model_validate(
            {
                'gitlab': {
                    'test_pipeline': {
                        'job_variables_jinja': 'SHARED: "yes: #keep"',
                    },
                },
            }
        )
        pipeline = _write_test_pipeline(
            monkeypatch,
            settings,
            tmp_path,
            _grouped_cases(
                _FakeCase('esp32', 'generic', ['esp32', 'generic'], 'tests/test_a.py::test_a'),
                _FakeCase('esp32s2', 'generic', ['esp32s2', 'generic'], 'tests/test_b.py::test_b'),
            ),
        )

        for job_name in ('esp32 - generic', 'esp32s2 - generic'):
            variables = pipeline[job_name]['variables']
            assert list(variables) == ['nodes', 'SHARED']
            assert variables['SHARED'] == 'yes: #keep'

    def test_latest_only_output(self, monkeypatch, tmp_path):
        latest = CiSettings.model_validate(
            {
                'gitlab': {
                    'test_pipeline': {
                        'job_name_suffix': ':idf-latest',
                        'job_variables_jinja': """
{% if settings.gitlab.test_pipeline.job_name_suffix == ":idf-latest" %}
MQTT_CONFORMANCE_SETUP_OPENOCD: "1"
{% endif %}
""",
                    },
                },
            }
        )
        other = CiSettings.model_validate(
            {
                'gitlab': {
                    'test_pipeline': {
                        'job_name_suffix': ':idf-release',
                        'job_variables_jinja': latest.gitlab.test_pipeline.job_variables_jinja,
                    },
                },
            }
        )
        cases = _grouped_cases(_FakeCase('esp32', 'generic', ['esp32', 'generic'], 'tests/test_example.py::test_case'))

        latest_pipeline = _write_test_pipeline(monkeypatch, latest, tmp_path, cases)
        other_dir = tmp_path / 'other'
        other_dir.mkdir()
        other_pipeline = _write_test_pipeline(monkeypatch, other, other_dir, cases)

        assert latest_pipeline['esp32 - generic:idf-latest']['variables']['MQTT_CONFORMANCE_SETUP_OPENOCD'] == '1'
        assert 'MQTT_CONFORMANCE_SETUP_OPENOCD' not in other_pipeline['esp32 - generic:idf-release']['variables']

    def test_condition_based_on_current_job(self, monkeypatch, tmp_path):
        settings = CiSettings.model_validate(
            {
                'gitlab': {
                    'test_pipeline': {
                        'job_variables_jinja': """
{% if job['name'] == 'esp32 - generic' %}
ONLY_ESP32: "1"
{% endif %}
""",
                    },
                },
            }
        )
        pipeline = _write_test_pipeline(
            monkeypatch,
            settings,
            tmp_path,
            _grouped_cases(
                _FakeCase('esp32', 'generic', ['esp32', 'generic'], 'tests/test_a.py::test_a'),
                _FakeCase('esp32s2', 'generic', ['esp32s2', 'generic'], 'tests/test_b.py::test_b'),
            ),
        )

        assert pipeline['esp32 - generic']['variables']['ONLY_ESP32'] == '1'
        assert 'ONLY_ESP32' not in pipeline['esp32s2 - generic']['variables']

    def test_invalid_non_mapping_output(self, monkeypatch, tmp_path):
        settings = CiSettings.model_validate(
            {
                'gitlab': {
                    'test_pipeline': {
                        'job_variables_jinja': '- not-a-mapping',
                    },
                },
            }
        )
        monkeypatch.setattr('idf_ci.idf_gitlab.pipeline.get_ci_settings', lambda: settings)

        with pytest.raises(ValueError, match='must render to a YAML mapping of job variables, got list'):
            generate_test_child_pipeline(
                str(tmp_path / 'test_child_pipeline.yml'),
                cases=_grouped_cases(
                    _FakeCase('esp32', 'generic', ['esp32', 'generic'], 'tests/test_example.py::test_case')
                ),
            )

    def test_invalid_yaml_output(self, monkeypatch, tmp_path):
        settings = CiSettings.model_validate(
            {
                'gitlab': {
                    'test_pipeline': {
                        'job_variables_jinja': 'MQTT_CONFORMANCE_SETUP_OPENOCD: [unterminated',
                    },
                },
            }
        )
        monkeypatch.setattr('idf_ci.idf_gitlab.pipeline.get_ci_settings', lambda: settings)

        with pytest.raises(ValueError, match='rendered invalid YAML'):
            generate_test_child_pipeline(
                str(tmp_path / 'test_child_pipeline.yml'),
                cases=_grouped_cases(
                    _FakeCase('esp32', 'generic', ['esp32', 'generic'], 'tests/test_example.py::test_case')
                ),
            )


@pytest.mark.parametrize(
    'item_count,runs_per_job,expected',
    [
        (0, 60, 0),
        (1, 60, 1),
        (59, 60, 1),
        (60, 60, 1),
        (61, 60, 2),
        (120, 60, 2),
        (121, 60, 3),
    ],
)
def test_parallel_count(item_count, runs_per_job, expected):
    assert _parallel_count(item_count, runs_per_job) == expected


def test_configured_mr_label_skips_test_collection(monkeypatch, tmp_path, runner):
    monkeypatch.setenv('CI_MERGE_REQUEST_LABELS', 'other, For Maintainers: Only Build Tests')
    monkeypatch.setattr('idf_ci.idf_gitlab.pipeline.get_pytest_cases', lambda: pytest.fail('collected tests'))
    output = tmp_path / 'test_child_pipeline.yml'
    result = runner.invoke(
        click_cli,
        [
            '--config',
            "gitlab.test_pipeline.skip_mr_labels=['For Maintainers: Only Build Tests']",
            'gitlab',
            'test-child-pipeline',
            str(output),
        ],
    )
    assert result.exit_code == 0, result.output
    assert 'fake_pass' in yaml.safe_load(output.read_text())


def test_skip_target_test_jobs_generates_only_fake_pass_without_collection(monkeypatch, tmp_path, runner):
    monkeypatch.setenv('IDF_CI_SKIP_TARGET_TEST_JOBS', '1')
    monkeypatch.setattr('idf_ci.idf_gitlab.pipeline.get_pytest_cases', lambda: pytest.fail('collected tests'))
    output = tmp_path / 'test_child_pipeline.yml'

    result = runner.invoke(click_cli, ['gitlab', 'test-child-pipeline', str(output)])

    assert result.exit_code == 0, result.output
    pipeline = yaml.safe_load(output.read_text())
    assert set(pipeline) == {'fake_pass', 'workflow'}
    assert pipeline['fake_pass']['script'] == ['echo "skip the entire child pipeline"']
    assert pipeline['workflow']['rules'] == [{'when': 'always'}]


def test_skip_target_test_jobs_zero_keeps_test_jobs(monkeypatch, tmp_path):
    monkeypatch.setenv('IDF_CI_SKIP_TARGET_TEST_JOBS', '0')
    pipeline = _write_test_pipeline(
        monkeypatch,
        CiSettings(),
        tmp_path,
        _grouped_cases(_FakeCase('esp32', 'generic', ['esp32', 'generic'], 'tests/test_example.py::test_case')),
    )

    assert 'esp32 - generic' in pipeline
    assert 'fake_pass' not in pipeline


def test_exclude_exact_and_wildcard_runner_tags(monkeypatch, tmp_path):
    monkeypatch.setenv('EXCLUDE_RUNNER_TAGS', 'esp32,jtag')
    settings = CiSettings.model_validate(
        {'gitlab': {'test_pipeline': {'exclude_runner_tags': ['esp32,ip101', 'esp32,wifi,*']}}}
    )
    cases = _grouped_cases(
        _FakeCase('exact', 'generic', ['esp32', 'ip101'], 'exact'),
        _FakeCase('extra', 'generic', ['esp32', 'ip101', 'fast'], 'extra'),
        _FakeCase('wildcard', 'generic', ['wifi', 'fast', 'esp32'], 'wildcard'),
        _FakeCase('partial', 'generic', ['esp32', 'fast'], 'partial'),
        _FakeCase('dynamic', 'generic', ['esp32', 'jtag'], 'dynamic'),
    )
    pipeline = _write_test_pipeline(monkeypatch, settings, tmp_path, cases)
    assert 'exact - generic' not in pipeline
    assert 'wildcard - generic' not in pipeline
    assert 'dynamic - generic' not in pipeline
    assert 'extra - generic' in pipeline
    assert 'partial - generic' in pipeline
