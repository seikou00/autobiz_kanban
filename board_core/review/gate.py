# -*- coding: utf-8 -*-
"""**验证证据门禁** —— 「证据不齐就别收工 / 别提交」的那道闸。

**做法借鉴 Claude Code 团队**（``claude.dev/blog/how-the-claude-code-team-thinks-about-verification/``）：
门禁**不是一上来就 enforce** —— 直接拦会误报，也会把 agent 卡死。

三个模式（配置在 ``<FEATURE_DIR>/review/gate.json``）：

===========  ==============================================
``off``      不检查（默认）。
``observe``  **只记录**「这次本来会被拦」，放行 —— 上线期靠它统计误报。
``enforce``  阻止。
===========  ==============================================

**两条防卡死规则**（他们的原话逻辑）：

1. **同一会话已经被拦两次 → 下一次放行** —— 不让 agent 无限重试；
2. **不许靠重试刷过** —— 门禁只看**证据产物是否存在且结果为通过**，
   不看跑了几次；时好时坏的测试该删就删。

**门禁不逼人编证据**：三类豁免都会留痕并写进报告 ——
证据产物齐 / ``not-applicable.json`` 声明不适用 / ``delivery.json`` 里写了状态。

只用标准库，**要求 Python 3.7+**。
"""

import io
import json
import ntpath
import os
import re

from . import skipped as review_skipped

# 门禁三态
GATE_MODES = ("off", "observe", "enforce")
DEFAULT_MODE = "observe"

# **同一会话被拦几次之后放行**
MAX_BLOCKS_PER_SESSION = 2

# **没有 session id 时用的兜底键** ——
# 宿主不一定给会话标识（载荷里没有、环境变量也没有）。
# 这种情况下**必须**有一个稳定的计数键，否则「拦两次就放行」永远不生效，
# 每一轮收工都会被拦 —— agent 会被卡死。
DEFAULT_SESSION_KEY = "__default__"

# **字符串类型** —— ``json.loads`` 出来的是 ``str``。
STRING_TYPES = (str,)

# 门禁关心的证据类别 → 展示名
GATE_CLASSES = [
    ("compile", "编译"),
    ("unitTest", "单元测试"),
    ("independentReview", "独立代码评审"),
    ("qualityFloor", "质量底线"),
    ("freshVerification", "新鲜验证"),
    ("testEffectiveness", "测试有效性"),
    ("runtimeCheck", "运行时与安全检查"),
    ("e2eTest", "E2E 测试"),
    ("browserTest", "浏览器端到端"),
    ("acceptance", "验收判定"),
    ("differentialTest", "版本回归测试"),
    ("coverage", "覆盖率"),
]

#: **证据类别 → 归属节点**。
#:
#: 同一类证据由哪个看板节点产出，就归那个节点 —— 门禁因此可以**按节点分组**：
#: ``test.runtime`` 收工只查编译 / 单测 / 版本回归测试，**不查端到端**。
#:
#: **为什么要分组** —— 同一个 feature 上可以同时跑多个会话。以前门禁按
#: 「这个仓库该有哪几类证据」一刀切，于是 ``test.runtime`` 的 skill 一收工
#: 就被要求补 E2E / 浏览器端到端证据 —— **逼它去动另一个节点的产物**
#: （实测踩过）。
GATE_CLASS_OWNERS = {
    "compile": ("test.runtime",),
    "unitTest": ("test.runtime",),
    "differentialTest": ("test.runtime",),
    "e2eTest": ("test.e2e",),
    "browserTest": ("test.e2e",),
    "independentReview": ("test.review",),
    "acceptance": ("dev.test",),
    "qualityFloor": ("dev.test",),
    "freshVerification": ("dev.test",),
    "testEffectiveness": ("dev.test",),
    "runtimeCheck": ("dev.test",),
    "coverage": ("dev.test",),
}

# 配置文件与状态文件
GATE_CONFIG_NAME = "gate.json"
GATE_STATE_NAME = "gate-state.json"


def _read_json(path):
    try:
        handle = io.open(path, "r", encoding="utf-8", errors="replace")
        try:
            return json.loads(handle.read() or "{}")
        finally:
            handle.close()
    except Exception:
        return {}


def _write_json(path, payload):
    """原子写（临时文件 + 替换）—— 门禁状态不该写坏。"""
    directory = os.path.dirname(path)
    if directory and not os.path.isdir(directory):
        try:
            os.makedirs(directory)
        except Exception:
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
    except Exception:
        try:
            if os.path.exists(temporary):
                os.remove(temporary)
        except Exception:
            pass
        return False


