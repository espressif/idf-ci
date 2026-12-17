# SPDX-FileCopyrightText: 2025-2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0

import logging
import os
import re
import time
import typing as t
from collections import defaultdict
from contextlib import contextmanager
from pathlib import Path

from idf_build_apps import SESSION_ARGS
from idf_build_apps.app import App, CMakeApp
from idf_build_apps.args import FindArguments
from idf_build_apps.constants import ALL_TARGETS, BuildStatus
from idf_build_apps.manifest.manifest import DEFAULT_BUILD_TARGETS, FolderRule, Manifest
from idf_build_apps.utils import BaseModel as IdfBaseModel
from idf_build_apps.utils import config_rules_from_str, to_absolute_path
from jinja2 import Environment, FileSystemLoader

try:
    from idf_build_apps.finder import find_app_configs as _iba_find_app_configs
except ImportError:
    _find_app_configs_impl: t.Optional[
        t.Callable[[str, t.Optional[t.List[str]]], t.List[t.Tuple[t.Optional[str], str]]]
    ] = None
else:
    _find_app_configs_impl = _iba_find_app_configs

try:
    from idf_build_apps.app import (
        _sdkconfig_defaults_candidates as _iba_sdkconfig_defaults_candidates,
    )
    from idf_build_apps.app import (
        _sdkconfig_target_from_match as _iba_sdkconfig_target_from_match,
    )
    from idf_build_apps.app import (
        _sdkconfig_target_with_overrides as _iba_sdkconfig_target_with_overrides,
    )
except ImportError:
    _sdkconfig_defaults_candidates: t.Optional[t.Callable[[t.Optional[str]], t.List[str]]] = None
    _sdkconfig_target_from_match: t.Optional[t.Callable[[t.Optional[t.Match[str]]], t.Optional[str]]] = None
    _sdkconfig_target_with_overrides: t.Optional[t.Callable[[t.Optional[str]], t.Optional[str]]] = None
else:
    _sdkconfig_defaults_candidates = _iba_sdkconfig_defaults_candidates
    _sdkconfig_target_from_match = _iba_sdkconfig_target_from_match
    _sdkconfig_target_with_overrides = _iba_sdkconfig_target_with_overrides

from idf_ci import get_pytest_cases
from idf_ci.build_collect.models import (
    AppInfo,
    AppKey,
    AppStatus,
    CaseInfo,
    CollectResult,
    MissingAppInfo,
    ProjectInfo,
)
from idf_ci.idf_pytest import PytestCase
from idf_ci.scripts import _sort_apps
from idf_ci.utils import deduplicate_logs

logger = logging.getLogger(__name__)

_CMAKE_IS_APP_FUNC = getattr(CMakeApp.is_app, '__func__', None)


def normalize_path(path: str) -> str:
    return Path(path).absolute().as_posix()


@contextmanager
def _cached_manifest(manifest: t.Optional[Manifest]) -> t.Iterator[None]:
    """Temporarily cache Manifest rule lookups and target evaluations on ``manifest``."""
    if manifest is None:
        yield
        return

    orig_most_suitable_rule = manifest.most_suitable_rule
    orig_enable_build_targets = manifest.enable_build_targets
    orig_enable_test_targets = manifest.enable_test_targets

    rule_cache: t.Dict[str, FolderRule] = {}
    build_targets_cache: t.Dict[t.Tuple[str, t.Optional[str], str, str], t.List[str]] = {}
    test_targets_cache: t.Dict[t.Tuple[str, t.Optional[str], str, str], t.List[str]] = {}

    def cached_most_suitable_rule(_folder: str) -> FolderRule:
        cached = rule_cache.get(_folder)
        if cached is None:
            cached = orig_most_suitable_rule(_folder)
            rule_cache[_folder] = cached
        return cached

    def cached_enable_build_targets(
        folder: str,
        default_sdkconfig_target: t.Optional[str] = None,
        config_name: t.Optional[str] = None,
    ) -> t.List[str]:
        rule = cached_most_suitable_rule(folder)
        toolchain = os.getenv('IDF_TOOLCHAIN', 'gcc')
        key = (rule.folder, default_sdkconfig_target, config_name or '', toolchain)
        cached = build_targets_cache.get(key)
        if cached is None:
            cached = rule.enable_build_targets(default_sdkconfig_target, config_name)
            build_targets_cache[key] = cached
        return list(cached)

    def cached_enable_test_targets(
        folder: str,
        default_sdkconfig_target: t.Optional[str] = None,
        config_name: t.Optional[str] = None,
    ) -> t.List[str]:
        rule = cached_most_suitable_rule(folder)
        toolchain = os.getenv('IDF_TOOLCHAIN', 'gcc')
        key = (rule.folder, default_sdkconfig_target, config_name or '', toolchain)
        cached = test_targets_cache.get(key)
        if cached is None:
            build_targets = build_targets_cache.get(key)
            if build_targets is None:
                build_targets = rule.enable_build_targets(default_sdkconfig_target, config_name)
                build_targets_cache[key] = build_targets
            cached = [
                target
                for target in build_targets
                if not any(clause.get_value(target, config_name or '') for clause in rule.disable_test)
            ]
            test_targets_cache[key] = cached
        return list(cached)

    had_most_suitable = 'most_suitable_rule' in manifest.__dict__
    had_enable_build = 'enable_build_targets' in manifest.__dict__
    had_enable_test = 'enable_test_targets' in manifest.__dict__

    setattr(manifest, 'most_suitable_rule', cached_most_suitable_rule)
    setattr(manifest, 'enable_build_targets', cached_enable_build_targets)
    setattr(manifest, 'enable_test_targets', cached_enable_test_targets)
    try:
        yield
    finally:
        for attr, had_own, orig_fn in (
            ('most_suitable_rule', had_most_suitable, orig_most_suitable_rule),
            ('enable_build_targets', had_enable_build, orig_enable_build_targets),
            ('enable_test_targets', had_enable_test, orig_enable_test_targets),
        ):
            if had_own:
                setattr(manifest, attr, orig_fn)
            elif attr in manifest.__dict__:
                delattr(manifest, attr)


