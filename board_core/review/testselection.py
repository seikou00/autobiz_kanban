# -*- coding: utf-8 -*-
"""Test 阶段节点选择 —— 单一事实源。

设计稿：``docs/autodev-test-节点拆分方案.md``（v2）。

Test 不再由一张全局的 ``light / standard / deep`` 档位统一控制，而是拆成
5 个依赖闭合的看板节点：

- ``test.prepare``  测试准备（必需；编译构建 + 服务托管都在这个节点产出）
- ``test.e2e``      端到端验证（可选，按适用性启用 / 跳过）
- ``test.review``   代码检视（可选，跑 run_review.py；可跳过并写原因）
- ``test.runtime``  定向测试（可选；复用测试准备已起好的服务，跑定向单测与版本回归测试）
- ``dev.test``      测试验收与收口（必需，deep 质量加码是节点选项）

``light / standard / deep`` 保留为**预设**：只决定节点默认决策与节点选项，
不再绕过用户的显式选择。用户口径入口仍然是 ``review/test-context.json``：

``depth``
    选一个预设（light / standard / deep）。
``testNodes``
    显式节点决策与节点选项（优先级高于 depth 预设）。

``prepare_test.py`` 把解析结果盖章到 ``review/test-scope.json`` 的
``testNodes`` 段，同时继续写 ``depth`` 兼容旧读方。所有门禁与展示都从
:func:`read` 取同一份选择。

只用标准库，要求 Python 3.7+。
"""

import io
import json
import os

from . import testdepth


STRING_TYPES = (str,)

DEFAULT_PRESET = "standard"
ENABLED = "enabled"
SKIPPED = "skipped"
REQUIRED = "required"

#: 节点 id 常量（别处不要再手写字符串）。
PREPARE_NODE = "test.prepare"
RUNTIME_NODE = "test.runtime"
E2E_NODE = "test.e2e"
REVIEW_NODE = "test.review"
VERIFY_NODE = "dev.test"

NODE_ORDER = (PREPARE_NODE, E2E_NODE, REVIEW_NODE, RUNTIME_NODE, VERIFY_NODE)

#: 额外硬证据的规范键 → 产物信息。
#:
#: ``gateClass`` 是**门禁类别名**（``board_core/review/evidence.py`` 的产物→类别
#: 映射），跟 ``key`` 不是同一个命名空间 —— 两者混用会让「被标为必需的证据
#: 不许豁免」这条保护永远不生效（键永远对不上）。
EVIDENCE_ITEMS = {
    "changed-line-coverage": {
        "key": "changed-line-coverage",
        "path": "review/evidence/changed-line-coverage.json",
        "label": "变更行覆盖率",
        "gateClass": "coverage",
    },
    "test-effectiveness": {
        "key": "test-effectiveness",
        "path": "review/evidence/test-effectiveness.json",
        "label": "测试有效性抽查",
        "gateClass": "testEffectiveness",
    },
}
DIFFERENTIAL_EVIDENCE = "differential-test"
DIFFERENTIAL_ITEM = {
    "key": DIFFERENTIAL_EVIDENCE,
    "path": "review/evidence/differential-test.json",
    "label": "版本回归测试",
    "gateClass": "differentialTest",
}

#: 5 个 Test 节点的注册表：策略/豁免/证据/选项默认全部在这里。
NODE_REGISTRY = (
    {
        "id": PREPARE_NODE,
        "label": "测试准备",
        "skill": "autodev-test-prepare",
        "checkpoints": ("test_in_progress", "test_prepare_done"),
        "policy": "required",
        "waives": (),
        "evidence": (
            "review/test-scope.json", "review/test-plan.md",
            "review/prepare-gaps.json",
            # **编译输出与服务进程登记归这个节点** —— 端到端验证紧接在它后面，
            # 端到端要用的服务就是这里起好的。
            "review/processes.json", "review/evidence/compile.txt",
        ),
        "description": "范围 / 影响分析 / 测试方案 / 缺口 / 共享资源只读探测 / 编译构建与服务托管",
    },
    {
        "id": E2E_NODE,
        "label": "端到端验证",
        "skill": "autodev-test-e2e",
        "checkpoints": ("test_e2e_in_progress", "test_e2e_done"),
        "policy": "optional",
        "waives": ("e2eTest", "browserTest"),
        "evidence": (
            "review/browser-cases.json", "review/test-data.json",
            "review/evidence/data-probe.json",
            "review/evidence/browser-mode.json", "review/evidence/browser-test.json",
        ),
        "description": "E2E 整体：用例设计 / 数据探索与造数 / 脚本与回放 / 截图证据",
    },
    {
        "id": REVIEW_NODE,
        "label": "代码检视",
        "skill": "autodev-test-review",
        "checkpoints": ("test_review_in_progress", "test_review_done"),
        "policy": "optional",
        # **归属本节点的证据类别** —— 节点不在本轮流程里（创建时没勾）
        # 或被人明确跳过时，这些类别一并豁免（没人产出，就别点名要）。
        "waives": ("independentReview",),
        "evidence": (
            "review/review.json", "review/summary.json",
            "CODE_REVIEW.md",
        ),
        "description": "代码检视：运行 hooks/run_review.py 扫描本次改动，生成检视结果与中间版报告；可选，跳过须写原因",
    },
    {
        "id": RUNTIME_NODE,
        "label": "定向测试",
        "skill": "autodev-test-runtime",
        "checkpoints": ("test_runtime_in_progress", "test_runtime_done"),
        # **可跳过** —— 服务与编译在「测试准备」节点已经做完，这个节点只做
        # 定向单测与版本回归测试；用户不想要定向单测时可以跳过（须写原因）。
        "policy": "optional",
        # 编译 / 单测 / 版本回归测试都是**这个节点产出**的（见
        # ``gate.GATE_CLASS_OWNERS``）—— 它不跑，这些证据就没人产出。
        "waives": ("compile", "unitTest", "differentialTest", "abCompare"),
        "evidence": (
            "review/evidence/unit-test.json",
            "review/evidence/differential-test.json",
        ),
        "description": "定向单测与版本回归测试（复用测试准备已起好的服务）；可跳过",
    },
    {
        "id": VERIFY_NODE,
        "label": "测试验收与收口",
        "skill": "autodev-test-verify",
        "checkpoints": ("test_verify_in_progress", "test_done"),
        "policy": "required",
        # 验收判定 / 质量底线 / 新鲜验证 / 测试有效性 / 运行时检查 / 覆盖率
        # 都是**这个节点产出**的（见 ``gate.GATE_CLASS_OWNERS``）。
        "waives": (
            "acceptance", "qualityFloor", "freshVerification",
            "testEffectiveness", "runtimeCheck", "coverage",
        ),
        "evidence": (
            "review/evidence/verification.json",
            "review/evidence/acceptance.json",
        ),
        "description": "接口到库验证 / 验收判定 / 证据自检 / deep 质量加码 / 五块总结",
    },
)