def review_dir(feature_dir):
    if not feature_dir:
        return ""
    return os.path.join(feature_dir, "review")


def config_path(feature_dir):
    directory = review_dir(feature_dir)
    return os.path.join(directory, GATE_CONFIG_NAME) if directory else ""


def state_path(feature_dir):
    directory = review_dir(feature_dir)
    return os.path.join(directory, GATE_STATE_NAME) if directory else ""


def load_mode(feature_dir):
    """门禁模式 —— 读配置，读不到就是默认 ``observe``。

    **插件不自己升级到 enforce** —— 切换由人显式改。
    """
    payload = _read_json(config_path(feature_dir))
    mode = ""
    if isinstance(payload, dict):
        mode = (payload.get("mode") or "").strip().lower()
    if mode in GATE_MODES:
        return mode
    return DEFAULT_MODE


def _acceptance_required(feature_dir):
    """这个 feature **有没有**验收标准要判定。

    **有 PRD 且能抽出验收标准**才要求 ``acceptance.json`` ——
    没有需求清单的项目不该被门禁逼着编一份验收判定。
    """
    if not feature_dir:
        return False
    try:
        from . import delivery
        prd_text = delivery.read_text_file(os.path.join(feature_dir, "PRD.md"))
        return bool(delivery.extract_acceptance_criteria(prd_text))
    except Exception:
        return False


def _checkpoint(feature_dir):
    """从 feature 路径反推项目 state.json；读不到返回空串。"""
    if not feature_dir:
        return ""
    project_dir = os.path.dirname(os.path.dirname(os.path.dirname(feature_dir)))
    payload = _read_json(os.path.join(project_dir, ".autobizdevops", "state.json"))
    features = payload.get("features") if isinstance(payload, dict) else {}
    feature_name = os.path.basename(feature_dir)
    record = features.get(feature_name) if isinstance(features, dict) else None
    value = record.get("checkpoint") if isinstance(record, dict) else ""
    return value.strip() if isinstance(value, STRING_TYPES) else ""


def required_classes(repo_root, feature_dir=""):
    """这个仓库**应该**有哪几类证据。

    - 编译、单元测试 —— 基本都要；
    - E2E —— **只在仓库里确实有 E2E 入口时**才要求
      （``package.json`` 里有 ``e2e`` 脚本，或有 playwright / cypress 配置）。
      没有 E2E 的项目不该被门禁逼着编一个。
    - 验收判定 —— **只在 PRD 里确实有验收标准时**才要求。
    - 独立审查与质量底线 —— 生成过审查包就必须有结论；
    - 新鲜验证 —— 进入 ``test_done`` 或已经跑过测试后必须核对；
    - 测试有效性 / 运行时检查 —— 宿主在产物里声明 ``required: true`` 才要求。

    **测试节点选择允许「不做」的类别不算必需** —— 轻量预设或被跳过
    节点豁免的类别不算必需（口径在 ``testselection.allows_skip``，
    读不到新选择数据时回退 ``testdepth``）。

    **整个 Test 阶段都不启用时一律没有必需类别** —— 12 个类别全部由
    Test 节点产出（见 ``GATE_CLASS_OWNERS``），没人跑就没有人要交；
    点名要它们只会让这一轮永远过不去（口径见 ``teststage``）。
    """
    if feature_dir and _test_stage_absent(feature_dir):
        return []
    classes = _detected_classes(repo_root, feature_dir)
    if not feature_dir:
        return classes
    try:
        from . import testdepth
        from . import testselection
        selection = testselection.read(feature_dir)
        # **节点选项要求的证据类别也要算必需** —— 之前只有 preflight 认识
        # ``dev.test.extraEvidence`` / ``test.runtime.ab=required``，
        # 门禁这一层完全不知道，于是「版本回归测试必须真跑」在门禁上是空的。
        for item in testselection.extra_evidence(selection) or []:
            key = item.get("gateClass") if isinstance(item, dict) else ""
            if key and key not in classes:
                classes.append(key)
        return [name for name in classes
                if not testselection.allows_skip(selection, name)]
    except Exception:
        try:
            from . import testdepth
            depth = testdepth.read(feature_dir)
            return [name for name in classes
                    if not testdepth.allows_skip(depth, name)]
        except Exception:
            return classes


def _test_stage_absent(feature_dir):
    """本轮流程里一个 Test 节点都没有（读不出来时按"没有缺席"处理）。"""
    try:
        from . import teststage
        return teststage.test_stage_absent(feature_dir)
    except Exception:
        return False


