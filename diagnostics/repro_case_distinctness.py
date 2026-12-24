# -*- coding: utf-8 -*-
"""**最小复现场景** —— 复刻 2026-12-24 那轮 e2e 的「8 条用例共用一屏」。

真跑两条命令：

1. ``python hooks/preflight_check.py --feature F-REPRO --finish``
   → 收工门禁里要出现新增的「逐用例差异化」问题；
2. ``python hooks/save_browser_script.py --feature F-REPRO``
   → 注册时要被新规则拦下（脚本体一模一样）。

产物写在临时目录，不进仓库。
"""

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CASES = []
EXPECTED = [u"整体获客表现较好", u"整体获客表现一般", u"整体获客表现不均衡",
            u"整体获客表现不及预期", u"整体获客表现较好", u"整体获客表现一般",
            u"整体获客表现不均衡", u"整体获客表现不及预期"]
for index, expected in enumerate(EXPECTED):
    CASES.append({
        "id": u"C%d" % (index + 1),
        "name": u"C%d 客群-排名分支" % (index + 1),
        "menu": u"支行推动与赋能 > 支行分析报告",
        "page": u"/CLDD/BranchIndexAna",
        "actions": [u"指标类型=客群", u"对比范围=同分组",
                    u"分行=深圳罗湖支行", u"点查询"],
        "expected": expected,
        "assertion": u"话术整句",
        "focus": u"话术区",
        "data": u"D%d" % (index + 1),
        "status": u"通过",
    })

SCRIPT = u'''import { test } from "@playwright/test";
// cmb-browser-panel-width: 1920
const 变量_支行 = "深圳罗湖支行"; // 变量-支行
const EVIDENCE_DIR = "D:/tmp/evidence";
test("本轮浏览器验证", async ({ page }) => {
  const fs = await import("node:fs");
  await page.setViewportSize({ width: 1920, height: 1080 });
  fs.mkdirSync(EVIDENCE_DIR + "/screenshots", { recursive: true });
  const cases = [];
  class UnverifiableError extends Error {
    constructor(message) { super(message); this.name = "UnverifiableError"; }
  }
  const waitDataReady = async () => {
    try { await page.waitForLoadState("networkidle", { timeout: 8000 }); } catch (e) {}
    try {
      await page.locator(".ant-spin-spinning, .ant-skeleton, .loading, .el-loading-mask")
        .first().waitFor({ state: "hidden", timeout: 8000 });
    } catch (e) {
      throw new UnverifiableError("截图前组件没渲染完（加载指示器仍在）：" +
        String(e && e.message ? e.message : e).slice(0, 200));
    }
  };
  const closeOverlays = async () => {
    await page.keyboard.press("Escape");
    const overlay = page.locator(
      ".ant-picker-dropdown:visible, .ant-select-dropdown:visible, .ant-modal-wrap:visible");
    try {
      await expect(overlay).toHaveCount(0, { timeout: 5000 });
    } catch (e) {
      await page.keyboard.press("Escape");
      try {
        await expect(overlay).toHaveCount(0, { timeout: 5000 });
      } catch (e2) {
        throw new UnverifiableError("浮层没收起：" +
          String(e2 && e2.message ? e2.message : e2).slice(0, 200));
      }
    }
  };
  const assertLoginState = async () => {
    const wall = page.locator(
      "text=/无权限|没有权限|未登录|请先登录|登录失效/").first();
    if (await wall.isVisible().catch(() => false)) {
      throw new UnverifiableError("回放上下文没有登录态，页面被重定向到无权限页：" + page.url());
    }
    if (/\\/404(\\?|$)/.test(page.url())) {
      throw new UnverifiableError("回放被重定向到 404：" + page.url());
    }
  };
  const scrollToFocus = async (focus) => {
    if (!focus) return;
    const target = page.getByText(focus, { exact: false }).first();
    try {
      await target.scrollIntoViewIfNeeded({ timeout: 5000 });
    } catch (e) {}
    await expect(target).toBeVisible({ timeout: 10000 });
  };
  const run = async (name, pagePath, shot, fn, countRows, focus) => {
    let status = "通过";
    let reason = "";
    let dataRows = null;
    let readyEvidence = { ready: false, overlayClosed: false, focusReached: false };
    try {
      await fn();
    } catch (e) {
      reason = String(e && e.message ? e.message : e).slice(0, 300);
      status = (e instanceof UnverifiableError) ? "无法判定" : "未通过";
    }
    if (status === "未通过") {
      try {
        await assertLoginState();
      } catch (e2) {
        status = "无法判定";
        reason = String(e2 && e2.message ? e2.message : e2).slice(0, 300);
      }
    }
    if (status === "通过") {
      try {
        await waitDataReady();
        readyEvidence.ready = true;
        await closeOverlays();
        readyEvidence.overlayClosed = true;
        await scrollToFocus(focus);
        readyEvidence.focusReached = !!focus;
      } catch (e) {
        status = "无法判定";
        reason = String(e && e.message ? e.message : e).slice(0, 300);
      }
    }
    if (status === "通过") {
      dataRows = countRows ? await countRows() : null;
    } else {
      dataRows = 0;
    }
    cases.push({ name, status, page: pagePath, shot, dataRows, readyEvidence, reason });
    try { await page.screenshot({ path: EVIDENCE_DIR + "/" + shot, fullPage: true }); } catch (e) {}
  };
''' + u"".join(
    u'  await run("C%d 客群-排名分支", "/CLDD/BranchIndexAna", "screenshots/c%d.png", async () => {\n'
    u'    await page.goto("http://localhost:8000/CLDD/BranchIndexAna", { waitUntil: "domcontentloaded", timeout: 15000 });\n'
    u'    await expect(page.getByText("整体获客表现较好")).toHaveText("整体获客表现较好");\n'
    u'  }, async () => (await page.getByRole("row").count()) - 1, "话术区");\n' % (index + 1, index + 1)
    for index in range(8)
) + u'''  const passed = cases.filter(c => c.status === "通过").length;
  fs.writeFileSync(EVIDENCE_DIR + "/browser-test.json",
    JSON.stringify({ total: cases.length, passed, failed: 0, skipped: 0, blocked: 0, cases }, null, 2));
});
'''


