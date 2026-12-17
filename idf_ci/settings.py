# SPDX-FileCopyrightText: 2025-2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0
import logging
import os
import re
import typing as t
import warnings
from collections.abc import Mapping
from contextvars import ContextVar
from pathlib import Path

from esp_bool_parser.constants import ALL_TARGETS
from idf_build_apps import App, json_list_files_to_apps
from idf_build_apps.constants import BuildStatus
from pydantic import BaseModel, PrivateAttr, model_validator
from pydantic_settings import (
    BaseSettings as _BaseSettings,
)
from pydantic_settings import (
    InitSettingsSource,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)
from tomlkit import load

from idf_ci._compat import PathLike
from idf_ci.envs import get_env_vars

logger = logging.getLogger(__name__)
IDF_CI_DEFAULT_TOOLCHAIN = 'gcc'


def toolchain_filename(filename: str, toolchain: str) -> str:
    """Keep GCC's filename unchanged; suffix other toolchains before the extension."""
    return suffix_filename(filename, '' if toolchain == IDF_CI_DEFAULT_TOOLCHAIN else toolchain)


def suffix_filename(filename: str, suffix: str) -> str:
    """Append an explicit suffix, including when it happens to equal a toolchain name."""
    if not suffix:
        return filename
    path = Path(filename)
    return str(path.with_name(f'{path.stem}_{suffix}{path.suffix}'))


def artifact_namespace(toolchain: str, variant: t.Optional[str]) -> str:
    """Keep the GCC layout; distinguish other toolchains within a build variant."""
    if toolchain == IDF_CI_DEFAULT_TOOLCHAIN:
        return variant or ''
    return f'{variant}_{toolchain}' if variant else toolchain


LEGACY_ARTIFACT_NATIVE_FIELD_ALIASES = [
    'build_job_filepatterns',
    'test_job_filepatterns',
]


class DeprecatedConfigWarning(FutureWarning):
    """Warning raised when deprecated config keys are used."""


warnings.filterwarnings('once', category=DeprecatedConfigWarning, append=True)


class BaseSettings(_BaseSettings):
    model_config = SettingsConfigDict(
        use_attribute_docstrings=True,
    )


class TomlConfigSettingsSource(InitSettingsSource):
    """A source class that loads variables from a TOML file"""

    def __init__(
        self,
        settings_cls: t.Type[BaseSettings],
        toml_file: t.Optional[PathLike] = Path(''),
    ):
        self.toml_file_path = pick_toml_file(toml_file)
        self.toml_data = self._read_file(self.toml_file_path)
        super().__init__(settings_cls, self.toml_data)

    def _read_file(self, path: t.Optional[Path]) -> t.Dict[str, t.Any]:
        if not path or not path.is_file():
            return {}

        with open(path) as f:
            # tomlkit preserves style-aware wrapper types (e.g. its own `Bool`/`Integer`)
            # which fail pydantic's strict type checks. `.unwrap()` converts them to
            # plain python types (bool, int, str, etc.).
            #
            # Reproduced with tomlkit==0.13.3, pydantic==2.11.4, pydantic-core==2.33.2,
            # pydantic-settings==2.9.1: a `bool` field set in the toml file (e.g.
            # `zip_first = true`) raised `pydantic_core.ValidationError: Input should be
            # a valid boolean [type=bool_type, input_value=True, input_type=Bool]`.
            return load(f).unwrap()


def pick_toml_file(
    provided: t.Optional[PathLike],
    filename: str = '.idf_ci.toml',
    *,
    log: bool = True,
) -> t.Optional[Path]:
    """Pick a file path to use.

    If a file path is provided, use it. Otherwise, search up the directory tree for a
    file with the given name.

    :param provided: Explicit path provided when instantiating this function.
    :param filename: Name of the file to search for.
    :param log: Whether to emit a debug log when a config file is selected.
    """
    if provided:
        provided_p = Path(provided)
        if provided_p.is_file():
            fp = provided_p.resolve()
            if log:
                logger.debug(f'Loading config file: {fp}')
            return fp

    rv = Path.cwd()
    while len(rv.parts) > 1:
        fp = rv / filename
        if fp.is_file():
            if log:
                logger.debug(f'Loading config file: {fp}')
            return fp

        rv = rv.parent

    return None


