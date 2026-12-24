# -*- coding: utf-8 -*-
"""**复现：节点重排后的两段编排** —— 准备阶段编译并起服务，测试阶段只跑单测。

复现的正是 2026-12-22 的编排调整：

1. ``run_test_pipeline.py --phase prepare`` —— 只编译 + 起服务，
   产出 ``review/evidence/compile.txt`` 与 ``review/processes.json``；
2. ``run_test_pipeline.py --phase test`` —— 只探针 + 定向单测，
   **不重新编译、不重新起服务**，而且**不会把准备阶段的 compile.txt 归档掉**。

跑法::

    python diagnostics/repro_node_reorder.py
"""

from __future__ import print_function

import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

RESULTS = []


def record(title, ok, detail=""):
    RESULTS.append((bool(ok), title, detail))
    print("%s  %s" % ("OK " if ok else "!! ", title))
    if detail:
        print("      | %s" % detail)


def write_json(path, payload):
    directory = os.path.dirname(path)
    if directory and not os.path.isdir(directory):
        os.makedirs(directory)
    with io.open(path, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, indent=2))


def free_port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def run(argv, cwd=None):
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            cwd=cwd)
    out, _ = proc.communicate()
    text = out.decode("utf-8", "replace")
    return proc.returncode, text


def main():
    workspace = tempfile.mkdtemp(prefix="kb_reorder_")
    project = os.path.join(workspace, "project")
    feature = os.path.join(project, ".autobizdevops", "features", "F1")
    backend = os.path.join(workspace, "backend")
    for path in (feature, backend):
        os.makedirs(path)

    # ── 假后端：一个编译脚本 + 一个常驻 HTTP 服务 ───────────────────────
    port = free_port()
    with io.open(os.path.join(backend, "build.py"), "w", encoding="utf-8") as handle:
        handle.write("print('compiling...')\n")
    with io.open(os.path.join(backend, "serve.py"), "w", encoding="utf-8") as handle:
        handle.write(
            "import http.server\n"
            "class H(http.server.BaseHTTPRequestHandler):\n"
            "    def do_GET(self):\n"
            "        self.send_response(200)\n"
            "        self.end_headers()\n"
            "        self.wfile.write(b'ok')\n"
            "    def log_message(self, *a):\n"
            "        pass\n"
            "http.server.HTTPServer(('127.0.0.1', %d), H).serve_forever()\n" % port)

    write_json(os.path.join(feature, "review", "test-targets.json"), {
        "backend": {
            "path": backend,
            "baseUrl": "http://127.0.0.1:%d" % port,
            "launch": "python serve.py",
            "build": "python build.py",
        },
        "browser": {"enabled": False},
    })
    write_json(os.path.join(feature, "review", "test-scope.json"), {
        "backend": {"repoRoot": backend, "changedFiles": []},
        "frontend": {"repoRoot": backend, "changedFiles": []},
    })
    # **一条只读探针用例** —— 探针节点要拿它去发那一条请求。
    write_json(os.path.join(feature, "review", "ab-cases.json"), {
        "cases": [{"name": "健康检查", "method": "GET", "path": "/health",
                   "probe": True, "readOnly": True}],
    })

    pipeline = os.path.join(ROOT, "hooks", "run_test_pipeline.py")
    evidence = os.path.join(feature, "review", "evidence")

    # ── 1）准备阶段：编译 + 起服务 ────────────────────────────────────
    code, out = run([sys.executable, pipeline, "--feature", "F1",
                     "--project-dir", project, "--phase", "prepare",
                     "--budget", "300", "--segment-seconds", "120"])
    compile_path = os.path.join(evidence, "compile.txt")
    processes_path = os.path.join(feature, "review", "processes.json")
    record("准备阶段退出码 0", code == 0, "退出码=%s\n%s" % (code, out[-600:]))
    record("准备阶段产出编译输出 compile.txt", os.path.isfile(compile_path),
           compile_path if os.path.isfile(compile_path) else "（没有）")
    record("准备阶段产出服务进程登记 processes.json",
           os.path.isfile(processes_path),
           processes_path if os.path.isfile(processes_path) else "（没有）")
    plan_path = os.path.join(evidence, "runtime-plan.json")
    if os.path.isfile(plan_path):
        with io.open(plan_path, "r", encoding="utf-8") as handle:
            plan = json.load(handle)
        kinds = [node.get("kind") for node in plan.get("nodes") or []]
        record("准备阶段的计划里只有编译与服务（没有单测/版本回归测试）",
               "test" not in kinds and "ab" not in kinds,
               "节点类型：%s" % ",".join(kinds))

    # ── 2）测试阶段：只跑单测，不重新编译、不重新起服务 ────────────────
    code, out = run([sys.executable, pipeline, "--feature", "F1",
                     "--project-dir", project, "--phase", "test", "--no-ab",
                     "--test-cmd", "python -c \"print('unit')\"",
                     "--budget", "300", "--segment-seconds", "120"])
    record("测试阶段跑完并落了单测证据", code in (0, 1),
           "退出码=%s（假后端没有 JUnit 报告，单测节点判「未验证」也算跑完）\n%s"
           % (code, out[-400:]))
    integration = os.path.join(evidence, "integration.json")
    record("测试阶段的探针打的是准备阶段起好的服务",
           os.path.isfile(integration),
           integration if os.path.isfile(integration) else "（没有探针证据）")
    record("测试阶段没有把准备阶段的 compile.txt 归档掉",
           os.path.isfile(compile_path),
           "（compile.txt 不见了 —— 归档名单把别的节点的产物搬走了）")
    if os.path.isfile(plan_path):
        with io.open(plan_path, "r", encoding="utf-8") as handle:
            plan = json.load(handle)
        kinds = [node.get("kind") for node in plan.get("nodes") or []]
        record("测试阶段的计划里没有编译与服务节点（复用准备阶段起好的服务）",
               "build" not in kinds and "service" not in kinds,
               "节点类型：%s" % ",".join(kinds))
        record("测试阶段的计划里有单测节点", "test" in kinds,
               "节点类型：%s" % ",".join(kinds))

    # ── 3）收尾：停掉假服务 ───────────────────────────────────────────
    run([sys.executable, os.path.join(ROOT, "hooks", "stop_services.py"),
         "--feature", "F1", "--project-dir", project, "--force"])
    shutil.rmtree(workspace, ignore_errors=True)

    failed = [item for item in RESULTS if not item[0]]
    print("\n复现结果：%d/%d 符合预期" % (len(RESULTS) - len(failed), len(RESULTS)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