def _detected_classes(repo_root, feature_dir=""):
    """按仓库与产物现状算出的必需类别（还没按测试深度放宽）。"""
    classes = ["compile", "unitTest"]
    if _acceptance_required(feature_dir):
        classes.append("acceptance")
    review_dir = os.path.join(feature_dir, "review") if feature_dir else ""
    package = os.path.join(review_dir, "independent-review-package.json") if review_dir else ""
    if package and os.path.isfile(package):
        classes.extend(["independentReview", "qualityFloor"])
    runs = os.path.join(feature_dir, "review", "evidence", "test-runs.json") \
        if feature_dir else ""
    if _checkpoint(feature_dir) == "test_done" or (runs and os.path.isfile(runs)):
        classes.append("freshVerification")
    for name, key in (("test-effectiveness.json", "testEffectiveness"),
                      ("runtime-check.json", "runtimeCheck")):
        if not feature_dir:
            continue
        payload = _read_json(os.path.join(feature_dir, "review", "evidence", name))
        if isinstance(payload, dict) and payload.get("required") is True:
            classes.append(key)
    if not repo_root or not os.path.isdir(repo_root):
        return classes

    def exists(*names):
        for name in names:
            if os.path.exists(os.path.join(repo_root, name)):
                return True
        return False

    payload = _read_json(os.path.join(repo_root, "package.json"))
    scripts = payload.get("scripts") if isinstance(payload, dict) else None
    if isinstance(scripts, dict) and scripts.get("e2e"):
        classes.append("e2eTest")
        return classes
    if exists("playwright.config.ts", "playwright.config.js",
              "cypress.config.js", "cypress.config.ts"):
        classes.append("e2eTest")
    return classes


def _evidence_status(feature_dir, repo_root):
    """各类证据当前的状态：``{key: {"present": bool, "source": str}}``。

    **自动收编的算有，人工写了状态的也算有** —— 两种都算「这次拿到了证据」。
    """
    from . import delivery
    from . import evidence as review_evidence

    status = {}
    collected, _trace = review_evidence.collect_evidence(feature_dir, repo_root)
    for key, value in collected.items():
        present = True
        if key in ("qualityFloor", "freshVerification", "testEffectiveness",
                   "runtimeCheck") and isinstance(value, dict):
            present = value.get("outcome") == "pass"
        if key == "unitTest" and isinstance(value, dict):
            # 有效失败证据也必须拦住交付；incomplete/silentSkips 已在收编阶段剔除。
            present = review_evidence.unit_test_section_valid(value) \
                and value.get("outcome") in ("pass", "passed") \
                and not (value.get("failed") or 0)
        if key == "independentReview" and isinstance(value, dict):
            # md 只证明“写了审查”，不能证明“审查通过”；结构化 JSON 才给结论。
            present = value.get("verdict") == "pass"
            fingerprint = value.get("codeFingerprint") if isinstance(value, dict) else ""
            if present and fingerprint and repo_root:
                try:
                    from . import postverify
                    present = postverify.workspace_fingerprint(repo_root) == fingerprint
                except Exception:
                    present = False
        if key == "freshVerification" and isinstance(value, dict):
            # **「新鲜」要在门禁层真的成立** —— 验证之后代码又改了，
            # 这份验证就不该继续算数（产物里的指纹只写不校验是空话）。
            present = value.get("outcome") == "pass"
            fingerprint = value.get("codeFingerprint") if isinstance(value, dict) else ""
            if present and fingerprint and repo_root:
                try:
                    from . import postverify
                    present = postverify.workspace_fingerprint(repo_root) == fingerprint
                except Exception:
                    present = False
        status[key] = {"present": present, "source": value.get("evidence")
                       if isinstance(value, dict) else "evidence"}
    # **浏览器端到端结果可以顶 E2E 证据** —— 新链路产出的是
    # ``review/evidence/browser-test.json``（收编类别 browserTest），
    # 而门禁要求的 E2E 类别对应的是旧栈的 ``e2e-results.json``。
    # 不做这个映射，「后端改动 + 仓库里有 playwright」的项目会永远缺 e2eTest。
    if not status.get("e2eTest", {}).get("present"):
        raw = _read_json(os.path.join(feature_dir, "review", "evidence", "browser-test.json"))
        cases = raw.get("cases") if isinstance(raw, dict) else None
        if isinstance(cases, list) and cases:
            failed = 0
            unverifiable = 0
            for case in cases:
                if not isinstance(case, dict):
                    continue
                text = str(case.get("status") or "")
                if u"失败" in text or u"不通过" in text:
                    failed += 1
                elif u"无法判定" in text or u"未执行" in text:
                    unverifiable += 1
            if not failed and not unverifiable:
                status["e2eTest"] = {"present": True, "source": "browser-test.json"}
    human = delivery.load_override(feature_dir)
    if isinstance(human, dict):
        for key, value in human.items():
            if not isinstance(value, (dict, list)):
                continue
            # **「未执行 / 未提供」不算证据已提供** —— 它只说明这一类
            # 本轮没做（门禁按「已如实说明」放行，但报告与后续动作不能
            # 把它当成「证据到手了」）。
            if delivery.status_provided(value) if isinstance(value, dict) else False:
                status[key] = {"present": True, "source": "delivery.json"}
    return status


