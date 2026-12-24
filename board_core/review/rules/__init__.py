# -*- coding: utf-8 -*-
"""规则包。

每个规则包是一个模块（``plaintext_password.py`` / ``hook_api_spec.py`` /
``hook_tdsql_mysql.py`` …），对外暴露四样东西：

- ``RULE_ID`` / ``RULE_NAME`` —— 规则标识与名字；
- ``CHECKS`` —— 检查项清单（``[{"id", "name", "description"}]``），
  **顺序与框架的 ``rule.json`` 一致**，页面上的分类树靠它；
- ``APPLIES_TO`` —— 适用的文件（glob 列表）；
- ``TRIGGERS`` —— **可选**：这次改动里出现什么，这条规则才相关
  （``[{"kind": "content"|"path", "pattern": 正则, "label": "人话描述"}]``）；
- ``scan(file_path, content, changed_lines)`` —— 返回这个文件的问题列表，
  每条问题字段与框架一致（``severity`` / ``category`` / ``title`` / ``checkId`` /
  ``line`` / ``evidence`` / ``detail`` / ``suggestion`` / ``tags``）。

**规则分两类**：

- **插件自带的规则包**（``plaintext_password``）—— 判定逻辑写在插件里；
- **脚本规则包**（``hook_*``）—— 判定逻辑在 ``board_core/review/hook_scripts/``
  里的检查脚本里（团队自己的规范门禁），规则包只做格式翻译，
  **口径以脚本为准**，插件不重写判定。

## 规则范围配置（``review_config.json``）

**开关是配置文件，不是环境变量**：``board_core/review/review_config.json``

.. code-block:: json

    {"rules": {"enabled": ["plaintext-password", "api-spec"]}}

- ``rules.enabled`` —— **规则 id 清单**，只开放清单里的规则
  （清单为空 / 没写这一项 → 按默认开全部）；
- ``rules.allRules = true`` —— 开放 :data:`RULE_MODULES` 里的全部规则；
- ``rules.allRules = false`` —— 只开放「明文密码检测」一条。

**``enabled`` 优先于 ``allRules``** —— 清单更具体，先看清单。

为什么用文件：这个开关改的是插件自身的行为，应该跟插件一起走版本管理，
改一次所有会话、所有终端都一致；环境变量是进程级的 —— IDE 内置终端、
系统终端、定时任务各有一份，设了没生效还查不出来。

**开关作用在「加载」这一层，不是「展示」这一层** —— 关掉之后扫描根本不会跑
其它规则，``review/review.json`` 里也不会出现它们，报告页与 Markdown 自然只剩
开放的那些规则。反过来，如果只在页面侧过滤，报告仍会写着全部规则的条数，
读者会当这一轮真的查过。

配置写错（文件坏了、值认不出来、字段缺失）一律**按默认开全部规则**，
并把原因写进报告 —— **不静默把规则关掉**：宁可多查几条，也不能让人以为查过。

只用标准库，**要求 Python 3.7+**。
"""

import fnmatch
import io
import json
import os

from ..dimensions import DEFAULT_DIMENSION, normalize_dimension

# 规则包清单（顺序 = 页面上展示的顺序）
RULE_MODULES = [
    # **明文密码检测** —— 插件自带，配置文件里的明文密钥。
    "plaintext_password",
    # **脚本规则包** —— 判定逻辑在 ``hook_scripts/`` 里，口径以脚本为准。
    "hook_api_spec",
    "hook_log_spec",
    "hook_frontend_perf",
    "hook_redis_spec",
    "hook_kafka_spec",
    "hook_elasticsearch_spec",
    "hook_tdsql_mysql",
    "hook_architecture_redline",
    "hook_hardcode",
    # **archguard 服务端规则包** —— 8 条 CAR 规则的判定在 archguard，
    # 插件只喂参数、翻译结果（见 ``hook_archguard_coupling.py`` 顶部说明）。
    "hook_archguard_coupling",
]

