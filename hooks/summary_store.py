# -*- coding: utf-8 -*-
"""把某一节的总结并进**本地流程记录**，并记录"已经入过库"。

**分工**：总结**内容**只有宿主 agent 知道（它这轮干了什么），本模块不生成内容 ——
只负责把 agent 写好的那一节**入库**，并让"入没入过"这件事可查。

- **agent**：把总结写成 ``<featureDir>/summaries/<节点 id>.json``；
- **本模块**：校验形状 → 并进 ``<featureDir>/flow.json`` → 落戳记（``<节点 id>.stored``）。

**不依赖外部框架**：流程记录就在 feature 目录里，机器上装没装 ``crv`` 都不影响。

**幂等**：同一份内容不重复入库（戳记里存的是内容指纹）。
内容改了 → 指纹变了 → 再入一次（覆盖同一块，不会多出第二条）。

**失败不静默**：入不了库就把原因写进 ``<节点 id>.store-error``，
下一次 Stop 兜底时会把这件事点名出来 —— 报告页上缺一块，用户应该知道。

**要求 Python 3.7+**。
"""

import hashlib
import io
import os
import sys
import time

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, PLUGIN_ROOT)

from board_core import summary as summary_contract  # noqa: E402 - 需要在 sys.path 调整之后


def _now():
    """当前时间（ISO 风格，本地时区）。"""
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def to_text(value):
    """字节串 → 文本（按 UTF-8）。"""
    if isinstance(value, summary_contract.BYTE_TYPE) and not isinstance(
        value, summary_contract.TEXT_TYPE
    ):
        try:
            return value.decode("utf-8")
        except Exception:
            return value.decode("utf-8", "replace")
    return value


def write_text(path, text):
    """按 UTF-8 写文本；失败返回 False。"""
    try:
        handle = io.open(path, "w", encoding="utf-8")
        try:
            handle.write(to_text(text))
        finally:
            handle.close()
        return True
    except Exception:
        return False


def digest(node_id, headline, markdown, key_points=None, artifacts=None):
    """内容指纹：节点 + 标题 + 正文 + 要点 + 产物。

    **要点与产物也算进去** —— 以前只算标题与正文，改了要点或产物路径
    不会触发重新入库，页面上留着的是旧要点（静默不一致）。
    """
    payload = "%s\n%s\n%s\n%s\n%s" % (
        node_id, headline, markdown,
        "\n".join(key_points or []), "\n".join(artifacts or []))
    try:
        payload = payload.encode("utf-8")
    except Exception:
        pass
    return hashlib.sha256(payload).hexdigest()


def already_stored(feature_dir, node_id, summary):
    """这一节是不是已经按当前内容入过库。"""
    stamp = summary_contract.read_text(summary_contract.stamp_path(feature_dir, node_id))
    if not stamp:
        return False
    return stamp.strip() == digest(node_id, summary["headline"], summary["markdown"],
                                   summary.get("keyPoints"), summary.get("artifacts"))


def mark_stored(feature_dir, node_id, summary):
    """写入戳记。"""
    value = digest(node_id, summary["headline"], summary["markdown"],
                   summary.get("keyPoints"), summary.get("artifacts"))
    write_text(summary_contract.stamp_path(feature_dir, node_id), value)
    error = summary_contract.error_path(feature_dir, node_id)
    if os.path.exists(error):
        try:
            os.remove(error)
        except OSError:
            pass
    return value


def mark_error(feature_dir, node_id, detail):
    """记下"这一节没入成库"以及原因。"""
    write_text(summary_contract.error_path(feature_dir, node_id), detail or "未知原因")


def pending_error(feature_dir, node_id):
    """读回上一次的入库失败原因；没有就返回 None。"""
    return summary_contract.read_text(summary_contract.error_path(feature_dir, node_id))


def git_head(repo_root):
    """仓库当前 HEAD（短哈希）—— 拿不到就空串，不编。

    **版本绑定**：总结要能说清"这段结论对应哪一版代码"，
    否则代码改完之后没法判断总结是不是已经过期。
    """
    if not repo_root or not os.path.isdir(repo_root):
        return ""
    try:
        from board_core.review import scan
        state = scan.git_state(repo_root)
        return state.get("shortHead") or state.get("head") or ""
    except Exception:
        return ""


