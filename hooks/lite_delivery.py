#!/usr/bin/env python3
"""Repository binding, verification and handoff for lite-v1 Features."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import unicodedata
from collections.abc import Iterator
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from board_core.state_store import load_state_json_records_result  # noqa: E402
from board_core.workflow_compiler import LITE_WORKFLOW_TEMPLATE  # noqa: E402
from hooks.evidence_kernel import FileLock, _atomic_write_bytes, _redact_output  # noqa: E402
from hooks.git_runtime import git_command  # noqa: E402
from hooks.json_writer_common import WriterError, resolve_feature, resolve_workspace  # noqa: E402


SPEC = "LITE_SPEC.md"
SUMMARY = "DELIVERY_SUMMARY.md"
RUNTIME = Path(".runtime/lite.json")
SPEC_HEADINGS = ("目标", "验收标准", "仓库与计划")
VERIFY_TIMEOUT = 600


class LiteError(ValueError):
    """A binding, approval or verification is missing or stale."""


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True).encode()).hexdigest()


def _file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _validate_path_parts(path: Path, *, allow_parents: bool = False) -> None:
    parts = path.parts[1:] if path.anchor else path.parts
    if (not allow_parents and ".." in parts) or "\0" in str(path):
        raise LiteError(f"路径不允许包含 .. 或空字符: {path}")
    if os.name == "nt" and any(":" in part or part.endswith((".", " ")) or Path(part).is_reserved()
                               for part in parts if part != ".."):
        raise LiteError(f"Windows 路径包含不明确的名称: {path}")


def _relative_path(value: str) -> Path:
    path = Path(value)
    if not value or path.anchor:
        raise LiteError(f"路径必须是 Git 根下的相对路径: {value}")
    _validate_path_parts(path)
    return path


def _redirect(info: os.stat_result) -> bool:
    # The name-surrogate bit covers Windows junctions and symbolic links even
    # on Python versions without Path.is_junction().
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_reparse_tag", 0) & 0x20000000)


def _same_path(path: Path, other: Path) -> bool:
    try:
        return path.samefile(other)
    except (FileNotFoundError, NotADirectoryError):
        return False


def _trusted_relative(path: Path, root: Path) -> Path | None:
    """Match an existing lexical ancestor to root, then walk without redirects."""
    if not path.is_absolute():
        raise LiteError(f"路径必须是明确的绝对路径: {path}")
    _validate_path_parts(path)
    anchor = next((parent for parent in (path, *path.parents) if _same_path(parent, root)), None)
    if anchor is None:
        return None
    relative = path.relative_to(anchor)
    parts = relative.parts
    for count in range(len(parts) + 1):
        entry = anchor.joinpath(*parts[:count])
        try:
            info = entry.lstat()
        except FileNotFoundError:
            if count == 0:
                raise LiteError(f"已绑定目录不存在: {anchor}") from None
            break  # The remaining suffix is new and cannot contain an existing redirect.
        if _redirect(info) or (count < len(parts) and not stat.S_ISDIR(info.st_mode)):
            raise LiteError(f"路径不允许经过符号链接、重解析点或非目录: {entry}")
    return relative


def _safe_path(base: Path, relative: str | Path) -> Path:
    path = base / relative
    if _trusted_relative(path, base) is None:
        raise LiteError(f"路径越出已绑定范围: {path}")
    return path


def feature_base(workspace: Path, feature: str) -> Path:
    return _safe_path(workspace.resolve(), Path(".autobizdevops/features") / resolve_feature(feature))


def runtime_lock(workspace: Path, feature: str) -> FileLock:
    return FileLock(_safe_path(workspace, Path(".autobizdevops/.lite-locks") / f"{resolve_feature(feature)}.lock"), timeout=5)


def lite_record(workspace: Path, feature: str) -> dict | None:
    state = load_state_json_records_result(workspace)
    record = state.records.get(feature)
    if record and record.get("workflowTemplate") == LITE_WORKFLOW_TEMPLATE:
        return record
    raw = state.raw_records.get(feature)
    if isinstance(raw, dict) and raw.get("workflowTemplate") == LITE_WORKFLOW_TEMPLATE:
        raise LiteError("lite-v1 状态无效，请先恢复 state.json")
    return None


def _git_env() -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}


def _git(root: Path, *args: str) -> bytes:
    return subprocess.run(git_command("--no-optional-locks", "-C", str(root), *args),
                          capture_output=True, check=True, timeout=30, env=_git_env()).stdout


def _git_root(path: Path) -> Path:
    try:
        output = _git(path, "rev-parse", "--show-toplevel")
    except subprocess.SubprocessError as exc:
        raise LiteError(f"无法验证 Git 根目录: {path}") from exc
    line = output.removesuffix(b"\n")
    return Path(os.fsdecode(line.removesuffix(b"\r") if os.name == "nt" else line)).resolve(strict=True)


def _gitlinks(root: Path) -> tuple[Path, ...]:
    return tuple(Path(os.fsdecode(entry.split(b"\t", 1)[1]))
                 for entry in _git(root, "ls-files", "--stage", "-z").split(b"\0")
                 if entry.startswith(b"160000 "))


def _under_component(root: Path, relative: Path, component: Path) -> bool:
    length = len(component.parts)
    return not length or (len(relative.parts) >= length
                          and _same_path(root.joinpath(*relative.parts[:length]), root / component))


def _check_git_boundary(root: Path, relative: Path, gitlinks: tuple[Path, ...]) -> None:
    for link in gitlinks:
        prefix = relative.parts[:len(link.parts)]
        if ((len(prefix) == len(link.parts) and all(_same_name(a, b) for a, b in zip(prefix, link.parts)))
                or _under_component(root, relative, link)):
            raise LiteError(f"路径进入 Git 子模块: {root / relative}")
    for count in range(1, len(relative.parts) + 1):
        directory = root.joinpath(*relative.parts[:count])
        try:
            info = directory.lstat()
        except FileNotFoundError:
            break
        if _redirect(info) or not stat.S_ISDIR(info.st_mode):
            break
        try:
            (directory / ".git").lstat()
        except FileNotFoundError:
            continue
        raise LiteError(f"路径进入嵌套 Git 仓库: {directory}")


def _directory_spelling(root: Path, relative: Path) -> Path:
    """Use existing directory entry names for receipt and binding keys."""
    if os.name != "nt" and sys.platform != "darwin":
        return relative
    directory = root
    for name in relative.parts:
        requested = directory / name
        info = requested.lstat()
        folded = unicodedata.normalize("NFC", name).casefold()
        for entry in directory.iterdir():
            if entry.name == name:
                requested = entry
                break
            if _same_name(entry.name, name) or unicodedata.normalize("NFC", entry.name).casefold() == folded:
                actual = entry.lstat()
                if not _redirect(actual) and os.path.samestat(info, actual):
                    requested = entry
                    break
        directory = requested
    return directory.relative_to(root)


def _resolve_binding(raw: str) -> tuple[Path, Path]:
    path = Path(raw).expanduser()
    _validate_path_parts(path)
    if not path.is_absolute() or not path.is_dir():
        raise LiteError(f"仓库路径必须是存在的绝对目录: {raw}")
    root = _git_root(path.resolve(strict=True))
    relative = _trusted_relative(path, root)
    if relative is None:
        raise LiteError(f"仓库路径越出实际 Git 根: {path}")
    if relative.parts:
        try:
            _check_git_boundary(root, relative, _gitlinks(root))
        except subprocess.SubprocessError as exc:
            raise LiteError(f"无法核对 Git 仓库边界: {path}") from exc
    return root, _directory_spelling(root, relative)


def initial_binding(selected_units: str, session_path: str) -> dict:
    units = json.loads(selected_units) if selected_units.strip() else []
    if not isinstance(units, list):
        raise LiteError("--selected-deployUnit 必须是 JSON 数组")
    inputs: list[tuple[str, str]] = []
    for entry in units:
        if not isinstance(entry, dict):
            raise LiteError("发布单元必须是对象")
        unit_id, path = entry.get("deployUnitId"), entry.get("localRepoPath")
        if not isinstance(unit_id, str) or not unit_id.strip() or not isinstance(path, str) or not path.strip():
            raise LiteError("发布单元需要 deployUnitId 和 localRepoPath")
        inputs.append((unit_id.strip(), path))
    if not inputs and session_path.strip():
        inputs.append(("", session_path))

    by_root: dict[Path, dict] = {}
    for unit_id, raw in inputs:
        root, component = _resolve_binding(raw)
        root = next((existing for existing in by_root if _same_path(root, existing)), root)
        if any(other != root and (_trusted_relative(root, other) is not None
                                  or _trusted_relative(other, root) is not None) for other in by_root):
            raise LiteError("同一 Lite Feature 的候选 Git 根不可相互嵌套")
        repo = by_root.setdefault(root, {"repoId": f"R{len(by_root) + 1:02}", "repoRoot": str(root),
                                         "deployUnitIds": [], "components": {}})
        units_at_path = repo["components"].setdefault(component.as_posix(), [])
        if unit_id and unit_id not in units_at_path:
            units_at_path.append(unit_id)
        if unit_id and unit_id not in repo["deployUnitIds"]:
            repo["deployUnitIds"].append(unit_id)
    version = 2 if any(set(repo["components"]) != {"."} for repo in by_root.values()) else 1
    if version == 1:
        for repo in by_root.values():
            repo.pop("components")
    return {"version": version, "bindingMode": "bound" if by_root else "deferred",
            "candidateRepos": list(by_root.values())}


def write_runtime(base: Path, runtime: dict) -> None:
    _atomic_write_bytes(_runtime_path(base), (json.dumps(runtime, ensure_ascii=True, indent=2) + "\n").encode())


def _runtime_path(base: Path) -> Path:
    return _safe_path(base, RUNTIME)


def read_runtime(base: Path) -> dict:
    runtime = json.loads(_runtime_path(base).read_text(encoding="utf-8"))
    if (not isinstance(runtime, dict) or type(runtime.get("version")) is not int
            or runtime["version"] not in (1, 2) or not isinstance(runtime.get("candidateRepos"), list)):
        raise LiteError("Lite 仓库绑定记录无效")
    candidates = runtime["candidateRepos"]
    if (runtime.get("bindingMode") != ("bound" if candidates else "deferred")
            or (runtime["version"] == 2 and not candidates)):
        raise LiteError("Lite 仓库绑定模式无效")
    ids: set[str] = set()
    roots: set[Path] = set()
    for repo in candidates:
        if not isinstance(repo, dict):
            raise LiteError("Lite 候选仓库记录无效")
        repo_id, raw_root = repo.get("repoId"), repo.get("repoRoot")
        if (not isinstance(repo_id, str) or not re.fullmatch(r"R[0-9]{2,}", repo_id)
                or repo_id in ids or not isinstance(raw_root, str) or not Path(raw_root).is_absolute()
                or Path(raw_root) in roots or not _unit_ids(repo.get("deployUnitIds"))):
            raise LiteError("Lite 候选仓库身份无效或重复")
        _validate_path_parts(Path(raw_root))
        ids.add(repo_id)
        roots.add(Path(raw_root))
        if runtime["version"] == 1:
            if "components" in repo:
                raise LiteError("旧版 Lite 仓库记录没有组件范围")
            continue
        components = repo.get("components")
        if (not isinstance(components, dict) or not components
                or any(_relative_path(path).as_posix() != path or not _unit_ids(units)
                       for path, units in components.items())
                or {unit for units in components.values() for unit in units} != set(repo["deployUnitIds"])):
            raise LiteError("Lite 候选组件记录无效")
    if "scope" in runtime:
        _selected(runtime)
    baselines, receipts = runtime.get("baselines", {}), runtime.get("receipts", {})
    if not isinstance(baselines, dict) or not isinstance(receipts, dict):
        raise LiteError("Lite 基线或验证记录无效")
    for repo_id, item in baselines.items():
        if (repo_id not in ids or not isinstance(item, dict) or not isinstance(item.get("dirty"), dict)
                or any(not isinstance(item.get(key), str) for key in ("head", "headRef", "index"))
                or any(value is not None and not isinstance(value, str) for value in item["dirty"].values())):
            raise LiteError(f"Lite 仓库基线记录无效: {repo_id}")
    for key, item in receipts.items():
        _validate_receipt(runtime, ids, key, item)
    return runtime


def _unit_ids(value: object) -> bool:
    return (isinstance(value, list) and all(isinstance(unit, str) and unit.strip() for unit in value)
            and len(value) == len(set(value)))


def _validate_receipt(runtime: dict, ids: set[str], key: str, item: object) -> None:
    if not isinstance(item, dict):
        raise LiteError("Lite 验证记录无效")
    repo_id, subdir, argv = item.get("repoId"), item.get("subdir"), item.get("argv")
    if (not isinstance(repo_id, str) or repo_id not in ids or not isinstance(subdir, str)
            or not isinstance(argv, list) or not all(isinstance(arg, str) for arg in argv)
            or type(item.get("exitCode")) is not int or not isinstance(item.get("changeSha256"), str)):
        raise LiteError("Lite 验证记录无效")
    if runtime["version"] == 2:
        scope_path = item.get("scopePath")
        relative = _relative_path(subdir)
        if (not isinstance(scope_path, str) or scope_path not in runtime.get("scope", {}).get(repo_id, {})
                or not relative.is_relative_to(scope_path) or subdir != relative.as_posix()
                or key != _digest([repo_id, subdir, argv])):
            raise LiteError("Lite 验证记录的组件范围无效")


def _component_modes(repo: dict) -> dict[str, str]:
    return repo["scope"] if "scope" in repo else {".": repo["mode"]}


def _collapse_scope(modes: dict[str, str]) -> dict[str, str]:
    scope: dict[str, str] = {}
    for path in sorted(modes, key=lambda name: (len(Path(name).parts), name)):
        parent = next((other for other in scope if Path(path).is_relative_to(other)), None)
        if parent is None:
            scope[path] = modes[path]
        elif scope[parent] != modes[path]:
            raise LiteError(f"重叠的组件范围权限冲突: {parent}, {path}")
    return scope


def _selected(runtime: dict) -> dict[str, dict]:
    candidates = {repo["repoId"]: repo for repo in runtime["candidateRepos"]}
    scope = runtime.get("scope", {})
    if not isinstance(scope, dict) or not scope or not scope.keys() <= candidates.keys():
        raise LiteError("请先使用 lite_delivery.py plan 指定本次参与的仓库")
    if runtime["version"] == 1:
        if any(mode not in ("edit", "verify") for mode in scope.values()) or "edit" not in scope.values():
            raise LiteError("Lite 仓库权限无效")
        return {repo_id: {**candidates[repo_id], "mode": mode} for repo_id, mode in scope.items()}
    for repo_id, modes in scope.items():
        if (not isinstance(modes, dict) or not modes or not modes.keys() <= candidates[repo_id]["components"].keys()
                or any(mode not in ("edit", "verify") for mode in modes.values()) or _collapse_scope(modes) != modes):
            raise LiteError(f"Lite 组件权限无效: {repo_id}")
    if not any("edit" in modes.values() for modes in scope.values()):
        raise LiteError("至少指定一个实现组件")
    return {repo_id: {**candidates[repo_id], "scope": modes} for repo_id, modes in scope.items()}


def _plan_scope(runtime: dict, edit: list[str], verify: list[str]) -> dict:
    if runtime["version"] == 1:
        if not edit or set(edit) & set(verify):
            raise LiteError("至少指定一个实现仓库，且不能同时声明为只验证仓库")
        return {**dict.fromkeys(sorted(edit), "edit"), **dict.fromkeys(sorted(verify), "verify")}

    candidates = {repo["repoId"]: repo for repo in runtime["candidateRepos"]}
    scope: dict[str, dict[str, str]] = {}
    for selectors, mode in ((edit, "edit"), (verify, "verify")):
        for selector in selectors:
            repo_id, separator, value = selector.partition(":")
            repo = candidates.get(repo_id)
            if repo is None:
                raise LiteError(f"仓库不在候选范围内: {repo_id}")
            components = repo["components"]
            if separator:
                root = _bound_root(repo)
                target = _safe_path(root, _relative_path(value))
                match = next((path for path in components if _same_path(target, root / path)), None)
                if match is None:
                    raise LiteError(f"组件不在候选范围内: {selector}")
                components = (match,)
            modes = scope.setdefault(repo_id, {})
            for component in components:
                if modes.setdefault(component, mode) != mode:
                    raise LiteError(f"组件不能同时实现和仅验证: {repo_id}:{component}")
    return {repo_id: _collapse_scope(modes) for repo_id, modes in sorted(scope.items())}


def plan_digest(base: Path, runtime: dict | None = None) -> str:
    runtime = read_runtime(base) if runtime is None else runtime
    spec = _safe_path(base, SPEC)
    text = spec.read_text(encoding="utf-8")
    for heading in SPEC_HEADINGS:
        if not re.search(rf"^## {heading}\s*\n\s*[^\s#]", text, re.MULTILINE):
            raise LiteError(f"{SPEC} 缺少非空的「{heading}」章节")
    scope = _selected(runtime)
    for repo_id, repo in scope.items():
        if not re.search(rf"\b{re.escape(repo_id)}\b", text):
            raise LiteError(f"{SPEC} 未说明仓库 {repo_id} 的职责")
        root = _bound_root(repo)
        _bound_components(repo, root)
    if runtime["version"] == 1:
        return _digest([_file_digest(spec), scope])
    approved = {repo_id: {"repoRoot": repo["repoRoot"], "components": {
        path: {"mode": mode, "deployUnitIds": sorted(repo["components"][path])}
        for path, mode in repo["scope"].items()}} for repo_id, repo in scope.items()}
    return _digest([2, _file_digest(spec), approved])


def _require_approval(base: Path, runtime: dict, record: dict) -> None:
    if plan_digest(base, runtime) != record.get("litePlanSha256"):
        raise LiteError("规格或仓库范围与批准版本不一致，请回退到 lite.plan 后重新确认")


def _bound_root(repository: dict) -> Path:
    recorded = Path(repository["repoRoot"])
    if not recorded.is_dir() or _git_root(recorded) != recorded or _redirect(recorded.lstat()):
        raise LiteError(f"仓库目录已变化: {recorded}")
    return recorded


def _bound_components(repository: dict, root: Path) -> dict[str, str]:
    modes = _component_modes(repository)
    gitlinks = _gitlinks(root) if any(path != "." for path in modes) else ()
    for component in modes:
        relative = Path(component)
        if not _safe_path(root, relative).is_dir():
            raise LiteError(f"组件目录已变化: {root / relative}")
        _check_git_boundary(root, relative, gitlinks)
    return modes


def _dirty_files(root: Path, base: Path, *, version: int = 1) -> dict[str, str | None]:
    options = ("--ignore-submodules=none",) if version == 2 else ()
    raw = _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames", *options)
    artifacts = _trusted_relative(base.parent.parent, root)
    dirty = {}
    for item in raw.split(b"\0"):
        if not item:
            continue
        name = os.fsdecode(item[3:])
        relative = _relative_path(name)
        path = root / relative
        if artifacts is not None and _under_component(root, relative, artifacts):
            continue
        if item[1:2] == b"D":
            dirty[name] = None
            continue
        if version == 1:
            if path.is_symlink():
                dirty[name] = _digest(["symlink", os.readlink(path)])
            elif path.is_file() and path.resolve().is_relative_to(root):
                dirty[name] = _file_digest(path)
            else:
                dirty[name] = None
            continue
        _safe_path(root, relative.parent)
        try:
            info = path.lstat()
        except FileNotFoundError:
            dirty[name] = None
            continue
        mode = info.st_mode
        if _redirect(info):
            content = os.readlink(path)
        elif stat.S_ISREG(mode):
            content = _file_digest(path)
        else:
            content = None
        dirty[name] = _digest([item[:2].decode("ascii"), mode, content])
    return dirty


def _snapshot(root: Path, base: Path, *, version: int = 1) -> dict:
    return {
        "head": _git(root, "rev-parse", "HEAD").decode().strip(),
        "headRef": _git(root, "rev-parse", "--symbolic-full-name", "HEAD").decode().strip(),
        "index": hashlib.sha256(_git(root, "ls-files", "--stage", "-z")).hexdigest(),
        "dirty": _dirty_files(root, base, version=version),
    }


def _changes(base: Path, runtime: dict, repo_id: str, repo: dict) -> dict:
    initial = runtime.get("baselines", {}).get(repo_id)
    if initial is None:
        raise LiteError("请先使用 lite_delivery.py begin 记录各仓库初始状态")
    root = _bound_root(repo)
    modes = _bound_components(repo, root)
    now = _snapshot(root, base, version=runtime["version"])
    if any(initial[key] != now[key] for key in ("head", "headRef", "index")):
        raise LiteError(f"{repo_id} 的分支、HEAD 或暂存区已变化")
    overlap = [path for path, digest in initial["dirty"].items()
               if path not in now["dirty"] or now["dirty"][path] != digest]
    if overlap:
        raise LiteError(f"{repo_id} 已有用户改动的文件发生变化: {', '.join(overlap)}")
    changes = {path: digest for path, digest in now["dirty"].items() if path not in initial["dirty"]}
    if set(modes.values()) == {"verify"} and changes:
        raise LiteError(f"只验证仓库 {repo_id} 发生改动: {', '.join(changes)}")
    if changes:
        gitlinks = _gitlinks(root)
        for path in changes:
            relative = _relative_path(path)
            _safe_path(root, relative.parent)
            _check_git_boundary(root, relative, gitlinks)
            if not any(mode == "edit" and _under_component(root, relative, Path(component))
                       for component, mode in modes.items()):
                raise LiteError(f"{repo_id} 的改动超出已批准的实现组件: {path}")
    return changes


def _same_name(left: str, right: str) -> bool:
    if os.name == "nt":
        import ctypes

        return ctypes.windll.kernel32.CompareStringOrdinal(left, -1, right, -1, True) == 2
    if sys.platform == "darwin":
        return unicodedata.normalize("NFC", left) == unicodedata.normalize("NFC", right)
    return left == right


def _existing_prefix(root: Path, relative: Path) -> tuple[os.stat_result, tuple[str, ...]]:
    info = root.lstat()
    parts = relative.parts
    for count in range(len(parts)):
        try:
            entry = root.joinpath(*parts[:count + 1]).lstat()
        except (FileNotFoundError, NotADirectoryError):
            return info, parts[count:]
        if _redirect(entry):
            return info, parts[count:]
        info = entry
    return info, ()


def _preexisting_dirty(root: Path, relative: Path, dirty: dict) -> bool:
    if relative.as_posix() in dirty:
        return True
    identity, suffix = _existing_prefix(root, relative)
    for path in dirty:
        other, other_suffix = _existing_prefix(root, _relative_path(path))
        if (os.path.samestat(identity, other) and len(suffix) == len(other_suffix)
                and all(_same_name(a, b) for a, b in zip(suffix, other_suffix))):
            return True
    return False


def validate_write_targets(base: Path, record: dict, targets: list[Path]) -> None:
    if not targets:
        raise LiteError("Lite 文件写入需要明确的目标路径")
    project_context = base.parent.parent / "CONTEXT.md"
    planning = record["checkpoint"] == "lite_plan_in_progress"
    outside = []
    for raw in targets:
        relative = _trusted_relative(raw, base)
        if relative is not None:
            if not relative.parts or (base / relative).is_dir():
                raise LiteError(f"Lite 文件写入需要文件路径: {raw}")
            if not planning and (relative == Path(SPEC) or _same_path(base / relative, base / SPEC)):
                raise LiteError("已批准规格须回退到 lite.plan 后再编辑")
            if relative == RUNTIME or _same_path(base / relative, base / RUNTIME):
                raise LiteError(f"Lite 运行时记录由脚本写入: {raw}")
            continue
        if planning and _trusted_relative(raw, project_context.parent) == Path(project_context.name):
            continue
        outside.append(raw)
    if not outside:
        return
    if planning:
        raise LiteError(f"Lite 规划只能写入当前 Feature 与 CONTEXT.md: {outside[0]}")
    runtime = read_runtime(base)
    _require_approval(base, runtime, record)
    repositories = [(_bound_root(repo), repo_id, _component_modes(repo))
                    for repo_id, repo in _selected(runtime).items() if "edit" in _component_modes(repo).values()]
    for target in outside:
        for root, repo_id, modes in repositories:
            relative = _trusted_relative(target, root)
            if relative is None or not any(mode == "edit" and _under_component(root, relative, Path(component))
                                           for component, mode in modes.items()):
                continue
            if (not relative.parts or (root / relative).is_dir()
                    or any(part.casefold() in {".git", ".autobizdevops"} for part in relative.parts)):
                raise LiteError(f"Lite 不允许直接编辑仓库或 Feature 的运行时目录: {target}")
            _check_git_boundary(root, relative, _gitlinks(root))
            original = runtime.get("baselines", {}).get(repo_id)
            if original is None:
                raise LiteError("请先运行 lite_delivery.py begin")
            if _preexisting_dirty(root, relative, original["dirty"]):
                raise LiteError(f"保留已有用户改动: {target}")
            break
        else:
            raise LiteError(f"写入目标不属于已批准的 Lite 实现组件: {target}")


def _verification_tool(executable: str) -> str:
    return Path(executable).name.lower().removesuffix(".cmd").removesuffix(".bat").removesuffix(".exe")


def verification_argv(argv: list[str]) -> bool:
    if not argv:
        return False
    tool = _verification_tool(argv[0])
    args = argv[1:]
    checks = {"test", "build", "compile", "lint", "typecheck", "check", "verify"}
    if tool in {"npm", "pnpm", "yarn", "bun"}:
        words = args[1:] if args and args[0] in {"run", "run-script"} else args
        return bool(words and words[0].split(":", 1)[0] in checks)
    if tool in {"go", "cargo"}:
        return bool(args and args[0] in checks | {"vet", "clippy"})
    if tool in {"mvn", "mvnw", "gradle", "gradlew"}:
        return any(arg.rsplit(":", 1)[-1] in checks | {"package", "classes", "testClasses"} for arg in args)
    if tool == "py" or re.fullmatch(r"python(?:3(?:\.\d+)?)?", tool):
        return len(args) >= 2 and args[0] == "-m" and args[1] in {"unittest", "pytest", "compileall", "ruff", "mypy"}
    return tool in {"pytest", "ruff", "mypy", "tsc", "eslint", "vitest", "jest"}


def _verification_path_args(argv: list[str]) -> Iterator[tuple[str, str]]:
    flags = {"--prefix", "--cwd", "--file", "-f", "--build-file", "--project-dir", "--manifest-path", "-C"}
    tool = _verification_tool(argv[0])
    args = iter(argv[1:])
    for arg in args:
        option, separator, value = arg.partition("=")
        if option in flags:
            if not separator:
                value = next(args, "")
                if value.startswith("-"):
                    value = ""
            yield option, value
        elif arg.startswith("-C") and len(arg) > 2:
            yield "-C", arg[2:]
        elif tool in {"mvn", "mvnw"} and arg.startswith("-f") and arg not in {"-ff", "-fae", "-fn"}:
            yield "-f", arg[2:]


def _verification_flag_target(root: Path, cwd: Path, component: Path, value: str) -> Path | None:
    path = Path(value)
    if not value or (path.anchor and not path.is_absolute()):
        return None
    if not path.is_absolute():
        _validate_path_parts(path, allow_parents=True)
        parts = list(cwd.relative_to(root).parts)
        for part in path.parts:
            if part == "..":
                if len(parts) <= len(component.parts):
                    return None
                _safe_path(root, Path(*parts))
                parts.pop()
            else:
                parts.append(part)
        path = root.joinpath(*parts)
    relative = _trusted_relative(path, root)
    return relative if relative is not None and _under_component(root, relative, component) else None


def verification_target(runtime: dict, repo_id: str, subdir: str | None, argv: list[str]) -> tuple[Path, str, Path]:
    if not verification_argv(argv):
        raise LiteError("请提供仓库的编译、测试、lint 或 typecheck 命令")
    repo = _selected(runtime).get(repo_id)
    if repo is None:
        raise LiteError(f"验证仓库不在批准范围内: {repo_id}")
    root = _bound_root(repo)
    modes = _bound_components(repo, root)
    if subdir is None:
        if len(modes) != 1:
            raise LiteError(f"{repo_id} 有多个批准组件，请使用 --subdir 明确验证目录")
        subdir = next(iter(modes))
    relative = _relative_path(subdir)
    cwd = _safe_path(root, relative)
    if not cwd.is_dir():
        raise LiteError("验证目录必须是该仓库内现存的相对目录")
    scope_path = next((path for path in modes if _under_component(root, relative, Path(path))), None)
    if scope_path is None:
        raise LiteError(f"验证目录不在批准组件内: {repo_id}:{subdir}")
    gitlinks = _gitlinks(root)
    _check_git_boundary(root, relative, gitlinks)
    cwd = root / _directory_spelling(root, relative)
    for option, value in _verification_path_args(argv):
        target = _verification_flag_target(root, cwd, Path(scope_path), value)
        if target is None:
            raise LiteError(f"验证参数 {option} 指向批准组件外部或缺少路径")
        _check_git_boundary(root, target, gitlinks)
    return root, scope_path, cwd


def _run_verification(cwd: Path, argv: list[str]) -> tuple[int, str, list[str]]:
    message = ""
    failures = []
    try:
        with tempfile.TemporaryFile() as output:
            try:
                completed = subprocess.run(argv, cwd=cwd, env=_git_env(), stdin=subprocess.DEVNULL,
                                           stdout=output, stderr=subprocess.STDOUT, timeout=VERIFY_TIMEOUT, check=False)
                exit_code = completed.returncode
            except subprocess.TimeoutExpired:
                exit_code = 124
                failures.append("验证命令超时")
            output.seek(max(0, output.tell() - 16000))
            message = output.read(16000).decode("utf-8", errors="replace")
    except OSError as exc:
        exit_code = 126
        failures.append(f"无法运行验证命令: {exc}")
    return exit_code, message, failures


def run_verification(cwd: Path, argv: list[str]) -> tuple[int, str]:
    """Execute a previously scope-validated Lite verification command."""
    exit_code, message, failures = _run_verification(cwd, argv)
    output, _ = _redact_output("\n".join([message, *failures]).strip())
    return exit_code, output


def _verify(base: Path, runtime: dict, repo_id: str, subdir: str | None, argv: list[str]) -> dict:
    root, scope_path, cwd = verification_target(runtime, repo_id, subdir, argv)
    selected = _selected(runtime)
    before = {key: _changes(base, runtime, key, repo) for key, repo in selected.items()}
    canonical = cwd.relative_to(root).as_posix()
    key = _digest([repo_id, canonical, argv])
    receipt = {"repoId": repo_id, "subdir": canonical, "argv": argv, "exitCode": 1,
               "changeSha256": _digest(before[repo_id])}
    receipts = runtime.setdefault("receipts", {})
    if runtime["version"] == 2:
        receipt.update(scopePath=scope_path, failureReason="验证正在运行或已中断")
    else:
        for old_key, item in list(receipts.items()):
            if item["repoId"] == repo_id and item["argv"] == argv:
                previous = root / _relative_path(item["subdir"])
                if previous == cwd or _same_path(previous, cwd):
                    del receipts[old_key]
    receipts[key] = receipt
    runtime.pop("summarySha256", None)
    write_runtime(base, runtime)

    exit_code, message, failures = _run_verification(cwd, argv)

    affected = set()
    for other_id, repo in selected.items():
        try:
            after = _changes(base, runtime, other_id, repo)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            affected.add(other_id)
            failures.append(f"{other_id} 验证后状态无法确认: {exc}")
        else:
            if before[other_id] != after:
                affected.add(other_id)
                failures.append(f"{other_id} 验证期间工作树发生变化，请针对最终版本重新验证")
    for old_key, item in list(receipts.items()):
        if item["repoId"] in affected:
            del receipts[old_key]
    receipt["exitCode"] = exit_code or int(bool(affected))
    receipt.pop("failureReason", None)
    if failures and runtime["version"] == 2:
        receipt["failureReason"], _ = _redact_output("\n".join(failures))
    receipts[key] = receipt
    write_runtime(base, runtime)
    message, _ = _redact_output("\n".join([message, *failures]).strip())
    return {**receipt, "output": message}


def _delivery_report(base: Path, runtime: dict) -> list[tuple[str, dict, dict, list[dict]]]:
    report = []
    for repo_id, repo in _selected(runtime).items():
        changes = _changes(base, runtime, repo_id, repo)
        digest = _digest(changes)
        receipts = [item for item in runtime.get("receipts", {}).values()
                    if item["repoId"] == repo_id and item["changeSha256"] == digest]
        if runtime["version"] == 2:
            missing = repo["scope"].keys() - {item["scopePath"] for item in receipts if item["exitCode"] == 0}
            if missing:
                raise LiteError(f"仓库 {repo_id} 的组件缺少针对当前改动的通过验证: {', '.join(sorted(missing))}")
        if not receipts or any(item["exitCode"] != 0 for item in receipts):
            raise LiteError(f"仓库 {repo_id} 缺少针对当前改动的全通过验证")
        report.append((repo_id, repo, changes, receipts))
    return report


def validate_delivery(base: Path, record: dict) -> None:
    runtime = read_runtime(base)
    _require_approval(base, runtime, record)
    if runtime.get("fixHistory"):
        from hooks.feature_fix_lite import validate_revised_delivery

        validate_revised_delivery(base, runtime, record)
    else:
        _delivery_report(base, runtime)
    if _file_digest(_safe_path(base, SUMMARY)) != runtime.get("summarySha256"):
        raise LiteError(f"请用 lite_delivery.py summarize 生成当前 {SUMMARY}")


def reset_runtime(base: Path, *, reset_scope: bool, backup: Path) -> None:
    runtime = read_runtime(backup)
    history = runtime.pop("fixHistory", [])
    # A Fix can start after a delivery commit. Keep the latest verified Git
    # identity and still treat the Fix's outstanding changes as Feature edits.
    if history:
        for repo_id, entry in history[-1]["repos"].items():
            snapshot = entry["snapshot"]
            outstanding = set(entry["outstandingPaths"])
            runtime["baselines"][repo_id] = {**snapshot, "dirty": {
                path: value for path, value in snapshot["dirty"].items() if path not in outstanding
            }}
    for key in ("receipts", "summarySha256"):
        runtime.pop(key, None)
    if reset_scope:
        runtime.pop("scope", None)
    write_runtime(base, runtime)


def summary_repo_lines(repo_id: str, repo: dict, version: int) -> list[str]:
    lines = [f"## {repo_id}", "", f"- Git 根 `{repo['repoRoot']}`",
             f"- 发布单元 {', '.join(repo['deployUnitIds']) or '本地目录'}"]
    if version == 2:
        for path, mode in repo["scope"].items():
            units = ', '.join(repo["components"][path]) or '本地目录'
            lines.append(f"- 组件 `{path}`（{'实现' if mode == 'edit' else '仅验证'}，{units}）")
    return lines


def _dispatch(args: argparse.Namespace, base: Path, record: dict) -> dict:
    runtime = read_runtime(base)
    if args.action == "inspect":
        return runtime
    if args.action in {"bind", "plan"}:
        if record["checkpoint"] != "lite_plan_in_progress":
            raise LiteError("只有 lite.plan 进行中可以绑定仓库和范围")
        if args.action == "bind":
            if runtime["bindingMode"] != "deferred" or runtime["candidateRepos"]:
                raise LiteError("已绑定的候选仓库不可修改")
            path = args.path if args.path is not None else os.environ.get("WORKSPACE_PATH") or str(Path.cwd())
            if not path.strip():
                raise LiteError("请提供需要绑定的目录")
            runtime = initial_binding("", path)
            write_runtime(base, runtime)
            return runtime
        runtime["scope"] = _plan_scope(runtime, args.repo, args.verify_only)
        digest = plan_digest(base, runtime)
        write_runtime(base, runtime)
        return {"litePlanSha256": digest}
    if record["checkpoint"] != "lite_code_in_progress":
        raise LiteError("当前 Feature 不处于 lite_code_in_progress")
    _require_approval(base, runtime, record)
    repositories = _selected(runtime)
    if args.action == "begin":
        baselines = runtime.setdefault("baselines", {})
        for repo_id, repo in repositories.items():
            if repo_id in baselines:
                _changes(base, runtime, repo_id, repo)
        new_baselines = {repo_id: _snapshot(_bound_root(repo), base, version=runtime["version"]) for repo_id, repo in repositories.items()
                         if repo_id not in baselines}
        if new_baselines:
            baselines.update(new_baselines)
            write_runtime(base, runtime)
        return {"repositories": repositories, "preExistingChanges": {
            repo_id: list(baselines[repo_id]["dirty"]) for repo_id in repositories}}
    if args.action == "verify":
        return _verify(base, runtime, args.repo, args.subdir, args.argv)
    lines = ["# 轻量交付摘要", "", "## 验收与自审", "", args.review.strip(), ""]
    if not args.review.strip():
        raise LiteError("请记录验收与跨仓自审结论")
    for repo_id, repo, changes, receipts in _delivery_report(base, runtime):
        lines.extend(summary_repo_lines(repo_id, repo, runtime["version"]))
        lines.extend(f"- 改动 `{path}`" for path in changes)
        if not changes:
            lines.append("- 无本次源码改动")
        lines.extend(f"- 验证通过 `{json.dumps(item['argv'], ensure_ascii=True)}` （目录 `{item['subdir']}`）"
                     for item in receipts)
        lines.append("")
    output = _safe_path(base, SUMMARY)
    _atomic_write_bytes(output, ("\n".join(lines) + "\n").encode(errors="backslashreplace"))
    runtime["summarySha256"] = _file_digest(output)
    write_runtime(base, runtime)
    return {"path": str(output)}


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    command = []
    if "--" in raw:
        index = raw.index("--")
        raw, command = raw[:index], raw[index + 1:]
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    actions = parser.add_subparsers(dest="action", required=True)
    for name in ("inspect", "bind", "plan", "begin", "verify", "summarize"):
        action = actions.add_parser(name, allow_abbrev=False)
        action.add_argument("--workspace")
        action.add_argument("--feature")
        if name == "bind":
            action.add_argument("--path")
        elif name == "plan":
            action.add_argument("--repo", action="append", default=[])
            action.add_argument("--verify-only", action="append", default=[])
        elif name == "verify":
            action.add_argument("--repo", required=True)
            action.add_argument("--subdir", default=None)
        elif name == "summarize":
            action.add_argument("--review", required=True)
    args = parser.parse_args(raw)
    if bool(command) != (args.action == "verify"):
        parser.error("verify requires -- <cmd ...>")
    args.argv = command
    base = None
    try:
        workspace, feature = resolve_workspace(args.workspace), resolve_feature(args.feature)
        with runtime_lock(workspace, feature):
            from hooks.code_dialogue_ownership import active_batch_fix, fix_repositories

            base = feature_base(workspace, feature)
            if args.action != "inspect" and active_batch_fix(base, hydrate=False):
                raise LiteError("batch_fix_paused")
            record = lite_record(workspace, feature)
            if not record:
                raise LiteError("当前 Feature 未绑定 lite-v1")
            if args.action in {"begin", "verify", "summarize"} and record["checkpoint"] == "lite_code_in_progress":
                roots = {repo["repoRoot"] for repo in _selected(read_runtime(base)).values()}
                for sibling in base.parent.iterdir():
                    active = active_batch_fix(sibling, hydrate=False)
                    if active and any(repo["root"] in roots for repo in fix_repositories(active).values()):
                        raise LiteError("batch_fix_checkout_busy")
            result = _dispatch(args, base, record)
        if args.action in {"begin", "verify", "summarize"}:
            from hooks.review_events import update_guide
            update_guide(workspace, feature)
        ok = result.get("exitCode", 0) == 0
        print(json.dumps({"ok": ok, **result}, ensure_ascii=True))
        return 0 if ok else 1
    except (ValueError, KeyError, OSError, WriterError, subprocess.SubprocessError) as exc:
        if (args.action in {"begin", "verify", "summarize"} and base is not None
                and (base / "review-guide").is_dir()):
            from hooks.review_events import update_guide
            update_guide(workspace, feature)
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=True))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