#: 规则 id → 规则包模块名。
#:
#: **范围是按规则 id 配的**（``review_config.json`` 的 ``rules.enabled``），
#: 这里负责把 id 翻译回模块 —— 配置里写错一个 id，那条规则就不会被加载，
#: 也不会出现在报告里（**不静默忽略**：加载时会打印一条提示）。
RULE_ID_TO_MODULE = {
    "plaintext-password": "plaintext_password",
    "api-spec": "hook_api_spec",
    "log-spec": "hook_log_spec",
    "frontend-performance": "hook_frontend_perf",
    "redis-spec": "hook_redis_spec",
    "kafka-spec": "hook_kafka_spec",
    "elasticsearch-spec": "hook_elasticsearch_spec",
    "tdsql-mysql-spec": "hook_tdsql_mysql",
    "system-architecture-redline": "hook_architecture_redline",
    "hardcode-secret": "hook_hardcode",
    "archguard-coupling": "hook_archguard_coupling",
}

# ── 规则范围配置 ────────────────────────────────────────────────────────
#
# **一个配置文件控全部**：``board_core/review/review_config.json``
#
#   ``rules.enabled = ["plaintext-password", "api-spec"]`` → 只开这两条
#   ``rules.allRules = true``（默认）                        → 开放全部规则包
#   ``rules.allRules = false``                               → 只开「明文密码检测」
#
# 为什么是文件不是环境变量：这个开关改的是插件自身的行为，应当跟插件一起
# 走版本管理；环境变量是进程级的 —— IDE 内置终端、系统终端、定时任务
# 各有一份，设了没生效还查不出来。
#
# 为什么要这个开关：test 节点跑一次代码检视时，规则范围要能按项目口径收放 ——
# 开哪些、关哪些，写在配置文件里，报告里也写清楚。
CONFIG_RELPATH = os.path.join("board_core", "review", "review_config.json")

#: 配置文件里决定范围的字段 —— ``rules.allRules`` / ``rules.enabled``。
CONFIG_SECTION = "rules"
CONFIG_KEY = "allRules"

#: 规则清单字段 —— ``rules.enabled``（规则 id 数组）。
CONFIG_ENABLED_KEY = "enabled"

#: 范围标识 —— ``all`` 开全部，``plaintext-password`` 只开明文密码，
#: ``custom`` / ``custom:<id,id>`` 按清单开。
SCOPE_ALL = "all"
SCOPE_PLAINTEXT_PASSWORD = "plaintext-password"
SCOPE_CUSTOM = "custom"

#: ``custom`` 前缀 —— ``custom:id1,id2`` 这种带清单的范围字符串。
SCOPE_CUSTOM_PREFIX = "custom"

#: 只开一条规则时，开放的是哪个规则包 / 哪条规则。
ONLY_RULE_MODULE = "plaintext_password"
ONLY_RULE_ID = "plaintext-password"

#: 范围**来源** —— 报告里要写清"这个范围是怎么定出来的"：
#:
#: - ``explicit``       —— 调用方显式传了 ``scope``；
#: - ``config``         —— 配置文件写了，且值认得出来；
#: - ``config-default`` —— 配置文件在，但没写 ``rules.allRules``；
#: - ``config-invalid`` —— 写了但值认不出来（按默认开全部，并写明）；
#: - ``config-error``   —— 文件读不出来 / 不是合法 JSON（按默认开全部）；
#: - ``missing``        —— 没有配置文件（按默认开全部）。
SOURCE_EXPLICIT = "explicit"
SOURCE_CONFIG = "config"
SOURCE_CONFIG_DEFAULT = "config-default"
SOURCE_CONFIG_INVALID = "config-invalid"
SOURCE_CONFIG_ERROR = "config-error"
SOURCE_MISSING = "missing"

