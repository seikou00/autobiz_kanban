# -*- coding: utf-8 -*-
"""**测试前置完整性** —— 「该做的准备没做，就别开始跑」的那道检查。

## 为什么单独一个模块

``evcheck.py`` 查的是**证据**（跑完的东西对不对）；
这里查的是**前置**（开跑之前该有的准备有没有）。

这两类缺口的性质不同：证据缺失通常是"没跑"，
前置缺失是**"跑都还没开始跑对"** —— 比如：

- 纯后端改动，却把浏览器端到端开着（白跑一遍，还可能点出一堆无关的截图）；
- 端到端**没先写用例清单**就上手点 —— 截图一堆，读者不知道它在验证什么；
- 没做**影响分析** —— 不知道该点哪个菜单、哪个页面、哪个按钮，
  只能瞎点，截图与本次改动无关；
- 页面**没有数据** —— 既没查过也没造过，截一堆空白页当成证据；
- 端到端**没探测宿主回放能力**就选了逐步模式 —— 把优先路径跳过了；
- 记了「未执行」却**没写原因** —— 报告 3.5「未做场景与原因」就没内容。

## 产物契约（**六份产物**）

前三份落在 ``<FEATURE_DIR>/review/`` 下，查数/造数记录与回放能力探测记录落在
``<FEATURE_DIR>/review/evidence/`` 下（它们是**做过的证据**，跟浏览器产物同目录）：

### 0. ``evidence/browser-mode.json`` —— 宿主回放能力探测记录

::

    {"mode": "stepwise",
     "recordingTools": false,
     "probe": "调用 inAppBrowser_list_recordings",
     "probeResult": "工具不存在（宿主未开启内置浏览器回放）",
     "fallbackReason": ""}

``mode`` 取 ``script`` / ``stepwise``；``recordingTools`` 是探测结论（true / false）；
``fallbackReason`` **只在 ``recordingTools=true`` 且走逐步模式时必填**
（允许回退的两种情况：脚本修 1 次重跑 1 次仍失败 / save hook 报「索引损坏 / 脚本库已满」）。
**插件查不到宿主的工具列表** —— 这份记录由 agent 写，插件核实的只是
「有没有探测记录」与「结论自不自洽」。

### 1. ``impact-analysis.json`` —— 修改影响分析

::

    {
      "generatedAt": "2026-11-20T15:00:00",
      "backend":  {"repoRoot": "D:/work/backend",
                   "changedApis": [{"method": "POST", "path": "/staff/export",
                                    "file": "StaffController.java", "line": 42}]},
      "frontend": {"repoRoot": "D:/work/frontend",
                   "changedFiles": ["src/views/staff/list.vue"],
                   "affectedPages": [
                     {"page": "/staff/list",
                      "menu": "人员管理 > 人员列表",
                      "buttons": ["导出", "查询"],
                      "apis": ["/staff/export"],
                      "routeFile": "src/router/modules/staff.js",
                      "source": "agent",
                      "note": ""}]},
      "notes": []
    }

- ``source`` = ``"auto"`` 表示这条是**脚本给的候选**（还没确认）；
  agent 补全菜单与按钮后改成 ``"agent"``；
- ``menu`` 必须是**能照着点的路径**（如 ``"人员管理 > 人员列表"``）——
  写不出菜单就说明影响分析没做透。

### 2. ``browser-cases.json`` —— 端到端**用例清单**（先写清单，再动手）

::

    {"cases": [
      {"id": "C1", "name": "导出超过 5000 条被拒",
       "menu": "人员管理 > 人员列表", "page": "/staff/list",
       "actions": ["点击导出", "选择超过上限的文件"],
       "expected": "提示超出上限，列表不变",
       "data": "D1", "status": "通过", "reason": ""}]}

每条必填：``id`` / ``name`` / ``menu`` / ``page`` / ``actions``（非空）/
``expected`` / ``data``（指向 ``test-data.json`` 里的数据 id）。

### 3. ``test-data.json`` —— 数据前提清单（先查后造）

::

    {"data": [
      {"id": "D1", "name": "50 条在职员工",
       "how": "select ... 查不到就 insert into staff (...) values (...)",
       "source": "jdbc:mysql://localhost:3306/hr",
       "status": "已定位", "reason": "",
       "frontendPage": "/staff/list",
       "frontendFilters": [{"field": "dept_id", "value": 10}]}]}

``frontendFilters`` —— **造数前先看前端页面有哪些筛选项**（搜索框 / 下拉 / 日期区间 /
状态 / 机构），把这条数据要命中的字段与取值写下来；页面确实没有筛选条件就写
``frontendFilterNote``。不写就等于「随便造数」：前端按自己的条件一筛就查不到。

**每个筛选项分三套命名空间** —— 写的时候别混：

| 字段 | 属于哪一层 | 是什么 | 例 |
|---|---|---|---|
| ``field`` | 库层 | 库表列名 | ``cust_group_cd`` |
| ``value`` | 库层 | 库里存的值 | ``大众合计`` |
| ``param`` | 页面请求层 | 前端请求参数名 | ``custGroupCd`` |
| ``pageValue`` | 页面请求层（可选） | 页面实际提交的枚举码 | ``customerGroup`` |
| ``label`` | 页面显示层 | 页面上显示的中文 | ``客群`` |

**库里存的值和页面上的值本来就不相等** —— 所以不要拿 ``value`` 去对齐
页面实测取值。核对规则：声明了 ``pageValue`` 就以它为准；没声明时
``value`` 或 ``label`` 任一命中实测取值即算对。``value`` 另外只参与
``filterQuery`` 的库层核对（库里那列与那个值得出现在查询里）。

``status`` 只认三个值：

| 值 | 什么时候用 | 必须配什么 |
|---|---|---|
| ``已定位`` | 查数查到可用数据，直接用真实那行 | 查询语句 + 命中行数（>0）+ 数据锚点 |
| ``已造`` | 查过了、确实没有，按 ``how`` 造出来了 | 查询语句 + 造数动作 + 可识别标记 + 清理方式 |
| ``不可造`` | 查过、也试过造，通道确实不通 | 试过什么 + 报什么错，**依赖它的用例必须记「未执行 + 原因」** |

**「未造」「阻塞」「空」不再是合法状态** —— 数据没到位不是终点，
先查后造这条流程走没走过，要能在 ``review/evidence/data-probe.json`` 里核对：

::

    {"data": [
      {"id": "D1",
       "query": "select count(*) from staff where status='A' and dept_id=10",
       "rows": 0,
       "seed": "insert into staff (name, dept_id, status) values ('AUTODEV-D1-01', 10, 'A')",
       "marker": "name 前缀 AUTODEV-D1-",
       "cleanup": "跑完 delete from staff where name like 'AUTODEV-D1-%'",
       "filterQuery": "select count(*) from staff where status='A' and dept_id=10 and name like 'AUTODEV-D1-%'",
       "filterRows": 1,
       "anchor": "dept_id=10 / status=A",
       "tried": ""}]}

``query`` 是**先查后造的「先查」**（``不可造`` 也要有，否则等于没查过就说没数据）；
``rows`` 记命中行数；``seed`` / ``marker`` / ``cleanup`` 只有真造了才要；
``filterQuery`` / ``filterRows`` 是**带前端筛选项的那次查询**与命中行数 ——
证明造出来的数据在页面上真的筛得到（``filterRows`` 必须是 0 以外的正数）；
``anchor`` 记「已定位」时钉住的是哪一行（维度组合 / 主键）；
``tried`` 记「不可造」时实际试过什么、报什么错。

## 检查项

| 编号 | 查什么 | 什么算毛病 |
|---|---|---|
| ① | 前端路径与改动对不对得上 | ``test-targets.json`` 填了前端路径，但**本次前端仓库零改动** → 前端路径不算数；浏览器端到端不该开着 |
| ② | 前端改了却不做端到端 | 本次有前端改动，但 ``browser.enabled=false`` 且没在 ``delivery.json`` 写明不测的理由 |
| ③ | 影响分析 | 该做端到端却**没有** ``impact-analysis.json``；或里面还是脚本候选（``source=auto``）没补全 |
| ④ | 用例清单 | 该做端到端却**没有** ``browser-cases.json``；或字段不齐（含 ``focus`` —— 改动点位置）；或引用的数据 id 不存在 |
| ⑤ | 数据前提（**先查后造，不许跳过**） | 缺 ``test-data.json``；用例引用的数据**没有查数记录**（``evidence/data-probe.json``）；状态写成了 ``未造`` / ``阻塞`` / 空（这三个是旧口径，等于跳过流程）；``已造`` 缺 ``seed`` / ``marker`` / ``cleanup``；``已定位`` 命中行数不大于 0 或缺 ``anchor``；``不可造`` 缺 ``tried``，或依赖它的用例没记「未执行 + 原因」 |
| ⑤′ | **造数有没有对齐前端筛选项** | 数据项既没写 ``frontendFilters`` 也没写 ``frontendFilterNote``（= 随便造数）；声明了筛选项却没写 ``filterQuery``；``filterRows`` 是 0（造的数据在页面上筛不出来） |
| ⑤″ | **造数的库是不是页面查的库** | 后端配置里的 ``jdbc:*://host:port/db`` 与 ``dataSources`` 对不上 —— 数据写进 A 库、页面查 B 库，页面必然是空的（判不出来只提示不拦） |
| ⑤‴ | **造的值是不是页面在用的值** | 声明的 ``param`` 不在实测请求参数里（页面上没有这个筛选项）；**页面层取值**不在实测取值里（声明了 ``pageValue`` 就以它为准；没声明时 ``value`` 或 ``label`` 任一命中即算对）（造的值页面筛不出来）；``label`` 与页面显示的中文对不上（枚举码与中文没对上）；实测记录里既没有 ``pageRequest`` 也没有 ``filterOptions`` |
| ⑥ | 清单 ↔ 实际证据对账 | 实际跑的用例不在清单里；清单里该跑的用例没跑 |
| ⑦ | 服务受管 | baseUrl 的端口上有人在听，但 ``review/processes.json`` 里**没有**对应登记 —— 这服务不是用插件脚本起的，Stop 不会停它 |
| ⑧ | 未执行要有原因 | 用例记了「未执行」却没写原因（清单或端到端产物任一处） —— 报告 3.5「未做场景与原因」靠它 |
| ⑨ | 端到端模式探测过没有 | 走了逐步模式却没有 ``evidence/browser-mode.json``；探测到**有**回放工具却走逐步模式且没写 ``fallbackReason``；``recordingTools`` 不是 true / false；``mode`` 取值非法；记录说没有回放工具却走脚本模式（结论自相矛盾） |
| ⑩ | **说的模式有没有真走** | ``browser-mode.json`` 写「脚本模式」+ ``recordingTools=true``，却**一份脚本产物都没有**（``review/browser-script.spec.ts`` 与 ``review/browser-script.json`` 都不在）—— 实际是逐步硬跑，记录与事实矛盾；有回放工具却走逐步模式、且**连脚本都没生成过**（没有脚本痕迹）→ 回退理由不成立；新注册记录的 ``effective`` 还必须由宿主索引、执行文件与权威副本实际 hash 证明 |
| ⑪ | **截图里有没有真实数据** | 依赖业务数据的用例没写 ``dataRows``（截图里可见几行数据）；``dataRows`` 是 0（空列表 / 「暂无数据」的截图不是证据）；数据确实没有却判了「通过」 |

只用标准库，**要求 Python 3.7+**。
"""

import io
import json
import os
import re
import urllib.parse

from . import casediff
from . import node_scope
from . import skipped as review_skipped
from . import testdepth
from . import testselection
from . import teststage
from .safewrite import to_text

ERROR = "error"
WARN = "warn"
NOTE = "note"

# **字符串类型** —— ``json.loads`` 出来的是 ``str``。
STRING_TYPES = (str,)


def _test_selection(feature_dir):
    """统一读取测试节点选择；任何异常都退回旧 testdepth 口径。"""
    try:
        return testselection.read(feature_dir)
    except Exception:
        return None


def _e2e_waived_with_reason(feature_dir):
    """``test.e2e`` **被人决定不做**时返回原因（没跳过返回空串）。

    认这几种：
    - 用户在 testNodes 里点了跳过（``explicitNodes``）；
    - 看板「跳过当前节点」按钮按过（``workflowSkippedNodes``）；
    - 用户自己选了「轻量」档（``preset=light`` 且档位是显式选的）。

    **不认**「预设自动判定本次不适用」—— 那不是人的决定，
    开了浏览器端到端时该查的（pageStep、筛选项序列）还得查。
    """
    if not feature_dir:
        return ""
    try:
        if testselection.is_node_skipped(feature_dir, testselection.E2E_NODE):
            return (testselection.node_skip_reason_of(feature_dir, testselection.E2E_NODE)
                    or u"已跳过 test.e2e")
        selection = _test_selection(feature_dir)
        if isinstance(selection, dict) \
                and (selection.get("preset") or "") == testdepth.LIGHT \
                and selection.get("preset_explicit"):
            return u"本轮测试预设=轻量，端到端允许不做"
    except Exception:
        return ""
    return ""

# 产物文件名（相对 ``<FEATURE_DIR>/review/``）
IMPACT_FILE = "impact-analysis.json"
CASES_FILE = "browser-cases.json"
DATA_FILE = "test-data.json"
# 查数/造数记录：``review/evidence/data-probe.json``
PROBE_FILE = "data-probe.json"
# 宿主回放能力探测记录：``review/evidence/browser-mode.json``
MODE_FILE = "browser-mode.json"
# 脚本注册记录：``review/browser-script.json``（脚本模式跑过就有）
SCRIPT_FILE = "browser-script.json"
# 脚本权威副本：``review/browser-script.spec.ts``（生成脚本时留下的留档）
SPEC_FILE = "browser-script.spec.ts"
SCRIPT_INDEX_NAME = "browser.json"
SCRIPT_CASE_MAP_FILE = "browser-script-cases.json"
SCRIPT_AUTO_MARKER = "autobizdevops:"
# 分册用例清单（B 批）—— 端到端按批次回放（宿主单次回放上限 10 条）时，
# 第二批及以后的用例写在这个文件里。
BATCH_CASES_FILE = "browser-cases.batchB.json"

AREA = "测试前置"

# 用例状态 —— 与产物里写的口径一致
CASE_STATUS_NOT_RUN = "未执行"
CASE_STATUS_UNVERIFIABLE = "无法判定"
CASE_UNVERIFIABLE_ALIASES = (CASE_STATUS_UNVERIFIABLE.lower(), "blocked", "unverifiable")
# 「通过」的各种写法 —— 判「这条用例算跑通了」时用。
CASE_PASSED_STATUSES = ("通过", "成功", "已通过", "passed", "ok")
# 端到端跑的两种模式 —— **脚本模式是默认路径**
MODE_SCRIPT = "script"
MODE_STEPWISE = "stepwise"
BROWSER_MODES = (MODE_SCRIPT, MODE_STEPWISE)
#: **合法回退类型**（探测到有回放工具却走逐步模式时，`fallbackType` 只能取这些值）。
#:
#: - ``script-retry-exhausted`` —— 脚本修 1 次、重跑 1 次仍失败；
#: - ``index-corrupt`` —— 宿主脚本索引损坏；
#: - ``library-full`` —— 宿主脚本库已满；
#: - ``replay-context-no-login`` —— **回放上下文没有登录态**（宿主新建的
#:   回放上下文与交互面板的会话不是同一份，页面被重定向到无权限页）。
#:   这类是**环境问题，不是脚本失败** —— 不该消耗「修 1 次重跑 1 次」的名额。
BROWSER_FALLBACK_TYPES = ("script-retry-exhausted", "index-corrupt",
                          "library-full", "replay-context-no-login")
# 数据前提状态 —— 只有这三种算「走过先查后造的流程」
DATA_STATUS_READY = "已造"
DATA_STATUS_LOCATED = "已定位"
DATA_STATUS_UNAVAILABLE = "不可造"
DATA_STATUS_MISSING_WRITER = "缺写入口"
DATA_STATUS_MISSING_TEMPLATE = "缺口径模板"
# 「环境无数据」是造数路径全部排查后的终态，不是查到 0 行就允许归档。
DATA_STATUS_ENV_MISSING = "环境无数据"
DATA_STATUS_KNOWN = (DATA_STATUS_LOCATED, DATA_STATUS_READY,
                     DATA_STATUS_UNAVAILABLE, DATA_STATUS_MISSING_WRITER,
                     DATA_STATUS_MISSING_TEMPLATE, DATA_STATUS_ENV_MISSING)


def _read_json(path):
    if not path or not os.path.isfile(path):
        return None
    try:
        handle = io.open(path, encoding="utf-8")
    except Exception:
        return None
    try:
        return json.load(handle)
    except Exception:
        return None
    finally:
        handle.close()


# ── 浏览器脚本：纯名称对账与实际有效性 ──────────────────────────────────


def _case_names(items):
    """从名称字符串或 ``{name/title: ...}`` 列表取名称，保留顺序与重复。"""
    names = []
    for item in items or []:
        if isinstance(item, dict):
            name = item.get("name") or item.get("title") or ""
        else:
            name = item
        name = to_text(name).strip()
        if name:
            names.append(name)
    return names


def _duplicates(names):
    seen = set()
    duplicates = []
    for name in names:
        if name in seen and name not in duplicates:
            duplicates.append(name)
        seen.add(name)
    return duplicates


def reconcile_case_names(planned_cases, script_cases, result_cases=None):
    """纯名称对账，供 save / finalize / 前置检查共用，不读写任何文件。

    返回三方唯一名称、缺项/多项与重复项。``result_cases`` 为 ``None`` 时
    只对账清单与脚本。任何缺项、多项或重复都不得被静默去重掩盖。
    """
    planned = _case_names(planned_cases)
    script = _case_names(script_cases)
    results = _case_names(result_cases) if result_cases is not None else None
    planned_set = set(planned)
    script_set = set(script)
    output = {
        "plannedCases": list(dict.fromkeys(planned)),
        "scriptCases": list(dict.fromkeys(script)),
        "missing": [name for name in dict.fromkeys(planned)
                    if name not in script_set],
        "extra": [name for name in dict.fromkeys(script)
                  if name not in planned_set],
        "duplicates": {
            "plannedCases": _duplicates(planned),
            "scriptCases": _duplicates(script),
        },
    }
    if results is not None:
        result_set = set(results)
        output["resultCases"] = list(dict.fromkeys(results))
        output["missingResults"] = [name for name in dict.fromkeys(planned)
                                    if name not in result_set]
        output["extraResults"] = [name for name in dict.fromkeys(results)
                                  if name not in planned_set]
        output["missingScriptResults"] = [name for name in dict.fromkeys(script)
                                          if name not in result_set]
        output["extraScriptResults"] = [name for name in dict.fromkeys(results)
                                        if name not in script_set]
        output["duplicates"]["resultCases"] = _duplicates(results)
    output["ok"] = not (output["missing"] or output["extra"]
                        or any(output["duplicates"].values())
                        or output.get("missingResults")
                        or output.get("extraResults")
                        or output.get("missingScriptResults")
                        or output.get("extraScriptResults"))
    return output


def _text_file(path):
    try:
        handle = io.open(path, encoding="utf-8")
    except Exception:
        return None
    try:
        return handle.read()
    except Exception:
        return None
    finally:
        handle.close()


def _script_digest(text):
    import hashlib
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def _same_file_path(first, second):
    return os.path.normcase(os.path.abspath(first)) == \
        os.path.normcase(os.path.abspath(second))


def browser_script_status(feature_dir):
    """按注册记录、宿主索引、执行文件和权威副本的实际内容计算有效性。

    ``effective`` 不是元数据里的自述：索引必须唯一指向该文件，执行文件与
    权威副本的 sha256 都必须等于注册记录的 ``contentHash``。只读，不修产物。
    """
    metadata = _read_json(_review_path(feature_dir, SCRIPT_FILE))
    status = {"effective": False, "metadata": metadata, "problems": [],
              "scriptCases": []}
    if not isinstance(metadata, dict):
        status["problems"].append("browser-script.json 不存在或不是对象")
        return status

    problems = status["problems"]
    file_name = to_text(metadata.get("fileName") or "").strip()
    library_dir = to_text(metadata.get("libraryDir") or "").strip()
    digest = to_text(metadata.get("contentHash") or "").strip().lower()
    if not file_name or file_name in (".", "..") or "/" in file_name \
            or "\\" in file_name:
        problems.append("browser-script.json 的 fileName 不是安全文件名")
    if not library_dir or not os.path.isabs(library_dir):
        problems.append("browser-script.json 的 libraryDir 不是绝对路径")
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        problems.append("browser-script.json 的 contentHash 缺失或不是 sha256")
    if metadata.get("effective") is not True:
        problems.append("browser-script.json 未标记 effective=true")

    if library_dir and os.path.isabs(library_dir):
        index_path = os.path.join(library_dir, SCRIPT_INDEX_NAME)
        index = _read_json(index_path)
        if not isinstance(index, dict) or not isinstance(index.get("entries"), list):
            problems.append("宿主 browser.json 不存在、损坏或 entries 不是列表")
        else:
            matches = [item for item in index["entries"]
                       if isinstance(item, dict)
                       and to_text(item.get("fileName") or "").strip() == file_name]
            if len(matches) != 1:
                problems.append("宿主索引中 fileName=%s 的条目数不是 1（实际 %d）"
                                % (file_name or "（空）", len(matches)))
            else:
                entry = matches[0]
                expected_description = SCRIPT_AUTO_MARKER + os.path.basename(feature_dir)
                if entry.get("description") != expected_description:
                    problems.append("宿主索引条目的 description 与当前 feature 不一致")
                entry_hash = to_text(entry.get("contentHash") or "").strip().lower()
                if entry_hash and entry_hash != digest:
                    problems.append("宿主索引条目的 contentHash 与注册记录不一致")

    if file_name and library_dir and os.path.isabs(library_dir) \
            and file_name not in (".", "..") and "/" not in file_name \
            and "\\" not in file_name:
        execution_path = os.path.join(library_dir, file_name)
        execution = _text_file(execution_path)
        if execution is None:
            problems.append("宿主执行文件不存在或不可读：%s" % execution_path)
        elif digest and _script_digest(execution) != digest:
            problems.append("宿主执行文件内容 hash 与注册记录不一致")

    spec_path = os.path.abspath(_review_path(feature_dir, SPEC_FILE))
    registered_spec_path = to_text(metadata.get("scriptPath") or "").strip()
    if registered_spec_path and not _same_file_path(registered_spec_path, spec_path):
        problems.append("脚本权威副本不是当前 feature 的规范路径：%s" % spec_path)
    # 只读当前 feature 的规范副本，绝不拿元数据里的外部路径替代证据。
    spec = _text_file(spec_path)
    actual_script_cases = []
    if spec is None:
        problems.append("脚本权威副本不存在或不可读：%s" % spec_path)
    else:
        if digest and _script_digest(spec) != digest:
            problems.append("脚本权威副本内容 hash 与注册记录不一致")
        actual_script_cases = [match.group(2).strip()
                               for match in re.finditer(
                                   r"""\brun\s*\(\s*(["'])([^"']{1,200})\1""", spec)
                               if match.group(2).strip()]

    case_map_path = to_text(metadata.get("caseMapPath") or "").strip()
    case_map_path = case_map_path or _review_path(feature_dir, SCRIPT_CASE_MAP_FILE)
    case_map = _read_json(case_map_path)
    if not isinstance(case_map, dict):
        problems.append("browser-script-cases.json 不存在或不是对象")
    else:
        if digest and to_text(case_map.get("contentHash") or "").strip().lower() != digest:
            problems.append("用例对照的 contentHash 与注册记录不一致")
        if case_map.get("scriptCases") != metadata.get("scriptCases"):
            problems.append("用例对照的 scriptCases 与注册记录不一致")
        registered_cases = metadata.get("scriptCases")
        if isinstance(registered_cases, list):
            unique_actual = list(dict.fromkeys(actual_script_cases))
            if registered_cases != unique_actual:
                problems.append("注册记录的 scriptCases 与权威副本 run(...) 不一致")

    status["scriptCases"] = actual_script_cases
    status["effective"] = not problems
    return status


def _problem(level, message, fix=None):
    """一条问题。

    ``fix`` 是**「该往哪个文件里补什么」的具体片段** —— 报错只给结论、
    不给片段的话，agent 每次都要回头翻文档猜字段层级（``browser.userVisibleOutput``
    到底在 ``browser`` 段里还是顶层？试了才知道）。**报错就要能直接照着改。**
    """
    item = {"area": AREA, "level": level, "message": to_text(message)}
    if fix:
        item["fix"] = to_text(fix)
    return item


def _fix_snippet(path, snippet):
    """「照着这个改」的提示（文件 + 可独立解析的 JSON 片段）。

    片段统一交给 ``json.dumps``；用例名等动态文本不再手工拼 JSON，避免引号、
    反斜杠或换行把修复建议变成坏 JSON。
    """
    return u"照着改 %s：\n%s" % (
        path, json.dumps(snippet, ensure_ascii=False, indent=2))



def _review_path(feature_dir, *parts):
    return os.path.join(feature_dir, "review", *parts)


def _text_of(value):
    if isinstance(value, (list, tuple)):
        return u"、".join([_text_of(item) for item in value])
    if isinstance(value, dict):
        return u""
    if value is None:
        return u""
    return to_text(value)


def _nonempty(value):
    """非空字符串 / 非空列表。"""
    if value is None:
        return False
    if isinstance(value, (list, tuple)):
        return len(value) > 0
    if isinstance(value, dict):
        return len(value) > 0
    text = to_text(value).strip()
    return bool(text)


