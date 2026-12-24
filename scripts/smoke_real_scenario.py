# -*- coding: utf-8 -*-
"""**真实场景验收** —— 三项改动的端到端核对。

不跑夹具、不看单测结果 —— **造一个真 git 仓库、真改代码、真跑一次检视**，
然后把报告里的口径逐条核对。

要验的三件事：

1. **证据索引** —— 磁盘上真实存在的产物文件，报告里能点开；
2. **「未检出 / 未覆盖」口径** —— CH 08/09 与 6.2 规则表**逐条一致**；
3. **截图版本一致性** —— 截图 git head 与当前 HEAD 不一致时，
   报告把该场景标成「可能已失效」。

跑法::

    python scripts/smoke_real_scenario.py
"""

import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOKS_DIR = os.path.join(PLUGIN_ROOT, "hooks")
for _path in (PLUGIN_ROOT, HOOKS_DIR):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import run_review  # noqa: E402

FEATURE = "F-REAL"


def _write_text(path, text):
    folder = os.path.dirname(path)
    if folder and not os.path.isdir(folder):
        os.makedirs(folder)
    handle = io.open(path, "w", encoding="utf-8")
    try:
        handle.write(text)
    finally:
        handle.close()


def _write_json(path, payload):
    _write_text(path, json.dumps(payload, ensure_ascii=False, indent=2))