def blocked_ref_problem(value):
    """严格校验一个 ``blockedBy`` 引用；空串表示合法。

    只接受 ``env:<类型>:<资源名>`` 与 ``code:`` 开头的**已知**引用类型
    （见 :data:`review.skipped.CODE_BLOCKERS`：代码缺口与编排原因两类）。
    非字符串、空项、额外段和未知 code 引用都不能被列表里其他合法项掩盖。
    """
    if not isinstance(value, STRING_TYPES):
        return u"blockedBy 每一项都必须是字符串"
    text = value.strip()
    if not text:
        return u"blockedBy 不能有空项"
    if any(ord(char) < 32 for char in text):
        return u"blockedBy 不能包含控制字符"
    parts = text.split(":")
    if len(parts) == 2 and parts[0].lower() == "code":
        if parts[1] in review_skipped.CODE_BLOCKERS:
            return ""
        return u"不支持的代码阻塞引用：%s" % text
    if len(parts) != 3 or parts[0].lower() != "env":
        return u"blockedBy 引用格式非法：%s" % text
    kind, name = parts[1].strip(), parts[2].strip()
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", kind) or not name:
        return u"blockedBy 环境引用缺少有效类型或资源名：%s" % text
    return ""


def _parse_blocked_ref(value):
    """严格校验后的 ``blockedBy`` 项 → ``(type, name)``；非法项返回空值。"""
    if blocked_ref_problem(value):
        return ("", "")
    text = value.strip()
    if text.lower().startswith("env:"):
        text = text[4:]
    kind, name = text.split(":", 1)
    return (kind.strip(), name.strip())


def _pending_resource_keys(feature_dir):
    """当前**确实未就绪**的环境资源 —— ``{"类型|名字": 名字}``。

    **只认探测产物**（``review/evidence/env-probe.json``）：
    没探测到就绪就是没就绪（``testscope`` 那边口径一致）。
    """
    pending = {}
    try:
        from . import testscope as review_testscope
        conditions = review_testscope.read_conditions(feature_dir)
    except Exception:
        return pending
    for item in review_testscope.env_resources_pending(conditions):
        name = item.get("name") or ""
        kind = item.get("type") or ""
        pending["%s|%s" % (kind, name)] = name
        pending["|%s" % name] = name
    return pending


def absent_verified(repo_root, paths):
    """**「仓库里没有这个测试类」核对** → ``(通过?, 说明)``。

    声明必须是路径列表，每一项都是仓库内的相对测试类路径，且确实不存在。
    绝对路径、盘符、``..`` 越界和符号链接越界都会被拒绝；任意一项不成立
    都不能拿整类豁免。
    """
    if not isinstance(paths, (list, tuple)) or not paths:
        return False, u"absentInRepo 必须是非空路径列表"
    if not repo_root or not os.path.isdir(repo_root):
        return False, u"认不出代码仓库根，核对不了「仓库里有没有这个文件」"
    root = os.path.realpath(repo_root)
    problems = []
    checked = []
    for item in paths:
        if not isinstance(item, STRING_TYPES) or not item.strip():
            problems.append(u"absentInRepo 每一项都必须是字符串路径")
            continue
        relative = item.strip().replace("\\", "/")
        if ntpath.isabs(relative) or ntpath.splitdrive(relative)[0] \
                or os.path.isabs(relative) or ":" in relative:
            problems.append(u"%s 不是仓库内相对路径" % relative)
            continue
        normalized = os.path.normpath(relative.replace("/", os.sep))
        if normalized in ("", ".") or any(part == ".." for part in normalized.split(os.sep)):
            problems.append(u"%s 不是安全的仓库内相对路径" % relative)
            continue
        absolute = os.path.realpath(os.path.join(root, normalized))
        try:
            if os.path.commonpath([root, absolute]) != root:
                problems.append(u"%s 越过仓库边界" % relative)
                continue
        except ValueError:
            problems.append(u"%s 越过仓库边界" % relative)
            continue
        name = relative.rsplit("/", 1)[-1]
        stem = name.rsplit(".", 1)[0]
        if not any(marker in stem.lower() for marker in ("test", "tests", "it")):
            problems.append(u"%s 不像测试类的文件名（要含 Test / Tests / IT）" % relative)
            continue
        if os.path.exists(absolute):
            problems.append(u"%s 在仓库里找得到 —— 说「没有」就站不住" % relative)
            continue
        checked.append(relative)
    if problems:
        return False, u"；".join(problems)
    return True, u"仓库里确实没有：%s" % u"、".join(checked)


