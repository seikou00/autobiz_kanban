# -*- coding: utf-8 -*-
"""**产物归属与节点作用域** —— 「这份产物归哪个节点 / 这一轮该由谁负责」。

## 为什么要有这个模块

Test 阶段拆成 5 个看板节点后，**同一个 feature 的产物目录是共享的**：

- ``test.prepare`` / ``test.runtime`` / ``test.e2e`` / ``test.review`` / ``dev.test``
  各自往 ``review/`` 下写自己的产物；
- 但**流程状态（checkpoint）是 feature 全局的一份**。

于是出现过这样的越界（实测）：

1. ``test.runtime`` 会话收工；
2. 同一个 feature 的 ``test.e2e`` 会话**正在写** ``review/evidence/browser-test.json``
   （写到一半：用例状态还是「无法判定」、截图还没落盘）；
3. ``test.runtime`` 会话的 Stop 门禁按**全局 checkpoint**判定「已经进测试阶段」，
   于是把**整套 e2e 检查**都跑了一遍 —— 报出 8 处 e2e 产物的问题；
4. 拦下文案直接点名 ``review/browser-cases.json`` / ``review/test-data.json`` ……
   模型于是去「补齐」e2e 的产物，**改了另一个节点正在生成的文件**。

根因有两条，缺一不可：

- **门禁口径没分阶段**（Stop 一律跑全量 ``check_all``）；
- **会话不知道自己负责哪个节点**（只能读全局 checkpoint，而 checkpoint 是共享的）。

## 这个模块提供什么

1. ``artifact_owner(path)`` / ``owns_artifact(node_id, path)`` ——
   **产物路径 → 归属节点**。
   事实源是 ``board_core/board_config.json`` 的
   ``workflow.nodes[].artifacts.outputs[].path``（**不另建清单**）。
2. ``node_for_skill(skill)`` —— **skill 名 → 节点 id**。
   同样取自 ``board_config.json`` 的 ``workflow.nodes[].skill``。
3. ``bind_session_node`` / ``session_node`` / ``resolve_session_node`` ——
   **会话 → 节点**。按 ``session_id`` 落盘在 feature 目录里，
   **不依赖全局 checkpoint**。
4. ``node_artifact_paths(node_id)`` / ``node_remedy_hint(node_id)`` ——
   给「该往哪个文件补、怎么补」的文案用。

## 为什么用 session_id 而不是 checkpoint 做绑定

``session_id`` 是宿主给**每个会话**的稳定标识（``hooks/runner.ts`` 写进
stdin 载荷与 ``SESSION_ID`` 环境变量）。同一个 feature 上可以同时跑多个会话
（正是本 bug 的场景），每个会话各有各的节点 —— 只有 session_id 能区分它们。

会话与节点的绑定点是 **skill 生命周期**：Test 节点的 skill 名是
``autodev-test-prepare`` / ``autodev-test-runtime`` / ``autodev-test-e2e`` /
``autodev-test-review`` / ``autodev-test-verify``，一个节点一个 skill，
``board_config.json`` 里 ``workflow.nodes[].skill`` 就是那张对照表。
``hooks/bind_session_node.py``（PreSkillUse / PostSkillUse，matcher
``autodev-test.*``）拿到 ``skill_name`` 后把 ``session_id → node_id`` 记下来。

``resolve_session_node`` 的三个信号按可靠度取：**绑定文件 → 本轮用过的 skill
→ ``hooks.ndjson`` 里这个 session 的 nodeId**。

**读不到绑定时一律退让**（返回空 → 调用方按「不知道归属」处理，不拦）。

只用标准库，要求 Python 3.7+。
"""

import io
import json
import os

#: 会话→节点绑定记录的相对路径（落在 feature 目录下）。
SESSION_NODE_FILE = os.path.join(".runtime", "session-nodes.json")