def _tried_of(item, record):
    """「实际试过什么」写在哪都认 —— **两处任一非空就算写过**。

    **为什么要两处都认** —— 数据状态写在 ``review/test-data.json``，
    而「试过什么」的字段校验只看 ``review/evidence/data-probe.json``。
    两者分居两处（实测踩过：在 ``test-data.json`` 里补了 800 字 ``tried``，
    重跑**仍然报同一句**，因为校验读的是另一个文件）。

    现在：``review/test-data.json`` 或 ``review/evidence/data-probe.json``
    **任一处**写了 ``tried`` 就算数。
    """
    for source in (record, item):
        if isinstance(source, dict) and _nonempty(source.get("tried")):
            return True
    return False


def _truthy(value):
    """是不是「真」—— 布尔、字符串（``true`` / ``yes`` / ``1``）都认。"""
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = to_text(value).strip().lower()
    return text in ("true", "yes", "y", "1", "是", "对")


def _applied_filter_of(record):
    """**后端实际下发的过滤口径**写没写。

    **为什么单独要这个字段** —— 接口返回 200 + ``success=true`` 但列表为空时，
    最容易分不清两件事：「我用的筛选口径没命中」与「表里确实没这批数据」。
    前者换个日期/机构范围就能查到，后者才是「环境无数据」。
    写清实际下发的条件（快照日期 / 机构范围 / 统计口径），结论才可复核。

    **两处都认** —— ``appliedFilter`` 字段，或 ``query`` 文本里已经写了
    具体条件（像 ``where dw_snsh_dt='2026-12-01' and org_level='2'``）。
    """
    if not isinstance(record, dict):
        return False
    if _nonempty(record.get("appliedFilter")):
        return True
    query = to_text(record.get("query") or "").strip()
    if not query:
        return False
    # **query 里有具体条件就算写过** —— 「select * from t」这种没条件的
    # 空壳不算（它说明不了任何口径）。
    lowered = query.lower()
    return (" where " in lowered or lowered.startswith("where ")) and "=" in query


# ── 读现状 ──────────────────────────────────────────────────────────────


def read_scope(feature_dir):
    """``review/test-scope.json``（没有就返回空字典）。"""
    payload = _read_json(_review_path(feature_dir, "test-scope.json"))
    return payload if isinstance(payload, dict) else {}


def read_delivery(feature_dir):
    """``review/delivery.json``（人工写的状态覆盖）。"""
    payload = _read_json(_review_path(feature_dir, "delivery.json"))
    return payload if isinstance(payload, dict) else {}


def read_registry(feature_dir):
    """``review/processes.json``（服务登记）。"""
    payload = _read_json(_review_path(feature_dir, "processes.json"))
    if not isinstance(payload, dict):
        return {}
    services = payload.get("services")
    return {"services": services if isinstance(services, list) else []}


def _delivery_status(delivery, key):
    """``delivery.json`` 里某类证据写没写状态（写了就当人工声明过）。"""
    value = delivery.get(key)
    if not isinstance(value, dict):
        return ""
    for field in ("status", "result", "conclusion"):
        text = value.get(field)
        if isinstance(text, STRING_TYPES) and to_text(text).strip():
            return to_text(text).strip()
    return ""


def frontend_changed(scope):
    """本次改动**有没有落在前端仓库**。"""
    part = scope.get("frontend")
    if not isinstance(part, dict):
        return False
    changed = part.get("changedFiles")
    if isinstance(changed, list) and changed:
        return True
    modules = part.get("modules")
    if isinstance(modules, list):
        for module in modules:
            if isinstance(module, dict):
                files = module.get("changedFiles")
                if isinstance(files, list) and files:
                    return True
    return False


def browser_enabled(feature_dir):
    """``test-targets.json`` 里浏览器端到端是不是开着。"""
    try:
        from . import testscope
        conditions = testscope.read_conditions(feature_dir)
    except Exception:
        return False
    browser = conditions.get("browser")
    if not isinstance(browser, dict):
        return False
    return browser.get("enabled") is True


def browser_user_visible(feature_dir):
    """后端改动是否影响用户可见输出（话术、接口返回的页面展示等）。"""
    try:
        from . import testscope
        conditions = testscope.read_conditions(feature_dir)
    except Exception:
        return False
    browser = conditions.get("browser")
    return isinstance(browser, dict) and browser.get("userVisibleOutput") is True


def targets_frontend_path(feature_dir):
    """``test-targets.json`` 里前端项目路径（没填返回空串）。"""
    try:
        from . import testscope
        targets = testscope.read_targets(feature_dir)
    except Exception:
        return ""
    frontend = targets.get("frontend")
    if not isinstance(frontend, dict):
        return ""
    path = frontend.get("path")
    if isinstance(path, STRING_TYPES):
        return to_text(path).strip()
    return ""


# ── ① ② 前端路径与浏览器开关 ───────────────────────────────────────────


def check_targets_scope(feature_dir):
    """前端路径 / 浏览器开关 ↔ 本次改动，对不上的点名。"""
    problems = []
    scope = read_scope(feature_dir)
    delivery = read_delivery(feature_dir)
    changed = frontend_changed(scope)
    user_visible = browser_user_visible(feature_dir)
    enabled = browser_enabled(feature_dir)
    frontend_path = targets_frontend_path(feature_dir)
    from . import uservisible
    prepared_visible = uservisible.from_prepare(feature_dir).get("visible") is True
    visible_output = user_visible or prepared_visible

    # **E2E 节点已按选择跳过**（轻量预设 / 显式 skipped / 看板跳过按钮）——
    # 浏览器开关与页面范围不再硬拦，只如实 NOTE 记录原因（不静默）。
    selection = _test_selection(feature_dir)
    if isinstance(selection, dict) and _e2e_waived_with_reason(feature_dir):
        reason = (testselection.node_skip_reason_of(feature_dir, testselection.E2E_NODE)
                  or u"端到端允许不做")
        return [_problem(
            NOTE,
            u"test.e2e 节点已跳过（%s）—— 不强制浏览器端到端；报告会如实写明这一类未做。"
            % reason.rstrip(u"。.；; "))]

    # prepare 的静态识别只是线索；发现用户可见输出后，必须显式开启浏览器并
    # 在 test-targets.json 确认 userVisibleOutput=true。只写 prepare-gaps 不放行。
    if visible_output and (not enabled or not user_visible):
        problems.append(_problem(
            ERROR,
            u"prepare 已识别到用户可见输出，但浏览器端到端未启用，或尚未显式确认 "
            u"browser.userVisibleOutput=true —— 这是前置硬错误，不能只记录在 prepare-gaps.json。",
            _fix_snippet(
                u"review/test-targets.json",
                {"browser": {"enabled": True, "userVisibleOutput": True}})))

    if frontend_path and not changed and not visible_output:
        problems.append(_problem(
            ERROR,
            u"test-targets.json 里填了前端项目路径（%s），但本次改动没有落在前端仓库，"
            u"也没有声明 browser.userVisibleOutput=true（后端改动影响页面展示）—— "
            u"前端路径不算数；确实要测页面就补用户可见输出依据。" % frontend_path,
            _fix_snippet(
                u"review/test-targets.json",
                {"browser": {"enabled": True, "userVisibleOutput": True}})))

    if enabled and not changed:
        if visible_output:
            return problems
        status = _delivery_status(delivery, "browserTest")
        if status:
            problems.append(_problem(
                NOTE,
                u"浏览器端到端开着，但本次前端没有改动、也未声明用户可见输出 —— "
                u"已经在 delivery.json 里写了状态（%s）。" % status))
        else:
            problems.append(_problem(
                ERROR,
                u"浏览器端到端开着（browser.enabled=true），但本次改动只在后端，"
                u"且未声明 browser.userVisibleOutput=true —— "
                u"后端话术/接口返回会展示在页面上时，必须保留端到端验证；"
                u"确实没有用户可见输出才关掉浏览器，或在 delivery.json 写状态与理由。",
                _fix_snippet(
                    u"review/test-targets.json",
                    {"browser": {"enabled": True, "userVisibleOutput": True}})))

    if changed and not enabled:
        status = _delivery_status(delivery, "browserTest")
        if status:
            return problems
        # **test.e2e 节点已跳过** —— 节点选择本身就是理由，不再要求
        # 另写一份 delivery.json 状态。
        e2e_skipped = bool(_e2e_waived_with_reason(feature_dir))
        if e2e_skipped:
            skipped_reason = (testselection.node_skip_reason_of(
                feature_dir, testselection.E2E_NODE) or u"端到端允许不做")
        if e2e_skipped:
            problems.append(_problem(
                NOTE,
                u"本次改动**落在前端仓库**，浏览器端到端是关的 —— "
                u"test.e2e 节点已跳过（%s），报告会如实写明这一类未做；"
                u"要覆盖页面就启用 test.e2e 节点。"
                % (skipped_reason.rstrip(u"。.；; ") or u"端到端允许不做")))
            return problems
        problems.append(_problem(
            ERROR,
            u"本次改动**落在前端仓库**，但浏览器端到端是关的"
            u"（browser.enabled 不是 true）—— 要么做端到端，"
            u"要么在 review/delivery.json 里写明 browserTest 的状态与不测的理由。"))
    return problems


def check_launch_port_alignment(feature_dir):
    """**起服务前**核对 ``launch`` / ``baseUrl`` / proxy target 的端口。

    三个来源都明确写出端口且不一致时属于确定冲突，必须 ERROR；动态值或
    未显式写端口时不猜，交给启动探活与早期业务探针。

    **proxy 只跟「指向本后端」的 target 比端口** —— 前端仓库里还有网关、
    别的应用的代理，端口不同是正常的；把它们算进来只会报出一堆假冲突。
    判定「指向本后端」有两条硬条件：

    1. **host 与 ``backend.baseUrl`` 同一个服务**（``localhost`` 与
       ``127.0.0.1`` 视为同一个）—— 指向网关域名的 target 不是本后端；
    2. **路径前缀与 ``baseUrl`` 的 context-path 相关**（相同、为其子路径，
       或其为子路径）—— 别的应用（``/wmlogproxyui`` 之类）的代理与本后端无关。

    两条都满足仍端口不一致才是真冲突。**判定依据全部落到
    ``review/evidence/proxy-port-alignment.json``**（``scannerFacts`` 逐条记
    「扫到的是什么 / 为什么算 / 为什么不算」），报告与评审能自己核对。

    **确实指向本后端但端口该不同的**，可以在
    ``review/test-targets.json`` 顶层写 ``proxyExclusions`` 声明排除
    （每条要有 ``reason``，否则不认）—— 声明会记进上面那份证据。
    """
    problems = []
    targets = _read_json(_review_path(feature_dir, "test-targets.json"))
    if not isinstance(targets, dict):
        return problems
    for key in ("backend", "frontend"):
        part = targets.get(key)
        if not isinstance(part, dict):
            continue
        launch = to_text(part.get("launch") or "").strip()
        base_url = to_text(part.get("baseUrl") or "").strip()
        if not launch or not base_url:
            continue
        launch_port = _port_in_command(launch)
        url_port = _port_in_url(base_url)
        if not launch_port or not url_port:
            continue
        if launch_port == url_port:
            continue
        problems.append(_problem(
            ERROR,
            u"%s 的启动命令用的是端口 %s，baseUrl 写的是 %s —— **先对齐再起服务**："
            u"改完 test-targets.json 再调 start_service.py；已经起过又改配置的话，"
            u"先走停止链路，再用新值重启并重新登记。"
            % (key, launch_port, url_port)))

    backend = targets.get("backend") if isinstance(targets.get("backend"), dict) else {}
    frontend = targets.get("frontend") if isinstance(targets.get("frontend"), dict) else {}
    frontend_repo = to_text(frontend.get("path") or "").strip()
    backend_url = to_text(backend.get("baseUrl") or "").strip()
    if frontend_repo and backend_url:
        try:
            from . import probe
            clues = probe.detect_proxy_clues(frontend_repo)
            parsed_backend = urllib.parse.urlsplit(backend_url)
            backend_port = parsed_backend.port or (443 if parsed_backend.scheme == "https" else 80)
            backend_host = _host_key(parsed_backend.hostname)
            backend_path = parsed_backend.path or ""
            exclusions = _proxy_exclusions(targets)
            facts = []
            seen = set()
            for item in clues.get("items") or []:
                target = to_text(item.get("target") or "").strip()
                if not target:
                    continue
                parsed = urllib.parse.urlsplit(target)
                if parsed.scheme not in ("http", "https") or not parsed.hostname:
                    continue
                target_port = parsed.port or (443 if parsed.scheme == "https" else 80)
                prefix = to_text(item.get("prefix") or "").strip()
                fact = {
                    "file": to_text(item.get("file") or ""),
                    "line": item.get("line") or 0,
                    "target": target,
                    "prefix": prefix,
                    "port": target_port,
                }
                if _host_key(parsed.hostname) != backend_host:
                    fact["verdict"] = "not-this-backend"
                    fact["reason"] = (u"target 指向 %s，与 backend.baseUrl 的 %s 不是同一个服务"
                                      % (parsed.hostname, parsed_backend.hostname))
                    facts.append(fact)
                    continue
                if not _paths_related(prefix, backend_path):
                    fact["verdict"] = "path-unrelated"
                    fact["reason"] = (u"代理路径前缀 %s 与 backend.baseUrl 的 context-path %s "
                                      u"不是同一条路由" % (prefix or "(空)", backend_path or "/"))
                    facts.append(fact)
                    continue
                fact["verdict"] = "related"
                if target_port == backend_port:
                    fact["reason"] = u"端口一致（%d）" % backend_port
                    facts.append(fact)
                    continue
                fact["reason"] = u"端口 %d ≠ backend.baseUrl 的 %d" % (target_port, backend_port)
                matched = _proxy_exclusion_matched(exclusions, fact)
                if matched:
                    fact["verdict"] = "excluded"
                    fact["exclusion"] = matched
                    facts.append(fact)
                    continue
                fact["verdict"] = "conflict"
                facts.append(fact)
                key = target_port
                if key in seen:
                    continue
                seen.add(key)
                problems.append(_problem(
                    ERROR,
                    u"前端 proxy target %s 的端口是 %d，但 backend.baseUrl 的端口是 %d —— "
                    u"先对齐 proxy / launch / baseUrl，再启动服务。" % (target, target_port, backend_port),
                    _fix_snippet(
                        "review/test-targets.json",
                        {"proxyExclusions": [{
                            "target": target, "port": target_port,
                            "reason": u"写清为什么这条 proxy 不指向本后端",
                        }]})))
            _write_proxy_alignment(feature_dir, {
                "checkedAt": _now_text(),
                "backendBaseUrl": backend_url,
                "backendHost": parsed_backend.hostname or "",
                "backendPort": backend_port,
                "backendPath": backend_path or "/",
                "scannedCount": len(facts),
                "scannerFacts": facts,
                "exclusions": exclusions,
                "summary": u"扫到 %d 条前端 proxy target，%d 条判定与本后端相关，%d 条端口冲突" % (
                    len(facts),
                    len([item for item in facts if item.get("verdict") == "related"]),
                    len([item for item in facts if item.get("verdict") == "conflict"])),
                "boundary": (u"只比对指向本后端 host、且路径前缀与 context-path 相关的 proxy target；"
                             u"网关与其它应用的代理不参与比对（判定依据见 scannerFacts）"),
            })
        except Exception:
            pass
    return problems


# ── proxy 端口对齐：归属判定与排除声明 ────────────────────────────────────

# 回环地址 —— ``localhost`` / ``127.0.0.1`` / ``0.0.0.0`` 指的是同一个服务，
# 拿它们当不同 host 比对会凭空造出冲突。
_LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "0.0.0.0", "::1")


def _host_key(host):
    """host 归一：去掉端口与大小写，回环地址统一成同一个键。"""
    text = to_text(host or "").strip().lower()
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    if text in _LOOPBACK_HOSTS:
        return "loopback"
    return text


def _path_key(path):
    """路径归一：去掉重复与结尾斜杠，空路径当根路径。"""
    parts = [item for item in to_text(path or "").split("/") if item]
    return "/" + "/".join(parts) if parts else "/"


def _paths_related(prefix, backend_path):
    """proxy 路径前缀与后端 context-path 是不是同一条路由。

    **只认「同一条」与「包住后端路径」两种** —— proxy 前缀等于后端
    context-path，或 proxy 前缀是后端 context-path 的祖先（``/api`` 覆盖
    ``/api/v2``）。

    **proxy 前缀比后端更深（``/focusone/auth`` 之于 ``/focusone``）不算**：
    那种规则通常转发到网关而不是本后端，端口不同是正常的；静态扫描
    认不准就不算冲突（不猜）。
    """
    left = _path_key(prefix)
    right = _path_key(backend_path)
    if left == right:
        return True
    if left == "/" or right == "/":
        return False
    return right.startswith(left + "/")


def _proxy_exclusions(targets):
    """``test-targets.json`` 顶层的 ``proxyExclusions`` 声明（合法的才认）。"""
    raw = targets.get("proxyExclusions")
    if not isinstance(raw, list):
        return []
    result = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        if not to_text(item.get("reason") or "").strip():
            # **没写原因的排除不认** —— 免得一句空理由就把真冲突消掉了。
            continue
        result.append(item)
    return result


def _proxy_exclusion_matched(exclusions, fact):
    """这条 proxy 是否被声明排除；返回命中的声明（没有就返回空串）。"""
    for item in exclusions or []:
        target = to_text(item.get("target") or "").strip()
        prefix = to_text(item.get("prefix") or "").strip()
        port = item.get("port")
        if target and target != fact.get("target"):
            continue
        if prefix and _path_key(prefix) != _path_key(fact.get("prefix")):
            continue
        if port is not None:
            try:
                if int(port) != int(fact.get("port")):
                    continue
            except (TypeError, ValueError):
                continue
        if not target and not prefix and port is None:
            continue
        return item
    return ""


def _write_proxy_alignment(feature_dir, payload):
    """把判定依据落到 ``review/evidence/proxy-port-alignment.json``。"""
    try:
        from . import safewrite
        path = os.path.join(feature_dir, "review", "evidence", "proxy-port-alignment.json")
        safewrite.atomic_write_json(path, payload)
        return path
    except Exception:
        return ""


def _now_text():
    import time
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _port_in_command(command):
    """从启动命令里认端口 —— 认不出返回空串（**不猜**）。"""
    import re
    patterns = (r"-Dserver\.port[=:]\s*(\d+)",
                r"--server\.port[=:]\s*(\d+)",
                r"--port[= ]\s*(\d+)",
                r"-p\s+(\d+)")
    for pattern in patterns:
        match = re.search(pattern, command)
        if match:
            return match.group(1)
    return ""


def _port_in_url(url):
    """从地址认端口；HTTP/HTTPS 未显式写端口时返回默认端口。"""
    import re
    match = re.search(r"://[^/:]+(?::(\d+))?", url)
    if not match:
        return ""
    if match.group(1):
        return match.group(1)
    return "443" if url.lower().startswith("https://") else "80"


# ── ③ 影响分析 ─────────────────────────────────────────────────────────


def check_impact_analysis(feature_dir):
    """该做端到端却没有影响分析（或还是脚本候选）→ 点名。"""
    problems = []
    if not browser_enabled(feature_dir):
        return problems
    payload = _read_json(_review_path(feature_dir, IMPACT_FILE))
    if not isinstance(payload, dict):
        problems.append(_problem(
            ERROR,
            u"要做端到端却没有影响分析 —— 先跑 "
            u"`python \"<插件根目录>/hooks/impact_analysis.py\" --feature \"<特性名>\"` "
            u"生成 %s，再把受影响的页面/菜单/按钮补全。"
            u"不知道该点哪里，截图就只是随手拍的。" % IMPACT_FILE))
        return problems

    frontend = payload.get("frontend")
    pages = frontend.get("affectedPages") if isinstance(frontend, dict) else None
    if not isinstance(pages, list) or not pages:
        problems.append(_problem(
            ERROR,
            u"%s 里没有 affectedPages —— 影响分析要落到「哪些页面受影响」，"
            u"否则端到端不知道该进哪个菜单、点哪个按钮。" % IMPACT_FILE))
        return problems

    proxy_gaps = frontend.get("proxyGaps") if isinstance(frontend, dict) else None
    for gap in proxy_gaps or []:
        if not isinstance(gap, dict) or gap.get("blocking") is not True:
            continue
        if gap.get("confirmed") is True and gap.get("resolution") != "unknown":
            continue
        problems.append(_problem(
            ERROR,
            u"前端 proxy target 仍无法确认：%s —— 动态/非法 target 必须先确认实际地址与路径前缀，"
            u"再把对应 proxyGaps 项标为 confirmed=true 并填写 resolution。"
            % (gap.get("message") or gap.get("file") or "未知位置")))

    auto_left = []
    for index, page in enumerate(pages):
        if not isinstance(page, dict):
            problems.append(_problem(ERROR, u"%s 的 affectedPages[%d] 不是对象。" % (IMPACT_FILE, index)))
            continue
        # **别名兼容** —— 人工/agent 写 ``name`` / ``menuPath`` 是常见习惯，
        # 以前校验器只认 ``page`` / ``menu``，于是报「没写 page / 没写 menu」，
        # 白绕两轮才改对。现在认这两个别名（**不改产物**，只是不再报错），
        # 文档里给的最小必填键仍是 ``page`` / ``menu``。
        page_name = page.get("page")
        if not _nonempty(page_name):
            page_name = page.get("name")
        page_menu = page.get("menu")
        if not _nonempty(page_menu):
            page_menu = page.get("menuPath")
        name = _text_of(page_name) or u"affectedPages[%d]" % index
        if not _nonempty(page_name):
            problems.append(_problem(
                ERROR, u"%s 里 affectedPages[%d] 没写 page —— 要写清楚是哪个页面"
                       u"（写 name 也可以，但规范键名是 page）。"
                % (IMPACT_FILE, index)))
        if not _nonempty(page_menu):
            problems.append(_problem(
                ERROR,
                u"%s 里 %s 没写 menu —— 端到端要照着菜单走，"
                u"写不出菜单说明影响分析没做透（写 menuPath 也可以，"
                u"但规范键名是 menu）。" % (IMPACT_FILE, name)))
        source = to_text(page.get("source") or "").strip().lower()
        if source == "auto":
            auto_left.append(name)
        role_hints = page.get("roleHints")
        if role_hints is not None and not isinstance(role_hints, list):
            problems.append(_problem(
                ERROR, u"%s 里 %s 的 roleHints 必须是列表。" % (IMPACT_FILE, name)))
        elif role_hints:
            role_confirmed = page.get("roleConfirmed") is True \
                or _nonempty(page.get("roleConfirmation"))
            if not _nonempty(page.get("displayRole")) and not role_confirmed:
                problems.append(_problem(
                    ERROR,
                    u"%s 里 %s 检测到 roleHints，但没写 displayRole，也没有显式角色确认"
                    u"（roleConfirmed=true 或 roleConfirmation）—— 分行/总行页面不能用错角色执行。"
                    % (IMPACT_FILE, name)))
    if auto_left:
        problems.append(_problem(
            ERROR,
            u"影响分析里还有脚本候选（source=auto）：%s —— 候选只能用于探索，"
            u"不能作为最终执行依据；确认页面、菜单、按钮和角色后改成 agent。"
            % u"、".join(auto_left)))
    return problems


def _norm_page(value):
    """页面路径比较口径：去查询串/锚点、去首尾空白与尾部斜杠、忽略大小写。"""
    text = to_text(value or "").strip()
    if not text:
        return ""
    text = text.split("#", 1)[0].split("?", 1)[0].strip().lower()
    if len(text) > 1:
        text = text.rstrip("/")
    return text


def _case_page_refs(case):
    """用例声明自己覆盖哪些页面（主页面 + 波及页 + coversPages）。"""
    refs = set()
    if not isinstance(case, dict):
        return refs
    for field in ("page", "impactPage"):
        norm = _norm_page(case.get(field))
        if norm:
            refs.add(norm)
    covers = case.get("coversPages")
    if isinstance(covers, list):
        for item in covers:
            if isinstance(item, dict):
                item = item.get("page") or item.get("path")
            norm = _norm_page(item)
            if norm:
                refs.add(norm)
    return refs


def _is_collateral_page(page):
    if not isinstance(page, dict):
        return False
    if page.get("collateral") is True:
        return True
    return to_text(page.get("impactKind") or "").strip().lower() == "collateral"