def _repo_has_test_files(repo_root, class_key):
    """整类缺测试豁免不能由一条不存在路径推出。

    只要仓库里还有同类测试源文件，一个缺失路径最多说明那条测试不存在，
    不能豁免整个 ``unitTest`` / ``e2eTest`` 类别。
    """
    if class_key not in ("unitTest", "e2eTest") or not repo_root \
            or not os.path.isdir(repo_root):
        return False
    for current, dirs, files in os.walk(repo_root):
        dirs[:] = [name for name in dirs if name not in
                   (".git", "node_modules", "target", "build", "dist", "out",
                    "coverage", "__pycache__", ".venv", "venv")]
        rel = os.path.relpath(current, repo_root).replace("\\", "/").lower()
        for name in files:
            lower = name.lower()
            if class_key == "unitTest":
                in_test_dir = rel.startswith(("test/", "tests/")) \
                    or "/test/" in rel or "/tests/" in rel or "/__tests__/" in rel \
                    or rel.startswith("__tests__/")
                if lower.endswith(("test.java", "tests.java", "it.java",
                                   "test.kt", "tests.kt", "it.kt",
                                   "test.cs", "tests.cs", "_test.go",
                                   "_test.rb", "_spec.rb")) \
                        or (lower.endswith(".py") and
                            (lower.startswith("test_") or lower.endswith("_test.py"))) \
                        or lower.endswith((".test.js", ".test.ts", ".test.jsx",
                                           ".test.tsx", ".spec.js", ".spec.ts",
                                           ".spec.jsx", ".spec.tsx")) \
                        or (in_test_dir and lower.endswith(
                            (".java", ".kt", ".cs", ".go", ".py", ".js", ".jsx",
                             ".ts", ".tsx", ".rb"))):
                    return True
            else:
                if rel.startswith(("e2e/", "cypress/", "integration/")) \
                        or "/e2e/" in rel or "/cypress/" in rel or "/integration/" in rel \
                        or lower.endswith((".spec.ts", ".spec.js", ".test.ts",
                                           ".test.js", ".feature")):
                    return True
    return False


def _absence_covers_class(repo_root, class_key, paths):
    """absence 声明是否真能覆盖整类，而不是只指出一个缺失文件。"""
    if class_key not in ("unitTest", "e2eTest"):
        return False, u"absentInRepo 只能用于 unitTest / e2eTest 测试类豁免"
    ok, detail = absent_verified(repo_root, paths)
    if not ok:
        return False, detail
    if _repo_has_test_files(repo_root, class_key):
        return False, u"仓库里还存在其他同类测试文件，一个不存在路径不能豁免整类 %s" % class_key
    return True, detail


