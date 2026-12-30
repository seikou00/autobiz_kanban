#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""检查并入库某一节的节点总结。

## 谁用它

- **宿主 agent**：把某一节的总结写好之后，跑一次这个脚本 —— 它负责入库
  （把这一节并进 ``<FEATURE_DIR>/flow.json``），并把"还差哪一节、该怎么写"讲清楚。
- **Stop 兜底**：``hooks/require_summary.py`` 在收工时做同样的事，
  缺总结就拦住这一轮。

## 两种用法

```
python hooks/collect_summary.py --feature <feature>
python hooks/collect_summary.py --feature <feature> --node dev.code --json
```

``--json`` 输出机器可读的结果（宿主脚本与 hook 用）。

## 输出约定

- stdout：人话提示（``--json`` 时是 JSON）；
- stderr：日志与错误；
- 退出码：0 —— 没有待办或都入库了；1 —— 有入库失败（原因在 stderr 与输出里）。

## 版本与编码

只用标准库，**要求 Python 3.7+**。stdout 一律输出 ASCII 转义的 JSON ——
宿主按 UTF-8 解，中文不会变成乱码。
"""

import io
import json
import os
import sys

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOKS_DIR = os.path.join(PLUGIN_ROOT, "hooks")
for _path in (PLUGIN_ROOT, HOOKS_DIR):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from board_core import summary as summary_contract  # noqa: E402 - 需要在 sys.path 调整之后
from board_core.review import lint as review_lint  # noqa: E402 - 同上
import summary_store  # noqa: E402 - 同上

TEXT_TYPE = summary_contract.TEXT_TYPE
STRING_TYPES = summary_contract.STRING_TYPES

BOM = u"\ufeff"


def emit(stream, text):
    """往 stdout / stderr 写文本。"""
    text = summary_contract.to_text(text)
    try:
        stream.write(text)
        stream.flush()
    except Exception:
        pass


def parse_args(argv):
    """极简参数解析（不想为一个脚本引入 argparse）。"""
    parsed = {"feature": None, "project_dir": None, "node": None, "repo": None, "json": False}
    index = 0
    while index < len(argv):
        token = argv[index]
        if token in ("--feature", "--node", "--repo", "--project-dir"):
            value = argv[index + 1] if index + 1 < len(argv) else ""
            key = {
                "--feature": "feature",
                "--node": "node",
                "--repo": "repo",
                "--project-dir": "project_dir",
            }[token]
            parsed[key] = value.strip()
            index += 2
            continue
        if token == "--json":
            parsed["json"] = True
            index += 1
            continue
        if token.startswith("--") and "=" in token:
            key, value = token[2:].split("=", 1)
            mapping = {"feature": "feature", "node": "node", "repo": "repo",
                       "project-dir": "project_dir"}
            if key in mapping:
                parsed[mapping[key]] = value.strip()
            index += 1
            continue
        index += 1
    return parsed


def resolve_project_dir(args):
    """项目目录（插件状态所在的地方）。

    宿主给的 ``PROJECT_DIR`` 有时是绝对路径、有时是工作区里的目录名，
    两种都认；认不出来就返回 None（本次不管总结）。
    """
    raw = args.get("project_dir") or os.environ.get("PROJECT_DIR") or os.environ.get("PROJECT_CODE")
    if not raw:
        return None
    if os.path.isabs(raw):
        return os.path.normpath(raw)
    workspace = os.environ.get("PLUGIN_WORKSPACE")
    if not workspace:
        return None
    return os.path.normpath(os.path.join(workspace, raw))


def load_state(project_dir):
    """读 state.json；读不到返回 None。"""
    return summary_contract.read_json(os.path.join(project_dir, ".autobizdevops", "state.json"))


def template_text(node):
    """给 agent 看的"该写什么"（口径在 ``summary_contract`` 里，别再抄一份）。"""
    return summary_contract.template_hint_text(node)


def _refresh_report(feature_dir):
    """重出报告页与交付产物（内容变了才刷新；出错不拦入库）。

    **必须拿 ``review/.report.lock``** —— 与 ``run_review.py`` / ``refresh_report.py``
    写的是同一批产物；不拿锁并发重出会互相覆盖。失败要**说出来**，不能静默吞掉。
    """
    try:
        from board_core.review import report as review_report
        with review_report.report_lock(feature_dir):
            review_report.refresh_artifacts(feature_dir)
    except Exception as error:
        emit(sys.stderr, "[collect_summary] 重出报告失败（入库不受影响，"
                         "下次跑检视会重出）：%s\n" % error)


def _test_stage_absent(feature_dir):
    """本轮流程里一个 Test 节点都没有（认不出来时按"没有缺席"处理）。"""
    try:
        from board_core.review import teststage
        return teststage.test_stage_absent(feature_dir)
    except Exception:
        return False


def main(argv):
    args = parse_args(argv)

    feature = args.get("feature") or os.environ.get("FEATURE_ID")
    if not feature:
        emit(sys.stderr, "[collect_summary] 没给 feature（--feature 或 FEATURE_ID）\n")
        return 1

    project_dir = resolve_project_dir(args)
    if not project_dir:
        emit(sys.stderr, "[collect_summary] 认不出项目目录（PROJECT_DIR / PLUGIN_WORKSPACE）\n")
        return 1

    state = load_state(project_dir)
    if not isinstance(state, dict):
        emit(sys.stderr, "[collect_summary] 读不到 state.json，本轮不处理总结\n")
        return 0
    features = state.get("features")
    if not isinstance(features, dict):
        return 0
    record = features.get(feature)
    if not isinstance(record, dict):
        emit(sys.stderr, "[collect_summary] state.json 里没有 feature %s\n" % feature)
        return 0
    checkpoint = record.get("checkpoint")
    if not isinstance(checkpoint, STRING_TYPES) or not checkpoint:
        return 0

    board = summary_contract.load_board()
    if board is None:
        emit(sys.stderr, "[collect_summary] 看板配置读不到，本轮不处理总结\n")
        return 0

    feature_dir = os.path.join(project_dir, ".autobizdevops", "features", feature)
    # **整个 Test 阶段都不启用 → 总结链路整体跳过** ——
    # 创建特性时一个 Test 节点都没勾，这一轮就没有"测试收口"要总结；
    # 按「全关」口径：不要求总结、不入库、不生成报告产物
    # （口径见 ``board_core/review/teststage``）。
    if _test_stage_absent(feature_dir):
        emit(sys.stderr,
             "[collect_summary] 本轮未启用 Test 阶段 —— 总结链路整体跳过"
             "（任何节点总结都不要求，含主干节点；不入库、不生成报告产物）。\n")
        return 0
    # **该交哪几节** —— 看板已完成的节点 + 该交的收尾节（见 summary_contract）。
    all_done = summary_contract.required_sections(board, checkpoint, feature_dir)
    # **要处理哪几节** —— 在"该交的"之外，**文件已经写好的收尾节也要处理**：
    # 记账无害，agent 提前写了（比如先写完总结再跑检视）不该被静默丢掉。
    ingest = list(all_done)
    delivery_path = summary_contract.summary_path(
        feature_dir, summary_contract.DELIVERY_SECTION_ID)
    if summary_contract.DELIVERY_SECTION_ID not in [node["id"] for node in ingest] \
            and os.path.exists(delivery_path):
        ingest.append(summary_contract.delivery_node())
    done = ingest
    if args.get("node"):
        done = [node for node in done if node["id"] == args["node"]]
        if not done:
            emit(sys.stderr, "[collect_summary] 节点 %s 不在已完成列表里（当前 %s）\n"
                 % (args["node"], checkpoint))
            return 0
    if not done:
        return 0

    # 流程标识：**统一口径**（宿主载荷 → 本地缓存 → 环境变量 → 记录 → 目录名）。
    # 三处入口（collect / require / run_review）必须算出同一个值，
    # 否则同一次流程会分裂成两条记录。
    project_code = summary_contract.resolve_project_code(project_dir)
    flow_key = summary_contract.build_flow_key(
        feature_dir, feature, project_code, os.path.basename(project_dir))

    stored = []
    stored_new = []
    missing = []
    failed = []
    warned = []
    # 这一节入库时告诉框架"这次流程应该有哪几块" —— 对账时它才点得出缺哪一节。
    # **用完整的清单**（不带 --node 过滤）：只交一节也不能把清单缩掉。
    required_sections = [node["id"] for node in all_done]
    required_labels = dict((node["id"], node["label"]) for node in all_done)

    for node in done:
        path = summary_contract.summary_path(feature_dir, node["id"])
        raw = summary_contract.read_json(path)
        if raw is None:
            missing.append({"node": node, "file": path,
                            "reason": "还没有这个文件" if not os.path.exists(path)
                            else "文件不是合法 JSON"})
            continue
        parsed, reason = summary_contract.parse_summary(raw, node_id=node["id"])
        if parsed is None:
            missing.append({"node": node, "file": path, "reason": reason})
            continue

        repo_root = parsed.get("repoRoot") or args.get("repo") or os.environ.get("WORKSPACE_PATH")
        # 质量体检 —— **只警告不拒收**：内容质量由人判断，别把流程卡死。
        # ``node_id`` 传进去 —— 收尾总结（``dev.delivery``）有一套专属规则。
        warnings = review_lint.lint_summary(parsed, feature_dir=feature_dir,
                                            repo_root=repo_root, node_id=node["id"])
        for item in warnings:
            warned.append({"node": node["id"], "label": node["label"], "text": item})

        if summary_store.already_stored(feature_dir, node["id"], parsed):
            stored.append({"node": node["id"], "label": node["label"], "state": "已在库"})
            continue

        ok, detail = summary_store.store_section(
            node,
            parsed,
            flow_key,
            repo_root=repo_root,
            export_dir=feature_dir,          # 产物与 PRD.md / plan.md 放在一起
            feature_dir=feature_dir,
            sub_product=project_code,
            deploy_unit=parsed.get("deployUnit"),
            workspace_dir=project_dir,
            required_sections=required_sections,
            required_labels=required_labels,
        )
        if ok:
            summary_store.mark_stored(feature_dir, node["id"], parsed)
            stored.append({"node": node["id"], "label": node["label"], "state": "已入库"})
            stored_new.append(node["id"])
        else:
            summary_store.mark_error(feature_dir, node["id"], detail)
            failed.append({"node": node["id"], "label": node["label"], "reason": detail})

    # **报告页是快照** —— 入库后重出一份（**只重出一次**，不是每节一次）：
    # 重出时会**重算总体结论**，后入库的总结才进得了页面顶部与「阻断及风险关注问题」。
    #
    # **只有真的入了新的才重出** —— 「已在库」（这一轮没改内容）时重出是白花
    # 时间：报告要读的东西一个都没变。
    if stored_new:
        _refresh_report(feature_dir)

    payload = {
        "ok": not failed,
        "feature": feature,
        "flowKey": flow_key,
        "stored": stored,
        "missing": [
            {"node": item["node"]["id"], "label": item["node"]["label"],
             "file": item["file"], "reason": item["reason"],
             "template": summary_contract.template(item["node"])}
            for item in missing
        ],
        "failed": failed,
        "warnings": warned,
    }

    if args.get("json"):
        emit(sys.stdout, json.dumps(payload, ensure_ascii=True, indent=2))
        return 1 if failed else 0

    for item in stored:
        emit(sys.stdout, "节点 %s（%s）：%s\n" % (item["label"], item["node"], item["state"]))
    for item in failed:
        emit(sys.stdout, "节点 %s（%s）：入库失败 —— %s\n"
             % (item["label"], item["node"], item["reason"]))
        emit(sys.stderr, "[collect_summary] 节点 %s 入库失败：%s\n" % (item["node"], item["reason"]))
    for item in warned:
        emit(sys.stdout, "节点 %s（%s）：提醒 —— %s\n" % (item["label"], item["node"], item["text"]))
    for item in missing:
        emit(sys.stdout, "节点 %s（%s）：还没交回总结（%s）\n"
             % (item["node"]["label"], item["node"]["id"], item["reason"]))
        emit(sys.stdout, "  文件：%s\n" % item["file"])
        emit(sys.stdout, "%s\n" % template_text(item["node"]))
    if missing:
        emit(sys.stdout, "写完上面的文件后再跑一次本脚本（或者收工时的兜底检查会替你收）。\n")
    return 1 if failed else 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception as error:
        # 本脚本出错也不能把用户的流程卡住
        import traceback

        emit(sys.stderr, "[collect_summary] 脚本出错：%s\n" % error)
        emit(sys.stderr, traceback.format_exc())
        sys.exit(1)