def check_impact_page_coverage(feature_dir):
    """**影响分析里的每个受影响页面都要有用例覆盖** —— 尤其被动波及的页面。

    根因：影响分析把后端接口调用链 / 路由代理带到的页面列进 affectedPages，
    但用例骨架在存在 PRD 验收标准时只按验收标准派生，波及页面整页漏掉；
    收工时只看「每条已有用例跑了没有」，不会发现某个受影响页面压根没有用例。
    于是别人只随手截一张图，页面里连造好的数据都没有。

    这个门禁要求：

    - ``affectedPages`` 里每个 ``page`` 都有至少一条用例覆盖
      （``case.page`` / ``case.impactPage`` / ``case.coversPages`` 任一匹配）；
    - 被动波及页面（``impactKind=collateral`` / ``collateral=true``）不能用
      ``dataIndependent`` 绕开造数，且必须写清 ``assertion``（要看到的真实业务
      内容，不能只截图占位）。
    """
    problems = []
    if not browser_enabled(feature_dir):
        return problems
    payload = _read_json(_review_path(feature_dir, IMPACT_FILE))
    if not isinstance(payload, dict):
        return problems
    frontend = payload.get("frontend")
    pages = frontend.get("affectedPages") if isinstance(frontend, dict) else None
    if not isinstance(pages, list) or not pages:
        return problems
    cases = _read_cases(feature_dir)
    if cases is None:
        return problems

    for index, page in enumerate(pages):
        if not isinstance(page, dict):
            continue
        page_name = to_text(page.get("page") or "").strip()
        norm = _norm_page(page_name)
        if not norm:
            continue
        matched = []
        for case in cases:
            if not isinstance(case, dict):
                continue
            if norm in _case_page_refs(case):
                matched.append(case)
        if not matched:
            problems.append(_problem(
                ERROR,
                u"%s 里受影响页面「%s」没有任何端到端用例覆盖 —— "
                u"受影响页面（包括后端接口调用链/路由配置带到的被动波及页面）"
                u"都要有用例、造数并截图核对，不能漏页。" % (IMPACT_FILE, page_name),
                _fix_snippet(
                    "review/browser-cases.json",
                    {"cases": [{"id": "C?", "name": u"波及页面：%s" % page_name,
                                "criteria": [], "menu": u"菜单路径",
                                "page": page_name, "actions": [u"筛选条件", u"点查询"],
                                "expected": u"列表中出现本轮数据",
                                "assertion": u"真实业务文本或字段",
                                "focus": u"改动点位置", "data": "D?",
                                "impactPage": page_name,
                                "collateral": True, "source": "impact"}]})))
            continue
        if not _is_collateral_page(page):
            continue
        for case in matched:
            case_name = to_text(case.get("name") or case.get("id") or "").strip()
            if _truthy(case.get("dataIndependent")):
                problems.append(_problem(
                    ERROR,
                    u"被动波及页面「%s」的用例「%s」声明了 dataIndependent —— "
                    u"波及页面同样要有造数并验证真实数据，不能只看空页面截图。"
                    % (page_name, case_name),
                    _fix_snippet(
                        "review/browser-cases.json",
                        {"id": case.get("id") or "C?", "name": case_name,
                         "data": "D?", "collateral": True,
                         "impactPage": page_name})))
                continue
            assertion_text = _text_of(case.get("assertion")).strip()
            if not assertion_text:
                problems.append(_problem(
                    ERROR,
                    u"被动波及页面「%s」的用例「%s」没写 assertion —— "
                    u"波及页面要验证真实数据/字段，不能只截一张页面图占位。"
                    % (page_name, case_name),
                    _fix_snippet(
                        "review/browser-cases.json",
                        {"id": case.get("id") or "C?", "name": case_name,
                         "assertion": u"页面中应看到的真实业务文本或字段"})))
            elif re.search(r"^(?:区域渲染|页面可打开|元素存在|可见)$",
                           assertion_text, re.I):
                problems.append(_problem(
                    ERROR,
                    u"被动波及页面「%s」的用例「%s」assertion 过弱（%s）—— "
                    u"改为真实业务文本或响应字段。" % (page_name, case_name,
                                                assertion_text)))
    return problems


# ── ④ 用例清单 ─────────────────────────────────────────────────────────


def _read_cases(feature_dir):
    payload = _read_json(_review_path(feature_dir, CASES_FILE))
    if not isinstance(payload, dict):
        return None
    cases = payload.get("cases")
    return cases if isinstance(cases, list) else None


#: 「这条用例本轮没跑」的状态写法 —— 与报告/自检同一套口径。
CASE_NOT_EXECUTED_STATUSES = ("未执行", "跳过", "skipped", "skip")


def _case_not_executed(case):
    """这条用例是不是「本轮没执行」。

    **为什么要单独判** —— 「未执行」的用例：
    - 不占宿主回放名额（它压根没回放）；
    - 不该触发「必须有截图证据」的要求（没跑就没有截图）；
    - 但**仍要参与覆盖判定**（它声明的验收标准因此没人覆盖，要写清原因）。
    """
    if not isinstance(case, dict):
        return False
    status = to_text(case.get("status") or "").strip().lower()
    return status in CASE_NOT_EXECUTED_STATUSES


def _read_batch_cases(feature_dir):
    """分册用例清单（B 批）—— ``review/browser-cases.batchB.json``。

    **为什么要读它** —— 端到端常按批次回放（宿主单次回放上限 10 条），
    B 批用例写在分册文件里。只读主清单会把 B 批的验收标准算成「没覆盖」，
    收工门禁因此永远差几条。
    """
    payload = _read_json(_review_path(feature_dir, "browser-cases.batchB.json"))
    if not isinstance(payload, dict):
        return []
    cases = payload.get("cases")
    return cases if isinstance(cases, list) else []


def _case_filter_sequence_problems(name, case, data_item):
    """用例的操作序列 ↔ 数据项的前端筛选项 —— 交叉校验。

    **为什么要有这个交叉校验**：阶段之间只靠磁盘产物传递，不传对话。
    数据阶段查出来「7/20+8/20 这组条件有数据」，如果只把库层字段
    （``stat_type_cd='M'``）写进产物，浏览器阶段根本不知道页面上该点
    哪几个下拉框，于是又用**页面默认条件**去查 —— 默认条件命不中数据，
    页面全是「暂无数据」，然后就被误判成「接口 401 / 签名不一致」。

    所以：**用例的 ``actions`` 必须能看出它用的是哪组筛选条件**。
    判定口径：数据项的 ``frontendFilters`` 里每个带 ``pageStep`` 的筛选项，
    其取值（``value`` 或 ``label``）都要出现在用例的操作描述里。
    """
    problems = []
    filters = data_item.get("frontendFilters")
    if not isinstance(filters, list) or not filters:
        return problems
    actions = case.get("actions")
    if isinstance(actions, list):
        actions_text = u" ".join(to_text(item) for item in actions)
    else:
        actions_text = to_text(actions or "")
    if not actions_text.strip():
        return problems
    missing = []
    for entry in filters:
        if not isinstance(entry, dict):
            continue
        step = _text_of(entry.get("pageStep")).strip()
        if not step:
            continue
        value = _text_of(entry.get("value")).strip()
        label = _text_of(entry.get("label")).strip()
        # **页面层取值优先** —— 用例的操作描述里出现的是页面上的中文或枚举码，
        # 不是库里存的值（两者本来就不必相等）。
        page_value = _text_of(entry.get("pageValue")).strip()
        candidates = [item for item in (label, page_value, value) if item]
        if not candidates:
            continue
        if not any(item in actions_text for item in candidates):
            missing.append(u"%s（%s）" % (step, u"/".join(candidates)))
    if not missing:
        return problems
    # **这一条是错误级，不是警告** —— 上一轮整轮最大的失误就出在这里：
    # 数据阶段查到了「哪组条件有数据」，浏览器阶段拿不到「该点哪几个下拉框」，
    # 用页面默认条件去查 → 表格全是「暂无数据」→ 被误判成接口/签名问题。
    #
    # **豁免要自己写** —— 这条用例确实不用这份数据的筛选项（例如它只用这份数据
    # 做前置准备，查询走的是另一组条件）时，在用例里写
    # ``dataFiltersNotUsed: true`` + ``dataFiltersNotUsedReason``；默认不豁免。
    if case.get("dataFiltersNotUsed") is True:
        reason = _text_of(case.get("dataFiltersNotUsedReason")).strip()
        if reason:
            return problems
        problems.append(_problem(
            ERROR,
            u"%s 的用例「%s」写了 ``dataFiltersNotUsed: true`` 却没写 "
            u"``dataFiltersNotUsedReason`` —— 豁免必须说清为什么这条用例"
            u"不用数据 %s 的筛选项，否则这就是一个自己给自己开的后门。"
            % (CASES_FILE, name, _text_of(data_item.get("id")) or u"（未命名）"),
            _fix_snippet(
                "review/browser-cases.json",
                {"id": name, "name": name, "dataFiltersNotUsed": True,
                 "dataFiltersNotUsedReason": "（写清这条用例为什么不用这组筛选项）"})))
        return problems
    problems.append(_problem(
        ERROR,
        u"%s 的用例「%s」的操作里没体现数据 %s 的筛选项（%s）—— "
        u"阶段之间只靠磁盘产物传递：用例必须写清**页面上点哪几个下拉框**"
        u"（如「分行=深圳罗湖支行 → 点查询」），不能只写字段名；"
        u"用页面默认条件去查，命不中数据就会看到「暂无数据」，"
        u"容易被误判成接口或签名问题。这条用例确实不用这组筛选项时，"
        u"写 ``dataFiltersNotUsed: true`` + ``dataFiltersNotUsedReason`` 显式豁免。"
        % (CASES_FILE, name, _text_of(data_item.get("id")) or u"（未命名）",
           u"、".join(missing)),
        _fix_snippet(
            "review/browser-cases.json",
            {"id": name, "name": name,
             "actions": ["指标类型=客群", "分行=深圳罗湖支行",
                         "日期=2026-11-29", "点查询"]})))
    return problems


def check_browser_cases(feature_dir):
    """先写用例清单再跑：清单缺失 / 字段不齐 / 数据引用悬空。"""
    problems = []
    if not browser_enabled(feature_dir):
        return problems
    cases = _read_cases(feature_dir)
    if cases is None:
        problems.append(_problem(
            ERROR,
            u"要做端到端却没有用例清单 —— 先写 %s（每条写清楚：走哪个菜单、"
            u"打开哪个页面、点哪些按钮、预期什么、依赖哪份数据），再动手点。"
            u"清单是照着做的依据，也是事后对账的依据。" % CASES_FILE))
        return problems
    if not cases:
        problems.append(_problem(ERROR, u"%s 的 cases 是空的 —— 这次到底要验什么？" % CASES_FILE))
        return problems
    # **回放上限只数「本轮真要跑」的用例** —— 「未执行」条目不占回放名额
    # （它压根没回放），却会被算进 10 条上限，于是「10 条已跑 + 1 条未执行」
    # 被判成超限，而覆盖判定又说这条未执行缺了验收标准 —— 两条规则互斥。
    executable_cases = [item for item in cases
                         if not _case_not_executed(item)]
    if len(executable_cases) > 10:
        problems.append(_problem(
            ERROR, u"%s 有 %d 条本轮要跑的用例，超过宿主回放上限 10 条；"
                    u"请拆轮执行，不要合并验收分支。"
                    % (CASES_FILE, len(executable_cases))))

    from . import delivery
    prd_text = delivery.read_text_file(os.path.join(feature_dir, "PRD.md"))
    prd_criteria = delivery.extract_acceptance_criteria(prd_text)
    criterion_ids = set(to_text(item.get("id")).strip() for item in prd_criteria
                        if isinstance(item, dict) and to_text(item.get("id")).strip())

    covered_criteria = set()
    data_ids = set()
    items_by_id = {}
    data_payload = _read_json(_review_path(feature_dir, DATA_FILE))
    if isinstance(data_payload, dict):
        for item in data_payload.get("data") or []:
            if isinstance(item, dict) and _nonempty(item.get("id")):
                data_ids.add(to_text(item.get("id")).strip())
                items_by_id[to_text(item.get("id")).strip()] = item

    for index, case in enumerate(cases):
        if not isinstance(case, dict):
            problems.append(_problem(ERROR, u"%s 的 cases[%d] 不是对象。" % (CASES_FILE, index)))
            continue
        name = _text_of(case.get("name")) or u"cases[%d]" % index
        status = to_text(case.get("status") or "").strip().lower()
        linked = case.get("criteria")
        linked = linked if isinstance(linked, list) else []
        collateral_case = (_truthy(case.get("collateral"))
                           or _nonempty(case.get("impactPage"))
                           or to_text(case.get("source") or "").strip() == "impact")
        if criterion_ids:
            if collateral_case and not linked:
                pass  # 被动波及页面用例不对应单条 PRD 验收标准
            elif len(linked) != 1:
                # **「未执行」的用例不按「必须关联一条验收标准」判** ——
                # 它没跑，验收标准有没有覆盖是另一件事（下面覆盖判定会说清）。
                if not _case_not_executed(case):
                    problems.append(_problem(
                        ERROR, u"%s 的用例「%s」必须且只能关联一条 PRD 验收标准，"
                                u"当前 criteria=%s；不同验收分支不得合并。"
                                % (CASES_FILE, name, json.dumps(linked, ensure_ascii=False))))
            else:
                criterion_id = to_text(linked[0]).strip()
                if criterion_id not in criterion_ids:
                    problems.append(_problem(
                        ERROR, u"%s 的用例「%s」关联了不存在的验收标准 %s。"
                                % (CASES_FILE, name, criterion_id)))
                else:
                    covered_criteria.add(criterion_id)
            if not _text_of(case.get("assertion")).strip():
                problems.append(_problem(
                    ERROR, u"%s 的验收用例「%s」没有 assertion —— "
                            u"必须写清要断言的真实话术/字段/文本，不能只断言区域渲染。"
                            % (CASES_FILE, name)))
            elif re.search(r"^(?:区域渲染|页面可打开|元素存在|可见)$",
                           _text_of(case.get("assertion")).strip(), re.I):
                problems.append(_problem(
                    ERROR, u"%s 的验收用例「%s」assertion 过弱（%s）—— "
                            u"改为真实业务文本或响应字段。"
                            % (CASES_FILE, name, case.get("assertion"))))
        if status and status not in ("通过", "pass", "passed", "未通过", "失败",
                                     "fail", "failed", "未执行", "跳过", "skipped",
                                     "skip") and status not in CASE_UNVERIFIABLE_ALIASES:
            problems.append(_problem(
                ERROR, u"%s 的用例「%s」状态「%s」不合法 —— "
                u"只用通过 / 未通过 / 无法判定 / 未执行。"
                % (CASES_FILE, name, case.get("status"))))
        # **「这条用例不依赖数据」** —— 允许显式声明（纯接口契约的用例
        # 不需要业务数据）。不声明就得写 ``data``。
        independent = _truthy(case.get("dataIndependent"))
        note = _text_of(case.get("dataNote")).strip()
        focus_note = _text_of(case.get("focusNote")).strip()
        required = [("id", "用例编号"),
                    ("name", "用例名"),
                    ("menu", "菜单路径"),
                    ("page", "页面路径"),
                    ("actions", "要点的按钮/操作"),
                    ("expected", "预期结果")]
        if not independent:
            required.append(("data", "依赖的数据 id"))
            # **依赖页面数据的用例必须有 focus** —— 改动在视口外时，
            # 截图拍到的全是无关内容，改动完全被遮住。
            required.append(("focus", "改动点位置（截图要滚动到哪一处）"))
        for field, hint in required:
            if not _nonempty(case.get(field)):
                if field == "focus":
                    problems.append(_problem(
                        ERROR,
                        u"%s 的用例「%s」没写 focus（改动点位置）—— "
                        u"改动在视口外时，截图拍到的全是无关内容，改动完全被遮住。"
                        u"写页面上能定位到改动那一处的文字"
                        u"（如「导出」按钮、某个列表字段名），脚本会先滚到那里再拍。"
                        % (CASES_FILE, name),
                        _fix_snippet(
                            u"review/browser-cases.json",
                            {"id": name, "name": name,
                             "focus": "页面上能定位到改动那一处的文字"})))
                    continue
                problems.append(_problem(
                    ERROR,
                    u"%s 的用例「%s」没写 %s（%s）—— 端到端用例缺一项，"
                    u"事后没人知道你验证了什么。" % (CASES_FILE, name, field, hint)))
        # **纯接口契约用例没有页面改动点** —— 不逼它写一个假的 focus，
        # 改写 focusNote 说明「改动验在哪、为什么页面上没有对应改动点」。
        # **focus 写了也算数**（页面上确实有改动点时照写 focus，不必再写 note）。
        if independent and not focus_note and not _nonempty(case.get("focus")):
            problems.append(_problem(
                ERROR,
                u"%s 的用例「%s」声明了 ``dataIndependent``，却既没写 focus"
                u"（改动点位置）也没写 focusNote —— 纯接口契约用例页面上本来就没有"
                u"对应改动点，硬写一个假的 focus 只会让脚本滚到不相干的地方。"
                u"改写 focusNote 说明这条用例验的是什么（哪个接口、哪个字段、"
                u"期望什么结果）。"
                % (CASES_FILE, name),
                _fix_snippet(
                    u"review/browser-cases.json",
                    {"id": name, "name": name, "data": "",
                     "dataIndependent": True,
                     "dataNote": "这条是纯接口契约用例，不依赖业务数据",
                     "focusNote": "改动只在接口响应里，页面上没有对应改动点；"
                                  "截图只留作环境证据"})))
        if independent and not note:
            problems.append(_problem(
                ERROR,
                u"%s 的用例「%s」声明了 ``dataIndependent`` 却没有写 ``dataNote``"
                u"（为什么不需要数据）—— 不写理由就成了一句「我不用检查」。"
                % (CASES_FILE, name),
                _fix_snippet(
                    u"review/browser-cases.json",
                    {"id": name, "name": name, "data": "",
                     "dataIndependent": True,
                     "dataNote": "这条是纯接口契约用例，不依赖业务数据"})))
        data_id = case.get("data")
        if _nonempty(data_id) and data_ids:
            if to_text(data_id).strip() not in data_ids:
                problems.append(_problem(
                    ERROR,
                    u"%s 的用例「%s」依赖数据 %s，但 %s 里没有这条数据 —— "
                    u"要么补上，要么改成不依赖数据（写 ``dataIndependent: true`` "
                    u"并说明理由）。"
                    % (CASES_FILE, name, _text_of(data_id), DATA_FILE)))
            else:
                problems.extend(_case_filter_sequence_problems(
                    name, case, items_by_id.get(to_text(data_id).strip()) or {}))

    # ── **断言强度** ──────────────────────────────────────────────────
    #
    # **只断言「区域渲染了」= 没验到分支差异。**
    # 本次实测：话术类改动的 7 条验收标准，脚本只断言了「页面能打开」，
    # 核心那条（「表现一般」有没有真的显示）**在浏览器里从未被断言过**。
    #
    # 判定口径：**``expected`` 与 ``assertion`` 都没写** → 提醒。
    # 不硬判「文本够不够具体」（插件没有语义理解），
    # 但**一条都没写**就一定是没写。
    weak = []
    for index, case in enumerate(cases):
        if not isinstance(case, dict):
            continue
        name = _text_of(case.get("name")) or u"cases[%d]" % index
        expected = _text_of(case.get("expected")).strip()
        assertion = _text_of(case.get("assertion")).strip()
        if not expected and not assertion:
            weak.append(name)
    if weak:
        problems.append(_problem(
            WARN,
            u"%s 里 %d 条用例没写「预期结果 / 断言目标」—— "
            u"**只断言「区域渲染了」等于没验到分支**（话术类改动只能靠"
            u"「那句话变成什么样」来验）。至少写清期望出现的那段具体文本：%s"
            % (CASES_FILE, len(weak), u"、".join(weak[:8])),
            _fix_snippet(
                u"review/browser-cases.json",
                {"id": "C1", "name": "客群-同组3支行-第2名→表现一般",
                 "expected": "话术命中「表现一般」", "assertion": "，表现一般"})))

    if criterion_ids:
        # **分册清单（B 批）也算覆盖** —— 端到端按批次回放，B 批用例写在
        # ``browser-cases.batchB.json`` 里；只算主清单会把 B 批的验收标准
        # 误判成「没人覆盖」，收工门禁永远差几条。
        for case in _read_batch_cases(feature_dir):
            if not isinstance(case, dict):
                continue
            linked = case.get("criteria")
            linked = linked if isinstance(linked, list) else []
            for item in linked:
                criterion_id = to_text(item).strip()
                if criterion_id and criterion_id in criterion_ids:
                    covered_criteria.add(criterion_id)
        missing_criteria = sorted(criterion_ids - covered_criteria)
        if missing_criteria:
            problems.append(_problem(
                ERROR,
                u"PRD 里有 %d 条验收标准没有对应的端到端用例 —— 缺：%s；"
                u"每个验收场景都要有用例，不得只挑一条探测/造数。"
                % (len(missing_criteria), u"、".join(missing_criteria))))

    # ── **就绪凭据的豁免** ────────────────────────────────────────────
    #
    # **豁免要自己写，且必须说清为什么** —— 「截图时就绪凭据」这套机制
    # 上线前的旧图没有这个字段，确实补记不了；但**空口一句「不适用」
    # 就放行，等于又一个自己给自己开的后门**。
    #
    # **在清单层就拦** —— 跑之前就能发现，不用等收工。
    for index, case in enumerate(cases):
        if not isinstance(case, dict):
            continue
        if not _truthy(case.get("readyEvidenceNotApplicable")):
            continue
        name = _text_of(case.get("name")) or u"cases[%d]" % index
        reason = _text_of(case.get("readyEvidenceNotApplicableReason")).strip()
        if reason:
            continue
        problems.append(_problem(
            ERROR,
            u"%s 的用例「%s」写了 ``readyEvidenceNotApplicable: true`` 却没写 "
            u"``readyEvidenceNotApplicableReason`` —— 豁免必须说清为什么"
            u"这张图没有就绪凭据（如「本轮之前拍的旧图，无法补记」），"
            u"否则这就是一个自己给自己开的后门。"
            % (CASES_FILE, name),
            _fix_snippet(
                u"review/browser-cases.json",
                {"id": name, "name": name,
                 "readyEvidenceNotApplicable": True,
                 "readyEvidenceNotApplicableReason":
                     u"（写清这张图为什么没有就绪凭据）"})))
    return problems


# ── ⑤ 数据前提：先查后造（不可跳过） ────────────────────────────────────


def _read_probe_records(feature_dir, problems=None):
    """``data-probe.json`` → ``{数据 id: 记录}``，逐条严格校验。

    坏记录不能被静默跳过后当成「只是缺记录」；``blockedBy`` 的每一项都必须是
    合法字符串引用，且重复 id 不以后值覆盖前值。
    """
    from . import gate

    path = os.path.join(feature_dir, "review", "evidence", PROBE_FILE)
    payload = _read_json(path)
    items = []
    if isinstance(payload, dict):
        items = payload.get("data")
        if not isinstance(items, list):
            if problems is not None:
                problems.append(_problem(ERROR, u"%s 的 data 必须是列表。" % PROBE_FILE))
            return {}
    elif isinstance(payload, list):
        items = payload
    elif payload is not None and problems is not None:
        problems.append(_problem(ERROR, u"%s 必须是对象或列表。" % PROBE_FILE))
        return {}

    records = {}
    for index, item in enumerate(items):
        label = u"%s 的 data[%d]" % (PROBE_FILE, index)
        if not isinstance(item, dict):
            if problems is not None:
                problems.append(_problem(ERROR, u"%s 不是对象。" % label))
            continue
        raw_id = item.get("id")
        if not isinstance(raw_id, STRING_TYPES) or not raw_id.strip():
            if problems is not None:
                problems.append(_problem(ERROR, u"%s 的 id 必须是非空字符串。" % label))
            continue
        data_id = raw_id.strip()
        if data_id in records:
            if problems is not None:
                problems.append(_problem(ERROR, u"%s 的 id「%s」重复。" % (PROBE_FILE, data_id)))
            continue
        refs = item.get("blockedBy")
        if refs is not None:
            if not isinstance(refs, list):
                if problems is not None:
                    problems.append(_problem(
                        ERROR, u"%s 的 blockedBy 必须是列表。" % label))
                continue
            invalid = [gate.blocked_ref_problem(ref) for ref in refs
                       if gate.blocked_ref_problem(ref)]
            if invalid:
                if problems is not None:
                    problems.append(_problem(
                        ERROR, u"%s 的 blockedBy 含非法引用：%s" % (label, u"；".join(invalid))))
                continue
        for field in ("query", "seed", "marker", "cleanup", "anchor", "tried"):
            if field in item and not isinstance(item.get(field), STRING_TYPES):
                if problems is not None:
                    problems.append(_problem(
                        ERROR, u"%s 的 %s 必须是字符串。" % (label, field)))
                break
        else:
            rows = _rows_of(item) if item.get("rows") is not None else None
            if item.get("rows") is not None and (rows is None or rows < 0):
                if problems is not None:
                    problems.append(_problem(
                        ERROR, u"%s 的 rows 必须是非负整数。" % label))
                continue
            records[data_id] = item
    return records


def _case_unverified(status):
    text = to_text(status or "").strip().lower()
    return text == CASE_STATUS_NOT_RUN or text in CASE_UNVERIFIABLE_ALIASES


def _rows_of(record, key="rows"):
    """``rows`` 取整数 —— 写的是字符串也算。"""
    value = record.get(key)
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    try:
        return int(to_text(value).strip())
    except (TypeError, ValueError):
        return None


def check_runtime_port_alignment(feature_dir):
    """服务**实际**监听的端口 ↔ ``baseUrl`` 写的端口 —— 对不上就报错。

    **为什么要有这一条** —— 端口是「执行过程中最容易猜错的一个值」：

    - 启动命令里可能带覆盖（``--set server.port=18091``）；
    - ``application.yml`` 里可能另写一个端口；
    - ``test-targets.json`` 的 ``baseUrl`` 又是第三个值。

    三处不一致时，后续步骤（探针、端到端、造数后的页面查询）会访问一个
    **根本没在跑**的端口 —— 表现是「连接被拒」，看起来像服务挂了，
    其实服务好好地跑在另一个端口上。

    **基准是运行时产物**（``review/evidence/runtime-config.json``）——
    那份端口是服务**应答过**的端口，不是猜的。

    **版本回归测试实例豁免** ——版本回归测试本来就要起两个实例、两个端口，端口不同是设计
    使然，不是配置没对上。
    """
    from . import runtimeconfig

    problems = []
    payload = runtimeconfig.read_runtime_config(feature_dir)
    if not payload:
        return problems
    service = runtimeconfig.runtime_service(feature_dir)
    if runtimeconfig.is_ab_service(service):
        return problems
    runtime_port = runtimeconfig.runtime_port(feature_dir)
    if not runtime_port:
        return problems
    targets = _read_json(_review_path(feature_dir, "test-targets.json"))
    if not isinstance(targets, dict):
        return problems
    backend = targets.get("backend") if isinstance(targets.get("backend"), dict) else {}
    base_url = to_text(backend.get("baseUrl") or "").strip()
    if not base_url:
        return problems
    url_port = _port_in_url(base_url)
    if not url_port or url_port == runtime_port:
        return problems
    problems.append(_problem(
        ERROR,
        u"服务「%s」**实际监听的是 %s**，但 test-targets.json 的 "
        u"backend.baseUrl 写的是 %s —— 后续步骤（探针 / 端到端 / 造数后"
        u"查页面）会打到一个**没在跑**的端口，表现为「连接被拒」，"
        u"看着像服务挂了，其实服务好好地跑在 %s。"
        % (service or u"后端", runtime_port, url_port, runtime_port),
        u"把 review/test-targets.json 的 backend.baseUrl 改成端口 %s"
        u"（http://localhost:%s/），再走停止链路重启并重新登记。"
        % (runtime_port, runtime_port)))
    return problems


