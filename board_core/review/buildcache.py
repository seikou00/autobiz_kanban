# -*- coding: utf-8 -*-
"""构建产物指纹、共享缓存、恢复与启动命令解析。"""

import hashlib
import io
import json
import os
import shutil
import threading
import time
import uuid

from . import safewrite
from . import scan

METADATA_NAME = "build-artifacts.json"
CACHE_DIR_NAME = "build-cache"
CACHE_ENV = "AUTOBIZ_BUILD_CACHE"
DEFAULT_CACHE_ROOT = os.path.join(os.path.expanduser("~"), ".autobizdevops", "build-cache")
MAX_ENTRIES = 20
MAX_CACHE_BYTES = 5 * 1024 * 1024 * 1024
CACHE_GRACE_SECONDS = 24 * 60 * 60

#: **进程内指纹缓存** —— 一次构建目标会连着调 ``find_valid`` → ``restore``
#: → ``record``，每次都重算一遍工作区指纹（好几个 git 子进程 + 对全部
#: 改动/未跟踪文件算 sha256）。这里按 (仓库, 排除路径) 记一份，短期复用。
_FINGERPRINT_MEMO = {}
#: 缓存有效期（秒）—— 只覆盖「同一轮构建里的连续几次调用」这个窗口。
_FINGERPRINT_MEMO_TTL = 30.0
_FINGERPRINT_MEMO_LOCK = threading.Lock()


def _text(value):
    return value if isinstance(value, str) else ""


def artifact_config(target):
    target = target if isinstance(target, dict) else {}
    commands = []
    build = _text(target.get("build")).strip()
    if build:
        commands.append(build)
    nested = target.get("buildCommands")
    if isinstance(nested, str):
        nested = [nested]
    if isinstance(nested, list):
        for item in nested:
            command = _text(item).strip()
            if command and command not in commands:
                commands.append(command)
    artifacts = target.get("buildArtifacts")
    if not isinstance(artifacts, list):
        artifacts = []
    artifacts = [_text(item).strip() for item in artifacts if _text(item).strip()]
    return {
        "commands": commands,
        "artifacts": artifacts,
        "launchTemplate": _text(
            target.get("launchFromArtifact") or target.get("artifactLaunch")).strip(),
    }


def _metadata_path(feature_dir):
    return os.path.join(feature_dir, "review", "evidence", METADATA_NAME)


def read_metadata(feature_dir):
    try:
        with io.open(_metadata_path(feature_dir), encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError):
        return {"schemaVersion": 1, "entries": []}
    if not isinstance(payload, dict) or not isinstance(payload.get("entries"), list):
        return {"schemaVersion": 1, "entries": []}
    return payload


def _write_feature_entry(feature_dir, entry):
    path = _metadata_path(feature_dir)
    with safewrite.file_lock(path + ".lock"):
        payload = read_metadata(feature_dir)
        entries = [item for item in payload.get("entries") or []
                   if not (item.get("target") == entry.get("target")
                           and item.get("cacheKey") == entry.get("cacheKey"))]
        entries.append(entry)
        payload["schemaVersion"] = 1
        payload["entries"] = entries[-MAX_ENTRIES:]
        safewrite.atomic_write_json(path, payload)


