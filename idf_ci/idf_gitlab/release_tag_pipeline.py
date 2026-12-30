# SPDX-FileCopyrightText: 2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0
import re
import typing as t
from itertools import chain

from gitlab.exceptions import GitlabGetError
from gitlab.v4.objects import Project, ProjectPipeline, ProjectPipelineBridge, ProjectPipelineJob

_VERSION_TAG = re.compile(r'^v\d+\.\d+(?:\.\d+)*(?:$|-)', re.ASCII)
_PipelineJob = t.Union[ProjectPipelineJob, ProjectPipelineBridge]


class ReleaseTagPipelineError(RuntimeError):
    """No eligible release tag pipeline could be verified."""


def _check_manual_pipeline(pipeline: ProjectPipeline) -> t.List[str]:
    attempts: t.Iterable[_PipelineJob] = chain(
        pipeline.jobs.list(iterator=True, include_retried=True),
        pipeline.bridges.list(iterator=True),
    )
    latest: t.Dict[str, _PipelineJob] = {}
    for job in attempts:
        if job.name not in latest or job.id > latest[job.name].id:
            latest[job.name] = job

    failures = [
        f'{name}: status={job.status}, allow_failure={job.allow_failure!r}'
        for name, job in sorted(latest.items())
        if job.allow_failure is not True and job.status not in {'manual', 'success'}
    ]
    if not any(job.status == 'success' for job in latest.values()):
        failures.append('manual pipeline has no successful jobs or bridges')
    return failures


def _check_pipeline(project: Project, pipeline: ProjectPipeline, sha: str) -> t.List[str]:
    try:
        tag = project.tags.get(pipeline.ref)
    except GitlabGetError as e:
        if e.response_code != 404:
            raise
        return ['repository tag not found']

    if tag.protected is not True:
        return ['repository tag is not protected']
    tag_sha = tag.commit['id']
    if tag_sha != sha:
        return [f'repository tag points to {tag_sha}, expected {sha}']

    if pipeline.status == 'success':
        return []
    if pipeline.status == 'manual':
        return _check_manual_pipeline(pipeline)
    return [f'pipeline status={pipeline.status}; expected success or manual']


def verify_release_tag_pipeline(project: Project, mr_iid: int, sha: str) -> ProjectPipeline:
    """Return the first passing protected release tag pipeline for the current MR HEAD."""
    mr = project.mergerequests.get(mr_iid)
    if mr.sha != sha:
        raise ReleaseTagPipelineError(f'MR !{mr_iid} HEAD is {mr.sha}, but the current pipeline is for {sha}.')

    seen_tags: t.Set[str] = set()
    diagnostics = []
    for candidate in project.pipelines.list(sha=sha, order_by='id', sort='desc', iterator=True):
        if (
            candidate.sha != sha
            or candidate.source not in {'push', 'api'}
            or not _VERSION_TAG.match(candidate.ref)
            or candidate.ref in seen_tags
        ):
            continue

        # GitLab does not include the tag flag in its pipeline list response.
        pipeline = project.pipelines.get(candidate.id)
        if pipeline.tag is not True:
            continue
        seen_tags.add(pipeline.ref)

        failures = _check_pipeline(project, pipeline, sha)
        if not failures:
            return pipeline
        diagnostics.append(f'  Pipeline #{pipeline.id} ({pipeline.ref}): ' + '; '.join(failures))

    if not diagnostics:
        diagnostics.append('  No push or API pipelines for version tags matched this SHA.')
    raise ReleaseTagPipelineError(
        '\n'.join([f'No passing protected release tag pipeline for MR !{mr_iid} at {sha}.', *diagnostics])
    )