def check_data_source_alignment(feature_dir):
    """造数连的库 ↔ 页面查的库 —— 是不是同一个。

    **「造 A 查 B」会造出完全不可用的截图** —— 数据写进去了、造数引擎自己
    verify 也过了（它查的就是 A 库），可页面查的是 B 库，页面必然是空的。

    口径：后端仓库配置里的 ``jdbc:*://host:port/db`` 与
    ``test-targets.json`` 的 ``dataSources`` 逐项比对。
    **判不出来只提示不拦**（配置不在仓库里 / 用变量取不到值）。
    """
    from . import datasource

    targets = _read_json(_review_path(feature_dir, "test-targets.json"))
    if not isinstance(targets, dict):
        return []
    return datasource.check_data_sources(feature_dir, targets)


def check_page_probe_alignment(feature_dir):
    """造数声明 ↔ 页面实测记录 —— 造的值页面上筛得出来吗。

    **三个具体坑**：

    - 页面上根本没有那个筛选项（``param`` 不在实测请求参数里）；
    - 造的值不是页面在用的枚举码（库里 ``01``、页面提交 ``01``、
      造了 ``1`` 就永远筛不出来）；
    - 枚举码与中文标签对不上（页面显示「在职」，标签写「离职」）。
    """
    from . import pageprobe

    return [_problem(item.get("level"), item.get("message"), item.get("fix"))
            for item in pageprobe.check_data_items(feature_dir)]


def _frontend_filter_problems(data_id, item, record):
    """数据项有没有对齐前端的筛选条件 —— 返回问题列表。

    **口径**：

    - ``frontendFilters`` —— 这个页面要命中的筛选项（字段 + 取值）；
      造出来的行必须命中它们，否则前端一筛就空；
    - ``frontendFilterNote`` —— 这个页面确实没有筛选条件时的说明（与上面二选一）；
    - ``filterQuery`` / ``filterRows`` —— **带筛选条件的只读查询与命中行数**
      （记在 ``evidence/data-probe.json`` 的这条数据记录里），
      证明「在页面筛选条件下确实查得到」。
    只认声明，不认自觉 —— 没声明、没证据就算没做。
    """
    problems = []
    filters = item.get("frontendFilters")
    note = item.get("frontendFilterNote")
    if not isinstance(filters, list) or not filters:
        if not _nonempty(note):
            problems.append(_problem(
                ERROR,
                u"数据 %s 没写 ``frontendFilters`` —— 造数前先看前端页面有哪些筛选项"
                u"（搜索框 / 下拉 / 日期区间 / 状态 / 机构），把这条数据要命中的字段与取值"
                u"写进 ``frontendFilters``；这个页面确实没有筛选条件就写 "
                u"``frontendFilterNote`` 说明一句。不写就等于随便造数 —— "
                u"前端按自己的筛选项一查就查不到，截图拍到的也是空列表。" % data_id))
        return problems
    names = []
    for entry in filters:
        if isinstance(entry, dict):
            names.append(_text_of(entry.get("field")) or u"(没写字段)")
        else:
            names.append(u"(不是对象)")
    # **库层字段 ≠ 页面操作序列** —— 只写 field/param/value，
    # 下一个阶段拿到产物也不知道「页面上该点哪几个下拉框」，
    # 于是又用页面默认值去查（默认条件命不中数据 → 页面全是「暂无数据」）。
    steps = []
    for entry in filters:
        if not isinstance(entry, dict):
            continue
        step = _text_of(entry.get("pageStep")).strip()
        if step:
            steps.append(step)
    if not steps:
        # **这一条是错误级，不是警告** —— 上一轮整轮最大的失误就出在这里：
        # 数据阶段查到了「哪组条件有数据」，只把库层字段写进产物，浏览器阶段
        # 拿不到「该点哪几个下拉框」，用页面默认条件去查 → 表格全是「暂无数据」
        # → 被误判成「接口 401 / 前后端签名不一致」，错误结论一路写进交付报告。
        # 只点名不拦的话，下一个阶段照样拿不到可执行序列。
        #
        # **豁免要自己写** —— 页面上确实没有可点的筛选项（例如这组条件是后端
        # 默认带上的）时，在数据项里写 ``pageStepsNotApplicable: true`` 并写清
        # ``pageStepsNotApplicableReason``；默认不豁免。
        exempt = item.get("pageStepsNotApplicable") is True
        exempt_reason = _text_of(item.get("pageStepsNotApplicableReason")).strip()
        if exempt and not exempt_reason:
            problems.append(_problem(
                ERROR,
                u"数据 %s 写了 ``pageStepsNotApplicable: true`` 却没写 "
                u"``pageStepsNotApplicableReason`` —— 豁免必须说清为什么"
                u"页面上没有可点的筛选项，否则这就是一个自己给自己开的后门。"
                % data_id,
                _fix_snippet(
                    "review/test-data.json",
                    {"id": data_id, "pageStepsNotApplicable": True,
                     "pageStepsNotApplicableReason": "（写清为什么页面上点不到这组条件）"})))
        elif not exempt:
            problems.append(_problem(
                ERROR,
                u"数据 %s 的前端筛选项只写了库层字段（%s），没写**页面操作序列** —— "
                u"补一项 ``pageStep``（页面上怎么点，如「分行=深圳罗湖支行」）。"
                u"阶段之间只靠磁盘产物传递，下一阶段拿不到「该点哪几个下拉框」"
                u"就会用页面默认值去查，默认条件往往命不中数据；"
                u"页面上确实点不到这组条件时，写 ``pageStepsNotApplicable: true`` "
                u"+ ``pageStepsNotApplicableReason`` 显式豁免。"
                % (data_id, u"、".join(names)),
                _fix_snippet(
                    "review/test-data.json",
                    {"id": data_id, "frontendFilters": [
                        {"field": "dept_id", "param": "deptId", "value": "10",
                         "label": "深圳罗湖支行", "pageStep": "分行=深圳罗湖支行"}]})))
    if not _nonempty(record.get("filterQuery")):
        problems.append(_problem(
            ERROR,
            u"数据 %s 声明了前端筛选项（%s），却没写带筛选条件的只读查询 ``filterQuery`` —— "
            u"「造出来的数据在页面上按这个条件查得到」要能核对，不能只靠声明。"
            % (data_id, u"、".join(names))))
        return problems
    filter_rows = _rows_of(record, "filterRows")
    if filter_rows is None:
        problems.append(_problem(
            ERROR,
            u"数据 %s 的 ``filterRows`` 没写 —— 带筛选条件查到了几行要记下来。"
            % data_id))
    elif filter_rows <= 0:
        problems.append(_problem(
            ERROR,
            u"数据 %s 按前端筛选项（%s）查到 0 行 —— 这条数据在页面上筛不出来，"
            u"要么把造的字段改成命中筛选项，要么换个真正能查到的数据。"
            % (data_id, u"、".join(names))))
    return problems


def _shot_version_problems(feature_dir):
    """截图证据的版本对不对得上 —— 返回问题列表。

    **截图是某个时刻拍的** —— 拍完之后代码又改了，那张截图证明的就不是
    当前代码的行为。宿主写浏览器产物时记下当时的 git head，这里拿它
    与当前 HEAD 比一比。

    **只点名，不硬拦** —— 代码在跑完测试之后改动是正常流程，硬拦会挡住
    正常收尾；判定与标记交给报告。

    **没记版本 → 提示但不拦** —— 宿主可能还没学会记 git head；这时该做
    的是提醒，不是拦住。
    """
    from . import gate as review_gate
    from . import scan as review_scan
    from . import shots as review_shots

    problems = []
    version = review_shots.load_shot_version(feature_dir)
    git_head = to_text(version.get("gitHead") or "").strip()
    if not git_head:
        problems.append(_problem(
            WARN,
            u"浏览器产物里没记拍摄时的 git head —— 报告无法核对截图证据"
            u"是不是当前代码拍的。写 ``review/evidence/browser-test.json`` 时"
            u"在顶层补一个 ``gitHead``（当前 HEAD）就能核对。"))
        return problems

    repo_root = review_gate.find_repo_root(feature_dir)
    if not repo_root:
        return problems
    state = review_scan.git_state(repo_root)
    current_head = to_text(state.get("head") or state.get("shortHead") or "").strip()
    if not current_head:
        return problems
    if review_shots._same_commit(git_head, current_head):
        return problems
    problems.append(_problem(
        WARN,
        u"截图拍摄时的代码版本是 %s，当前 HEAD 是 %s —— "
        u"截图证据与当前代码不是同一版，报告会把相关场景标成"
        u"「证据待重新确认」。要么重新截图，要么人工确认这批截图仍成立。"
        % (git_head, current_head)))
    return problems


def _shot_data_problems(name, case, actual):
    """截图里有没有真实业务数据 —— 返回问题列表。

    **口径**：

    - 用例结果里写 ``dataRows``（截图时页面上可见的业务数据行数）；
    - 依赖业务数据的用例（没声明 ``dataIndependent``）截图里必须**至少 1 行** ——
      空列表、「暂无数据」的截图不是证据，读者只会以为功能坏了；
    - 真的没有数据 → 这条用例就**不该判「通过」**，如实记「无法判定 / 未执行 + 原因」，
      或者按 ``autodev-test-data`` 的口径造出数据（造数前先看页面有哪些筛选项）。

    纯接口契约类用例声明了 ``dataIndependent`` → 不查（页面本来就不依赖业务数据）。
    """
    problems = []
    independent = _truthy((case or {}).get("dataIndependent")) \
        or _truthy((actual or {}).get("dataIndependent"))
    if independent:
        return problems
    status = to_text((actual or {}).get("status") or (case or {}).get("status") or "").strip()
    if _case_unverified(status):
        # 没跑 / 跑不了 —— 如实记了就不算「拿空截图充数」。
        return problems
    if status not in CASE_PASSED_STATUSES:
        # **只有「通过」才要求截图里有数据** —— 「未通过」的截图本来就可能是空的
        # （列表空 = 这就是要报的 bug），空截图是那条失败的证据，不该拦。
        return problems
    rows = (actual or {}).get("dataRows")
    if rows is None:
        rows = (case or {}).get("dataRows")
    if rows is None:
        problems.append(_problem(
            ERROR,
            u"用例「%s」没写 ``dataRows``（截图里能看到几行业务数据）—— "
            u"空页面截图不能当证据：写清这张图里有几行真实数据；"
            u"确实没有数据就把这条用例记成「无法判定 / 未执行 + 原因」，"
            u"或者按数据阶段的口径把数据造出来（造数前先看页面有哪些筛选项）。" % name))
        return problems
    try:
        count = int(to_text(rows).strip())
    except (TypeError, ValueError):
        problems.append(_problem(
            ERROR, u"用例「%s」的 ``dataRows`` 不是整数。" % name))
        return problems
    if count <= 0:
        problems.append(_problem(
            ERROR,
            u"用例「%s」的截图里一行业务数据都没有（``dataRows`` = %d）—— "
            u"空列表 / 「暂无数据」的截图不算证据：先把数据造出来（造数前先看页面的筛选项），"
            u"再重拍；数据真的造不出来就记「无法判定 / 未执行 + 原因」。"
            % (name, count)))
    return problems


def _shot_ready_problems(name, case, actual):
    """截图时页面到底渲没渲染完 —— 返回问题列表。

    **为什么产物侧还要再查一遍**：静态校验只管**写法**，管不了
    **运行时**。等加载的等待真超时了、浮层真没关、组件真只渲染了一半，
    这些只有产物里的凭据能说明。

    **凭据是脚本自己写的**（``readyEvidence``）：

    - ``ready``        —— 截图前确认过组件渲染完了（加载指示器消失）；
    - ``overlayClosed`` —— 截图前确认过浮层收起了；
    - ``focusReached`` —— 截图前确认过滚到了改动点。

    **只有「通过」才要求凭据** —— 「未通过 / 无法判定」的截图本来就
    可能是半成品，那正是要报的证据，不该拦。

    **纯接口契约用例不查** —— 页面上本来就没有业务组件。
    """
    problems = []
    independent = _truthy((case or {}).get("dataIndependent")) \
        or _truthy((actual or {}).get("dataIndependent"))
    if independent:
        return problems
    # **豁免要自己写** —— 老产物（这套凭据上线前拍的）没有这个字段，
    # 确实无法补记的，在用例里写 ``readyEvidenceNotApplicable: true``
    # + ``readyEvidenceNotApplicableReason``；默认不豁免。
    # **「豁免没写原因」由清单层拦**（``check_browser_cases``）——
    # 跑之前就能发现，不用等收工。
    if _truthy((case or {}).get("readyEvidenceNotApplicable")):
        return problems
    status = to_text((actual or {}).get("status") or (case or {}).get("status") or "").strip()
    if _case_unverified(status) or status not in CASE_PASSED_STATUSES:
        return problems
    evidence = (actual or {}).get("readyEvidence")
    if not isinstance(evidence, dict):
        problems.append(_problem(
            ERROR,
            u"用例「%s」没写 ``readyEvidence``（截图时的就绪凭据）—— "
            u"静态校验只管写法，管不了运行时：组件到底渲没渲染完、"
            u"浮层到底收没收起，只有截图那一刻的凭据能说明。"
            u"脚本里截图前要确认三件事并记下来："
            u"``ready``（加载指示器消失）、``overlayClosed``（浮层收起）、"
            u"``focusReached``（滚到改动点）。" % name))
        return problems
    missing = [key for key in ("ready", "overlayClosed", "focusReached")
               if key not in evidence]
    if missing:
        problems.append(_problem(
            ERROR,
            u"用例「%s」的 ``readyEvidence`` 缺 %s —— "
            u"截图时的就绪凭据要写全：``ready``（加载指示器消失）、"
            u"``overlayClosed``（浮层收起）、``focusReached``（滚到改动点）。"
            % (name, u"、".join(missing))))
        return problems
    # **凭据写「没就绪」却判了「通过」** —— 自相矛盾。
    not_ready = [key for key in ("ready", "overlayClosed")
                 if evidence.get(key) is False]
    if not_ready:
        problems.append(_problem(
            ERROR,
            u"用例「%s」判了「通过」，但 ``readyEvidence`` 里 %s 是 false —— "
            u"截图时组件还没渲染完 / 浮层还开着，这张图不是「通过」的证据；"
            u"要么等到位再拍，要么如实记「无法判定 / 未通过 + 原因」。"
            % (name, u"、".join(not_ready))))
    return problems


def check_test_data(feature_dir):
    """数据前提清单缺失 / 没查过就判「没数据」/ 造了却没留可核对的记录。"""
    problems = []
    cases = _read_cases(feature_dir)
    if cases is None:
        return problems
    # **这次不做端到端 → 不需要数据前提清单** —— 纯后端改动没有页面要造数据。
    # 清单存在但一条用例都没有（还没写）时也不要求 —— 等有用例了再要数据。
    if not browser_enabled(feature_dir) or not cases:
        return problems
    # 全部用例显式声明不依赖业务数据时，test-data.json / data-probe.json 都不是
    # 前置条件；只要混入一条依赖数据的用例，就仍按完整先查后造流程校验。
    if all(isinstance(case, dict) and _truthy(case.get("dataIndependent"))
           for case in cases):
        return problems
    payload = _read_json(_review_path(feature_dir, DATA_FILE))
    if not isinstance(payload, dict):
        problems.append(_problem(
            ERROR,
            u"有端到端用例清单却没有数据前提清单 —— 先写 %s："
            u"每份数据写清楚查什么、怎么造、落到没有。"
            u"页面上一片空白，就看不出这次改动影响了什么。" % DATA_FILE))
        return problems
    data = payload.get("data")
    if not isinstance(data, list) or not data:
        problems.append(_problem(ERROR, u"%s 的 data 是空的 —— 用例依赖什么数据？" % DATA_FILE))
        return problems

    statuses = {}
    items_by_id = {}
    for index, item in enumerate(data):
        if not isinstance(item, dict):
            problems.append(_problem(ERROR, u"%s 的 data[%d] 不是对象。" % (DATA_FILE, index)))
            continue
        data_id = to_text(item.get("id") or "").strip()
        if not data_id:
            problems.append(_problem(ERROR, u"%s 的 data[%d] 没写 id。" % (DATA_FILE, index)))
            continue
        for field, hint in (("name", "数据说明"), ("how", "怎么查、怎么造")):
            if not _nonempty(item.get(field)):
                problems.append(_problem(
                    ERROR, u"%s 里数据 %s 没写 %s（%s）。" % (DATA_FILE, data_id, field, hint)))
        statuses[data_id] = to_text(item.get("status") or "").strip()
        items_by_id[data_id] = item

    records = _read_probe_records(feature_dir, problems)

    # 按数据 id 聚合引用它的用例 —— 状态层面的毛病一条只点一次，别按用例刷屏
    users = {}
    for case in cases:
        if not isinstance(case, dict):
            continue
        data_id = to_text(case.get("data") or "").strip()
        if data_id and data_id in statuses:
            users.setdefault(data_id, []).append(case)

    for data_id in sorted(users):
        status = statuses[data_id]

        # 「未造 / 阻塞 / 空」以前算合格终态，现在不算 —— 那正是跳过流程的写法
        if status not in DATA_STATUS_KNOWN:
            problems.append(_problem(
                ERROR,
                u"数据 %s 的状态写的是「%s」—— 先查后造这条流程不能跳："
                u"只读查一遍，查到可用数据标「已定位」，没查到就把数据造出来标「已造」，"
                u"造数通道确实不通才标「不可造」；应用缺写入口标「缺写入口」，"
                u"可写但抄不出可信口径标「缺口径模板」，"
                u"并分别用 code:missing-writer / code:missing-data-template 阻塞；"
                u"只有连写入口与口径都排查仍无法造，才标「环境无数据」（依据见 %s）。"
                % (data_id, status or u"没填", PROBE_FILE)))
            continue

        record = records.get(data_id)
        if not isinstance(record, dict):
            problems.append(_problem(
                ERROR,
                u"数据 %s 标了「%s」却没有查数记录 —— 在 review/evidence/%s 里给它记一条："
                u"``query`` 只读查询语句、``rows`` 命中行数，"
                u"造过就补 ``seed`` / ``marker`` / ``cleanup``，定位到真实数据就补 ``anchor``，"
                u"造不出来就补 ``tried``（实际试过什么、报什么错）。"
                % (data_id, status, PROBE_FILE)))
            continue

        if not _nonempty(record.get("query")):
            problems.append(_problem(
                ERROR,
                u"数据 %s 的记录里没有 ``query``（只读查询语句）—— "
                u"没查过就没资格说「页面没数据」：先查目标数据源，把语句和 ``rows`` 记进 %s。"
                % (data_id, PROBE_FILE)))
            continue

        # **前端筛选项** —— 造出来的数据必须能被页面的筛选条件查到。
        # 不写就等于「随便造数」：前端一筛就空，截图拍到空列表，读者以为功能坏了。
        if status in (DATA_STATUS_READY, DATA_STATUS_LOCATED):
            problems.extend(_frontend_filter_problems(
                data_id, items_by_id.get(data_id) or {}, record))

        if status == DATA_STATUS_LOCATED:
            rows = _rows_of(record)
            if rows is None or rows <= 0:
                problems.append(_problem(
                    ERROR,
                    u"数据 %s 标「已定位」但 ``rows`` 是「%s」—— 没命中就不是已定位："
                    u"要么按 %s 的 ``how`` 把数据造出来改标「已造」，"
                    u"要么如实标「不可造」，别拿空白页当结论。"
                    % (data_id, _text_of(record.get("rows")) or u"没填", DATA_FILE)))
            elif not _nonempty(record.get("anchor")):
                problems.append(_problem(
                    ERROR,
                    u"数据 %s 标「已定位」却没写 ``anchor`` —— "
                    u"用例的结论要钉在具体那一行/那组维度上（如 dept_id=10 / status=A），"
                    u"否则读者不知道命中的那些行里验的是哪一条。" % data_id))
            continue

        if status == DATA_STATUS_READY:
            for field, hint in (("seed", "实际写入的 SQL / 造数接口"),
                                ("marker", "本轮数据的可识别标记"),
                                ("cleanup", "跑完怎么清")):
                if not _nonempty(record.get(field)):
                    problems.append(_problem(
                        ERROR,
                        u"数据 %s 标「已造」却没写 ``%s``（%s）—— "
                        u"造出来的数据得认得出是本轮的、也得收得掉："
                        u"少了它就是给别人留垃圾，下一轮也对不上账。"
                        % (data_id, field, hint)))
            continue

        if status in (DATA_STATUS_MISSING_WRITER, DATA_STATUS_MISSING_TEMPLATE):
            expected_ref = "code:missing-writer" if status == DATA_STATUS_MISSING_WRITER \
                else "code:missing-data-template"
            if _rows_of(record) != 0:
                problems.append(_problem(
                    ERROR,
                    u"数据 %s 标「%s」但查数 ``rows`` 不是 0 —— "
                    u"先确认确实没有可用数据，再判代码缺口。" % (data_id, status)))
            if not _tried_of(items_by_id.get(data_id) or {}, record):
                problems.append(_problem(
                    ERROR,
                    u"数据 %s 标「%s」却没写 ``tried`` —— "
                    u"要写清查过哪些现有写入先例、为什么缺入口或口径模板；"
                    u"Mapper 没有 insert 不等于表不可写。"
                    u"（写在 review/test-data.json 或 review/evidence/%s 任一处即可。）"
                    % (data_id, status, PROBE_FILE)))
            refs = record.get("blockedBy")
            refs = refs if isinstance(refs, list) else []
            if expected_ref not in [to_text(item).strip() for item in refs]:
                problems.append(_problem(
                    ERROR,
                    u"数据 %s 标「%s」必须在 data-probe.json 写 blockedBy=[%s]，"
                    u"这是代码缺口，不要伪装成 envResources。"
                    % (data_id, status, expected_ref)))
            for case in users[data_id]:
                case_reason = _reason_of_case(case, feature_dir)
                if not _case_unverified(case.get("status")) or not case_reason:
                    problems.append(_problem(
                        ERROR,
                        u"数据 %s 标「%s」，用例「%s」必须记「未执行 / 无法判定 + 原因」。"
                        % (data_id, status, _text_of(case.get("name")) or data_id)))
            continue

        # **环境无数据** —— 必须先排查写入口、权限与口径，不是 rows=0 的直达终态。
        if status == DATA_STATUS_ENV_MISSING:
            rows = _rows_of(record)
            if rows is None:
                problems.append(_problem(
                    ERROR,
                    u"数据 %s 标「环境无数据」却没写查数记录里的 ``rows`` —— "
                    u"「环境没有」也要有依据：写清查了哪张表、命中 0 行。"
                    % data_id))
            elif rows > 0:
                problems.append(_problem(
                    ERROR,
                    u"数据 %s 标「环境无数据」但查数命中了 %s 行 —— 有数据就不是"
                    u"「环境无数据」：要么按 ``how`` 造出来标「已造」，"
                    u"要么按真实情况改档。" % (data_id, rows)))
            if not _tried_of(items_by_id.get(data_id) or {}, record):
                problems.append(_problem(
                    ERROR,
                    u"数据 %s 标「环境无数据」却没写 ``tried`` —— "
                    u"查到 0 行后必须先尝试补写入口、抄同口径模板或直连写入；"
                    u"写清排查与尝试结果，不能把「查不到」直接当归档。"
                    u"（写在 review/test-data.json 或 review/evidence/%s 任一处即可。）"
                    % (data_id, PROBE_FILE)))
            # **「环境无数据」必须说清是哪个口径没命中** ——
            # 接口 200 + success=true 但列表为空时，最容易分不清
            # 「筛选口径不命中」与「表里确实没数据」。写清后端**实际下发**的
            # 过滤条件（快照日期 / 机构范围 / 统计口径），结论才可复核。
            if not _applied_filter_of(record):
                problems.append(_problem(
                    WARN,
                    u"数据 %s 标「环境无数据」但没写**实际下发的过滤口径** —— "
                    u"复核的人无法区分「快照日期/机构范围没命中」与「表里确实没数据」。"
                    u"在 review/evidence/%s 这条记录里补 ``appliedFilter``"
                    u"（写后端实际下发的条件，如 "
                    u"``dw_snsh_dt=2026-12-01, dw_stat_dt=2026-12-02, "
                    u"org_level=2``），或写进 ``query`` 文本里。"
                    % (data_id, PROBE_FILE)))
            for case in users[data_id]:
                case_status = to_text(case.get("status") or "").strip()
                case_reason = _reason_of_case(case, feature_dir)
                if not _case_unverified(case_status) or not case_reason:
                    problems.append(_problem(
                        ERROR,
                        u"数据 %s 标「环境无数据」，用例「%s」必须记"
                        u"「未执行 / 无法判定 + 原因」—— 别让读者以为验过了。"
                        % (data_id, _text_of(case.get("name")) or data_id)))
            continue

        # **不可造**
        if not _tried_of(items_by_id.get(data_id) or {}, record):
            problems.append(_problem(
                ERROR,
                u"数据 %s 标「不可造」却没写 ``tried`` —— "
                u"「仓库无造数接口」「本轮不写业务库」这类一句话结论不算试过："
                u"写清实际做过什么、报什么错（权限不足 / 无 DDL / 无接口），"
                u"否则这条数据按没走过流程处理。"
                u"（写在 review/test-data.json 或 review/evidence/%s 任一处即可。）"
                % (data_id, PROBE_FILE)))
        for case in users[data_id]:
            case_status = to_text(case.get("status") or "").strip()
            # **原因三处都算**（与报告口径一致）—— 写在清单、产物或
            # skipped-tests.json 里都算数，别因为位置不同就当没写。
            case_reason = _reason_of_case(case, feature_dir)
            if not _case_unverified(case_status) or not case_reason:
                problems.append(_problem(
                    ERROR,
                    u"数据 %s 标「不可造」，用例「%s」必须记"
                    u"「未执行 / 无法判定 + 原因」—— 数据没到位就别让读者以为验过了。"
                    % (data_id, _text_of(case.get("name")) or data_id)))
        continue
    return problems


