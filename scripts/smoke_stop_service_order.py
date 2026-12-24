# -*- coding: utf-8 -*-
"""**停服务时机的真跑冒烟** —— 直接跑 stop_services.py，看它到底停不停。

场景：

1. 收工检查没跑过 → **不停**，输出给出正确顺序；
2. 收工检查有错 → **不停**；
3. 收工检查过了 → **停**（用一个假进程占位，验证登记被改成 stopped）；
4. ``--force`` → 无条件停（逃生门）。

跑法（插件根目录）::

    py -3 scripts/smoke_stop_service_order.py
"""

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOK = os.path.join(ROOT, "hooks", "stop_services.py")
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

PASSED = []
CHILD = None


def write_json(path, payload):
    directory = os.path.dirname(path)
    if directory and not os.path.isdir(directory):
        os.makedirs(directory)
    handle = io.open(path, "w", encoding="utf-8")
    try:
        handle.write(json.dumps(payload, ensure_ascii=False))
    finally:
        handle.close()


def report(name, ok, detail=""):
    PASSED.append(ok)
    print("%s %s" % ("OK " if ok else "!! ", name))
    if detail:
        for line in detail.splitlines()[:6]:
            print("      | %s" % line)


def write_state(project_dir, feature, checkpoint):
    """流程状态 —— 决定「测试阶段算不算跑完」。"""
    write_json(os.path.join(project_dir, ".autobizdevops", "state.json"),
               {"schemaVersion": 1, "pluginId": "autodev-planning-kanban",
                "features": {feature: {"feature": feature, "owner": "-",
                                       "iteration": "-", "checkpoint": checkpoint,
                                       "stage": "测试中"}}})


def make_feature(feature_dir, feature):
    """登记一个**真实存活的子进程**当服务。

    **不能用本脚本自己的 pid** —— 停服务是真杀进程，登记成自己就等于
    把自己杀了（第一版就是这么写的，脚本静默退出）。
    """
    global CHILD
    if CHILD is None or CHILD.poll() is not None:
        CHILD = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(600)"])
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    write_json(os.path.join(feature_dir, "review", "processes.json"),
               {"schemaVersion": 1,
                "services": [{"name": "backend", "status": "running",
                              "pid": CHILD.pid, "startedAt": now,
                              "lastUsedAt": now,
                              "waitUrl": "http://127.0.0.1:19999/health"}]})


def run_hook(project_dir, feature, extra=()):
    process = subprocess.Popen(
        [sys.executable, HOOK, "--feature", feature,
         "--project-dir", project_dir] + list(extra),
        cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out, err = process.communicate()
    return (out.decode("utf-8", "replace"), err.decode("utf-8", "replace"),
            process.returncode)


def status_of(feature_dir):
    path = os.path.join(feature_dir, "review", "processes.json")
    try:
        with io.open(path, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except Exception:
        return ""
    services = payload.get("services") or []
    return services[0].get("status") if services else ""


def main():
    project_dir = tempfile.mkdtemp(prefix="stop-order-")
    feature = "F-stop"
    feature_dir = os.path.join(project_dir, ".autobizdevops", "features", feature)
    os.makedirs(feature_dir)
    try:
        # **测试阶段还没跑完** → 服务本来就该留着（既有行为）。
        write_state(project_dir, feature, "test_in_progress")
        make_feature(feature_dir, feature)

        # ── 1. 收工检查没跑过 → 不停 ────────────────────────────────
        out, err, code = run_hook(project_dir, feature)
        report(u"收工检查没跑过 → 不停服务", status_of(feature_dir) == "running",
               (out + err).strip())
        report(u"收工检查没跑过 → 输出给出正确顺序",
               u"preflight_check.py --finish" in (out + err),
               u"（提示里要有收工检查这一步）")

        # ── 2. 收工检查有错 → 不停（此时测试阶段已完成）─────────────
        write_state(project_dir, feature, "test_done")
        from board_core.review import finishgate
        finishgate.write_marker(feature_dir, feature=feature, error_count=3)
        out, err, code = run_hook(project_dir, feature)
        report(u"收工检查还有错 → 不停服务", status_of(feature_dir) == "running",
               (out + err).strip())

        # ── 3. 收工检查过了 → 停 ────────────────────────────────────
        finishgate.write_marker(feature_dir, feature=feature, error_count=0)
        out, err, code = run_hook(project_dir, feature)
        report(u"收工检查过了 → 停服务", status_of(feature_dir) == "stopped",
               (out + err).strip())

        # ── 4. --force 是逃生门 ─────────────────────────────────────
        make_feature(feature_dir, feature)
        out, err, code = run_hook(project_dir, feature, ["--force"])
        report(u"--force → 无条件停（逃生门）", status_of(feature_dir) == "stopped",
               (out + err).strip())
    finally:
        shutil.rmtree(project_dir, ignore_errors=True)
        if CHILD is not None and CHILD.poll() is None:
            CHILD.kill()
            try:
                CHILD.wait(timeout=5)
            except Exception:
                pass
    print("")
    print(u"复现结果：%d/%d 符合预期"
          % (sum(1 for item in PASSED if item), len(PASSED)))
    return 0 if all(PASSED) else 1


if __name__ == "__main__":
    raise SystemExit(main())
