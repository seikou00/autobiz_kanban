# -*- coding: utf-8 -*-
"""feature 级测试执行租约与中断恢复清单。"""

import contextlib
import io
import json
import os
import threading
import time
import types
import uuid

from . import safewrite

OWNER_ENV = "AUTOBIZ_EXECUTION_OWNER"
FEATURE_ENV = "AUTOBIZ_EXECUTION_FEATURE_DIR"
RUN_MANIFEST_NAME = "runtime-run.json"
AB_SERVICE_NAMES = ("backend-ab-old", "backend-ab-new")
_LOCAL_GUARD = threading.Lock()
_LOCAL_LOCKS = {}


def _local_lock(feature_dir):
    key = os.path.normcase(os.path.abspath(feature_dir))
    with _LOCAL_GUARD:
        return _LOCAL_LOCKS.setdefault(key, threading.Lock())


class ExecutionLeaseBusy(RuntimeError):
    pass


def _manifest_path(feature_dir):
    return os.path.join(feature_dir, "review", "evidence", RUN_MANIFEST_NAME)


def read_manifest(feature_dir):
    try:
        with io.open(_manifest_path(feature_dir), encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def write_manifest(feature_dir, payload):
    safewrite.atomic_write_json(_manifest_path(feature_dir), payload)
    return payload


def update_manifest(feature_dir, **values):
    path = _manifest_path(feature_dir)
    with safewrite.file_lock(path + ".lock"):
        payload = read_manifest(feature_dir)
        payload.update(values)
        payload["updatedAt"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        safewrite.atomic_write_json(path, payload)
    return payload


def register_child(feature_dir, pid):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return
    if pid <= 0:
        return

    def _add(payload):
        children = payload.get("childPids")
        children = children if isinstance(children, list) else []
        if pid not in children:
            children.append(pid)
        payload["childPids"] = children[-100:]

    path = _manifest_path(feature_dir)
    try:
        with safewrite.file_lock(path + ".lock"):
            payload = read_manifest(feature_dir)
            _add(payload)
            safewrite.atomic_write_json(path, payload)
    except Exception:
        pass


def unregister_child(feature_dir, pid):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return

    def _remove(payload):
        children = payload.get("childPids")
        if isinstance(children, list):
            payload["childPids"] = [item for item in children if item != pid]

    path = _manifest_path(feature_dir)
    try:
        with safewrite.file_lock(path + ".lock"):
            payload = read_manifest(feature_dir)
            _remove(payload)
            safewrite.atomic_write_json(path, payload)
    except Exception:
        pass


def _pid_alive(pid):
    try:
        from . import services
        return services.is_alive(pid)
    except Exception:
        return False


def _feature_context(feature_dir, feature, project_dir):
    feature = feature or os.path.basename(os.path.normpath(feature_dir))
    project_dir = project_dir or os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.abspath(feature_dir))))
    return feature, project_dir


def _matching_ab_service(item, manifest):
    if item.get("name") not in AB_SERVICE_NAMES:
        return False
    run_id = manifest.get("runId")
    if run_id and item.get("pipelineRunId"):
        return item.get("pipelineRunId") == run_id
    started_at = item.get("startedAt") or ""
    return bool(started_at and manifest.get("startedAt")
                and started_at >= manifest.get("startedAt"))