_BY_ID = dict((item["id"], item) for item in NODE_REGISTRY)

#: 节点选项定义（用于校验与报错提示）。
OPTION_DEFINITIONS = {
    RUNTIME_NODE: {
        "ab": ("enabled", "skipped", "required"),
        "abReason": "str",
    },
    E2E_NODE: {
        "required": "bool",
    },
    VERIFY_NODE: {
        "extraEvidence": "extraEvidence",
    },
}

NODE_OPTION_DEFAULTS = {
    RUNTIME_NODE: {"ab": "enabled", "abReason": ""},
    E2E_NODE: {"required": False},
    VERIFY_NODE: {"extraEvidence": []},
}


def node_ids():
    return list(NODE_ORDER)


def node_definition(node_id):
    item = _BY_ID.get(node_id)
    return dict(item) if item else None


def checkpoints_for(node_id):
    item = _BY_ID.get(node_id)
    return list(item["checkpoints"]) if item else []


def all_test_checkpoints():
    result = []
    for item in NODE_REGISTRY:
        result.extend(item["checkpoints"])
    return result


def _read_json(path):
    if not path or not os.path.isfile(path):
        return {}
    try:
        handle = io.open(path, encoding="utf-8")
    except Exception:
        return {}
    try:
        payload = json.loads(handle.read())
    except Exception:
        return {}
    finally:
        handle.close()
    return payload if isinstance(payload, dict) else {}


def _scope_context_triggers(scope):
    """从 scope / targets / prepare-gaps 判「这次有没有 E2E 适用性」。"""
    if not isinstance(scope, dict):
        return False, ""
    frontend = scope.get("frontend") if isinstance(scope.get("frontend"), dict) else {}
    changed = [item for item in (frontend.get("changedFiles") or []) if isinstance(item, str)]
    if changed:
        return True, "本次有前端改动（%d 个文件）" % len(changed)
    return False, ""


def _feature_e2e_trigger(feature_dir, scope=None):
    """自动判定 ``test.e2e`` 是否适用：前端改动或后端用户可见输出。"""
    if not feature_dir:
        return False, "本次无前端改动且无用户可见输出"
    scope = scope if isinstance(scope, dict) else _read_json(testdepth.scope_path(feature_dir))
    triggered, reason = _scope_context_triggers(scope)
    if triggered:
        return True, reason
    targets = _read_json(os.path.join(feature_dir, "review", "test-targets.json"))
    browser = targets.get("browser") if isinstance(targets.get("browser"), dict) else {}
    if browser.get("userVisibleOutput") is True:
        return True, "声明了 browser.userVisibleOutput=true"
    gaps = _read_json(os.path.join(feature_dir, "review", "prepare-gaps.json"))
    uv = gaps.get("userVisibleOutput") if isinstance(gaps.get("userVisibleOutput"), dict) else {}
    if uv.get("visible") is True:
        return True, "后端改动里识别到用户可见输出"
    if isinstance(scope, dict):
        uv = scope.get("userVisibleOutput") if isinstance(scope.get("userVisibleOutput"), dict) else {}
        if uv.get("visible") is True:
            return True, "后端改动里识别到用户可见输出"
    return False, "本次无前端改动且无用户可见输出"


def _preset_selection(level, feature_dir=None, scope=None):
    """三档预设 → 完整选择（与旧 testdepth 行为逐条等价）。"""
    level = level if level in ("light", "standard", "deep") else DEFAULT_PRESET
    depth_desc = testdepth.describe(level)
    e2e_enabled, e2e_reason = _feature_e2e_trigger(feature_dir, scope=scope)

    decisions = {
        PREPARE_NODE: {"state": ENABLED, "policy": "required"},
        E2E_NODE: {"state": ENABLED if e2e_enabled else SKIPPED,
                   "policy": "optional",
                   "reason": e2e_reason if not e2e_enabled else ""},
        REVIEW_NODE: {"state": ENABLED, "policy": "optional", "reason": ""},
        RUNTIME_NODE: {"state": ENABLED, "policy": "optional", "reason": ""},
        VERIFY_NODE: {"state": ENABLED, "policy": "required"},
    }
    options = {
        RUNTIME_NODE: {"ab": "enabled", "abReason": ""},
        E2E_NODE: {"required": False},
        VERIFY_NODE: {"extraEvidence": []},
    }
    if level == testdepth.LIGHT:
        decisions[E2E_NODE] = {
            "state": SKIPPED, "policy": "optional",
            "reason": "本轮测试预设=轻量，端到端允许不做",
        }
        options[RUNTIME_NODE] = {
            "ab": "skipped", "abReason": "本轮测试预设=轻量，版本回归测试允许不做",
        }
    elif level == testdepth.DEEP:
        options[RUNTIME_NODE] = {"ab": REQUIRED, "abReason": ""}
        options[VERIFY_NODE] = {
            "extraEvidence": ["changed-line-coverage", "test-effectiveness"],
        }
    selection = {
        "preset": level,
        "source": "default",
        "raw": "",
        "custom": False,
        "decisions": decisions,
        "options": options,
        "required": [PREPARE_NODE, VERIFY_NODE],
        "waivedClasses": list(depth_desc.get("skippableClasses") or []),
        "requiredEvidence": [],
        "problems": [],
        "problem": "",
        "depth": depth_desc,
    }
    _finalize(selection)
    return selection


