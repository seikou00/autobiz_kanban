"""Policy for deciding whether a backend TASK requires production compilation."""
from __future__ import annotations

import ast
import os
import re
from pathlib import Path, PurePosixPath
from typing import Any

from hooks.plan_write_ownership import is_test_asset_path

IGNORED_DIR_PARTS = frozenset({
    ".git",
    ".hg",
    ".svn",
    "__pycache__",
    ".venv",
    "venv",
    "env",
    ".tox",
    ".nox",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "node_modules",
    ".autobizdevops",
    ".cmbdevclaw",
})

COMPILED_BACKEND_MANIFESTS = frozenset({
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
    "settings.gradle",
    "settings.gradle.kts",
    "go.mod",
    "go.work",
    "Cargo.toml",
    "CMakeLists.txt",
    "meson.build",
    "Package.swift",
    "tsconfig.json",
})

COMPILED_BACKEND_MANIFEST_SUFFIXES = (".csproj", ".fsproj", ".vbproj", ".sln")

COMPILED_BACKEND_SOURCE_SUFFIXES = frozenset({
    ".java",
    ".kt",
    ".kts",
    ".groovy",
    ".scala",
    ".go",
    ".rs",
    ".cs",
    ".fs",
    ".vb",
    ".c",
    ".cc",
    ".cpp",
    ".cxx",
    ".cu",
    ".pyx",
    ".swift",
    ".m",
    ".mm",
    ".ts",
    ".tsx",
})

PYTHON_MANIFESTS = frozenset({
    "pyproject.toml",
    "requirements.txt",
    "setup.py",
    "setup.cfg",
    "Pipfile",
    "Pipfile.lock",
    "poetry.lock",
    "uv.lock",
    "manage.py",
    "environment.yml",
    "conda.yml",
})

RUBY_MANIFESTS = frozenset({"Gemfile", "Gemfile.lock", "Rakefile"})
PHP_MANIFESTS = frozenset({"composer.json", "composer.lock"})

INTERPRETED_SOURCE_STACKS = {
    ".py": "python",
    ".pyi": "python",
    ".rb": "ruby",
    ".rake": "ruby",
    ".php": "php",
    ".pl": "perl",
    ".pm": "perl",
    ".lua": "lua",
}

PURE_JS_SUFFIXES = frozenset({".js", ".mjs", ".cjs"})
FRONTEND_BUILD_SUFFIXES = frozenset({".vue", ".jsx"})
PYTHON_BUILD_CONFIGS = frozenset({"pyproject.toml", "setup.py"})
PROJECT_BOUNDARY_MANIFESTS = PYTHON_BUILD_CONFIGS | {"Gemfile", "composer.json", "package.json"}
NATIVE_PYTHON_TOOLS = re.compile(
    r"(?<![\w-])(?:cython|maturin|scikit[-_]build(?:[-_]core)?|skbuild|setuptools[-_]rust|meson[-_]python|mesonpy)(?![\w-])",
    re.IGNORECASE,
)


def _is_ignored_path(path: PurePosixPath) -> bool:
    return any(part in IGNORED_DIR_PARTS for part in path.parts)


def _is_python_requirements_path(path: PurePosixPath) -> bool:
    name = path.name.lower()
    return name.endswith(".txt") and (name.startswith("requirements") or path.parent.name.lower() == "requirements")


def _is_test_asset(path: PurePosixPath, prefixes: list[str]) -> bool:
    relative = path.as_posix()
    return (
        is_test_asset_path(relative)
        or any(is_test_asset_path(relative[len(prefix) + 1:]) for prefix in prefixes
               if prefix and relative.startswith(prefix + "/"))
        or any(part.lower() in {"tests", "test", "__tests__", "__mocks__"} for part in path.parts[:-1])
        or path.name.lower().endswith("_test.py")
    )