#: **实测多写者产物** —— 声明只写了一个节点，但**别的节点也确实在写**。
#:
#: ``review/evidence/skipped-tests.json``：
#: ``hooks/ab_compare.py``（``test.runtime`` 的版本回归测试）与
#: ``hooks/record_e2e.py`` / ``hooks/run_e2e_command.py``（``test.e2e``）
#: 都会写它 —— 只按声明拦会**误伤 e2e**。
#:
#: 这里只登记**有代码依据**的多写者，不凭印象加。
EXTRA_OWNERS = {
    "review/evidence/skipped-tests.json": ("test.e2e",),
}

#: **破坏性 / 专用脚本 → 归属节点**（脚本干的事会毁掉某节点的证据，
#: 或者直接产出某节点的产物）。
#:
#: ``hooks/prune_shots.py`` 会**直接删掉** ``review/evidence/screenshots/``
#: 下的截图 —— 那是 ``test.e2e`` 的取证产物。
#:
#: 其余几个是 ``test.e2e`` 节点的产物写入脚本（用例清单、脚本计划、
#: 端到端取证结果、未执行用例登记）。
SCRIPT_OWNERS = {
    "prune_shots.py": "test.e2e",
    "prepare_e2e.py": "test.e2e",
    "record_e2e.py": "test.e2e",
    "run_e2e_command.py": "test.e2e",
    "save_browser_script.py": "test.e2e",
    "finalize_browser_evidence.py": "test.e2e",
}

#: ``board_config.json`` 相对本文件的位置。
BOARD_CONFIG_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "board_config.json",
)

_STRING_TYPES = (str,)


def _read_json(path):
    if not path or not os.path.isfile(path):
        return {}
    try:
        handle = io.open(path, encoding="utf-8")
    except Exception:
        return {}
    try:
        payload = json.load(handle)
    except Exception:
        return {}
    finally:
        handle.close()
    return payload if isinstance(payload, dict) else {}


def _write_json(path, payload):
    """原子写（临时文件 + 替换）。"""
    directory = os.path.dirname(path)
    try:
        if directory and not os.path.isdir(directory):
            os.makedirs(directory)
    except OSError:
        return False
    temporary = path + ".tmp"
    try:
        handle = io.open(temporary, "w", encoding="utf-8")
        try:
            handle.write(json.dumps(payload, ensure_ascii=False, indent=2))
        finally:
            handle.close()
        os.replace(temporary, path)
        return True
    except OSError:
        return False


def _artifact_paths(node):
    """节点声明的产物路径（``artifacts.outputs``）—— 兼容旧 ``artifactDefinitions``。"""
    artifacts = node.get("artifacts")
    if isinstance(artifacts, dict):
        values = artifacts.get("outputs")
    else:
        values = node.get("artifactDefinitions")
    if not isinstance(values, list):
        return []
    result = []
    for item in values:
        if isinstance(item, dict):
            path = item.get("path")
            if isinstance(path, _STRING_TYPES) and path.strip():
                result.append(path.strip())
        elif isinstance(item, _STRING_TYPES) and item.strip():
            result.append(item.strip())
    return result


def _board_nodes():
    """``board_config.json`` 的 ``workflow.nodes``（读不到返回空列表）。"""
    payload = _read_json(BOARD_CONFIG_PATH)
    workflow = payload.get("workflow")
    if not isinstance(workflow, dict):
        return []
    nodes = workflow.get("nodes")
    return nodes if isinstance(nodes, list) else []


def node_ids():
    """看板节点 id 列表（按 ``board_config.json`` 里的顺序）。"""
    return [node.get("id") for node in _board_nodes()
            if isinstance(node, dict) and node.get("id")]


def node_label(node_id):
    """节点 id → 中文标签（读不到退回 id 本身）。"""
    for node in _board_nodes():
        if not isinstance(node, dict) or node.get("id") != node_id:
            continue
        label = node.get("label")
        if isinstance(label, _STRING_TYPES) and label.strip():
            return label.strip()
    return node_id or ""


def node_for_skill(skill):
    """skill 名 → 节点 id（**一个 skill 只对应一个节点**）。

    找不到返回空串 —— 调用方要按「不知道归属」处理，**不要猜**。
    """
    if not skill:
        return ""
    name = skill.strip()
    if not name:
        return ""
    for node in _board_nodes():
        if not isinstance(node, dict):
            continue
        if node.get("skill") == name and node.get("id"):
            return node.get("id")
    return ""