def _clean_state(value):
    if not isinstance(value, STRING_TYPES):
        return ""
    text = value.strip().lower()
    mapping = {
        "enabled": ENABLED, "enable": ENABLED, "on": ENABLED, "true": ENABLED,
        "启用": ENABLED, "开启": ENABLED, "做": ENABLED,
        "skipped": SKIPPED, "skip": SKIPPED, "off": SKIPPED, "false": SKIPPED,
        "跳过": SKIPPED, "不做": SKIPPED, "disabled": SKIPPED,
    }
    return mapping.get(text, "")


def _normalize_depth_value(raw):
    if isinstance(raw, STRING_TYPES):
        return raw.strip(), testdepth.normalize(raw)
    if isinstance(raw, dict):
        value = raw.get("level") or raw.get("depth") or ""
        if isinstance(value, STRING_TYPES):
            return value.strip(), testdepth.normalize(value)
    return "", ""


def _parse_testnodes_input(raw, selection, source_label):
    """把用户 / 盖章的 ``testNodes`` 解析进 selection。"""
    if raw is None:
        return
    if not isinstance(raw, dict):
        selection["problems"].append("testNodes 必须是对象")
        return
    custom = False
    if isinstance(raw.get("decisions"), dict):
        # 已盖章的机器形状（scope 快照）。
        decisions = raw.get("decisions") or {}
        # **哪些节点是人明确决定的** —— 快照里带着这个清单。
        # 预设自动判定「本次不适用」的跳过不算人决定的 → 不放宽门禁。
        explicit_nodes = raw.get("explicitNodes")
        if not isinstance(explicit_nodes, list):
            explicit_nodes = _legacy_explicit_nodes(decisions)
        selection["explicitNodes"] = [str(item) for item in explicit_nodes
                                      if str(item) in _BY_ID]
        for node_id, entry in decisions.items():
            if node_id not in _BY_ID:
                selection["problems"].append("未知测试节点: %s" % node_id)
                continue
            if not isinstance(entry, dict):
                selection["problems"].append("测试节点 %s 的决策格式无效" % node_id)
                continue
            state = _clean_state(entry.get("state"))
            if not state:
                selection["problems"].append(
                    "测试节点 %s 的状态无效: %s" % (node_id, entry.get("state")))
                continue
            selection["decisions"][node_id] = {
                "state": state,
                "policy": _BY_ID[node_id]["policy"],
                "reason": str(entry.get("reason") or "").strip(),
            }
            # stamped 快照的 custom 以 raw.custom 为准（预设自动跳过不是自定义）。
        options_raw = raw.get("options")
        if isinstance(options_raw, dict):
            _merge_options(options_raw, selection)
        if raw.get("options"):
            custom = True
        if "custom" in raw:
            selection["custom"] = bool(raw.get("custom"))
        elif custom:
            # 旧盖章形状没有 custom 字段：只有当决策与当前预设默认明显不同
            # （比如非预设的跳过或选项覆盖）才按自定义处理。
            selection["custom"] = bool(
                raw.get("options")
                or any(isinstance(entry, dict) and entry.get("reason")
                       and entry.get("state") == SKIPPED
                       and "预设" not in str(entry.get("reason"))
                       for entry in decisions.values())
            )
        return

    top_reason = str(raw.get("reason") or "").strip()
    touched = []
    for key, value in raw.items():
        if key == "options":
            if not isinstance(value, dict):
                selection["problems"].append("testNodes.options 必须是对象")
                continue
            _merge_options(value, selection)
            custom = True
            continue
        if key in ("reason", "note", "preset", "source", "decisions",
                   "required", "waivedClasses", "requiredEvidence", "custom"):
            # 盖章形状里可能夹带的元字段，不当成节点决策。
            if key == "decisions" or key == "options":
                continue
            continue
        if key not in _BY_ID:
            selection["problems"].append("未知测试节点: %s" % key)
            continue
        entry_reason = ""
        if isinstance(value, dict):
            entry_reason = str(value.get("reason") or "").strip()
            state_raw = value.get("state", value.get("decision", value.get("enabled")))
            if isinstance(state_raw, bool):
                state = ENABLED if state_raw else SKIPPED
            else:
                state = _clean_state(state_raw)
            # 节点内联选项（兼容写法：{state, ab, abReason}）
            inline_opts = {k: v for k, v in value.items()
                           if k not in ("state", "decision", "enabled", "reason")}
            if inline_opts and key in OPTION_DEFINITIONS:
                _merge_option_node(key, inline_opts, selection)
            if not state and not inline_opts:
                selection["problems"].append(
                    "测试节点 %s 的状态无效: %s" % (key, value))
                continue
            if not state:
                continue
        else:
            state = _clean_state(value)
            if not state:
                selection["problems"].append(
                    "测试节点 %s 的状态无效: %s" % (key, value))
                continue
        if not entry_reason and state == SKIPPED and top_reason:
            entry_reason = top_reason
        selection["decisions"][key] = {
            "state": state,
            "policy": _BY_ID[key]["policy"],
            "reason": entry_reason,
        }
        touched.append(key)
        custom = True

    if touched:
        selection["explicitNodes"] = touched
    if custom:
        selection["custom"] = True


def _legacy_explicit_nodes(decisions):
    """旧快照（没有 ``explicitNodes``）→ 猜哪些跳过是人决定的。

    **只认「写清了原因、且不是预设措辞」的跳过** —— 猜错的后果是
    该查的证据不查（门禁被放宽），所以宁可漏判不误判。
    """
    result = []
    for node_id, entry in (decisions or {}).items():
        if not isinstance(entry, dict) or entry.get("state") != SKIPPED:
            continue
        reason = str(entry.get("reason") or "").strip()
        if not reason or u"预设" in reason or u"本次无前端改动" in reason \
                or u"无用户可见输出" in reason:
            continue
        result.append(str(node_id))
    return result