#: 认得出来的写法 —— 布尔值与范围名都收。
_SCOPE_VALUES = {
    "all": SCOPE_ALL,
    "true": SCOPE_ALL,
    "1": SCOPE_ALL,
    "yes": SCOPE_ALL,
    "on": SCOPE_ALL,
    "open": SCOPE_ALL,
    "plaintext-password": SCOPE_PLAINTEXT_PASSWORD,
    "plaintext_password": SCOPE_PLAINTEXT_PASSWORD,
    "plaintext": SCOPE_PLAINTEXT_PASSWORD,
    "only": SCOPE_PLAINTEXT_PASSWORD,
    "false": SCOPE_PLAINTEXT_PASSWORD,
    "0": SCOPE_PLAINTEXT_PASSWORD,
    "no": SCOPE_PLAINTEXT_PASSWORD,
    "off": SCOPE_PLAINTEXT_PASSWORD,
}


def normalize_scope(value):
    """把开关的值归一成范围标识。

    **认不出来按 ``all``** —— 开关写错值时宁可多查几条，
    也不能静默把规则关掉、让人以为查过了。
    """
    text = "" if value is None else str(value).strip().lower()
    if text == SCOPE_CUSTOM or text.startswith(SCOPE_CUSTOM_PREFIX + ":"):
        return SCOPE_CUSTOM_PREFIX + text[len(SCOPE_CUSTOM_PREFIX):].strip()
    if text.startswith(SCOPE_CUSTOM_PREFIX + ","):
        return SCOPE_CUSTOM_PREFIX + ":" + text[len(SCOPE_CUSTOM_PREFIX) + 1:].strip()
    return _SCOPE_VALUES.get(text, SCOPE_ALL)


def plugin_root():
    """插件根目录 —— 从本文件上溯四层（``rules`` → ``review`` → ``board_core`` → 根）。"""
    here = os.path.abspath(__file__)
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(here))))


def config_path(root=None):
    """规则范围配置文件的绝对路径。"""
    return os.path.join(root or plugin_root(), CONFIG_RELPATH)