def artifact_owners():
    """产物路径 → 归属节点 id 列表。

    **一个路径可能属于多个节点**（``UI_CONTEXT.json`` 同时被 ``biz.prd``
    与 ``dev.specs`` 声明）—— 调用方要按「多写者」容忍，不要当成越界。
    """
    owners = {}
    for node in _board_nodes():
        if not isinstance(node, dict):
            continue
        node_id = node.get("id")
        if not node_id:
            continue
        for path in _artifact_paths(node):
            owners.setdefault(path, []).append(node_id)
    # **实测多写者** —— 声明里只有一个节点，但别的节点也在写（见 EXTRA_OWNERS）。
    for path, node_ids in EXTRA_OWNERS.items():
        for node_id in node_ids:
            if node_id not in owners.setdefault(path, []):
                owners[path].append(node_id)
    return owners


def _normalize(path):
    if not isinstance(path, _STRING_TYPES):
        return ""
    value = path.strip().replace("\\", "/")
    while value.startswith("./"):
        value = value[2:]
    return value


def artifact_owner(path):
    """产物路径 → 归属节点 id 列表（归一化后精确匹配）。

    读不到声明（路径没被任何节点声明）→ 返回空列表 = **不是任何节点的产物**，
    调用方应放行。
    """
    normalized = _normalize(path)
    if not normalized:
        return []
    owners = artifact_owners()
    direct = owners.get(normalized)
    if direct:
        return list(direct)
    # **目录型声明**（``specs/**/*.md``）—— 命中前缀就算。
    for declared, node_ids in owners.items():
        if "*" not in declared:
            continue
        prefix = declared.split("*", 1)[0].rstrip("/")
        if prefix and normalized.startswith(prefix + "/"):
            return list(node_ids)
    return []


def owns_artifact(node_id, path):
    """``node_id`` 是否是这份产物的归属者之一。"""
    if not node_id:
        return False
    return node_id in artifact_owner(path)


#: **节点 → 「该怎么补」的一句话指引**（给拦下文案用）。
#:
#: **这不是归属事实源** —— 归属一律看 ``board_config.json`` 的
#: ``artifacts.outputs``；这里只是「补这份产物时先跑哪个脚本」的提示。
NODE_REMEDY_HINTS = {
    "test.prepare": (
        u"影响分析用 `hooks/impact_analysis.py` 生成初稿，再把受影响的页面/菜单/按钮补全；"
        u"编译与服务托管在本节点完成 —— 用 `hooks/run_test_pipeline.py --phase prepare` "
        u"（服务必须用 `hooks/start_service.py` 起，不然 Stop 停不掉它）；"
        u"端到端的用例清单与数据前提由 test.e2e 节点写，不是本节点的活。"
    ),
    "test.runtime": (
        u"服务与编译在 test.prepare 节点已经做完，本节点只跑定向单测与版本回归测试 —— "
        u"用 `hooks/run_test_pipeline.py --phase test`（不要重复编译、不要重复起服务）；"
        u"用例记「未执行」一定要写 reason（报告 3.5「未做场景与原因」靠它）。"
    ),
    "test.e2e": (
        u"用例清单写在 `review/browser-cases.json`；"
        u"数据前提按**先查后造**走 —— 造数前先看前端页面有哪些筛选项，"
        u"把要命中的字段与取值写进数据项的 `frontendFilters`；"
        u"只读查一遍记进 `review/evidence/data-probe.json`，查不到就造数"
        u"（造完补 `seed`/`marker`/`cleanup`），通不过才标「不可造」，"
        u"状态写进 `review/test-data.json`；"
        u"用例记「未执行」一定要写 `reason`；"
        u"走逐步模式前先探测宿主回放工具，结论记进 `review/evidence/browser-mode.json`。"
    ),
    "dev.test": (
        u"验收判定写进 `review/evidence/acceptance.json`；"
        u"验证结论写进 `review/evidence/verification.json`。"
    ),
}