def _merge_options(raw, selection):
    if not isinstance(raw, dict):
        selection["problems"].append("testNodes.options 必须是对象")
        return
    for node_id, node_opts in raw.items():
        if node_id not in OPTION_DEFINITIONS:
            selection["problems"].append("未知节点选项: %s" % node_id)
            continue
        if not isinstance(node_opts, dict):
            selection["problems"].append("节点 %s 的选项必须是对象" % node_id)
            continue
        _merge_option_node(node_id, node_opts, selection)
        selection["custom"] = True


def _merge_option_node(node_id, node_opts, selection):
    allowed = OPTION_DEFINITIONS.get(node_id) or {}
    current = selection["options"].setdefault(node_id, {})
    for key, value in node_opts.items():
        if key not in allowed:
            selection["problems"].append("节点 %s 存在未知选项: %s" % (node_id, key))
            continue
        kind = allowed[key]
        if kind == "str":
            if not isinstance(value, STRING_TYPES):
                selection["problems"].append("节点选项 %s.%s 必须是字符串" % (node_id, key))
                continue
            current[key] = value.strip()
        elif kind == "bool":
            if not isinstance(value, bool):
                selection["problems"].append("节点选项 %s.%s 必须是 true/false" % (node_id, key))
                continue
            current[key] = value
        elif isinstance(kind, tuple):
            # ``required`` 是版本回归测试选项的合法取值，但不属于 ``_clean_state`` 的
            # 节点状态词表；选项取值按原词在允许集合里归一化。
            state = _clean_state(value)
            if not state and isinstance(value, STRING_TYPES):
                raw_value = value.strip().lower()
                if raw_value in kind:
                    state = raw_value
            if not state or state not in kind:
                selection["problems"].append(
                    "节点选项 %s.%s 取值无效: %s（允许 %s）"
                    % (node_id, key, value, " / ".join(kind)))
                continue
            current[key] = state
        elif kind == "extraEvidence":
            if value is None:
                value = []
            if not isinstance(value, list):
                selection["problems"].append("节点选项 %s.%s 必须是数组" % (node_id, key))
                continue
            cleaned = []
            for item in value:
                if not isinstance(item, STRING_TYPES):
                    selection["problems"].append(
                        "节点选项 %s.%s 含非法项: %r" % (node_id, key, item))
                    continue
                name = item.strip()
                if name not in EVIDENCE_ITEMS:
                    selection["problems"].append(
                        "节点选项 %s.%s 含未知证据项: %s" % (node_id, key, name))
                    continue
                if name not in cleaned:
                    cleaned.append(name)
            current[key] = cleaned