def _is_native_python_build(config: Path, name: str) -> bool:
    try:
        source = config.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        return True
    if name == "pyproject.toml":
        # Only build declarations establish a native build. Runtime dependencies can use native wheels.
        source = re.sub(r"(?m)#.*$", "", source)
        build_system = re.search(r"(?ms)^[ \t]*\[build-system\][ \t]*\n(.*?)(?=^[ \t]*\[|\Z)", source)
        return bool(
            (build_system and NATIVE_PYTHON_TOOLS.search(build_system[1]))
            or re.search(r"(?m)^\s*\[\[?tool\.(?:cython|maturin|scikit-build|setuptools-rust|meson-python|setuptools\.ext-modules)\b", source)
        )
    try:
        configuration = ast.parse(source)
    except SyntaxError:
        return True
    for node in ast.walk(configuration):
        if isinstance(node, ast.ImportFrom) and NATIVE_PYTHON_TOOLS.search(node.module or ""):
            return True
        if isinstance(node, ast.Import) and any(NATIVE_PYTHON_TOOLS.search(alias.name) for alias in node.names):
            return True
        if isinstance(node, ast.Call):
            function = node.func
            called = function.id if isinstance(function, ast.Name) else function.attr if isinstance(function, ast.Attribute) else ""
            if called in {"Extension", "RustExtension", "cythonize"}:
                return True
    return False


def _is_compiled_manifest(name: str, relative: str, repo_root: Path | None, manifests: frozenset[str]) -> bool:
    return (
        name in manifests
        or name.endswith(COMPILED_BACKEND_MANIFEST_SUFFIXES)
        or (name in PYTHON_BUILD_CONFIGS and repo_root is not None and _is_native_python_build(repo_root / relative, name))
    )


def _within_prefix(rel_path: str, prefix: str) -> bool:
    if not prefix:
        return True
    return rel_path == prefix or rel_path.startswith(prefix + "/")


def _path_key(path: str, case_insensitive: bool) -> str:
    return path.replace("\\", "/").casefold() if case_insensitive else path


def _ancestor_prefixes(prefix: str) -> list[str]:
    if not prefix:
        return [""]
    parts = PurePosixPath(prefix).parts
    return [""] + ["/".join(parts[:idx]) for idx in range(1, len(parts) + 1)]


def _ancestor_config_paths(repo_root: Path, ancestors: set[str], case_insensitive: bool) -> set[str]:
    found: set[str] = set()
    names = {_path_key(name, case_insensitive) for name in COMPILED_BACKEND_MANIFESTS | PYTHON_BUILD_CONFIGS}
    for ancestor in ancestors:
        base = repo_root / ancestor
        if not base.is_dir():
            continue
        try:
            for entry in base.iterdir():
                name = _path_key(entry.name, case_insensitive)
                if (name in names or name.endswith(COMPILED_BACKEND_MANIFEST_SUFFIXES)) and entry.is_file():
                    found.add(entry.relative_to(repo_root).as_posix())
        except OSError:
            continue
    return found