@contextmanager
def _in_memory_sdkconfig_processing(app_cls: t.Type[App]) -> t.Iterator[None]:
    """Process sdkconfig files in memory without mutating expanded_sdkconfig_files on disk."""
    if (
        _sdkconfig_defaults_candidates is None
        or _sdkconfig_target_from_match is None
        or _sdkconfig_target_with_overrides is None
        or not (
            hasattr(app_cls, '_process_sdkconfig_files')
            and app_cls._process_sdkconfig_files is App._process_sdkconfig_files
        )
    ):
        yield
        return

    defaults_candidates_fn = _sdkconfig_defaults_candidates
    target_from_match_fn = _sdkconfig_target_from_match
    target_with_overrides_fn = _sdkconfig_target_with_overrides

    file_read_cache: t.Dict[str, t.Tuple[str, t.List[str], bool]] = {}
    static_parse_cache: t.Dict[
        t.Tuple[str, t.Type[App], bool],
        t.Tuple[t.Optional[str], t.Tuple[t.Tuple[str, str], ...], bool],
    ] = {}
    defaults_cache: t.Dict[t.Tuple[str, t.Tuple[str, ...]], t.List[str]] = {}
    isfile_cache: t.Dict[str, bool] = {}

    def _cached_isfile(path: str) -> bool:
        res = isfile_cache.get(path)
        if res is None:
            res = os.path.isfile(path)
            isfile_cache[path] = res
        return res

    def _get_existing_files(
        app_dir: str,
        defaults: t.List[str],
        sdkconfig_path: t.Optional[str],
    ) -> t.List[str]:
        defaults_key = (app_dir, tuple(defaults))
        existing_defaults = defaults_cache.get(defaults_key)
        if existing_defaults is None:
            existing_defaults = []
            for candidate in defaults:
                if not _cached_isfile(candidate):
                    candidate = os.path.join(app_dir, candidate)
                    if not _cached_isfile(candidate):
                        continue
                existing_defaults.append(candidate)
            defaults_cache[defaults_key] = existing_defaults

        if not sdkconfig_path:
            return existing_defaults

        sdk_file = sdkconfig_path
        if not _cached_isfile(sdk_file):
            sdk_file = os.path.join(app_dir, sdk_file)
            if not _cached_isfile(sdk_file):
                return existing_defaults

        return [*existing_defaults, sdk_file]

    def _read_sdkconfig_file(filepath: str) -> t.Tuple[str, t.List[str], bool]:
        cached = file_read_cache.get(filepath)
        if cached is None:
            with open(filepath) as fr:
                raw_text = fr.read()
            lines = raw_text.splitlines(keepends=True)
            has_env_var = '$' in raw_text or (os.name == 'nt' and '%' in raw_text)
            cached = (raw_text, lines, has_env_var)
            file_read_cache[filepath] = cached
        return cached

    def _process_sdkconfig_files_in_memory(self: App) -> t.Tuple[t.List[str], t.Optional[str]]:
        real_sdkconfig_files: t.List[str] = []
        sdkconfig_files_defined_target: t.Optional[str] = None
        cmake_app = self if isinstance(self, CMakeApp) else None
        is_cmake = cmake_app is not None
        test_opts: t.Sequence[str] = cmake_app.SDKCONFIG_TEST_OPTS if cmake_app is not None else ()
        ignore_opts: t.Sequence[str] = cmake_app.SDKCONFIG_IGNORE_OPTS if cmake_app is not None else ()
        line_regex = self.SDKCONFIG_LINE_REGEX
        expanded_dir: t.Optional[str] = None

        defaults = defaults_candidates_fn(self.sdkconfig_defaults_str)
        for f in _get_existing_files(self.app_dir, defaults, self.sdkconfig_path):
            raw_text, lines, has_env_var = _read_sdkconfig_file(f)
            if not has_env_var:
                static_key = (f, type(self), is_cmake)
                static_res = static_parse_cache.get(static_key)
                if static_res is None:
                    file_defined_target: t.Optional[str] = None
                    file_cmake_vars: t.List[t.Tuple[str, str]] = []
                    skipped_any = False
                    for line in lines:
                        m = line_regex.match(line)
                        if m:
                            key, value = m.group(1), m.group(2)
                            if target_from_match_fn(m) is not None:
                                file_defined_target = value
                            if is_cmake:
                                if key in test_opts:
                                    file_cmake_vars.append((key, value))
                                    skipped_any = True
                                    continue
                                if key in ignore_opts:
                                    skipped_any = True
                                    continue
                    static_res = (file_defined_target, tuple(file_cmake_vars), skipped_any)
                    static_parse_cache[static_key] = static_res

                file_defined_target, cmake_items, content_changed = static_res
                if file_defined_target is not None:
                    sdkconfig_files_defined_target = file_defined_target
                if cmake_app is not None and cmake_items:
                    for key, value in cmake_items:
                        cmake_app.cmake_vars[key] = value
            else:
                out_lines: t.List[str] = []
                for line in lines:
                    expanded_line = os.path.expandvars(line)
                    m = line_regex.match(expanded_line)
                    if m:
                        key, value = m.group(1), m.group(2)
                        if target_from_match_fn(m) is not None:
                            sdkconfig_files_defined_target = value
                        if cmake_app is not None:
                            if key in test_opts:
                                cmake_app.cmake_vars[key] = value
                                continue
                            if key in ignore_opts:
                                continue
                    out_lines.append(expanded_line)
                content_changed = ''.join(out_lines) != raw_text

            if not content_changed:
                real_sdkconfig_files.append(f)
            else:
                if expanded_dir is None:
                    expanded_dir = os.path.join(
                        self.work_dir,
                        'expanded_sdkconfig_files',
                        os.path.basename(self.build_dir),
                    )
                real_sdkconfig_files.append(os.path.join(expanded_dir, os.path.basename(f)))

        if SESSION_ARGS.override_sdkconfig_file_path:
            real_sdkconfig_files.append(SESSION_ARGS.override_sdkconfig_file_path)

        return real_sdkconfig_files, target_with_overrides_fn(sdkconfig_files_defined_target)

    had_own_attr = '_process_sdkconfig_files' in app_cls.__dict__
    orig_method = app_cls.__dict__.get('_process_sdkconfig_files')
    setattr(app_cls, '_process_sdkconfig_files', _process_sdkconfig_files_in_memory)
    try:
        yield
    finally:
        if had_own_attr:
            setattr(app_cls, '_process_sdkconfig_files', orig_method)
        elif '_process_sdkconfig_files' in app_cls.__dict__:
            delattr(app_cls, '_process_sdkconfig_files')


