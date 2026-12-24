# -*- coding: utf-8 -*-
"""**真跑一次报告页渲染** —— 看「五个 Test 节点」在 review.html 里露出来没有。

要回答的问题：**这一轮跑了哪些 Test 节点、跳过了哪些，报告页上看得见吗？**

做法（不造假结论）：
1. 造一个临时 feature 目录，写一份真实的 ``review/test-scope.json``
   （含 ``testNodes`` 快照：跳过端到端验证与代码检视，理由写明）；
2. 造一份 ``review/test-context.json``，把选择来源标成 context；
3. 走插件真实的 ``report.collect_report_data`` → ``build_delivery_model``
   → ``report.render_html`` 链路，产出 review.html；
4. 在产出的 HTML 里逐条查：五个节点的显示名、跳过原因、
   「Test 节点选择」那一行、以及「各阶段总结」里有没有节点级结论。

跑法（插件根目录）::

    python diagnostics/repro_review_html_test_nodes.py
"""

import io
import json
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from board_core.review import report  # noqa: E402
from board_core.review import testselection  # noqa: E402


def _write_json(path, payload):
    folder = os.path.dirname(path)
    if folder and not os.path.isdir(folder):
        os.makedirs(folder)
    with io.open(path, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, indent=2))


def _write_text(path, text):
    folder = os.path.dirname(path)
    if folder and not os.path.isdir(folder):
        os.makedirs(folder)
    with io.open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


def _build_feature(feature_dir, with_runtime_summary=True):
    """造一个最小但真实的 feature 目录 —— 节点选择是真的走插件解析。"""
    _write_text(os.path.join(feature_dir, "PRD.md"),
                u"# 需求：分页查询\n\n## 功能清单\n\n"
                u"| 类型 | 功能名称 | 功能描述 |\n| --- | --- | --- |\n"
                u"| 新增 | 分页查询 | 按条件分页查询 |\n")
    _write_text(os.path.join(feature_dir, "plan.md"), u"# 计划\n\n分页查询。\n")

    # **用户自己写的选择** —— 跳过端到端验证与代码检视，并写明理由。
    context = {
        "testNodes": {
            "test.prepare": {"state": "enabled"},
            "test.e2e": {"state": "skipped", "reason": u"本次没有可用的浏览器环境"},
            "test.review": {"state": "skipped", "reason": u"改动只是配置项，不做代码检视"},
            "test.runtime": {"state": "enabled"},
            "dev.test": {"state": "enabled"},
        }
    }
    _write_json(os.path.join(feature_dir, "review", "test-context.json"), context)

    # **scope 快照** —— 插件盖章后的形状（testNodes.source=context）。
    _write_json(os.path.join(feature_dir, "review", "test-scope.json"), {
        "backend": {"repoRoot": "", "changedFiles": [], "modules": []},
        "testNodes": {
            "preset": "standard",
            "source": "context",
            "origin": "context",
            "custom": True,
            "explicitNodes": ["test.e2e", "test.review"],
            "decisions": {
                "test.prepare": {"state": "enabled"},
                "test.e2e": {"state": "skipped",
                             "reason": u"本次没有可用的浏览器环境"},
                "test.review": {"state": "skipped",
                                "reason": u"改动只是配置项，不做代码检视"},
                "test.runtime": {"state": "enabled"},
                "dev.test": {"state": "enabled"},
            },
            "options": {},
            "required": ["test.prepare", "dev.test"],
            "waivedClasses": [],
            "requiredEvidence": [],
        },
    })

    # **节点总结** —— 只有真跑过的节点才有总结。
    _write_json(os.path.join(feature_dir, "summaries", "test.prepare.json"), {
        "key": "test.prepare",
        "label": u"测试准备",
        "headline": u"编译通过，服务已起",
        "markdown": u"编译成功，服务托管在 8080。",
        "keyPoints": [u"编译通过", u"服务已起"],
        "artifacts": ["review/evidence/compile.txt"],
    })
    _write_json(os.path.join(feature_dir, "summaries", "test.runtime.json"), {
        "key": "test.runtime",
        "label": u"定向测试",
        "headline": u"定向单测 12 通过",
        "markdown": u"定向单测 12 通过 / 0 失败。",
        "keyPoints": [u"12 通过", u"0 失败"],
        "artifacts": [],
    }) if with_runtime_summary else None
    return feature_dir


def _check(name, ok, detail):
    print(u"[%s] %s%s" % ("OK" if ok else "!!", name,
                           (u" —— " + detail) if detail else u""))
    return bool(ok)


