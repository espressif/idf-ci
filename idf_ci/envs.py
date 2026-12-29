# SPDX-FileCopyrightText: 2025-2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0
import logging
import os
import typing as t
from functools import lru_cache

from pydantic import Field, PrivateAttr
from pydantic_settings import (
    BaseSettings,
)

logger = logging.getLogger(__name__)


class GitlabEnvVars(BaseSettings):
    # Gitlab Predefined Varaibles
    CI_COMMIT_SHA: t.Optional[str] = None
    CI_MERGE_REQUEST_IID: t.Optional[str] = None
    CI_MERGE_REQUEST_SOURCE_BRANCH_SHA: t.Optional[str] = None
    CI_MERGE_REQUEST_LABELS: t.Optional[str] = None
    CI_MERGE_REQUEST_DESCRIPTION: t.Optional[str] = None
    CI_PYTHON_CONSTRAINT_BRANCH: t.Optional[str] = None
    CI_PIPELINE_SOURCE: t.Optional[str] = None
    CI_COMMIT_TAG: t.Optional[str] = None

    # Pipeline Control Variables
    CHANGED_FILES_SEMICOLON_SEPARATED: t.Optional[str] = None
    """Semicolon-separated list of changed files in the pipeline."""

    PIPELINE_COMMIT_SHA: t.Optional[str] = None
    """Commit SHA of the source branch rather than the merge result."""

    IDF_CI_ARTIFACT_NAMESPACE: t.Optional[str] = Field(default=None, pattern=r'^[A-Za-z0-9_-]+$')
    """Optional S3 namespace for a build variant of the same commit."""

    IDF_CI_ARTIFACT_PIPELINE_SOURCE: t.Optional[str] = Field(default=None, pattern=r'^[A-Za-z0-9_-]+$')
    """Pipeline source used to separate artifacts of the same commit (passed to child pipelines)."""

    IDF_TOOLCHAIN: t.Optional[str] = None
    """Toolchain used by build manifests and for selecting collected app lists."""

    INCLUDE_NIGHTLY_RUN: t.Optional[str] = None
    """Include nightly run jobs and test cases."""

    NIGHTLY_RUN: t.Optional[str] = None
    """Only run nightly jobs and test cases."""

    IDF_CI_IGNORE_DISABLE_TEST: t.Optional[bool] = None
    """Keep test cases disabled by the ``disable_test`` marker, even in CI."""

    # GitLab API Authentication
    GITLAB_HTTPS_SERVER: str = 'https://gitlab.com'
    """GitLab server URL for API calls."""

    GITLAB_ACCESS_TOKEN: t.Optional[str] = None
    """Access token for GitLab API authentication."""

    # S3 Storage Configuration
    IDF_S3_SERVER: t.Optional[str] = None
    """S3 server endpoint URL."""

    IDF_S3_ACCESS_KEY: t.Optional[str] = None
    """S3 access key for authentication."""

    IDF_S3_SECRET_KEY: t.Optional[str] = None
    """S3 secret key for authentication."""

    IDF_S3_TIMEOUT_TOTAL: float = 300.0
    """S3 total request timeout in seconds."""

    # other env vars used
    IDF_PATH: str = ''
    """Path to the ESP-IDF directory."""

    EXCLUDE_RUNNER_TAGS: t.Optional[str] = None
    """Semicolon-separated runner-tag exclusions for generated GitLab test jobs (does not affect pytest collection).

    ``esp32,ip101`` matches an exact tag set; ``esp32,ip101,*`` matches any tag set
    containing both tags.
    """

    # Possibly Set by `idf-ci gitlab dynamic-pipeline-variables`
    IDF_CI_IS_DEBUG_PIPELINE: t.Optional[bool] = None
    """Flag indicating whether this is a debug pipeline."""

    IDF_CI_SELECT_BY_FILTER_EXPR: t.Optional[str] = None
    """Filter expression for selecting pytest cases."""

    IDF_CI_SELECT_ALL_PYTEST_CASES: t.Optional[bool] = None
    """Flag indicating whether to select all pytest cases."""

    IDF_CI_SKIP_TARGET_TEST_JOBS: t.Optional[bool] = None
    """Generate a passing placeholder instead of target-test jobs."""

    IDF_CI_SELECT_BY_TARGETS: t.Optional[str] = None
    """comma-separated list of targets to be built and tested."""

    IDF_CI_BUILD_ONLY_TEST_RELATED_APPS: t.Optional[bool] = None
    """Flag indicating whether to build only test-related apps."""

    IDF_CI_BUILD_ONLY_NON_TEST_RELATED_APPS: t.Optional[bool] = None
    """Flag indicating whether to build only non-test-related apps."""

    _logged_selections: t.Set[str] = PrivateAttr(default_factory=set)

    def model_post_init(self, __context: t.Any) -> None:
        if self.IDF_CI_BUILD_ONLY_TEST_RELATED_APPS and self.IDF_CI_BUILD_ONLY_NON_TEST_RELATED_APPS:
            raise SystemExit(
                'Cannot set both `IDF_CI_BUILD_ONLY_TEST_RELATED_APPS` and `IDF_CI_BUILD_ONLY_NON_TEST_RELATED_APPS`'
            )

    @property
    def artifact_pipeline_source(self) -> t.Optional[str]:
        """Pipeline source to pass to child pipelines

        Returns None when it is unknown, i.e. in a child pipeline without
        ``IDF_CI_ARTIFACT_PIPELINE_SOURCE``.
        """
        source = self.IDF_CI_ARTIFACT_PIPELINE_SOURCE or ('tag' if self.CI_COMMIT_TAG else self.CI_PIPELINE_SOURCE)
        if not source or source == 'parent_pipeline':
            return None
        return source

    @property
    def s3_prefix_pipeline_source(self) -> t.Optional[str]:
        """Pipeline source part of the S3 artifact prefix.

        ``merge_request_event`` maps to None to keep the original prefix. In child
        pipelines ``CI_PIPELINE_SOURCE`` is ``parent_pipeline``, so the real source must
        be passed down via ``IDF_CI_ARTIFACT_PIPELINE_SOURCE``.
        """
        if self.artifact_pipeline_source == 'merge_request_event':
            return None
        return self.artifact_pipeline_source

    @property
    def select_all_pytest_cases(self) -> bool:
        """Determine if all pytest cases should be selected.

        :returns: True if this is a full pipeline run, False otherwise
        """
        if self.IDF_CI_SELECT_ALL_PYTEST_CASES:
            self._log_selection('Selecting all pytest cases since `IDF_CI_SELECT_ALL_PYTEST_CASES=1`')
            return True

        return False

    @property
    def select_by_filter_expr(self) -> t.Optional[str]:
        """Get the filter expression for pytest cases.

        :returns: The filter expression if set, None otherwise
        """
        if self.IDF_CI_SELECT_ALL_PYTEST_CASES:
            if (
                self.IDF_CI_SELECT_BY_FILTER_EXPR
                and 'ignored-filter' not in self._logged_selections
                and logger.isEnabledFor(logging.WARNING)
            ):
                self._logged_selections.add('ignored-filter')
                logger.warning('Ignoring `IDF_CI_SELECT_BY_FILTER_EXPR` because `IDF_CI_SELECT_ALL_PYTEST_CASES=1`')
            return None
        if self.IDF_CI_SELECT_BY_FILTER_EXPR:
            self._log_selection('Selecting pytest cases with filter expression: %s', self.IDF_CI_SELECT_BY_FILTER_EXPR)
            return self.IDF_CI_SELECT_BY_FILTER_EXPR

        return None

    @property
    def select_by_targets(self) -> t.Optional[t.List[str]]:
        """Get the list of targets to be built and tested.

        :returns: List of targets if set, None otherwise
        """
        if self.IDF_CI_SELECT_BY_TARGETS:
            targets = [_t.strip() for _t in self.IDF_CI_SELECT_BY_TARGETS.split(',') if _t.strip()]
            self._log_selection('Selecting targets: %s. ONLY build and test these targets!!!', targets)
            return targets

        return None

    def _log_selection(self, message: str, *args: object) -> None:
        if message not in self._logged_selections and logger.isEnabledFor(logging.INFO):
            self._logged_selections.add(message)
            logger.info(message, *args)


@lru_cache(maxsize=1)
def _load_env_vars(_snapshot: t.Tuple[t.Tuple[str, str], ...]) -> GitlabEnvVars:
    return GitlabEnvVars()


def get_env_vars() -> GitlabEnvVars:
    """Reuse one snapshot until a supported environment variable changes."""
    # The environment scan still runs on every call; only Pydantic construction
    # is cached. The key changes when the CLI injects runtime envs or a caller
    # temporarily overrides a supported variable.
    return _load_env_vars(
        tuple(sorted((key, value) for key, value in os.environ.items() if key.upper() in GitlabEnvVars.model_fields))
    )
