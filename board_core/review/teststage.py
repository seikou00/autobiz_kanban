# -*- coding: utf-8 -*-
"""Test 阶段**是否启用**的唯一判定入口。

## 为什么单独一个模块

「这个 Test 节点本轮做不做」有两个互不相同的概念：

- **跳过** —— 节点在本轮流程里，人决定不做（要写原因、要豁免它负责的证据类别）；
- **缺席** —— 节点根本不在本轮流程里（创建特性时一个 Test 节点都没勾）。

以前只有「跳过」这一套口径，于是「整个 Test 阶段都不勾」这件事在各层
表现都不一样：摘要层按**静态**节点数组照样要求 ``dev.test`` 的五块总结、
证据门禁照样点名 ``compile`` / ``unitTest``、preflight 照样跑全量 e2e 组、
Stop hook 照样每轮出报告。

本模块只回答一个问题：**本轮流程里有没有 Test 节点**。

判定依据是**这条 feature 的有效流程**（``state.json`` 里的记录 + 模板解析
出来的节点集合），**不看静态看板配置** —— 静态配置里有 5 个 Test 节点，
不代表这一轮会跑它们。

## 口径

| 情况 | ``test_stage_enabled`` |
| --- | --- |
| ``standard``（编码完成后直接进入 CI/CD） | **False** |
| ``custom-v1`` 勾了至少一个 Test 节点 | True |
| ``custom-v1`` 一个 Test 节点都没勾 | **False** |
| ``lite-v1``（固定链，本来就没有 Test 节点） | **False** |
| 读不到记录 / 模板不认识（老记录、配置坏了） | True（保守：宁可多要求，不漏门禁） |

## 单一事实源

- 「**选了哪些** Test 节点」的事实源是 :mod:`board_core.review.testselection`；
- 「**有没有** Test 阶段」的事实源是本模块。

两者不重复实现：``testselection`` 的记录读取与节点集合解析都委派到这里。

只用标准库，要求 Python 3.7+。
"""

import io
import json
import os

# 「测试验收与收口」节点 id —— **契约层给的值**，别处不要再手写字符串。
# （依赖方向：检视层 → 契约层，反过来不行。）
from ..summary import TEST_NODE_ID as VERIFY_NODE_ID

#: 5 个 Test 节点的 id（``board_core/board_config.json`` 的 ``workflow.nodes``）。
TEST_NODE_IDS = ("test.prepare", "test.e2e", "test.review", "test.runtime", VERIFY_NODE_ID)

_TEST_NODE_ID_SET = frozenset(TEST_NODE_IDS)

#: 进程内缓存：``(feature 目录, state.json 版本戳) → 节点 id 集合``。
_SCOPE_CACHE = {}
_SCOPE_CACHE_LIMIT = 8
_BASE_CONFIG_KEY = "__base_config__"


def plugin_root():
    """插件根目录（本文件在 ``<插件根>/board_core/review/`` 下）。"""
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def board_config_path():
    return os.path.join(plugin_root(), "board_core", "board_config.json")


def workspace_of(feature_dir):
    """feature 目录 → 它所属的工作区目录。

    目录形状：``<workspace>/.autobizdevops/features/<feature>``。
    """
    path = os.path.abspath(feature_dir)
    return os.path.dirname(os.path.dirname(os.path.dirname(path)))


def feature_name(feature_dir):
    """feature 目录 → feature 名。"""
    return os.path.basename(os.path.normpath(feature_dir))


def resolve_feature_dir(project_dir, feature):
    """项目目录 + feature 名 → feature 产物目录。"""
    if not project_dir or not feature:
        return ""
    return os.path.join(project_dir, ".autobizdevops", "features", feature)


def read_json(path):
    """读 JSON；读不到或不是对象就返回 ``None``。"""
    try:
        with io.open(path, "r", encoding="utf-8-sig") as handle:
            return json.load(handle)
    except (IOError, OSError, ValueError):
        return None


def record_for_feature(feature_dir):
    """这条 feature 在项目 ``state.json`` 里的记录（读不到返回 ``{}``）。"""
    if not feature_dir:
        return {}
    project_dir = workspace_of(feature_dir)
    payload = read_json(os.path.join(project_dir, ".autobizdevops", "state.json"))
    features = payload.get("features") if isinstance(payload, dict) else {}
    record = features.get(feature_name(feature_dir)) if isinstance(features, dict) else None
    return record if isinstance(record, dict) else {}