def _blocked_exempt(feature_dir, repo_root=""):
    """**因正当原因而未执行**的证据类别。

    ``review/evidence/skipped-tests.json`` 里可以声明::

        {"blockedClasses": {"unitTest": {
            "reason": "t_staff_export 表未建（DB 流水线未跑）",
            "blockedBy": ["env:ddl:t_staff_export 表"]}}}

    **必须核对** —— 声明的阻塞资源**确实未就绪**才认这次豁免：
    资源已就绪、或压根没这条资源，都**不算**正当未执行（照常拦）。
    门禁不逼人编证据，也不能让人拿豁免糊过去。

    ## 第二条通道：``absentInRepo``

    「**仓库里没有这个测试类**」也是正当未执行的理由 —— 这次不靠
    ``blockedBy``，而是靠 ``absentInRepo``（相对仓库根的路径数组），
    由插件**自己去核对文件确实不存在**（见 :func:`absent_verified`）。

    ## 第三条通道：编排原因

    ``code:dependency-failed``（依赖节点失败）与 ``code:budget-exceeded``
    （超出本轮自动执行预算）—— 这类是**本轮自动执行没跑成**，
    不指向环境资源，也不需要核对就绪状态。
    """
    exempt = {}
    directory = os.path.join(feature_dir, "review", "evidence")
    path = os.path.join(directory, "skipped-tests.json")
    if not os.path.isfile(path):
        return exempt
    try:
        handle = io.open(path, "r", encoding="utf-8", errors="replace")
    except Exception:
        return exempt
    try:
        payload = json.loads(handle.read() or "{}")
    except Exception:
        return exempt
    finally:
        handle.close()
    if not isinstance(payload, dict):
        return exempt
    blocked = payload.get("blockedClasses")
    if not isinstance(blocked, dict):
        return exempt
    pending = _pending_resource_keys(feature_dir)
    for key, value in blocked.items():
        if not isinstance(key, STRING_TYPES) or not key.strip():
            continue
        if not isinstance(value, dict):
            continue
        # **类别名归一** —— 早先脚本写过的别名（runtime / integration）
        # 归到规范类别名，否则门禁认不出这次豁免。
        class_key = review_skipped.canonical_class(key)
        if not class_key:
            continue
        reason = value.get("reason")
        reason = reason.strip() if isinstance(reason, STRING_TYPES) else ""
        refs = value.get("blockedBy")
        refs_valid = True
        if refs is not None:
            if not isinstance(refs, list) or not refs:
                refs_valid = False
            else:
                for ref in refs:
                    if blocked_ref_problem(ref):
                        refs_valid = False
                        break
        if not refs_valid:
            continue

        # **通道二：仓库里没有这个测试类** —— 插件自己核对，且不能用一条
        # 不存在路径豁免整类；reason 是这份豁免的必要组成部分。
        absent = value.get("absentInRepo")
        if absent is not None:
            if not reason or not isinstance(absent, list) or not absent:
                continue
            ok, detail = _absence_covers_class(repo_root, class_key, absent)
            if ok:
                exempt[class_key] = u"仓库里没有对应测试类：%s（%s）" % (
                    reason, detail)
            continue

        if not isinstance(refs, list) or not refs:
            continue
        names = []
        verified = True
        code_blockers = []
        for ref in refs:
            kind, name = _parse_blocked_ref(ref)
            if kind == "code":
                code_blockers.append("code:" + name)
                continue
            hit = pending.get("%s|%s" % (kind, name))
            if hit is None:
                verified = False
                continue
            names.append(name)
        if not verified:
            # 每一项都必须核对通过；合法项不能掩盖额外未知/已就绪引用。
            continue
        prefix = review_skipped.exempt_prefix(code_blockers, bool(names))
        text = u"%s：%s（%s）" % (
            prefix, reason or u"未写原因", u"、".join(names + code_blockers))
        exempt[class_key] = text
    return exempt


def _exempt_classes(feature_dir, repo_root):
    """声明为「不适用」或「已明确写了状态」的类别。

    返回 ``(豁免的键, 原因说明)``。
    """
    from . import delivery
    from . import evidence as review_evidence

    exempt = {}
    not_applicable = review_evidence.collect_not_applicable(feature_dir)
    for name in (not_applicable.get("classes") or []):
        exempt[name] = not_applicable.get("reason") or "本项目声明不适用"

    human = delivery.load_override(feature_dir)
    if isinstance(human, dict):
        for key in delivery.hidden_evidence_keys(human):
            exempt.setdefault(review_skipped.canonical_class(key),
                              "本项目声明不适用")
        for key, value in human.items():
            class_key = review_skipped.canonical_class(key)
            if class_key in exempt or not isinstance(value, dict):
                continue
            if delivery.status_of(value):
                # **人工如实写明了状态** —— 门禁不逼人编证据，这一类
                # 本轮没做也已经说清楚，放行（但它**不算**证据已提供）。
                exempt[class_key] = "已写明状态：%s" % delivery.status_of(value)
    # **因正当原因未执行** —— 排在最后：它得**核对过**才算。
    for key, reason in _blocked_exempt(feature_dir, repo_root).items():
        exempt[key] = reason
    return exempt


def inapplicable_classes(feature_dir):
    """**明确「本项目压根不会有这一类」**的类别名集合。

    两个来源：``not-applicable.json`` 的 ``classes`` 与 ``delivery.json``
    的 ``hiddenEvidence``。这两类是「整类不出现」，**不该**出现在
    「该补哪些证据」的后续动作里。
    """
    from . import delivery
    from . import evidence as review_evidence

    names = set()
    not_applicable = review_evidence.collect_not_applicable(feature_dir)
    for item in not_applicable.get("classes") or []:
        text = review_skipped.canonical_class(item)
        if text:
            names.add(text)
    human = delivery.load_override(feature_dir)
    if isinstance(human, dict):
        for key in delivery.hidden_evidence_keys(human):
            text = review_skipped.canonical_class(key)
            if text:
                names.add(text)
    return names