def read_config(path=None):
    """读配置文件，返回 ``(data, error)``。

    **读不出来不抛** —— 检视不能因为一个开关文件坏了整轮都不跑；
    调用方按默认处理，并把原因写进报告（不静默降级）。
    """
    target = path or config_path()
    if not os.path.exists(target):
        return None, ""
    try:
        # ``utf-8-sig``：Windows 记事本存出来的 JSON 常带 BOM，
        # 用 ``utf-8`` 读会在第一个字符就炸。
        with io.open(target, "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except (IOError, OSError) as error:
        return None, "读不出来（%s）" % error
    except ValueError as error:
        return None, "不是合法 JSON（%s）" % error
    if not isinstance(data, dict):
        return None, "顶层不是对象"
    return data, ""


def _enabled_ids(section):
    """从 ``rules`` 段里取规则 id 清单。

    返回 ``(ids, error)``：``ids`` 是去重后的 id 列表（可能为空），
    ``error`` 是"这一项写错了"的说明（空串 = 没写或写对了）。
    """
    if not isinstance(section, dict) or CONFIG_ENABLED_KEY not in section:
        return [], ""
    raw = section.get(CONFIG_ENABLED_KEY)
    if raw is None:
        return [], ""
    if not isinstance(raw, list):
        return [], "%s.%s 必须是规则 id 数组" % (CONFIG_SECTION, CONFIG_ENABLED_KEY)
    ids = []
    for item in raw:
        text = "" if item is None else str(item).strip()
        if text and text not in ids:
            ids.append(text)
    return ids, ""


def _custom_scope(ids):
    """规则 id 清单 → 范围字符串（``custom:<id,id>``）。"""
    return SCOPE_CUSTOM_PREFIX + ":" + ",".join(ids)


def _parse_custom_scope(scope):
    """范围字符串里的规则 id 清单 —— ``custom`` 本身没有清单（返回 ``None``）。"""
    text = str(scope or "")
    if not text.startswith(SCOPE_CUSTOM_PREFIX):
        return None
    rest = text[len(SCOPE_CUSTOM_PREFIX):].lstrip(":").strip()
    if not rest:
        return None
    return [item.strip() for item in rest.split(",") if item.strip()]


def resolve_scope_detail(explicit=None, path=None):
    """本轮规则范围 + 来源，返回 ``{"scope", "ruleIds", "source", "configPath",
    "configValue", "note"}``。

    优先级：**显式参数 > 配置文件 > 默认（开全部）**。
    报告里靠 ``source`` / ``note`` 说清"范围是怎么定的"，
    避免读者把"只查了一条"当成"全都查过"。

    **``ruleIds`` 是这一轮真正开放的规则 id**（``None`` = 不限制 = 全部）。
    """
    target = path or config_path()
    detail = {
        "scope": SCOPE_ALL,
        "ruleIds": None,
        "source": SOURCE_MISSING,
        "configPath": target,
        "configValue": None,
        "note": "",
    }
    if explicit is not None and str(explicit).strip() != "":
        scope = normalize_scope(explicit)
        detail["scope"] = scope
        detail["source"] = SOURCE_EXPLICIT
        detail["ruleIds"] = scope_rule_ids(scope)
        return detail

    data, error = read_config(target)
    if error:
        detail["source"] = SOURCE_CONFIG_ERROR
        detail["note"] = "规则范围配置读不出来：%s；按默认开全部规则" % error
        return detail
    if data is None:
        detail["note"] = "没有规则范围配置文件（%s），按默认开全部规则" % target
        return detail

    section = data.get(CONFIG_SECTION)

    # **规则清单优先** —— 清单比 ``allRules`` 更具体。
    ids, enabled_error = _enabled_ids(section)
    if enabled_error:
        detail["source"] = SOURCE_CONFIG_INVALID
        detail["note"] = ("配置值 %s.%s 认不出来（%s），按默认开全部规则"
                          % (CONFIG_SECTION, CONFIG_ENABLED_KEY, enabled_error))
        return detail
    if ids:
        detail["scope"] = _custom_scope(ids)
        detail["ruleIds"] = ids
        detail["source"] = SOURCE_CONFIG
        detail["configValue"] = ids
        return detail
    if isinstance(section, dict) and CONFIG_ENABLED_KEY in section:
        # 写了清单但清单是空的 —— **空清单 = 一条都不开**，
        # 不能退回"全都要"（那会让读者以为查过全部规则）。
        detail["scope"] = _custom_scope([])
        detail["ruleIds"] = []
        detail["source"] = SOURCE_CONFIG
        detail["configValue"] = []
        detail["note"] = "配置里的规则清单是空的 —— 本轮一条规则都不开放"
        return detail

    if not isinstance(section, dict) or CONFIG_KEY not in section:
        detail["source"] = SOURCE_CONFIG_DEFAULT
        detail["note"] = ("配置里没写 %s.%s，按默认开全部规则"
                          % (CONFIG_SECTION, CONFIG_KEY))
        return detail

    raw = section.get(CONFIG_KEY)
    detail["configValue"] = raw
    text = "" if raw is None else str(raw).strip().lower()
    if text in _SCOPE_VALUES:
        detail["scope"] = _SCOPE_VALUES[text]
        detail["source"] = SOURCE_CONFIG
        detail["ruleIds"] = scope_rule_ids(detail["scope"])
        return detail
    detail["source"] = SOURCE_CONFIG_INVALID
    detail["note"] = ("配置值 %s.%s=%r 认不出来，按默认开全部规则"
                      % (CONFIG_SECTION, CONFIG_KEY, raw))
    return detail


def resolve_scope(explicit=None, path=None):
    """本轮规则范围 —— 显式传入优先，否则读 ``review_config.json``。

    配置文件缺失或写坏时是 ``all``（老行为不变）。
    """
    return resolve_scope_detail(explicit, path=path)["scope"]


def scope_rule_ids(scope):
    """这个范围下开放的规则 id —— ``None`` 表示不限制。

    ``custom``（不带清单）时读配置文件里的 ``rules.enabled`` ——
    这样跨进程（报告页重渲染）只传一个范围字符串也认得全。
    """
    scope = normalize_scope(scope)
    if scope == SCOPE_ALL:
        return None
    if scope == SCOPE_PLAINTEXT_PASSWORD:
        return [ONLY_RULE_ID]
    ids = _parse_custom_scope(scope)
    if ids is not None:
        return ids
    # 裸 ``custom`` → 回配置文件取清单。
    data, error = read_config()
    if error or not data:
        return None
    ids, enabled_error = _enabled_ids(data.get(CONFIG_SECTION))
    if enabled_error:
        return None
    return ids


def scope_modules(scope):
    """这个范围下要加载的规则包模块名。"""
    scope = normalize_scope(scope)
    if scope == SCOPE_ALL:
        return list(RULE_MODULES)
    if scope == SCOPE_PLAINTEXT_PASSWORD:
        return [ONLY_RULE_MODULE]
    ids = scope_rule_ids(scope)
    if ids is None:
        return list(RULE_MODULES)
    wanted = set(ids)
    return [name for name in RULE_MODULES
            if _module_rule_id(name) in wanted]


def _module_rule_id(module_name):
    """规则包模块名 → 规则 id（从 :data:`RULE_ID_TO_MODULE` 反查）。"""
    for rule_id, name in RULE_ID_TO_MODULE.items():
        if name == module_name:
            return rule_id
    return module_name


def scope_rule_entries(scope):
    """这个范围下开放的规则 → ``[{"id", "name"}]``。

    **报告正文要逐条列出开放了哪些规则** —— 只说"只开放了一部分"，
    读者不知道漏了什么。
    """
    entries = []
    for module_name in scope_modules(scope):
        try:
            module = __import__("board_core.review.rules." + module_name,
                                fromlist=[module_name])
        except ImportError:
            continue
        entries.append({"id": module.RULE_ID, "name": module.RULE_NAME})
    return entries


def scope_rule_names_text(scope, limit=0):
    """这个范围下开放的规则 → 「规则名（规则 id）」的顿号串。"""
    entries = scope_rule_entries(scope)
    if limit and len(entries) > limit:
        entries = entries[:limit]
    return "、".join("%s（%s）" % (item["name"], item["id"]) for item in entries)


def scope_open_summary(scope):
    """范围 → 「开放了全部 N 条规则（…）」/「只开放了 N 条规则（…）」。

    **两种说法不能混用** —— 开放清单就是全部规则时，写"只开放了…其它规则
    没有跑"是自相矛盾的，读者会以为还有规则没查。
    """
    entries = scope_rule_entries(scope)
    total = len(scope_rule_entries(SCOPE_ALL))
    names = scope_rule_names_text(scope)
    if not names:
        return ""
    if len(entries) >= total:
        return "本轮开放了全部 %d 条规则（%s）" % (total, names)
    return "本轮只开放了 %d 条规则（%s）" % (len(entries), names)


def scope_rest_clause(scope):
    """「其它规则本轮没有跑」那句提醒 —— 全开时没有"其它规则"，返回空串。"""
    entries = scope_rule_entries(scope)
    total = len(scope_rule_entries(SCOPE_ALL))
    if len(entries) >= total:
        return ""
    return "其它规则本轮没有跑"


def _expand_braces(pattern):
    """把 ``**/*.{ts,tsx}`` 展开成一组具体模式。

    没有花括号就原样返回。
    """
    if "{" in pattern and "}" in pattern:
        prefix, rest = pattern.split("{", 1)
        body, suffix = rest.split("}", 1)
        return [prefix + option + suffix for option in body.split(",")]
    return [pattern]


def _matches(rel_path, patterns):
    """glob 匹配（只支持 ``**`` 与 ``*``，够用即可）。

    **花括号模式要展开后再判顶层文件** —— 否则 ``**/*.{yaml,yml,properties}``
    匹配不到仓库根目录下的 ``application.yml``，
    顶层配置里的明文密码就永远扫不到（红线维度形同虚设）。
    """
    rel_path = rel_path.replace("\\", "/")
    for pattern in patterns:
        for expanded in _expand_braces(pattern):
            if fnmatch.fnmatch(rel_path, expanded):
                return True
            # ``**/*.java`` 应当也匹配顶层的 ``Foo.java``
            if expanded.startswith("**/") and fnmatch.fnmatch(rel_path, expanded[3:]):
                return True
    return False


def _checks_with_dimension(module):
    """给每个检查项补上它的检视维度。

    **维度取自检查项本身，不是从规则名推的** —— 一条风格规则包里
    混着"方法过长""空 catch"这类结构与红线问题时，按规则名归类会
    把该拦的东西混进风格提醒里。

    归属口径：``CHECK_DIMENSIONS`` 逐项覆盖 → 规则包的 ``DIMENSION`` →
    默认维度（代码风格）。
    """
    package_dimension = normalize_dimension(
        getattr(module, "DIMENSION", DEFAULT_DIMENSION))
    overrides = getattr(module, "CHECK_DIMENSIONS", None) or {}
    checks = []
    for check in (getattr(module, "CHECKS", None) or []):
        item = dict(check)
        check_id = item.get("id")
        if check_id in overrides:
            item["dimension"] = normalize_dimension(overrides[check_id])
        else:
            item["dimension"] = package_dimension
        checks.append(item)
    return checks


def load_rule(rule_ids=None, scope=None):
    """加载规则包，返回规则描述列表。

    每条描述：``{"id", "name", "checks", "applies", "scan"}``。

    ``scope`` 决定开放哪些规则（见 :func:`resolve_scope`）：

    - 不传 → 读 ``board_core/review/review_config.json``（默认开全部）；
    - ``plaintext-password`` → **只加载明文密码检测**；
    - ``custom:<id,id>`` → **只加载清单里的规则**。

    ``rule_ids`` 与 ``scope`` 取交集 —— 调用方点名要的规则不在开放范围内时，
    不会因为点名就把它放出来。
    """
    detail = resolve_scope_detail(scope)
    scope_value = detail["scope"]
    module_names = scope_modules(scope_value)
    allowed_ids = detail["ruleIds"]
    # ``None`` = 不按 id 过滤；**空列表 = 一条都不要**（点名要的规则全不在范围内时
    # 就是这个结果，不能因为"列表是空的"又退回成"全都要"）。
    wanted_ids = rule_ids
    if wanted_ids is not None and allowed_ids is not None:
        wanted_ids = [item for item in wanted_ids if item in allowed_ids]

    modules = {}
    for module_name in module_names:
        try:
            module = __import__("board_core.review.rules." + module_name,
                                fromlist=[module_name])
        except ImportError:
            # 某个规则包还没移植完，不该让整轮规则加载失败 ——
            # 少一条规则只是少查一项，不该把其它规则也拖下水。
            continue
        modules[module_name] = module

    rules = []
    for module_name in module_names:
        module = modules.get(module_name)
        if module is None:
            continue
        if wanted_ids is not None and module.RULE_ID not in wanted_ids:
            continue
        rules.append({
            "id": module.RULE_ID,
            "name": module.RULE_NAME,
            "checks": _checks_with_dimension(module),
            "applies": lambda path, patterns=module.APPLIES_TO: _matches(path, patterns),
            "scan": module.scan,
            "group": getattr(module, "GROUP", None),
            "category": getattr(module, "CATEGORY", None),
            "dimension": normalize_dimension(
                getattr(module, "DIMENSION", DEFAULT_DIMENSION)),
            # **触发条件**（可选）—— 声明"这次改动里出现什么，这条规则才相关"。
            # 没声明就永远相关；声明了但本次没触发，报告写「本次不适用」，
            # 而不是把"没检出问题"说成"查过了没问题"。
            "triggers": getattr(module, "TRIGGERS", None) or [],
        })
    return rules