class CliOverridesSettingsSource(InitSettingsSource):
    """A source class that loads variables from an in-memory dict for CLI overrides"""

    def __init__(
        self,
        settings_cls: t.Type[BaseSettings],
        overrides: t.Optional[t.Dict[str, t.Any]] = None,
    ):
        self.overrides = overrides or {}
        super().__init__(settings_cls, self.overrides)


class S3ArtifactConfig(BaseModel):
    bucket: str
    """S3 bucket used to store artifacts for this type."""

    is_public: bool = False
    """Whether the S3 bucket is public. Requires ListBucket and GetObject permissions."""

    zip_first: bool = False
    """Whether to create zip files before uploading to S3.

    If False, files are uploaded individually without zipping.
    """

    build_dir_pattern: t.Optional[str] = None
    """Glob pattern for build directories to create zip files from.

    The pattern should match directories only (for example, ``**/build*/``). If not set,
    the current folder is used as the build directory.
    """

    patterns: t.List[str] = ['**/*']
    """Glob patterns (relative to each build directory) for files to include.

    If empty or omitted, all files under the build directory are included.
    """

    if_clause: t.Optional[str] = None
    """Optional boolean expression to decide whether this artifact type is enabled."""


class ArtifactSettingsS3(BaseModel):
    enable: bool = False
    """Whether to enable S3 artifact upload/download and presigned URL generation."""

    configs: t.Dict[str, S3ArtifactConfig] = {
        'debug': S3ArtifactConfig(
            bucket='idf-artifacts',
            build_dir_pattern='**/build*/',
            patterns=[
                'bootloader/*.map',
                'bootloader/*.elf',
                '*.map',
                '*.elf',
                'build.log',  # build_log_filename
            ],
        ),
        'flash': S3ArtifactConfig(
            bucket='idf-artifacts',
            build_dir_pattern='**/build*/',
            patterns=[
                'bootloader/*.bin',
                '*.bin',
                'partition_table/*.bin',
                'flasher_args.json',
                'flash_project_args',
                'config/sdkconfig.json',
                'sdkconfig',
                'project_description.json',
            ],
        ),
    }
    """Dictionary mapping artifact types to their S3 upload configuration.

    Depending on the corresponding :class:`S3ArtifactConfig`'s ``zip_first`` setting,
    each matching base directory either produces a ``<artifact_type>.zip`` that is
    uploaded to the configured bucket, or uploads the matching files directly without
    creating a zip archive.
    """


class ArtifactSettingsNative(BaseModel):
    enable: bool = True
    """Whether to use GitLab native artifacts."""

    build_job_filepatterns: t.List[str] = [
        # debug
        '**/build*/bootloader/*.map',
        '**/build*/bootloader/*.elf',
        '**/build*/*.map',
        '**/build*/*.elf',
        # flash
        '**/build*/bootloader/*.bin',
        '**/build*/*.bin',
        '**/build*/partition_table/*.bin',
        '**/build*/flasher_args.json',
        '**/build*/flash_project_args',
        '**/build*/config/sdkconfig.json',
        '**/build*/sdkconfig',
        '**/build*/project_description.json',
        # info
        '**/build*/build.log',  # build_log_filename
        'app_info_*.txt',  # collect_app_info_filename
        'build_summary_*.xml',  # junitxml
    ]
    """List of glob patterns for CI build jobs artifacts to collect."""

    test_job_filepatterns: t.List[str] = [
        'pytest-embedded/',
        'XUNIT_RESULT*.xml',
    ]
    """List of glob patterns for CI test jobs artifacts to collect."""


class ArtifactSettings(BaseModel):
    s3: ArtifactSettingsS3 = ArtifactSettingsS3()
    """S3 artifact upload settings."""

    native: ArtifactSettingsNative = ArtifactSettingsNative()
    """GitLab native artifact settings."""

    @model_validator(mode='before')
    @classmethod
    def migrate_legacy_native_artifact_keys(cls, data: t.Any) -> t.Any:
        if not isinstance(data, Mapping):
            return data

        normalized = dict(data)
        native = normalized.get('native')
        native_data = dict(native) if isinstance(native, Mapping) else {}

        for legacy_key in LEGACY_ARTIFACT_NATIVE_FIELD_ALIASES:
            if legacy_key not in normalized:
                continue

            legacy_path = f'gitlab.artifacts.{legacy_key}'
            native_path = f'gitlab.artifacts.native.{legacy_key}'
            if legacy_key in native_data:
                warnings.warn(
                    (
                        f'Config key `{legacy_path}` is deprecated and ignored because '
                        f'`{native_path}` is also set. Please use `{native_path}` only.'
                    ),
                    DeprecatedConfigWarning,
                    stacklevel=3,
                )
                continue

            warnings.warn(
                f'Config key `{legacy_path}` is deprecated; use `{native_path}` instead.',
                DeprecatedConfigWarning,
                stacklevel=3,
            )
            native_data[legacy_key] = normalized.pop(legacy_key)

        if native_data:
            normalized['native'] = native_data

        return normalized


