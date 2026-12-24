# -*- coding: utf-8 -*-
"""轻量 DAG 调度器：按依赖与资源容量执行 test 节点任务。"""

import concurrent.futures
import threading
import time


TERMINAL_STATUSES = ("succeeded", "failed", "blocked", "skipped")


class PlanError(ValueError):
    pass


def _positive_number(value, label):
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise PlanError("%s 必须是数字" % label)
    if number <= 0:
        raise PlanError("%s 必须大于 0" % label)
    return number


def validate_plan(plan):
    if not isinstance(plan, dict):
        raise PlanError("runtime plan 必须是对象")
    if plan.get("schemaVersion") != 1:
        raise PlanError("runtime plan schemaVersion 必须为 1")
    nodes = plan.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        raise PlanError("runtime plan.nodes 必须是非空列表")
    if plan.get("budgetSeconds") is not None:
        _positive_number(plan.get("budgetSeconds"), "budgetSeconds")

    resources = plan.get("resources") or {}
    if not isinstance(resources, dict):
        raise PlanError("runtime plan.resources 必须是对象")
    capacities = {}
    for name, capacity in resources.items():
        if not isinstance(name, str) or not name.strip():
            raise PlanError("resource 名称不能为空")
        capacities[name.strip()] = int(_positive_number(capacity, "resource capacity"))

    by_id = {}
    order = []
    for index, node in enumerate(nodes):
        if not isinstance(node, dict):
            raise PlanError("nodes[%d] 必须是对象" % index)
        node_id = node.get("id")
        if not isinstance(node_id, str) or not node_id.strip():
            raise PlanError("nodes[%d].id 不能为空" % index)
        node_id = node_id.strip()
        if node_id in by_id:
            raise PlanError("节点 id 重复：%s" % node_id)
        if not isinstance(node.get("kind"), str) or not node.get("kind").strip():
            raise PlanError("节点 %s 缺少 kind" % node_id)
        depends = node.get("dependsOn") or []
        if not isinstance(depends, list) or any(not isinstance(item, str) for item in depends):
            raise PlanError("节点 %s 的 dependsOn 必须是字符串列表" % node_id)
        if len(set(depends)) != len(depends):
            raise PlanError("节点 %s 的 dependsOn 有重复项" % node_id)
        resource = node.get("resource") or "_default"
        if not isinstance(resource, str) or not resource.strip():
            raise PlanError("节点 %s 的 resource 非法" % node_id)
        resource = resource.strip()
        if resource != "_default" and resource not in capacities:
            capacities[resource] = 1
        if node.get("timeoutSeconds") is not None:
            _positive_number(node.get("timeoutSeconds"), "节点 %s timeoutSeconds" % node_id)
        by_id[node_id] = node
        order.append(node_id)

    for node_id in order:
        for dependency in by_id[node_id].get("dependsOn") or []:
            if dependency not in by_id:
                raise PlanError("节点 %s 依赖不存在的节点 %s" % (node_id, dependency))
            if dependency == node_id:
                raise PlanError("节点 %s 不能依赖自己" % node_id)

    resolved = set()
    remaining = set(order)
    while remaining:
        ready = [node_id for node_id in order
                 if node_id in remaining
                 and set(by_id[node_id].get("dependsOn") or []) <= resolved]
        if not ready:
            raise PlanError("runtime plan 存在循环依赖")
        resolved.update(ready)
        remaining.difference_update(ready)

    if "_default" not in capacities:
        capacities["_default"] = max(1, len(nodes))
    return by_id, order, capacities


def _emit(callback, event):
    if callback is None:
        return
    try:
        callback(event)
    except Exception:
        pass


def _normalize_result(raw):
    if not isinstance(raw, dict):
        raw = {"ok": False, "reason": "runner 返回了非对象结果"}
    # **blocked 优先于 skipped** —— 「本轮没跑成、原因是环境/编排」
    # （典型：被测项目不在本机）与「预算用尽主动跳过」是两回事，
    # 证据里要能区分：前者写 blockedBy 的豁免依据，后者写预算。
    if raw.get("blocked"):
        status = "blocked"
    elif raw.get("skipped"):
        status = "skipped"
    elif raw.get("ok") is False or raw.get("exitCode") not in (None, 0):
        status = "failed"
    else:
        status = "succeeded"
    return status, raw