def _find_app_configs(
    path: str,
    config_rules: t.Optional[t.List[str]] = None,
) -> t.List[t.Tuple[t.Optional[str], str]]:
    """Resolve app sdkconfig configs, falling back when ``idf-build-apps < 3.1.1``."""
    if _find_app_configs_impl is not None:
        return _find_app_configs_impl(path, config_rules)

    app_configs: t.List[t.Tuple[t.Optional[str], str]] = []
    default_config_name = ''
    sdkconfig_paths_matched = False
    parsed_rules = config_rules_from_str(config_rules)

    for rule in parsed_rules:
        if rule.negated:
            continue

        if not rule.file_name:
            default_config_name = rule.config_name
            continue

        sdkconfig_paths = sorted([str(p.resolve()) for p in Path(path).glob(rule.file_name)])
        if sdkconfig_paths:
            sdkconfig_paths_matched = True

        for sdkconfig_path in sdkconfig_paths:
            if any(sdkconfig_path.endswith(f'.{target}') for target in ALL_TARGETS):
                continue

            config_name = rule.config_name or ''
            if '*' in rule.file_name:
                regex_str = r'.*' + rule.file_name.replace('.', r'\.').replace('*', r'(.*)')
                groups = re.match(regex_str, sdkconfig_path)
                assert groups
                config_name = groups.group(1)

            app_configs.append((sdkconfig_path, config_name))

    negated_paths: t.Set[str] = set()
    for rule in parsed_rules:
        if not rule.negated:
            continue
        for matched in Path(path).glob(rule.file_name):
            negated_paths.add(str(matched.resolve()))

    if negated_paths:
        app_configs = [(p, n) for p, n in app_configs if p not in negated_paths]

    if not sdkconfig_paths_matched:
        app_configs.append((None, default_config_name))

    return app_configs