def find_repo_root(feature_dir):
    """代码仓库根 —— 从各节总结里的 ``repoRoot`` 取。

    **认不出就返回空串** —— 门禁照样能问"缺哪几类证据"，
    只是给不出"该跑什么命令"（那部分照实说"没有可识别的构建入口"）。
    """
    if not feature_dir:
        return ""
    summaries_dir = os.path.join(feature_dir, "summaries")
    if not os.path.isdir(summaries_dir):
        return ""
    for name in sorted(os.listdir(summaries_dir)):
        if not name.endswith(".json"):
            continue
        try:
            handle = io.open(os.path.join(summaries_dir, name), "r",
                             encoding="utf-8", errors="replace")
            try:
                raw = json.loads(handle.read() or "{}")
            finally:
                handle.close()
        except Exception:
            continue
        if not isinstance(raw, dict):
            continue
        body = raw.get("section") if isinstance(raw.get("section"), dict) else raw
        if not isinstance(body, dict):
            continue
        repo_root = body.get("repoRoot")
        if not repo_root:
            continue
        if not isinstance(repo_root, STRING_TYPES):
            continue
        text = repo_root.strip()
        if text:
            return os.path.normpath(text)
    return ""


def check(feature_dir, repo_root="", node_id=""):
    """检查证据齐不齐。

    返回::

        {
          "mode": "observe",
          "required": ["compile", "unitTest"],
          "missing": [{"key", "label"}],
          "exempt": {key: 原因},
          "commands": {"compile": [...], "unitTest": [...], "e2e": [...]},
          "stack": "maven",
        }

    **``node_id`` 给了就只查这个节点自己的证据类别** —— 同一 feature 上
    可以同时跑多个会话，一刀切会让一个节点去补另一个节点的证据。
    认不出节点（``node_id`` 为空）→ **按全量查**（旧口径，宁可多查不漏查）。
    """
    from . import evidence as review_evidence

    mode = load_mode(feature_dir)
    required = required_classes(repo_root, feature_dir)
    status = _evidence_status(feature_dir, repo_root)
    exempt = _exempt_classes(feature_dir, repo_root)
    missing = []
    for key, label in GATE_CLASSES:
        if key not in required:
            continue
        if key in exempt:
            continue
        if not class_belongs_to(key, node_id):
            continue
        if status.get(key, {}).get("present"):
            continue
        missing.append({"key": key, "label": label})
    commands = review_evidence.detect_commands(repo_root)
    return {
        "mode": mode,
        "required": required,
        "missing": missing,
        "exempt": exempt,
        "commands": commands,
        "stack": commands.get("stack") or "",
    }


def class_belongs_to(key, node_id):
    """这类证据归不归 ``node_id`` 这个节点管。

    - ``node_id`` 为空（认不出节点）→ **都算**（旧口径）；
    - 这类证据没有登记归属 → **都算**（不认就查，别放过）。
    """
    if not node_id:
        return True
    owners = GATE_CLASS_OWNERS.get(key)
    if not owners:
        return True
    return node_id in owners


def _load_state(feature_dir):
    payload = _read_json(state_path(feature_dir))
    if not isinstance(payload, dict):
        payload = {}
    if not isinstance(payload.get("sessions"), dict):
        payload["sessions"] = {}
    return payload


def session_blocks(feature_dir, session_id):
    """这个会话已经被拦过几次。

    **没有 session id 也得有计数** —— 用一个固定的兜底键，
    否则宿主不给会话标识时「拦两次就放行」永远不生效，agent 会被卡死。
    """
    key = session_id or DEFAULT_SESSION_KEY
    state = _load_state(feature_dir)
    record = state["sessions"].get(key)
    if not isinstance(record, dict):
        return 0
    try:
        return int(record.get("blocks") or 0)
    except Exception:
        return 0


def record_event(feature_dir, session_id, event):
    """记一次门禁事件（拦截或观察），返回这个会话累计被拦次数。"""
    key = session_id or DEFAULT_SESSION_KEY
    state = _load_state(feature_dir)
    record = state["sessions"].get(key)
    if not isinstance(record, dict):
        record = {"blocks": 0, "observed": 0}
        state["sessions"][key] = record
    if event == "block":
        try:
            record["blocks"] = int(record.get("blocks") or 0) + 1
        except Exception:
            record["blocks"] = 1
    elif event == "observe":
        try:
            record["observed"] = int(record.get("observed") or 0) + 1
        except Exception:
            record["observed"] = 1
    _write_json(state_path(feature_dir), state)
    try:
        return int(record.get("blocks") or 0)
    except Exception:
        return 0


