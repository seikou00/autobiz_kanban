# -*- coding: utf-8 -*-
"""**证据索引**与**「未检出 / 未覆盖」口径**的端到端冒烟。

验两件事：

1. **证据索引别漏收真实产物** —— 磁盘上真实存在、正文也引用了的文件
   （``UNIT_TEST_REPORT.md`` / ``E2E_REPORT.md`` / ``build.log`` …），
   报告的 11.3 里要能点开，不能只躺在正文里当一句路径文字。
2. **「未检出」与「未覆盖」是两件事** —— 规则本轮**没真正扫到代码**，
   报告不能写成「本轮未检出」，那会把「没查」说成「查了没有」。

跑法::

    python scripts/smoke_evidence_and_coverage.py
"""

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOKS_DIR = os.path.join(PLUGIN_ROOT, "hooks")
for _path in (PLUGIN_ROOT, HOOKS_DIR):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from board_core.review import delivery  # noqa: E402
from board_core.review import report as review_report  # noqa: E402

FEATURE = "F-EVID"


def _write_json(path, payload):
    folder = os.path.dirname(path)
    if folder and not os.path.isdir(folder):
        os.makedirs(folder)
    handle = io.open(path, "w", encoding="utf-8")
    try:
        handle.write(json.dumps(payload, ensure_ascii=False, indent=2))
    finally:
        handle.close()


def _write_text(path, text):
    folder = os.path.dirname(path)
    if folder and not os.path.isdir(folder):
        os.makedirs(folder)
    handle = io.open(path, "w", encoding="utf-8")
    try:
        handle.write(text)
    finally:
        handle.close()