def _evaluate_app_dir(
    app_dir: str,
    active_targets: t.List[str],
    *,
    app_cls: t.Type[App],
    args: FindArguments,
    modified_manifest_rules_folders: t.Optional[t.Set[str]],
    dependency_driven_build_enabled: bool,
) -> t.Tuple[t.List[App], t.Set[str]]:
    """Evaluate all configured apps at ``app_dir`` for ``active_targets``."""
    app_configs = _find_app_configs(app_dir, args.config_rules)
    discovered: t.List[App] = []
    matched_targets: t.Set[str] = set()

    for target in active_targets:
        target_apps: t.List[App] = []
        for sdkconfig_path, config_name in app_configs:
            app = app_cls(
                app_dir,
                target,
                sdkconfig_path=sdkconfig_path,
                config_name=config_name,
                work_dir=args.work_dir,
                build_dir=args.build_dir,
                build_log_filename=args.build_log_filename,
                size_json_filename=args.size_json_filename,
                size_json_extra_args=args.size_json_extra_args,
                check_warnings=args.check_warnings,
                sdkconfig_defaults_str=args.sdkconfig_defaults,
            )

            if app.sdkconfig_files_defined_idf_target and app.target != app.sdkconfig_files_defined_idf_target:
                continue

            app.check_should_build(
                manifest_rootpath=args.manifest_rootpath,
                modified_manifest_rules_folders=modified_manifest_rules_folders,
                modified_components=args.modified_components,
                modified_files=args.modified_files,
                check_app_dependencies=dependency_driven_build_enabled,
            )
            app.check_should_test()

            if app.build_status == BuildStatus.DISABLED:
                should_include = args.include_disabled_apps
            elif app.build_status == BuildStatus.SKIPPED:
                should_include = args.include_skipped_apps
            else:
                should_include = True

            if should_include:
                target_apps.append(app)

        if target_apps:
            matched_targets.add(target)
            discovered.extend(target_apps)

    return discovered, matched_targets


def _deduplicate_apps(apps: t.List[App]) -> t.List[App]:
    """Deduplicate apps with first-wins semantics matching ``BaseModel.__eq__`` / ``__hash__``."""
    if len(apps) <= 1:
        return apps

    first_cls = type(apps[0])
    if (
        first_cls.__eq__ is not IdfBaseModel.__eq__
        or first_cls.__hash__ is not IdfBaseModel.__hash__
        or any(type(app) is not first_cls for app in apps)
    ):
        seen_apps: t.Set[App] = set()
        deduped: t.List[App] = []
        for app in apps:
            if app not in seen_apps:
                seen_apps.add(app)
                deduped.append(app)
        return deduped

    ignore_fields = set(first_cls.__EQ_IGNORE_FIELDS__)
    tune_fields = first_cls.__EQ_TUNE_FIELDS__
    default_tune_fields = App.__EQ_TUNE_FIELDS__
    field_names = tuple(
        k for k in (*first_cls.model_fields.keys(), *first_cls.model_computed_fields.keys()) if k not in ignore_fields
    )
    realpath_cache: t.Dict[str, str] = {}
    seen_keys: t.Set[t.Tuple[t.Any, ...]] = set()
    result: t.List[App] = []

    for app in apps:
        parts: t.List[t.Any] = []
        for k in field_names:
            val = getattr(app, k)
            if k in tune_fields:
                tune_fn = tune_fields[k]
                if tune_fn is default_tune_fields.get(k):
                    str_val = str(val)
                    tuned = realpath_cache.get(str_val)
                    if tuned is None:
                        tuned = os.path.realpath(os.path.expanduser(str_val))
                        realpath_cache[str_val] = tuned
                    val = tuned
                else:
                    val = tune_fn(val)
            elif isinstance(val, list):
                val = tuple(val)
            elif isinstance(val, dict):
                val = tuple(val.items())
            parts.append(val)
        key = (first_cls, *parts)
        if key not in seen_keys:
            seen_keys.add(key)
            result.append(app)

    return result


def _discover_build_apps(find_arguments: FindArguments) -> t.List[App]:
    """Discover buildable apps in a single directory walk with per-target pruning."""
    targets = DEFAULT_BUILD_TARGETS.get() if find_arguments.target == 'all' else [find_arguments.target]
    app_cls = t.cast(t.Type[App], find_arguments.build_system)
    modified_manifest_rules_folders = find_arguments.modified_manifest_rules_folders
    dependency_driven_build_enabled = find_arguments.dependency_driven_build_enabled
    use_cmake_files_hint = getattr(app_cls.is_app, '__func__', None) is _CMAKE_IS_APP_FUNC

    discovered: t.List[App] = []

    with _cached_manifest(App.MANIFEST), _in_memory_sdkconfig_processing(app_cls):
        if not find_arguments.recursive:
            for search_path in find_arguments.paths:
                search_path_str = os.fspath(search_path)
                if app_cls.is_app(search_path_str):
                    found, _ = _evaluate_app_dir(
                        search_path_str,
                        targets,
                        app_cls=app_cls,
                        args=find_arguments,
                        modified_manifest_rules_folders=modified_manifest_rules_folders,
                        dependency_driven_build_enabled=dependency_driven_build_enabled,
                    )
                    discovered.extend(found)
            return _sort_apps(_deduplicate_apps(discovered))

        exclude_paths = {to_absolute_path(p) for p in (find_arguments.exclude or [])}

        for search_path in find_arguments.paths:
            search_path_str = os.fspath(search_path)
            dir_targets: t.Dict[str, t.List[str]] = {search_path_str: list(targets)}

            for root, dirs, files in os.walk(search_path_str):
                active_targets = dir_targets.pop(root)
                root_path = to_absolute_path(root)

                if root_path in exclude_paths or os.path.basename(root_path) == 'managed_components':
                    del dirs[:]
                    continue

                is_app_dir = (
                    ('CMakeLists.txt' in files and app_cls.is_app(root))
                    if use_cmake_files_hint
                    else app_cls.is_app(root)
                )

                if is_app_dir:
                    found, matched_targets = _evaluate_app_dir(
                        root,
                        active_targets,
                        app_cls=app_cls,
                        args=find_arguments,
                        modified_manifest_rules_folders=modified_manifest_rules_folders,
                        dependency_driven_build_enabled=dependency_driven_build_enabled,
                    )
                    discovered.extend(found)
                    remaining_targets = [t_name for t_name in active_targets if t_name not in matched_targets]
                else:
                    remaining_targets = active_targets

                if not remaining_targets:
                    del dirs[:]
                else:
                    for d in dirs:
                        dir_targets[os.path.join(root, d)] = remaining_targets

    return _sort_apps(_deduplicate_apps(discovered))