def node_remedy_hint(node_id):
    """这个节点的「该怎么补」指引；没有就返回空串。"""
    return NODE_REMEDY_HINTS.get(node_id or "", "")


def node_artifact_paths(node_id):
    """节点自己声明的产物路径（给「该往哪个文件补」的文案用）。"""
    for node in _board_nodes():
        if isinstance(node, dict) and node.get("id") == node_id:
            return list(_artifact_paths(node))
    return []


def node_artifact_specs(node_id):
    """节点声明的产物明细 —— ``[{"path", "label", "required"}, ...]``。

    **为什么要带 ``required``** —— 判「这个节点跑没跑」只能看**必需产物**：
    ``dev.test`` 声明了 ``review.html``（交付报告页本身），报告生成完它一定在；
    拿它判「跑没跑」，任何一轮都会显示成「跑了」。

    事实源仍是 ``board_config.json`` 的 ``artifacts.outputs``（不另建清单）。
    """
    for node in _board_nodes():
        if not isinstance(node, dict) or node.get("id") != node_id:
            continue
        artifacts = node.get("artifacts")
        values = artifacts.get("outputs") if isinstance(artifacts, dict) \
            else node.get("artifactDefinitions")
        result = []
        for item in values or []:
            if isinstance(item, dict):
                path = item.get("path")
                if not isinstance(path, _STRING_TYPES) or not path.strip():
                    continue
                result.append({
                    "path": path.strip(),
                    "label": item.get("label") or path.strip(),
                    "required": bool(item.get("required")),
                })
            elif isinstance(item, _STRING_TYPES) and item.strip():
                result.append({"path": item.strip(), "label": item.strip(),
                               "required": True})
        return result
    return []


def node_for_checkpoint(checkpoint):
    """checkpoint → 节点 id（认不出返回空串）。

    事实源同样是 ``board_config.json`` 的 ``workflow.nodes[].checkpoints``。

    **为什么需要它** —— 命令行脚本（``hooks/evidence_check.py``）拿不到
    ``session_id``，没法用会话绑定判断「本轮是哪个节点」；但 feature 的
    ``state.json`` 里有**当前 checkpoint**，那是全局的一份状态。
    节点收工时跑自检，checkpoint 正好指向那个节点。

    认不出（checkpoint 不属于任何看板节点，例如还在编码阶段）→ 返回空串，
    调用方按「不知道归属」处理。
    """
    if not checkpoint:
        return ""
    value = checkpoint.strip() if isinstance(checkpoint, _STRING_TYPES) else ""
    if not value:
        return ""
    found = []
    for node in _board_nodes():
        if not isinstance(node, dict):
            continue
        node_id = node.get("id")
        if not node_id:
            continue
        for item in node.get("checkpoints") or []:
            if isinstance(item, _STRING_TYPES) and item.strip() == value:
                if node_id not in found:
                    found.append(node_id)
                break
    # **同一个 checkpoint 挂在多个节点上 → 认不准**，返回空串（别猜）。
    return found[0] if len(found) == 1 else ""


def feature_checkpoint(feature_dir):
    """feature 目录 → 当前 checkpoint（读 ``state.json``）；读不到返回空串。

    ``state.json`` 的位置：``<项目目录>/.autobizdevops/state.json``，
    里面 ``features[<特性名>].checkpoint`` 是当前 checkpoint。
    """
    if not feature_dir:
        return ""
    project_dir = os.path.dirname(os.path.dirname(os.path.dirname(feature_dir)))
    payload = _read_json(os.path.join(project_dir, ".autobizdevops", "state.json"))
    features = payload.get("features")
    if not isinstance(features, dict):
        return ""
    record = features.get(os.path.basename(feature_dir))
    if not isinstance(record, dict):
        return ""
    value = record.get("checkpoint")
    return value.strip() if isinstance(value, _STRING_TYPES) else ""