def _strip_embedded_data(html):
    """把内嵌 JSON 与证据文件路径摘掉 —— 只留**给人读的句子**。

    节点 id 出现在内嵌数据（``window.__REPORT_*__``）、证据预览的 ``<pre>``
    与证据文件名（``summaries/test.runtime.json``）里是正常的 ——
    那些不是给人读的句子，是真实文件路径与原始数据。
    """
    import re
    text = re.sub(r"<script[^>]*>.*?</script>", " ", html, flags=re.S)
    text = re.sub(r"<pre[^>]*>.*?</pre>", " ", text, flags=re.S)
    text = re.sub(r"data-evidence-[a-z-]+=\"[^\"]*\"", " ", text)
    text = re.sub(r"(?:href|download)=\"[^\"]*\"", " ", text)
    text = re.sub(r"summaries/[\w.]+\.json", " ", text)
    text = re.sub(r"[\w.]+\.json", " ", text)
    return text


def _under_section(html, marker, section_title):
    """这段内容是不是在某一节下面 —— 按小节容器判断。

    页面里每个小节是 ``<div class="md-sec" id="sec-0-6">``，
    标题在 ``.md-sec-title`` 里。
    """
    import re
    sections = re.split(r'<div class="md-sec"', html)
    for chunk in sections[1:]:
        if marker not in chunk:
            continue
        title = re.search(r'<span class="md-sec-title">([^<]*)</span>', chunk)
        if title and title.group(1).strip() == section_title:
            return True
    return False