def collect_build_apps(
    *,
    paths: t.Optional[t.List[str]] = None,
    include_only_enabled: bool = False,
) -> t.Tuple[t.Dict[AppKey, App], t.Dict[str, str]]:
    """Collect all buildable apps from given paths.

    :param paths: Paths to search for apps.
    :param include_only_enabled: If True, include only enabled apps.

    :returns: Tuple of dictionary with apps and mapping of normalized paths to original
        paths.
    """
    find_arguments = FindArguments(
        include_all_apps=not include_only_enabled,
        recursive=True,
        enable_preview_targets=True,
    )

    if paths is not None:
        find_arguments.paths = paths

    apps = _discover_build_apps(find_arguments)

    result: t.Dict[AppKey, App] = {}
    paths_mapping: t.Dict[str, str] = {}
    normalized_path_cache: t.Dict[str, str] = {}

    for app in apps:
        # Skip apps without config
        if app.config_name is None:
            continue

        path = app.app_dir
        normalized_path = normalized_path_cache.get(path)
        if normalized_path is None:
            normalized_path = normalize_path(path)
            normalized_path_cache[path] = normalized_path
        paths_mapping.setdefault(normalized_path, path)

        app_key = AppKey(
            path=normalized_path,
            target=app.target,
            config=app.config_name,
        )
        result.setdefault(app_key, app)

    return result, paths_mapping


def collect_test_apps(*, paths: t.Optional[t.List[str]] = None) -> t.Dict[AppKey, t.List[PytestCase]]:
    """Collect all apps referenced by pytest test cases from given paths.

    :param paths: Paths to search for test cases.

    :returns: Dictionary with apps containing list of test cases.
    """
    cases = get_pytest_cases(
        paths=paths,
        marker_expr='',
        additional_args=['--ignore-no-tests-collected-error'],
    )

    result: t.Dict[AppKey, t.List[PytestCase]] = defaultdict(list)
    normalized_path_cache: t.Dict[str, str] = {}
    for case in cases:
        for app in case.apps:
            normalized_path = normalized_path_cache.get(app.path)
            if normalized_path is None:
                normalized_path = normalize_path(app.path)
                normalized_path_cache[app.path] = normalized_path
            app_key = AppKey(
                path=normalized_path,
                target=app.target,
                config=app.config,
            )
            if case not in result[app_key]:
                result[app_key].append(case)

    return dict(result)


AppValue = t.TypeVar('AppValue')


def group_by_path(apps: t.Dict[AppKey, AppValue]) -> t.Dict[str, t.Dict[AppKey, AppValue]]:
    """Group apps by path.

    :param apps: Dictionary with apps.

    :returns: Dictionary grouped by path.
    """
    result: t.Dict[str, t.Dict[AppKey, AppValue]] = defaultdict(dict)
    for app_key, value in apps.items():
        result[app_key.path][app_key] = value
    return dict(result)


def enabled_test_targets(app: App) -> t.List[str]:
    """List of enabled test targets for the app.

    :param app: App instance.

    :returns: List of enabled test targets.
    """
    if app.MANIFEST is None:
        return list(ALL_TARGETS)

    return app.MANIFEST.enable_test_targets(app.app_dir, config_name=app.config_name)