def current_node(feature_dir):
    """**当前轮到哪个节点** —— checkpoint → 节点 id。

    这是**命令行脚本**唯一的节点线索（``hooks/evidence_check.py`` 这类
    没有 session 上下文的入口）。认不出就返回空串，调用方按旧口径走。
    """
    return node_for_checkpoint(feature_checkpoint(feature_dir))


def node_for_skills(skills):
    """一组 skill 名 → 节点 id（**只有一个节点时才认**）。

    一轮里用过多个节点的 skill → 认不准，返回空串（调用方按「不知道归属」
    处理，**不要猜**）。
    """
    found = []
    for skill in skills or []:
        node_id = node_for_skill(skill)
        if node_id and node_id not in found:
            found.append(node_id)
    return found[0] if len(found) == 1 else ""


def session_node_from_log(feature_dir, session_id):
    """从 ``hooks.ndjson`` 里反查 ``session_id`` → nodeId。

    **这是现成的会话→节点事实源** —— ``hooks/state_checkpoint.py`` 推进
    checkpoint 时会把当时的 ``SESSION_ID`` 和节点 id 一起记进
    ``<feature_dir>/hooks.ndjson``。

    局限：只在**推进 checkpoint 时**才写，所以同一个会话的早期轮次查不到；
    同一条日志里出现多个节点 id 时也认不准（一律返回空串）。
    """
    if not feature_dir or not session_id:
        return ""
    path = os.path.join(feature_dir, "hooks.ndjson")
    if not os.path.isfile(path):
        return ""
    found = []
    try:
        handle = io.open(path, encoding="utf-8")
    except Exception:
        return ""
    try:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if not isinstance(record, dict):
                continue
            if record.get("sessionId") != session_id:
                continue
            node_id = record.get("nodeId")
            if isinstance(node_id, _STRING_TYPES) and node_id.strip() \
                    and node_id.strip() not in found:
                found.append(node_id.strip())
    finally:
        handle.close()
    return found[0] if len(found) == 1 else ""


def resolve_session_node(feature_dir, session_id, used_skills=None):
    """**这个会话负责哪个节点** —— 门禁据此决定「该查什么、该拦什么」。

    三个信号，**按可靠度从高到低**：

    1. ``session-nodes.json`` 绑定（``hooks/bind_session_node.py`` 在
       PreSkillUse / PostSkillUse 时按 skill 记下的）—— 最准；
    2. 本轮用过的 skill 名 → 节点（``stop_context.usedSkills``）；
    3. ``hooks.ndjson`` 里这个 session 的 nodeId。

    **一个都拿不到就返回空串** —— 调用方要按「不知道归属」处理：
    **宁可少拦，也不能让一个节点去补另一个节点的产物**。
    """
    node_id = session_node(feature_dir, session_id)
    if node_id:
        return node_id
    node_id = node_for_skills(used_skills)
    if node_id:
        return node_id
    return session_node_from_log(feature_dir, session_id)


def session_node_path(feature_dir):
    """会话→节点绑定记录的文件路径。"""
    if not feature_dir:
        return ""
    return os.path.join(feature_dir, SESSION_NODE_FILE.replace("/", os.sep))


def bind_session_node(feature_dir, session_id, node_id):
    """把 ``session_id`` 记到 ``node_id`` 上（**按会话各记各的**）。

    记不上不算失败 —— 归属信息只是「更准的判断依据」，没有它门禁照旧按
    旧口径走，**不能因为写不进去就把用户的流程卡死**。
    """
    if not feature_dir or not session_id or not node_id:
        return False
    path = session_node_path(feature_dir)
    if not path:
        return False
    records = _read_json(path)
    if not isinstance(records, dict):
        records = {}
    if records.get(session_id) == node_id:
        return True
    records[session_id] = node_id
    return _write_json(path, records)


def session_node(feature_dir, session_id):
    """``session_id`` → 节点 id；没记过返回空串。"""
    if not feature_dir or not session_id:
        return ""
    records = _read_json(session_node_path(feature_dir))
    if not isinstance(records, dict):
        return ""
    value = records.get(session_id)
    if isinstance(value, _STRING_TYPES) and value.strip():
        return value.strip()
    return ""