def check_scenario_data_coverage(feature_dir):
    """**每个场景都要有自己的数据项和探测/造数记录** —— 不能一份数据包打天下。

    根因：数据阶段只探到/只造出一种场景的数据就收手，其他场景的用例
    要么共用同一个数据 id，要么根本没有数据项 / probe 记录；而旧门禁只看
    「已声明的数据项是否合格」，不会发现两个不同场景共用一份数据，
    也不会补齐漏掉的场景。结果端到端截图全是没有数据的空页面。

    判定（依赖数据的非独立用例）：

    - 每条用例必须有 ``data``（已有检查）；
    - 同一个 data id 不能被多条用例共享 —— 不同场景必须各自有一条数据项，
      并在 ``test-data.json`` 与 ``data-probe.json`` 里有独立的查数/造数记录；
    - 用例引用的 data id 必须在 ``test-data.json`` 有定义、在
      ``data-probe.json`` 有对应探测记录（具体状态证据由 ``check_test_data`` 复核）。
    """
    problems = []
    if not browser_enabled(feature_dir):
        return problems
    cases = _read_cases(feature_dir)
    if not cases:
        return problems

    usage = {}
    for index, case in enumerate(cases):
        if not isinstance(case, dict):
            continue
        if _truthy(case.get("dataIndependent")):
            continue
        name = to_text(case.get("name") or "").strip() or u"cases[%d]" % index
        data_id = to_text(case.get("data") or "").strip()
        if not data_id:
            continue  # check_browser_cases 已点名缺少 data
        usage.setdefault(data_id, []).append(name)

    payload = _read_json(_review_path(feature_dir, DATA_FILE))
    data_items = payload.get("data") if isinstance(payload, dict) else None
    items_by_id = {}
    if isinstance(data_items, list):
        for item in data_items:
            if isinstance(item, dict) and _nonempty(item.get("id")):
                items_by_id[to_text(item.get("id")).strip()] = item
    probe_payload = _read_json(_review_path(feature_dir, "evidence",
                                           "data-probe.json"))
    probe_by_id = {}
    raw_records = probe_payload.get("data") if isinstance(probe_payload, dict) else None
    if isinstance(raw_records, list):
        for record in raw_records:
            if isinstance(record, dict) and _nonempty(record.get("id")):
                probe_by_id[to_text(record.get("id")).strip()] = record

    for data_id in sorted(usage):
        names = usage[data_id]
        if len(names) > 1:
            problems.append(_problem(
                ERROR,
                u"数据 %s 被 %d 条用例共用（%s）—— 不同场景必须各自有独立的数据项 "
                u"与独立的探测/造数记录，不能探到一种场景就停；请拆成独立 data id "
                u"（如 D1/D2…），在 %s 与 review/evidence/data-probe.json 中分别 "
                u"写清查数/造数结果。" % (data_id, len(names), u"、".join(names),
                                     DATA_FILE),
                _fix_snippet(
                    "review/test-data.json",
                    {"data": [{"id": "%s-a" % data_id,
                               "name": u"%s 场景一数据" % names[0],
                               "how": u"先查后造", "status": u"已造"}]})))
        if isinstance(data_items, list):
            if data_id not in items_by_id:
                problems.append(_problem(
                    ERROR,
                    u"用例（%s）引用的数据 %s 不在 %s 里 —— 每个场景都要有独立数据项。"
                    % (u"、".join(names), data_id, DATA_FILE)))
            elif data_id not in probe_by_id:
                problems.append(_problem(
                    ERROR,
                    u"数据 %s（用例：%s）没有独立的探测/造数记录 —— "
                    u"在 review/evidence/data-probe.json 里单独记一条 query/rows 与 "
                    u"造数或定位证据，不能只探测一种场景。" % (data_id, u"、".join(names))))
    return problems


def check_e2e_artifact_presence(feature_dir):
    """**端到端产物的齐套性 —— 一次性列出所有缺的东西。**

    ## 为什么要有这一条

    **上一轮的收工门禁跑了 6 轮**（58 → 48 → 35 → 21 → 5 → 2 处），
    每一轮只暴露一层问题，补完这层才露出下一层 —— 40 分钟花在产物收口上。

    **根因不是规则太多，是各条规则各自 early-return**：
    清单缺失 → 后面几类检查直接 return；数据清单缺失 → 数据类检查直接 return。
    于是「同时缺 5 样东西」被拆成 5 轮。

    这一条**不 early-return**：把所有该在的东西一次查完、一次报全，
    agent 一轮补齐。

    ## 查什么

    - **产物文件在不在** —— 清单 / 数据清单 / 探测记录 / 模式记录 / 执行结果 /
      脚本权威副本 / 脚本注册记录；
    - **每个数据项都有独立探测记录** —— 不管它被没被用例引用
      （现状只查被引用的，声明了却没查的数据项会漏掉）；
    - **分册清单（B 批）也在这份口径里** —— 分批回放时 B 批的数据项
      同样要有独立探测记录；
    - **截图引用闭合** —— 结果里引用的截图文件在不在。

    **只报事实，不改产物**（沿用本模块的既有约定）。
    """
    problems = []
    if not browser_enabled(feature_dir):
        return problems
    cases = _read_cases(feature_dir)
    batch_cases = _read_batch_cases(feature_dir)

    # ── ① 产物文件齐套性 ──────────────────────────────────────────
    #
    # **这一段不依赖用例清单** —— 早退就又变成「修完这层才露下一层」：
    # 清单缺失时只报「缺清单」，补完清单才报「缺数据清单 / 缺探测记录」，
    # 还是好几轮。**缺哪几份文件一次列全**，agent 一轮补齐。
    #
    # **只查「本该存在」的** —— 逐步模式不要求脚本产物，
    # 没跑端到端（全部未执行）也不要求执行结果。
    ran_any = not cases or any(
        not _case_not_executed(case) for case in cases if isinstance(case, dict))
    mode_payload = _read_json(_review_path(feature_dir, "evidence", MODE_FILE))
    mode = to_text((mode_payload or {}).get("mode") or "").strip()
    script_mode = mode == MODE_SCRIPT

    expected = []
    if not os.path.isfile(_review_path(feature_dir, DATA_FILE)):
        expected.append(u"review/%s（数据前提清单）" % DATA_FILE)
    if not os.path.isfile(_review_path(feature_dir, "evidence", PROBE_FILE)):
        expected.append(u"review/evidence/%s（查数/造数记录）" % PROBE_FILE)
    if ran_any and not os.path.isfile(_review_path(feature_dir, "evidence",
                                                    "browser-test.json")):
        expected.append(u"review/evidence/browser-test.json（执行结果）")
    if script_mode:
        if not os.path.isfile(_review_path(feature_dir, SPEC_FILE)):
            expected.append(u"review/%s（脚本权威副本）" % SPEC_FILE)
        if not os.path.isfile(_review_path(feature_dir, SCRIPT_FILE)):
            expected.append(u"review/%s（脚本注册记录）" % SCRIPT_FILE)
    if expected:
        problems.append(_problem(
            ERROR,
            u"端到端产物不齐 —— 缺 %d 份：%s。"
            u"**一次补齐再重跑收工检查**：各条检查各自 early-return，"
            u"少一样就只露一层问题，逐层补要好几轮。"
            % (len(expected), u"、".join(expected))))

    # ── ②③④ 需要清单 / 数据清单才能查 ───────────────────────────
    #
    # **缺清单另有检查点名** —— 这里不重复报，但 ① 已经把缺的文件一次列全了。
    if cases is None:
        return problems

    # ── ② 每个数据项都要有独立探测记录 ────────────────────────────
    # **不管它被没被用例引用** —— 声明了却没查的数据项，
    # 说明这个场景压根没走过先查后造。
    data_payload = _read_json(_review_path(feature_dir, DATA_FILE))
    data_items = data_payload.get("data") if isinstance(data_payload, dict) else None
    data_items = data_items if isinstance(data_items, list) else []
    probe_records = _read_probe_records(feature_dir)
    declared_without_probe = []
    for item in data_items:
        if not isinstance(item, dict):
            continue
        data_id = _text_of(item.get("id") or "").strip()
        if not data_id:
            continue
        if data_id not in probe_records:
            declared_without_probe.append(data_id)
    if declared_without_probe:
        problems.append(_problem(
            ERROR,
            u"声明了 %d 个数据项，却没有在 review/evidence/%s 里留下对应的探测/造数记录：%s —— "
            u"声明了就是「这个场景要去查（或要造）」，没记录说明压根没走过先查后造。"
            % (len(declared_without_probe), PROBE_FILE,
               u"、".join(declared_without_probe[:12])),
            _fix_snippet(
                "review/evidence/" + PROBE_FILE,
                {"data": [{"id": "D1", "query": "select ... where ...", "rows": 0,
                           "tried": "查了哪些口径、为什么没命中"}]})))

    # ── ③ 分册清单（B 批）的数据项也要有独立探测记录 ────────────────
    # **分批回放时 B 批是独立跑的** —— 它的数据项同样得先查后造。
    if batch_cases:
        batch_data_ids = []
        for case in batch_cases:
            if not isinstance(case, dict):
                continue
            data_id = _text_of(case.get("data") or "").strip()
            if data_id and not _truthy(case.get("dataIndependent")):
                batch_data_ids.append(data_id)
        missing_batch = []
        for data_id in sorted(set(batch_data_ids)):
            if data_id in probe_records:
                continue
            if data_id not in declared_without_probe:
                missing_batch.append(data_id)
        if missing_batch:
            problems.append(_problem(
                ERROR,
                u"分册清单（review/%s）里的用例引用了 %d 个没有探测记录的数据项：%s —— "
                u"B 批也是独立回放的一批，数据项同样要走先查后造。"
                % (BATCH_CASES_FILE, len(missing_batch), u"、".join(missing_batch[:12])),
                _fix_snippet(
                    "review/evidence/" + PROBE_FILE,
                    {"data": [{"id": "D2", "query": "select ... where ...", "rows": 0,
                               "tried": "查了哪些口径、为什么没命中"}]})))

    # ── ④ 截图引用闭合 ──────────────────────────────────────────────
    evidence = _read_json(_review_path(feature_dir, "evidence", "browser-test.json"))
    ran = evidence.get("cases") if isinstance(evidence, dict) else None
    if isinstance(ran, list):
        missing_shots = []
        for item in ran:
            if not isinstance(item, dict):
                continue
            shot = _text_of(item.get("shot") or item.get("evidence") or "").strip()
            if not shot:
                continue
            if not _shot_file(feature_dir, shot):
                name = _text_of(item.get("name") or item.get("title") or "").strip()
                missing_shots.append(u"%s→%s" % (name or u"（未命名）", shot))
        if missing_shots:
            problems.append(_problem(
                ERROR,
                u"执行结果里有 %d 条引用的截图在磁盘上找不到：%s —— "
                u"报告里会显示成一行文字，读者看不到图。"
                % (len(missing_shots), u"、".join(missing_shots[:10]))))
    return problems


def check_engine_data(feature_dir, finishing=False):
    """引擎造数项必须有真实执行/核验证据；手工数据项不受影响。

    **「造数流程未真正执行」要单独点名** —— 上一轮的真实根因：
    ``plan`` 生成了，agent 把 approve/run 命令交给用户在终端跑，
    用户回了句「已批准并执行」，但 ``status`` 里 ``approvals`` / ``runs`` 都是空。
    agent 没复核就把结论写成「环境无数据」，于是**全轮 0 造数**，
    还分不清「口径不命中」与「环境确实没数据」。

    所以这里加一条硬判定：**引擎有 plan、却没有任何 approval / run 证据时，
    不许把数据项结成「环境无数据 / 不可造 / 缺写入口 / 缺口径模板」**——
    那些结论的前提是「造数通道已经走过一遍」，而这里根本没走过。
    """
    problems = []
    payload = _read_json(_review_path(feature_dir, DATA_FILE))
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        return problems
    engine_items = [item for item in payload["data"]
                    if isinstance(item, dict) and item.get("execution")]
    if not engine_items:
        return problems
    from . import dataexec
    try:
        paths = dataexec._paths(feature_dir)
        # **先看计划文件在不在** —— ``load_plan`` 在没有计划时会直接抛错，
        # 那就分不出「压根没生成计划」与「计划坏了」，而这两种都要点名，
        # 只是话术不同。
        raw_plan = dataexec._read(paths["plan"])
        plan = None
        if isinstance(raw_plan, dict):
            # **计划在** —— 校验哈希（被改过就当证据不可用）。
            plan = dataexec.load_plan(feature_dir)
        execution = dataexec._read(paths["execution"]) or {}
        run_id = execution.get("runId") or ""
        run = dataexec._load_run(feature_dir, run_id) if run_id else None
        approvals = dataexec._approval_payload(feature_dir).get("approvals") or []
    except Exception as error:
        return [_problem(ERROR, u"造数引擎证据不可用：%s" % error,
                         u"先运行 hooks/test_data.py plan，并按技能流程批准和执行。")]
    # ── 造数流程压根没执行过（plan 有、approvals/runs 空） ──────────────
    #
    # **只有「声明了引擎造数」的数据项才受这条约束** —— 手工数据项
    # 没有 engine 产物，不该被这条点名。
    #
    # **「连计划都没生成」也是同一类问题** —— 那就更加不能把「没造」
    # 说成「造不出来」。所以这里覆盖两档：没计划、只有计划没跑。
    never_run = []
    for item in engine_items:
        data_id = _text_of(item.get("id"))
        status = _text_of(item.get("status")).strip()
        if status in (DATA_STATUS_READY, DATA_STATUS_LOCATED):
            continue  # 这两个状态另有「缺执行记录」的判定
        if status in (DATA_STATUS_ENV_MISSING, DATA_STATUS_UNAVAILABLE,
                      DATA_STATUS_MISSING_WRITER, DATA_STATUS_MISSING_TEMPLATE):
            never_run.append(u"%s（%s）" % (data_id or u"（未命名）", status))
    if never_run and not plan and not run and not approvals:
        # ── 连 plan 都没有 ──────────────────────────────────────────
        problems.append(_problem(
            ERROR,
            u"造数流程**压根没开始** —— 数据 %s 写的是「环境无数据 / 不可造 / "
            u"缺写入口 / 缺口径模板」，但造数引擎**连计划都没生成**"
            u"（没有 review/evidence/data-plan.json），更没有批准与执行记录。"
            u"这些结论的前提是「造数通道已经走过一遍」，现在连计划都没出 —— "
            u"不能把「没造」说成「造不出来」。"
            % u"、".join(never_run),
            u"先运行 `python \"<插件根目录>/hooks/test_data.py\" --feature "
            u"\"<特性名>\" --project-dir \"<项目绝对路径>\" plan` 生成计划，"
            u"再请用户在终端 TTY 执行 approve（输入 APPROVE <planHash 前 12 位>）"
            u"与 run，然后用同一命令的 status 复核 approvals/runs 非空；"
            u"确实执行不了就把状态改成如实反映「未执行」。"))
    elif never_run and plan and not run and not approvals:
        problems.append(_problem(
            ERROR,
            u"造数流程**未真正执行** —— 数据 %s 写的是「环境无数据 / 不可造 / "
            u"缺写入口 / 缺口径模板」，但造数引擎只有计划（planHash=%s），"
            u"**没有任何批准记录、也没有任何执行记录**。"
            u"这些结论的前提是「造数通道已经走过一遍」，现在压根没走过 —— "
            u"不能把「没造」说成「造不出来」。"
            % (u"、".join(never_run), to_text(plan.get("planHash"))[:12]),
            u"请用户在终端 TTY 执行 approve（输入 APPROVE %s）后再执行 run，"
            u"然后用 `python \"<插件根目录>/hooks/test_data.py\" --feature "
            u"\"<特性名>\" --project-dir \"<项目绝对路径>\" status` 复核 "
            u"approvals/runs 非空；确实执行不了就把状态改成如实反映「未执行」。"
            % to_text(plan.get("planHash"))[:12]))
    for item in engine_items:
        data_id = _text_of(item.get("id"))
        status = _text_of(item.get("status")).strip()
        if status not in (DATA_STATUS_READY, DATA_STATUS_LOCATED):
            continue
        if not isinstance(run, dict) or not isinstance(plan, dict) \
                or run.get("planHash") != plan.get("planHash"):
            problems.append(_problem(
                ERROR, u"引擎数据 %s 没有与当前计划匹配的执行记录。" % data_id,
                u"运行 hooks/test_data.py run；未知结果先用 verify 核验，不得直接重写。"))
            continue
        run_item = (run.get("items") or {}).get(data_id)
        if not isinstance(run_item, dict):
            problems.append(_problem(ERROR, u"引擎数据 %s 缺少逐项执行证据。" % data_id))
            continue
        state = run_item.get("state")
        if finishing:
            if state == "located" and run_item.get("cleanupState") == "not-needed":
                continue
            cleanup = run_item.get("cleanup") if isinstance(run_item.get("cleanup"), dict) else {}
            if state != "cleaned" or cleanup.get("remainingRows") != 0:
                problems.append(_problem(
                    ERROR, u"引擎数据 %s 收工时尚未完成精确清理。" % data_id,
                    u"用户单独批准 cleanup 后运行 hooks/test_data.py cleanup，剩余必须为 0。"))
        else:
            if run.get("status") != "succeeded" or state not in ("verified", "located"):
                problems.append(_problem(
                    ERROR, u"引擎数据 %s 当前不可用（run=%s，item=%s）。" % (
                        data_id, run.get("status") or "missing", state or "missing"),
                    u"运行 hooks/test_data.py status / verify；未核验通过不得开跑。"))
            elif state == "cleaned" or run_item.get("cleanupState") == "cleaned":
                problems.append(_problem(ERROR, u"引擎数据 %s 已清理，不能用于本轮开跑。" % data_id))
    return problems


def _reason_of_case(case, feature_dir):
    """一条用例的「未执行原因」—— **三处来源合并**（与报告口径一致）。

    1. 用例清单里的 ``reason``；
    2. 端到端产物里同名用例的 ``reason``；
    3. ``skipped-tests.json`` 里同名用例的 ``reason``。
    """
    reason = to_text((case or {}).get("reason") or "").strip()
    if reason:
        return reason
    name = to_text((case or {}).get("name") or "").strip()
    if not name:
        return ""
    payload = _read_json(_review_path(feature_dir, "evidence",
                                      "browser-test.json"))
    raw_cases = payload.get("cases") if isinstance(payload, dict) else None
    for item in raw_cases or []:
        if not isinstance(item, dict):
            continue
        if to_text(item.get("name") or item.get("title") or "").strip() != name:
            continue
        reason = to_text(item.get("reason") or "").strip()
        if reason:
            return reason
    return _skipped_reasons(feature_dir).get(name, "")


# ── ⑧ 未执行的用例必须写原因 ────────────────────────────────────────────
#
# **状态词不是原因** —— 报告 3.5「未做场景与原因」这一节存在的意义就是
# 告诉读者边界在哪；只写「未执行」等于没写。


def check_unrun_reasons(feature_dir):
    """记了「未执行」却没写原因 —— 3.5 那一节就没内容可写。

    **清单与产物两边都查** —— 用例可能只出现在其中一份里；
    同一个用例只点一次。

    **原因三处都算**（与报告口径一致）：用例清单的 ``reason``、
    端到端产物里的 ``reason``、``skipped-tests.json`` 里按用例名匹配的那条。
    """
    problems = []
    if not browser_enabled(feature_dir):
        return problems
    skipped_reasons = _skipped_reasons(feature_dir)
    cases = _read_cases(feature_dir) or []
    plan_reasons = {}
    for case in cases:
        if not isinstance(case, dict):
            continue
        name = to_text(case.get("name") or "").strip()
        status = to_text(case.get("status") or "").strip()
        reason = to_text(case.get("reason") or "").strip()
        if name:
            plan_reasons[name] = reason
        if not _case_unverified(status):
            continue
        if reason or skipped_reasons.get(name):
            continue
        problems.append(_problem(
            ERROR,
            u"%s 的用例「%s」记了「未执行 / 无法判定」却没写原因 —— "
            u"报告 3.5「未做场景与原因」靠这条原因，"
            u"只留一个状态词，读者等于什么都没读到。"
            u"把原因写进这条用例的 ``reason``，或写进 "
            u"``review/evidence/skipped-tests.json``。"
            % (CASES_FILE, name or u"（未命名）")))

    payload = _read_json(_review_path(feature_dir, "evidence",
                                      "browser-test.json"))
    raw_cases = payload.get("cases") if isinstance(payload, dict) else None
    for item in raw_cases or []:
        if not isinstance(item, dict):
            continue
        status = to_text(item.get("status") or "").strip()
        if not _case_unverified(status):
            continue
        name = to_text(item.get("name") or item.get("title") or "").strip()
        reason = to_text(item.get("reason") or "").strip()
        if reason or plan_reasons.get(name) or skipped_reasons.get(name):
            continue
        problems.append(_problem(
            ERROR,
            u"端到端产物里的用例「%s」记了「未执行 / 无法判定」却没写原因 —— "
            u"要么在产物里补 ``reason``，要么在 %s 里写明为什么没跑成。"
            % (name or u"（未命名）", CASES_FILE)))
    return problems


def _skipped_reasons(feature_dir):
    """``review/evidence/skipped-tests.json`` → ``{用例名: 未执行原因}``。"""
    payload = _read_json(_review_path(feature_dir, "evidence",
                                      "skipped-tests.json"))
    cases = payload.get("cases") if isinstance(payload, dict) else []
    reasons = {}
    for item in cases or []:
        if not isinstance(item, dict):
            continue
        name = to_text(item.get("name") or "").strip()
        reason = to_text(item.get("reason") or "").strip()
        if name and reason and name not in reasons:
            reasons[name] = reason
    return reasons


# ── ⑨ 端到端模式：探测过没有 ────────────────────────────────────────────
#
# **脚本模式是默认路径** —— 宿主有没有回放工具要先探测，
# 没探测就选逐步模式，等于把优先路径跳过了。
#
# **插件查不到宿主的工具列表** —— 所以这份记录是 agent 写的；
# 插件能核实的只有「有没有探测记录」与「结论自不自洽」。


