# -*- coding: utf-8 -*-
"""测试管道分段执行状态。"""

import hashlib
import io
import json
import os
import time

from . import safewrite

STATE_NAME = "runtime-state.json"


def state_path(feature_dir):
    return os.path.join(feature_dir, "review", "evidence", STATE_NAME)


def plan_hash(plan):
    payload = {key: value for key, value in plan.items() if key != "generatedAt"}
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load(feature_dir):
    try:
        with io.open(state_path(feature_dir), encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def create(feature, fingerprint):
    return {
        "schemaVersion": 1,
        "feature": feature,
        "planHash": fingerprint,
        "status": "running",
        "startedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "elapsedSeconds": 0.0,
        "segmentCount": 0,
        "completedNodes": {},
        "nodeResults": {},
    }


def save(feature_dir, payload):
    payload["updatedAt"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    safewrite.atomic_write_json(state_path(feature_dir), payload)
    return payload


def record_result(payload, node_id, status, result):
    result = dict(result or {})
    result["status"] = status
    if status == "succeeded":
        payload.setdefault("completedNodes", {})[node_id] = result
    # **失败 / 阻塞的节点也要留痕** —— 合并编译证据时若只统计"成功的节点"，
    # 编译失败的节点会被悄悄丢掉，剩下的节点一成功就把整体报成通过。
    payload.setdefault("nodeResults", {})[node_id] = result
    return result