def _git(repo, args):
    subprocess.check_call(["git"] + args, cwd=repo,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


def _git_out(repo, args):
    return subprocess.check_output(["git"] + args, cwd=repo).decode("utf-8").strip()


def _make_repo(root):
    """一个**真实**的 Java 项目 —— 规则要真的能扫到东西。"""
    repo = os.path.join(root, "repo")
    src = os.path.join(repo, "src", "main", "java", "com", "demo")
    os.makedirs(src)
    controller = os.path.join(src, "PersonController.java")
    _write_text(controller,
                u"package com.demo;\n"
                u"public class PersonController {\n"
                u"    public String list(int pageNo, int pageSize) {\n"
                u"        return \"page=\" + pageNo;\n"
                u"    }\n"
                u"}\n")
    _git(repo, ["init", "-q"])
    _git(repo, ["add", "-A"])
    _git(repo, ["-c", "user.email=a@b.c", "-c", "user.name=t", "commit", "-qm", "init"])
    # **本次改动** —— 加一个明显有问题的写法，让规则能命中。
    _write_text(controller,
                u"package com.demo;\n"
                u"public class PersonController {\n"
                u"    public String list(int pageNo, int pageSize) {\n"
                u"        String name = getName();\n"
                u"        if (name == \"admin\") { return \"admin\"; }\n"
                u"        return \"page=\" + pageNo;\n"
                u"    }\n"
                u"    private String getName() { return \"x\"; }\n"
                u"}\n")
    return repo


def main():
    root = tempfile.mkdtemp()
    failures = []

    def check(label, ok, extra=""):
        print("  %s %s%s" % ("[OK]" if ok else "[!!]", label,
                             ("  —— " + extra) if extra else ""))
        if not ok:
            failures.append(label)

    try:
        repo = _make_repo(root)
        project_dir = os.path.join(root, "proj")
        feature_dir = os.path.join(project_dir, ".autobizdevops", "features", FEATURE)
        os.makedirs(feature_dir)

        _write_text(os.path.join(feature_dir, "PRD.md"),
                    u"# 需求：人员分页\n\n## 功能清单\n\n"
                    u"| 类型 | 功能名称 | 功能描述 |\n| --- | --- | --- |\n"
                    u"| 新增 | 人员分页 | 分页查人 |\n\n"
                    u"### 功能详情\n\n##### FR1: 人员分页\n\n"
                    u"###### 功能概述\n\n> 分页查人。\n\n"
                    u"###### 验收标准\n\n- 传入页码与页大小能正确分页\n")

        # **真实的产物文件** —— 磁盘上真的有。
        _write_text(os.path.join(feature_dir, "UNIT_TEST_REPORT.md"),
                    u"# 单元测试报告\n\n- 用例 3，通过 3\n")
        _write_text(os.path.join(feature_dir, "E2E_REPORT.md"),
                    u"# E2E 测试报告\n\n- 用例 1，通过 1\n")
        _write_text(os.path.join(feature_dir, "build.log"), u"[INFO] BUILD SUCCESS\n")
        _write_text(os.path.join(feature_dir, "coverage-report.md"), u"- 行覆盖率 87%\n")
        _write_text(os.path.join(feature_dir, "hooks.ndjson"),
                    u'{"event":"state","at":"2026-12-01T10:00:00"}\n')

        _write_json(os.path.join(project_dir, ".autobizdevops", "state.json"),
                    {"schemaVersion": 1, "pluginId": "autodev-planning-kanban",
                     "features": {FEATURE: {"checkpoint": "code_done"}}})

        # ── 真跑一次检视 ────────────────────────────────────────────────
        print("① 跑一次真实检视")
        code = run_review.main(["--feature", FEATURE, "--project-dir", project_dir,
                                 "--repo", repo])
        print("   run_review 退出码：%s" % code)
        review_json = os.path.join(feature_dir, "review", "review.json")
        check("生成了 review/review.json", os.path.isfile(review_json))
        if not os.path.isfile(review_json):
            raise SystemExit("检视没产出结果，后面的核对做不了")
        payload = json.load(io.open(review_json, encoding="utf-8"))
        results = payload.get("results") or []
        check("检视结果里有规则台账", len(results) > 0, "%d 条规则" % len(results))
        ran_rules = [item.get("ruleId") for item in results
                     if isinstance(item, dict)]
        print("   跑过的规则：%s" % "、".join(str(x) for x in ran_rules))

        html_path = os.path.join(feature_dir, "review.html")
        check("生成了报告页", os.path.isfile(html_path))
        html = io.open(html_path, encoding="utf-8").read()

        # ── ② 证据索引 ─────────────────────────────────────────────────
        print("② 证据索引（11.3）")
        for target in ("UNIT_TEST_REPORT.md", "E2E_REPORT.md", "build.log",
                       "coverage-report.md", "hooks.ndjson"):
            pattern = (r'<strong>%s</strong><span class="evidence-sub">' % re.escape(target))
            block = re.search(pattern, html)
            check("%s 在索引里且可点开" % target,
                  bool(block) and ('href="%s"' % target) in html[block.start():block.start() + 600])

        # ── ③ CH 08/09 与 6.2 逐条一致 ─────────────────────────────────
        print("③ CH 08 / CH 09 与 6.2 规则表逐条一致")
        # 6.2 表里每条规则的状态
        i = html.find('未验证原因')
        table = ""
        if i > 0:
            start = html.rfind('<table', 0, i)
            end = html.find('</table>', i)
            table = html[start:end]
        rows = re.findall(r'(?s)<tr[^>]*>(.*?)</tr>', table)
        rule_states = {}
        for row in rows[1:]:
            cells = [re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', '', c)).strip()
                     for c in re.findall(r'(?s)<t[dh][^>]*>(.*?)</t[dh]>', row)]
            if len(cells) >= 3:
                rule_name = cells[0]
                rule_id = ""
                m = re.search(r'·\s*([a-z0-9\-]+)\s*$', rule_name)
                if m:
                    rule_id = m.group(1)
                reason = cells[5] if len(cells) >= 6 else ""
                rule_states[rule_name] = (rule_id, reason)

        notrun = [k for k, v in rule_states.items()
                  if '没有这条规则的执行记录' in v[1]]
        print("   6.2 里「执行记录缺失」的规则：%d 条" % len(notrun))

        # **CH 08 / CH 09 里的每条小节** —— 看它是「未检出」还是「未覆盖」
        sections = {}
        for cid, title in (("ch-08", "并发与性能"), ("ch-09", "安全性")):
            j = html.find('id="%s"' % cid)
            k = html.find('<section', j + 10)
            seg = html[j:k if k > 0 else len(html)]
            txt = re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', seg))
            sections[cid] = txt

        all_txt = " ".join(sections.values())
        n_detect = len(re.findall(r'本轮未检出', all_txt))
        n_cover = len(re.findall(r'本轮未覆盖', all_txt))
        print("   CH 08/09：「未检出」%d 处，「未覆盖」%d 处" % (n_detect, n_cover))
        check("既有「未检出」也有「未覆盖」（口径分流生效）",
              n_detect > 0 and n_cover > 0,
              "未检出=%d 未覆盖=%d" % (n_detect, n_cover))

        # **逐条核对** —— 6.2 说没跑的，CH 08/09 不能写成「未检出」
        mismatch = []
        for name, (rule_id, reason) in rule_states.items():
            if '没有这条规则的执行记录' not in reason:
                continue
            # 找到这条规则对应的小节标题
            for cid, txt in sections.items():
                if rule_id and rule_id in html:
                    pass
        # **更直接的核对** —— CH 08/09 里凡是写「未检出」的，
        # 对应规则在 6.2 里必须有执行记录。
        ran_ids = set()
        for name, (rule_id, reason) in rule_states.items():
            if '没有这条规则的执行记录' not in reason:
                ran_ids.add(rule_id)
        for cid, txt in sections.items():
            for m in re.finditer(r'([^\s：]{2,20})：本轮未检出', txt):
                title = m.group(1)
                # 找到这个小节用的是哪些规则
                check_needed = True
                # **按规则 id 反查**：正文小节与 6.2 的规则 id 对齐
                for rule_id in ran_ids:
                    if rule_id and rule_id in txt:
                        check_needed = False
                # **换个更稳的核对**：6.2 里「执行记录缺失」的规则 id
                # 不该出现在 CH 08/09 的「未检出」小节里
                notrun_ids = set(rid for rid, rs in rule_states.items()
                                 if '没有这条规则的执行记录' in rs[1])
                for rid in notrun_ids:
                    if rid and rid in txt and "本轮未检出" in txt:
                        mismatch.append((cid, title, rid))
        check("6.2 里没跑的规则没有在 CH 08/09 被写成「未检出」",
              not mismatch, str(mismatch[:3]))

        # ── ④ 截图版本一致性 ───────────────────────────────────────────
        print("④ 截图证据的版本一致性")
        head_before = _git_out(repo, ["rev-parse", "HEAD"])
        # **宿主写浏览器产物** —— 记下拍摄时的 git head
        _write_json(os.path.join(feature_dir, "review", "evidence",
                                 "browser-test.json"), {
            "gitHead": head_before,
            "capturedAt": "2026-12-01T10:00:00",
            "cases": [{"name": "人员分页查询", "status": "通过",
                       "shot": "screenshots/list-p2.png", "dataRows": 10,
                       "actual": "返回第二页 10 条"}],
        })
        import base64
        shot = os.path.join(feature_dir, "review", "evidence",
                            "screenshots", "list-p2.png")
        _write_text(shot, "")
        with io.open(shot, "wb") as handle:
            handle.write(base64.b64decode(
                "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="))

        # **代码往前改一版** —— HEAD 前进，截图变旧
        _write_text(os.path.join(repo, "src", "main", "java", "com", "demo",
                                 "PersonController.java"),
                    u"package com.demo;\n"
                    u"public class PersonController {\n"
                    u"    public String list(int pageNo, int pageSize) {\n"
                    u"        return \"page=\" + pageNo + \"!\";\n"
                    u"    }\n"
                    u"}\n")
        _git(repo, ["add", "-A"])
        _git(repo, ["-c", "user.email=a@b.c", "-c", "user.name=t", "commit", "-qm", "later"])
        head_after = _git_out(repo, ["rev-parse", "HEAD"])
        check("HEAD 确实前进了", head_before != head_after,
              "%s → %s" % (head_before[:7], head_after[:7]))

        code = run_review.main(["--feature", FEATURE, "--project-dir", project_dir,
                                 "--repo", repo])
        html = io.open(html_path, encoding="utf-8").read()
        check("报告里出现「可能已失效」", u"可能已失效" in html)
        check("提示里带了截图时的版本", head_before[:7] in html)
        check("提示里带了当前 HEAD", head_after[:7] in html)

        print("\n产物目录：%s" % feature_dir)
    finally:
        shutil.rmtree(root, ignore_errors=True)

    print("\n%s" % ("全部通过" if not failures else "失败 %d 项：%s"
                    % (len(failures), "、".join(failures))))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