def create_test_case_info(
    test_case: PytestCase,
    app: App,
    *,
    enabled_targets: t.Optional[t.List[str]] = None,
) -> CaseInfo:
    """Create information about test case for given app.

    :param test_case: PytestCase instance.
    :param app: App instance.
    :param enabled_targets: Precomputed enabled test targets for ``app``.

    :returns: CaseInfo instance.
    """
    resolved_enabled_targets = enabled_targets if enabled_targets is not None else enabled_test_targets(app)

    marker_reason = test_case.is_disabled

    disabled_by_manifest = app.target not in resolved_enabled_targets
    disabled_by_marker = marker_reason is not None
    disabled = disabled_by_manifest or disabled_by_marker

    skip_reason = marker_reason or ''
    test_comment = app.test_comment or ''

    return CaseInfo(
        name=test_case.name,
        caseid=test_case.caseid,
        disabled=disabled,
        disabled_by_manifest=disabled_by_manifest,
        disabled_by_marker=disabled_by_marker,
        skip_reason=skip_reason,
        test_comment=test_comment,
    )


def create_test_case_missing_app_info(test_case: PytestCase):
    """Create information about test case with missing app.

    :param test_case: PytestCase instance.
    :param target: Target name.

    :returns: CaseInfo instance.
    """
    marker_reason = test_case.is_disabled

    disabled_by_marker = marker_reason is not None
    disabled = disabled_by_marker

    skip_reason = marker_reason or ''

    return CaseInfo(
        name=test_case.name,
        caseid=test_case.caseid,
        disabled=disabled,
        disabled_by_marker=disabled_by_marker,
        skip_reason=skip_reason,
    )


def matched_rules(app: App) -> t.Dict[str, t.List[str]]:
    if app.MANIFEST is None:
        return {}

    rule = app.MANIFEST.most_suitable_rule(app.app_dir)
    config_name = app.config_name or 'default'
    matched = {
        'enable': [str(clause) for clause in rule.enable if clause.get_value(app.target, config_name)],
        'disable': [str(clause) for clause in rule.disable if clause.get_value(app.target, config_name)],
        'disable_test': [str(clause) for clause in rule.disable_test if clause.get_value(app.target, config_name)],
    }

    if any(matched.values()):
        return matched

    return {}


def has_temporary_rule(app: App) -> bool:
    if app.MANIFEST is None:
        return False

    rule = app.MANIFEST.most_suitable_rule(app.app_dir)
    config_name = app.config_name or 'default'

    return any(
        clause.temporary and clause.get_value(app.target, config_name)
        for clause in [*rule.enable, *rule.disable, *rule.disable_test]
    )


def process_apps(
    build_apps: t.Dict[AppKey, App],
    test_apps: t.Dict[AppKey, t.List[PytestCase]],
) -> t.Tuple[
    t.List[AppInfo],
    t.Set[str],
    t.Set[str],
]:
    """Process buildable apps and attach test cases.

    :param build_apps: Dictionary with buildable apps.
    :param test_apps: Dictionary with apps referenced by test cases.

    :returns: Tuple of info about apps, used test cases, and disabled test cases.
    """
    result: t.List[AppInfo] = []
    used_test_cases: t.Set[str] = set()
    disabled_test_cases: t.Set[str] = set()

    enabled_targets_cache: t.Dict[t.Tuple[int, str, t.Optional[str]], t.List[str]] = {}
    rule_cache: t.Dict[t.Tuple[int, str], FolderRule] = {}
    rule_eval_cache: t.Dict[t.Tuple[int, str, str, str], t.Tuple[bool, t.Dict[str, t.List[str]]]] = {}

    for app_key, app in build_apps.items():
        test_cases = test_apps.get(app_key, [])
        test_case_info_list: t.List[CaseInfo] = []

        # Process test cases
        if test_cases:
            manifest_id = id(app.MANIFEST) if app.MANIFEST is not None else 0
            targets_key = (manifest_id, app.app_dir, app.config_name)
            enabled_targets = enabled_targets_cache.get(targets_key)
            if enabled_targets is None:
                enabled_targets = enabled_test_targets(app)
                enabled_targets_cache[targets_key] = enabled_targets

            for case in test_cases:
                info = create_test_case_info(case, app, enabled_targets=enabled_targets)
                test_case_info_list.append(info)

                if info.disabled:
                    disabled_test_cases.add(case.caseid)
                else:
                    used_test_cases.add(case.caseid)

        if app.MANIFEST is None:
            has_temp = False
            matched: t.Dict[str, t.List[str]] = {}
        else:
            manifest_id = id(app.MANIFEST)
            rule_key = (manifest_id, app.app_dir)
            rule = rule_cache.get(rule_key)
            if rule is None:
                rule = app.MANIFEST.most_suitable_rule(app.app_dir)
                rule_cache[rule_key] = rule

            config_name = app.config_name or 'default'
            eval_key = (manifest_id, rule.folder, app.target, config_name)
            cached_eval = rule_eval_cache.get(eval_key)
            if cached_eval is None:
                has_temp = False
                raw_matched: t.Dict[str, t.List[str]] = {
                    'enable': [],
                    'disable': [],
                    'disable_test': [],
                }
                for kind, clauses in (
                    ('enable', rule.enable),
                    ('disable', rule.disable),
                    ('disable_test', rule.disable_test),
                ):
                    for clause in clauses:
                        if clause.get_value(app.target, config_name):
                            raw_matched[kind].append(str(clause))
                            if clause.temporary:
                                has_temp = True
                matched = raw_matched if any(raw_matched.values()) else {}
                rule_eval_cache[eval_key] = (has_temp, matched)
            else:
                has_temp, cached_matched = cached_eval
                matched = {k: list(v) for k, v in cached_matched.items()} if cached_matched else {}

        result.append(
            AppInfo(
                target=app_key.target,
                config=app_key.config,
                build_status=app.build_status,
                build_comment=app.build_comment or '',
                test_comment=app.test_comment or '',
                test_cases=test_case_info_list,
                has_temp_rule=has_temp,
                matched_rules=matched,
            )
        )

    return result, used_test_cases, disabled_test_cases