class BuildPipelineSettings(BaseModel):
    workflow_name: str = 'Build Child Pipeline'
    """Name for the GitLab CI workflow."""

    presigned_json_job_name: str = 'generate_presigned_json'
    """Name of the job within the child pipeline that creates presigned.json."""

    job_template_name: str = '.default_build_settings'
    """Default template name for CI build jobs."""

    job_image: str = 'espressif/idf:latest'
    """Docker image to use for build jobs."""

    job_stage: str = 'build'
    """Default stage for build jobs in the pipeline."""

    job_template_jinja: str = """
{{ settings.gitlab.build_pipeline.job_template_name }}:
  stage: "{{ settings.gitlab.build_pipeline.job_stage }}"
  tags: {{ settings.gitlab.build_pipeline.job_tags }}
  image: "{{ settings.gitlab.build_pipeline.job_image }}"
  timeout: "1h"
  artifacts:
    paths:
    {%- for path in settings.gitlab.artifacts.native.build_job_filepatterns %}
      - "{{ path }}"
    {%- endfor %}
    expire_in: "1 week"
    when: "always"
  before_script:
    - pip install -U idf-ci
  script:
    - idf-ci build run
      --parallel-count ${CI_NODE_TOTAL:-1}
      --parallel-index ${CI_NODE_INDEX:-1}
""".strip()
    """Default template for CI build jobs."""

    job_tags: t.List[str] = ['build']
    """List of tags for CI build jobs."""

    runs_per_job: int = 60
    """Maximum number of apps to build in a single job."""

    job_name_suffix: str = ''
    """Suffix to append while generating build child pipeline job names."""

    parent_pipeline_job_suffix: str = ''
    """Suffix to append to parent pipeline job names when referencing them."""

    jobs_jinja: str = """
{%- if test_related_apps_count > 0 %}
build_test_related_apps{{ settings.gitlab.build_pipeline.job_name_suffix }}:
  extends: "{{ settings.gitlab.build_pipeline.job_template_name }}"
{%- if test_related_parallel_count > 1 %}
  parallel: {{ test_related_parallel_count }}
{%- endif %}
  needs:
    - pipeline: "$PARENT_PIPELINE_ID"
      job: "generate_build_child_pipeline{{ settings.gitlab.build_pipeline.parent_pipeline_job_suffix }}"
    - pipeline: "$PARENT_PIPELINE_ID"
      job: "pipeline_variables{{ settings.gitlab.build_pipeline.parent_pipeline_job_suffix }}"
  variables:
    IDF_CI_BUILD_ONLY_TEST_RELATED_APPS: "1"

{% endif %}
{%- if non_test_related_apps_count > 0 %}
build_non_test_related_apps{{ settings.gitlab.build_pipeline.job_name_suffix }}:
  extends: "{{ settings.gitlab.build_pipeline.job_template_name }}"
{%- if non_test_related_parallel_count > 1 %}
  parallel: {{ non_test_related_parallel_count }}
{%- endif %}
  needs:
    - pipeline: "$PARENT_PIPELINE_ID"
      job: "generate_build_child_pipeline{{ settings.gitlab.build_pipeline.parent_pipeline_job_suffix }}"
    - pipeline: "$PARENT_PIPELINE_ID"
      job: "pipeline_variables{{ settings.gitlab.build_pipeline.parent_pipeline_job_suffix }}"
  variables:
    IDF_CI_BUILD_ONLY_NON_TEST_RELATED_APPS: "1"

{% endif %}
""".strip()
    """Jinja2 template for build jobs configuration."""

    pre_yaml_jinja: str = ''
    """yaml content to be injected before the yaml template."""

    additional_include_yaml_files: t.List[str] = []
    """Local GitLab CI files to include in the generated build pipeline."""

    yaml_jinja: str = """
{{ settings.gitlab.build_pipeline.pre_yaml_jinja }}
{% if settings.gitlab.build_pipeline.additional_include_yaml_files %}include:
{%- for path in settings.gitlab.build_pipeline.additional_include_yaml_files %}
  - "{{ path }}"
{%- endfor %}
{% endif %}
workflow:
  name: "{{ workflow_name | default(settings.gitlab.build_pipeline.workflow_name) }}"
  rules:
    - when: "always"
{% if toolchain is defined %}
variables:
  IDF_TOOLCHAIN: "{{ toolchain }}"
{%- if artifact_namespace %}
  IDF_CI_ARTIFACT_NAMESPACE: "{{ artifact_namespace }}"
{%- endif %}
{%- if artifact_pipeline_source %}
  IDF_CI_ARTIFACT_PIPELINE_SOURCE: "{{ artifact_pipeline_source }}"
{%- endif %}
{% endif %}

{% if settings.gitlab.build_pipeline.job_template_jinja %}
{{ job_template }}
{%- endif %}

{{ jobs }}

{%- if test_related_apps_count > 0 and generate_tests|default(true) %}
generate_test_child_pipeline{{ settings.gitlab.build_pipeline.job_name_suffix }}:
  extends: "{{ settings.gitlab.build_pipeline.job_template_name }}"
  needs:
    - "build_test_related_apps{{ settings.gitlab.build_pipeline.job_name_suffix }}"
    - pipeline: "$PARENT_PIPELINE_ID"
      job: "pipeline_variables{{ settings.gitlab.build_pipeline.parent_pipeline_job_suffix }}"
  artifacts:
    paths:
    {%- for path in settings.gitlab.artifacts.native.build_job_filepatterns %}
      - "{{ path }}"
    {%- endfor %}
      - "{{ test_yaml_filename|default(settings.gitlab.test_pipeline.yaml_filename) }}"
  script:
    - idf-ci
      --config 'gitlab.build_pipeline.job_name_suffix="{{ settings.gitlab.build_pipeline.job_name_suffix }}"'
      --config 'gitlab.build_pipeline.job_image="{{ settings.gitlab.build_pipeline.job_image }}"'
      --config 'gitlab.test_pipeline.job_name_suffix="{{ settings.gitlab.test_pipeline.job_name_suffix }}"'
      --config 'gitlab.test_pipeline.job_image="{{ settings.gitlab.test_pipeline.job_image }}"'
      gitlab test-child-pipeline
      --toolchain "{{ toolchain|default(settings.gitlab.build_enabled_toolchains[0]) }}"
      "{{ test_yaml_filename|default(settings.gitlab.test_pipeline.yaml_filename) }}"

all_build_succeeded{{ settings.gitlab.build_pipeline.job_name_suffix }}:
  extends: "{{ settings.gitlab.build_pipeline.job_template_name }}"
  stage: ".post"
  artifacts: null
  # No needs: stage ordering waits for every build shard, and on_success
  # skips this gate if an earlier stage failed. The test generator only
  # waits for test-related builds; direct needs on all parallel shards
  # can exceed GitLab's needs limit.
  when: "on_success"
  before_script: []
  after_script: []
  dependencies: []
  script:
    - echo "all build jobs succeeded"

test-child-pipeline{{ settings.gitlab.build_pipeline.job_name_suffix }}:
  stage: ".post"
  needs:
    - "generate_test_child_pipeline{{ settings.gitlab.build_pipeline.job_name_suffix }}"
    - job: "all_build_succeeded{{ settings.gitlab.build_pipeline.job_name_suffix }}"
      artifacts: false
  variables:
    PARENT_PIPELINE_ID: "{{ settings.gitlab.test_pipeline.parent_pipeline_id }}"
  # Re-evaluate shared defaults (notably CI_REGISTRY-based images) in the test
  # pipeline instead of forwarding their expanded values from this pipeline.
  inherit:
    variables: false
  trigger:
    include:
      - artifact: "{{ test_yaml_filename|default(settings.gitlab.test_pipeline.yaml_filename) }}"
        job: "generate_test_child_pipeline{{ settings.gitlab.build_pipeline.job_name_suffix }}"
    strategy: "depend"
{%- endif %}
""".strip()
    """Jinja2 template for the build child pipeline YAML content."""

    yaml_filename: str = 'build_child_pipeline.yml'
    """Filename for the build child pipeline YAML file."""