def check_browser_mode(feature_dir):
    """端到端选了哪种模式、宿主回放能力探测过没有、**说的模式有没有真走**。

    要核四件事：

    1. **探测记录在不在** —— 逐步模式必须有（插件查不到宿主工具列表，
       这份记录是 agent 写的）；
    2. **探测结论自不自洽** —— ``recordingTools`` 必须是 true / false；
       「记录说没有回放工具却走脚本模式」= 自相矛盾；
    3. **说了脚本模式，脚本产物在不在**（R1）—— 记录写「脚本模式」，
       却一份脚本都没有，等于**没走脚本模式**（实际是逐步硬跑）；
    4. **有回放工具却走逐步模式，脚本痕迹在不在**（R2）—— 合法回退
       （脚本修 1 次重跑 1 次仍失败 / save hook 报「索引损坏 / 脚本库已满」）
       **都以生成过脚本为前提**，连脚本都没生成，说明压根没往脚本模式走。
       （``replay-context-no-login`` 是环境事实，不要求脚本痕迹。）

    **只按产物存在性判定** —— 二值事实，不靠模型自觉。
    """
    problems = []
    if not browser_enabled(feature_dir):
        return problems
    # **本轮没跑端到端** → 没有模式可选，不用查。
    has_plan = _read_cases(feature_dir) is not None
    has_product = _read_json(_review_path(feature_dir, "evidence",
                                           "browser-test.json")) is not None
    if not has_plan and not has_product:
        return problems

    # **脚本痕迹** —— 权威副本（留档）或注册记录，任有其一都算「往脚本模式走过」。
    has_spec = os.path.isfile(_review_path(feature_dir, SPEC_FILE))
    register_payload = _read_json(_review_path(feature_dir, SCRIPT_FILE))
    has_register = register_payload is not None
    has_trace = has_spec or has_register

    # 新注册记录带 hash/libraryDir，必须按实际索引与执行文件核验 effective。
    # 旧的最小元数据仍只按“脚本痕迹”处理，避免误伤历史逐步回退产物。
    if isinstance(register_payload, dict) and any(
            key in register_payload for key in ("contentHash", "libraryDir", "effective")):
        problems.extend(check_browser_script_registration(feature_dir))

    # ── R3：注册过、但权威副本不在 → 留档不完整（提醒级） ────────────
    if has_register and not has_spec:
        problems.append(_problem(
            WARN,
            u"``review/%s`` 有注册记录，但 ``review/%s``（脚本权威副本）不在 —— "
            u"留档不完整：脚本没随 feature 留下，下次没法照着它复跑。"
            % (SCRIPT_FILE, SPEC_FILE)))

    payload = _read_json(_review_path(feature_dir, "evidence", MODE_FILE))
    if not isinstance(payload, dict):
        problems.append(_problem(
            ERROR,
            u"没有可解析的宿主回放能力探测记录 —— 脚本模式是默认路径：先调一次 "
            u"``inAppBrowser_list_recordings``，把结论写进 ``review/evidence/%s``"
            u"（``mode`` / ``recordingTools`` / ``probe`` / ``probeResult``）。"
            u"注册记录不能替代探测记录。" % MODE_FILE))
        return problems

    mode = to_text(payload.get("mode") or "").strip()
    tools = payload.get("recordingTools")
    fallback = to_text(payload.get("fallbackReason") or "").strip()

    if mode not in BROWSER_MODES:
        problems.append(_problem(
            ERROR,
            u"``%s`` 的 ``mode`` 写的是「%s」—— 只能是 ``%s`` 或 ``%s``。"
            % (MODE_FILE, mode or u"没填", MODE_SCRIPT, MODE_STEPWISE)))
        return problems
    if not isinstance(tools, bool):
        problems.append(_problem(
            ERROR,
            u"``%s`` 的 ``recordingTools`` 不是 true / false —— "
            u"探测结论不许猜：调一次 ``inAppBrowser_list_recordings``，"
            u"能返回就是 true，报「没有这个工具」就是 false。" % MODE_FILE))
        return problems
    if not to_text(payload.get("probe") or "").strip() \
            or not to_text(payload.get("probeResult") or "").strip():
        problems.append(_problem(
            ERROR,
            u"``%s`` 缺少 probe / probeResult —— 必须记录实际调用与返回，"
            u"不能只写一个 mode 结论。" % MODE_FILE))
        return problems

    if mode == MODE_SCRIPT and not tools:
        problems.append(_problem(
            ERROR,
            u"``%s`` 说宿主没有回放工具，却走的是脚本模式 —— "
            u"结论自相矛盾，重新探测一次再改。"
            % MODE_FILE))
        return problems

    # ── R1：说了脚本模式，却一份脚本产物都没有 ───────────────────────
    if (mode == MODE_SCRIPT and tools and has_product and (not has_spec or not has_register)):
        problems.append(_problem(
            ERROR,
            u"``%s`` 写的是脚本模式（探测到宿主有回放工具），但脚本模式必须同时有 "
            u"``review/%s``（权威副本）和 ``review/%s``（有效注册记录）—— "
            u"只有其中一份不能证明回放链路成立。标准链路：生成 → "
            u"``hooks/save_browser_script.py`` 注册 → execute → finalize。"
            % (MODE_FILE, SPEC_FILE, SCRIPT_FILE)))
    if mode == MODE_SCRIPT and tools and has_product and has_register:
        problems.extend(check_browser_script_registration(feature_dir))

    if mode == MODE_STEPWISE and tools:
        fallback_type = to_text(payload.get("fallbackType") or "").strip()
        if fallback_type not in BROWSER_FALLBACK_TYPES:
            problems.append(_problem(
                ERROR,
                u"``%s`` 的 fallbackType 不合法 —— 只允许 %s；"
                u"控件难操作、数据缺失、脚本校验失败都不是合法回退。"
                % (MODE_FILE, u" / ".join(BROWSER_FALLBACK_TYPES))))
        if not fallback:
            problems.append(_problem(
                ERROR,
                u"探测到宿主**有**回放工具，却走了逐步模式 —— "
                u"要么改走脚本模式（默认路径），要么写清回退理由："
                u"脚本修 1 次重跑 1 次仍失败，或 save hook 报「索引损坏 / 脚本库已满」，"
                u"或回放上下文没有登录态（页面被重定向到无权限页）。"
                u"回退理由写进 ``%s`` 的 ``fallbackReason``。"
                % MODE_FILE))
        # ── R2：回退理由非空还不够 —— 还得有「脚本痕迹」 ────────────
        #
        # **「回放上下文没有登录态」不要求脚本痕迹** —— 那是**环境事实**
        # （宿主新建的回放上下文与交互面板不是同一份会话），不是脚本没写好。
        # 脚本可能压根没生成（探索阶段就发现回放上下文拿不到登录态）。
        if not has_trace and fallback_type != "replay-context-no-login":
            problems.append(_problem(
                ERROR,
                u"探测到宿主**有**回放工具，却走了逐步模式，而且 ``review/%s`` "
                u"与 ``review/%s`` 都不在 —— 说明脚本**根本没生成过**，"
                u"回退理由不成立。需要脚本痕迹的合法回退只有两条：脚本修 1 次重跑 1 次仍失败，"
                u"或 save hook 报「索引损坏 / 脚本库已满」；这两条**都以生成过脚本为前提**。"
                u"（「回放上下文没有登录态」不需要脚本痕迹 —— 那是环境事实。）"
                u"「脚本跑通也验不出数据」**不是**理由 —— 脚本模式本来就能逐用例记"
                u"「未通过 / 未执行 + 原因」并各拍一张图，数据缺失在脚本模式下照样如实记。"
                % (SPEC_FILE, SCRIPT_FILE)))
        return problems

    # 探测确认没有回放工具 → 逐步模式是合法回退，不需要回退理由。
    return problems


# ── ⑥ 清单 ↔ 实际证据 ──────────────────────────────────────────────────


def check_browser_evidence_alignment(feature_dir):
    """实际跑的用例 ↔ 清单，两边都要对上。"""
    problems = []
    cases = _read_cases(feature_dir)
    evidence = _read_json(_review_path(feature_dir, "evidence", "browser-test.json"))
    if not isinstance(evidence, dict):
        return problems
    ran = evidence.get("cases")
    if not isinstance(ran, list):
        return problems
    if cases is None:
        problems.append(_problem(
            ERROR,
            u"有浏览器端到端产物（evidence/browser-test.json）却没有用例清单 %s —— "
            u"没有清单就没法对账，读者不知道这几条用例在验什么。" % CASES_FILE))
        return problems

    planned = {}
    for case in cases:
        if not isinstance(case, dict):
            continue
        name = to_text(case.get("name") or "").strip()
        if name:
            planned[name] = case

    for item in ran:
        if not isinstance(item, dict):
            continue
        name = to_text(item.get("name") or item.get("title") or "").strip()
        if not name:
            continue
        if name not in planned:
            problems.append(_problem(
                ERROR,
                u"实际跑过的用例「%s」不在 %s 里 —— 端到端要么按清单跑，"
                u"要么把新加的用例补进清单。" % (name, CASES_FILE)))
    # **「清单里有、产物里没有」归 ``check_e2e_scope_alignment`` 管** ——
    # 那边一并查截图与范围对齐，理由更全；这边不重复报同一件事。
    return problems


# ── ⑥ 端到端范围与截图 ───────────────────────────────────────────────────