def _scan_paths(
    repo_items: list[tuple[str, dict[str, str | None], Path | None, list[str]]],
    *,
    case_insensitive: bool,
    include_ancestor_sources: bool = False,
) -> tuple[list[str], set[str], list[str]]:
    """Scan selected prefixes across repositories for compiled and interpreted markers."""
    compiled_markers: list[str] = []
    interpreted_stacks: set[str] = set()
    interpreted_markers: list[str] = []
    pure_js_candidates: list[str] = []
    has_frontend_build = False
    manifests = frozenset(_path_key(name, case_insensitive) for name in COMPILED_BACKEND_MANIFESTS)
    python_manifests = {_path_key(name, case_insensitive) for name in PYTHON_MANIFESTS}
    ruby_manifests = {_path_key(name, case_insensitive) for name in RUBY_MANIFESTS}
    php_manifests = {_path_key(name, case_insensitive) for name in PHP_MANIFESTS}

    for repo_id, snapshot, repo_root, prefixes in repo_items:
        multi = len(repo_items) > 1
        ancestors = {ancestor for prefix in prefixes for ancestor in _ancestor_prefixes(prefix)}
        ancestor_keys = {_path_key(ancestor, case_insensitive) for ancestor in ancestors}
        prefix_keys = [_path_key(prefix, case_insensitive) for prefix in prefixes]
        live_paths = {relative for relative, digest in snapshot.items() if digest is not None}
        config_paths = _ancestor_config_paths(repo_root, ancestors, case_insensitive) if repo_root else set()
        for raw_path in live_paths | config_paths:
            relative = _path_key(raw_path, case_insensitive)
            p = PurePosixPath(relative)
            in_scope = any(_within_prefix(relative, prefix) for prefix in prefix_keys)
            parent = "" if p.parent == PurePosixPath(".") else p.parent.as_posix()
            in_ancestor = parent in ancestor_keys
            if not (in_scope or in_ancestor) or _is_ignored_path(p) or _is_test_asset(p, prefix_keys):
                continue
            label = f"{repo_id}:{raw_path}" if multi else raw_path
            name = p.name
            suffix = p.suffix.lower()
            if (_is_compiled_manifest(name, raw_path, repo_root, manifests)
                    or (suffix in COMPILED_BACKEND_SOURCE_SUFFIXES and (in_scope or include_ancestor_sources))):
                compiled_markers.append(label)
                continue
            if not in_scope or raw_path not in live_paths:
                continue

            if suffix in FRONTEND_BUILD_SUFFIXES:
                has_frontend_build = True
            elif name in python_manifests or _is_python_requirements_path(p):
                interpreted_stacks.add("python")
                interpreted_markers.append(label)
            elif name in ruby_manifests:
                interpreted_stacks.add("ruby")
                interpreted_markers.append(label)
            elif name in php_manifests:
                interpreted_stacks.add("php")
                interpreted_markers.append(label)
            elif suffix in INTERPRETED_SOURCE_STACKS:
                interpreted_stacks.add(INTERPRETED_SOURCE_STACKS[suffix])
                interpreted_markers.append(label)
            elif suffix in PURE_JS_SUFFIXES:
                pure_js_candidates.append(label)

    if pure_js_candidates and not has_frontend_build:
        interpreted_stacks.add("javascript")
        interpreted_markers.extend(pure_js_candidates)

    return sorted(set(compiled_markers)), interpreted_stacks, sorted(set(interpreted_markers))


def _target_projects_by_repo(
    snapshots: dict[str, dict[str, str | None]],
    resolved_scope_paths: list[str] | None,
    changed_files: list[str] | None,
    case_insensitive: bool,
) -> dict[str, list[str]] | None:
    """Require all declared and changed paths to belong to manifest-backed projects."""
    if not resolved_scope_paths:
        return None

    manifests = {_path_key(name, case_insensitive) for name in PROJECT_BOUNDARY_MANIFESTS}
    projects: dict[str, dict[str, str]] = {}
    for repo_id, snapshot in snapshots.items():
        projects[repo_id] = boundaries = {}
        for relative, digest in snapshot.items():
            if digest is None:
                continue
            path = PurePosixPath(_path_key(relative, case_insensitive))
            name = path.name
            if path.parent == PurePosixPath(".") or _is_ignored_path(path) or _is_test_asset(path, []):
                continue
            if name in manifests or (name.startswith("requirements") and name.endswith(".txt")):
                boundaries[path.parent.as_posix()] = PurePosixPath(relative).parent.as_posix()

    by_repo: dict[str, set[str]] = {}
    for raw in [*resolved_scope_paths, *(changed_files or [])]:
        repo_id, separator, relative = raw.partition(":")
        if len(snapshots) == 1 and (not separator or repo_id not in snapshots):
            repo_id, relative = next(iter(snapshots)), raw
        if not relative or repo_id not in projects:
            return None
        parts = PurePosixPath(_path_key(relative, case_insensitive)).parts
        if not parts or ".." in parts:
            return None
        boundaries = projects[repo_id]
        # Scan the outer project if a nested directory also has a manifest.
        boundary = next((boundaries[prefix] for prefix in _ancestor_prefixes("/".join(parts)) if prefix in boundaries), None)
        if boundary is None:
            return None
        by_repo.setdefault(repo_id, set()).add(boundary)

    return {repo_id: sorted(prefixes) for repo_id, prefixes in by_repo.items()}