class TestPipelineSettings(BuildPipelineSettings):
    workflow_name: str = 'Test Child Pipeline'
    """Name for the GitLab CI workflow."""

    parent_pipeline_id: str = '$CI_PIPELINE_ID'
    """Pipeline ID forwarded to target tests; projects can retain an upstream parent ID."""

    job_template_name: str = '.default_test_settings'
    """Default template name for CI test jobs."""

    job_stage: str = 'test'
    """Default stage for test jobs in the pipeline."""

    job_image: str = 'python:3-slim'
    """Docker image to use for test jobs."""

    job_before_script_extra: t.List[str] = []
    """Extra commands to append to before_script for test jobs (e.g. install deps)."""

    job_name_suffix: str = ''
    """Suffix to append while generating test child pipeline job names."""

    # not needs: `build_test_related_apps` since gitlab won't download when
    # `parallel: <int>` is set
    job_template_jinja: str = """
{{ settings.gitlab.test_pipeline.job_template_name }}:
  stage: "{{ settings.gitlab.test_pipeline.job_stage }}"
  image: "{{ settings.gitlab.test_pipeline.job_image }}"
  timeout: "1h"
  artifacts:
    paths:
    {%- for path in settings.gitlab.artifacts.native.test_job_filepatterns %}
      - "{{ path }}"
    {%- endfor %}
    expire_in: "1 week"
    when: "always"
    reports:
      junit: "**/XUNIT_RESULT_*.xml"
  variables:
    PYTEST_EXTRA_FLAGS: ""
  needs:
    - pipeline: "$PARENT_PIPELINE_ID"
      job: "generate_test_child_pipeline{{ settings.gitlab.build_pipeline.job_name_suffix }}"
  before_script:
    - pip install -U idf-ci
    {%- for cmd in settings.gitlab.test_pipeline.job_before_script_extra %}
    - {{ cmd }}
    {%- endfor %}
  script:
    - eval pytest $nodes
      --parallel-count ${CI_NODE_TOTAL:-1}
      --parallel-index ${CI_NODE_INDEX:-1}
      --junitxml "XUNIT_RESULT_${CI_JOB_NAME_SLUG}.xml"
      ${PYTEST_EXTRA_FLAGS}
""".strip()
    """Default template for CI test jobs."""

    job_tags: t.List[str] = []
    """Unused. tags are set by test cases."""

    runs_per_job: int = 30
    """Maximum number of test cases to run in a single job."""

    skip_mr_labels: t.List[str] = []
    """MR labels that generate a skip pipeline instead of collecting target tests."""

    exclude_runner_tags: t.List[str] = []
    """Runner-tag sets to exclude; a trailing * matches any additional tags."""

    extra_extends_by_env_marker: t.Dict[str, t.List[str]] = {}
    """Additional GitLab templates extended by jobs with the given environment marker."""

    job_variables_jinja: str = ''
    """Jinja2 fragment rendered per generated test job as extra CI variables."""

    extra_jobs_jinja: str = ''
    """Jinja2 fragment rendered as extra jobs after the generated test jobs."""

    jobs_jinja: str = """
{% for job in jobs %}
{{ job['name'] }}{{ settings.gitlab.test_pipeline.job_name_suffix }}:
  extends:
    - "{{ settings.gitlab.test_pipeline.job_template_name }}"
    {%- for extra_extend in job.get('extra_extends', []) %}
    - "{{ extra_extend }}"
    {%- endfor %}
  tags: {{ job['tags'] }}
{%- if job['parallel_count'] > 1 %}
  parallel: {{ job['parallel_count'] }}
{%- endif %}
  variables:
    nodes: {{ job['nodes'] }}
{%- for extra_key, extra_value in job.get('extra_variables', {}).items() %}
    {{ extra_key }}: {{ extra_value }}
{%- endfor %}
{% endfor %}
""".strip()
    """Jinja2 template for test jobs configuration."""

    yaml_jinja: str = """
{{ settings.gitlab.test_pipeline.pre_yaml_jinja }}

workflow:
  name: "{{ workflow_name | default(settings.gitlab.test_pipeline.workflow_name) }}"
  rules:
    - when: "always"
{% if toolchain is defined %}
variables:
  IDF_TOOLCHAIN: "{{ toolchain }}"
{%- if artifact_namespace %}
  IDF_CI_ARTIFACT_NAMESPACE: "{{ artifact_namespace }}"
{%- endif %}
{%- if artifact_pipeline_source %}
  IDF_CI_ARTIFACT_PIPELINE_SOURCE: "{{ artifact_pipeline_source }}"
{%- endif %}
{% endif %}

{% if settings.gitlab.test_pipeline.job_template_jinja %}
{{ default_template }}
{%- endif %}

{{ jobs }}

{{ extra_jobs }}
""".strip()
    """Jinja2 template for the test child pipeline YAML content."""

    yaml_filename: str = 'test_child_pipeline.yml'
    """Filename for the test child pipeline YAML file."""