def decide(feature_dir, repo_root="", session_id="", node_id=""):
    """门禁该怎么做。

    返回 ``{"action": "allow"|"observe"|"block", "reason": str, "detail": dict}``。

    - ``allow``   —— 放行（模式 off / 证据齐 / 显式豁免 / 同会话已被拦两次）；
    - ``observe`` —— 只记录（observe 模式且有缺口）；
    - ``block``  —— 拦住（enforce 模式且有缺口）。
    """
    detail = check(feature_dir, repo_root, node_id=node_id)
    mode = detail.get("mode") or DEFAULT_MODE
    missing = detail.get("missing") or []
    if mode == "off":
        return {"action": "allow", "reason": "门禁未启用（off）", "detail": detail}
    if not missing:
        return {"action": "allow", "reason": "验证证据齐了", "detail": detail}
    blocks = session_blocks(feature_dir, session_id)
    if mode == "observe":
        record_event(feature_dir, session_id, "observe")
        return {"action": "observe",
                "reason": "缺 %d 类验证证据（观察模式，不拦）" % len(missing),
                "detail": detail}
    # enforce —— 但同一会话已经被拦两次就放行，别把 agent 卡死。
    if blocks >= MAX_BLOCKS_PER_SESSION:
        record_event(feature_dir, session_id, "observe")
        return {"action": "allow",
                "reason": "这个会话已经被拦 %d 次 —— 本次放行，"
                          "但缺证据这件事会写进报告的证据缺口" % blocks,
                "detail": detail}
    record_event(feature_dir, session_id, "block")
    return {"action": "block",
            "reason": "缺 %d 类验证证据：%s"
                      % (len(missing), "、".join(item["label"] for item in missing)),
            "detail": detail}


def build_reason(detail, session_id=""):
    """拦截理由 —— **把该跑什么命令、落哪，一次讲清楚**。"""
    from . import evidence as review_evidence

    missing = detail.get("missing") or []
    commands = detail.get("commands") or {}
    lines = ["本次交付缺 %d 类验证证据，不能就这么收工。" % len(missing), ""]
    for item in missing:
        key = item["key"]
        lines.append("- **%s**（证据没拿到）" % item["label"])
        if key == "compile":
            commands_for = commands.get("compile") or []
        elif key == "unitTest":
            commands_for = commands.get("unitTest") or []
        elif key in ("independentReview", "qualityFloor", "freshVerification",
                     "testEffectiveness", "runtimeCheck"):
            commands_for = []
        else:
            commands_for = commands.get("e2e") or []
        if commands_for:
            for command in commands_for:
                lines.append("  跑：`%s`" % command)
        elif key == "independentReview":
            lines.append("  按 `review/independent-review-package.json` 做一次独立审查，"
                         "把结论写到 `review/evidence/independent-review.json`。")
        elif key in ("qualityFloor", "freshVerification"):
            lines.append("  跑：`python \"<插件根目录>/hooks/post_verify.py\" "
                         "--feature \"<特性名>\" --stage test`。")
        elif key in ("testEffectiveness", "runtimeCheck"):
            lines.append("  按技能里的产物契约补齐证据，并将 `required` 设为 true。")
        else:
            lines.append("  **本仓库没有可识别的构建入口** —— "
                         "没有可跑的命令，别编。")
        target = review_evidence.EVIDENCE_FILES
        filename = ""
        preferred = {
            "independentReview": "independent-review.json",
            "qualityFloor": "quality-floor.json",
            "freshVerification": "verification.json",
            "testEffectiveness": "test-effectiveness.json",
            "runtimeCheck": "runtime-check.json",
        }.get(key)
        if preferred:
            filename = preferred
        else:
            for name, mapped in target.items():
                if mapped == key:
                    filename = name
                    break
        if filename:
            lines.append("  落产物：`<FEATURE_DIR>/review/evidence/%s`" % filename)
        lines.append("")
    lines.append("**三种放行方式（都要留痕，都会写进报告）：**")
    lines.append("1. 跑完验证，把产物落到上面写的路径 —— 插件会自动收编；")
    lines.append("2. 本项目压根没有这类证据 → 写 "
                 "`<FEATURE_DIR>/review/evidence/not-applicable.json`："
                 "`{\"classes\": [\"e2eTest\"], \"reason\": \"...\"}`；")
    lines.append("3. 这次没做 → 在 `<FEATURE_DIR>/review/delivery.json` 里写 "
                 "该类的 `status`（例如「未执行」+ 原因）。")
    lines.append("")
    lines.append("**别做的事：** 不要为了过门禁编证据，也不要反复重试刷过 —— "
                 "门禁只看证据产物在不在、结果是不是通过。")
    return "\n".join(lines)