def _finalize(selection):
    """根据 decisions / options 计算 required / waived / requiredEvidence。"""
    options = selection.setdefault("options", {})
    for node_id, defaults in NODE_OPTION_DEFAULTS.items():
        bucket = options.setdefault(node_id, {})
        for key, value in defaults.items():
            if key not in bucket:
                bucket[key] = list(value) if isinstance(value, list) else value
    decisions = selection["decisions"]
    # 节点决策必须完整（5 个节点）。
    for node_id, spec in _BY_ID.items():
        entry = decisions.get(node_id)
        if not isinstance(entry, dict):
            decisions[node_id] = {
                "state": ENABLED, "policy": spec["policy"], "reason": "",
            }
            continue
        entry["policy"] = spec["policy"]

    required = [node_id for node_id, spec in _BY_ID.items()
                if spec["policy"] == "required"]
    # test.e2e 可选，但选项 required=true 时进入动态 required。
    if options.get(E2E_NODE, {}).get("required") is True:
        required.append(E2E_NODE)

    # **「缺席」与「跳过」是两件事** ——
    # - 缺席（创建特性时没勾这个节点）→ 节点根本不在本轮流程里，
    #   「必需节点不能跳过」这条报错不适用（没人要求它做），它也不进 required；
    # - 跳过（节点在流程里，人决定不做）→ 必需节点仍然报错。
    required = [node_id for node_id in required if not _is_absent(decisions, node_id)]

    # 显式跳过必需节点 → 不静默接受。
    for node_id in required:
        entry = decisions.get(node_id) or {}
        if entry.get("state") == SKIPPED:
            message = "必需节点不能跳过: %s" % node_id
            if message not in selection["problems"]:
                selection["problems"].append(message)

    # 跳过可选节点须写明原因（预设自动跳过已带原因）。
    e2e_decision = decisions.get(E2E_NODE) or {}
    if e2e_decision.get("state") == SKIPPED and not e2e_decision.get("reason"):
        message = "跳过 test.e2e 需写明原因（reason）"
        if message not in selection["problems"]:
            selection["problems"].append(message)
    review_decision = decisions.get(REVIEW_NODE) or {}
    if review_decision.get("state") == SKIPPED and not review_decision.get("reason"):
        message = "跳过 test.review 需写明原因（reason）"
        if message not in selection["problems"]:
            selection["problems"].append(message)

    # 节点选项联动：extraEvidence 含 test-effectiveness → 版本回归测试必须 required。
    extra = list(options.get(VERIFY_NODE, {}).get("extraEvidence") or [])
    ab = options.get(RUNTIME_NODE, {}).get("ab") or "enabled"
    if "test-effectiveness" in extra:
        if ab == SKIPPED:
            message = ("节点选项冲突：dev.test.extraEvidence 需要版本回归测试，"
                       "但 test.runtime.ab=skipped")
            if message not in selection["problems"]:
                selection["problems"].append(message)
        else:
            options[RUNTIME_NODE]["ab"] = REQUIRED
            ab = REQUIRED
    if ab == SKIPPED:
        # **运行时节点本身被跳过时，版本回归测试选项没有意义**（忽略，不报冲突）——
        # 与设计稿一致：先判节点，再判选项。
        if decisions.get(RUNTIME_NODE, {}).get("state") != SKIPPED \
                and not (options.get(RUNTIME_NODE, {}).get("abReason") or "").strip():
            message = "test.runtime.ab=skipped 需写明 abReason"
            if message not in selection["problems"]:
                selection["problems"].append(message)

    # 豁免类别：**节点被跳过 → 该节点负责的证据类别一律豁免**（规则本身）。
    #
    # 以前这条挂在 ``custom`` 标志上，于是出现「一边放行、一边仍点名缺证据」：
    # preflight 按节点跳过豁免了，gate 却因为 ``custom`` 为假仍要求那类证据。
    # 豁免只看「节点是否被跳过」+「该跳过是否被确认」，不再看 ``custom``。
    preset = selection.get("preset") or DEFAULT_PRESET
    preset_classes = list(testdepth.describe(preset).get("skippableClasses") or [])
    waived = list(preset_classes)
    # **节点级豁免只认「被人明确决定不做」的跳过**：
    # - 用户在 testNodes 里点了跳过，或看板「跳过当前节点」按钮按过 → 豁免；
    # - 预设**自动判定**跳过（本次不适用）→ 不豁免 —— 那只是「这次没这个需求」，
    #   不是「人决定不做」，门禁该查的还得查（否则开了浏览器端到端却不校验
    #   pageStep 这类检查会被整体绕开）。
    explicit_nodes = set(selection.get("explicitNodes") or ())
    for node_id, spec in _BY_ID.items():
        if (decisions.get(node_id) or {}).get("state") != SKIPPED:
            continue
        if node_id not in explicit_nodes:
            continue
        if spec.get("policy") == "required" and not _is_absent(decisions, node_id):
            # 必需节点被跳过是错误（上面已报）—— 不因此放宽门禁。
            continue
        for cls in spec.get("waives") or ():
            if cls not in waived:
                waived.append(cls)
    if ab == SKIPPED and "abCompare" not in waived:
        waived.append("abCompare")
    # **预设展开的豁免**（与旧 testdepth 逐条等价）与**节点级豁免**分开记 ——
    # 前者是档位语义，后者是「这个节点确定不跑」的事实。
    selection["presetWaivedClasses"] = preset_classes
    selection["waivedClasses"] = waived
    selection["required"] = required

    required_evidence = []
    for key in extra:
        item = EVIDENCE_ITEMS.get(key)
        if item and item["path"] not in [entry["path"] for entry in required_evidence]:
            required_evidence.append(dict(item))
    if ab == REQUIRED:
        if DIFFERENTIAL_ITEM["path"] not in [entry["path"] for entry in required_evidence]:
            required_evidence.append(dict(DIFFERENTIAL_ITEM))
    selection["requiredEvidence"] = required_evidence

    # 兼容字段：extraEvidence 列表（旧 testdepth.extra_evidence 口径）。
    selection["extraEvidence"] = [dict(item) for item in required_evidence]

    problems = selection.get("problems") or []
    selection["problem"] = "；".join(problems)
    selection["enabled"] = [node_id for node_id in NODE_ORDER
                            if decisions.get(node_id, {}).get("state") == ENABLED]
    selection["skipped"] = [node_id for node_id in NODE_ORDER
                            if decisions.get(node_id, {}).get("state") == SKIPPED]


def _apply_explicit(selection, raw, source_label):
    _parse_testnodes_input(raw, selection, source_label)
    # 显式选择后重新计算派生字段。
    _finalize(selection)
    return selection