class GitlabSettings(BaseModel):
    project: str = 'espressif/esp-idf'
    """GitLab project path in the format 'owner/repo'."""

    known_failure_cases_bucket_name: str = 'ignore-test-result-files'
    """Bucket name for storing known failure cases."""

    artifacts: ArtifactSettings = ArtifactSettings()

    build_pipeline: BuildPipelineSettings = BuildPipelineSettings()

    test_pipeline: TestPipelineSettings = TestPipelineSettings()

    build_enabled_toolchains: t.List[str] = [IDF_CI_DEFAULT_TOOLCHAIN]
    """Toolchains for which one invocation generates separate build child YAML files."""

    test_enabled_toolchains: t.List[str] = [IDF_CI_DEFAULT_TOOLCHAIN]
    """Build toolchains which also generate test child pipelines."""

    @model_validator(mode='after')
    def validate_toolchains(self) -> 'GitlabSettings':
        for name, toolchains in (
            ('build_enabled_toolchains', self.build_enabled_toolchains),
            ('test_enabled_toolchains', self.test_enabled_toolchains),
        ):
            if (
                (name == 'build_enabled_toolchains' and not toolchains)
                or len(toolchains) != len(set(toolchains))
                or any(not re.fullmatch(r'[A-Za-z0-9_-]+', toolchain) for toolchain in toolchains)
            ):
                raise ValueError(f'gitlab.{name} must contain unique, nonempty filename-safe toolchains')
        if not set(self.test_enabled_toolchains) <= set(self.build_enabled_toolchains):
            raise ValueError('gitlab.test_enabled_toolchains must be a subset of gitlab.build_enabled_toolchains')
        return self