def _sha256(path):
    digest = hashlib.sha256()
    with io.open(path, "rb") as handle:
        while True:
            chunk = handle.read(128 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _inside(path, root):
    try:
        left = os.path.normcase(os.path.abspath(path))
        right = os.path.normcase(os.path.abspath(root))
        return os.path.commonpath([left, right]) == right
    except Exception:
        return False


def _atomic_copy(source, destination):
    directory = os.path.dirname(destination)
    if directory:
        os.makedirs(directory, exist_ok=True)
    temporary = "%s.tmp-%d-%s" % (destination, os.getpid(), uuid.uuid4().hex)
    try:
        shutil.copy2(source, temporary)
        os.replace(temporary, destination)
    finally:
        if os.path.exists(temporary):
            try:
                os.remove(temporary)
            except OSError:
                pass


def repository_id(repo_root):
    code, output = scan._run_git(
        repo_root, ["rev-parse", "--path-format=absolute", "--git-common-dir"])
    common = output.strip() if code == 0 else ""
    if not common:
        code, output = scan._run_git(
            repo_root, ["rev-parse", "--git-common-dir"])
        common = output.strip() if code == 0 else ""
    if not common:
        return ""
    if not os.path.isabs(common):
        common = os.path.join(repo_root, common)
    common = os.path.normcase(os.path.realpath(common))
    return hashlib.sha256(common.encode("utf-8")).hexdigest()


def _cache_location(repo_root):
    raw = os.environ.get(CACHE_ENV)
    value = raw.strip() if isinstance(raw, str) else ""
    if value.lower() == "local":
        return "local", "", ""
    root = os.path.abspath(os.path.expanduser(value)) if value else DEFAULT_CACHE_ROOT
    if value and value.lower() != "shared" and repo_root and _inside(root, repo_root):
        return "local", "", ""
    repo_id = repository_id(repo_root)
    if not repo_id:
        return "local", "", ""
    if value.lower() == "shared":
        root = DEFAULT_CACHE_ROOT
    return "shared", os.path.join(root, repo_id), repo_id


def _gitlink_hashes(repo_root):
    code, output = scan._run_git(repo_root, ["ls-files", "--stage"])
    if code != 0:
        return {}
    result = {}
    for line in output.splitlines():
        if "\t" not in line:
            continue
        metadata, path = line.split("\t", 1)
        parts = metadata.split()
        if len(parts) >= 3 and parts[0] == "160000":
            result[path] = parts[1]
    return result


def _fingerprint_memo_key(repo_root, excluded_paths):
    """缓存键 = (仓库, 排除路径) —— 排除路径不同，指纹就不同。"""
    root = os.path.normcase(os.path.abspath(repo_root or ""))
    excluded = tuple(sorted({os.path.normpath(path).replace("\\", "/")
                              for path in excluded_paths or []}))
    return (root, excluded)


def _git_head(repo_root):
    """当前 HEAD（认不出就是空串）。"""
    code, output = scan._run_git(repo_root, ["rev-parse", "HEAD"])
    return output.strip() if code == 0 else ""


def _git_status_state(repo_root):
    """``git status`` 的原始状态 → ``(工作树根, 状态摘要, [(路径, …)])``。

    **状态摘要** = 状态输出本身的哈希 —— 变了就说明「哪些文件被改了」变了
    （新增/删除/重命名/暂存状态变化）。
    """
    git_root = scan.git_root_of(repo_root) or repo_root
    code, output = scan._run_git(git_root, ["status", "--porcelain=v1", "-z",
                                           "--untracked-files=all"])
    if code != 0:
        return git_root, "", []
    summary = hashlib.sha256(
        output.encode("utf-8", "surrogateescape")).hexdigest()
    entries = []
    parts = output.split("\0")
    index = 0
    while index < len(parts):
        entry = parts[index]
        index += 1
        if not entry or len(entry) < 4:
            continue
        status = entry[:2]
        path = entry[3:]
        if status.strip()[:1] in ("R", "C") and index < len(parts):
            index += 1  # 重命名的原路径（不吃掉它会当成另一个文件）
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        path = path.replace("\\", "/").strip('"')
        if path:
            entries.append(path)
    return git_root, summary, entries


def _files_unchanged(git_root, files):
    """缓存里记着的那些文件，**大小与修改时间都没变**吗？

    变了就说明工作区动过 → 指纹不能复用（重新算）。
    """
    for relative, size, mtime_ns in files or []:
        path = os.path.join(git_root, relative.replace("/", os.sep))
        try:
            stat = os.stat(path)
        except OSError:
            return False
        if int(stat.st_size) != int(size) or int(stat.st_mtime_ns) != int(mtime_ns):
            return False
    return True


def _compute_workspace_fingerprint(repo_root, excluded_paths):
    """工作区指纹 —— 返回 ``(指纹, HEAD, 状态摘要, 参与哈希的文件清单)``。"""
    state = scan.git_state(repo_root)
    gitlinks = _gitlink_hashes(repo_root)
    digest = hashlib.sha256()
    digest.update(_text(state.get("head")).encode("utf-8"))
    excluded = {os.path.normpath(path).replace("\\", "/")
                for path in excluded_paths}
    output_roots = ("target/", "dist/", "build/", ".gradle/", "node_modules/")
    for item in scan.collect_files(repo_root):
        path = _text(item.get("path")).replace("\\", "/")
        status = _text(item.get("status"))
        if path in excluded or path.startswith(output_roots) \
                or ".autobizdevops" in path.split("/"):
            continue
        digest.update(("\0%s\0%s\0" % (status, path)).encode("utf-8"))
        if status == "deleted":
            digest.update(b"<deleted>")
            continue
        absolute = os.path.join(repo_root, path.replace("/", os.sep))
        try:
            digest.update(_sha256(absolute).encode("ascii"))
        except OSError:
            digest.update(b"<unreadable>")
    for path, index_sha in sorted(gitlinks.items()):
        submodule_head = ""
        submodule_root = os.path.join(repo_root, path.replace("/", os.sep))
        if os.path.isdir(submodule_root):
            code, output = scan._run_git(submodule_root, ["rev-parse", "HEAD"])
            submodule_head = output.strip() if code == 0 else ""
        digest.update(("\0gitlink\0%s\0%s\0%s" % (
            path, index_sha, submodule_head)).encode("utf-8"))
    git_root, summary, entries = _git_status_state(repo_root)
    files = []
    for relative in entries:
        path = os.path.join(git_root, relative.replace("/", os.sep))
        try:
            stat = os.stat(path)
        except OSError:
            continue
        files.append((relative, int(stat.st_size), int(stat.st_mtime_ns)))
    return digest.hexdigest(), _text(state.get("head")), summary, git_root, files


def _workspace_fingerprint(repo_root, excluded_paths):
    """工作区指纹 —— **进程内短期缓存**。

    ## 缓存不改变指纹的语义

    命中前会复核三件事：

    - **HEAD 没变**（一次 ``git rev-parse HEAD``）；
    - **改动集合没变**（一次 ``git status`` 的输出摘要）；
    - **改动文件的大小与修改时间都没变**（每个文件一次 ``stat``）。

    任何一条对不上就重新算 —— 所以「缓存命中与否」与「现算」是等价的，
    省掉的只是重复计算（git 子进程 + 全文 sha256）。
    """
    key = _fingerprint_memo_key(repo_root, excluded_paths)
    now = time.time()
    with _FINGERPRINT_MEMO_LOCK:
        cached = _FINGERPRINT_MEMO.get(key)
    if cached and (now - float(cached.get("at") or 0)) <= _FINGERPRINT_MEMO_TTL:
        git_root, summary, _entries = _git_status_state(repo_root)
        if cached.get("head") == _git_head(repo_root) \
                and cached.get("summary") == summary \
                and _files_unchanged(git_root, cached.get("files")):
            return cached["digest"]
    digest, head, summary, git_root, files = _compute_workspace_fingerprint(
        repo_root, excluded_paths)
    with _FINGERPRINT_MEMO_LOCK:
        _FINGERPRINT_MEMO[key] = {"at": now, "digest": digest,
                                  "head": head, "summary": summary,
                                  "files": files}
    return digest


def cache_key(target_name, repo_root, target):
    config = artifact_config(target)
    payload = json.dumps(config, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"))
    digest = hashlib.sha256()
    digest.update(_text(target_name).encode("utf-8"))
    digest.update(b"\0")
    digest.update(_workspace_fingerprint(repo_root, config["artifacts"]).encode("ascii"))
    digest.update(b"\0")
    digest.update(payload.encode("utf-8"))
    return digest.hexdigest()


def _valid_entry(entry, repo_root, cache_root=""):
    if not isinstance(entry, dict):
        return False
    artifacts = entry.get("artifacts")
    if not isinstance(artifacts, list) or not artifacts:
        return False
    for item in artifacts:
        if not isinstance(item, dict):
            return False
        relative = _text(item.get("path"))
        expected = _text(item.get("sha256"))
        if not relative or not expected:
            return False
        original = os.path.join(repo_root, relative)
        cached = _text(item.get("cachePath"))
        if not cached and cache_root:
            cached = os.path.join(cache_root, _text(item.get("object")))
        if os.path.isfile(original) and _inside(original, repo_root):
            try:
                if _sha256(original) == expected:
                    continue
            except OSError:
                pass
        if cached and os.path.isfile(cached):
            try:
                if _sha256(cached) == expected:
                    continue
            except OSError:
                pass
        return False
    return True


def _index_path(cache_root):
    return os.path.join(cache_root, "index.json")


def _read_index(cache_root):
    try:
        with io.open(_index_path(cache_root), encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError):
        return {"schemaVersion": 2, "entries": []}
    if not isinstance(payload, dict) or payload.get("schemaVersion") != 2 \
            or not isinstance(payload.get("entries"), list):
        return {"schemaVersion": 2, "entries": []}
    return payload


def _shared_entry(entry, cache_root):
    result = dict(entry)
    artifacts = []
    for item in result.get("artifacts") or []:
        current = dict(item)
        current["cachePath"] = os.path.join(cache_root, _text(current.get("object")))
        artifacts.append(current)
    result["artifacts"] = artifacts
    return result


def _find_shared(cache_root, target_name, key, repo_root, touch=False):
    try:
        with safewrite.file_lock(os.path.join(cache_root, "index.lock"), timeout=5.0):
            index = _read_index(cache_root)
            found = None
            for entry in reversed(index.get("entries") or []):
                if entry.get("target") != target_name or entry.get("cacheKey") != key:
                    continue
                candidate = _shared_entry(entry, cache_root)
                if _valid_entry(candidate, repo_root, cache_root):
                    found = candidate
                    if touch:
                        entry["lastUsedAt"] = time.strftime("%Y-%m-%dT%H:%M:%S")
                        safewrite.atomic_write_json(_index_path(cache_root), index)
                    break
            return found
    except Exception:
        return None


def find_valid(feature_dir, target_name, repo_root, target):
    key = cache_key(target_name, repo_root, target)
    for entry in reversed(read_metadata(feature_dir).get("entries") or []):
        if entry.get("target") == target_name and entry.get("cacheKey") == key \
                and _valid_entry(entry, repo_root):
            return entry
    mode, cache_root, _repo_id = _cache_location(repo_root)
    if mode != "shared":
        return None
    entry = _find_shared(cache_root, target_name, key, repo_root, touch=True)
    if entry:
        entry["scope"] = "shared"
        entry["repoId"] = os.path.basename(cache_root)
        entry["restoredFrom"] = "shared"
        try:
            _write_feature_entry(feature_dir, entry)
        except Exception:
            pass
    return entry


def launch_command(target):
    target = target if isinstance(target, dict) else {}
    config = artifact_config(target)
    template = config["launchTemplate"]
    if not template or not config["artifacts"]:
        return _text(target.get("launch") or target.get("command")).strip()
    replacements = {"{artifact}": config["artifacts"][0]}
    for index, path in enumerate(config["artifacts"]):
        replacements["{artifact%d}"] = path
    command = template
    for placeholder, path in replacements.items():
        command = command.replace(placeholder, path)
    return command


def _timestamp(value):
    try:
        return time.mktime(time.strptime(value, "%Y-%m-%dT%H:%M:%S"))
    except (TypeError, ValueError):
        return 0


def _evict(index, cache_root, feature_dir):
    entries = index.get("entries") or []
    protected = {item.get("cacheKey") for item in read_metadata(feature_dir).get("entries") or []}
    total = sum(int(item.get("size") or 0) for item in entries)
    now = time.time()
    candidates = [item for item in entries
                  if item.get("cacheKey") not in protected
                  and now - _timestamp(item.get("lastUsedAt") or item.get("recordedAt"))
                  >= CACHE_GRACE_SECONDS]
    candidates.sort(key=lambda item: _timestamp(item.get("lastUsedAt") or item.get("recordedAt")))
    removed = []
    for item in candidates:
        if len(entries) <= MAX_ENTRIES and total <= MAX_CACHE_BYTES:
            break
        entries.remove(item)
        total -= int(item.get("size") or 0)
        removed.append(item.get("cacheKey"))
    for key in removed:
        if not key:
            continue
        directory = os.path.join(cache_root, "artifacts", key)
        try:
            shutil.rmtree(directory)
        except OSError:
            pass
    index["entries"] = entries


def _record_local(feature_dir, target_name, repo_root, target, key, sources, build_command):
    cache_root = os.path.join(feature_dir, "review", "evidence", CACHE_DIR_NAME, key)
    artifacts = []
    for index, (relative, source, digest) in enumerate(sources):
        basename = os.path.basename(source) or "artifact-%d" % index
        cached = os.path.join(cache_root, "%02d-%s" % (index, basename))
        if not os.path.isfile(cached) or _sha256(cached) != digest:
            _atomic_copy(source, cached)
        artifacts.append({
            "path": relative.replace("\\", "/"),
            "sha256": digest,
            "size": os.path.getsize(source),
            "mtime": os.path.getmtime(source),
            "cachePath": cached,
        })
    entry = {
        "target": target_name,
        "repoRoot": os.path.abspath(repo_root),
        "cacheKey": key,
        "scope": "local",
        "buildCommand": build_command,
        "launchCommand": launch_command(target),
        "recordedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "lastUsedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "artifacts": artifacts,
    }
    _write_feature_entry(feature_dir, entry)
    return entry


def _record_shared(feature_dir, target_name, repo_root, target, key, cache_root,
                   sources, build_command):
    with safewrite.file_lock(os.path.join(cache_root, "index.lock"), timeout=30.0):
        index = _read_index(cache_root)
        artifacts = []
        feature_artifacts = []
        for item_index, (relative, source, digest) in enumerate(sources):
            basename = os.path.basename(source) or "artifact-%d" % item_index
            object_path = os.path.join("artifacts", key, "%02d-%s" % (item_index, basename))
            cached = os.path.join(cache_root, object_path)
            if not os.path.isfile(cached) or _sha256(cached) != digest:
                _atomic_copy(source, cached)
            shared_item = {
                "path": relative.replace("\\", "/"),
                "sha256": digest,
                "size": os.path.getsize(source),
                "mtime": os.path.getmtime(source),
                "object": object_path.replace("\\", "/"),
            }
            artifacts.append(shared_item)
            feature_item = dict(shared_item)
            feature_item["cachePath"] = cached
            feature_artifacts.append(feature_item)
        now = time.strftime("%Y-%m-%dT%H:%M:%S")
        shared = {
            "target": target_name,
            "repoRoot": os.path.abspath(repo_root),
            "cacheKey": key,
            "buildCommand": build_command,
            "launchCommand": launch_command(target),
            "recordedAt": now,
            "lastUsedAt": now,
            "size": sum(item["size"] for item in artifacts),
            "artifacts": artifacts,
        }
        entries = [item for item in index.get("entries") or []
                   if not (item.get("target") == target_name
                           and item.get("cacheKey") == key)]
        entries.append(shared)
        index["schemaVersion"] = 2
        index["repoId"] = os.path.basename(cache_root)
        index["entries"] = entries
        _evict(index, cache_root, feature_dir)
        safewrite.atomic_write_json(_index_path(cache_root), index)
    feature_entry = dict(shared)
    feature_entry["scope"] = "shared"
    feature_entry["repoId"] = os.path.basename(cache_root)
    feature_entry["restoredFrom"] = ""
    feature_entry["artifacts"] = feature_artifacts
    _write_feature_entry(feature_dir, feature_entry)
    return feature_entry


def record(feature_dir, target_name, repo_root, target, build_command=""):
    config = artifact_config(target)
    if not config["artifacts"]:
        return None
    key = cache_key(target_name, repo_root, target)
    sources = []
    for relative in config["artifacts"]:
        source = os.path.join(repo_root, relative)
        if not _inside(source, repo_root) or not os.path.isfile(source):
            raise ValueError("构建产物不存在或越界：%s" % source)
        sources.append((relative, source, _sha256(source)))
    mode, cache_root, _repo_id = _cache_location(repo_root)
    if mode == "shared":
        try:
            return _record_shared(feature_dir, target_name, repo_root, target, key,
                                  cache_root, sources, build_command)
        except Exception:
            pass
    return _record_local(feature_dir, target_name, repo_root, target, key,
                         sources, build_command)


def restore(feature_dir, target_name, repo_root, target):
    feature_entry = find_valid(feature_dir, target_name, repo_root, target)
    if not feature_entry:
        return None
    mode, cache_root, _repo_id = _cache_location(repo_root)
    if mode != "shared":
        return _restore_entry(feature_entry, repo_root, "")
    migrate = False
    try:
        with safewrite.file_lock(os.path.join(cache_root, "index.lock"), timeout=30.0):
            index = _read_index(cache_root)
            entry = None
            for item in reversed(index.get("entries") or []):
                if item.get("target") == target_name \
                        and item.get("cacheKey") == feature_entry.get("cacheKey"):
                    candidate = _shared_entry(item, cache_root)
                    if _valid_entry(candidate, repo_root, cache_root):
                        entry = candidate
                        item["lastUsedAt"] = time.strftime("%Y-%m-%dT%H:%M:%S")
                        safewrite.atomic_write_json(_index_path(cache_root), index)
                        break
            if entry is None:
                entry = feature_entry
            restored = _restore_entry(entry, repo_root, cache_root)
            migrate = bool(restored and feature_entry.get("scope") != "shared")
    except Exception:
        return None
    if migrate:
        try:
            record(feature_dir, target_name, repo_root, target,
                   feature_entry.get("buildCommand") or "")
        except Exception:
            pass
    return restored


def _restore_entry(entry, repo_root, cache_root):
    if not _valid_entry(entry, repo_root, cache_root):
        return None
    for item in entry.get("artifacts") or []:
        relative = item.get("path") or ""
        destination = os.path.join(repo_root, relative)
        cached = item.get("cachePath") or os.path.join(
            cache_root, _text(item.get("object")))
        if not _inside(destination, repo_root):
            raise ValueError("缓存产物恢复路径越界：%s" % destination)
        if os.path.isfile(destination):
            try:
                if _sha256(destination) == item.get("sha256"):
                    continue
            except OSError:
                pass
        if not cached or not os.path.isfile(cached):
            return None
        _atomic_copy(cached, destination)
    return entry