def process_missing_apps(
    build_apps: t.Dict[AppKey, App],
    test_apps: t.Dict[AppKey, t.List[PytestCase]],
) -> t.Tuple[
    t.List[MissingAppInfo],
    t.Set[str],
]:
    """Find and process missing apps referenced by test cases.

    :param build_apps: Dictionary with buildable apps.
    :param test_apps: Dictionary with apps referenced by test cases.

    :returns: Tuple of info about missing apps and their test cases.
    """
    result: t.List[MissingAppInfo] = []
    missing_app_test_cases: t.Set[str] = set()
    missing_keys = set(test_apps.keys()) - set(build_apps.keys())

    for app_key in sorted(missing_keys):
        test_cases = test_apps[app_key]
        test_case_info_list: t.List[CaseInfo] = []

        # Process test cases
        for case in test_cases:
            info = create_test_case_missing_app_info(case)
            test_case_info_list.append(info)
            missing_app_test_cases.add(case.caseid)

        result.append(
            MissingAppInfo(
                target=app_key.target,
                config=app_key.config,
                test_cases=test_case_info_list,
            )
        )

    return result, missing_app_test_cases


def collect_apps(
    *,
    paths: t.Optional[t.List[str]] = None,
    include_only_enabled: bool = False,
) -> CollectResult:
    """Collect all apps and their corresponding test cases.

    :param paths: Paths to search.
    :param include_only_enabled: If True, only include enabled apps.

    :returns: CollectResult instance.
    """
    start_time = time.monotonic()

    with deduplicate_logs():
        logger.info('Collecting buildable apps...')
        build_apps, paths_mapping = collect_build_apps(paths=paths, include_only_enabled=include_only_enabled)

        logger.info('Collecting pytest test cases...')
        test_apps = collect_test_apps(paths=paths)

        build_apps_by_path = group_by_path(build_apps)
        test_apps_by_path = group_by_path(test_apps)

        result = CollectResult()
        project_paths = list(build_apps_by_path.keys())

        logger.info('Processing %d projects...', len(project_paths))
        manifest = next(iter(build_apps.values())).MANIFEST if build_apps else App.MANIFEST
        with _cached_manifest(manifest):
            for path in sorted(project_paths):
                original_path = paths_mapping[path]

                project_build_apps = build_apps_by_path.get(path, {})
                project_test_apps = test_apps_by_path.get(path, {})

                app_info, used_test_cases, disabled_test_cases = process_apps(
                    project_build_apps,
                    project_test_apps,
                )

                missing_app_info, missing_app_test_cases = process_missing_apps(
                    project_build_apps,
                    project_test_apps,
                )

                result.projects[original_path] = ProjectInfo(
                    apps=app_info,
                    missing_apps=missing_app_info,
                )

                result.summary.total_test_cases_used += len(used_test_cases)
                result.summary.total_test_cases_disabled += len(disabled_test_cases)
                result.summary.total_test_cases_missing_app += len(missing_app_test_cases)
                result.summary.total_test_cases += len(used_test_cases | disabled_test_cases | missing_app_test_cases)

        result.summary.total_projects = len(project_paths)
        result.summary.total_apps = sum(1 for app in build_apps.values() if app.build_status != BuildStatus.DISABLED)

        logger.info(
            'Collected %d projects, %d/%d enabled apps, %d test cases (used=%d, disabled=%d, missing_app=%d) in %.2fs',
            result.summary.total_projects,
            result.summary.total_apps,
            len(build_apps),
            result.summary.total_test_cases,
            result.summary.total_test_cases_used,
            result.summary.total_test_cases_disabled,
            result.summary.total_test_cases_missing_app,
            time.monotonic() - start_time,
        )

    return result


def format_as_json(result: CollectResult) -> str:
    """Format result as JSON.

    :param result: CollectResult instance.
    """
    return result.model_dump_json()


def format_as_html(result: CollectResult) -> str:
    """Format result as HTML.

    :param result: CollectResult instance.
    """
    context = get_html_context(result)

    loader = FileSystemLoader(Path(__file__).parent)
    env = Environment(loader=loader)
    template = env.get_template('template.html')

    return template.render(context)


