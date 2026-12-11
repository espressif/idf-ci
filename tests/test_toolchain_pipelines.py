# SPDX-FileCopyrightText: 2025-2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0
import os
from pathlib import Path

import pytest
import yaml
from conftest import create_project
from idf_build_apps import App, CMakeApp
from idf_build_apps.manifest import DEFAULT_BUILD_TARGETS
from pydantic import ValidationError

from idf_ci.cli import click_cli
from idf_ci.idf_gitlab.api import ArtifactManager
from idf_ci.idf_gitlab.pipeline import build_child_pipeline
from idf_ci.idf_gitlab.pipeline import test_child_pipeline as generate_test_child_pipeline
from idf_ci.idf_pytest.models import GroupedPytestCases
from idf_ci.scripts import preprocess_args
from idf_ci.settings import CiSettings, _refresh_ci_settings, toolchain_filename


@pytest.fixture(autouse=True)
def clear_cli_overrides(monkeypatch):
    monkeypatch.setattr(CiSettings, 'CLI_OVERRIDES', {})


def test_one_command_generates_isolated_build_yamls_and_app_lists(monkeypatch, tmp_path, runner):
    observed = []

    def collect(**kwargs):
        observed.append((os.environ.get('IDF_TOOLCHAIN'), kwargs))
        return [CMakeApp(app_dir='examples/hello', target='esp32')], []

    monkeypatch.setattr('idf_ci.idf_gitlab.pipeline.get_all_apps', collect)
    monkeypatch.setenv('IDF_TOOLCHAIN', 'original')
    result = runner.invoke(
        click_cli,
        [
            '--config',
            "gitlab.build_enabled_toolchains=['gcc','clang']",
            '--config',
            "gitlab.test_enabled_toolchains=['gcc']",
            'gitlab',
            'build-child-pipeline',
            str(tmp_path / 'build.yml'),
        ],
    )
    assert result.exit_code == 0, result.output
    assert [toolchain for toolchain, _ in observed] == ['gcc', 'clang']
    assert os.environ['IDF_TOOLCHAIN'] == 'original'

    gcc = yaml.safe_load((tmp_path / 'build.yml').read_text())
    clang = yaml.safe_load((tmp_path / 'build_clang.yml').read_text())
    assert gcc['workflow']['name'] == 'Build Child Pipeline'
    assert clang['workflow']['name'] == 'Build Child Pipeline (clang)'
    assert gcc['variables'] == {'IDF_TOOLCHAIN': 'gcc'}
    assert clang['variables'] == {
        'IDF_TOOLCHAIN': 'clang',
        'IDF_CI_ARTIFACT_NAMESPACE': 'clang',
    }
    assert 'generate_test_child_pipeline' in gcc
    assert 'test-child-pipeline' in gcc
    assert gcc['all_build_succeeded']['when'] == 'on_success'
    assert 'needs' not in gcc['all_build_succeeded']
    assert gcc['test-child-pipeline']['needs'] == [
        'generate_test_child_pipeline',
        {'job': 'all_build_succeeded', 'artifacts': False},
    ]
    assert 'generate_test_child_pipeline' not in clang
    assert 'all_build_succeeded' not in clang
    assert 'test-child-pipeline' not in clang
    assert gcc['test-child-pipeline']['trigger']['include'][0]['artifact'] == 'test_child_pipeline.yml'
    assert gcc['test-child-pipeline']['inherit'] == {'variables': False}
    assert gcc['test-child-pipeline']['variables'] == {'PARENT_PIPELINE_ID': '$CI_PIPELINE_ID'}
    assert (tmp_path / 'build_clang.yml').is_file()
    assert (tmp_path / 'build.yml').is_file()
    # App lists are written in the command's working directory, not next to the YAML output.
    assert os.path.exists('test_related_apps.txt')
    assert os.path.exists('test_related_apps_clang.txt')
    assert os.path.exists('non_test_related_apps.txt')
    assert os.path.exists('non_test_related_apps_clang.txt')