def resolve(context=None, scope=None, feature_dir=None):
    """按优先级解析选择：context 显式 > context depth > scope 快照 > 默认。"""
    if isinstance(context, STRING_TYPES) and scope is None and feature_dir is None:
        feature_dir = context
        context = None
    if context is None and feature_dir:
        context = _read_json(testdepth.context_path(feature_dir))
    if scope is None and feature_dir:
        scope = _read_json(testdepth.scope_path(feature_dir))
    context = context if isinstance(context, dict) else {}
    scope = scope if isinstance(scope, dict) else {}

    context_depth_raw, context_level = _normalize_depth_value(context.get("depth"))
    scope_depth_raw, scope_level = _normalize_depth_value(scope.get("depth"))
    context_tn = context.get("testNodes") if isinstance(context.get("testNodes"), dict) else None
    scope_tn = scope.get("testNodes") if isinstance(scope.get("testNodes"), dict) else None
    scope_tn_source = ""
    if isinstance(scope_tn, dict):
        scope_tn_source = str(scope_tn.get("source") or "").strip().lower()
    scope_depth_source = str((scope.get("depth") or {}).get("source") or "").strip().lower() \
        if isinstance(scope.get("depth"), dict) else ""
    scope_depth_explicit = bool(scope_depth_raw.strip()) and scope_depth_source != "default"
    scope_tn_explicit = scope_tn is not None and scope_tn_source != "default"
    context_depth_explicit = bool(context_depth_raw.strip())

    # **scope 快照记着「这份选择当初从哪来」**（context = 用户自己写的，
    # preset = 预设展开的）。用户后来把 context 里的 testNodes 删了想反悔 →
    # 旧快照不该再把他钉在旧选择上。
    scope_tn_origin = str(scope_tn.get("origin") or "").strip().lower() \
        if isinstance(scope_tn, dict) else ""
    dropped_snapshot = False
    if scope_tn_explicit and scope_tn_origin == "context" and context_tn is None:
        scope_tn_explicit = False
        dropped_snapshot = True

    # 选择 base preset。
    if context_tn is not None:
        base_level = context_level or (scope_level if scope_depth_explicit else "") or DEFAULT_PRESET
        if context_depth_explicit and not context_level:
            base_level = DEFAULT_PRESET
    elif context_depth_explicit:
        base_level = context_level or DEFAULT_PRESET
    elif scope_tn_explicit:
        base_level = (str(scope_tn.get("preset") or "").strip() or
                      (scope_level if scope_depth_explicit else "") or DEFAULT_PRESET)
    elif scope_depth_explicit:
        base_level = scope_level or DEFAULT_PRESET
    else:
        base_level = DEFAULT_PRESET

    if base_level not in testdepth._BY_LEVEL:
        base_level = DEFAULT_PRESET
    selection = _preset_selection(base_level, feature_dir=feature_dir, scope=scope)

    # source / raw。
    if context_tn is not None:
        selection["source"] = "context"
        selection["raw"] = "testNodes"
        _parse_testnodes_input(context_tn, selection, "context")
    elif context_depth_explicit:
        selection["source"] = "context"
        selection["raw"] = context_depth_raw.strip()
    elif scope_tn_explicit:
        selection["source"] = "scope"
        selection["raw"] = "testNodes"
        _parse_testnodes_input(scope_tn, selection, "scope")
    elif scope_depth_explicit:
        selection["source"] = "scope"
        selection["raw"] = scope_depth_raw.strip()
    else:
        selection["source"] = "default"
        selection["raw"] = ""
        # scope 里 source=default 的旧盖章不覆盖标准预设。
        if scope_depth_raw.strip() and scope_depth_source == "default" and not scope_level:
            pass
    _finalize(selection)
    selection["has_testnodes"] = bool(context_tn is not None or scope_tn is not None)

    # **深度取值合法性统一判一次** —— 以前只在「没写 testNodes」的分支里判，
    # 于是「depth 写错 + 同时写了 testNodes」时错值被静默吞掉，
    # scope.depth 盖成 standard，用户以为按 deep 跑其实两样硬证据全没了。
    for raw_value, level, label in (
            (context_depth_raw, context_level, u"review/test-context.json"),
            (scope_depth_raw, scope_level, u"review/test-scope.json")):
        if raw_value.strip() and not level:
            message = (u"无法识别的测试深度：%s（只认 light / standard / deep）"
                       % raw_value.strip())
            if message not in selection["problems"]:
                selection["problems"].append(message)

    # **显式 / 自定义 / 谁决定的** —— 三个概念拆开：
    # - ``explicit``   用户写过**非空**的选择（空的 ``testNodes: {}`` 不算）；
    # - ``custom``     与预设默认不同（等价于「用户自己选过」，保留旧字段名）；
    # - ``decided_by`` user / scope / preset —— 谁决定跳过。
    content = _has_selection_content(context_tn) or \
        (scope_tn_explicit and _has_selection_content(scope_tn))
    selection["explicit"] = bool(content)
    selection["custom"] = bool(content)
    # **档位是人自己选的吗** —— 选了「轻量」就是人决定「这次端到端允许不做」，
    # 这与「自动判定不适用」不同。
    selection["preset_explicit"] = bool(context_depth_explicit or scope_depth_explicit)
    if content:
        selection["decided_by"] = "user"
    elif scope_tn_explicit:
        selection["decided_by"] = "scope"
    else:
        selection["decided_by"] = "preset"
    if dropped_snapshot:
        selection["problems"].append(
            u"检测到 testNodes 被删除（review/test-scope.json 里还留着旧快照）—— "
            u"本次按预设口径执行；要沿用上次的节点选择，请把它写回 "
            u"review/test-context.json 的 testNodes。")

    # **运行时跳过（看板跳过按钮）也要带来豁免** —— 与「选择里跳过」同权，
    # 而且它是人按下的按钮，不需要再等一次显式确认。
    # **自定义模板下没进流程的节点同样算「这轮不做」** —— 先落成跳过，
    # 再由 _finalize 把它负责的证据类别一并豁免（门禁不会点名要没人产出的证据）。
    _apply_workflow_scope(selection, feature_dir)
    _finalize(selection)
    _apply_runtime_waivers(selection, feature_dir)
    # depth 描述同步（供展示）。
    selection["depth"] = testdepth.describe(selection["preset"])
    return selection


def _has_selection_content(raw):
    """这份 testNodes 有没有**实质内容**（空对象不算用户选过）。"""
    if not isinstance(raw, dict):
        return False
    decisions = raw.get("decisions")
    if isinstance(decisions, dict) and decisions:
        return True
    options = raw.get("options")
    if isinstance(options, dict) and options:
        return True
    return any(key in _BY_ID for key in raw)


def _apply_runtime_waivers(selection, feature_dir):
    """运行时跳过的节点 → 它负责的证据类别一并豁免。"""
    if not feature_dir or not isinstance(selection, dict):
        return
    waived = list(selection.get("waivedClasses") or [])
    for node_id in runtime_skipped_nodes(feature_dir):
        spec = _BY_ID.get(node_id)
        if not spec or spec.get("policy") == "required":
            continue
        for cls in spec.get("waives") or ():
            if cls not in waived:
                waived.append(cls)
    selection["waivedClasses"] = waived


def read(feature_dir):
    """读取 feature 的测试节点选择（单一事实源）。"""
    return resolve(feature_dir=feature_dir)


def stamp_shape(selection):
    return {
        "preset": selection.get("preset") or DEFAULT_PRESET,
        "source": selection.get("source") or "default",
        # **这份选择当初从哪来** —— 用户自己写的（context）还是预设展开的。
        # 用户后来删掉 context 里的 testNodes 时，靠它判断旧快照该不该继续生效。
        "origin": "context" if selection.get("source") == "context" else "preset",
        "custom": bool(selection.get("custom")),
        # **哪些节点是人明确决定的** —— 预设自动跳过的节点不在里面。
        "explicitNodes": [str(item) for item in (selection.get("explicitNodes") or ())],
        "decisions": json.loads(json.dumps(selection.get("decisions") or {}, ensure_ascii=False)),
        "options": json.loads(json.dumps(selection.get("options") or {}, ensure_ascii=False)),
        "required": list(selection.get("required") or []),
        "waivedClasses": list(selection.get("waivedClasses") or []),
        "presetWaivedClasses": list(selection.get("presetWaivedClasses") or []),
        "requiredEvidence": [dict(item) for item in (selection.get("requiredEvidence") or [])],
    }