def _state_stamp(feature_dir):
    """``state.json`` 的版本戳 —— 变了就重新解析节点集合。"""
    path = os.path.join(workspace_of(feature_dir), ".autobizdevops", "state.json")
    try:
        stat = os.stat(path)
    except OSError:
        return ("", 0, 0)
    return (path, int(stat.st_size), int(getattr(stat, "st_mtime_ns", 0)))


def _base_config():
    """看板基础配置（进程内缓存 —— 解析一次就够了）。"""
    cached = _SCOPE_CACHE.get(_BASE_CONFIG_KEY)
    if cached is not None:
        return cached
    config = read_json(board_config_path())
    if not isinstance(config, dict):
        config = {}
    _SCOPE_CACHE[_BASE_CONFIG_KEY] = config
    return config


def _node_ids_for_record(record):
    """记录 → 本轮流程的节点 id 集合；判断不出来返回 ``None``（= 不知道）。"""
    if not isinstance(record, dict) or not record:
        return None
    try:
        from ..workflow_compiler import (
            configured_workflow_templates,
            migrate_standard_test_record,
            normalize_workflow_template,
            resolve_template_subset,
            standard_nodes,
        )
    except Exception:
        return None

    base_config = _base_config()
    try:
        record = migrate_standard_test_record(base_config, record)
        template = normalize_workflow_template(record.get("workflowTemplate"))
        specs = configured_workflow_templates(base_config)
    except Exception:
        return None
    spec = specs.get(template)

    kind = spec.get("kind") if isinstance(spec, dict) else None
    if kind == "profile":
        return {node["id"] for node in standard_nodes(base_config["workflow"])} or None
    if kind in ("fixed", "nodeSubset"):
        nodes = (spec.get("nodes") or []) if isinstance(spec, dict) else []
        return set(str(item).strip() for item in nodes if str(item).strip()) or None
    # **custom** —— 含注册表里没有的**老模板**（``custom`` 旧口径），
    # 交给 ``resolve_template_subset`` 解析（它认识老模板的兜底规格）。
    try:
        subset = resolve_template_subset(
            base_config, template, workflow_nodes=record.get("workflowNodes"))
    except Exception:
        return None
    if not subset:
        return None
    return set(str(item).strip() for item in subset if str(item).strip()) or None


def effective_node_ids(feature_dir):
    """本轮流程里真正存在的节点 id 集合；判断不出来返回 ``None``（= 不知道）。

    ``None`` 的含义是「不做任何过滤」—— 调用方按"全量"处理，
    这是保守方向（宁可多要求，不漏门禁）。
    """
    if not feature_dir:
        return None
    key = (os.path.abspath(feature_dir), _state_stamp(feature_dir))
    if key in _SCOPE_CACHE:
        return _SCOPE_CACHE[key]
    value = _node_ids_for_record(record_for_feature(feature_dir))
    if len(_SCOPE_CACHE) >= _SCOPE_CACHE_LIMIT:
        _SCOPE_CACHE.clear()
    _SCOPE_CACHE[key] = value
    return value


def test_nodes_in_scope(feature_dir):
    """本轮流程里存在的 Test 节点 id 集合。

    判断不出来（老记录 / 配置坏了）时返回**全部** Test 节点 —— 保守。
    """
    ids = effective_node_ids(feature_dir)
    if ids is None:
        return set(TEST_NODE_IDS)
    return set(ids) & _TEST_NODE_ID_SET


def test_stage_enabled(feature_dir):
    """本轮流程里**有没有** Test 节点。"""
    return bool(test_nodes_in_scope(feature_dir))


def test_stage_absent(feature_dir):
    """本轮流程里**一个 Test 节点都没有**（创建特性时一个都没勾）。

    与「跳过」是两件事：跳过是节点在、但人决定不做；缺席是节点压根不在。
    """
    return not test_stage_enabled(feature_dir)


def node_in_scope(feature_dir, node_id):
    """某个节点本轮在不在流程里（判断不出来时按"在"处理）。"""
    ids = effective_node_ids(feature_dir)
    if ids is None:
        return True
    return str(node_id) in ids