def _shot_file(feature_dir, shot):
    """截图路径 → 真实文件（找不到返回空串）。

    **路径口径与页面渲染一致** —— 截图相对 ``review/evidence/``，
    但历史产物里也有相对 feature 目录的写法，两边都试。
    """
    if not shot:
        return ""
    name = to_text(shot).strip().replace("\\", "/")
    if not name or name.startswith("/") or ":" in name.split("/")[0]:
        return ""
    if ".." in name.split("/"):
        return ""
    parts = name.split("/")
    candidates = [
        os.path.join(feature_dir, "review", "evidence", *parts),
        os.path.join(feature_dir, *parts),
        os.path.join(feature_dir, "review", "evidence", "screenshots", *parts),
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    return ""


def _norm_shot_ref(value):
    return to_text(value or "").strip().replace("\\", "/").lstrip("./")


def _shot_fit_problems(feature_dir, name, case, actual, shot):
    """**截图必须对得上这条用例的场景** —— 不是随手截一张页面图就算证据。

    输入是产物里 agent 看完截图后写的 ``shotReview``；插件不做图像识别，
    但以确定性门禁强制核对「这张图属于哪条用例/哪个页面/实际看到了什么」，
    并拦截 ``matchesScenario=false`` 的不符截图。

    必填：``case``（用例名或 id）、``shot``（与结果里 shot 指向同一文件）、
    ``scenario``（验证的场景）、``observed``（截图里实际看到的业务数据/字段）、
    ``matchesScenario``（布尔值，必须为 true 才能保留）。
    """
    problems = []
    shot_ref = _norm_shot_ref(shot)
    if shot_ref.startswith("explore/") or "/evidence/explore/" in shot_ref \
            or shot_ref.startswith("evidence/explore/"):
        problems.append(_problem(
            ERROR,
            u"用例「%s」的截图「%s」在 explore/ 下 —— 探索截图不是证据，"
            u"不能当场景验证截图；改存 review/evidence/screenshots/ 并写 shotReview。"
            % (name, shot)))
    case_page = _norm_page(case.get("page"))
    actual_page = _norm_page(actual.get("page"))
    if not actual_page:
        problems.append(_problem(
            ERROR,
            u"用例「%s」的浏览器结果没写 page —— 无法核对截图属于哪个页面。" % name))
    elif case_page and actual_page != case_page:
        problems.append(_problem(
            ERROR,
            u"用例「%s」的浏览器结果 page=%s 与用例清单 page=%s 不一致 —— "
            u"截图可能拍的是另一个页面。" % (name, actual.get("page"),
                                              case.get("page"))))
    case_focus = _text_of(case.get("focus")).strip()
    actual_focus = _text_of(actual.get("focus")).strip()
    if case_focus and actual_focus and case_focus != actual_focus:
        problems.append(_problem(
            ERROR,
            u"用例「%s」的浏览器结果 focus=「%s」与用例清单 focus=「%s」不一致 —— "
            u"截图没有停在要验证的改动点。" % (name, actual_focus, case_focus)))

    review = actual.get("shotReview")
    if not isinstance(review, dict) or not review:
        problems.append(_problem(
            ERROR,
            u"用例「%s」的截图「%s」没有 shotReview —— 截完图必须核对它是否真是"
            u"本场景要验证的内容（case/shot/scenario/observed/matchesScenario），"
            u"不符合要求的截图不要保留。" % (name, shot),
            _fix_snippet(
                "review/evidence/browser-test.json",
                {"cases": [{"name": name, "shot": shot,
                            "shotReview": {
                                "case": name, "shot": shot,
                                "page": case.get("page") or "",
                                "scenario": case.get("expected") or u"验证场景",
                                "observed": u"截图里实际看到的真实数据/字段",
                                "matchesScenario": True}}]})))
        return problems

    if review.get("matchesScenario") is False:
        problems.append(_problem(
            ERROR,
            u"用例「%s」的截图「%s」经核对与场景不符（shotReview.matchesScenario=false）—— "
            u"不符合要求的截图不得保留：用 `python \"<插件根目录>/hooks/prune_shots.py\" "
            u"--feature \"<特性名>\"` 清理并重拍，或记未执行 + 原因。" % (name, shot)))
    elif review.get("matchesScenario") is not True:
        problems.append(_problem(
            ERROR,
            u"用例「%s」的 shotReview.matchesScenario 必须是布尔 true/false。" % name))

    for field, hint in (
            ("case", u"这条核对对应的用例名或 id"),
            ("shot", u"被核对的截图路径"),
            ("scenario", u"这张图要验证的场景"),
            ("observed", u"截图里实际看到的业务数据/文本/字段")):
        if not _nonempty(review.get(field)):
            problems.append(_problem(
                ERROR,
                u"用例「%s」的 shotReview 缺 %s（%s）—— 截图核对记录不完整。"
                % (name, field, hint)))
    review_case = _text_of(review.get("case")).strip()
    case_id = _text_of(case.get("id")).strip()
    if review_case and review_case not in (name, case_id):
        problems.append(_problem(
            ERROR,
            u"用例「%s」的 shotReview.case=「%s」与本用例对不上 —— "
            u"不能拿别的场景的核对记录充数。" % (name, review_case)))
    review_shot = _text_of(review.get("shot")).strip()
    if review_shot:
        actual_file = _shot_file(feature_dir, shot)
        review_file = _shot_file(feature_dir, review_shot)
        same = False
        if actual_file and review_file:
            same = os.path.normcase(os.path.realpath(actual_file)) == \
                os.path.normcase(os.path.realpath(review_file))
        if not same and _norm_shot_ref(review_shot) != shot_ref:
            problems.append(_problem(
                ERROR,
                u"用例「%s」的 shotReview.shot=「%s」与结果截图「%s」不是同一张图 —— "
                u"核对记录必须指向被验证的那张截图。" % (name, review_shot, shot)))
    review_page = _norm_page(review.get("page"))
    if review_page:
        expected_page = case_page or actual_page
        if expected_page and review_page != expected_page:
            problems.append(_problem(
                ERROR,
                u"用例「%s」的 shotReview.page=%s 与用例页面 %s 不一致 —— "
                u"截图不是这个页面的内容。" % (name, review.get("page"),
                                          case.get("page") or actual.get("page"))))
    return problems


def _shared_shot_reason(*sources):
    """**明说「这条的画面确实和另一条一样」** —— 声明式豁免，原因必填。

    **为什么必须有这条出口** —— 两条规则叠在一起会**无解**：

    - 「同一个路径被两条用例引用」被**路径规则**拦；
    - 「不同路径但文件内容相同」被**内容哈希规则**拦。

    而**数据缺失时，多条用例渲染出的空列表本来就是同一张图** ——
    复制文件绕不过内容规则，共用路径绕不过路径规则，这一轮根本收不了口。

    所以给一条**明写理由**的出口：``sharedShotReason``（非空字符串）。
    **只写 true / 空字符串不算豁免** —— 那就还是「拿同一张图充数」。

    写在用例（``review/browser-cases.json``）或执行结果
    （``review/evidence/browser-test.json``）里都认。
    """
    for source in sources:
        if not isinstance(source, dict):
            continue
        reason = _text_of(source.get("sharedShotReason") or "").strip()
        if reason:
            return reason
    return ""


def _shared_shot_waived(case, actual=None):
    """这条用例能不能用「画面确实一样」豁免一图多用的判定。

    **只有没验成的用例能豁免** —— 「无法判定 / 未通过 / 未执行」的用例，
    画面天然可能一样（页面都空着、数据都查不到）；
    **「通过」的用例不许豁免** —— 验成了还跟另一条长得一模一样，
    那就是在拿同一张图充数，正是要挡的行为。
    """
    status = to_text((actual or {}).get("status")
                     or (case or {}).get("status") or "").strip()
    if status in CASE_PASSED_STATUSES:
        return ""
    return _shared_shot_reason(case, actual)


def _file_sha256(path):
    """文件内容 sha256 —— 算不出来返回空串。"""
    import hashlib
    try:
        digest = hashlib.sha256()
        with io.open(path, "rb") as handle:
            while True:
                chunk = handle.read(65536)
                if not chunk:
                    break
                digest.update(chunk)
        return digest.hexdigest()
    except Exception:
        return ""


def _shot_content_duplicate_problems(feature_dir, cases, evidence):
    """**同一张图复制成多份** —— 内容相同但文件名不同，路径去重看不出来。

    **为什么按路径去重不够** —— 现有检查只比对 realpath，
    「一张图复制成 c1-group.png … c20-group.png」每个路径都不同，
    「一图多用」检查完全绕过去。上一轮就是这么干的：按页面拍了 4 张，
    再复制成 20 份，每条用例各引一份 —— 机械校验过了，
    实质是 20 条用例共用 4 张图。

    **按文件内容哈希判定** —— 内容一样就是同一张图，不管叫什么名字。
    """
    problems = []
    if not isinstance(cases, list) or not isinstance(evidence, dict):
        return problems
    ran = evidence.get("cases")
    if not isinstance(ran, list):
        return problems
    planned = {}
    for case in cases:
        if isinstance(case, dict):
            name = _text_of(case.get("name") or "").strip()
            if name:
                planned[name] = case
    # 内容哈希 → 首个引用它的用例名
    by_digest = {}
    for item in ran:
        if not isinstance(item, dict):
            continue
        shot = _text_of(item.get("shot") or item.get("evidence") or "").strip()
        if not shot:
            continue
        path = _shot_file(feature_dir, shot)
        if not path:
            continue
        digest = _file_sha256(path)
        if not digest:
            continue
        name = _text_of(item.get("name") or item.get("title") or "").strip() or u"（未命名）"
        first = by_digest.get(digest)
        if first is None:
            by_digest[digest] = (name, shot)
            continue
        first_name, first_shot = first
        if first_name == name:
            continue
        # **声明式豁免** —— 明写理由就放行。
        #
        # **为什么需要** —— 数据缺失时，多条用例渲染出的空列表**本来就是同一张图**；
        # 复制文件绕不过内容规则，共用路径绕不过路径规则，不给出口这一轮收不了口。
        # **但只有没验成的用例能豁免** —— 验成了还跟另一条一模一样，那是在充数。
        if (_shared_shot_waived(planned.get(name), item)
                or _shared_shot_waived(planned.get(first_name))):
            continue
        problems.append(_problem(
            ERROR,
            u"用例「%s」的截图「%s」与用例「%s」的截图「%s」**文件内容完全相同** —— "
            u"这是同一张图复制成了多份。每个场景要有自己验证内容的截图，"
            u"不能按页面拍一张再复制给每条用例。"
            u"确实只有这一张（页面完全一样、数据也查不到）就在用例里写 "
            u"`sharedShotReason` 说明理由。"
            % (name, shot, first_name, first_shot)))
    return problems


def _orphan_shot_problems(feature_dir, evidence):
    """``review/evidence/screenshots/`` 下没被任何结果引用的截图 → 点名清理。"""
    problems = []
    root = os.path.join(feature_dir, "review", "evidence", "screenshots")
    if not os.path.isdir(root):
        return problems
    referenced = set()
    if isinstance(evidence, dict):
        for item in evidence.get("cases") or []:
            if not isinstance(item, dict):
                continue
            shot = _text_of(item.get("shot") or item.get("evidence") or "").strip()
            if not shot:
                continue
            path = _shot_file(feature_dir, shot)
            if path:
                referenced.add(os.path.normcase(os.path.realpath(path)))
    image_exts = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif")
    orphans = []
    for current, dirs, files in os.walk(root):
        for file_name in files:
            if not file_name.lower().endswith(image_exts):
                continue
            path = os.path.join(current, file_name)
            if os.path.normcase(os.path.realpath(path)) in referenced:
                continue
            rel = os.path.relpath(path, os.path.join(feature_dir, "review",
                                                     "evidence")).replace(os.sep, "/")
            orphans.append(rel)
    if orphans:
        problems.append(_problem(
            ERROR,
            u"review/evidence/screenshots/ 下有 %d 张截图没有被任何用例结果引用：%s —— "
            u"不符合要求的截图不要保留；运行 "
            u"`python \"<插件根目录>/hooks/prune_shots.py\" --feature \"<特性名>\"` 清理。"
            % (len(orphans), u"、".join(sorted(orphans)[:10])),
            _fix_snippet("review/evidence/screenshots/",
                         {"prune": "python hooks/prune_shots.py --feature <FEATURE_ID>"})))
    return problems


def check_e2e_scope_alignment(feature_dir):
    """端到端的范围 = **报告第 3 章要覆盖的地方**；每一处都要有截图。

    三件事：

    ① **清单里的用例要真的跑了** —— 只在清单里、产物里没有 → 清单与产物对不上；
    ② **每一处都要有截图** —— 跑了但没截图（或者截图文件不在）→ 点名；
    ③ **范围要对齐** —— 报告第 3 章的场景清单里，有一条没被端到端覆盖 → 点名。
    """
    problems = []
    if not browser_enabled(feature_dir):
        return problems
    cases = _read_cases(feature_dir)
    if cases is None:
        return problems  # 缺清单 —— 另有检查点名
    evidence = _read_json(_review_path(feature_dir, "evidence", "browser-test.json"))
    ran = {}
    if isinstance(evidence, dict):
        for item in evidence.get("cases") or []:
            if not isinstance(item, dict):
                continue
            name = to_text(item.get("name") or item.get("title") or "").strip()
            if name:
                ran[name] = item
    shot_usage = {}

    for index, case in enumerate(cases):
        if not isinstance(case, dict):
            continue
        name = to_text(case.get("name") or "").strip() or u"cases[%d]" % index
        status = to_text(case.get("status") or "").strip()
        actual = ran.get(name)
        if actual is None:
            if status == CASE_STATUS_NOT_RUN:
                continue  # 如实记了未执行 —— 由别处管
            problems.append(_problem(
                ERROR,
                u"用例「%s」在清单里，但 %s 里没有它的实际执行记录 —— "
                u"清单与产物对不上（要么补跑，要么把状态改成未执行 + 原因）。"
                % (name, u"review/evidence/browser-test.json")))
            continue
        shot = to_text(actual.get("shot") or actual.get("evidence") or "").strip()
        if not shot:
            problems.append(_problem(
                ERROR,
                u"用例「%s」没有截图 —— 报告第 3 章要求每一处都有截图，"
                u"读者要能在 review.html 上直接看到。" % name))
            continue
        if not _shot_file(feature_dir, shot):
            problems.append(_problem(
                ERROR,
                u"用例「%s」的截图「%s」在磁盘上找不到 —— 报告里会显示成一行文字，"
                u"读者看不到图。" % (name, shot)))
            continue
        shot_path = _shot_file(feature_dir, shot)
        shot_key = os.path.normcase(os.path.realpath(shot_path))
        if shot_key in shot_usage:
            first_name, first_case, first_actual = shot_usage[shot_key]
            # **声明式豁免** —— 明写理由就放行（数据缺失时多条用例共用同一张空列表图）。
            if not (_shared_shot_waived(case, actual)
                    or _shared_shot_waived(first_case, first_actual)):
                problems.append(_problem(
                    ERROR,
                    u"用例「%s」与用例「%s」共用同一张截图「%s」—— "
                    u"每个场景要有自己验证内容的截图，不能一图多用。"
                    u"确实只有这一张（页面完全一样、数据也查不到）就在**没验成**的用例里写 "
                    u"`sharedShotReason` 说明理由。"
                    % (name, first_name, shot)))
        else:
            shot_usage[shot_key] = (name, case, actual)
        # ④ **截图内容要对得上本场景** —— 必须写 shotReview 并核对页面/用例/文件。
        problems.extend(_shot_fit_problems(feature_dir, name, case, actual, shot))
        # ④ **截图里要有真实数据** —— 空列表 / 「暂无数据」的截图不是证据。
        problems.extend(_shot_data_problems(name, case, actual))
        # ④′ **截图时页面渲没渲染完** —— 静态校验管写法，这里管运行时。
        problems.extend(_shot_ready_problems(name, case, actual))

    # ⑤ **截图证据的版本** —— 截图比当前代码旧，证据就失效了。
    problems.extend(_shot_version_problems(feature_dir))

    # ⑤′ **未引用 / 不符合要求的截图不要留** —— 单独核对截图目录。
    problems.extend(_orphan_shot_problems(feature_dir, evidence))

    # ⑤″ **同一张图复制成多份** —— 路径去重看不出来，按内容哈希判。
    problems.extend(_shot_content_duplicate_problems(feature_dir, cases, evidence))

    # ③ 范围对齐：报告第 3 章的场景清单要逐条被覆盖
    # **两处都算** —— 人工补写的 `review/delivery.json` 与自动收编的
    # `review/evidence/scenarios.json`，都是第 3.1 清单的来源。
    planned = []
    delivery = read_delivery(feature_dir)
    manual = delivery.get("scenarios")
    if isinstance(manual, list):
        planned.extend(manual)
    auto = _read_json(_review_path(feature_dir, "evidence", "scenarios.json"))
    if isinstance(auto, list):
        planned.extend(auto)
    if not planned:
        return problems
    case_names = set()
    case_ids = set()
    for case in cases:
        if not isinstance(case, dict):
            continue
        if _nonempty(case.get("name")):
            case_names.add(to_text(case.get("name")).strip())
        if _nonempty(case.get("id")):
            case_ids.add(to_text(case.get("id")).strip())
    for item in planned:
        if not isinstance(item, dict):
            continue
        name = to_text(item.get("name") or item.get("title") or "").strip()
        item_id = to_text(item.get("id") or "").strip()
        if not name and not item_id:
            continue
        if name and name in case_names:
            continue
        if item_id and item_id in case_ids:
            continue
        problems.append(_problem(
            ERROR,
            u"报告第 3 章要覆盖的场景「%s」没有端到端用例 —— "
            u"端到端的范围就是这一章要覆盖的地方；要么补一条用例，"
            u"要么在用例清单里把它记成未执行 + 原因（它会落到 3.5）。"
            % (name or item_id)))
    return problems


# ── ⑥′ 逐用例差异化 ───────────────────────────────────────────────────
#
# **为什么单开一条** —— 上一轮实测：8 条客群用例共用同一组查询条件
# （脚本里支行被写死成全局常量），8 张截图字节都差几百字节、8 条全记「通过」。
# 「一图多用」按路径和 sha256 判重，**两道都放行**。
#
# **这里判的是更上游的东西** —— 这些用例**本来就只可能产出同一张画面**：
# 页面、筛选入参、改动点都一样，期望却不同；或者脚本里两条用例一模一样。


def _distinctness_cases(feature_dir):
    """主清单 + B 批清单 —— 逐用例差异化要一起看。"""
    cases = _read_cases(feature_dir)
    collected = []
    if isinstance(cases, list):
        collected.extend([item for item in cases if isinstance(item, dict)])
    collected.extend([item for item in _read_batch_cases(feature_dir)
                      if isinstance(item, dict)])
    return collected


def check_case_distinctness(feature_dir):
    """**逐用例差异化** —— 清单层 + 脚本层；问题级清单。"""
    problems = []
    if not browser_enabled(feature_dir):
        return problems
    cases = _distinctness_cases(feature_dir)
    if not cases:
        return problems

    # ① **清单层** —— 同一画面、期望不同（按组报一条，不两两配对）。
    for group in casediff.screen_duplicate_groups(cases):
        names = [_text_of(item.get("name")) or u"（未命名）" for item in group]
        expected_texts = []
        for item in group:
            value = _text_of(item.get("expected")) or _text_of(item.get("assertion"))
            if value and value not in expected_texts:
                expected_texts.append(value)
        problems.append(_problem(
            ERROR,
            u"用例 %s 的页面、筛选入参、改动点完全相同，期望却不同（%s）—— "
            u"这 %d 条用例**只可能产出同一张画面**，不可能各自验出自己的分支。"
            u"要么给每条用例不同的页面入参（探索阶段查到的不同机构/日期/口径"
            u"要写进 actions 与数据项的 frontendFilters），"
            u"要么把期望合并成一条用例；"
            u"确实只能看同一屏时，在其中一条用例里写 "
            u"``sharedScreenReason`` 说明理由。"
            % (u"、".join(u"「%s」" % name for name in names),
               u" / ".join(expected_texts[:4]), len(group)),
            _fix_snippet(
                "review/browser-cases.json",
                {"id": names[0], "name": names[0],
                 "actions": ["指标类型=客群", "对比范围=同综支",
                             "分行=深圳愉康支行", "点查询"]})))

    # ② ③ **脚本层** —— 权威副本里的脚本体 / 断言文本。
    #
    # **逐步模式不看脚本** —— 那轮结果来自手动逐步操作，权威副本里可能还留着
    # 上一轮注册的脚本，拿它判「脚本体雷同」会误伤。
    mode = _read_json(_review_path(feature_dir, "evidence", MODE_FILE))
    if isinstance(mode, dict) and mode.get("mode") == MODE_STEPWISE:
        return problems
    spec = _text_file(_review_path(feature_dir, SPEC_FILE))
    if not spec:
        return problems
    by_name = {}
    for case in cases:
        name = _text_of(case.get("name")).strip()
        if name:
            by_name[name] = case
    for item in casediff.script_duplicate_groups(
            casediff.iter_run_cases(spec), by_name):
        names = item.get("names") or []
        if not names:
            continue
        listed = u"、".join(u"「%s」" % name for name in names)
        if item.get("reason") == "same-body":
            problems.append(_problem(
                ERROR,
                u"脚本里这 %d 条用例的**内容完全一样**（%s）—— "
                u"一条用例被复制成了多条，回放出来必然是同一张画面、同一份断言。"
                u"每条用例都要有自己的入参与自己的断言；"
                u"确实只能看同一屏时，在其中一条用例里写 ``sharedScreenReason``。"
                % (len(names), listed)))
        else:
            problems.append(_problem(
                ERROR,
                u"脚本里这 %d 条用例（%s）**断言的是同一批文本**，"
                u"期望却不同 —— 一张画面能同时让它们通过，"
                u"这种断言过宽（如用四选一的正则覆盖所有分支）等于没验。"
                u"把断言收紧到本用例期望的那句话。"
                % (len(names), listed)))
    return problems


# ── ⑦ 服务受管 ─────────────────────────────────────────────────────────


def check_service_managed(feature_dir):
    """端口上有人在听，但没登记 → 这服务不是用插件脚本起的。"""
    problems = []
    from . import netcheck
    from . import testscope

    try:
        conditions = testscope.read_conditions(feature_dir)
    except Exception as error:
        return [_problem(ERROR, u"读取测试条件失败，无法核对服务是否受托管：%s" % error)]
    registry = read_registry(feature_dir)
    records = registry.get("services") or []

    for key, label in (("backend", u"后端"), ("frontend", u"前端")):
        section = conditions.get(key)
        if not isinstance(section, dict):
            continue
        base_url = section.get("baseUrl")
        if not _nonempty(base_url):
            continue
        base_url = to_text(base_url).strip()
        if netcheck.probe(base_url) != "in-use":
            continue
        host, port = netcheck.split_url(base_url)
        managed = False
        for record in records:
            if not isinstance(record, dict):
                continue
            if to_text(record.get("status") or "").strip() != "running":
                continue
            wait_url = record.get("waitUrl")
            if _nonempty(wait_url):
                rhost, rport = netcheck.split_url(to_text(wait_url).strip())
                if rhost == host and rport == port:
                    managed = True
                    break
            if to_text(record.get("name") or "").strip() == key:
                managed = True
                break
        if not managed:
            problems.append(_problem(
                ERROR,
                u"%s服务在跑（%s），但 review/processes.json 里没有它的登记 —— "
                u"这个服务不是用 hooks/start_service.py 起的，"
                u"Stop 时插件不会停它，端口会一直占着。"
                u"请改用脚本起服务，或把它登记进来。" % (label, base_url)))
    return problems


# ── 早期同源只读业务探针 ────────────────────────────────────────────────


def check_early_http_probe(feature_dir, finishing=False):
    """服务 ready 后、正式测试前必须有一条只读探针；401 等阻塞必须停下。

    ``finishing=True`` —— 收工检查口径：**服务是在收工检查通过之后才停的**
    （顺序正确）不该反过来被「服务已停」拦下。正式执行入口不走这里，
    那里服务必须真的还活着。
    """
    try:
        from . import probe
        return probe.early_probe_gate(
            feature_dir, allow_stopped_after_finish=bool(finishing))
    except Exception:
        # 检查器自己失败不能伪装成通过；宁可明确报错，也不放行正式测试。
        return [_problem(
            ERROR,
            u"早期业务探针检查执行失败 —— 无法确认是否阻塞，正式测试前先手工核对 integration.json。",
            u'python "<插件根目录>/hooks/post_verify.py" --feature "<特性名>" --http-only')]


# ── 对外入口 ────────────────────────────────────────────────────────────


#: 「测试验收与收口」节点 id —— 统一从 ``teststage`` 取，别再各处手写字符串。
TEST_NODE_ID = teststage.VERIFY_NODE_ID


def _test_stage_absent(feature_dir):
    """本轮流程里一个 Test 节点都没有（读不出来时按"没有缺席"处理）。"""
    try:
        return teststage.test_stage_absent(feature_dir)
    except Exception:
        return False


def test_stage_reached(board, checkpoint, feature_dir=None):
    """流程走到测试阶段了吗（没到就别拿前置检查去卡人）。

    口径与 ``board_core/summary.py::completed_nodes`` 一致 ——
    按**节点顺序**判定，不按 checkpoint 链的下标。Test 阶段现在由多个
    子节点组成（``test.prepare`` / ``test.runtime`` / ``test.e2e`` /
    ``dev.test``），任意一个 Test 子节点的 checkpoint 都算已经进入测试阶段。

    **整个 Test 阶段都不启用时永远返回 False** —— 没有 Test 节点，
    就没有前置可查（口径见 ``board_core/review/teststage``）。

    ``feature_dir`` 给了就按**本轮流程**判定（创建特性时一个 Test 节点
    都没勾 → 缺席）；没给就退回"看板里有 Test 节点就算有"。
    """
    if not board or not checkpoint:
        return False
    if feature_dir and _test_stage_absent(feature_dir):
        return False
    nodes = _nodes_of(board)
    if not nodes:
        return False
    test_ids = set(testselection.node_ids()) | {TEST_NODE_ID}
    test_indexes = []
    current_index = -1
    for position, node in enumerate(nodes):
        if not isinstance(node, dict):
            continue
        if node.get("id") in test_ids or node.get("group") == "Test":
            test_indexes.append(position)
        checkpoints = node.get("checkpoints")
        if isinstance(checkpoints, list) and checkpoint in checkpoints:
            current_index = position
    if not test_indexes or current_index < 0:
        return False
    return current_index >= min(test_indexes)


def _nodes_of(source):
    """节点清单 —— 兼容完整看板配置（``workflow.nodes``）与 ``{"nodes": [...]}``。"""
    if not isinstance(source, dict):
        return []
    nodes = source.get("nodes")
    if isinstance(nodes, list):
        return nodes
    workflow = source.get("workflow")
    if isinstance(workflow, dict):
        nodes = workflow.get("nodes")
        if isinstance(nodes, list):
            return nodes
    return []


def check_before_run(feature_dir):
    """**开跑之前**就能查的前置项 —— 缺了当场补，别等跑完 3 小时才被点名。

    ## 为什么要有这个入口

    以前前置检查**只在收工（Stop）时跑** —— 缺一份影响分析 / 用例清单 /
    数据前提清单，要**跑完整个 test 节点**才被点名，然后这一轮白跑。

    现在**开跑之前**先查一遍：这几项都是「跑之前就确定」的，
    缺的当场补上（几分钟的事），不用等 3 小时。

    **只含「跑之前就确定」的四类** —— 不含「跑完才有意义」的
    （用例有没有真跑、截图有没有、说的模式有没有真走），
    那些在收工时查，否则开跑前全是假警报。
    """
    problems = []
    groups = [
        check_test_selection(feature_dir, finishing=False),
        check_targets_scope(feature_dir),
        check_launch_port_alignment(feature_dir),
        check_impact_analysis(feature_dir),
    ]
    if not _e2e_checks_waived(feature_dir):
        groups.extend([
            check_impact_page_coverage(feature_dir),
            check_browser_cases(feature_dir),
            check_test_data(feature_dir),
            check_scenario_data_coverage(feature_dir),
        ])
    groups.extend([
        check_engine_data(feature_dir),
        check_request_enum_values(feature_dir),
        check_ab_cases_against_probe(feature_dir),
        check_early_http_probe(feature_dir),
    ])
    for group in groups:
        problems.extend(group)
    return problems


def check_budget_skipped(feature_dir):
    """**超预算没跑的部分，必须如实记「未执行 + 原因」**。

    ``review/evidence/test-runs.json`` 里 ``skipped`` 的命令 = 超出本轮预算
    没跑的。没在 ``skipped-tests.json`` 里写清原因 → 点名：
    报告里会少一截「没跑到哪」，读者以为都跑了。
    """
    problems = []
    runs = _read_json(_review_path(feature_dir, "evidence", "test-runs.json"))
    if not isinstance(runs, dict):
        return problems
    tests = runs.get("tests") if isinstance(runs.get("tests"), dict) else {}
    skipped = [item for item in (tests.get("commands") or [])
               if isinstance(item, dict) and item.get("skipped")]
    if not skipped:
        return problems
    reasons = u""
    skipped_file = _review_path(feature_dir, "evidence", "skipped-tests.json")
    if os.path.isfile(skipped_file):
        payload = _read_json(skipped_file)
        if isinstance(payload, dict):
            reasons = json.dumps(payload, ensure_ascii=False)
    if u"\u9884\u7b97" in reasons:
        return problems
    problems.append(_problem(
        ERROR,
        u"**%d 条命令超出本轮预算没跑**（见 review/evidence/test-runs.json）—— "
        u"对应的用例必须在 review/evidence/skipped-tests.json 里记「未执行」"
        u"+ 原因（原因里写明「超出本轮预算」）。现在没写 → 报告里看不出"
        u"这轮其实没跑到哪。" % len(skipped)))
    return problems


# ── ⑪ 本轮必须做新旧版本接口对比（版本回归测试） ─────────────────────────────
#
# **只挂在收工（check_all），不挂 check_before_run** —— 开跑时还没产物。
# 豁免走两套现成机制：``not-applicable.json`` 的 ``abCompare``（整类不适用），
# 或 ``skipped-tests.json`` 的 ``blockedClasses.abCompare``（未执行 + 原因）。

AB_COMPARE_CLASS = review_skipped.AB_COMPARE_CLASS
AB_COMPARE_FILE = "differential-test.json"
OUTCOME_DONE_AB = "完成"


def check_request_enum_values(feature_dir):
    """请求体里的枚举字段不能传中文显示串 —— 上一轮 ``propType`` 踩坑的另一半。

    ``hooks/save_browser_script.py`` 已经在**浏览器脚本**里静态拦这一条，但
    ``review/ab-cases.json`` 的请求体（版本回归测试与早期探针都吃它）原来没人管 ——
    而上一轮踩坑的现场恰恰是**接口请求参数**：传中文「月日均」不报错，后端
    静默落成「时点」，结果集换了口径，页面只是「没数据」，被误判成接口或签名问题。

    **只看请求体**（``body``）—— 响应体、页面文本与断言里的中文是正常的，
    拿这条规则去扫会满屏误报。

    **豁免要自己写** —— 这个接口的枚举字段确实收中文时，在用例里写
    ``allowChineseEnum: true`` + ``allowChineseEnumReason``；默认不豁免。
    """
    from . import httpresp

    problems = []
    sources = []
    payload = _read_json(_review_path(feature_dir, "ab-cases.json"))
    if isinstance(payload, dict) and isinstance(payload.get("cases"), list):
        sources.append(("review/ab-cases.json", payload.get("cases")))
    impact = _read_json(_review_path(feature_dir, "impact-analysis.json"))
    backend = impact.get("backend") if isinstance(impact, dict) else None
    if isinstance(backend, dict) and isinstance(backend.get("changedApis"), list):
        sources.append(("review/impact-analysis.json", backend.get("changedApis")))
    for source_name, raw in sources:
        for index, item in enumerate(raw):
            if not isinstance(item, dict):
                continue
            body = item.get("body")
            if body is None:
                continue
            name = _text_of(item.get("name")).strip() or u"第 %d 条" % (index + 1)
            if item.get("allowChineseEnum") is True:
                reason = _text_of(item.get("allowChineseEnumReason")).strip()
                if reason:
                    continue
                problems.append(_problem(
                    ERROR,
                    u"%s 的用例「%s」写了 ``allowChineseEnum: true`` 却没写 "
                    u"``allowChineseEnumReason`` —— 豁免必须说清这个接口的枚举字段"
                    u"为什么收中文，否则这就是一个自己给自己开的后门。"
                    % (source_name, name),
                    _fix_snippet(
                        source_name,
                        {"name": name, "allowChineseEnum": True,
                         "allowChineseEnumReason": "（写清这个接口的枚举字段为什么收中文）"})))
                continue
            for hit in httpresp.enum_chinese_problems(body):
                problems.append(_problem(
                    ERROR,
                    u"%s 的用例「%s」请求体里 ``%s`` 传了中文「%s」—— "
                    u"枚举字段要传**英文枚举码**（如 ``propType`` 传 ``\"monthDay\"`` "
                    u"或 ``\"time\"``，不是「月日均」）；后端常写 "
                    u"``\"monthDay\".equals(reqVo.getPropType()) ? \"月日均\" : \"时点\"``，"
                    u"传中文**不报错**，静默落成另一个口径，结果集换了、"
                    u"页面只是「没数据」，很容易被误判成接口或签名问题。"
                    u"这个接口确实收中文时，写 ``allowChineseEnum: true`` + "
                    u"``allowChineseEnumReason`` 显式豁免。"
                    % (source_name, name, hit.get("path") or hit.get("field"),
                       hit.get("value")),
                    _fix_snippet(
                        source_name,
                        {"name": name,
                         "body": {hit.get("field") or "propType": "monthDay"}})))
    return problems


def check_ab_cases_against_probe(feature_dir):
    """**版本回归测试用例的请求参数要对得上数据阶段的实测事实** —— 跑之前就拦。

    ## 为什么

    上一轮版本回归测试首轮「0 差异」是假绿：新旧两侧都返回空数据。根因不在比较逻辑，
    在**用例参数** —— 用了页面默认条件（命不中数据），或者枚举码写错/传了中文
    （后端静默落成另一个口径）。这两种都**跑之前就能看出来**：数据阶段已经
    把「页面上这个参数实际出现过哪些取值」（``pageRequest.params`` ∪
    ``filterOptions``）和「哪组取值真的查得到数据」（``frontendFilters``）记下来了。

    事后判假绿要等跑完一整轮；这里在**开跑前**就点名。

    ## 两条规则（同一参数只报最先命中的那条）

    1. **枚举合法性** —— 参数在页面有 ``filterOptions``（可选值是封闭集合）时，
       用例传的值必须是选项之一。**只看有 ``filterOptions`` 的参数** ——
       日期、自由文本这类没有选项集合的参数不判，避免误伤。
    2. **取值对齐数据阶段** —— 参数是某数据项 ``frontendFilters`` 声明的筛选参数时，
       用例传的值必须是数据阶段验证过的那个取值。用页面默认值就是假绿的来源。

    ## 配对方式（避免误伤）

    **按请求路径配对** —— 用例的 ``path`` 与实测记录的 ``pageRequest.path``
    归一化后相等才核。路径对不上的用例（另一个接口）**不判**，宁可不拦也不误报。

    ## 豁免

    这条用例就是要查另一组条件（边界 / 反例）时，写
    ``allowUnverifiedFilterValues: true`` + ``allowUnverifiedFilterValuesReason``
    （**原因必填**）。默认不豁免。
    """
    from . import pageprobe

    payload = _read_json(_review_path(feature_dir, "ab-cases.json"))
    raw = payload.get("cases") if isinstance(payload, dict) else None
    if not isinstance(raw, list) or not raw:
        return []
    # **事实从 ``pageprobe`` 取**（``probe`` 也用同一份判断「探针空结果」是否矛盾）——
    # 没有 ``data-probe.json`` 就是没有事实可比，直接不判。
    facts = pageprobe.ab_request_facts(feature_dir)
    if not facts:
        return []

    problems = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        name = _text_of(item.get("name")).strip() or u"第 %d 条" % (index + 1)
        bucket = facts.get(pageprobe.norm_request_path(item.get("path")))
        if not bucket:
            continue
        params = pageprobe.case_request_params(item)
        if not params:
            continue
        if item.get("allowUnverifiedFilterValues") is True:
            reason = _text_of(item.get("allowUnverifiedFilterValuesReason")).strip()
            if reason:
                continue
            problems.append(_problem(
                ERROR,
                u"review/ab-cases.json 的用例「%s」写了 ``allowUnverifiedFilterValues: true`` "
                u"却没写 ``allowUnverifiedFilterValuesReason`` —— 豁免必须说清这条用例"
                u"为什么要查数据阶段没验证过的条件，否则这就是一个自己给自己开的后门。"
                % name,
                _fix_snippet(
                    "review/ab-cases.json",
                    {"name": name, "allowUnverifiedFilterValues": True,
                     "allowUnverifiedFilterValuesReason":
                         "（写清这条用例为什么要查另一组条件）"})))
            continue
        ids = u"、".join(bucket["ids"]) or u"（未命名）"
        for param in sorted(params):
            declared = bucket["declared"].get(param) or set()
            options = bucket["options"].get(param) or set()
            for value in params[param]:
                if declared and value not in declared:
                    problems.append(_problem(
                        ERROR,
                        u"review/ab-cases.json 的用例「%s」的参数 ``%s`` 传了「%s」，"
                        u"而数据阶段验证过**查得到数据**的取值是 %s（数据 %s）—— "
                        u"版本回归测试参数要取数据阶段查到的那组条件，**不要用页面默认值**；"
                        u"否则新旧两侧都查不到数据，「0 差异」是假绿（跑完才判就晚了）。"
                        u"这条用例就是要查另一组条件（边界 / 反例）时，写 "
                        u"``allowUnverifiedFilterValues: true`` + "
                        u"``allowUnverifiedFilterValuesReason`` 显式豁免。"
                        % (name, param, value,
                           u"、".join(sorted(declared)), ids),
                        _fix_snippet(
                            "review/ab-cases.json",
                            {"name": name,
                             "body": {param: sorted(declared)[0]}})))
                    break
                if options and value not in options:
                    problems.append(_problem(
                        ERROR,
                        u"review/ab-cases.json 的用例「%s」的参数 ``%s`` 传了「%s」，"
                        u"但页面上这个参数的可选值实测只有 %s（数据 %s）—— "
                        u"枚举码写错或传了页面显示的中文，后端**不报错**、"
                        u"静默落成另一个口径，结果集换了、看起来只是「没数据」。"
                        u"改成实测选项里的取值；这个参数确实收这个值时，写 "
                        u"``allowUnverifiedFilterValues: true`` + "
                        u"``allowUnverifiedFilterValuesReason`` 显式豁免。"
                        % (name, param, value,
                           u"、".join(sorted(options)), ids),
                        _fix_snippet(
                            "review/ab-cases.json",
                            {"name": name, "body": {param: sorted(options)[0]}})))
                    break
    return problems


def _as_status(value):
    """状态码 → ``int``；认不出返回 ``None``（不猜）。"""
    try:
        number = int(to_text(value).strip())
    except (TypeError, ValueError):
        return None
    return number if 100 <= number <= 599 else None


def check_contradictory_observations(feature_dir):
    """**同一接口在探针产物与版本回归测试产物里对不上** → 点名（默认警告）。

    上一轮「直连拿到 200、页面报 401」两个观测不可能同时为真，却没人交叉验证，
    于是在错误前提上继续深挖技术细节。这里只做**机器可比对**的部分：同一归一化
    path 在

    - ``review/evidence/integration.json``（早期探针：``cases[].path`` / ``status`` /
      ``businessState.hasData``）与
    - ``review/evidence/differential-test.json``（版本回归测试：``comparisons[].path`` /
      ``oldStatus`` / ``newStatus`` / ``oldBusinessState.hasData`` /
      ``newBusinessState.hasData``）

    里的**状态码**或**有没有业务数据**不一致。

    **只报 warn** —— 两边可能是不同轮次跑的，版本回归测试打的是新旧两个版本；但读者有权
    知道这两处对不上。矛盾事实优先于看起来自洽的解释：先查清，别在错误前提上
    继续往下推。
    """
    from . import pageprobe

    probe_payload = _read_json(_review_path(feature_dir, "evidence", "integration.json"))
    ab_payload = _read_json(_review_path(feature_dir, "evidence", AB_COMPARE_FILE))
    if not isinstance(probe_payload, dict) or not isinstance(ab_payload, dict):
        return []

    probe_facts = {}
    for item in probe_payload.get("cases") or []:
        if not isinstance(item, dict):
            continue
        path = pageprobe.norm_request_path(item.get("path"))
        if not path:
            continue
        state = item.get("businessState")
        state = state if isinstance(state, dict) else {}
        probe_facts[path] = {
            "status": _as_status(item.get("status")),
            "hasData": state.get("hasData"),
            "name": _text_of(item.get("name")).strip() or path,
        }
    if not probe_facts:
        return []

    problems = []
    for item in ab_payload.get("comparisons") or []:
        if not isinstance(item, dict):
            continue
        path = pageprobe.norm_request_path(item.get("path"))
        probe_item = probe_facts.get(path)
        if not probe_item:
            continue
        name = _text_of(item.get("name")).strip() or path
        probe_status = probe_item["status"]
        for side, key in ((u"旧侧", "oldStatus"), (u"新侧", "newStatus")):
            ab_status = _as_status(item.get(key))
            if probe_status is None or ab_status is None:
                continue
            if probe_status == ab_status:
                continue
            problems.append(_problem(
                WARN,
                u"同一接口 %s 在两处对不上：早期探针是 HTTP %s，版本回归测试 %s 是 HTTP %s"
                u"（用例「%s」）—— 两个观测不可能同时为真，**矛盾事实优先于看起来"
                u"自洽的解释**：先查清是不同轮次跑的、还是其中一处错了，别在错误前提上"
                u"继续往下推。" % (path, probe_status, side, ab_status, name)))
        probe_has = probe_item["hasData"]
        for side, key in ((u"旧侧", "oldBusinessState"),
                          (u"新侧", "newBusinessState")):
            state = item.get(key)
            state = state if isinstance(state, dict) else {}
            ab_has = state.get("hasData")
            if probe_has is None or ab_has is None:
                continue
            if bool(probe_has) == bool(ab_has):
                continue
            problems.append(_problem(
                WARN,
                u"同一接口 %s 的业务数据状态在两处对不上：早期探针%s业务数据，"
                u"版本回归测试 %s%s业务数据（用例「%s」）—— 一边查到、一边没查到，"
                u"先查清是查询条件不同还是其中一处错了。"
                % (path, u"有" if probe_has else u"没有", side,
                   u"有" if ab_has else u"没有", name)))
    return problems


def check_ab_compare(feature_dir):
    """收工硬拦：本轮 test 节点必须做版本回归测试，或写明为什么没做。

    口径来自统一节点选择（``testselection``）：

    - ``test.runtime.ab = required``：**必须真跑** —— 连「记原因」的豁免都不认
      （deep 预设 / 显式联动）；写原因按 ERROR 拦下。
    - ``test.runtime.ab = skipped``：选项已明确跳过并写明原因（预设或用户口径）
      → 只 NOTE，不拦。
    - ``enabled``：沿用标准口径 —— 做，或在 skipped / not-applicable 里写明原因。
    """
    problems = []
    selection = _test_selection(feature_dir)
    if isinstance(selection, dict):
        ab_mode = testselection.option(selection, testselection.RUNTIME_NODE, "ab")
        ab_reason = testselection.option(
            selection, testselection.RUNTIME_NODE, "abReason", "") or ""
    else:
        depth = testdepth.read(feature_dir)
        level = depth.get("level") or testdepth.DEFAULT_LEVEL
        ab_mode = "skipped" if level == testdepth.LIGHT else (
            "required" if level == testdepth.DEEP else "enabled")
        ab_reason = u"本轮测试深度=轻量，版本回归测试允许不做" if ab_mode == "skipped" else ""
    ab_required = ab_mode == "required"
    ab_skipped_option = ab_mode == "skipped"
    if ab_required:
        deep_requires = (u"本轮测试节点要求版本回归测试必须真跑（test.runtime.ab=required / "
                         u"deep 预设）：写 review/ab-cases.json 后跑 hooks/ab_compare.py，"
                         u"不接受「整类不适用」或「记原因不做」。")
    else:
        deep_requires = ""
    na = _read_json(_review_path(feature_dir, "evidence", "not-applicable.json"))
    classes = na.get("classes") if isinstance(na, dict) else None
    if isinstance(classes, STRING_TYPES):
        classes = [classes]
    if AB_COMPARE_CLASS in [_text_of(item).strip() for item in (classes or [])]:
        if ab_required:
            problems.append(_problem(ERROR, deep_requires))
        elif ab_skipped_option:
            problems.append(_problem(
                NOTE,
                u"test.runtime.ab=skipped（%s），版本回归测试按节点选项不做。"
                % (ab_reason or u"选项已跳过")))
        return problems

    skipped = _read_json(_review_path(feature_dir, "evidence", "skipped-tests.json"))
    blocked = skipped.get("blockedClasses") if isinstance(skipped, dict) else None
    record = blocked.get(AB_COMPARE_CLASS) if isinstance(blocked, dict) else None
    blocked_reason = to_text(record.get("reason")).strip() if isinstance(record, dict) else ""
    if blocked_reason:
        if ab_required:
            problems.append(_problem(ERROR, deep_requires))
            return problems
        problems.append(_problem(
            WARN,
            u"版本回归测试记了「未执行 + 原因」（%s）—— 报告里按「没做」如实呈现；"
            u"原因见 review/evidence/skipped-tests.json 的 blockedClasses.abCompare。"
            % blocked_reason))
        return problems

    path = _review_path(feature_dir, "evidence", AB_COMPARE_FILE)
    if not os.path.isfile(path):
        if ab_skipped_option:
            problems.append(_problem(
                NOTE,
                u"test.runtime.ab=skipped（%s），未做版本回归测试 —— 报告会写明这一类未做；"
                u"要覆盖新旧版本对比就启用 test.runtime.ab 节点选项后重跑。"
                % (ab_reason or u"选项已跳过")))
            return problems
        problems.append(_problem(
            ERROR,
            u"本轮 test 节点必须做新旧版本接口对比（版本回归测试）："
            u"先写 ``review/ab-cases.json``（接口清单），再跑 "
            u"``python \"<插件根目录>/hooks/ab_compare.py\" --feature \"<特性名>\"``"
            u"（会拉 HEAD 的 worktree、起新旧两个服务、打同一批接口、"
            u"落 ``review/evidence/differential-test.json``）。\n"
            u"做不了就把原因写进 ``review/evidence/skipped-tests.json`` 的 "
            u"``blockedClasses.abCompare``（含 reason），或在本项目确实无后端服务时"
            u"写 ``review/evidence/not-applicable.json``"
            u"（``{\"classes\": [\"abCompare\"], \"reason\": \"...\"}``）。"))
        return problems

    payload = _read_json(path)
    if not isinstance(payload, dict):
        problems.append(_problem(
            ERROR,
            u"版本回归测试产物 ``review/evidence/differential-test.json`` 读不出来"
            u"（文件在但内容坏了）—— 重跑 ab_compare.py 或删掉这份假产物。"))
        return problems
    outcome = to_text(payload.get("outcome")).strip()
    reason = to_text(payload.get("reason")).strip()
    # **diffs 形状校验** —— 插件期望「列表 + 每项带 name 的对象」。
    # 手写成字典时消费方会炸 ``'str' object has no attribute 'get'``，
    # 在这里点名比事后崩在别处强。
    diffs = payload.get("diffs")
    if isinstance(diffs, dict):
        problems.append(_problem(
            WARN,
            u"版本回归测试产物的 ``diffs`` 写成了字典（%d 项）—— 插件期望的是"
            u"**列表**：``[{\"name\": \"接口名\", \"detail\": \"差异说明\"}]``。"
            u"字典形状插件能读，但报告与后续动作按列表口径渲染；"
            u"建议改成列表，原始明细可放 ``diffSummary``。"
            % len(diffs)))
    elif diffs is not None and not isinstance(diffs, list):
        problems.append(_problem(
            ERROR,
            u"版本回归测试产物的 ``diffs`` 既不是列表也不是字典 —— 改成列表："
            u"``[{\"name\": \"接口名\", \"detail\": \"差异说明\"}]``。"))
    skipped_cases = payload.get("skippedCases")
    if isinstance(skipped_cases, list) and skipped_cases:
        detail = u"；".join(u"%s（%s）" % (
            to_text(item.get("name") or u"未命名"), to_text(item.get("reason") or u"不合规"))
            for item in skipped_cases[:10] if isinstance(item, dict))
        problems.append(_problem(
            WARN,
            u"版本回归测试有 %d 条用例被跳过：%s —— 这些接口**本轮没比对**，"
            u"总结里要写明「未执行 + 原因」，别当通过。"
            % (len(skipped_cases), detail or u"原因见 skippedCases")))
    # **空对空是假绿 —— 收工必须硬拦**（上一轮版本回归测试首轮「0 差异」）。
    #
    # ``ab_compare.py`` 跑到这种情况时退出码已经是非 0，但**收工检查原来只给
    # 警告**（``outcome != 完成`` 走 WARN），而收工标记只看错误数 —— 只要执行方
    # 忽略非零退出码继续往下走，收工照样通过。假绿一旦放过去，报告里就是
    # 「新旧一致」，实际两侧都没查到数据，等于没验。
    comparisons = payload.get("comparisons")
    false_green = []
    if isinstance(comparisons, list):
        for item in comparisons:
            if not isinstance(item, dict):
                continue
            if item.get("bothEmpty") is True \
                    and item.get("allowEmptyResult") is not True:
                false_green.append(_text_of(item.get("name")) or u"（未命名）")
    if false_green:
        problems.append(_problem(
            ERROR,
            u"版本回归测试有 %d 条用例是**空对空**（%s）：新旧两侧的响应体都没有业务数据，"
            u"「0 差异」是假绿，空对空的一致性没有任何验证价值 —— "
            u"换用能查到数据的查询条件（参数取自页面实测筛选项，不要用页面默认值）"
            u"后重跑 ``ab_compare.py``；这个接口本来就查不到数据的，在 "
            u"``review/ab-cases.json`` 的用例里写 ``allowEmptyResult: true`` 显式豁免。"
            % (len(false_green), u"、".join(false_green[:10])),
            _fix_snippet(
                "review/ab-cases.json",
                {"cases": [{"name": false_green[0],
                            "path": "/api/xxx",
                            "body": {"propType": "monthDay"},
                            "allowEmptyResult": True}]})))
    if outcome and outcome != OUTCOME_DONE_AB:
        if reason:
            problems.append(_problem(
                WARN,
                u"版本回归测试本轮未完成：%s —— 原因已如实记进产物，"
                u"别忘了在 review/evidence/skipped-tests.json 的 "
                u"blockedClasses.abCompare 里记「未执行」+ 原因。" % reason))
        else:
            problems.append(_problem(
                ERROR,
                u"版本回归测试产物写了 outcome=未完成，却没写 reason —— "
                u"在 ``review/evidence/differential-test.json`` 的 reason 里"
                u"写清是哪个服务没起来 / 根因是什么。"))
    return problems


def check_acceptance_linkage(feature_dir):
    """收工硬拦：PRD 里的验收标准有没有**逐条**给出判定。

    **为什么要有它** —— 验收标准清单是 PRD 自动抽出来的，条目数不会自己变；
    但「每条到底验没验」没有产物守着时，报告里就会整页是「待人工确认」，
    看起来像验过了，其实什么都没做。

    **只判产物存在性**（二值事实，不靠模型自觉）：

    - 有 ``review/evidence/acceptance.json`` 且**覆盖了全部**验收标准 → 放行；
    - 缺文件 / 覆盖不全 → 点名。

    **允许声明不适用** —— 项目压根没有验收标准（PRD 没抽到条目）时不算问题。
    """
    problems = []
    try:
        from . import delivery
        prd_text = delivery.read_text_file(os.path.join(feature_dir, "PRD.md"))
        criteria = delivery.extract_acceptance_criteria(prd_text)
    except Exception:
        criteria = []
    if not criteria:
        # **没有验收标准 ≠ 全部落实** —— 但这一节只管「有没有逐条判定」，
        # 没有条目时无可判定，不点名（2.1 会写「无法判定」）。
        return problems

    path = _review_path(feature_dir, "evidence", "acceptance.json")
    payload = _read_json(path)
    items = payload if isinstance(payload, list) else None
    if items is None:
        problems.append(_problem(
            ERROR,
            u"PRD 里有 %d 条验收标准，但没有逐条判定 —— "
            u"报告里这些条目只能写「待人工确认」，等于本轮没做验收判定。\n"
            u"先跑 ``python \"<插件根目录>/hooks/acceptance_facts.py\" --feature \"<特性名>\"``"
            u"拿事实底稿，再把结论写进 ``review/evidence/acceptance.json``"
            u"（每条至少写 ``id`` 与 ``status``）。" % len(criteria)))
        return problems

    written = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        key = to_text(item.get("id") or "").strip()
        if key:
            written.add(key)
    missing = [to_text(item.get("id") or "").strip() for item in criteria
               if to_text(item.get("id") or "").strip() not in written]
    if missing:
        problems.append(_problem(
            ERROR,
            u"验收判定只覆盖了 %d / %d 条 —— 缺：%s\n"
            u"补进 ``review/evidence/acceptance.json``（每条一个对象，"
            u"``id`` 对上验收标准编号）。"
            % (len(criteria) - len(missing), len(criteria),
               u"、".join(missing))))
    return problems


def check_browser_script_registration(feature_dir):
    """脚本模式收工检查：effective 必须由索引和执行文件实际内容证明。"""
    metadata = _read_json(_review_path(feature_dir, SCRIPT_FILE))
    if metadata is None:
        return []
    mode = _read_json(os.path.join(feature_dir, "review", "evidence", MODE_FILE))
    if isinstance(mode, dict) and mode.get("mode") == MODE_STEPWISE:
        return []  # 合法逐步回退仍保留脚本痕迹，不拿旧注册记录卡它。
    status = browser_script_status(feature_dir)
    if status["effective"]:
        return []
    return [_problem(
        ERROR,
        u"浏览器脚本注册记录不是有效执行副本：%s。"
        u"effective 由宿主 browser.json、执行文件与权威副本的 sha256 实际核对，"
        u"不能只信元数据；重新 save_browser_script.py 后再回放。"
        % u"；".join(status["problems"]))]


# ── ⑫ 测试深度：深档的三样硬证据 ─────────────────────────────────────
#
# **轻档的放宽放在 ①②⑪ 里按档位处理，这里只管深档的收紧** ——
# 深度档的全部价值就是「这三样必须真跑」，所以单独一条、只挂收工。
#
# 为什么深度档要单独拦一次：``evcheck`` 只认 ``outcome``，一份「不适用」的
# test-effectiveness.json 或一条 blockedClasses 原因都能让标准档过关；
# 而用户选深度，要的就是**不能靠一句原因绕过**。


def check_test_depth(feature_dir):
    """按测试节点选择核对额外硬证据（收工）。

    - ``dev.test.extraEvidence`` 要求的证据（deep 预设为三样）必须存在，
      且要求测试有效性时 ``test-effectiveness.json.required`` 必须为 true；
    - **深度取值非法**的问题由 :func:`check_test_selection` 统一报（那里也
      在 scope 收口阶段跑），这里不再重复报一遍 —— 同一个问题出现两条
      ERROR、修复提示还给错字段，是噪声。

    其余放宽在 ``check_targets_scope`` / ``check_ab_compare`` /
    ``check_test_selection`` 里按节点决策与选项处理。
    """
    problems = []
    selection = _test_selection(feature_dir)
    if not isinstance(selection, dict):
        return problems
    preset_deep = (selection.get("preset") or "") == testdepth.DEEP
    evidence = testselection.extra_evidence(selection)
    for item in evidence:
        path = os.path.join(feature_dir, item["path"].replace("/", os.sep))
        if os.path.isfile(path) and os.path.getsize(path) > 0:
            continue
        if preset_deep:
            prefix = u"本轮测试深度=深度"
            tail = u"深度档这三样必须真跑出来，不接受「整类不适用」或「记原因不做」。"
        else:
            prefix = u"本轮节点选项要求额外证据"
            tail = u"该证据由 dev.test.extraEvidence / 版本回归测试必需选项要求，必须真跑出来。"
        problems.append(_problem(
            ERROR,
            u"%s，但「%s」没有产物（%s）—— %s"
            % (prefix, item.get("label") or u"", item.get("path") or u"", tail)))

    keys = [item.get("key") for item in evidence if isinstance(item, dict)]
    if "test-effectiveness" in keys:
        effective = _read_json(_review_path(feature_dir, "evidence",
                                            "test-effectiveness.json"))
        if isinstance(effective, dict) and effective and effective.get("required") is not True:
            problems.append(_problem(
                ERROR,
                u"本轮要求测试有效性抽查（deep 预设 / dev.test.extraEvidence），但 "
                u"review/evidence/test-effectiveness.json 的 ``required`` 不是 true —— "
                u"写成 false 等于把「高风险测试有效性抽查」整类关掉，不接受；"
                u"按真实情况补 RED→GREEN 抽查，或调整节点选项。",
                _fix_snippet(u"review/evidence/test-effectiveness.json",
                             {"required": True})))
    return problems


def check_test_selection(feature_dir, finishing=True):
    """按 Test 节点选择核对产物与豁免口径（收工 / scope 收口）。

    - 未知节点 / 非法状态 / 未知选项 / 选项冲突 → ERROR；
    - 显式跳过 ``test.e2e`` / ``test.review`` → 如实 NOTE（不静默）；
    - ``test.e2e.required=true`` 时要求 E2E 关键产物存在（finishing 时）。
    """
    problems = []
    selection = _test_selection(feature_dir)
    if not isinstance(selection, dict):
        return problems
    for message in selection.get("problems") or []:
        if any(message in (item.get("message") or "") for item in problems):
            continue
        # **修复提示要给对字段** —— 深度写错就提示改 depth，
        # 节点选择写错就提示改 testNodes（以前一律提示改 depth，agent 会改错地方）。
        if u"测试深度" in message:
            snippet = _fix_snippet(u"review/test-context.json", {"depth": "standard"})
        else:
            snippet = _fix_snippet(u"review/test-context.json", {
                "testNodes": {"test.e2e": "enabled | skipped",
                              "test.review": "enabled | skipped"}})
        problems.append(_problem(
            ERROR,
            u"%s —— 修正 review/test-context.json 的 testNodes / depth 后重跑 prepare_test.py。"
            % message,
            snippet))
    if testselection.is_node_skipped(feature_dir, testselection.E2E_NODE):
        problems.append(_problem(
            NOTE,
            u"test.e2e 节点已跳过（%s）—— 不要求 browser-cases / test-data 等"
            u"端到端产物，报告按节点决策如实呈现。"
            % (testselection.node_skip_reason_of(feature_dir, testselection.E2E_NODE)
               or u"已跳过")))
    if testselection.is_node_skipped(feature_dir, testselection.REVIEW_NODE):
        problems.append(_problem(
            NOTE,
            u"test.review 节点已跳过（%s）—— 不要求代码检视结果，"
            u"报告会如实写明未做代码检视。"
            % (testselection.node_skip_reason_of(feature_dir, testselection.REVIEW_NODE)
               or u"已跳过")))
    if finishing and testselection.option(
            selection, testselection.E2E_NODE, "required", False) is True \
            and testselection.e2e_enabled(selection):
        for rel in ("review/browser-cases.json", "review/evidence/browser-test.json"):
            path = os.path.join(feature_dir, rel.replace("/", os.sep))
            if os.path.isfile(path) and os.path.getsize(path) > 0:
                continue
            problems.append(_problem(
                ERROR,
                u"test.e2e 节点被标为必需（test.e2e.required=true），但缺少端到端产物 %s。"
                % rel))
    return problems


def _e2e_checks_waived(feature_dir):
    return bool(_e2e_waived_with_reason(feature_dir))


def check_scope(feature_dir):
    """``test.prepare`` 节点收口口径：只查范围级前置，不要求尚未生成的 E2E 产物。"""
    problems = []
    for group in (check_test_selection(feature_dir, finishing=False),
                  check_targets_scope(feature_dir),
                  check_launch_port_alignment(feature_dir),
                  check_impact_analysis(feature_dir)):
        problems.extend(group)
    return problems


def _check_fingerprint(feature_dir):
    """前置检查的**输入指纹** —— 特性目录内容 + 仓库状态。

    **判不出输入有没有变时返回空串** —— 空串意味着"必须重算"
    （跳过 = 用旧结论 = 漏检）。
    """
    try:
        from . import incremental
        return incremental.checks_fingerprint(feature_dir)
    except Exception:
        return ""


def check_all(feature_dir):
    """跑完全部前置检查 → 问题列表（与 ``evcheck`` 同一结构）。

    **输入没变就复用上次的结论** —— Stop hook 每个步骤都会跑一遍，
    产物没动时重跑一遍纯浪费（实测一次 0.1 秒，大仓库上更久）。
    """
    if _test_stage_absent(feature_dir):
        # **整个 Test 阶段都不启用** —— 没有任何前置可查，也没人要交证据。
        # （口径见 ``board_core/review/teststage``）
        return []
    try:
        from . import incremental
        fingerprint = _check_fingerprint(feature_dir)
        problems, _ = incremental.cached(
            feature_dir, "preflight:all", fingerprint,
            lambda: _run_all_checks(feature_dir))
        return list(problems or [])
    except Exception:
        return list(_run_all_checks(feature_dir) or [])


def _run_all_checks(feature_dir):
    """真正跑一遍全部前置检查（**不缓存**）。"""
    problems = []
    waived = _e2e_checks_waived(feature_dir)
    groups = [
        check_test_selection(feature_dir, finishing=True),
        check_targets_scope(feature_dir),
        check_launch_port_alignment(feature_dir),
        check_runtime_port_alignment(feature_dir),
        check_impact_analysis(feature_dir),
    ]
    if not waived:
        groups.extend([
            check_impact_page_coverage(feature_dir),
            check_browser_cases(feature_dir),
            check_case_distinctness(feature_dir),
            check_test_data(feature_dir),
            check_scenario_data_coverage(feature_dir),
            check_data_source_alignment(feature_dir),
            check_page_probe_alignment(feature_dir),
            # **产物齐套性放最后** —— 它汇总前面几类的缺口，
            # 让「同时缺好几样」变成一次修完，而不是逐层暴露。
            check_e2e_artifact_presence(feature_dir),
        ])
    groups.extend([
        check_engine_data(feature_dir, finishing=True),
        check_request_enum_values(feature_dir),
        check_ab_cases_against_probe(feature_dir),
        check_early_http_probe(feature_dir, finishing=True),
        check_unrun_reasons(feature_dir),
    ])
    if not waived:
        groups.extend([
            check_browser_mode(feature_dir),
            check_browser_evidence_alignment(feature_dir),
            check_e2e_scope_alignment(feature_dir),
        ])
    groups.extend([
        check_service_managed(feature_dir),
        check_budget_skipped(feature_dir),
        check_ab_compare(feature_dir),
        check_contradictory_observations(feature_dir),
        check_acceptance_linkage(feature_dir),
        check_test_depth(feature_dir),
    ])
    for group in groups:
        problems.extend(group)
    return problems


def _prepare_scope(feature_dir):
    """``test.prepare`` 收工口径（范围级前置 + 编译与服务托管）。

    端到端产物**不在这里查** —— 那是 ``test.e2e`` 节点的事。

    **服务托管在这里查** —— 服务是本节点起的（``review/processes.json``
    是本节点的产物），端到端验证紧接着本节点跑，用的就是这里起好的服务。
    """
    problems = []
    for group in (check_test_selection(feature_dir, finishing=True),
                  check_targets_scope(feature_dir),
                  check_launch_port_alignment(feature_dir),
                  check_impact_analysis(feature_dir),
                  check_service_managed(feature_dir)):
        problems.extend(group)
    return problems


def _runtime_scope(feature_dir):
    """``test.runtime`` 收工口径（定向单测与版本回归测试）。

    **服务与编译不在这里查** —— 那是 ``test.prepare`` 节点的产物
    （编译输出与服务进程登记都归它），本节点只复用。
    """
    problems = []
    for group in (check_runtime_port_alignment(feature_dir),
                  check_budget_skipped(feature_dir),
                  check_early_http_probe(feature_dir, finishing=True),
                  check_request_enum_values(feature_dir),
                  check_ab_cases_against_probe(feature_dir),
                  check_ab_compare(feature_dir),
                  check_contradictory_observations(feature_dir)):
        problems.extend(group)
    return problems


def _e2e_scope(feature_dir):
    """``test.e2e`` 收工口径（端到端用例清单、数据前提、截图取证）。"""
    problems = []
    waived = _e2e_checks_waived(feature_dir)
    if not waived:
        for runner in (check_impact_page_coverage,
                       check_browser_cases,
                       check_case_distinctness,
                       check_test_data,
                       check_scenario_data_coverage,
                       check_data_source_alignment,
                       check_page_probe_alignment,
                       check_e2e_artifact_presence):
            problems.extend(runner(feature_dir))
    problems.extend(check_engine_data(feature_dir, finishing=True))
    problems.extend(check_unrun_reasons(feature_dir))
    if not waived:
        for runner in (check_browser_mode,
                       check_browser_evidence_alignment,
                       check_e2e_scope_alignment):
            problems.extend(runner(feature_dir))
    return problems


def _verify_scope(feature_dir):
    """``dev.test`` 收工口径（验收判定与测试深度）。"""
    problems = []
    for group in (check_acceptance_linkage(feature_dir),
                  check_test_depth(feature_dir)):
        problems.extend(group)
    return problems


#: **节点 → 该节点收工时该跑的检查**。
#:
#: 依据是「每条检查读哪份产物、那份产物归哪个节点」
#: （归属事实源：``board_config.json`` 的 ``artifacts.outputs``，
#: 见 ``board_core/review/node_scope.py``）。
#:
#: **为什么要按节点分** —— 同一个 feature 上可以同时跑多个会话
#: （``test.runtime`` 与 ``test.e2e`` 并行）。以前 Stop 门禁一律跑全量
#: ``check_all``，于是 ``test.runtime`` 收工时被按「e2e 的要求」审，
#: 越界去改 e2e **正在写**的 ``review/evidence/browser-test.json``。
NODE_CHECK_SCOPES = {
    "test.prepare": _prepare_scope,
    "test.runtime": _runtime_scope,
    "test.e2e": _e2e_scope,
    "dev.test": _verify_scope,
}


def check_for_node(feature_dir, node_id):
    """**某个节点收工时该跑的检查** → 问题列表。

    节点认不出来（不是看板节点 / 没有阶段口径）→ 返回**空列表** ——
    调用方据此放行：门禁认不出归属时**宁可少拦，也不能让一个节点去补
    另一个节点的产物**。

    **输入没变就复用上次的结论**（口径与 ``check_all`` 一致）。
    """
    runner = NODE_CHECK_SCOPES.get(node_id or "")
    if runner is None:
        return []
    try:
        from . import incremental
        fingerprint = _check_fingerprint(feature_dir)
        problems, _ = incremental.cached(
            feature_dir, "preflight:node:%s" % (node_id or ""), fingerprint,
            lambda: list(runner(feature_dir) or []))
        return list(problems or [])
    except Exception:
        return list(runner(feature_dir) or [])


def problem_owners(problem):
    """这条问题在说哪份产物 → 归属节点 id 列表。

    靠**问题文本里出现的产物路径**反查（事实源是 ``board_config.json`` 的
    ``artifacts.outputs``）。

    - 认得出产物、且归属节点里**不含本节点** → 这是「别人的缺项」，
      调用方要写成「这属于 XX 节点，本节点不补」，**不要喂补齐步骤**；
    - 认不出产物 → 返回空列表（**不知道归属就不当成别人的**）。
    """
    text = u" ".join([to_text(problem.get("message") or u""),
                      to_text(problem.get("fix") or u"")])
    if not text.strip():
        return []
    owners = node_scope.artifact_owners()
    hits = []
    for declared, node_ids in owners.items():
        if declared in text:
            hits.extend(node_ids)
    if not hits:
        # 文件名兜底 —— **只在文件名全局唯一时才认**（否则会认错节点）。
        by_name = {}
        for declared, node_ids in owners.items():
            name = declared.rsplit("/", 1)[-1]
            if "*" in name:
                continue
            by_name.setdefault(name, []).extend(node_ids)
        for name, node_ids in by_name.items():
            if len(set(node_ids)) > 1:
                continue
            if name in text:
                hits.extend(node_ids)
    result = []
    for item in hits:
        if item not in result:
            result.append(item)
    return result


def errors_only(problems):
    """只要"要改"的那些（错误级）。"""
    return [item for item in problems or []
            if item.get("level") == ERROR]


def summarize(problems):
    """问题列表 → 给人看的几行。

    **带「照着改」的片段要一起打出来** —— 报错只给结论的话，
    agent 每次都要回头翻文档猜字段该写在哪一段。
    """
    errors = [item for item in problems if item.get("level") == ERROR]
    warns = [item for item in problems if item.get("level") == WARN]
    lines = [u"测试前置检查：%d 处要改、%d 处提醒" % (len(errors), len(warns))]
    for item in errors:
        lines.append(u"  [要改] %s" % (item.get("message") or u""))
        if item.get("fix"):
            lines.append(u"      → %s" % item["fix"])
    for item in warns:
        lines.append(u"  [提醒] %s" % (item.get("message") or u""))
        if item.get("fix"):
            lines.append(u"      → %s" % item["fix"])
    return u"\n".join(lines)