def stamp(scope, feature_dir=None):
    """把解析结果盖章进 ``scope``（就改成 testNodes + depth），返回选择。"""
    if not isinstance(scope, dict):
        return read(feature_dir) if feature_dir else _preset_selection(DEFAULT_PRESET)
    context = _read_json(testdepth.context_path(feature_dir)) if feature_dir else {}
    selection = resolve(context=context, scope=scope, feature_dir=feature_dir)
    scope["testNodes"] = stamp_shape(selection)
    depth_desc = testdepth.describe(selection.get("preset") or DEFAULT_PRESET)
    depth_desc["source"] = selection.get("source") or "default"
    if selection.get("problem"):
        depth_desc["problem"] = selection["problem"]
    scope["depth"] = depth_desc
    return selection


def stamp_scope(feature_dir):
    """读 ``test-scope.json`` → 盖章 → 落盘；scope 不存在时只读不造。"""
    path = testdepth.scope_path(feature_dir)
    scope = _read_json(path)
    if not scope:
        return read(feature_dir)
    selection = stamp(scope, feature_dir)
    try:
        from . import safewrite
        safewrite.atomic_write_json(path, scope)
    except Exception:
        pass
    return selection


# ── 查询函数（门禁与展示统一入口）─────────────────────────────────────


def _looks_like_depth(value):
    return isinstance(value, dict) and "waivedClasses" not in value \
        and "decisions" not in value and "required" not in value and "level" in value


def allows_skip(selection, class_name):
    if _looks_like_depth(selection):
        return testdepth.allows_skip(selection, class_name)
    if not isinstance(selection, dict):
        return False
    if class_name in (selection.get("waivedClasses") or []):
        return True
    # 被显式标为 required 的证据类别不允许跳过。
    # **键名空间要对齐**：``requiredEvidence`` 里的 ``key`` 是规范键
    # （``test-effectiveness``），门禁类别名是 ``testEffectiveness`` ——
    # 只比 key 会永远不相等，这条保护形同虚设。
    for item in selection.get("requiredEvidence") or []:
        if not isinstance(item, dict):
            continue
        if class_name in (item.get("gateClass"), item.get("key")):
            return False
    return False


def extra_evidence(selection):
    if _looks_like_depth(selection):
        return testdepth.extra_evidence(selection)
    if not isinstance(selection, dict):
        return []
    items = selection.get("requiredEvidence")
    if isinstance(items, list):
        return [dict(item) for item in items if isinstance(item, dict)]
    return [dict(item) for item in (selection.get("extraEvidence") or [])
            if isinstance(item, dict)]


def required_nodes(selection):
    if not isinstance(selection, dict):
        return [PREPARE_NODE, RUNTIME_NODE, VERIFY_NODE]
    return [str(item) for item in (selection.get("required") or [])]


def enabled_nodes(selection):
    if not isinstance(selection, dict):
        return []
    return [str(item) for item in (selection.get("enabled") or [])
            if isinstance(selection.get("decisions"), dict)
            and (selection["decisions"].get(item) or {}).get("state") == ENABLED]


def skipped_nodes(selection):
    if not isinstance(selection, dict):
        return []
    return [str(item) for item in (selection.get("skipped") or [])]


def node_state(selection, node_id):
    if not isinstance(selection, dict):
        return ""
    entry = (selection.get("decisions") or {}).get(node_id)
    if isinstance(entry, dict):
        return str(entry.get("state") or "")
    return ""


def node_skip_reason(selection, node_id):
    if not isinstance(selection, dict):
        return ""
    entry = (selection.get("decisions") or {}).get(node_id)
    return str(entry.get("reason") or "") if isinstance(entry, dict) else ""


# ── 运行时跳过（看板「跳过当前节点」按钮）──────────────────────────────
#
# **两个来源必须一起看**：选择（testNodes 决策）与运行时跳过记录。
# 以前 preflight / gate 只看选择，看板按钮跳过后收工仍报「缺 E2E 产物」，
# 而 summary 又看两个来源 —— 同一件事三套口径。


def _state_record(feature_dir):
    """feature 目录 → 项目 ``state.json`` 里这条 feature 的记录。

    **统一走 ``teststage``** —— 「这条 feature 的记录」只有一处实现，
    别在两个模块里各读一遍 ``state.json``（读法一漂移，两边就对不上了）。
    """
    from . import teststage

    return teststage.record_for_feature(feature_dir)


def runtime_skipped_nodes(feature_dir):
    """运行时跳过的节点 id 列表（看板跳过按钮写进 state 记录的那些）。"""
    record = _state_record(feature_dir)
    raw = record.get("workflowSkippedNodes")
    if not isinstance(raw, list):
        return []
    return [str(item).strip() for item in raw
            if isinstance(item, str) and item.strip()]


def runtime_skip_reasons(feature_dir):
    """运行时跳过的原因 → ``{节点 id: 原因}``。"""
    record = _state_record(feature_dir)
    raw = record.get("workflowSkipReasons")
    return raw if isinstance(raw, dict) else {}


#: 「这个节点根本不在本轮流程里」时写下的跳过原因。
ABSENT_NODE_REASON = u"本轮流程未包含该节点（创建特性时未勾选）"


def _is_absent(decisions, node_id):
    """这个节点是不是**缺席**（创建特性时没勾，压根不在本轮流程里）。

    **缺席 ≠ 跳过** ——

    - 缺席：节点不在流程里，没有人会去做它（不报错、不进 required，
      但它负责的证据类别要豁免 —— 没人产出，就别点名要）；
    - 跳过：节点在流程里，人决定不做（必需节点仍然报错）。
    """
    entry = (decisions or {}).get(node_id)
    if not isinstance(entry, dict):
        return False
    if entry.get("state") != SKIPPED:
        return False
    return str(entry.get("reason") or "") == ABSENT_NODE_REASON


