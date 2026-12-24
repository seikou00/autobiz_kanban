# -*- coding: utf-8 -*-
"""**影响分析真跑冒烟** —— 造样例仓库、真跑脚本、看产物。

**盯的是最关键的一条**：**后端改了接口、前端一个文件都没改**，
也要能反查到前端受影响的那个页面（这正是「纯后端改动也要做端到端」的依据）。

跑法（插件根目录）::

    py -3 scripts/smoke_impact_analysis.py
"""

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "hooks", "impact_analysis.py")

JAVA = u"""package com.example.staff;

import org.springframework.web.bind.annotation.*;

@RestController
@RequestMapping("/staff")
public class StaffController {

    @PostMapping("/export")
    public Result export(@RequestBody Query q) {
        return null;
    }

    @GetMapping("/list")
    public Result list() {
        return null;
    }
}
"""

API_JS = u"""export function exportStaff() {
  return request.post("/staff/export", {});
}
"""

VIEW = u"""<template>
  <div>
    <el-button @click="onExport">导出</el-button>
    <el-table :data="rows"></el-table>
  </div>
</template>
<script>
import { exportStaff } from "@/api/staff";
export default {
  methods: {
    async onExport() {
      await exportStaff();
    }
  }
};
</script>
"""

ROUTER = u"""const routes = [
  { path: "/staff", component: Layout, children: [
    { path: "list", name: "StaffList", component: () => import("@/views/staff/list.vue"),
      meta: { title: "人员列表" } }
  ]}
];
export default routes;
"""


def write(path, text):
    directory = os.path.dirname(path)
    if not os.path.isdir(directory):
        os.makedirs(directory)
    handle = io.open(path, "w", encoding="utf-8")
    try:
        handle.write(text)
    finally:
        handle.close()


def git(repo, *args):
    subprocess.call(["git", "-C", repo] + list(args),
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def main():
    tmp = tempfile.mkdtemp(prefix="impact-verify-")
    backend = os.path.join(tmp, "backend")
    frontend = os.path.join(tmp, "frontend")
    project = os.path.join(tmp, "proj")
    feature = "F-1"
    feature_dir = os.path.join(project, ".autobizdevops", "features", feature)
    os.makedirs(os.path.join(feature_dir, "review"))

    write(os.path.join(backend, "src/main/java/com/example/staff/StaffController.java"), JAVA)
    write(os.path.join(frontend, "src/api/staff.js"), API_JS)
    write(os.path.join(frontend, "src/views/staff/list.vue"), VIEW)
    write(os.path.join(frontend, "src/router/index.js"), ROUTER)

    for repo in (backend, frontend):
        git(repo, "init")
        git(repo, "config", "user.email", "t@example.com")
        git(repo, "config", "user.name", "t")
        git(repo, "add", "-A")
        git(repo, "commit", "-m", "init")

    # 后端改一行 → 产生"本次改动"
    with io.open(os.path.join(backend, "src/main/java/com/example/staff/StaffController.java"),
                 "a", encoding="utf-8") as handle:
        handle.write(u"// tweak\n")

    targets = {
        "backend": {"path": backend, "launch": "java -jar", "baseUrl": "http://127.0.0.1:19999"},
        "frontend": {"path": frontend, "launch": "npm run dev", "baseUrl": "http://127.0.0.1:15173"},
        "browser": {"enabled": True},
    }
    write(os.path.join(feature_dir, "review", "test-targets.json"),
          json.dumps(targets, ensure_ascii=False))

    process = subprocess.Popen([sys.executable, SCRIPT, "--feature", feature,
                                "--project-dir", project],
                               cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out, err = process.communicate()
    print("--- stdout ---")
    print(out.decode("utf-8", "replace"))
    if err.strip():
        print("--- stderr ---")
        print(err.decode("utf-8", "replace"))

    path = os.path.join(feature_dir, "review", "impact-analysis.json")
    ok = os.path.isfile(path)
    print("--- 产物存在：%s ---" % ok)
    if ok:
        payload = json.load(io.open(path, encoding="utf-8"))
        print(json.dumps(payload, ensure_ascii=False, indent=2))

        apis = payload.get("backend", {}).get("changedApis") or []
        paths = [item.get("path") for item in apis]
        pages = payload.get("frontend", {}).get("affectedPages") or []
        page_paths = [item.get("page") for item in pages]

        checks = [
            (u"抓到 POST /staff/export", u"/staff/export" in paths and
             u"POST" in [item.get("method") for item in apis]),
            (u"抓到 GET /staff/list", u"/staff/list" in paths),
            (u"定位到前端页面 /staff/list", u"/staff/list" in page_paths),
            (u"候选页面 source=auto", all(item.get("source") == "auto" for item in pages) and bool(pages)),
            (u"候选页面的 apis 指回后端接口",
             any(u"/staff/export" in (item.get("apis") or []) for item in pages)),
        ]
        print("")
        good = True
        for name, passed in checks:
            print(u"[%s] %s" % (u"OK " if passed else u"!! ", name))
            good = good and passed
        shutil.rmtree(tmp, ignore_errors=True)
        return 0 if good else 1
    shutil.rmtree(tmp, ignore_errors=True)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
