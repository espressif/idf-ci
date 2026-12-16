# SPDX-FileCopyrightText: 2025-2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0
import logging
import re
import typing as t

import yaml

from idf_ci.envs import get_env_vars

logger = logging.getLogger(__name__)


def pipeline_variables() -> t.Dict[str, str]:
    """Extract pipeline variables from Gitlab MR predefined variables.

    Possibly set the following variables:

    - IDF_CI_IS_DEBUG_PIPELINE

      Set to '1' if the pipeline is a debug pipeline, will fail at the last stage.

    - IDF_CI_SELECT_ALL_PYTEST_CASES

      Selecting all pytest cases to run

    - IDF_CI_SELECT_BY_FILTER_EXPR

      Build and test only the test cases that match the filter expression (pytest -k)

    - IDF_CI_SELECT_BY_TARGETS, IDF_CI_SKIP_TARGET_TEST_JOBS

      Re-export explicitly configured target selection and test-job skip controls.

    Values computed from pipeline type or MR metadata take precedence over forwarded
    environment values in the dotenv output for downstream jobs.

    - PIPELINE_COMMIT_SHA

      Real commit SHA, instead of the merged result commit SHA

    - INCLUDE_NIGHTLY_RUN

      Run all test cases with or without `nightly_run` marker

    - NIGHTLY_RUN

      Run only test cases with `nightly_run` marker, by default, test cases with
      `nightly_run` marker are skipped
    """
    res: t.Dict[str, str] = {}
    envs = get_env_vars()
    # GitLab trigger jobs can disable variable inheritance. Re-export explicit
    # selection controls in the pipeline_variables dotenv artifact for jobs
    # that fetch it through needs, without inventing values for unset fields.
    forwarded = {}
    for key in (
        'IDF_CI_SELECT_BY_FILTER_EXPR',
        'IDF_CI_SELECT_ALL_PYTEST_CASES',
        'IDF_CI_SKIP_TARGET_TEST_JOBS',
        'IDF_CI_SELECT_BY_TARGETS',
    ):
        value = getattr(envs, key)
        if value is not None:
            forwarded[key] = str(int(value)) if isinstance(value, bool) else value

    # non-MR pipelines
    if envs.CI_MERGE_REQUEST_IID is None:
        if not envs.IDF_CI_SELECT_BY_FILTER_EXPR:
            res['IDF_CI_SELECT_ALL_PYTEST_CASES'] = '1'
            logger.info('Setting `IDF_CI_SELECT_ALL_PYTEST_CASES=1` since running in a non-MR pipeline')

        if envs.CI_COMMIT_SHA:
            res['PIPELINE_COMMIT_SHA'] = envs.CI_COMMIT_SHA
            logger.info('Setting `PIPELINE_COMMIT_SHA` to `CI_COMMIT_SHA` since running in a non-MR pipeline')
        return {**forwarded, **res}

    if envs.CI_MERGE_REQUEST_SOURCE_BRANCH_SHA:
        res['PIPELINE_COMMIT_SHA'] = envs.CI_MERGE_REQUEST_SOURCE_BRANCH_SHA
        logger.info('Setting `PIPELINE_COMMIT_SHA` to `CI_MERGE_REQUEST_SOURCE_BRANCH_SHA`')

    if envs.CI_PYTHON_CONSTRAINT_BRANCH:
        res['IDF_CI_SELECT_ALL_PYTEST_CASES'] = '1'
        logger.info(
            'Setting `IDF_CI_SELECT_ALL_PYTEST_CASES=1` since pipeline is triggered with a python constraint branch'
        )
    else:
        mr_labels = (envs.CI_MERGE_REQUEST_LABELS or '').split(',')
        if 'include_nightly_run' in mr_labels:
            res['INCLUDE_NIGHTLY_RUN'] = '1'
            logger.info('Setting `INCLUDE_NIGHTLY_RUN=1` since MR label `include_nightly_run` is set')
            res['NIGHTLY_RUN'] = '1'
            logger.info('Setting `NIGHTLY_RUN=1` since MR label `include_nightly_run` is set')

        if 'nightly' in mr_labels:
            res['NIGHTLY_RUN'] = '1'
            logger.info('Setting `NIGHTLY_RUN=1` since MR label `nightly` is set')

        if 'BUILD_AND_TEST_ALL_APPS' in mr_labels:
            res['IDF_CI_SELECT_ALL_PYTEST_CASES'] = '1'
            logger.info('Setting `IDF_CI_SELECT_ALL_PYTEST_CASES=1` since MR label `BUILD_AND_TEST_ALL_APPS` is set')
        else:
            if envs.CI_MERGE_REQUEST_DESCRIPTION:
                pattern = r'^## Dynamic Pipeline Configuration(?:[^`]*?)```(?:\w+)(.*?)```'
                result = re.search(pattern, envs.CI_MERGE_REQUEST_DESCRIPTION, re.DOTALL | re.MULTILINE)
                if result:
                    data = yaml.safe_load(result.group(1))
                    if 'Test Case Filters' in data:
                        res['IDF_CI_SELECT_BY_FILTER_EXPR'] = ' or '.join(data.get('Test Case Filters'))
                        logger.info(
                            f'Setting `IDF_CI_SELECT_BY_FILTER_EXPR={res["IDF_CI_SELECT_BY_FILTER_EXPR"]}` '
                            f'based on MR description "Test Case Filters"'
                        )
                        res['IDF_CI_IS_DEBUG_PIPELINE'] = '1'
                        logger.info('Setting `IDF_CI_IS_DEBUG_PIPELINE=1` based on MR description "Test Case Filters"')

                    if 'Select by Targets' in data:
                        res['IDF_CI_SELECT_BY_TARGETS'] = ','.join(data.get('Select by Targets'))
                        logger.info(
                            f'Setting `IDF_CI_SELECT_BY_TARGETS={res["IDF_CI_SELECT_BY_TARGETS"]}` '
                            f'based on MR description "Select by Targets"'
                        )

    return {**forwarded, **res}