def cleanup_stale(feature_dir):
    from . import abcompare
    from . import cmdutil
    from . import services

    with safewrite.file_lock(_manifest_path(feature_dir) + ".cleanup.lock", timeout=5.0):
        manifest = read_manifest(feature_dir)
        if not manifest or manifest.get("status") in ("completed", "paused"):
            return {"cleaned": False, "reason": "没有需要清理的中断运行"}
        if _pid_alive(manifest.get("pid")):
            return {"cleaned": False, "reason": "pipeline 仍在运行"}

        errors = []
        remaining_children = []
        for child_pid in manifest.get("childPids") or []:
            if not _pid_alive(child_pid):
                continue
            try:
                cmdutil.terminate_then_kill(types.SimpleNamespace(pid=child_pid), grace=1.0)
            except Exception as error:
                errors.append("终止子进程 %s 失败：%s" % (child_pid, error))
            deadline = time.time() + 3.0
            while time.time() < deadline and _pid_alive(child_pid):
                time.sleep(0.1)
            if _pid_alive(child_pid):
                remaining_children.append(child_pid)
                errors.append("子进程 %s 仍在运行" % child_pid)

        registry = services.load_registry(feature_dir)
        for item in services.services_of(registry):
            if not _matching_ab_service(item, manifest):
                continue
            if item.get("status") not in services.STOPPABLE_SERVICE_STATUSES:
                continue
            try:
                services.stop(feature_dir, item.get("name"),
                              "清理中断测试管道（%s）" % manifest.get("runId", ""),
                              force=True)
            except Exception as error:
                errors.append("停止 %s 失败：%s" % (item.get("name"), error))

        registry = services.load_registry(feature_dir)
        for item in services.services_of(registry):
            if _matching_ab_service(item, manifest) \
                    and item.get("status") in services.STOPPABLE_SERVICE_STATUSES:
                errors.append("服务 %s 仍为 %s" % (item.get("name"), item.get("status")))

        worktree = manifest.get("worktree") or ""
        repo_root = manifest.get("repoRoot") or ""
        if worktree and repo_root:
            try:
                registered = os.path.normcase(os.path.abspath(worktree)) in {
                    os.path.normcase(os.path.abspath(path))
                    for path in abcompare._worktree_paths(repo_root)
                }
                if registered and not abcompare.remove_worktree(repo_root, worktree):
                    errors.append("清理 worktree 失败：%s" % worktree)
                elif not registered:
                    # **未登记但目录还在** —— 上一轮崩溃留下的残留。
                    # 清掉它，否则下一轮 create_worktree 直接撞车。
                    if not abcompare._clear_stale_worktree(worktree, repo_root):
                        errors.append(
                            "worktree 残留目录没清掉（不是插件落点或认不出是 worktree）：%s"
                            % worktree)
            except Exception as error:
                errors.append("清理 worktree 异常：%s" % error)

        payload = dict(manifest)
        payload["status"] = "interrupted"
        payload["finishedAt"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        payload["cleanupErrors"] = errors
        payload["childPids"] = remaining_children
        payload["worktree"] = "" if not errors else worktree
        write_manifest(feature_dir, payload)
        return {"cleaned": True, "errors": errors}


@contextlib.contextmanager
def acquire(feature_dir, feature="", project_dir="", repo_root=""):
    feature, project_dir = _feature_context(feature_dir, feature, project_dir)
    inherited = os.environ.get(OWNER_ENV) or ""
    manifest = read_manifest(feature_dir)
    if inherited and manifest.get("runId") == inherited \
            and manifest.get("status") == "running" and _pid_alive(manifest.get("pid")):
        yield {"owner": inherited, "acquired": False}
        return

    local_lock = _local_lock(feature_dir)
    if not local_lock.acquire(False):
        raise ExecutionLeaseBusy("已有测试执行在运行，拒绝重复启动")
    try:
        cleanup = cleanup_stale(feature_dir)
        if cleanup.get("errors"):
            raise ExecutionLeaseBusy(
                "中断测试现场清理失败，拒绝覆盖旧运行：%s" % "；".join(cleanup["errors"]))
        lock_path = os.path.join(feature_dir, "review", "evidence", "runtime-pipeline.lock")
        try:
            lock = safewrite.file_lock(lock_path, timeout=0.2)
            lock.__enter__()
        except Exception:
            raise ExecutionLeaseBusy("已有测试执行在运行，拒绝重复启动")
        owner = uuid.uuid4().hex
        previous = os.environ.get(OWNER_ENV)
        previous_feature = os.environ.get(FEATURE_ENV)
        os.environ[OWNER_ENV] = owner
        os.environ[FEATURE_ENV] = feature_dir
        worktree = ""
        if repo_root:
            try:
                from . import abcompare
                worktree = abcompare.default_worktree_dest(repo_root, feature)
            except Exception:
                worktree = ""
        payload = {
            "schemaVersion": 1,
            "runId": owner,
            "feature": feature,
            "projectDir": os.path.abspath(project_dir),
            "repoRoot": os.path.abspath(repo_root) if repo_root else "",
            "pid": os.getpid(),
            "startedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "status": "running",
            "worktree": worktree,
            "childPids": [],
        }
        try:
            write_manifest(feature_dir, payload)
            yield {"owner": owner, "acquired": True}
            current = read_manifest(feature_dir)
            status = current.get("status") \
                if current.get("status") in ("cleanup_pending", "paused") else "completed"
            update_manifest(feature_dir, status=status,
                            finishedAt=time.strftime("%Y-%m-%dT%H:%M:%S"))
        finally:
            try:
                if previous is None:
                    os.environ.pop(OWNER_ENV, None)
                else:
                    os.environ[OWNER_ENV] = previous
                if previous_feature is None:
                    os.environ.pop(FEATURE_ENV, None)
                else:
                    os.environ[FEATURE_ENV] = previous_feature
            finally:
                lock.__exit__(None, None, None)
    finally:
        local_lock.release()