def _git(repo, args):
    subprocess.check_call(["git"] + args, cwd=repo,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


def _make_repo(root):
    repo = os.path.join(root, "repo")
    os.makedirs(os.path.join(repo, "src"))
    source = os.path.join(repo, "src", "Demo.java")
    _write_text(source, "class Demo {}\n")
    _git(repo, ["init", "-q"])
    _git(repo, ["add", "-A"])
    _git(repo, ["-c", "user.email=a@b.c", "-c", "user.name=t", "commit", "-qm", "init"])
    _write_text(source, "class Demo { int x; // 本次改动\n}\n")
    return repo


def _make_feature(root, repo, results):
    """造 feature 目录（含检视结果与常见产物文件）。"""
    feature_dir = os.path.join(root, ".autobizdevops", "features", FEATURE)
    os.makedirs(feature_dir)
    _write_text(os.path.join(feature_dir, "PRD.md"),
                u"# 需求：演示\n\n## 功能清单\n\n"
                u"| 类型 | 功能名称 | 功能描述 |\n| --- | --- | --- |\n"
                u"| 新增 | 演示功能 | 演示用 |\n\n"
                u"### 功能详情\n\n##### FR1: 演示功能\n\n"
                u"###### 功能概述\n\n> 演示。\n\n"
                u"###### 验收标准\n\n- 演示功能可用\n")
    # **常见产物文件** —— 磁盘上真的在，正文也会引用。
    _write_text(os.path.join(feature_dir, "UNIT_TEST_REPORT.md"),
                u"# 单元测试报告\n\n- 用例 3，通过 3\n")
    _write_text(os.path.join(feature_dir, "E2E_REPORT.md"),
                u"# E2E 测试报告\n\n- 用例 2，通过 2\n")
    _write_text(os.path.join(feature_dir, "build.log"), u"[INFO] BUILD SUCCESS\n")
    _write_text(os.path.join(feature_dir, "coverage-report.md"), u"- 行覆盖率 87%\n")
    _write_text(os.path.join(feature_dir, "VERIFY_REPORT.md"), u"# 验证结论\n\n通过\n")
    _write_text(os.path.join(feature_dir, "REQUIREMENTS_EVAL.md"), u"# 需求实现评估\n")
    _write_text(os.path.join(feature_dir, "hooks.ndjson"),
                u'{"event":"state","at":"2026-12-01T10:00:00"}\n')
    _write_json(os.path.join(feature_dir, "review", "review.json"), {
        "runId": "smoke-evidence",
        "results": results,
        "stats": {"scope": "changed", "scannedFiles": 1,
                  "rulesTotal": len(results), "rulesFailed": 0,
                  "findingsBySeverity": {}, "findingsByDimension": {},
                  "fileList": []},
        "gitState": {"head": "abc1234", "shortHead": "abc1234", "branch": "main"},
    })
    return feature_dir


def _build(feature_dir, repo):
    data = review_report.collect_report_data(feature_dir)
    model = delivery.build_model(data, feature_dir=feature_dir, repo_root=repo)
    return model, delivery.render_chapters_markdown(model)


def _rule_result(rule_id, status="ok", files=3, message=""):
    return {"ruleId": rule_id, "ruleName": rule_id, "status": status,
            "message": message, "stats": {"filesScanned": files},
            "checks": [{"id": "c1", "findings": 0}]}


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

        # ── ① 证据索引收得进真实产物 ────────────────────────────────────
        print("① 证据索引（11.3）")
        feature_dir = _make_feature(root + "/c1", repo, [])
        model, md = _build(feature_dir, repo)
        rows = delivery.evidence_index_rows(model)
        names = {}
        for row in rows:
            key = str(row[0])
            names[key] = str(row[2])
        for target in ("UNIT_TEST_REPORT.md", "E2E_REPORT.md", "build.log",
                       "coverage-report.md", "VERIFY_REPORT.md",
                       "REQUIREMENTS_EVAL.md", "hooks.ndjson"):
            check("%s 状态是「存在」" % target,
                  names.get(target) == "存在",
                  str(names.get(target)))

        # ── ② 白名单外、正文引用过且真实存在 → 兜底收进来 ───────────────
        print("② 兜底规则（正文引用 + 磁盘存在）")
        _write_text(os.path.join(feature_dir, "MY_CUSTOM_REPORT.md"),
                    u"# 自定义报告\n\n- 通过\n")
        # **让正文引用它** —— 补写通道的证据字段。
        _write_json(os.path.join(feature_dir, "review", "delivery.json"), {
            "compile": {"status": "通过", "evidence": "MY_CUSTOM_REPORT.md"},
        })
        model, md = _build(feature_dir, repo)
        rows = delivery.evidence_index_rows(model)
        found = [row for row in rows
                 if "MY_CUSTOM_REPORT.md" in str(row[0])]
        check("自定义产物被收进索引", len(found) == 1,
              "找到 %d 条" % len(found))
        if found:
            check("它的状态是「存在」", str(found[0][2]) == "存在", str(found[0][2]))

        # ── ③ 文件不存在 → 标「缺失」，不假装存在 ──────────────────────
        print("③ 白名单里的文件不存在")
        feature_dir = _make_feature(root + "/c3", repo, [])
        os.remove(os.path.join(feature_dir, "UNIT_TEST_REPORT.md"))
        os.remove(os.path.join(feature_dir, "build.log"))
        model, md = _build(feature_dir, repo)
        rows = delivery.evidence_index_rows(model)
        names = dict((str(row[0]), str(row[2])) for row in rows)
        check("UNIT_TEST_REPORT.md 状态是「缺失」",
              names.get("UNIT_TEST_REPORT.md") == "缺失",
              str(names.get("UNIT_TEST_REPORT.md")))
        check("build.log 状态是「缺失」",
              names.get("build.log") == "缺失", str(names.get("build.log")))

        # ── ④ 规则跑了、没命中 → 「本轮未检出」 ──────────────────────────
        print("④ 规则执行了但没命中")
        feature_dir = _make_feature(root + "/c4", repo, [
            _rule_result("frontend-performance", status="ok", files=5),
        ])
        model, md = _build(feature_dir, repo)
        check("CH 08 写「本轮未检出」", u"本轮未检出" in md)
        check("没有误写成「未覆盖」", u"共享可变状态与线程安全：本轮未覆盖" not in md)

        # ── ⑤ 规则没扫到文件 → 「本轮未覆盖」 ───────────────────────────
        print("⑤ 规则有台账但没扫到文件")
        feature_dir = _make_feature(root + "/c5", repo, [
            _rule_result("frontend-performance", status="ok", files=0),
        ])
        model, md = _build(feature_dir, repo)
        check("CH 08 写「本轮未覆盖」", u"本轮未覆盖" in md)
        check("没有误写成「未检出」", u"共享可变状态与线程安全：本轮未检出" not in md)

        # ── ⑥ 规则压根没执行（台账里没有）→ 「本轮未覆盖」 ─────────────
        print("⑥ 规则没执行（台账里没有这条规则）")
        feature_dir = _make_feature(root + "/c6", repo, [
            _rule_result("api-spec", status="ok", files=5),
        ])
        model, md = _build(feature_dir, repo)
        check("CH 08 写「本轮未覆盖」", u"本轮未覆盖" in md)
        check("没有误写成「未检出」", u"共享可变状态与线程安全：本轮未检出" not in md)

        # ── ⑦ 规则执行失败 → 「本轮执行失败」 + 台账说明 ────────────────
        print("⑦ 规则执行失败")
        feature_dir = _make_feature(root + "/c7", repo, [
            _rule_result("frontend-performance", status="error", files=0,
                         message="规则执行异常：索引损坏"),
        ])
        model, md = _build(feature_dir, repo)
        check("写「本轮执行失败」", u"本轮执行失败" in md)
        check("带出台账里的说明", u"索引损坏" in md)

        # ── ⑧ 台账整个缺失 → 不能判定，不写「未检出」也不写「未覆盖」 ──
        print("⑧ 台账整个缺失")
        feature_dir = _make_feature(root + "/c8", repo, [])
        model, md = _build(feature_dir, repo)
        check("写「本轮无法判定」", u"本轮无法判定" in md)
        check("没有写「未覆盖」", u"共享可变状态与线程安全：本轮未覆盖" not in md)
        check("没有写「未检出」", u"共享可变状态与线程安全：本轮未检出" not in md)

        # ── ⑨ 规则「本次不适用」→ 写「本次不适用」，不是失败也不是未检出 ──
        print("⑨ 规则本次不适用（触发条件没满足）")
        feature_dir = _make_feature(root + "/c9", repo, [
            _rule_result("api-spec", status="skip", files=7,
                         message="本次改动未触发本规则（对外接口）—— 本次不适用"),
        ])
        model, md = _build(feature_dir, repo)
        check("写「本次不适用」", u"本次不适用" in md)
        check("没有误写成「执行失败」", u"鉴权与越权：本轮执行失败" not in md)
        check("没有误写成「未检出」", u"鉴权与越权：本轮未检出" not in md)
        check("带出台账里的说明", u"未触发本规则" in md)

    finally:
        shutil.rmtree(root, ignore_errors=True)

    print("\n%s" % ("全部通过" if not failures else "失败 %d 项：%s"
                    % (len(failures), "、".join(failures))))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

