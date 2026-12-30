# SPDX-FileCopyrightText: 2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0
import json
from urllib.parse import parse_qs, urlsplit

import pytest
from requests import Response, Session

from idf_ci.cli import click_cli

_SHA = 'release-commit'
_TAG = 'v5.4.1'
_COMMAND = ['gitlab', 'verify-release-tag-pipeline']


@pytest.fixture
def release_api(monkeypatch):
    pipeline = {'id': 20, 'sha': _SHA, 'ref': _TAG, 'source': 'push'}
    responses = {
        'merge_requests/8': {'iid': 8, 'sha': _SHA},
        'pipelines': [pipeline],
        'pipelines/20': {**pipeline, 'tag': True, 'status': 'success'},
        f'repository/tags/{_TAG}': {'name': _TAG, 'protected': True, 'commit': {'id': _SHA}},
    }

    def send(_session, request, **_kwargs):
        assert request.method == 'GET'
        assert request.headers['PRIVATE-TOKEN'] == 'cli-read-token'
        url = urlsplit(request.url)
        assert url.netloc == 'gitlab.example'
        prefix = '/api/v4/projects/13/'
        assert url.path.startswith(prefix)
        endpoint = url.path[len(prefix) :]
        if endpoint == 'pipelines':
            query = parse_qs(url.query)
            assert (query['sha'], query['order_by'], query['sort']) == ([_SHA], ['id'], ['desc'])

        payload = responses[endpoint]
        response = Response()
        response.url = request.url
        response.headers['Content-Type'] = 'application/json'
        response.status_code = 404 if payload is None else 200
        response._content = json.dumps(payload).encode()
        return response

    monkeypatch.setattr(Session, 'send', send)
    return responses


@pytest.fixture
def manual_pipeline(release_api):
    release_api['pipelines/20']['status'] = 'manual'
    release_api['pipelines/20/jobs'] = []
    release_api['pipelines/20/bridges'] = []
    return release_api


@pytest.fixture
def verify(runner):
    def invoke(*args, **env):
        defaults = {
            'CI_SERVER_URL': 'https://gitlab.example',
            'CI_MERGE_REQUEST_PROJECT_ID': '13',
            'CI_PROJECT_ID': '999',
            'CI_MERGE_REQUEST_IID': '8',
            'CI_MERGE_REQUEST_SOURCE_BRANCH_SHA': _SHA,
            'CI_COMMIT_SHA': 'merge-result',
        }
        return runner.invoke(click_cli, [*_COMMAND, '--token', 'cli-read-token', *args], env={**defaults, **env})

    return invoke


@pytest.mark.usefixtures('release_api')
def test_successful_detached_mr_pipeline_passes_without_requesting_jobs_or_bridges(verify):
    result = verify(CI_MERGE_REQUEST_SOURCE_BRANCH_SHA='', CI_COMMIT_SHA=_SHA)

    assert result.exit_code == 0, result.output
    assert f'Verified release tag {_TAG} (pipeline #20) at {_SHA}' in result.output


def test_manual_pipeline_uses_latest_attempts_across_jobs_and_bridges(verify, manual_pipeline):
    manual_pipeline['pipelines/20/jobs'].extend(
        [
            {'id': 24, 'name': 'test', 'status': 'success', 'allow_failure': False},
            {'id': 12, 'name': 'test', 'status': 'failed', 'allow_failure': False},
            {'id': 13, 'name': 'deploy', 'status': 'manual', 'allow_failure': False},
            {'id': 14, 'name': 'optional', 'status': 'failed', 'allow_failure': True},
            {'id': 15, 'name': 'downstream', 'status': 'failed', 'allow_failure': False},
        ]
    )
    manual_pipeline['pipelines/20/bridges'].extend(
        [
            {'id': 40, 'name': 'downstream', 'status': 'success', 'allow_failure': False},
            {'id': 39, 'name': 'downstream', 'status': 'failed', 'allow_failure': False},
        ]
    )

    result = verify()

    assert result.exit_code == 0, result.output
    assert f'Verified release tag {_TAG} (pipeline #20) at {_SHA}' in result.output


def test_manual_pipeline_rejects_unsuccessful_blocking_attempts(verify, manual_pipeline):
    manual_pipeline['pipelines/20/jobs'].extend(
        [
            {'id': 40, 'name': 'test', 'status': 'success', 'allow_failure': False},
            {'id': 41, 'name': 'recovery:manual', 'status': 'failed', 'allow_failure': False},
        ]
    )
    manual_pipeline['pipelines/20/bridges'].append(
        {'id': 42, 'name': 'downstream', 'status': 'running', 'allow_failure': False}
    )

    result = verify()

    assert result.exit_code == 1
    assert f'Pipeline #20 ({_TAG})' in result.output
    assert 'recovery:manual: status=failed, allow_failure=False' in result.output
    assert 'downstream: status=running, allow_failure=False' in result.output