def write(path, text):
    folder = os.path.dirname(path)
    if folder and not os.path.isdir(folder):
        os.makedirs(folder)
    handle = io.open(path, "w", encoding="utf-8")
    try:
        handle.write(text)
    finally:
        handle.close()


def write_json(path, payload):
    write(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def run(argv, cwd):
    process = subprocess.Popen(argv, cwd=cwd, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT)
    out, _ = process.communicate()
    return process.returncode, out.decode("utf-8", "replace")


def build_corrected():
    """**改对之后的样子** —— 每条用例自己的支行入参 + 自己的断言。"""
    branches = [u"深圳罗湖支行", u"深圳愉康支行", u"深圳科苑支行", u"深圳福田支行",
                u"深圳南山支行", u"深圳宝安支行", u"深圳龙岗支行", u"深圳光明支行"]
    cases = []
    for index, expected in enumerate(EXPECTED):
        cases.append({
            "id": u"C%d" % (index + 1),
            "name": u"C%d 客群-排名分支" % (index + 1),
            "menu": u"支行推动与赋能 > 支行分析报告",
            "page": u"/CLDD/BranchIndexAna",
            "actions": [u"指标类型=客群", u"对比范围=同综支",
                        u"分行=" + branches[index], u"点查询"],
            "expected": expected,
            "assertion": u"话术整句",
            "focus": u"话术区",
            "data": u"D%d" % (index + 1),
            "status": u"通过",
        })
    script = u'''import { test } from "@playwright/test";
// cmb-browser-panel-width: 1920
const EVIDENCE_DIR = "D:/tmp/evidence";
test("本轮浏览器验证", async ({ page }) => {
  const fs = await import("node:fs");
  await page.setViewportSize({ width: 1920, height: 1080 });
  const cases = [];
  class UnverifiableError extends Error {
    constructor(message) { super(message); this.name = "UnverifiableError"; }
  }
  const waitDataReady = async () => {
    try { await page.waitForLoadState("networkidle", { timeout: 8000 }); } catch (e) {}
    try {
      await page.locator(".ant-spin-spinning, .ant-skeleton, .loading, .el-loading-mask")
        .first().waitFor({ state: "hidden", timeout: 8000 });
    } catch (e) {
      throw new UnverifiableError("截图前组件没渲染完：" +
        String(e && e.message ? e.message : e).slice(0, 200));
    }
  };
  const closeOverlays = async () => {
    await page.keyboard.press("Escape");
    const overlay = page.locator(
      ".ant-picker-dropdown:visible, .ant-select-dropdown:visible, .ant-modal-wrap:visible");
    try {
      await expect(overlay).toHaveCount(0, { timeout: 5000 });
    } catch (e) {
      throw new UnverifiableError("浮层没收起");
    }
  };
  const assertLoginState = async () => {
    const wall = page.locator(
      "text=/无权限|没有权限|未登录|请先登录|登录失效/").first();
    if (await wall.isVisible().catch(() => false)) {
      throw new UnverifiableError("回放上下文没有登录态：" + page.url());
    }
  };
  const scrollToFocus = async (focus) => {
    if (!focus) return;
    const target = page.getByText(focus, { exact: false }).first();
    try {
      await target.scrollIntoViewIfNeeded({ timeout: 5000 });
    } catch (e) {}
    await expect(target).toBeVisible({ timeout: 10000 });
  };
  const run = async (name, pagePath, shot, fn, countRows, focus) => {
    let status = "通过";
    let reason = "";
    let dataRows = null;
    let readyEvidence = { ready: false, overlayClosed: false, focusReached: false };
    try {
      await fn();
    } catch (e) {
      reason = String(e && e.message ? e.message : e).slice(0, 300);
      status = (e instanceof UnverifiableError) ? "无法判定" : "未通过";
    }
    if (status === "通过") {
      try {
        await waitDataReady();
        readyEvidence.ready = true;
        await closeOverlays();
        readyEvidence.overlayClosed = true;
        await scrollToFocus(focus);
        readyEvidence.focusReached = !!focus;
      } catch (e) {
        status = "无法判定";
        reason = String(e && e.message ? e.message : e).slice(0, 300);
      }
    }
    dataRows = status === "通过" && countRows ? await countRows() : 0;
    cases.push({ name, status, page: pagePath, shot, dataRows, readyEvidence, reason });
    try { await page.screenshot({ path: EVIDENCE_DIR + "/" + shot, fullPage: true }); } catch (e) {}
  };
''' + u"".join(
    u'  await run("C%d 客群-排名分支", "/CLDD/BranchIndexAna", "screenshots/c%d.png", async () => {\n'
    u'    await page.goto("http://localhost:8000/CLDD/BranchIndexAna", { waitUntil: "domcontentloaded", timeout: 15000 });\n'
    u'    await page.getByLabel("支行").selectOption("%s");\n'
    u'    await page.getByRole("button", { name: "查询" }).click();\n'
    u'    await expect(page.getByText("%s")).toHaveText("%s");\n'
    u'  }, async () => (await page.getByRole("row").count()) - 1, "话术区");\n'
    % (index + 1, index + 1, branches[index], expected, expected)
    for index, expected in enumerate(EXPECTED)
) + u'''  const passed = cases.filter(c => c.status === "通过").length;
  fs.writeFileSync(EVIDENCE_DIR + "/browser-test.json",
    JSON.stringify({ total: cases.length, passed, failed: 0, skipped: 0, blocked: 0, cases }, null, 2));
});
'''
    return cases, script


def scenario(root, feature, cases, script, title):
    feature_dir = os.path.join(root, ".autobizdevops", "features", feature)
    review = os.path.join(feature_dir, "review")
    write_json(os.path.join(review, "test-targets.json"),
               {"browser": {"enabled": True},
                "frontend": {"path": "D:/tmp/frontend"}})
    write_json(os.path.join(review, "browser-cases.json"), {"cases": cases})
    write_json(os.path.join(review, "evidence", "browser-mode.json"),
               {"mode": "script", "recordingTools": True,
                "probe": "调用 inAppBrowser_list_recordings",
                "probeResult": "返回 3 条历史脚本"})
    write(os.path.join(review, "browser-script.spec.ts"), script)

    print("=" * 78)
    print(title)
    print("=" * 78)
    code, out = run([sys.executable, os.path.join(PLUGIN_ROOT, "hooks",
                                                  "preflight_check.py"),
                     "--feature", feature, "--project-dir", root,
                     "--finish"], PLUGIN_ROOT)
    hits = [line for line in out.splitlines()
            if u"只可能产出" in line or u"内容完全一样" in line
            or u"同一批文本" in line]
    print("① 收工门禁：退出码 %s；新检查命中 %d 处（期望 0）"
          % (code, len(hits)))
    for line in hits[:3]:
        print("  " + line.strip()[:180])

    code, out = run([sys.executable, os.path.join(PLUGIN_ROOT, "hooks",
                                                  "save_browser_script.py"),
                     "--feature", feature, "--project-dir", root],
                    PLUGIN_ROOT)
    try:
        payload = json.loads(out)
    except Exception:
        payload = {}
    problems = payload.get("problems") or []
    mine = [item for item in problems
            if u"内容完全一样" in item or u"同一批文本" in item]
    print("② 注册时：退出码 %s；新规则命中 %d 处（期望 0）"
          % (code, len(mine)))
    for item in mine[:3]:
        print("  - " + item.replace("\n", " ")[:180])
    if not mine and problems:
        print("   （其他既有规则的问题：%d 条，与本次改动无关）" % len(problems))
    print()


def main():
    root = tempfile.mkdtemp(prefix="autodev-repro-")
    try:
        scenario(root, "F-REPRO", CASES, SCRIPT,
                 "场景一：8 条用例共用同一组入参 + 脚本内容一模一样（复刻现场）")
        corrected_cases, corrected_script = build_corrected()
        scenario(root, "F-REPRO-OK", corrected_cases, corrected_script,
                 "场景二：每条用例自己的支行入参 + 自己的断言（改对之后）")
    finally:
        shutil.rmtree(root, True)


if __name__ == "__main__":
    main()