def store_section(
    node,
    summary,
    flow_key,
    repo_root=None,
    export_dir=None,
    sub_product=None,
    deploy_unit=None,
    workspace_dir=None,
    required_sections=None,
    feature_dir=None,
    required_labels=None,
):
    """把一节总结并进**本地流程记录**（``<featureDir>/flow.json``）。

    **幂等**：同一份内容再入一次，结果不变（按块的 key 覆盖，不会多出第二条）。
    这一节入库时顺带告诉流程记录"这次流程应该有哪几块"，
    收工对账时才知道**缺哪一节**。

    ``feature_dir`` / ``export_dir`` 指同一个目录（feature 产物目录）。
    ``flow_key`` 一起写进记录 —— 下次拿不到宿主编码时还能沿用同一个标识。

    **版本绑定**：每一节会记下入库时间与当时的代码版本 ——
    报告页据此说明"这段总结对应哪一版代码"。

    返回 ``(是否成功, 说明)``。
    """
    from board_core.review import run as review_run

    target_dir = feature_dir or export_dir
    if not target_dir:
        return False, "没给 feature 目录（feature_dir / export_dir）"

    section = {
        "key": node["id"],
        "label": node["label"],
        "headline": summary["headline"],
        "markdown": summary["markdown"],
    }
    if summary.get("keyPoints"):
        section["keyPoints"] = summary["keyPoints"]
    if summary.get("artifacts"):
        section["artifacts"] = summary["artifacts"]
    # 入库时间 + 当时的代码版本 —— "这段总结对应哪一版代码"要答得出来。
    section["storedAt"] = _now()
    head = git_head(repo_root)
    if head:
        section["gitHead"] = head

    context = {
        "subProduct": sub_product or "",
        "deployUnit": deploy_unit or "",
        "workspace": workspace_dir or "",
    }

    try:
        review_run.merge_section(
            target_dir,
            section,
            context=context,
            required_sections=required_sections,
            flow_key=flow_key,
            required_labels=required_labels,
        )
    except Exception as error:
        return False, "写流程记录失败：%s" % error

    return True, "已并入 %s" % review_run.flow_path(target_dir)


def stored_sections(feature_dir):
    """问**本地流程记录**"这条流程里已经有哪些块"。

    返回要区分三种情况，因为它们的处理方式不同：

    - ``{"state": "complete", ...}`` —— 记录在，块也齐；
    - ``{"state": "incomplete", ...}`` —— 记录在，但缺块（sectionKeys 里有哪几块）；
    - ``{"state": "missing", ...}`` —— **本地还没有这条记录**（要有则重入）。

    **不再有"问不到"这一种**：以前要问外部框架，工具不可用时得区分"问不到"和"没有"；
    现在记录就在本机磁盘上，读不到就是真的没有 —— 少一层不确定性。
    """
    from board_core.review import run as review_run

    flow = review_run.load_flow(feature_dir)
    sections = [item for item in (flow.get("sections") or []) if isinstance(item, dict)]

    # 这次流程有没有关联代码检视 —— 编码完成却没检视，报告页上就是"未做"。
    # **两处都算**：流程记录里并进去的检视，或 ``review/review.json`` 落过盘。
    # （要在"记录还没有"的分支之前算 —— 第一次收工时记录可能还没建。）
    review = flow.get("review") if isinstance(flow.get("review"), dict) else {}
    has_review = bool(review.get("results") is not None and review)
    if not has_review:
        has_review = summary_contract.read_json(
            os.path.join(feature_dir, "review", "review.json")) is not None

    if not flow or not flow.get("updatedAt"):
        return {"state": "missing", "sectionKeys": [], "missingKeys": [],
                "missingLabels": [], "hasReview": has_review}

    keys = [item.get("key") for item in sections if item.get("key")]
    required = flow.get("requiredSections") or []
    missing = [key for key in required if key not in keys]
    labels = flow.get("requiredSectionLabels")
    labels = labels if isinstance(labels, dict) else {}

    return {
        "state": "incomplete" if missing else "complete",
        "sectionKeys": keys,
        "missingKeys": missing,
        # 缺的那几节的中文名 —— 报告页要按名字说清缺什么，光有 id 用户看不懂
        "missingLabels": [labels.get(key) or key for key in missing],
        "hasReview": has_review,
    }