def test_manual_pipeline_requires_success_on_a_latest_attempt(verify, manual_pipeline):
    manual_pipeline['pipelines/20/bridges'].extend(
        [
            {'id': 40, 'name': 'downstream', 'status': 'success', 'allow_failure': True},
            {'id': 41, 'name': 'downstream', 'status': 'failed', 'allow_failure': True},
        ]
    )

    result = verify()

    assert result.exit_code == 1
    assert f'Pipeline #20 ({_TAG}): manual pipeline has no successful jobs or bridges' in result.output


def test_rejects_running_pipeline_without_requesting_jobs_or_bridges(verify, release_api):
    release_api['pipelines/20']['status'] = 'running'

    result = verify()

    assert result.exit_code == 1
    assert f'Pipeline #20 ({_TAG}): pipeline status=running; expected success or manual' in result.output


def test_rejects_unprotected_mismatched_and_missing_tags(verify, release_api):
    release_api[f'repository/tags/{_TAG}']['protected'] = False
    for pipeline_id, ref, tag in [
        (19, 'v5.5', {'protected': True, 'commit': {'id': 'another-commit'}}),
        (18, 'v5.6', None),
    ]:
        pipeline = {'id': pipeline_id, 'sha': _SHA, 'ref': ref, 'source': 'push'}
        release_api['pipelines'].append(pipeline)
        release_api[f'pipelines/{pipeline_id}'] = {**pipeline, 'tag': True, 'status': 'success'}
        release_api[f'repository/tags/{ref}'] = tag

    result = verify()

    assert result.exit_code == 1
    assert f'Pipeline #20 ({_TAG}): repository tag is not protected' in result.output
    assert f'Pipeline #19 (v5.5): repository tag points to another-commit, expected {_SHA}' in result.output
    assert 'Pipeline #18 (v5.6): repository tag not found' in result.output


def test_mr_head_mismatch(verify, release_api):
    release_api['merge_requests/8']['sha'] = 'new-mr-head'
    del release_api['pipelines']

    result = verify()

    assert result.exit_code == 1
    assert f'MR !8 HEAD is new-mr-head, but the current pipeline is for {_SHA}' in result.output


def test_only_newest_push_or_api_tag_pipeline_per_tag_is_eligible(verify, release_api):
    latest = release_api['pipelines'][0]
    same_ref_branch = {**latest, 'id': 21}
    release_api['pipelines'] = [
        {**latest, 'id': 23, 'source': 'schedule'},
        {**latest, 'id': 22, 'sha': 'wrong-commit'},
        same_ref_branch,
        latest,
        {**latest, 'id': 19, 'source': 'api'},
    ]
    release_api['pipelines/21'] = {**same_ref_branch, 'tag': False}
    release_api['pipelines/20']['status'] = 'failed'
    release_api['pipelines/19'] = {**release_api['pipelines'][-1], 'tag': True, 'status': 'success'}

    result = verify()

    assert result.exit_code == 1
    assert f'Pipeline #20 ({_TAG}): pipeline status=failed' in result.output


@pytest.mark.parametrize('ref', ['v6.0', 'v6.0.1.2-rc1'])
def test_skips_malformed_version_tag_and_accepts_another_valid_tag(verify, release_api, ref):
    release_api[f'repository/tags/{_TAG}']['protected'] = False
    pipeline = {'id': 18, 'sha': _SHA, 'ref': ref, 'source': 'api'}
    release_api['pipelines'].extend([{**pipeline, 'id': 19, 'ref': 'v6.0foo'}, pipeline])
    release_api['pipelines/18'] = {**pipeline, 'tag': True, 'status': 'success'}
    release_api[f'repository/tags/{ref}'] = {'name': ref, 'protected': True, 'commit': {'id': _SHA}}

    result = verify()

    assert result.exit_code == 0, result.output
    assert f'Verified release tag {ref} (pipeline #18)' in result.output


@pytest.mark.usefixtures('release_api')
def test_command_line_overrides_ci_defaults(verify):
    result = verify(
        '--gitlab-url',
        'https://gitlab.example',
        '--project-id',
        '13',
        '--mr-iid',
        '8',
        '--commit-sha',
        _SHA,
        CI_SERVER_URL='https://wrong.example',
        CI_MERGE_REQUEST_PROJECT_ID='999',
        CI_MERGE_REQUEST_IID='99',
        CI_MERGE_REQUEST_SOURCE_BRANCH_SHA='wrong-commit',
    )

    assert result.exit_code == 0, result.output


def test_token_must_be_passed_as_command_line_option(runner):
    result = runner.invoke(
        click_cli, _COMMAND, env={'CI_BOT_READ_API_TOKEN': 'env-token', 'GITLAB_ACCESS_TOKEN': 'env-token'}
    )

    assert result.exit_code == 2
    assert "Missing option '--token'" in result.output