def get_html_context(result: CollectResult) -> t.Dict[str, t.Any]:
    """Build template context for HTML output.

    Split out mainly for testability (avoid parsing HTML in unit tests).
    """
    rows = []
    all_targets: t.Set[str] = set()

    for project_path, project in result.projects.items():
        # Build mapping (target, config) -> app
        config_target_app: t.Dict[t.Tuple[str, str], AppInfo] = {}
        target_list: t.Set[str] = set()
        config_list: t.Set[str] = set()

        for app in project.apps:
            config_target_app[(app.target, app.config)] = app
            target_list.add(app.target)
            config_list.add(app.config)

        all_targets.update(target_list)
        config_list_sorted = sorted(config_list)
        target_list_sorted = sorted(target_list)

        total_tests = 0
        total_enabled_tests = 0
        details = []

        for config in config_list_sorted:
            detail_item: t.Dict[str, t.Any] = {'sdkconfig': config, 'coverage': 0, 'targets': []}
            targets_tested = 0
            targets_total = 0

            for target in target_list_sorted:
                target_info = create_target_info(target, config_target_app.get((target, config)))
                detail_item['targets'].append(target_info)

                if target_info['status'] != AppStatus.UNKNOWN:
                    targets_total += 1
                    if target_info['enabled_tests'] > 0:
                        targets_tested += 1

                total_tests += target_info['tests']
                total_enabled_tests += target_info['enabled_tests']

            if targets_total > 0:
                detail_item['coverage'] = (targets_tested / targets_total) * 100

            details.append(detail_item)

        # Collect test cases with missing apps (unknown sdkconfig)
        tests_unknown_sdkconfig = [tc.caseid for app in project.missing_apps for tc in app.test_cases]

        rows.append(
            {
                'project_path': project_path,
                'apps': sum(1 for app in project.apps if app.build_status != BuildStatus.DISABLED),
                'tests': total_tests,
                'enabled_tests': total_enabled_tests,
                'tests_unknown_sdkconfig': tests_unknown_sdkconfig,
                'target_list': target_list_sorted,
                'details': details,
            }
        )

    rows = sorted(rows, key=lambda x: str(x['project_path']))
    return {
        'targets': sorted(all_targets),
        'rows': rows,
    }


def create_target_info(target: str, app: t.Optional[AppInfo]) -> t.Dict[str, t.Any]:
    """Create information about target for HTML format.

    :param target: Target name.
    :param app: AppInfo instance or None if app is missing.

    :returns: Dictionary with target information.
    """
    info: t.Dict[str, t.Any] = {
        'name': target,
        'status': AppStatus.UNKNOWN,
        'status_label': '',
        'has_err': False,
        'is_disabled': False,
        'disable_reason': '',
        'tests': 0,
        'enabled_tests': 0,
        'has_temp_rule': False,
        'matched_rules': {},
    }

    if app is None:
        return info

    test_cases = app.test_cases
    disabled_cases = [tc for tc in test_cases if tc.disabled]
    enabled_count = len(test_cases) - len(disabled_cases)
    disabled_count = len(disabled_cases)

    info['tests'] = len(test_cases)
    info['enabled_tests'] = enabled_count

    # Determine status
    has_enabled_tests = enabled_count > 0
    has_skipped_tests = disabled_count > 0
    is_disabled = app.build_status == BuildStatus.DISABLED

    if is_disabled:
        info['is_disabled'] = True
        info['disable_reason'] = app.build_comment

    # Map (is_disabled, has_enabled_tests, has_skipped_tests) to AppStatus
    status_map = {
        (False, False, False): AppStatus.SHOULD_BE_BUILT,
        (False, True, False): AppStatus.SHOULD_BE_BUILT_AND_TESTS_ENABLED,
        (False, False, True): AppStatus.SHOULD_BE_BUILT_AND_TESTS_SKIPPED,
        (False, True, True): AppStatus.SHOULD_BE_BUILT_AND_TESTS_MIXED,
        (True, False, False): AppStatus.DISABLED,
        (True, True, False): AppStatus.DISABLED_AND_TESTS_ENABLED,
        (True, False, True): AppStatus.DISABLED_AND_TESTS_SKIPPED,
        (True, True, True): AppStatus.DISABLED_AND_TESTS_MIXED,
    }

    info['status'] = status_map[(is_disabled, has_enabled_tests, has_skipped_tests)]
    info['status_label'] = AppStatus.DISABLED if is_disabled else AppStatus.SHOULD_BE_BUILT
    info['has_temp_rule'] = app.has_temp_rule
    info['matched_rules'] = app.matched_rules

    # Check for mismatches
    disabled_by_manifest_only = [tc for tc in test_cases if tc.disabled_by_manifest and not tc.disabled_by_marker]
    disabled_by_marker_only = [tc for tc in test_cases if tc.disabled_by_marker and not tc.disabled_by_manifest]

    if disabled_by_manifest_only or disabled_by_marker_only:
        info['has_err'] = True
        info['disabled_by_manifest_only'] = [tc.model_dump() for tc in disabled_by_manifest_only]
        info['disabled_by_marker_only'] = [tc.model_dump() for tc in disabled_by_marker_only]

    return info
