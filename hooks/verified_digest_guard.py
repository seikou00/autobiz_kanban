#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Invalidate a verified candidate when its code digest changes."""

from __future__ import print_function

import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from board_core.review import safewrite  # noqa: E402
from board_core.state_store import load_state_json_records_result  # noqa: E402
from hooks.candidate_digest import compute  # noqa: E402
from hooks.paths import resolve_env_feature  # noqa: E402
from hooks.rollback_stage import execute_stage_rollback, prepare_stage_rollback  # noqa: E402


# Final evidence is now sealed when Code completes.  ``verify_done`` and
# ``finish`` belonged to the retired standalone Verify workflow.
VERIFIED_CHECKPOINTS = {
    "code_done",
    "test_in_progress", "test_prepare_done",
    "test_runtime_in_progress", "test_runtime_done",
    "test_e2e_in_progress", "test_e2e_done",
    "test_review_in_progress", "test_review_done",
    "test_verify_in_progress", "test_done",
    "cicd_in_progress", "cicd_done",
}


def _now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _read_json(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def _repo_root_candidates(feature_dir):
    """本次验证对应的**代码仓库根**候选。

    两个来源：各节总结里记的 ``repoRoot``（验证产物就是拿它算的指纹），
    以及 ``review/test-targets.json`` 的 ``backend.path``。

    认不出来就返回空列表 —— 调用方据此**不核对**（不误杀）。
    """
    roots = []

    def add(value):
        if not isinstance(value, str) or not value.strip():
            return
        path = Path(value.strip())
        try:
            if path.is_dir() and path not in roots:
                roots.append(path)
        except OSError:
            return

    summaries = feature_dir / "summaries"
    if summaries.is_dir():
        try:
            names = sorted(os.listdir(str(summaries)))
        except OSError:
            names = []
        for name in names:
            if not name.endswith(".json"):
                continue
            payload = _read_json(summaries / name)
            if not isinstance(payload, dict):
                continue
            body = payload.get("section")
            if not isinstance(body, dict):
                body = payload
            add(body.get("repoRoot"))
    targets = _read_json(feature_dir / "review" / "test-targets.json")
    if isinstance(targets, dict):
        backend = targets.get("backend")
        if isinstance(backend, dict):
            add(backend.get("path"))
    return roots


def _current_fingerprints(feature_dir):
    """当前工作区指纹 → ``{仓库根: 指纹}``（算不出来就空字典）。"""
    try:
        from board_core.review import postverify
    except Exception:
        return {}
    result = {}
    for root in _repo_root_candidates(feature_dir):
        try:
            result[str(root)] = postverify.workspace_fingerprint(str(root))
        except Exception:
            continue
    return result


def _changed_files(repo_root, limit=20):
    """仓库里当前的**改动 / 未跟踪文件**（路径列表）。

    **为什么要有它** —— 「验证之后代码又变了」这句话本身不说明白：
    到底是业务代码被改了（该重跑验证），还是测试阶段自己写的临时脚本
    落在了仓库里（证据其实还对得上代码）。把文件列出来，人一眼就能分清。
    """
    try:
        proc = subprocess.Popen(
            ["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"],
            cwd=str(repo_root), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        out, _err = proc.communicate(timeout=60)
    except Exception:
        return []
    if not isinstance(out, str):
        out = out.decode("utf-8", "replace")
    paths = []
    for token in out.split("\0"):
        if not token:
            continue
        #  porcelain 格式：前两列是状态与暂存位，第 3 列起是路径
        path = token[3:].strip()
        if not path:
            continue
        paths.append(path.replace("\\", "/"))
        if len(paths) >= limit:
            break
    return paths


def _mark_stale(feature_dir, verification, recorded, current, checkpoint,
                changed_files=None):
    """把验证证据标记为失效（降级 + 留痕），返回标记文件路径。"""
    evidence_dir = feature_dir / "review" / "evidence"
    marker = {
        "invalidatedAt": _now(),
        "reason": u"验证之后代码又变了 —— 记录的工作区指纹与当前代码不一致，"
                  u"旧证据不能代表当前代码，需要重跑验证。",
        "recordedFingerprint": recorded,
        "currentFingerprint": current,
        "checkpoint": checkpoint,
        "artifact": "review/evidence/" + VERIFICATION_FILE,
    }
    if changed_files:
        marker["changedFiles"] = list(changed_files)
        marker["changedFilesNote"] = (
            u"临时查数 / 造数脚本请放到 <特性目录>/review/script/ —— "
            u"落在代码仓库里会改掉工作区指纹，让这份证据每次都被判过期。")
    marker_path = evidence_dir / STALE_FILE
    try:
        safewrite.atomic_write_json(str(marker_path), marker)
    except Exception:
        marker_path = None

    payload = dict(verification)
    payload["outcome"] = "incomplete"
    payload["summary"] = u"证据已过期（验证之后代码又变了）"
    previous = payload.get("reason")
    reason = marker["reason"]
    if isinstance(previous, str) and previous.strip():
        reason = previous.strip() + u"；" + reason
    payload["reason"] = reason
    payload["invalidatedAt"] = marker["invalidatedAt"]
    payload["invalidatedReason"] = u"code-changed-after-verification"
    payload["staleCodeFingerprint"] = {
        "recorded": recorded, "current": current,
    }
    try:
        safewrite.atomic_write_json(
            str(evidence_dir / VERIFICATION_FILE), payload)
    except Exception:
        pass
    return str(marker_path) if marker_path else ""



def invalidate_verification_if_stale(workspace, feature):
    """Test 阶段验证证据（``review/evidence/verification.json``）是否已过期。

    比对的是 ``verification.json`` 里的 ``codeFingerprint``（"这次验证是在哪一版
    代码上跑出来的"）与当前工作区指纹。**对得上就什么都不做**（不误杀）；
    对不上就把这份证据降级为 ``incomplete`` 并留痕
    （``review/evidence/verification-stale.json``），让节点校验拦住"拿旧证据收工"。
    """
    workspace = Path(workspace).resolve()
    state = load_state_json_records_result(workspace)
    record = state.records.get(feature) if not state.fatal_errors else None
    checkpoint = record.get("checkpoint") if isinstance(record, dict) else None
    if checkpoint not in VERIFIED_CHECKPOINTS:
        return None

    feature_dir = workspace / ".autobizdevops" / "features" / feature
    evidence_dir = feature_dir / "review" / "evidence"
    verification = _read_json(evidence_dir / VERIFICATION_FILE)
    if not isinstance(verification, dict):
        return None
    recorded = verification.get("codeFingerprint")
    if not isinstance(recorded, str) or not FINGERPRINT_RE.match(recorded.strip()):
        return None
    recorded = recorded.strip()

    fingerprints = _current_fingerprints(feature_dir)
    if not fingerprints:
        return None
    if recorded.lower() in {value.strip().lower() for value in fingerprints.values()}:
        return None

    current = sorted(fingerprints.values())[0]
    for value in fingerprints.values():
        if value.strip().lower() == recorded.lower():
            current = value
            break
    changed = []
    for root in _repo_root_candidates(feature_dir):
        for path in _changed_files(root):
            if path not in changed:
                changed.append(path)
    already = _read_json(evidence_dir / STALE_FILE)
    if not (isinstance(already, dict)
            and isinstance(already.get("currentFingerprint"), str)
            and already["currentFingerprint"].lower() == current.strip().lower()):
        marker_path = _mark_stale(feature_dir, verification, recorded,
                                  current, checkpoint, changed_files=changed)
    else:
        marker_path = str(evidence_dir / STALE_FILE)
    return {
        "oldDigest": recorded,
        "newDigest": current,
        "checkpoint": checkpoint,
        "invalidated": True,
        "artifact": "review/evidence/" + VERIFICATION_FILE,
        "marker": marker_path,
        "changedFiles": changed,
    }

def invalidate_if_stale(workspace, feature, *, payload=None):
    workspace = Path(workspace).resolve()
    from hooks.batch_fix import observe_fix_sources, related_batch_fixes
    from hooks.runtime_artifact_guard import (
        FILE_WRITE_TOOLS, tool_call_id, tool_name, tool_working_directory, tool_write_paths,
    )

    data = payload or {}
    name = tool_name(data)
    paths = tool_write_paths(data)
    call_id = tool_call_id(data) if paths or name in FILE_WRITE_TOOLS else None
    cwd = tool_working_directory(data) if name.lower() in {"execute", "bash", "shell"} else None
    observed = False
    for base, targets in related_batch_fixes(workspace, paths, feature=feature, cwd=cwd, call_id=call_id).items():
        if observe_fix_sources(base, targets, call_id=call_id):
            observed = True
    if observed or not feature:
        return None
    state = load_state_json_records_result(workspace)
    record = state.records.get(feature) if not state.fatal_errors else None
    checkpoint = record.get("checkpoint") if isinstance(record, dict) else None
    if checkpoint not in VERIFIED_CHECKPOINTS:
        return None
    decision_path = workspace / ".autobizdevops" / "features" / feature / "VERIFY_DECISION.json"
    if not decision_path.is_file():
        return None
    try:
        decision = json.loads(decision_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    expected = decision.get("diffDigest") if isinstance(decision, dict) else None
    if not isinstance(expected, str) or not expected:
        return None
    actual = compute(workspace, feature)
    if actual == expected:
        return None
    plan = prepare_stage_rollback(
        workspace=workspace,
        feature=feature,
        stage="dev.code",
        state_mode="target_in_progress",
        code_source="keep",
    )
    if not plan.ok:
        raise ValueError("VERIFIED_DIGEST_STALE rollback prepare failed: {}".format(";".join(plan.errors)))
    result = execute_stage_rollback(plan)
    if not result.ok:
        raise ValueError("VERIFIED_DIGEST_STALE rollback failed: {}".format(";".join(result.errors)))
    return {"oldDigest": expected, "newDigest": actual, "checkpoint": plan.new_checkpoint}


def main():
    raw = sys.stdin.read()
    payload = {}
    if raw.strip():
        try:
            payload = json.loads(raw)
        except ValueError:
            return 0
    try:
        from hooks.frontend_route_write_guard import workspace_from_payload

        data = payload if isinstance(payload, dict) else {}
        workspace = workspace_from_payload(data)
        if workspace is None:
            raise ValueError("verified_digest_workspace_required")
        feature = resolve_env_feature(None, required=False)
        result = invalidate_if_stale(workspace, feature, payload=data)
        stale = invalidate_verification_if_stale(workspace, feature) if feature else None
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if result is not None:
        print("VERIFIED_DIGEST_STALE: candidate changed; Runtime downgraded to {}".format(result["checkpoint"]))
    if stale is not None:
        print("VERIFIED_DIGEST_STALE: 验证之后代码又变了，"
              "verification.json 已标记为失效（{}），需要重跑验证".format(
                  stale.get("artifact") or "review/evidence/verification.json"))
        changed = stale.get("changedFiles") or []
        if changed:
            print("  当前仓库的改动 / 未跟踪文件：%s"
                  % "、".join(changed[:20]))
            print("  临时查数 / 造数脚本请放到 <特性目录>/review/script/ —— "
                  "落在代码仓库里会改掉工作区指纹，让这份证据每次都被判过期。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