def run_plan(plan, runner, on_event=None):
    """执行计划；runner 必须自行执行超时与进程清理。"""
    by_id, order, capacities = validate_plan(plan)
    started = time.time()
    budget = plan.get("budgetSeconds")
    deadline = started + float(budget) if budget else None
    defer_if_not_fit = bool((plan.get("options") or {}).get("deferIfNotFit"))
    deferred = False
    budget_exceeded = False
    states = {node_id: "pending" for node_id in order}
    records = {}
    started_at = {}
    running = {}
    workers = max(1, sum(capacities.values()))

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        while any(status not in TERMINAL_STATUSES for status in states.values()):
            progressed = False
            for node_id in order:
                if states[node_id] != "pending":
                    continue
                dependencies = by_id[node_id].get("dependsOn") or []
                bad = [dep for dep in dependencies
                       if states.get(dep) in ("failed", "blocked", "skipped")]
                if bad:
                    states[node_id] = "blocked"
                    records[node_id] = {
                        "ok": False,
                        "reason": "依赖节点未成功：%s" % "、".join(bad),
                    }
                    _emit(on_event, {"event": "node.blocked", "id": node_id,
                                     "reason": records[node_id]["reason"]})
                    progressed = True

            if deadline is not None and time.time() >= deadline:
                budget_exceeded = True
                for node_id in order:
                    if states[node_id] == "pending":
                        states[node_id] = "skipped"
                        records[node_id] = {
                            "ok": False,
                            "skipped": True,
                            "reason": "超出本轮自动执行预算",
                        }
                        _emit(on_event, {"event": "node.skipped", "id": node_id,
                                         "reason": records[node_id]["reason"]})
                        progressed = True

            used = {}
            for future, node_id in running.items():
                resource = by_id[node_id].get("resource") or "_default"
                used[resource] = used.get(resource, 0) + 1

            for node_id in order:
                if states[node_id] != "pending":
                    continue
                dependencies = by_id[node_id].get("dependsOn") or []
                if any(states.get(dep) != "succeeded" for dep in dependencies):
                    continue
                resource = by_id[node_id].get("resource") or "_default"
                if used.get(resource, 0) >= capacities.get(resource, 1):
                    continue
                timeout = by_id[node_id].get("timeoutSeconds")
                effective = float(timeout) if timeout else None
                if deadline is not None:
                    remaining = deadline - time.time()
                    if remaining <= 0:
                        continue
                    if defer_if_not_fit and effective and effective > remaining:
                        deferred = True
                        continue
                    effective = min(effective, remaining) if effective else remaining
                run_node = dict(by_id[node_id])
                run_node["effectiveTimeoutSeconds"] = effective
                _emit(on_event, {"event": "node.started", "id": node_id,
                                 "kind": run_node.get("kind")})
                future = pool.submit(runner, run_node)
                running[future] = node_id
                started_at[node_id] = time.time()
                states[node_id] = "running"
                used[resource] = used.get(resource, 0) + 1
                progressed = True

            if not running:
                if progressed:
                    continue
                if deferred:
                    break
                for node_id in order:
                    if states[node_id] == "pending":
                        states[node_id] = "blocked"
                        records[node_id] = {
                            "ok": False,
                            "reason": "没有可调度节点，依赖或资源状态无法满足",
                        }
                break

            done, _pending = concurrent.futures.wait(
                list(running.keys()), timeout=0.05,
                return_when=concurrent.futures.FIRST_COMPLETED)
            for future in done:
                node_id = running.pop(future)
                node_started = started_at.get(node_id, time.time())
                try:
                    raw = future.result()
                    status, result = _normalize_result(raw)
                    error = None
                except Exception as exc:
                    status = "failed"
                    result = {"ok": False, "reason": str(exc)}
                    error = str(exc)
                node_finished = time.time()
                if deadline is not None and node_finished > deadline:
                    budget_exceeded = True
                states[node_id] = status
                records[node_id] = dict(result)
                records[node_id].setdefault("startedAt", node_started)
                records[node_id].setdefault("endedAt", node_finished)
                records[node_id].setdefault(
                    "durationSeconds", max(0.0, node_finished - node_started))
                if error:
                    records[node_id]["error"] = error
                _emit(on_event, {"event": "node.finished", "id": node_id,
                                 "status": status, "result": records[node_id]})
                progressed = True

    finished = time.time()
    nodes = []
    for node_id in order:
        node = by_id[node_id]
        record = records.get(node_id) or {}
        nodes.append({
            "id": node_id,
            "kind": node.get("kind"),
            "resource": node.get("resource") or "_default",
            "dependsOn": list(node.get("dependsOn") or []),
            "status": states[node_id],
            "result": record,
        })
    counts = {status: sum(1 for item in nodes if item["status"] == status)
              for status in TERMINAL_STATUSES}
    paused = bool(deferred and not budget_exceeded and counts["failed"] == 0
                  and counts["blocked"] == 0 and counts["skipped"] == 0
                  and any(status == "pending" for status in states.values()))
    return {
        "schemaVersion": 1,
        "startedAt": started,
        "finishedAt": finished,
        "durationSeconds": max(0.0, finished - started),
        "counts": counts,
        "nodes": nodes,
        "budgetExceeded": budget_exceeded,
        "paused": paused,
        "outcome": "paused" if paused else (
            "budget_exceeded" if budget_exceeded else (
            "passed" if counts["failed"] == 0 and counts["blocked"] == 0
            and counts["skipped"] == 0 else "failed")),
        "ok": not paused and not budget_exceeded and counts["failed"] == 0
              and counts["blocked"] == 0 and counts["skipped"] == 0,
    }