def _result_for_scan(
    compiled_markers: list[str],
    interpreted_stacks: set[str],
    interpreted_markers: list[str],
) -> dict[str, Any]:
    if compiled_markers:
        return {
            "required": True,
            "reason": "compiled_backend_detected",
            "stack": "compiled",
            "detectedStacks": ["compiled"],
            "compiledMarkers": compiled_markers[:5],
            "interpretedMarkers": [],
        }
    if interpreted_markers:
        ordered_stacks = sorted(interpreted_stacks)
        if "python" in ordered_stacks:
            ordered_stacks = ["python", *[s for s in ordered_stacks if s != "python"]]
        return {
            "required": False,
            "reason": "non_compiled_backend",
            "stack": ordered_stacks[0],
            "detectedStacks": ordered_stacks,
            "compiledMarkers": [],
            "interpretedMarkers": interpreted_markers[:5],
        }
    return {
        "required": True,
        "reason": "default_backend_compile_required",
        "stack": "unknown",
        "detectedStacks": [],
        "compiledMarkers": [],
        "interpretedMarkers": [],
    }


def assess_backend_compile_requirement(
    *,
    task: dict[str, Any] | None,
    execution_mode: str | None,
    scope_workspaces: list[dict[str, Any]] | None,
    snapshots: dict[str, dict[str, str | None]],
    repositories: dict[str, Path] | None = None,
    resolved_scope_paths: list[str] | None = None,
    changed_files: list[str] | None = None,
    case_insensitive: bool = os.name == "nt",
) -> dict[str, Any]:
    """Classify whether a TASK requires production compilation (fail-closed)."""
    if task is not None and task.get("uiRequired") is True:
        return {
            "required": False,
            "reason": "frontend_lane",
            "stack": "frontend",
            "detectedStacks": [],
            "compiledMarkers": [],
            "interpretedMarkers": [],
        }
    if execution_mode != "code":
        return {
            "required": False,
            "reason": f"execution_mode_{execution_mode or 'unknown'}",
            "stack": "non_code",
            "detectedStacks": [],
            "compiledMarkers": [],
            "interpretedMarkers": [],
        }

    prefix_by_repo: dict[str, str] = {}
    if isinstance(scope_workspaces, list):
        for ctx in scope_workspaces:
            if isinstance(ctx, dict) and isinstance(ctx.get("repository"), str):
                prefix_by_repo[ctx["repository"]] = str(ctx.get("workspacePrefix") or "").strip("/")

    repo_map = repositories or {}
    repo_items = [
        (repo_id, snap, repo_map.get(repo_id), [prefix_by_repo.get(repo_id, "")])
        for repo_id, snap in snapshots.items()
    ]
    compiled_markers, interpreted_stacks, interpreted_markers = _scan_paths(repo_items, case_insensitive=case_insensitive)

    # A root-scoped task can exclude unrelated components only when its declared
    # scope and edits are all contained in independently identified projects.
    if compiled_markers and all(prefix == "" for _, _, _, prefixes in repo_items for prefix in prefixes):
        projects = _target_projects_by_repo(snapshots, resolved_scope_paths, changed_files, case_insensitive)
        if projects:
            narrowed_items = [
                (repo_id, snapshots[repo_id], repo_map.get(repo_id), prefixes)
                for repo_id, prefixes in projects.items()
            ]
            sub_compiled, sub_stacks, sub_interpreted = _scan_paths(
                narrowed_items, case_insensitive=case_insensitive, include_ancestor_sources=True,
            )
            if not sub_compiled and sub_interpreted:
                return _result_for_scan(sub_compiled, sub_stacks, sub_interpreted)

    return _result_for_scan(compiled_markers, interpreted_stacks, interpreted_markers)