class CiSettings(BaseSettings):
    CONFIG_FILE_PATH: t.ClassVar[t.Optional[Path]] = None
    """Path to the configuration file to be used (class variable)."""

    CLI_OVERRIDES: t.ClassVar[t.Dict[str, t.Any]] = {}
    """Inline CLI overrides (class variable)."""

    # --- instance variables below ---

    component_mapping_regexes: t.List[str] = [
        '/components/(.+?)/',
        '/common_components/(.+?)/',
    ]
    """List of regex patterns to extract component names from file paths."""

    extend_component_mapping_regexes: t.List[str] = []
    """Additional component mapping regex patterns to extend the default list."""

    component_mapping_exclude_regexes: t.List[str] = [
        r'/test_apps/',
    ]
    """List of regex patterns to exclude certain paths from component mapping."""

    component_target_regexes: t.List[str] = [
        r'(?<![a-z0-9])(' + '|'.join(sorted(ALL_TARGETS, key=len, reverse=True)) + r')(?![a-z0-9])',
    ]
    """List of regex patterns to extract build targets from component paths."""

    extend_component_target_regexes: t.List[str] = []
    """Additional target extraction regex patterns to extend the default list."""

    component_ignored_file_extensions: t.List[str] = [
        '.md',
        '.rst',
        '.yaml',
        '.yml',
        '.py',
    ]
    """File extensions to ignore when mapping files to components."""

    extend_component_ignored_file_extensions: t.List[str] = []
    """Additional file extensions to ignore."""

    # build related settings
    built_app_list_filepatterns: t.List[str] = ['app_info_*.txt']
    """Glob patterns for files containing built app information."""

    collected_test_related_apps_filepath: str = 'test_related_apps.txt'
    """Path to file containing test-related apps."""

    collected_non_test_related_apps_filepath: str = 'non_test_related_apps.txt'
    """Path to file containing non-test-related apps."""

    preserve_test_related_apps: bool = True
    """Whether to preserve test-related apps."""

    preserve_non_test_related_apps: bool = True
    """Whether to preserve non-test-related apps."""

    filter_non_test_related_apps_by_modified_files: bool = False
    """Whether to keep only directly modified non-test apps when modified files are provided."""

    filter_apps_by_component_target: bool = False
    """Filter apps by the component's target."""

    extra_default_build_targets: t.List[str] = []
    """Additional build targets to include by default."""

    exclude_dirs: t.List[str] = []
    """Directories to ignore when searching for apps."""

    # env vars
    ci_detection_envs: t.List[str] = [
        'CI',
        'GITHUB_ACTIONS',
        'CIRCLECI',
        'TRAVIS',
        'JENKINS_URL',
        'DRONE',
        'APPVEYOR',
        'BITBUCKET_COMMIT',
        'SEMAPHORE',
        'TEAMCITY_VERSION',
    ]
    """Environment variables used to detect if running in CI."""

    local_runtime_envs: t.Dict[str, t.Any] = {}
    """Environment variables to set in local development."""

    ci_runtime_envs: t.Dict[str, t.Any] = {}
    """Environment variables to set in CI environment."""

    # gitlab subsection
    gitlab: GitlabSettings = GitlabSettings()
    """GitLab-specific settings."""

    _component_mapping_regexes_cache: t.Optional[t.Tuple[t.Tuple[str, ...], t.Set[re.Pattern]]] = PrivateAttr(
        default=None
    )
    _component_mapping_exclude_regexes_cache: t.Optional[t.Tuple[t.Tuple[str, ...], t.Set[re.Pattern]]] = PrivateAttr(
        default=None
    )
    _component_target_regexes_cache: t.Optional[t.Tuple[t.Tuple[str, ...], t.Set[re.Pattern]]] = PrivateAttr(
        default=None
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: t.Type[BaseSettings],  # type: ignore[override]
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,  # noqa: ARG003
        dotenv_settings: PydanticBaseSettingsSource,  # noqa: ARG003
        file_secret_settings: PydanticBaseSettingsSource,  # noqa: ARG003
    ) -> t.Tuple[PydanticBaseSettingsSource, ...]:
        return (
            # Precedence: CLI overrides > init kwargs > TOML file > defaults
            CliOverridesSettingsSource(settings_cls, getattr(cls, 'CLI_OVERRIDES', None)),
            init_settings,
            TomlConfigSettingsSource(
                settings_cls, cls.CONFIG_FILE_PATH if cls.CONFIG_FILE_PATH is not None else '.idf_ci.toml'
            ),
        )

    def model_post_init(self, __context: t.Any) -> None:
        runtime_envs = self.ci_runtime_envs if self.is_in_ci else self.local_runtime_envs

        for key, value in runtime_envs.items():
            os.environ[key] = str(value)
            logger.debug('Set local env var: %s=%s', key, value)

    @property
    def is_in_ci(self) -> bool:
        """Check if the code is running in a CI environment.

        :returns: True if in CI environment, False otherwise
        """
        return any(os.getenv(env) is not None for env in self.ci_detection_envs)

    @property
    def project_root(self) -> Path:
        """Resolve the project root for repo-relative paths.

        Preference order:

        1. Directory containing the active ``.idf_ci.toml``
        2. ``IDF_PATH`` environment variable
        3. Current working directory
        """
        config_file = pick_toml_file(
            self.CONFIG_FILE_PATH if self.CONFIG_FILE_PATH is not None else '.idf_ci.toml',
            log=False,
        )
        if config_file:
            return config_file.parent.resolve()

        idf_path = get_env_vars().IDF_PATH
        if idf_path:
            return Path(idf_path).resolve()

        return Path.cwd().resolve()

    @property
    def all_component_mapping_regexes(self) -> t.Set[re.Pattern]:
        """Get all component mapping regexes as compiled pattern objects.

        :returns: Set of compiled regex patterns
        """
        patterns = tuple(self.component_mapping_regexes + self.extend_component_mapping_regexes)
        if self._component_mapping_regexes_cache is None or self._component_mapping_regexes_cache[0] != patterns:
            self._component_mapping_regexes_cache = (patterns, {re.compile(regex) for regex in patterns})
        return self._component_mapping_regexes_cache[1]

    @property
    def all_component_mapping_exclude_regexes(self) -> t.Set[re.Pattern]:
        """Get all component mapping exclude regexes as compiled pattern objects.

        :returns: Set of compiled regex patterns
        """
        patterns = tuple(self.component_mapping_exclude_regexes)
        if (
            self._component_mapping_exclude_regexes_cache is None
            or self._component_mapping_exclude_regexes_cache[0] != patterns
        ):
            self._component_mapping_exclude_regexes_cache = (patterns, {re.compile(regex) for regex in patterns})
        return self._component_mapping_exclude_regexes_cache[1]

    @property
    def all_component_target_regexes(self) -> t.Set[re.Pattern]:
        """Get all component target regexes as compiled pattern objects.

        :returns: Set of compiled regex patterns
        """
        patterns = tuple(self.component_target_regexes + self.extend_component_target_regexes)
        if self._component_target_regexes_cache is None or self._component_target_regexes_cache[0] != patterns:
            self._component_target_regexes_cache = (patterns, {re.compile(regex) for regex in patterns})
        return self._component_target_regexes_cache[1]

    def get_modified_components(self, modified_files: t.Iterable[str]) -> t.Set[str]:
        """Get the set of components that have been modified based on the provided files.

        :param modified_files: Iterable of file paths that have been modified

        :returns: Set of component names that have been modified
        """
        modified_components = set()

        for modified_file in modified_files:
            file_path = Path(modified_file)
            if (
                file_path.suffix
                in self.component_ignored_file_extensions + self.extend_component_ignored_file_extensions
            ):
                continue

            # always use absolute path as posix string
            # Path.resolve return relative path when file does not exist. so use os.path.abspath
            abs_path = Path(os.path.abspath(modified_file)).as_posix()

            for regex in self.all_component_mapping_regexes:
                match = regex.search(abs_path)
                if match:
                    for exclude_regex in self.all_component_mapping_exclude_regexes:
                        if exclude_regex.search(abs_path):
                            logger.debug(f'Excluding {abs_path} from component mapping')
                            break
                    else:
                        modified_components.add(match.group(1))
                        break

        return modified_components

    @classmethod
    def read_apps_from_files(cls, filepaths: t.Sequence[PathLike]) -> t.Optional[t.List[App]]:
        """Helper method to read apps from files.

        :param filepaths: List of file paths to read

        :returns: List of App objects read from the files, or None if no files found
        """
        valid_filepaths = []
        for filepath in filepaths:
            if os.path.isfile(filepath):
                valid_filepaths.append(str(filepath))
            else:
                logger.debug(f'No file found: {filepath}')

        if not valid_filepaths:
            return None

        return json_list_files_to_apps(valid_filepaths)

    @classmethod
    def read_apps_from_filepatterns(cls, patterns: t.List[str]) -> t.Optional[t.List[App]]:
        """Helper method to read apps from files matching given patterns.

        :param patterns: List of file patterns to search for

        :returns: List of App objects read from the files, or None if no files found
        """
        found_files = []
        for filepattern in patterns:
            found_files.extend([str(p) for p in (Path('.').glob(filepattern))])

        if not found_files:
            logger.debug(f'No files found for patterns: {patterns}')
            return None

        apps = json_list_files_to_apps(found_files)

        if not apps:
            logger.warning(f'No apps found for patterns: {patterns}, returning empty list')

        return apps

    def get_built_apps_list(self) -> t.Optional[t.List[App]]:
        """Get the list of successfully built applications from the app info files.

        :returns: List of App objects representing successfully built applications, or
            None if no files found
        """
        # Read apps from files
        apps = self.read_apps_from_filepatterns(self.built_app_list_filepatterns)

        if apps is None:
            return None

        # Filter for successful builds
        built_apps = [app for app in apps if app.build_status == BuildStatus.SUCCESS]

        return built_apps


_ci_settings_context: ContextVar[t.Optional['CiSettings']] = ContextVar('ci_settings', default=None)


def get_ci_settings() -> 'CiSettings':
    """Load settings on first use outside the CLI; reuse the current context thereafter."""
    # The CLI calls _refresh_ci_settings() after parsing its options, so eager
    # construction here would read the config once before CLI overrides are known.
    settings = _ci_settings_context.get()
    if settings is None:
        settings = CiSettings()
        _ci_settings_context.set(settings)
    return settings


def _refresh_ci_settings(
    config_file: t.Optional[PathLike] = None,
    config_overrides: t.Optional[t.Dict[str, t.Any]] = None,
) -> 'CiSettings':
    """Refresh the CiSettings instance in the context. shall be called only by CLI entry point."""
    CiSettings.CONFIG_FILE_PATH = None
    CiSettings.CLI_OVERRIDES = {}

    if config_file:
        logger.debug(f'Loading from config file `{config_file}`...')
        CiSettings.CONFIG_FILE_PATH = Path(config_file)

    if config_overrides:
        logger.debug('Loading from cli overrides...')
        CiSettings.CLI_OVERRIDES = config_overrides

    settings = CiSettings()
    _ci_settings_context.set(settings)
    return settings