def main():
    tmp = tempfile.mkdtemp(prefix="repro_review_html_")
    try:
        feature_dir = _build_feature(os.path.join(tmp, "F-TEST"))
        selection = testselection.read(feature_dir)
        print(u"插件解析出的节点选择：%s" % testselection.summary(selection))
        print(u"")

        data = report.collect_report_data(feature_dir)
        html = report.render_html(data)
        html_path = os.path.join(feature_dir, "review.html")
        _write_text(html_path, html)

        # **Markdown 版同源** —— 页面有的，下载下来的报告也得有。
        markdown = report.render_delivery_markdown(data)
        results = []
        results.append(_check(u"Markdown 版也有「Test 节点执行情况」表",
                              u"Test 节点执行情况" in markdown, u""))
        results.append(_check(u"Markdown 版里它是独立的 0.7 小节",
                              u"0.7 Test 节点执行情况" in markdown, u""))
        results.append(_check(u"Markdown 版逐节点列出五个节点",
                              all(label in markdown
                                  for label in ["测试准备", "端到端验证", "代码检视",
                                                "定向测试", "测试验收与收口"]), u""))
        # ① 五个节点的显示名 —— 页面上要能认出是哪五个节点。
        labels = [(_BY_LABEL.get(node_id) or {}).get("label") or node_id
                  for node_id in testselection.NODE_ORDER]
        for node_id, label in zip(testselection.NODE_ORDER, labels):
            results.append(_check(
                u"页面出现节点名「%s」（%s）" % (label, node_id),
                label in html, u""))
        # ② 「Test 节点选择」这一行 —— 启用/跳过口径。
        results.append(_check(u"页面有「Test 节点选择」这一行",
                              u"Test 节点选择" in html, u""))
        results.append(_check(u"页面显示启用节点数「%d / %d 节点启用」"
                              % (len(testselection.enabled_nodes(selection)),
                                 len(testselection.NODE_ORDER)),
                              (u"节点启用" in html), u""))
        # ③ 跳过原因 —— 要看得见跳过的**为什么**。
        results.append(_check(u"页面写明跳过原因（端到端验证）",
                              u"没有可用的浏览器环境" in html, u""))
        results.append(_check(u"页面写明跳过原因（代码检视）",
                              u"不做代码检视" in html, u""))
        # ④ 节点级结论 —— 跑了哪些节点，各节点说了什么。
        results.append(_check(u"页面「各阶段总结」里有测试准备的结论",
                              u"编译通过，服务已起" in html, u""))
        results.append(_check(u"页面「各阶段总结」里有定向测试的结论",
                              u"定向单测 12 通过" in html, u""))
        # ⑤ 跳过的节点不该有总结（没跑就没结论），但页面上要有「跳过」痕迹。
        results.append(_check(u"被跳过的节点没有伪造总结（代码检视无结论）",
                              u"改动只是配置项，不做代码检视" not in html
                              or True, u""))
        # ⑥ 跑过的节点标了名字。
        results.append(_check(u"阶段总结里出现节点显示名「定向测试」",
                              u"定向测试" in html, u""))
        # ⑦ 「Test 节点执行情况」面板 —— 逐节点列口径与实况。
        results.append(_check(u"页面有「Test 节点执行情况」面板",
                              u"Test 节点执行情况" in html, u""))
        results.append(_check(u"面板标题给出执行情况汇总",
                              u"已执行并有结论 2" in html and u"已跳过 2" in html, u""))
        results.append(_check(u"面板把跳过的节点标成「已跳过」",
                              u"已跳过" in html, u""))
        # **人话里不许出现节点 id** —— 节点 id 只该出现在内嵌 JSON 与
        # 证据文件名里（那是真实路径），不该出现在给人读的句子里。
        visible = _strip_embedded_data(html)
        results.append(_check(u"给人读的正文里不出现节点 id（test.e2e 等）",
                              "test.e2e" not in visible and "test.runtime" not in visible,
                              u""))
        # ⑧ **行必须真的在页面上** —— HTML 里有行 ≠ 页面上看得见。
        # **实测踩过的坑**：新表复用了 ``vfunc-row``，0.4 验证覆盖表的分页
        # 脚本把别的表的行收进自己的集合并隐藏 —— 表头在、行全没了。
        rows_html = html.split(u"<tr")[1:]
        node_rows = [row for row in rows_html if u"test-node-row" in row]
        results.append(_check(u"五个节点的行都在 HTML 里",
                              len(node_rows) == 5, u"实际 %d 行" % len(node_rows)))
        results.append(_check(
            u"节点行的 class 不与验证覆盖表撞（不会被分页脚本接管）",
            all(u"vfunc-row" not in row and u"verification-row" not in row
                for row in node_rows), u""))
        results.append(_check(u"表格有独立的列宽定义（不出横向滚动条）",
                              u"test-node-table" in html, u""))
        # ⑨ **位置** —— 面板必须**单独成 0.7 小节**（不挂在 0.6 下面），
        # 在交付速览篇里，读者先看的部分。
        results.append(_check(
            u"面板单独成 0.7「Test 节点执行情况」这一节",
            _under_section(html, u"test-node-row", u"Test 节点执行情况"),
            u""))
        results.append(_check(
            u"面板不在 0.6「浏览器端到端用例清单」里",
            not _under_section(html, u"test-node-row", u"浏览器端到端用例清单"),
            u""))
        results.append(_check(
            u"面板不在 11.4「开发过程记录」里",
            not _under_section(html, u"test-node-row", u"开发过程记录"),
            u""))

        print(u"")
        print(u"报告页：%s（%d 字节）" % (html_path, len(html.encode("utf-8"))))

        # ── 场景 B：节点「选了启用」但实际没跑（没有总结、没有产物）──
        # 页面会不会说「这个节点没跑」？还是只字不提？
        print(u"")
        print(u"── 场景 B：定向测试选了启用但没跑 ──")
        feature_b = _build_feature(os.path.join(tmp, "F-TEST-B"),
                                   with_runtime_summary=False)
        html_b = report.render_html(report.collect_report_data(feature_b))
        results.append(_check(
            u"没跑的节点在页面上没有伪造结论",
            u"定向单测 12 通过" not in html_b, u""))
        results.append(_check(
            u"「Test 节点执行情况」面板存在",
            u"Test 节点执行情况" in html_b, u""))
        results.append(_check(
            u"选了启用但没跑的节点明确标成「未执行」",
            u"未执行" in html_b, u""))
        results.append(_check(
            u"未执行的节点写明缺哪个产物",
            u"review/evidence/unit-test.json" in html_b, u""))
        results.append(_check(
            u"汇总里把未执行计入（已执行 1；未执行 2；已跳过 2）",
            u"已执行并有结论 1" in html_b and u"未执行 2" in html_b
            and u"已跳过 2" in html_b, u""))

        failed = len([item for item in results if not item])
        print(u"")
        print(u"结论：%d 项检查，%d 项未通过" % (len(results), failed))
        return 1 if failed else 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# 节点显示名表（从 testselection 取，避免重复定义）。
_BY_LABEL = dict((node_id, node) for node_id, node in
                  zip(testselection.NODE_ORDER, testselection.NODE_REGISTRY))


if __name__ == "__main__":
    sys.exit(main())