def workflow_node_ids(feature_dir):
    """这条 feature **实际流程**里的节点 id 集合。

    - ``None`` —— 没做节点子集（全量主干流程，模板是 ``standard``）；
    - 集合 —— 创建特性时选了「自定义」模板，集合里就是本轮真正会跑的节点。

    事实源是项目 ``state.json`` 里这条 feature 记录的 ``workflowNodes``。
    """
    record = _state_record(feature_dir)
    raw = record.get("workflowNodes")
    if not isinstance(raw, list):
        return None
    node_ids = set(str(item).strip() for item in raw if str(item).strip())
    return node_ids or None


def workflow_scope_node_ids(feature_dir):
    """本轮流程里的节点 id 集合（含模板合并后的结果）。

    与 :func:`workflow_node_ids` 的区别：这里走的是**模板解析后的有效集合**
    （例如 ``lite-v1`` 这种固定链模板本身就没有 Test 节点），
    口径统一由 ``board_core.review.teststage`` 提供 —— 「本轮有哪些节点」
    只有一处实现。
    """
    from . import teststage

    return teststage.effective_node_ids(feature_dir)


def _apply_workflow_scope(selection, feature_dir):
    """自定义流程下，Test 节点的口径**以创建特性时勾了什么为准**。

    - **没勾的节点** —— 根本不在本轮流程里（看板上没有这一格，也没有对应技能去
      产出证据）。不把它算成「跳过」，门禁会点名要那份根本不会有人做的证据，
      收工永远过不去。
    - **勾了的节点** —— 是人在创建特性时点的「这轮要做」，不能被预设的自动判定
      盖掉（例如「本次无前端改动就不做端到端」这种自动判定）。

    用户自己在 ``review/test-context.json`` 里写过的决定**优先** —— 这里只补
    没有被人明确决定过的节点。

    **必需节点（``test.prepare`` / ``dev.test``）也会缺席** —— 创建特性时
    一个 Test 节点都没勾是**合法选择**（整个 Test 阶段不启用）。这时它们
    记成「缺席」而不是「跳过」：不报「必需节点不能跳过」，也不进 required。
    """
    node_ids = workflow_scope_node_ids(feature_dir)
    if node_ids is None or not isinstance(selection, dict):
        return
    decisions = selection.setdefault("decisions", {})
    explicit = list(selection.get("explicitNodes") or [])
    for item in NODE_REGISTRY:
        node_id = item.get("id")
        if not node_id:
            continue
        if node_id in explicit:
            # 人已经明确决定过（写进 testNodes 或看板跳过）—— 不动。
            continue
        if node_id in node_ids:
            decisions[node_id] = {
                "state": ENABLED,
                "policy": item.get("policy"),
                "reason": "",
            }
            continue
        decisions[node_id] = {
            "state": SKIPPED,
            "policy": item.get("policy"),
            "reason": ABSENT_NODE_REASON,
        }
        explicit.append(node_id)
    selection["explicitNodes"] = explicit
    # **这轮流程是自定义的** —— 门禁、报告、prepare 阶段都按这个口径读。
    selection["workflowFixed"] = True
    selection["workflowNodes"] = sorted(node_ids)


def is_node_skipped(feature_dir, node_id, selection=None):
    """这个节点是不是**被人决定跳过**了。

    **两个来源都算**：选择里明确点的跳过（``explicitNodes``）与运行时跳过
    （看板跳过按钮）。**预设自动判定「本次不适用」的跳过不算** —— 那不是
    人的决定，不该拿它放宽门禁。
    """
    if selection is None:
        try:
            selection = read(feature_dir)
        except Exception:
            selection = None
    if node_id in runtime_skipped_nodes(feature_dir):
        return True
    if isinstance(selection, dict):
        entry = (selection.get("decisions") or {}).get(node_id)
        if isinstance(entry, dict) and entry.get("state") == SKIPPED:
            return node_id in set(selection.get("explicitNodes") or ())
    return False


def node_skip_reason_of(feature_dir, node_id, selection=None):
    """跳过原因 —— **运行时跳过记录里的优先**（那是人刚刚按下的按钮），
    其次是选择里写的（可能是预设自动生成的措辞）。"""
    reason = str(runtime_skip_reasons(feature_dir).get(node_id) or "").strip()
    if reason:
        return reason
    if selection is None:
        try:
            selection = read(feature_dir)
        except Exception:
            selection = None
    if isinstance(selection, dict):
        entry = (selection.get("decisions") or {}).get(node_id)
        if isinstance(entry, dict) and entry.get("state") == SKIPPED:
            return str(entry.get("reason") or "").strip()
    return ""


def option(selection, node_id, key, default=None):
    if isinstance(selection, dict):
        bucket = (selection.get("options") or {}).get(node_id)
        if isinstance(bucket, dict) and key in bucket:
            value = bucket[key]
            return list(value) if isinstance(value, list) else value
    if default is not None:
        return default
    fallback = NODE_OPTION_DEFAULTS.get(node_id) or {}
    value = fallback.get(key)
    return list(value) if isinstance(value, list) else value


def e2e_enabled(selection):
    return node_state(selection, E2E_NODE) != SKIPPED


def review_enabled(selection):
    return node_state(selection, REVIEW_NODE) != SKIPPED


def ab_required(selection):
    return option(selection, RUNTIME_NODE, "ab") == REQUIRED


def summary(selection):
    """一句话节点选择摘要（控制台 / 报告用）。"""
    if not isinstance(selection, dict):
        return ""
    parts = []
    for node_id in NODE_ORDER:
        state = node_state(selection, node_id)
        label = (_BY_ID.get(node_id) or {}).get("label") or node_id
        if state == SKIPPED:
            reason = node_skip_reason(selection, node_id)
            parts.append("%s=跳过%s" % (label, "（%s）" % reason if reason else ""))
        else:
            parts.append("%s=启用" % label)
    ab = option(selection, RUNTIME_NODE, "ab")
    extra = option(selection, VERIFY_NODE, "extraEvidence") or []
    parts.append("版本回归测试=%s" % ab)
    if extra:
        parts.append("额外证据=%s" % ",".join(extra))
    return "；".join(parts)