def test_select_all_takes_priority_over_filter_expr_in_build_pipeline(monkeypatch, tmp_path):
    warnings = []
    monkeypatch.setattr('idf_ci.envs.logger.warning', warnings.append)
    monkeypatch.setenv('IDF_CI_SELECT_ALL_PYTEST_CASES', '1')
    monkeypatch.setenv('IDF_CI_SELECT_BY_FILTER_EXPR', 'nonexistent_case')
    observed = []

    def collect(**kwargs):
        observed.append(kwargs)
        return [CMakeApp(app_dir='examples/hello', target='esp32')], []

    monkeypatch.setattr('idf_ci.idf_gitlab.pipeline.get_all_apps', collect)
    build_child_pipeline(yaml_output=str(tmp_path / 'build.yml'))

    assert observed
    assert all(kwargs.get('filter_expr') is None for kwargs in observed)
    assert any('Ignoring `IDF_CI_SELECT_BY_FILTER_EXPR`' in warning for warning in warnings)


def test_build_discovery_restores_unset_toolchain_on_failure(monkeypatch):
    monkeypatch.delenv('IDF_TOOLCHAIN', raising=False)
    monkeypatch.setattr('idf_ci.idf_gitlab.pipeline.get_all_apps', lambda **kwargs: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        build_child_pipeline()
    assert 'IDF_TOOLCHAIN' not in os.environ


def test_test_enabled_clang_uses_matching_artifact_and_namespace(monkeypatch, tmp_path):
    settings = CiSettings.model_validate(
        {
            'gitlab': {
                'build_enabled_toolchains': ['gcc', 'clang'],
                'test_enabled_toolchains': ['clang'],
                'build_pipeline': {
                    'additional_include_yaml_files': ['common.yml', 'additional_jobs.yml'],
                },
                'test_pipeline': {'yaml_filename': 'target.yml', 'parent_pipeline_id': '$PARENT_PIPELINE_ID'},
            }
        }
    )
    monkeypatch.setattr('idf_ci.idf_gitlab.pipeline.get_ci_settings', lambda: settings)
    monkeypatch.setattr(
        'idf_ci.idf_gitlab.pipeline.get_all_apps',
        lambda **kwargs: ([CMakeApp(app_dir='examples/hello', target='esp32')], []),
    )
    build_child_pipeline(yaml_output=str(tmp_path / 'build.yml'))
    gcc = yaml.safe_load((tmp_path / 'build.yml').read_text())
    clang = yaml.safe_load((tmp_path / 'build_clang.yml').read_text())
    assert gcc['include'] == ['common.yml', 'additional_jobs.yml']
    assert clang['include'] == ['common.yml', 'additional_jobs.yml']
    assert 'test-child-pipeline' not in gcc
    assert clang['test-child-pipeline']['trigger']['include'][0]['artifact'] == 'target_clang.yml'
    assert clang['test-child-pipeline']['inherit'] == {'variables': False}
    assert clang['test-child-pipeline']['variables'] == {'PARENT_PIPELINE_ID': '$PARENT_PIPELINE_ID'}
    assert 'gitlab test-child-pipeline --toolchain "clang"' in '\n'.join(
        clang['generate_test_child_pipeline']['script']
    )
    assert '"target_clang.yml"' in '\n'.join(clang['generate_test_child_pipeline']['script'])
    assert clang['generate_test_child_pipeline']['artifacts']['paths'][-1] == 'target_clang.yml'

    generate_test_child_pipeline(
        cases=GroupedPytestCases([]), toolchain='clang', yaml_output=str(tmp_path / 'test.yml')
    )
    test_pipeline = yaml.safe_load((tmp_path / 'test.yml').read_text())
    assert 'fake_pass' in test_pipeline
    assert test_pipeline['workflow']['name'] == 'Test Child Pipeline (clang)'


def test_build_reads_only_selected_toolchain_lists(monkeypatch, tmp_path):
    monkeypatch.setenv('CI', 'true')
    monkeypatch.setenv('IDF_TOOLCHAIN', 'clang')
    (tmp_path / 'test_related_apps.txt').write_text('invalid gcc data\n')
    (tmp_path / 'test_related_apps_clang.txt').write_text(
        CMakeApp(app_dir='examples/hello', target='esp32').model_dump_json() + '\n'
    )
    (tmp_path / 'non_test_related_apps_clang.txt').write_text('')
    _refresh_ci_settings()
    args = preprocess_args()
    assert args.test_related_apps is not None
    assert len(args.test_related_apps) == 1
    assert args.test_related_apps[0].target == 'esp32'
    assert args.non_test_related_apps == []


def test_namespace_keeps_gcc_variant_app_lists_separate(monkeypatch, tmp_path, runner):
    monkeypatch.chdir(tmp_path)
    (tmp_path / '.idf_ci.toml').write_text('')
    monkeypatch.setattr(
        'idf_ci.idf_gitlab.pipeline.get_all_apps',
        lambda **kwargs: (
            [CMakeApp(app_dir='examples/buildv2' if os.getenv('IDF_BUILD_V2') else 'examples/gcc', target='esp32')],
            [],
        ),
    )
    for variant in ('gcc', 'buildv2'):
        if variant == 'buildv2':
            monkeypatch.setenv('IDF_BUILD_V2', '1')
            monkeypatch.setenv('IDF_CI_ARTIFACT_NAMESPACE', 'buildv2')
        result = runner.invoke(click_cli, ['gitlab', 'build-child-pipeline', f'{variant}.yml'])
        assert result.exit_code == 0, result.output

    assert (tmp_path / 'test_related_apps.txt').is_file()
    assert (tmp_path / 'test_related_apps_buildv2.txt').is_file()
    assert (tmp_path / 'non_test_related_apps_buildv2.txt').is_file()
    monkeypatch.delenv('IDF_BUILD_V2')
    monkeypatch.setenv('IDF_CI_ARTIFACT_NAMESPACE', 'gcc')
    result = runner.invoke(click_cli, ['gitlab', 'build-child-pipeline', 'explicit_gcc.yml'])
    assert result.exit_code == 0, result.output
    assert (
        yaml.safe_load((tmp_path / 'explicit_gcc.yml').read_text())['workflow']['name'] == 'Build Child Pipeline (gcc)'
    )
    generate_test_child_pipeline(
        cases=GroupedPytestCases([]), toolchain='gcc', yaml_output=str(tmp_path / 'explicit_gcc_test.yml')
    )
    assert yaml.safe_load((tmp_path / 'explicit_gcc_test.yml').read_text())['workflow']['name'] == (
        'Test Child Pipeline (gcc)'
    )
    assert (tmp_path / 'test_related_apps_gcc.txt').is_file()
    assert (tmp_path / 'non_test_related_apps_gcc.txt').is_file()
    monkeypatch.setenv('CI', 'true')
    monkeypatch.setenv('IDF_TOOLCHAIN', 'gcc')
    _refresh_ci_settings()
    apps = preprocess_args().test_related_apps
    assert apps and apps[0].app_dir == 'examples/gcc'
    monkeypatch.setenv('IDF_CI_ARTIFACT_NAMESPACE', 'buildv2')
    apps = preprocess_args().test_related_apps
    assert apps and apps[0].app_dir == 'examples/buildv2'
    monkeypatch.delenv('IDF_CI_ARTIFACT_NAMESPACE')
    apps = preprocess_args().test_related_apps
    assert apps and apps[0].app_dir == 'examples/gcc'


def test_variant_and_toolchain_keep_app_lists_and_artifacts_separate(monkeypatch, tmp_path, runner):
    monkeypatch.chdir(tmp_path)
    (tmp_path / '.idf_ci.toml').write_text('')
    monkeypatch.setenv('IDF_CI_ARTIFACT_NAMESPACE', 'buildv2')

    def collect(**kwargs):
        toolchain = os.environ['IDF_TOOLCHAIN']
        assert os.environ['IDF_CI_ARTIFACT_NAMESPACE'] == ('buildv2' if toolchain == 'gcc' else 'buildv2_clang')
        if toolchain == 'clang':
            # CI discovery must not read the GCC list written earlier in this invocation.
            with monkeypatch.context() as patch:
                patch.setenv('CI', 'true')
                assert preprocess_args().test_related_apps is None
        return [CMakeApp(app_dir=f'examples/{toolchain}', target='esp32')], []

    monkeypatch.setattr(
        'idf_ci.idf_gitlab.pipeline.get_all_apps',
        collect,
    )
    result = runner.invoke(
        click_cli,
        [
            '--config',
            "gitlab.build_enabled_toolchains=['gcc','clang']",
            '--config',
            "gitlab.test_enabled_toolchains=['gcc','clang']",
            'gitlab',
            'build-child-pipeline',
        ],
    )
    assert result.exit_code == 0, result.output

    for toolchain, namespace in (('gcc', 'buildv2'), ('clang', 'buildv2_clang')):
        pipeline = yaml.safe_load((tmp_path / toolchain_filename('build_child_pipeline.yml', toolchain)).read_text())
        assert pipeline['workflow']['name'] == f'Build Child Pipeline ({toolchain} / {namespace})'
        assert pipeline['variables'] == {
            'IDF_TOOLCHAIN': toolchain,
            'IDF_CI_ARTIFACT_NAMESPACE': namespace,
        }
        assert (tmp_path / f'test_related_apps_{namespace}.txt').is_file()
        assert (tmp_path / f'non_test_related_apps_{namespace}.txt').is_file()

        # The build job receives the generated namespace, not the raw variant.
        monkeypatch.setenv('CI', 'true')
        monkeypatch.setenv('IDF_TOOLCHAIN', toolchain)
        monkeypatch.setenv('IDF_CI_ARTIFACT_NAMESPACE', namespace)
        _refresh_ci_settings()
        apps = preprocess_args().test_related_apps
        assert apps and apps[0].app_dir == f'examples/{toolchain}'
        manager = object.__new__(ArtifactManager)
        manager.settings = CiSettings()
        assert manager._build_s3_prefix('abc123') == f'espressif/esp-idf/abc123_{namespace}/'
        monkeypatch.setenv('IDF_CI_ARTIFACT_NAMESPACE', 'buildv2')

    assert not (tmp_path / 'test_related_apps_clang.txt').exists()


def test_manifest_is_evaluated_again_for_each_toolchain(monkeypatch, tmp_path, runner):
    create_project('hello', tmp_path)
    monkeypatch.chdir(tmp_path)
    assert runner.invoke(click_cli, ['build', 'init']).exit_code == 0
    (tmp_path / '.build-test-rules.yml').write_text(
        'hello:\n  disable:\n    - if: IDF_TOOLCHAIN == "clang"\n      reason: clang-disabled\n'
    )

    monkeypatch.setattr('idf_ci.idf_pytest.get_pytest_cases', lambda **kwargs: [])
    original_targets = DEFAULT_BUILD_TARGETS.get()
    DEFAULT_BUILD_TARGETS.set(['esp32'])
    try:
        _refresh_ci_settings(
            config_overrides={'gitlab': {'build_enabled_toolchains': ['gcc', 'clang'], 'test_enabled_toolchains': []}}
        )
        build_child_pipeline()
    finally:
        DEFAULT_BUILD_TARGETS.set(original_targets)

    gcc = CiSettings.read_apps_from_files(['non_test_related_apps.txt'])
    clang = CiSettings.read_apps_from_files(['non_test_related_apps_clang.txt'])
    assert gcc and gcc[0].target == 'esp32'
    assert clang == []
    skipped = yaml.safe_load((tmp_path / 'build_child_pipeline_clang.yml').read_text())
    assert 'fake_pass' in skipped
    assert skipped['workflow']['name'] == 'Build Child Pipeline (clang)'


def test_full_test_pipeline_respects_toolchain_manifest_rules(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv('IDF_TOOLCHAIN', raising=False)
    monkeypatch.setenv('IDF_CI_SELECT_ALL_PYTEST_CASES', '1')
    monkeypatch.setenv('IDF_CI_SELECT_BY_FILTER_EXPR', 'nothing_matches')
    (tmp_path / '.idf_build_apps.toml').write_text('manifest_filepatterns = ["**/.build-test-rules.yml"]\n')
    # Toolchain admission is separate from the per-toolchain disable/disable_test rules.
    (tmp_path / '.build-test-rules.yml').write_text(
        'test_disabled:\n  supported_toolchains: [gcc, clang]\n'
        '  disable_test:\n    - if: IDF_TOOLCHAIN == "clang"\n'
        'unsupported_build:\n  supported_toolchains: [gcc, clang]\n'
        '  disable:\n    - if: IDF_TOOLCHAIN == "clang"\n'
        'supported:\n  supported_toolchains: [gcc, clang]\n'
    )
    for name in ('unsupported', 'test_disabled', 'unsupported_build', 'supported'):
        create_project(name, tmp_path)
    (tmp_path / 'test_toolchains.py').write_text(
        'import pytest\n'
        '@pytest.mark.parametrize("target, app_path", [\n'
        '    ("esp32", "unsupported"),\n'
        '    ("esp32", "test_disabled"),\n'
        '    ("esp32", "unsupported_build"),\n'
        '    ("esp32", "supported"),\n'
        '], indirect=True)\n'
        'def test_single(dut): pass\n'
        '@pytest.mark.parametrize("count, target, app_path", [\n'
        '    (2, "esp32|esp32", "test_disabled|supported"),\n'
        '], indirect=True)\n'
        'def test_multi(dut): pass\n'
    )
    _refresh_ci_settings()

    generate_test_child_pipeline(str(tmp_path / 'gcc.yml'), toolchain='gcc')
    generate_test_child_pipeline(str(tmp_path / 'clang.yml'), toolchain='clang')

    gcc = (tmp_path / 'gcc.yml').read_text()
    clang = (tmp_path / 'clang.yml').read_text()
    assert gcc.count('test_single[') == 4 and gcc.count('test_multi[') == 1
    assert clang.count('test_single[') == 1 and 'test_multi[' not in clang
    assert 'supported' in clang and 'unsupported' not in clang and 'test_disabled' not in clang
    assert 'IDF_TOOLCHAIN' not in os.environ


def test_no_manifest_rejects_clang_cases_and_restores_global_state(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv('IDF_TOOLCHAIN', raising=False)
    create_project('hello', tmp_path)
    (tmp_path / 'test_hello.py').write_text(
        'import pytest\n'
        '@pytest.mark.parametrize("target, app_path", [("esp32", "hello")], indirect=True)\n'
        'def test_hello(dut): pass\n'
    )
    _refresh_ci_settings()
    previous_manifest = App.MANIFEST
    try:
        generate_test_child_pipeline(str(tmp_path / 'gcc.yml'), toolchain='gcc')
        generate_test_child_pipeline(str(tmp_path / 'clang.yml'), toolchain='clang')
        assert 'test_hello[' in (tmp_path / 'gcc.yml').read_text()
        assert 'fake_pass' in yaml.safe_load((tmp_path / 'clang.yml').read_text())
        assert App.MANIFEST is previous_manifest
        assert 'IDF_TOOLCHAIN' not in os.environ
    finally:
        App.MANIFEST = previous_manifest


def test_test_pipeline_skips_cases_disabled_by_marker(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv('IDF_TOOLCHAIN', raising=False)
    create_project('hello', tmp_path)
    (tmp_path / 'test_disable_marker.py').write_text(
        'import pytest\n'
        '@pytest.mark.disable_test(targets=["esp32"], reason="IDF-1234")\n'
        '@pytest.mark.parametrize("target, app_path", [("esp32", "hello")], indirect=True)\n'
        'def test_disabled(dut): pass\n'
        '@pytest.mark.disable_test(targets=["esp32c3"], reason="IDF-5678")\n'
        '@pytest.mark.parametrize("target, app_path", [("esp32", "hello")], indirect=True)\n'
        'def test_not_matching(dut): pass\n'
    )
    _refresh_ci_settings()

    generate_test_child_pipeline(str(tmp_path / 'gcc.yml'), toolchain='gcc')

    output = (tmp_path / 'gcc.yml').read_text()
    assert 'test_disabled[' not in output
    assert 'test_not_matching[' in output


def test_toolchain_config_rejects_invalid_or_unbuilt_test_variants():
    for build, test in [(['gcc'], ['clang']), (['gcc', '../clang'], []), (['gcc', 'gcc'], []), ([], [])]:
        with pytest.raises(ValidationError):
            CiSettings.model_validate(
                {
                    'gitlab': {
                        'build_enabled_toolchains': build,
                        'test_enabled_toolchains': test,
                    }
                }
            )


def test_toolchain_filename_keeps_parent_and_extension():
    assert Path(toolchain_filename('output/build.yml', 'gcc')) == Path('output/build.yml')
    assert Path(toolchain_filename('output/build.yml', 'clang')) == Path('output/build_clang.yml')
