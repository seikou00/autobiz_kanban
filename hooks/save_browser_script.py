# -*- coding: utf-8 -*-
"""**把生成的浏览器脚本注册进宿主脚本库** —— 脚本模式（1.21.0）的第 5 步。

**什么时候跑**：模型基于前端源码 + 测试方案生成好
``review/browser-script.spec.ts``（**权威副本在产物目录**）之后。

**它做五件机械活**：

1. **静态校验**脚本形状（单个 test 块、收尾 ``});`` 独占一行且在全文最后、
   变量行是单行字面量、带屏幕宽度元数据）和回放安全（单动作 ``timeout`` ≤ 15s、
   禁长睡眠 / 无界循环）—— 形状不对宿主剥壳会出错，写法太野回放会挂住，
   这里都先拦住；
2. **前置对账**清单与脚本名称（共享纯逻辑）：``missing/extra`` 或重复非空即
   硬拦，且不修改宿主索引/脚本库；
3. 把脚本**复制**一份进宿主脚本库（默认 ``~/.cmbcoworkagent/browser``，
   宿主的回放工具只认自己库里的文件），按宿主的文件名与索引格式注册；
4. **清理本插件旧的自动生成条目**（description 以 ``autobizdevops:`` 开头），
   保留最新 ``--keep`` 条 —— 用户自己录的条目一条不动；
5. 注册信息落 ``review/browser-script.json``，stdout 输出 JSON
   （``fileName`` / ``variables`` / ``variableValues`` 示例）——
   agent 调宿主的 ``inAppBrowser_execute_recording`` 时照抄。

**校验不过** → rc=1 + ``problems``（修权威副本再重新注册，**不是**回退逐步模式的理由）。
**库满 / 索引损坏** → rc=1 + 原因（绝不覆盖损坏的索引），
这两种情况才回退逐步模式（模型直接操作宿主浏览器）。

## 用法

```bash
python hooks/save_browser_script.py --feature <feature> [--project-dir <目录>]
                                    [--script <脚本路径>] [--library-dir <宿主脚本库>]
                                    [--name <中文名>] [--keep 3]
```

只用标准库，**要求 Python 3.7+**。
"""

import binascii
import datetime
import io
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from board_core.review import casediff  # noqa: E402
from board_core.review import preflight  # noqa: E402
from board_core.review.safewrite import atomic_write_text  # noqa: E402

AUTO_MARKER = "autobizdevops:"
MAX_LIBRARY_ENTRIES = 50
FILE_PREFIX = "browser-recording-"
FILE_SUFFIX = ".spec.ts"
INDEX_NAME = "browser.json"

TEST_START_RE = re.compile(r"^\s*test\s*\(", re.UNICODE)
TEST_END_RE = re.compile(r"^\s*\}\);\s*$", re.UNICODE)
BARE_TEST_STEP_RE = re.compile(r"^\s*test\.step\s*\(", re.UNICODE)
PANEL_WIDTH_RE = re.compile(
    r"^\s*//\s*cmb-browser-panel-width:\s*(\d+)\s*$", re.UNICODE | re.MULTILINE)
PANEL_WIDTH_REASON_RE = re.compile(
    r"^\s*//\s*cmb-browser-panel-width-reason:\s*(\S.*)$", re.UNICODE | re.MULTILINE)
VARIABLE_RE = re.compile(
    r"^const\s+(变量_\w+)\s*(?::\s*string\[\])?\s*=\s*(.+)$", re.UNICODE)
IMPORT_RE = re.compile(r"^\s*import\s+", re.UNICODE)

# ── 视口：桌面默认 1920×1080 ──────────────────────────────────────────────
#
# **面板宽度元数据只管宽度，高度没人管** —— 只写宽度的话，回放时页面视口
# 高度由宿主窗口随手决定，布局跟用户工位上的不是一回事（宽屏工位普遍
# 1920×1080）。所以脚本里**必须显式** ``page.setViewportSize`` 成
# 1920×1080 —— 这才是真正决定页面布局的那个尺寸。
VIEWPORT_WIDTH = 1920
VIEWPORT_HEIGHT = 1080
SET_VIEWPORT_RE = re.compile(r"\bsetViewportSize\s*\(", re.UNICODE)

# ── 糊弄脚本的常见假数据 ──────────────────────────────────────────────────
#
# **能跑 ≠ 验到了东西** —— 断言 ``toContainText("test")``、``toHaveText("示例")``
# 看着像有断言，实际什么都没验。这里把这些占位值当成硬伤拦下。
PLACEHOLDER_LITERALS = {
    "test", "tests", "testing", "demo", "dummy", "fake", "mock", "sample",
    "example", "foo", "bar", "baz", "qux", "xxx", "todo", "tbd", "n/a", "na",
    "none", "null", "undefined", "placeholder", "lorem", "ipsum",
    "测试", "示例", "样例", "假数据", "占位", "待补充", "待填", "待办", "随便",
    "无所谓", "不知道", "xxx", "字符串", "文本", "内容",
}

# 断言里出现这些方法时，**期望值是字符串字面量**才算「断言了具体值」。
ASSERT_VALUE_RE = re.compile(
    r"\bexpect\s*\([^;]*?\.(?:toHaveText|toContainText|toContain|toBe|"
    r"toEqual|toMatch|toHaveValue)\s*\(", re.UNICODE | re.DOTALL)


# **回放期没有总超时** —— 生成期就把会挂住脚本的写法拦掉。
# 单动作显式 timeout ≤ 15s；waitForTimeout 超过 1s 视为长睡眠。
MAX_ACTION_TIMEOUT_MS = 15000
MAX_SLEEP_MS = 1000
MAX_BROWSER_CASES = 10


def _max_browser_cases():
    raw = os.environ.get("AUTOBIZ_E2E_MAX_CASES")
    if raw is not None and raw.strip():
        try:
            value = int(raw.strip())
            if value > 0:
                return value
        except ValueError:
            pass
    return MAX_BROWSER_CASES
LONG_SLEEP_RE = re.compile(r"\bwaitForTimeout\s*\(", re.UNICODE)
TIMEOUT_OPTION_RE = re.compile(r"\btimeout\s*:", re.UNICODE)
DEFAULT_TIMEOUT_RE = re.compile(
    r"\bsetDefault(?:Navigation)?Timeout\s*\(", re.UNICODE)
INFINITE_LOOP_RE = re.compile(
    r"\b(?:while|for)\s*\(", re.UNICODE | re.IGNORECASE)
ROLE_CALL_RE = re.compile(r"\bgetByRole\s*\(", re.UNICODE)
DISPATCH_EVENT_RE = re.compile(r"\bdispatchEvent\s*\(", re.UNICODE)
STATIC_IMPORT_RE = re.compile(r"^\s*import\s+(?!\()", re.UNICODE | re.MULTILINE)
PLAYWRIGHT_IMPORT = 'import { test } from "@playwright/test";'
UNBOUNDED_CONDITION_RE = re.compile(
    r"^(?:true|1|!0|!\s*false)$", re.IGNORECASE)
STRONG_ASSERTION_RE = re.compile(
    r"\bexpect\s*\([^;]*?\.(?:toHaveText|toContainText|toContain|toBe|"
    r"toEqual|toMatch|toHaveValue|toBeChecked|toHaveURL|toHaveTitle)\s*\(",
    re.UNICODE | re.DOTALL)
AMBIGUOUS_LOCATOR_RE = re.compile(
    r"\.locator\s*\(\s*(['\"])([^'\"]+)\1\s*\)([^\n]*)", re.UNICODE)
AMBIGUOUS_SELECTORS = {
    "button", "input", "select", "textarea", ".ant-spin", ".ant-spin-spinning",
    ".ant-modal", ".ant-select", ".loading",
}

# ── 日期控件：不能直接赋值 ────────────────────────────────────────────────
#
# **antd DatePicker 是受控组件** —— 直接 ``fill('#date', '2026-11-29')``
# 或 ``evaluate`` 写 ``.value`` 再派发 input/change，值会被组件回滚成
# 当前默认值（实测：设成 2026-11-29，回滚成 2026-12-02），于是断言看着
# 「日期设对了」实际查的是另一天的数据。
#
# 正确做法：**点开日历面板 → 点目标日期格子 → 断言 input 的值已变**。
DATE_FILL_CALL_RE = re.compile(r"([^\n;{}]{0,120}?)\bfill\s*\(", re.UNICODE)
# **看起来像日期控件的选择器** —— 定位符里带 date 或中文「日期」。
# 两种写法都算：``locator("#date")`` / ``locator("[name=日期]")``，
# 以及变量名（``const date = ...`` / ``await date.fill(...)``）。
DATE_SELECTOR_RE = re.compile(
    r"['\"][^'\"]{0,60}?(?:date|日期)[^'\"]{0,60}?['\"]|"
    r"\bdate\b\s*\.|\bdatePicker\b", re.IGNORECASE)
# 直接写 ``.value =`` 或派发 input/change 事件。
DIRECT_VALUE_RE = re.compile(
    r"\.value\s*=|dispatchEvent\s*\(\s*(['\"])(?:input|change)\1", re.IGNORECASE)
# **日历面板的痕迹** —— 没有它就直接赋值，几乎必然是回滚写法。
CALENDAR_PANEL_RE = re.compile(
    r"ant-picker|\[title\s*=|title\s*=\s*['\"]|waitForSelector\s*\("
    r"[^)]*calendar|getByText\s*\([^)]*\d{4}", re.IGNORECASE)

# ── 请求体里的枚举值 ─────────────────────────────────────────────────────
#
# **枚举字段传中文 = 静默错判** —— 实测：``propType`` 传「月日均」，
# 后端 ``"monthDay".equals(reqVo.getPropType()) ? "月日均" : "时点"``
# 把非 monthDay 一律落成「时点」，**不报错**，结果集静默变成另一个口径。
#
# 所以请求体里**枚举类字段的值不能是中文显示串**。
# 判据：字段名以 Type / Cd / Code / Enum / Mode / Flag 结尾（大小写不敏感）
# 且值是**中文字符串字面量** → 拦下。
ENUM_FIELD_NAME_RE = re.compile(
    r"(?:Type|Cd|Code|Enum|Mode|Flag)$", re.IGNORECASE)
# 请求体里的键值对：``"propType": "月日均"`` 或 ``propType: '月日均'``
BODY_FIELD_RE = re.compile(
    r"""["']?(?P<key>[A-Za-z_][A-Za-z0-9_]*)["']?\s*:\s*"""
    r"""(?P<quote>['"])(?P<value>[^'"\n]*)(?P=quote)""", re.UNICODE)
# **请求体的落点** —— 只有这些键后面的对象才是「发出去的请求参数」。
REQUEST_PAYLOAD_RE = re.compile(
    r"\b(?:data|json|body|payload|params|query)\s*:\s*", re.IGNORECASE)
# 中文字符串字面量。
CJK_STRING_RE = re.compile(r"[\u4e00-\u9fff]")

# ── 截图前的两个动作 ────────────────────────────────────────────────────
#
# **本轮实测踩到的两个坑**（都会让截图变成空白/无用图）：
#
# 1. **数据还没加载完就截图** —— 骨架屏/转圈还在，图上是空的；
# 2. **改动点在视口外** —— 直接拍当前视口，改动完全被遮住。
#
# 这两条都能靠**静态校验**拦住：截图调用之前必须有「等加载」与
# 「滚到改动点」的动作。
# 等加载：networkidle / waitFor 状态等待 / 表格行数断言
READY_WAIT_RE = re.compile(
    r"waitForLoadState\s*\(|\.\s*waitFor\s*\(|toHaveCount\s*\(|"
    r"waitForSelector\s*\(", re.UNICODE)
# 滚动到改动点：scrollIntoViewIfNeeded / scrollIntoView / 元素滚入视口
SCROLL_RE = re.compile(
    r"scrollIntoViewIfNeeded\s*\(|scrollIntoView\s*\(|"
    r"scrollTo\s*\(", re.UNICODE)

# ── 截图时机的三条硬要求 ────────────────────────────────────────────────
#
# **「有没有一个 wait」不等于「等到东西了才截图」。** 本轮实测的失败图
# 就是这么来的：日历面板还开着、组件还在渲染，脚本照样拍了一张，
# 用例照样判「通过」。所以静态校验要判三件事：
#
# 1. **顺序** —— 截图排在「等页面稳定」之前 → 拍到的是等之前的画面；
# 2. **失败不被吞** —— ``try { await waitForLoadState(...) } catch (e) {}``
#    看着在等加载，实际超时后**静默继续**，组件没渲染完也照拍；
# 3. **浮层收起** —— 打开过下拉/日历/弹窗，截图前必须确认它不在画面里。
#
# **判的是「写法」，不是「画面对不对」** —— 插件没有视觉能力，
# 画面好不好只能在运行时留凭据（见产物里的 ``ready`` 字段）。
#
# 截图调用
SCREENSHOT_RE = re.compile(r"page\s*\.\s*screenshot\s*\(", re.UNICODE)
# try 块
TRY_BLOCK_RE = re.compile(r"\btry\s*\{", re.UNICODE)
# catch 子句
CATCH_CLAUSE_RE = re.compile(r"\bcatch\s*\(", re.UNICODE)
# 浮层痕迹 —— 日历面板 / 下拉 / 弹窗 / 遮罩
OVERLAY_SELECTOR_RE = re.compile(
    r"ant-picker|ant-select-dropdown|ant-dropdown|ant-modal|el-picker|"
    r"el-select-dropdown|ant-modal-mask|td\[title=|\.dropdown",
    re.IGNORECASE)
# 「浮层已经不在画面里」的写法 —— 数可见的浮层为 0 / 按 ESC / 断言浮层隐藏
#
# **``toHaveCount(0`` 后面允许跟逗号** —— 模板推荐写法是
# ``toHaveCount(0, { timeout: 5000 })``（带超时），不带参数的写法
# 也要认，否则模板自己推荐的写法会被这条门禁当成没写。
OVERLAY_GONE_COUNT_RE = re.compile(r"toHaveCount\s*\(\s*0\s*[,)]", re.UNICODE)
OVERLAY_VISIBLE_RE = re.compile(r":visible\b", re.UNICODE)
OVERLAY_ESCAPE_RE = re.compile(r"press\s*\(\s*['\"`]Escape", re.UNICODE)
OVERLAY_HIDDEN_RE = re.compile(r"toBeHidden\s*\(", re.UNICODE)


# **草稿标记** —— 准备阶段生成的草稿带着它，**不许注册**
# （草稿里选择器与断言还是 TODO，注册进去会被回放，空壳跑通了就是假绿）。
DRAFT_MARKER_RE = re.compile(r"autobizdevops:draft-script", re.IGNORECASE)


# ── 登录态哨兵 ──────────────────────────────────────────────────────────
#
# **宿主新建的回放上下文与交互面板不是同一份会话** —— 上一轮实测：
# 用户在面板里用带 accesstoken 的链接登录，交互上下文能正常进业务页，
# 但**脚本回放时页面退回 /404「无权限」**。第一条断言（写在页面标题上的
# 弱前置断言）15 秒超时，整批 6 条用例全被堵死。
#
# 所以脚本必须**自己认得出「被重定向到无权限页」**，并把它变成
# ``UnverifiableError``（无法判定 = 环境问题），而不是一条普通断言失败
# （未通过 = 功能问题），更不能让第一条断言超时把整批堵死。
#
# **判定口径**：脚本体里出现「无权限 / 404 / 未登录 / 登录失效」这类标记，
# 且**同一个片段**里抛 ``UnverifiableError``。
LOGIN_WALL_RE = re.compile(
    r"无权限|没有权限|未登录|请先登陆|请先登录|登录失效|登录态失效|"
    r"unauthorized|forbidden|\b404\b",
    re.IGNORECASE)
UNVERIFIABLE_THROW_RE = re.compile(r"throw\s+new\s+UnverifiableError",
                                   re.UNICODE)


# ── 截图取景 ────────────────────────────────────────────────────────────
#
# **上一轮拍到的图只有上半截** —— 客群 Tab 只拍到「存量及增量」，
# 话术区（页面下方）压根没进画面，复核时根本看不到话术区长什么样。
# 根因是截图只拍当前视口（``page.screenshot({path})`` 不带 ``fullPage``），
# 而话术区在页面下半截。
#
# **两条出路，二选一**：
#
# 1. ``fullPage: true`` —— 整页拍；
# 2. 断言改动点**在视口内**（``toBeInViewport()``）—— 证明关键区域真的在画面里。
#
# 只滚动了但没断言「它现在在视口里」，仍然可能拍不到。
FULL_PAGE_RE = re.compile(r"\bfullPage\s*:\s*true\b", re.UNICODE)
IN_VIEWPORT_RE = re.compile(r"\btoBeInViewport\s*\(", re.UNICODE)
#: 断言元素可见（用来把「改动点」和「它在视口里」绑在一起）
VISIBLE_RE = re.compile(r"\btoBeVisible\s*\(", re.UNICODE)


# **回放脚本的全部硬限制** —— 校验不过时**一次性给全**，
# 别让 agent 靠试错一条条摸（「脚本只能修 1 次」试错代价极高）。
SCRIPT_RULES = [
    u"恰好一个 `test(...)` 块；收尾 `});` 独占一行、且是全文最后一个非空行",
    u"头部只保留 `import { test } from \"@playwright/test\";`；Node 能力用动态 `await import(\"node:fs\")`",
    u"`waitForTimeout` / 单动作 `timeout` / `setDefault*Timeout` 只接受纯十进制数字；"
    u"禁数字下划线、变量与表达式；动作 timeout 与默认超时为 1–%d ms，"
    u"`waitForTimeout` 为 0–%d ms"
    % (MAX_ACTION_TIMEOUT_MS, MAX_SLEEP_MS),
    u"禁常量/空条件及无退出路径的无界循环（`while(true)` / `while(1)` / `for(;;)` 等）",
    u"禁 `dispatchEvent` 合成 click；按钮必须用带 `name` 的 `getByRole(\"button\", { name: ... })`",
    u"每条 `run(...)` 用例独立断言真实文本/值/选中态/URL；可见性、隐藏、元素数量只是等待条件",
    u"**截图前必须先等组件渲染完** —— 等待要写在 screenshot **之前**，"
    u"而且失败不能被空的 catch 吞掉（空 catch = 超时后静默继续 = 组件没渲染完也照拍）；"
    u"catch 里要记下「没等到位」或抛 UnverifiableError",
    u"**截图前必须滚动到改动点**（scrollIntoViewIfNeeded / scrollIntoView 之一）—— "
    u"改动在视口外时拍到的全是无关内容",
    u"**打开过日历/下拉/弹窗的，截图前必须确认浮层收起** —— "
    u"断言不可见（toBeHidden）、断言可见浮层数为 0（toHaveCount(0) 配合 :visible）、"
    u"或按 ESC（press(\"Escape\")）；**按 ESC 只是「试一下」**，"
    u"运行时以断言可见浮层数为 0 为准",
    u"必须写 `// cmb-browser-panel-width: 1920`（桌面默认 1920×1080），"
    u"并在 test 块里显式 `await page.setViewportSize({ width: 1920, height: 1080 })`",
    u"断言的期望值不许是占位假数据（test / demo / 示例 / xxx / 待补充…）—— "
    u"能跑不等于验到了东西",
    u"变量行必须是单行字面量：`const 变量_xxx = \"值\"; // 变量-显示名`",
    u"用 `test.step` 必须写 `await test.step(\"名字\", async () => {...})`（行首裸写会被误当包装剥掉）",
    u"通用 locator（button / input / .ant-spin-spinning 等）必须精确限定或明确 .first()/.last()/.nth()，避免 strict mode 多命中",
    u"**日期控件不能直接赋值**（`fill('#date', ...)` / 写 `.value` / 派发 input|change）—— "
    u"antd DatePicker 受控，会回滚成默认值；改成点开日历面板点 `td[title=\"目标日期\"]` 的格子",
    u"**请求体里枚举字段传英文枚举码**（`propType: \"monthDay\"`）—— "
    u"传中文显示串（如「月日均」）后端会静默落成另一个口径，不报错但结果是错的",
    u"**必须有登录态哨兵** —— 脚本要认得出「被重定向到无权限页」（404 / 无权限 / "
    u"未登录），命中就抛 UnverifiableError 记「无法判定」；"
    u"回放上下文与交互面板不是同一份会话，认不出就会把整批用例堵在第一条断言上",
    u"**截图要么整页要么证明改动点在视口里** —— `page.screenshot({ path, fullPage: true })`，"
    u"或断言改动点 `toBeInViewport()`；只拍当前视口会把页面下半截（话术区）漏在画面外",
    u"**滚动了就要断言改动点可见** —— 有 scrollIntoViewIfNeeded / scrollIntoView 就必须有 "
    u"`toBeVisible()`；滚动失败是静默的，断言缺失就等于拍了一张没有改动点的图",
    u"**每条用例都要有自己的页面入参与自己的断言** —— 两条用例的脚本体一模一样，"
    u"或断言的是同一批文本而期望不同，注册时就拦；"
    u"探索阶段查到的不同机构/日期/口径要真的传进脚本，不能只留在探索笔记里",
]


def emit(stream, text):
    """输出。"""
    try:
        stream.write(text)
        stream.flush()
    except Exception:
        pass


def emit_json(payload):
    emit(sys.stdout, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def parse_args(argv):
    parsed = {"feature": "", "project_dir": "", "script": "",
              "library_dir": "", "name": "", "keep": 3}
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--feature" and index + 1 < len(argv):
            parsed["feature"] = argv[index + 1].strip()
            index += 2
            continue
        if token in ("--project-dir", "--project") and index + 1 < len(argv):
            parsed["project_dir"] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--script" and index + 1 < len(argv):
            parsed["script"] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--library-dir" and index + 1 < len(argv):
            parsed["library_dir"] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--name" and index + 1 < len(argv):
            parsed["name"] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--keep" and index + 1 < len(argv):
            try:
                parsed["keep"] = max(1, int(argv[index + 1].strip()))
            except Exception:
                pass
            index += 2
            continue
        index += 1
    return parsed


def resolve_project_dir(args):
    raw = (args.get("project_dir")
           or os.environ.get("PROJECT_DIR")
           or os.environ.get("PLUGIN_WORKSPACE") or "")
    if not raw:
        return None
    if os.path.isabs(raw):
        return os.path.normpath(raw)
    workspace = os.environ.get("PLUGIN_WORKSPACE")
    if not workspace:
        return None
    return os.path.normpath(os.path.join(workspace, raw))


def read_text(path):
    handle = io.open(path, encoding="utf-8")
    try:
        return handle.read()
    finally:
        handle.close()


def write_text(path, text, exclusive=False):
    parent = os.path.dirname(path)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent)
    handle = io.open(path, "x" if exclusive else "w", encoding="utf-8",
                     newline="\n")
    try:
        with handle:
            handle.write(text)
    except Exception:
        if exclusive:
            try:
                os.remove(path)
            except Exception:
                pass
        raise


def strip_line_comment(expression):
    """去掉行尾 ``//`` 注释 —— 只认引号外的（值里可能有 http://）。"""
    quote = ""
    escaped = False
    index = 0
    while index < len(expression):
        char = expression[index]
        if escaped:
            escaped = False
        elif char == "\\" and quote:
            escaped = True
        elif quote:
            if char == quote:
                quote = ""
        elif char in ("'", '"'):
            quote = char
        elif char == "/" and expression[index:index + 2] == "//":
            return expression[:index], expression[index + 2:]
        index += 1
    return expression, ""


def parse_variable_line(line):
    """一行变量声明 → 描述（不是变量行返回 None）。

    宿主要求：``const 变量_xxx = "字面量"; // 变量-显示名``，
    值只能是字符串或字符串数组（执行前按整行替换传参）。
    """
    match = VARIABLE_RE.match(line.strip())
    if not match:
        return None
    identifier = match.group(1)
    expression, comment = strip_line_comment(match.group(2).strip())
    expression = expression.strip().rstrip(";").strip()
    try:
        value = json.loads(expression)
    except Exception:
        raise ValueError(
            "变量 %s 的值不是 JSON 字符串/字符串数组字面量：%s"
            % (identifier, expression[:80]))
    is_array = isinstance(value, list)
    if is_array:
        if not all(isinstance(item, type("")) for item in value):
            raise ValueError("变量 %s 的数组元素必须都是字符串" % identifier)
    elif not isinstance(value, type("")):
        raise ValueError("变量 %s 的值必须是字符串或字符串数组" % identifier)
    display = comment.strip()
    if display.startswith("变量-") or display.startswith("变量_"):
        display = display[3:].strip()
    if not display:
        display = identifier[len("变量_"):].replace("_", "-")
    return {"identifier": identifier, "displayName": display,
            "isArray": is_array, "defaultValue": value}


def mask_comments(text):
    """注释替换为空格，保留字符串与换行，避免注释里的伪代码触发门禁。"""
    output = []
    quote = ""
    escaped = False
    line_comment = False
    block_comment = False
    index = 0
    while index < len(text):
        char = text[index]
        pair = text[index:index + 2]
        if char == "\n":
            output.append(char)
            line_comment = False
            escaped = False
            index += 1
            continue
        if line_comment or block_comment:
            output.append(" ")
            if block_comment and pair == "*/":
                output.append(" ")
                block_comment = False
                index += 2
            else:
                index += 1
            continue
        if escaped:
            output.append(char)
            escaped = False
            index += 1
            continue
        if quote:
            output.append(char)
            if char == "\\":
                escaped = True
            elif char == quote:
                quote = ""
            index += 1
            continue
        if pair == "//":
            output.append("  ")
            line_comment = True
            index += 2
            continue
        if pair == "/*":
            output.append("  ")
            block_comment = True
            index += 2
            continue
        if char in ("'", '"', "`"):
            quote = char
        output.append(char)
        index += 1
    return "".join(output)


def mask_strings(text):
    """字符串内容替换为空格；保留引号外的代码与换行。"""
    output = []
    quote = ""
    escaped = False
    for char in text:
        if quote:
            if escaped:
                output.append(" ")
                escaped = False
            elif char == "\\":
                output.append(" ")
                escaped = True
            elif char == quote:
                output.append(char)
                quote = ""
            else:
                output.append("\n" if char == "\n" else " ")
        elif char in ("'", '"', "`"):
            quote = char
            output.append(char)
        else:
            output.append(char)
    return "".join(output)


def matching_delimiter(text, start, opening="(", closing=")"):
    """从 ``start`` 找配对分隔符，忽略字符串/模板里的分隔符。"""
    if start >= len(text) or text[start] != opening:
        return -1
    depth = 0
    quote = ""
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = ""
            continue
        if char in ("'", '"', "`"):
            quote = char
        elif char == opening:
            depth += 1
        elif char == closing:
            depth -= 1
            if depth == 0:
                return index
    return -1


def iter_calls(text, pattern):
    """Yield ``(match, arguments, open_index, close_index)``，支持跨行与嵌套参数。"""
    for match in pattern.finditer(text):
        opening = text.find("(", match.end() - 1)
        closing = matching_delimiter(text, opening)
        if closing < 0:
            yield match, "", opening, -1
        else:
            yield match, text[opening + 1:closing], opening, closing


def split_top_level(text, delimiter=","):
    """按顶层分隔符拆分，括号/方括号/花括号与字符串内的分隔符不拆。"""
    parts = []
    start = 0
    stack = []
    pairs = {")": "(", "]": "[", "}": "{"}
    quote = ""
    escaped = False
    for index, char in enumerate(text):
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = ""
            continue
        if char in ("'", '"', "`"):
            quote = char
        elif char in "([{":
            stack.append(char)
        elif char in ")]}":
            if stack and stack[-1] == pairs[char]:
                stack.pop()
        elif char == delimiter and not stack:
            parts.append(text[start:index].strip())
            start = index + 1
    parts.append(text[start:].strip())
    return parts


def timeout_expression_after(text, colon_index):
    """取 ``timeout:`` 后到顶层逗号/右花括号/分号之间的完整表达式。"""
    start = colon_index + 1
    stack = []
    pairs = {")": "(", "]": "[", "}": "{"}
    for index in range(start, len(text)):
        char = text[index]
        if char in "([{":
            stack.append(char)
        elif char in ")]}":
            if stack and stack[-1] == pairs[char]:
                stack.pop()
            elif char == "}":
                return text[start:index].strip(), index
        elif char in ",;" and not stack:
            return text[start:index].strip(), index
    return text[start:].strip(), len(text)


def literal_timeout(expression):
    """超时只接受无符号十进制纯数字；下划线、变量、表达式一律拒绝。"""
    return bool(re.match(r"^(?:0|[1-9][0-9]*)$", expression))


def is_unbounded_loop(code, match):
    """识别常量条件、空条件及无 break/return/throw 的 while 循环。"""
    opening = code.find("(", match.end() - 1)
    closing = matching_delimiter(code, opening)
    if closing < 0:
        return False
    header = code[opening + 1:closing].strip()
    keyword = match.group(0).strip().split(None, 1)[0].lower()
    if keyword == "while":
        if UNBOUNDED_CONDITION_RE.match(header):
            return True
        # 条件靠外部变量且循环体没有任何退出路径，静态也无法证明有界。
        body_start = closing + 1
        while body_start < len(code) and code[body_start].isspace():
            body_start += 1
        if body_start < len(code) and code[body_start] == "{":
            body_end = matching_delimiter(code, body_start, "{", "}")
            if body_end > body_start:
                body = code[body_start + 1:body_end]
                return not re.search(r"\b(?:break|return|throw)\b", body)
        return False
    parts = split_top_level(header, ";")
    condition = parts[1].strip() if len(parts) == 3 else ""
    return not condition or bool(UNBOUNDED_CONDITION_RE.match(condition))


def first_string_argument(arguments):
    """第一个参数是不是非空字符串字面量。"""
    parts = split_top_level(arguments)
    if not parts:
        return ""
    value = parts[0].strip()
    match = re.match(r"^(['\"])(.*?)\1$", value, re.DOTALL)
    return match.group(2) if match else ""


def has_option(arguments, name):
    """对象参数里有没有指定选项（只看代码，字符串中的同名不算）。"""
    parts = split_top_level(arguments)
    if len(parts) < 2 or not parts[1].startswith("{"):
        return False
    masked = mask_strings(parts[1])
    return bool(re.search(r"\b%s\s*:" % re.escape(name), masked))


def _date_value_problems(script, readable):
    """日期控件被直接赋值 → 问题列表。

    **两种写法都要拦**：

    - ``page.fill('#date', '2026-11-29')`` —— 直接填；
    - ``evaluate`` 里写 ``el.value = '...'`` 或派发 ``input``/``change``
      —— 受控组件照样回滚。

    放行条件：脚本里有**日历面板**的痕迹（``ant-picker`` / ``td[title=...]``
    / ``getByText('29')`` 之类）—— 说明走的是「点开面板 → 点格子」。
    """
    problems = []
    if CALENDAR_PANEL_RE.search(readable):
        # **已经走了日历面板** —— 同一段里出现 fill 也可能是别的输入框。
        return problems
    for match in DATE_FILL_CALL_RE.finditer(readable):
        prefix = match.group(1) or ""
        if not DATE_SELECTOR_RE.search(prefix):
            continue
        problems.append(
            "第 %d 行直接给日期控件赋值（fill）—— "
            "antd DatePicker 是受控组件，填进去的值会被回滚成默认值"
            "（实测设 2026-11-29 被回滚成 2026-12-02），"
            "查出来的是另一天的数据；改成：点开日历面板 → "
            "点 `td[title=\"目标日期\"]` 的格子 → 断言输入框的值已变"
            % (script.count("\n", 0, match.start()) + 1))
    for match in DIRECT_VALUE_RE.finditer(readable):
        line = script.count("\n", 0, match.start()) + 1
        # **只在日期上下文里拦** —— 别的输入框派发 change 未必有问题。
        window = readable[max(0, match.start() - 200):match.start() + 200]
        if not DATE_SELECTOR_RE.search(window):
            continue
        problems.append(
            "第 %d 行直接写 `.value` 或派发 input/change 来改日期控件的值 —— "
            "受控组件会回滚；改成点开日历面板点目标日期格子" % line)
    return problems


def _enum_value_problems(script, readable):
    """请求体里枚举字段传中文显示串 → 问题列表。

    **为什么这是硬伤**：后端常用
    ``"monthDay".equals(reqVo.getPropType()) ? "月日均" : "时点"``
    这种写法 —— 传了中文「月日均」，条件不匹配，**静默落成「时点」**，
    不报错、结果集换了个口径，页面看起来只是「没数据」。

    **只看请求体**（``data:`` / ``json:`` / ``body:`` / ``payload:`` /
    ``params:`` 这些键后面的对象）—— 页面文本与断言里出现中文是正常的，
    不该被这条规则误伤。
    """
    problems = []
    for match in REQUEST_PAYLOAD_RE.finditer(readable):
        opening = readable.find("{", match.end() - 1)
        if opening < 0:
            continue
        closing = matching_delimiter(readable, opening, "{", "}")
        if closing < 0:
            continue
        body = readable[opening + 1:closing]
        offset = opening + 1
        for field in BODY_FIELD_RE.finditer(body):
            key = field.group("key")
            value = field.group("value")
            if not key or not value:
                continue
            if not ENUM_FIELD_NAME_RE.search(key):
                continue
            if not CJK_STRING_RE.search(value):
                continue
            problems.append(
                "第 %d 行请求体里 `%s` 传了中文「%s」—— 枚举字段要传**英文枚举码**"
                "（如 propType 传 \"monthDay\" 或 \"time\"，不是「月日均」）；"
                "后端往往把非枚举值静默落成另一个口径，不报错但结果是错的"
                % (script.count("\n", 0, offset + field.start()) + 1, key, value))
    return problems


def has_strong_assertion(callback):
    """业务断言必须验真实文本/值/选中态/URL；可见性或数量只算等待条件。"""
    if STRONG_ASSERTION_RE.search(callback):
        return True
    # 文档允许从响应字段做条件判断；必须抛普通 Error，不能吞掉失败。
    return bool(re.search(
        r"\bif\s*\([^)]*\)\s*\{?\s*throw\s+new\s+(?:Error|TypeError)\s*\(",
        callback))


def _viewport_size(code):
    """``page.setViewportSize({ width: N, height: M })`` → ``(N, M)``。

    认不出就返回 ``(0, 0)`` —— **认不出不等于合规**，由调用方点名。
    """
    for match, arguments, _opening, _closing in iter_calls(code, SET_VIEWPORT_RE):
        width = re.search(r"\bwidth\s*:\s*(\d+)", arguments)
        height = re.search(r"\bheight\s*:\s*(\d+)", arguments)
        if width and height:
            return (int(width.group(1)), int(height.group(1)))
    return (0, 0)


def _placeholder_value(value):
    """这个值是不是占位假数据 → 是就返回它本身，不是返回空串。"""
    if isinstance(value, list):
        for item in value:
            found = _placeholder_value(item)
            if found:
                return found
        return ""
    if not isinstance(value, type(u"")):
        return ""
    text = value.strip()
    if not text:
        return ""
    if text.lower() in PLACEHOLDER_LITERALS:
        return text
    return ""


def _placeholder_assertions(code):
    """找出「期望值是占位假数据」的断言 → ``[(行号, 期望值)]``。

    **能跑不等于验到了东西** —— ``toContainText("test")`` 这种断言看着
    齐全，实际对任何页面都成立，等于没验。这里把常见的占位值挑出来。
    """
    found = []
    for match in ASSERT_VALUE_RE.finditer(code):
        arguments = code[match.end():match.end() + 200]
        depth = 0
        end = len(arguments)
        for index, char in enumerate(arguments):
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0:
                    end = index
                    break
        arguments = arguments[:end]
        for literal in re.finditer(r"(['\"`])([^'\"`]{1,80})\1", arguments):
            value = literal.group(2).strip()
            if not value:
                continue
            if value.lower() in PLACEHOLDER_LITERALS:
                found.append((match.start(), value))
                break
    return found


def _run_helper_body(readable):
    """共享的 ``run`` 包装函数体 → 文本（认不出返回空串）。

    **模板里截图与「等加载 / 滚到改动点」都在这个 helper 里** ——
    所以它既是被检查的对象，也是每条用例的公共前置。
    """
    match = re.search(r"\bconst\s+run\s*=\s*async\b", readable, re.UNICODE)
    if not match:
        return ""
    opening = readable.find("{", match.end())
    if opening < 0:
        return ""
    masked = mask_strings(readable)
    closing = matching_delimiter(masked, opening, "{", "}")
    if closing < 0:
        return ""
    return readable[opening + 1:closing]


def _case_bodies(readable):
    """每条 ``run(...)`` 用例的回调体 → ``[(用例名, 行号, 体)]``。"""
    results = []
    for match, arguments, _opening, _closing in iter_calls(readable, re.compile(
            r"\brun\s*\(", re.UNICODE)):
        case_name = first_string_argument(arguments)
        if not case_name:
            continue  # run 包装函数自身的声明不是用例。
        arrow = arguments.find("=>")
        if arrow < 0:
            continue
        callback = arguments[arrow + 2:]
        masked_callback = mask_strings(callback)
        body_start = callback.find("{")
        if body_start >= 0:
            body_end = matching_delimiter(masked_callback, body_start, "{", "}")
            callback = callback[body_start + 1:body_end] if body_end >= 0 else callback
        results.append((case_name, readable.count("\n", 0, match.start()) + 1,
                        mask_comments(callback)))
    return results


def _helper_bodies(readable):
    """脚本里自定义的 ``const xxx = async (...) => {...}`` → ``{名字: 函数体}``。

    **为什么回溯函数体** —— 模板把「等加载 / 滚到改动点」封成了
    ``waitDataReady()`` / ``scrollToFocus()`` 两个 helper；
    截图前只写了 helper 的**调用**，不看函数体就认不出来。
    """
    bodies = {}
    masked = mask_strings(readable)
    for match in re.finditer(r"\bconst\s+([A-Za-z_][A-Za-z0-9_]*)\s*=\s*"
                             r"(?:async\s*)?\([^)]*\)\s*=>\s*\{",
                             readable, re.UNICODE):
        name = match.group(1)
        opening = readable.find("{", match.end() - 1)
        if opening < 0:
            continue
        closing = matching_delimiter(masked, opening, "{", "}")
        if closing < 0:
            continue
        bodies[name] = readable[opening + 1:closing]
    return bodies


def _has_action(text, bodies, pattern):
    """文本里有没有这个动作 —— **顺带看它调用的 helper 体内有没有**。

    模板把「等加载」封成 ``waitDataReady()``、把「滚动」封成
    ``scrollToFocus()``；截图前只写了 helper 的**调用**，
    不回溯函数体就认不出来。

    **认不出来的 helper 调用不算数**（不猜），但**函数体里认得出来就算**。
    """
    if pattern.search(text):
        return True
    for name, body in bodies.items():
        if not re.search(r"\b%s\s*\(" % re.escape(name), text):
            continue
        if pattern.search(body):
            return True
    return False


# ── 截图时机：顺序 / 吞异常 / 浮层 ──────────────────────────────────────
#
# **上一轮的门禁只问「有没有一个 wait」** —— 于是下面四种写法全部放行：
#
# - ``try { await waitForLoadState(...) } catch (e) {}`` —— 超时被吞，照拍；
# - 等一个毫不相干的选择器；
# - 截图排在等加载**之前**；
# - 日历面板开着直接拍。
#
# 这轮改成判**三件具体的事**。判的是**写法**（插件没有视觉能力，
# 画面对不对只能在运行时留凭据），但这三条写法正是「组件没完成就截图」
# 的成因。


def _try_block_bodies(readable):
    """所有 ``try { ... }`` 块 → ``[(块内容, 起始行号, 块结束位置)]``。

    **带上块结束位置** —— 判「失败被吞」时要找**属于这个 try** 的
    catch，而不是脚本里随便哪个 catch。
    """
    masked = mask_strings(readable)
    results = []
    for match in TRY_BLOCK_RE.finditer(masked):
        opening = masked.find("{", match.end() - 1)
        if opening < 0:
            continue
        closing = matching_delimiter(masked, opening, "{", "}")
        if closing < 0:
            continue
        results.append((readable[opening + 1:closing],
                        readable.count("\n", 0, opening) + 1,
                        closing))
    return results


def _catch_after(readable, position):
    """``position`` 之后的 ``catch`` 子句 → ``(catch 块文本, 行号)``。

    **行号为 0 表示没有 catch** —— 空 catch 的块文本也是空串，
    靠行号区分「没有 catch」与「有空 catch」。
    """
    masked = mask_strings(readable)
    match = CATCH_CLAUSE_RE.search(masked, position)
    if not match:
        return "", 0
    opening = masked.find("{", match.end() - 1)
    if opening < 0:
        return "", 0
    closing = matching_delimiter(masked, opening, "{", "}")
    if closing < 0:
        return "", 0
    return readable[opening + 1:closing], readable.count("\n", 0, opening) + 1


def _swallows_failure(text):
    """这段 catch 体是不是把失败**静默吞掉**了。

    **吞掉的两种形态**：

    - 空 catch —— ``catch (e) {}``，失败了什么都不说；
    - catch 体里只有注释 —— 跟空 catch 一样。

    **catch 体里有动作的不算吞** —— 比如 ``catch (e) { throw new
    UnverifiableError(...) }``（把失败转成「无法判定」并记原因），
    或者 ``catch (e) { ready = false; }``（记下没等到位）。
    """
    stripped = mask_comments(mask_strings(text)).strip()
    return stripped in ("",)


def _fragment_waits(fragment):
    """片段里每个等待动作 → ``[(起始, 结束, 失败是否被空 catch 吞掉)]``。

    **「最内层的 try 说了算」** —— 等待被套在多层 try 里时，
    真正决定成败的是最里面那层。
    """
    masked = mask_strings(fragment)
    ranges = []
    for match in TRY_BLOCK_RE.finditer(masked):
        opening = masked.find("{", match.end() - 1)
        if opening < 0:
            continue
        closing = matching_delimiter(masked, opening, "{", "}")
        if closing < 0:
            continue
        catch_body, catch_line = _catch_after(fragment, closing)
        swallowed = bool(catch_line) and _swallows_failure(catch_body)
        ranges.append((opening, closing, swallowed))
    sites = []
    for match in READY_WAIT_RE.finditer(masked):
        start, end = match.start(), match.end()
        swallowed = False
        for opening, closing, inner_swallowed in ranges:
            if opening < start and end <= closing:
                swallowed = inner_swallowed  # 内层覆盖外层
        sites.append((start, end, swallowed))
    return sites


def _called_helpers(fragment, helper_names):
    """片段里调用了哪些 helper → 名字集合。"""
    called = set()
    for name in helper_names:
        if re.search(r"\b%s\s*\(" % re.escape(name), fragment):
            called.add(name)
    return called


def _helper_has_gating_wait(name, helper_bodies, seen=None):
    """这个 helper 体内有没有「失败不被吞」的等待（顺带回溯它调的 helper）。"""
    seen = seen if seen is not None else set()
    if name in seen:
        return False
    seen.add(name)
    body = helper_bodies.get(name) or ""
    for _start, _end, swallowed in _fragment_waits(body):
        if not swallowed:
            return True
    for called in _called_helpers(body, helper_bodies.keys()):
        if _helper_has_gating_wait(called, helper_bodies, seen):
            return True
    return False


def _shot_readiness_problems(readable, bodies):
    """截图前有没有一个**失败不被吞**的「等到位」动作 → 问题列表。

    **这一条规则同时管住三件事** —— 因为它们其实是同一个病：
    截图发生时，没人在保证「组件已经渲染完」。

    1. **顺序** —— 等待写在截图之后，等于没等；
    2. **失败被吞** —— ``try { await waitForLoadState(...) } catch (e) {}``
            看着在等加载，实际超时后静默继续；
    3. **压根没有** —— 截图前一个等待都没有。

    **判定口径**：截图前必须存在至少一个**失败不会被吞掉**的等待。
    「参考性等待」（比如 ``networkidle``，长轮询页面永远等不到）
    可以被吞 —— 但**它不能是唯一的那一个**。

    **执行顺序不等于文本顺序** —— 模板把截图放在共享的 ``run`` helper 里，
    而用例体（``fn``）是在截图**之前**执行的。所以用例体里的等待
    也算数。
    """
    problems = []
    helper_bodies = dict(bodies)
    run_body = _run_helper_body(readable)
    case_bodies = [body for _name, _line, body in _case_bodies(readable)]

    # **截图在哪个片段里** —— 优先看共享的 run helper（模板的形状）。
    fragments = []
    if run_body:
        fragments.append(run_body)
    for body in case_bodies:
        if body not in fragments:
            fragments.append(body)

    reported = set()
    for fragment in fragments:
        masked = mask_strings(fragment)
        shots = list(SCREENSHOT_RE.finditer(masked))
        if not shots:
            continue
        shot = shots[0]
        # **片段内、截图之前的等待**。
        before = fragment[:shot.start()]
        sites = _fragment_waits(fragment)
        direct_before = [(s, e, sw) for (s, e, sw) in sites if s < shot.start()]
        gating_direct = [item for item in direct_before if not item[2]]
        # **片段内截图之前调用的 helper 里的等待**。
        called = _called_helpers(before, helper_bodies.keys())
        gating_helper = any(_helper_has_gating_wait(name, helper_bodies)
                            for name in called)
        # **用例体里的等待** —— 用例体在截图之前执行。
        gating_case = False
        for body in case_bodies:
            for _s, _e, swallowed in _fragment_waits(body):
                if not swallowed:
                    gating_case = True
                    break
            if gating_case:
                break
        if gating_direct or gating_helper or gating_case:
            continue
        # **没通过 —— 说出到底是哪种病**。
        if direct_before:
            message = (u"截图前的「等数据加载完成」失败被空的 catch 吞掉了 —— "
                       u"超时后脚本会静默继续，组件还没渲染完就截图；"
                       u"改成 catch 里记下「没等到位」（如 ready = false），"
                       u"或抛 UnverifiableError 把它变成「无法判定」")
        elif called:
            message = (u"截图前调用的等待函数把「等数据加载完成」的失败吞掉了 —— "
                       u"组件还没渲染完就截图；"
                       u"改成 catch 里记下「没等到位」，"
                       u"或抛 UnverifiableError 把它变成「无法判定」")
        else:
            message = (u"截图排在「等数据加载完成」之前 —— 拍到的是还没加载完的画面；"
                       u"把等加载的等待移到 screenshot 之前")
        if message not in reported:
            reported.add(message)
            problems.append(message)
    return problems


def _overlay_problems(readable):
    """打开过浮层（日历/下拉/弹窗）却没确认它收起 → 问题列表。

    **只在脚本里出现过浮层痕迹时才要求** —— 没开过浮层的脚本
    不该被这条规则误伤。

    **放行的三种写法**：

    - 断言浮层不可见 —— ``toBeHidden()``；
    - 断言可见浮层数为 0 —— ``toHaveCount(0)``（配合 ``:visible``）；
    - 按 ESC 收起 —— ``press("Escape")``。

    **按 ESC 只是「试一下」** —— 实测有页面按一下就收起，也有收不掉的
    （antd 日历面板的收起时机不固定）。所以**这条门禁放行 ESC 不等于
    ESC 算收掉了** —— 运行时以「断言可见浮层数为 0」为准，
    收不掉要抛 ``UnverifiableError``（见模板里的 ``closeOverlays()``）。

    **为什么这条规则不是多余**：antd 点日期格子时，**点到了禁用格
    （未来日期）面板不会关** —— 拍出来的图就是日历面板压着主体。
    显式确认「面板没了」，顺带证明那次点击真的选中了。
    """
    problems = []
    if not OVERLAY_SELECTOR_RE.search(readable):
        return problems
    masked = mask_strings(readable)
    shots = list(SCREENSHOT_RE.finditer(masked))
    if not shots:
        return problems
    # **只看第一条截图之前** —— 浮层要在拍之前就收起。
    head = readable[:shots[0].start()]
    closed = (OVERLAY_HIDDEN_RE.search(head)
              or OVERLAY_ESCAPE_RE.search(head)
              or (OVERLAY_GONE_COUNT_RE.search(head)
                  and OVERLAY_VISIBLE_RE.search(head)))
    if closed:
        return problems
    problems.append(
        "脚本打开过日历/下拉/弹窗这类浮层，截图前却没有确认它已收起 —— "
        "浮层会盖住主体，拍到的图看不清业务内容；"
        "截图前加一条：断言浮层不可见（toBeHidden）、"
        "断言可见浮层数为 0（toHaveCount(0) 配合 :visible），"
        "或按 ESC 收起（press(\"Escape\")）")
    return problems


def _login_sentinel_problems(readable):
    """**脚本必须认得出「被重定向到无权限页」** —— 问题列表。

    ## 为什么这条要静态拦

    **宿主新建的回放上下文与交互面板不是同一份会话。** 上一轮实测：
    用户在面板里用带 ``accesstoken`` 的链接登录，交互上下文能正常进
    ``/CLDD/BranchIndexAna``；但**脚本回放时页面退回 ``/404``「无权限」**。
    脚本第一条断言（写在页面标题「中台导航」上的**弱前置断言**）
    15 秒超时 ``element(s) not found``，**整批 6 条用例全被堵死**。

    认不出这一页，脚本就会把「环境没登录」当成「功能坏了」，
    或者干脆卡在第一条断言上把整批拖死。

    ## 判定口径

    **同一个片段**里既要出现「无权限 / 404 / 未登录 / 登录失效」这类标记，
    又要抛 ``UnverifiableError``（把它变成「无法判定」而不是「未通过」）。

    **片段 = 共享 helper 体 + 每条用例体** —— 哨兵写在共享 helper 里
    （模板的 ``assertLoginState()``）也算数。
    """
    problems = []
    bodies = _helper_bodies(readable)
    fragments = []
    run_body = _run_helper_body(readable)
    if run_body:
        fragments.append(run_body)
    # **自定义 helper 体也要算片段** —— 哨兵通常写在
    # ``const assertLoginState = async () => {...}`` 里，不在 run 里。
    for _name, body in bodies.items():
        if body not in fragments:
            fragments.append(body)
    for _name, _line, body in _case_bodies(readable):
        if body not in fragments:
            fragments.append(body)
    if not fragments:
        return problems
    guarded = False
    for fragment in fragments:
        if not LOGIN_WALL_RE.search(fragment):
            continue
        if UNVERIFIABLE_THROW_RE.search(fragment):
            guarded = True
            break
    if guarded:
        return problems
    # **完全没提登录态** —— 明确点名要写哨兵。
    if not any(LOGIN_WALL_RE.search(fragment) for fragment in fragments):
        problems.append(
            "脚本里没有**登录态哨兵** —— 回放上下文与交互面板不是同一份会话，"
            "页面可能被重定向到无权限页（404 / 「无权限」/「未登录」）。"
            "认不出这一页，脚本会把环境问题当成功能失败，"
            "或者卡在第一条断言上把整批用例全堵死。"
            "加一个哨兵：命中无权限页就 `throw new UnverifiableError(...)`，"
            "把它记成「无法判定」而不是「未通过」")
        return problems
    # **提到了登录态，但没抛 UnverifiableError** —— 判成「未通过」是误判。
    problems.append(
        "脚本提到了「无权限 / 未登录 / 404」，但那条路径**没有抛 "
        "UnverifiableError** —— 环境问题被记成「未通过」等于误判功能坏了；"
        "命中登录态失效时改抛 `throw new UnverifiableError(...)`")
    return problems


def _shot_framing_problems(readable, bodies, no_scroll_cases=None):
    """**截图要么整页，要么证明改动点在视口里** —— 问题列表。

    ## 为什么这条要静态拦

    **上一轮拍到的图只有上半截** —— 客群 Tab 只拍到「存量及增量」，
    财富中收只拍到「看产品 / 看管户渠道」，**页面下半截（话术区、
    资金流、资金流详情）压根没进画面**。复核时看不到话术区究竟在哪里。

    根因是截图只拍当前视口（``page.screenshot({ path })`` 不带 ``fullPage``），
    而改动点在页面下方。**现有规则只查「有没有滚动动作」** ——
    滚动了不等于改动点在画面里。

    ## 判定口径

    脚本里有 ``fullPage: true`` **或** ``toBeInViewport()`` 就算满足。
    两者都没有 → 点名。
    """
    problems = []
    if not SCREENSHOT_RE.search(readable):
        return problems
    if FULL_PAGE_RE.search(readable):
        return problems
    if IN_VIEWPORT_RE.search(readable):
        return problems
    problems.append(
        "截图只拍当前视口 —— 上一轮就是这么把页面下半截（话术区、资金流详情）"
        "漏在画面外的，复核时根本看不到那些内容在哪。"
        "两条出路二选一："
        "`await page.screenshot({ path: ..., fullPage: true })` 整页拍，"
        "或断言改动点确实在视口里（`await expect(target).toBeInViewport()`）")
    return problems


def _focus_visibility_problems(readable, bodies, no_scroll_cases=None):
    """**滚动到改动点之后要断言它真的可见** —— 问题列表。

    **为什么** —— ``scrollIntoViewIfNeeded()`` 找不到目标时会静默失败
    （模板里那个 helper 把异常吞了），于是脚本照样拍一张**没有改动点**的图，
    ``readyEvidence.focusReached`` 却写成 ``true``。图看着正常，读的人看不出来。

    **判定口径**：脚本里有 ``scrollIntoViewIfNeeded`` / ``scrollIntoView``，
    却没有 ``toBeVisible`` —— 点名（改成断言改动点可见后再拍）。
    """
    problems = []
    if not SCROLL_RE.search(readable):
        return problems
    if VISIBLE_RE.search(readable):
        return problems
    problems.append(
        "脚本滚动了页面却**没有断言改动点可见** —— "
        "`scrollIntoViewIfNeeded()` 找不到目标时会静默失败，"
        "拍出来的图里根本没有改动点，而 readyEvidence.focusReached 仍写着 true。"
        "滚动之后补一条 `await expect(page.getByText(focus)).toBeVisible()` 再拍")
    return problems


def _shot_problems(readable, no_scroll_cases=None):
    """截图前的两个动作 —— 等数据加载完、滚动到改动点。

    **为什么静态拦**：这两个坑拍出来的图都「看着正常」——
    空列表图、没拍到改动的图，读起来都像功能坏了。
    等到看图才发现，代价是整轮重跑。

    **按「每条用例」判定，不按截图行** —— 模板里截图在共享的 ``run``
    helper 里，而「等加载 / 滚到改动点」可能在 helper 里、也可能在
    每条用例体里。**任一处提供就算这条用例满足**。

    **``no_scroll_cases`` 是「清单里没写 focus 的用例名」** ——
    纯接口契约用例（``dataIndependent``）页面上本来就没有改动点，
    没有可滚的地方，**逼它滚动只会滚到不相干的地方**。
    """
    problems = []
    bodies = _helper_bodies(readable)
    helper = _run_helper_body(readable)
    helper_ready = _has_action(helper, bodies, READY_WAIT_RE)
    helper_scroll = _has_action(helper, bodies, SCROLL_RE)
    skip_scroll = set(no_scroll_cases or [])
    for case_name, line, body in _case_bodies(readable):
        if not (helper_ready or _has_action(body, bodies, READY_WAIT_RE)):
            problems.append(
                "第 %d 行用例「%s」截图前没有「等数据加载完」的动作 —— "
                "骨架屏/转圈还在时拍到的是空列表图；"
                "截图前先 waitForLoadState(\"networkidle\")、等骨架屏隐藏，"
                "或等表格行数出现（toHaveCount）" % (line, case_name))
        if case_name in skip_scroll:
            # **清单里就没写 focus** —— 没有改动点可滚，不要求滚动动作。
            continue
        if not (helper_scroll or _has_action(body, bodies, SCROLL_RE)):
            problems.append(
                "第 %d 行用例「%s」截图前没有「滚动到改动点」的动作 —— "
                "改动在视口外时拍到的全是无关内容；"
                "截图前先 scrollIntoViewIfNeeded() 滚到改动那一处" % (line, case_name))
    # **截图时机** —— 截图前必须有一个失败不被吞的等待。
    problems.extend(_shot_readiness_problems(readable, bodies))
    # **浮层** —— 打开过浮层就得确认它收起。
    problems.extend(_overlay_problems(readable))
    return problems


def validate_script(script, no_scroll_cases=None):
    """静态校验脚本形状与回放安全 → (变量列表, 问题列表)。

    宿主执行前会剥掉 import 行与 test 包装（第一个 ``test(`` 行到
    **全文最后一个** ``});`` 行）—— 形状不对会剥错，这里先拦住。
    回放没有总超时，长睡眠 / 无界循环 / 超长 timeout 会让整轮卡住，一起拦。

    **草稿一律拒绝** —— 准备阶段生成的草稿（选择器与断言还是 ``TODO``）
    注册进去会被回放，**空壳跑通了就是假绿** —— 比没有脚本更危险
    （没有脚本会被前置检查点名，草稿却把报警关掉了）。

    ``no_scroll_cases`` —— 清单里没写 focus 的用例名。纯接口契约用例
    页面上没有改动点，没有可滚的地方，**不要求滚动动作**。
    """
    problems = []
    lines = script.splitlines()
    if DRAFT_MARKER_RE.search(script):
        problems.append(
            "这是**草稿**（%s）—— 选择器与断言还没填。"
            "探索完补齐后写到 review/browser-script.spec.ts 再注册。"
            "草稿注册进去会被回放，空壳跑通了就是假绿。"
            % DRAFT_MARKER_RE.pattern)
    starts = [i for i, line in enumerate(lines) if TEST_START_RE.match(line)]
    ends = [i for i, line in enumerate(lines) if TEST_END_RE.match(line)]
    if len(starts) != 1:
        problems.append("必须恰好一个 test 块（现在 %d 个）—— "
                        "宿主剥壳只认单个 test 包装" % len(starts))
    non_empty = [i for i, line in enumerate(lines) if line.strip()]
    if not ends or not non_empty or ends[-1] != non_empty[-1]:
        problems.append("test 块的收尾 `});` 必须独占一行、且是全文最后一个非空行"
                        "（写结果 JSON 的代码要放在 test 块内部）")
    if starts and ends and ends[-1] < starts[0]:
        problems.append("收尾 `});` 出现在 test 块开始之前")
    for i, line in enumerate(lines):
        if BARE_TEST_STEP_RE.match(line):
            problems.append("第 %d 行裸写了 `test.step(` —— 要写 "
                            "`await test.step(`（行首 test( 会被宿主误剥）"
                            % (i + 1))
    if not PANEL_WIDTH_RE.search(script):
        problems.append("缺屏幕宽度元数据 `// cmb-browser-panel-width: 1920`")
    else:
        width = PANEL_WIDTH_RE.search(script).group(1)
        if width != str(VIEWPORT_WIDTH) and not PANEL_WIDTH_REASON_RE.search(script):
            # **宽度不对要么改，要么写明为什么** —— 窄视口会把页面挤成移动
            # 布局，测出来的布局与用户工位上的不是一回事。
            problems.append(
                "屏幕宽度元数据写的是 %s，但桌面默认是 %d —— 改宽度，或补一行 "
                "`// cmb-browser-panel-width-reason: <为什么这个项目要这个宽度>`"
                % (width, VIEWPORT_WIDTH))
    if not SET_VIEWPORT_RE.search(mask_comments(script)):
        problems.append(
            "test 块里没有 `page.setViewportSize(...)` —— 面板宽度元数据只管宽度，"
            "页面视口高度没人管；补 `await page.setViewportSize({ width: %d, height: %d })`"
            % (VIEWPORT_WIDTH, VIEWPORT_HEIGHT))
    else:
        viewport = _viewport_size(mask_comments(script))
        if viewport != (VIEWPORT_WIDTH, VIEWPORT_HEIGHT) \
                and not PANEL_WIDTH_REASON_RE.search(script):
            problems.append(
                "页面视口是 %s，桌面默认是 %d×%d —— 改视口，或补一行 "
                "`// cmb-browser-panel-width-reason: <为什么这个项目要这个尺寸>`"
                % ("×".join(str(item) for item in viewport),
                   VIEWPORT_WIDTH, VIEWPORT_HEIGHT))
    if not re.search(
            r"^\s*import\s*\{\s*test\s*\}\s*from\s*(['\"])@playwright/test\1\s*;?\s*$",
            script, re.MULTILINE):
        problems.append("缺 Playwright 的 `import { test } from \"@playwright/test\";`")
    for match in STATIC_IMPORT_RE.finditer(mask_comments(script)):
        line = script.count("\n", 0, match.start()) + 1
        # **从真正的 ``import`` 关键字开始切** —— ``STATIC_IMPORT_RE`` 的
        # ``^\s*`` 会把上一行的换行也吃掉，从 match.start() 切会切到空串，
        # 于是合法的 Playwright import 被误判成「其他静态 import」。
        keyword = script.find("import", match.start())
        if keyword < 0:
            keyword = match.start()
        end = script.find("\n", keyword)
        declaration = script[keyword:end if end >= 0 else len(script)]
        if not re.match(
                r"^\s*import\s*\{\s*test\s*\}\s*from\s*(['\"])@playwright/test\1\s*;?\s*$",
                declaration):
            problems.append("第 %d 行有其他静态 import —— 只保留 Playwright test；"
                            "Node 能力用动态 `await import(...)`" % line)

    # **回放期没有总超时** —— 会挂住脚本的写法在注册阶段就拦下。
    # 校验跨行代码，但屏蔽注释与字符串，避免文案/URL 误报。
    readable = mask_comments(script)
    code = mask_strings(readable)

    def line_of(index):
        return script.count("\n", 0, index) + 1

    for match in TIMEOUT_OPTION_RE.finditer(code):
        expression, _end = timeout_expression_after(code, match.end() - 1)
        line = line_of(match.start())
        if not literal_timeout(expression):
            problems.append(
                "第 %d 行 `timeout` 必须是纯十进制数字，不能是数字下划线、变量或表达式：%s"
                % (line, expression[:80] or "（缺失）"))
        else:
            value = int(expression)
            if value < 1 or value > MAX_ACTION_TIMEOUT_MS:
                problems.append(
                    "第 %d 行 `timeout: %d` 必须为 1–%dms（0 会禁用超时）—— "
                    "宿主回放没有总超时"
                    % (line, value, MAX_ACTION_TIMEOUT_MS))

    for match, arguments, _opening, _closing in iter_calls(code, LONG_SLEEP_RE):
        expression = arguments.strip()
        line = line_of(match.start())
        if not literal_timeout(expression):
            problems.append(
                "第 %d 行 `waitForTimeout` 必须是一个纯十进制数字，"
                "不能是数字下划线、变量或表达式：%s"
                % (line, expression[:80] or "（缺失）"))
        elif int(expression) > MAX_SLEEP_MS:
            problems.append(
                "第 %d 行 `waitForTimeout(%s)` 超过 %dms —— 长睡眠会让回放卡住，"
                "改用 `expect` / `waitFor...` 等条件等待"
                % (line, expression, MAX_SLEEP_MS))

    for match, arguments, _opening, _closing in iter_calls(code, DEFAULT_TIMEOUT_RE):
        expression = arguments.strip()
        line = line_of(match.start())
        if not literal_timeout(expression):
            problems.append(
                "第 %d 行 `setDefault*Timeout` 必须显式传纯十进制数字，"
                "不能省略、使用数字下划线、变量或表达式：%s"
                % (line, expression[:80] or "（缺失）"))
        else:
            value = int(expression)
            if value < 1 or value > MAX_ACTION_TIMEOUT_MS:
                problems.append(
                    "第 %d 行 `setDefault*Timeout(%d)` 必须为 1–%dms"
                    % (line, value, MAX_ACTION_TIMEOUT_MS))

    for match in INFINITE_LOOP_RE.finditer(code):
        if is_unbounded_loop(code, match):
            problems.append(
                "第 %d 行写了无界循环（常量/空条件，或 while 循环体无退出路径）—— "
                "回放没有总超时，会卡住；改成有界循环" % line_of(match.start()))

    for match, arguments, _opening, _closing in iter_calls(readable, DISPATCH_EVENT_RE):
        if re.search(r"\bclick\b", arguments, re.IGNORECASE):
            problems.append(
                "第 %d 行用 `dispatchEvent` 合成 click —— 绕过可操作性检查，"
                "改用带 name 的 getByRole / 真实坐标点击"
                % line_of(match.start()))

    for match, arguments, _opening, _closing in iter_calls(readable, ROLE_CALL_RE):
        role = first_string_argument(arguments).strip().lower()
        if role != "button":
            continue
        parts = split_top_level(arguments)
        options = parts[1] if len(parts) > 1 else ""
        empty_name = re.search(r"\bname\s*:\s*(['\"`])\s*\1", options)
        if not has_option(arguments, "name") or empty_name:
            problems.append(
                "第 %d 行 `getByRole(\"button\")` 缺少非空 `name` —— "
                "必须精确到业务按钮，不能盲点所有 button"
                % line_of(match.start()))

    # **弱断言不能伪装成通过** —— 每个 run 用例独立验真实文本/值/状态。
    for match in AMBIGUOUS_LOCATOR_RE.finditer(readable):
        selector = match.group(2).strip()
        suffix = match.group(3)
        line = line_of(match.start())
        scoped = re.search(r"\.(?:locator|getByRole|getByLabel|getByText)\s*\(",
                           readable[:match.start()])
        if selector in AMBIGUOUS_SELECTORS and not scoped \
                and not re.search(r"^\s*\.(?:first|last|nth)\s*\(", suffix):
            problems.append(
                "第 %d 行 locator('%s') 可能多命中，回放会触发 strict mode —— "
                "改成 getByRole/getByLabel 精确限定，或明确 .first()/.last()/.nth()"
                % (line, selector))

    for match, arguments, _opening, _closing in iter_calls(readable, re.compile(
            r"\brun\s*\(", re.UNICODE)):
        case_name = first_string_argument(arguments)
        if not case_name:
            continue  # run 包装函数自身的声明不是用例。
        arrow = arguments.find("=>")
        if arrow < 0:
            continue
        callback = arguments[arrow + 2:]
        masked_callback = mask_strings(callback)
        body_start = callback.find("{")
        if body_start >= 0:
            body_end = matching_delimiter(masked_callback, body_start, "{", "}")
            callback = callback[body_start + 1:body_end] if body_end >= 0 else callback
        masked_callback = mask_strings(mask_comments(callback))
        if "UnverifiableError" not in masked_callback \
                and not has_strong_assertion(masked_callback):
            problems.append(
                "第 %d 行用例「%s」缺少业务断言或只有弱断言 —— "
                "toBeVisible/toBeHidden/toHaveCount 只能等待，不能证明业务通过；"
                "请断言真实文本、字段值、选中态或 URL"
                % (line_of(match.start()), case_name))
        # **占位假数据**：断言写的是 test / 示例 / xxx 这种值，等于没验。
        # 这里用**保留字符串**的版本（``masked_callback`` 把字符串内容洗成
        # 空格了，占位值就认不出来）。
        for offset, value in _placeholder_assertions(mask_comments(callback)):
            problems.append(
                "第 %d 行用例「%s」的断言期望值是占位假数据「%s」 —— "
                "能跑不等于验到了东西；换成这条用例真实业务文本、字段值或状态"
                % (line_of(match.start() + offset), case_name, value))

    problems.extend(_shot_problems(readable, no_scroll_cases))
    problems.extend(_login_sentinel_problems(readable))
    problems.extend(_shot_framing_problems(readable, None, no_scroll_cases))
    problems.extend(_focus_visibility_problems(readable, None, no_scroll_cases))
    problems.extend(_date_value_problems(script, readable))
    problems.extend(_enum_value_problems(script, readable))

    variables = []
    seen = set()
    for i, line in enumerate(lines):
        stripped = line.strip()
        if not stripped.startswith("const 变量_"):
            continue
        try:
            variable = parse_variable_line(stripped)
        except ValueError as error:
            problems.append("第 %d 行：%s" % (i + 1, error))
            continue
        if variable is None:
            problems.append("第 %d 行变量声明不是单行字面量格式" % (i + 1))
            continue
        if variable["identifier"] in seen:
            problems.append("变量 %s 重复声明" % variable["identifier"])
            continue
        # **变量值也是假数据 → 整条用例等于没验** —— 变量是要回放时传进去
        # 的真实业务输入（搜索词、单号…），占位值传进去照样什么都验不到。
        placeholder = _placeholder_value(variable.get("defaultValue"))
        if placeholder:
            problems.append(
                "第 %d 行变量 %s 的值是占位假数据「%s」 —— "
                "变量是回放时传入的真实业务输入，占位值传进去照样验不到东西"
                % (i + 1, variable["identifier"], placeholder))
            continue
        seen.add(variable["identifier"])
        variables.append(variable)
    return variables, problems


def read_index(library_dir):
    """读宿主脚本库索引 —— 缺失按空表，损坏报错（绝不覆盖）。"""
    path = os.path.join(library_dir, INDEX_NAME)
    if not os.path.isfile(path):
        return {"version": 1, "entries": []}
    try:
        payload = json.loads(read_text(path))
    except Exception as error:
        raise ValueError("宿主脚本库索引损坏（%s）：%s —— 不覆盖，"
                         "请人工检查或改用逐步模式" % (path, error))
    entries = payload.get("entries") if isinstance(payload, dict) else None
    if not isinstance(entries, list):
        raise ValueError("宿主脚本库索引格式无效（%s）—— 不覆盖，"
                         "请人工检查或改用逐步模式" % path)
    return {"version": 1,
            "entries": [item for item in entries if isinstance(item, dict)]}


def write_index(library_dir, entries):
    """tmp + rename 写索引（与宿主同一姿势，缩小竞态窗口）。"""
    path = os.path.join(library_dir, INDEX_NAME)
    tmp = path + ".autobizdevops.tmp"
    try:
        write_text(tmp, json.dumps({"version": 1, "entries": entries},
                                   ensure_ascii=False, indent=2) + "\n")
        if hasattr(os, "replace"):
            os.replace(tmp, path)
        else:
            if os.path.exists(path):
                os.remove(path)
            os.rename(tmp, path)
    except Exception:
        try:
            os.remove(tmp)
        except Exception:
            pass
        raise


def build_file_name(now):
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    suffix = binascii.hexlify(os.urandom(4)).decode("ascii")
    return "%s%s-%s%s" % (FILE_PREFIX, stamp, suffix, FILE_SUFFIX)


# ── 幂等：同一份脚本只留一条 ──────────────────────────────────────────
#
# **本次实测**：同一份脚本被注册了 3 次（前两次因 waitForTimeout 超时被
# save hook 拒收，第三次才通过）—— 脚本库里躺着 3 条内容完全相同的录制，
# **光看 description 分不出哪条是最终生效的**（只能靠 createdAt 猜），
# 评审时直接被质疑「是不是漏写脚本」。
#
# 所以：**内容一样就不重复注册**，并把生效的那条标出来。

def content_hash(text):
    """脚本内容的指纹（sha256）。"""
    import hashlib
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def find_same_content_entry(library_dir, entries, digest, feature):
    """库里有没有**内容一模一样**的自动条目 → ``(条目, 文件名)``。

    **比内容，不比文件名** —— 文件名每次注册都带时间戳与随机后缀。
    旧条目没有 ``contentHash`` 字段时**回退到读文件比内容**。
    """
    for item in entries:
        if not isinstance(item, dict):
            continue
        description = item.get("description") or ""
        if not description.startswith(AUTO_MARKER):
            continue
        if description != AUTO_MARKER + feature:
            continue
        stored = item.get("contentHash")
        if stored:
            if stored != digest:
                continue
            file_name = item.get("fileName") or ""
            if not file_name or "/" in file_name or "\\" in file_name:
                continue
            full = os.path.join(library_dir, file_name)
            # 索引里的 hash 只是线索；文件存在时必须按实际内容确认。
            if os.path.isfile(full):
                try:
                    if content_hash(read_text(full)) != digest:
                        continue
                except Exception:
                    continue
            return item, file_name
        file_name = item.get("fileName") or ""
        if not file_name or "/" in file_name or "\\" in file_name:
            continue
        full = os.path.join(library_dir, file_name)
        if not os.path.isfile(full):
            continue
        try:
            existing = read_text(full)
        except Exception:
            continue
        if content_hash(existing) == digest:
            return item, file_name
    return None, ""


def remove_duplicate_entries(library_dir, entries, digest, feature, keep_name):
    """把**同内容**的重复条目从索引列表清掉（保留 ``keep_name`` 那条）。

    只筛选条目，**不碰执行文件**；文件删除必须等宿主索引提交成功。
    返回 ``(留下的条目列表, 被删掉的文件名列表)``。
    """
    kept = []
    removed = []
    for item in entries:
        if not isinstance(item, dict):
            kept.append(item)
            continue
        description = item.get("description") or ""
        file_name = item.get("fileName") or ""
        is_auto_here = description == AUTO_MARKER + feature
        if not is_auto_here or file_name == keep_name:
            kept.append(item)
            continue
        same = item.get("contentHash") == digest
        if same and file_name and "/" not in file_name and "\\" not in file_name:
            full = os.path.join(library_dir, file_name)
            if os.path.isfile(full):
                try:
                    same = content_hash(read_text(full)) == digest
                except Exception:
                    same = False
            else:
                same = False
        if not same and file_name and "/" not in file_name and "\\" not in file_name:
            full = os.path.join(library_dir, file_name)
            if os.path.isfile(full):
                try:
                    same = content_hash(read_text(full)) == digest
                except Exception:
                    same = False
        if same:
            removed.append(file_name)
            continue
        kept.append(item)
    return kept, removed


def remove_script_files(library_dir, file_names, keep_name):
    """索引提交成功后，只清理本次淘汰的插件自动脚本。"""
    for file_name in file_names:
        if not file_name or file_name == keep_name:
            continue
        if not file_name.startswith(FILE_PREFIX) \
                or not file_name.endswith(FILE_SUFFIX) \
                or "/" in file_name or "\\" in file_name:
            continue
        try:
            os.remove(os.path.join(library_dir, file_name))
        except Exception:
            pass


# ── 「有效脚本 ↔ 用例清单」对照 ────────────────────────────────────────
#
# **一个文件里装多条用例是宿主的硬约束**（save hook 校验「恰好一个
# test(...) 块」），所以「文件数 ≠ 场景数」。但产物里没有任何地方
# 写明「本次生效的是哪条脚本、它里面那几条用例分别是哪几条」——
# 评审时只能现场翻 `browser-script.spec.ts` 与 `browser.json` 才说得清。

_RUN_CALL_RE = re.compile(r"""\brun\s*\(\s*(["'])([^"']{1,200})\1""", re.UNICODE)


def extract_run_cases(script):
    """脚本里的 ``run("用例名", …)`` → 名称列表（保留顺序与重复供对账）。"""
    names = []
    for match in _RUN_CALL_RE.finditer(script or ""):
        name = match.group(2).strip()
        if name:
            names.append(name)
    return names


def read_planned_cases(feature_dir):
    """读用例清单；文件缺失/损坏时返回空列表并交给名称对账硬拦。"""
    payload = {}
    cases_path = os.path.join(feature_dir, "review", "browser-cases.json")
    try:
        handle = io.open(cases_path, "r", encoding="utf-8")
    except Exception:
        handle = None
    if handle is not None:
        try:
            payload = json.loads(handle.read() or "{}")
        except Exception:
            payload = {}
        finally:
            handle.close()
    planned = []
    for item in (payload.get("cases") or []) if isinstance(payload, dict) else []:
        if isinstance(item, dict):
            name = (item.get("name") or "").strip()
            if name:
                planned.append({"id": item.get("id") or u"",
                                "name": name,
                                "status": item.get("status") or u"",
                                # **focus 与 dataIndependent** —— 用来判断这条用例
                                # 有没有「改动点可滚」。纯接口契约用例没有。
                                "focus": item.get("focus") or u"",
                                "dataIndependent": item.get("dataIndependent"),
                                # **逐用例差异化要用** —— 期望、操作、页面、
                                # 豁免理由（见 ``casediff`` 模块）。
                                "expected": item.get("expected") or u"",
                                "assertion": item.get("assertion") or u"",
                                "actions": item.get("actions") or u"",
                                "page": item.get("page") or u"",
                                "sharedScreenReason":
                                    item.get("sharedScreenReason") or u""})
    return planned


def _case_distinctness_problems(script, planned_cases):
    """**逐用例差异化** —— 脚本体雷同 / 两条用例断言同一批文本。

    **为什么注册时就要拦** —— 上一轮实测：8 条客群用例的 ``openPage()``
    只收「指标类型 + Tab」两个参数，支行被写死成全局常量，于是 8 条用例
    查出同一屏、8 张截图字节只差几百字节（「一图多用」按路径与 sha256 判重
    都放行），8 条全记「通过」。
    **注册这一步是最后一道能拦住它的关口** —— 回放之后就只剩截图，
    而这时截图已经长得一模一样了。

    **与清单层的同一口径** —— 见 ``board_core/review/casediff.py``。
    """
    problems = []
    by_name = {}
    for item in planned_cases or []:
        name = (item.get("name") or "").strip()
        if name:
            by_name[name] = item
    for item in casediff.script_duplicate_groups(
            casediff.iter_run_cases(script), by_name):
        names = item.get("names") or []
        if not names:
            continue
        listed = u"、".join(u"「%s」" % name for name in names)
        if item.get("reason") == "same-body":
            problems.append(
                u"这 %d 条用例的脚本内容完全一样（%s）—— "
                u"一条用例被复制成了多条，回放出来必然是同一张画面、同一份断言。"
                u"每条用例都要有自己的页面入参（探索阶段查到的不同机构/日期/口径"
                u"要真的传进脚本）和自己的断言；"
                u"确实只能看同一屏时，在其中一条用例里写 "
                u"``sharedScreenReason`` 说明理由。" % (len(names), listed))
        else:
            problems.append(
                u"这 %d 条用例（%s）断言的是同一批文本，期望却不同 —— "
                u"一张画面能同时让它们通过，这种断言过宽（如用四选一的正则覆盖"
                u"所有分支）等于没验。把断言收紧到本用例期望的那句话。"
                % (len(names), listed))
    return problems


def no_scroll_case_names(planned_cases):
    """**清单里没写 focus 的纯接口契约用例名** —— 这些不要求截图前有滚动动作。

    **为什么** —— 纯接口契约用例（``dataIndependent``）验的是接口响应，
    页面上本来就没有改动点，没有可滚的地方；逼它滚动只会滚到
    不相干的地方，反而让「滚动到改动点」这条规则变成空话。

    **只放宽「声明了 dataIndependent 且没写 focus」的用例** ——
    忘了写 focus 的普通用例照旧要求滚动（漏拦比误拦更糟）。
    """
    names = []
    for item in planned_cases or []:
        if not isinstance(item, dict):
            continue
        name = (item.get("name") or "").strip()
        if not name:
            continue
        focus = item.get("focus")
        focus = focus.strip() if isinstance(focus, str) else u""
        independent = item.get("dataIndependent")
        independent = (independent is True
                       or (isinstance(independent, str)
                           and independent.strip().lower() in ("true", "yes", "y", "1")))
        if independent and not focus:
            names.append(name)
    return names


def build_case_map(feature_dir, script, script_path):
    """**有效脚本 ↔ 用例清单**对照；纯名称对账规则与 finalize 共用。"""
    script_cases = extract_run_cases(script)
    planned = read_planned_cases(feature_dir)
    reconciliation = preflight.reconcile_case_names(planned, script_cases)
    missing = reconciliation["missing"]
    extra = reconciliation["extra"]
    note = (u"**一个脚本文件里可以有多条用例**（宿主硬约束：save hook 要求"
            u"「恰好一个 test(...) 块」）—— **文件数 ≠ 场景数**。"
            u"本次生效的脚本是 %s，里面有 %d 条用例。"
            % (os.path.basename(script_path or u""),
               len(reconciliation["scriptCases"])))
    if missing:
        note += (u"\n    ⚠ 清单里有、脚本里没有的用例（**该跑但没写进脚本**）：%s"
                 % u"、".join(missing))
    if extra:
        note += (u"\n    ⚠ 脚本里有、清单里没有的用例（**跑了但没登记**）：%s"
                 % u"、".join(extra))
    return {
        "scriptFile": script_path or u"",
        "scriptCases": reconciliation["scriptCases"],
        "plannedCases": planned,
        "missing": missing,
        "extra": extra,
        "duplicates": reconciliation["duplicates"],
        "contentHash": content_hash(script),
        "note": note,
    }


def main(argv):
    args = parse_args(argv)
    feature = args.get("feature") or os.environ.get("FEATURE_ID") or ""
    if not feature:
        emit_json({"ok": False, "reason": "没给 feature（--feature 或 FEATURE_ID）"})
        return 1
    project_dir = resolve_project_dir(args)
    if not project_dir:
        emit_json({"ok": False,
                   "reason": "认不出项目目录（PROJECT_DIR / PLUGIN_WORKSPACE）"})
        return 1
    feature_dir = os.path.join(project_dir, ".autobizdevops", "features", feature)
    if not os.path.isdir(feature_dir):
        emit_json({"ok": False, "reason": "feature 目录不存在：%s" % feature_dir})
        return 1

    canonical_script_path = os.path.abspath(os.path.join(
        feature_dir, "review", "browser-script.spec.ts"))
    script_path = os.path.abspath(args.get("script") or canonical_script_path)
    source_script_path = script_path
    if not os.path.isfile(script_path):
        emit_json({"ok": False,
                   "reason": "脚本不存在：%s —— 先生成脚本（权威副本放产物目录）"
                             % script_path})
        return 1
    script = read_text(script_path)
    if not script.strip():
        emit_json({"ok": False, "reason": "脚本是空的：%s" % script_path})
        return 1

    # **清单里没写 focus 的用例不要求滚动** —— 纯接口契约用例页面上
    # 没有改动点，没有可滚的地方。
    planned = read_planned_cases(feature_dir)
    no_scroll = no_scroll_case_names(planned)
    variables, problems = validate_script(script, no_scroll)
    # **逐用例差异化** —— 脚本体雷同 / 断言同一批文本，在注册这一步拦。
    problems.extend(_case_distinctness_problems(script, planned))
    if problems:
        # **把规则全集一起给** —— 只报「哪一行错了」的话，agent 还得靠试错
        # 摸剩下的限制，而「脚本只能修 1 次」。
        emit_json({"ok": False,
                   "reason": "脚本形状校验没过（按 problems 修权威副本后重新注册；"
                             "修 1 次仍不过才回退逐步模式）",
                   "problems": problems,
                   "rules": SCRIPT_RULES})
        return 1

    # ── 名称对账必须先于任何宿主索引/文件操作 ────────────────────────────
    # missing/extra（以及重复用例）非空就硬拦；此时宿主库与已有注册记录
    # 都必须保持原样，不能“先注册再提示对账”。
    case_map = build_case_map(feature_dir, script, canonical_script_path)
    case_problems = []
    if case_map.get("missing"):
        case_problems.append("清单里有、脚本里没有的用例：%s"
                             % u"、".join(case_map["missing"]))
    if case_map.get("extra"):
        case_problems.append("脚本里有、清单里没有的用例：%s"
                             % u"、".join(case_map["extra"]))
    for source, names in (case_map.get("duplicates") or {}).items():
        if names:
            case_problems.append("%s 存在重复用例：%s"
                                 % (source, u"、".join(names)))
    if case_problems:
        emit_json({"ok": False,
                   "reason": "用例名称对账没过（未修改宿主索引或脚本库）",
                   "problems": case_problems,
                   "missingCases": case_map.get("missing") or [],
                   "extraCases": case_map.get("extra") or []})
        return 1

    # ── 外部 --script 只是输入，不是当前 feature 的权威证据 ────────────
    # 静态校验与用例对账都通过后，先原子复制到规范路径；后续元数据、hash
    # 与 effective 校验只认这份留档，外部源文件后续被删/改写也不影响证据。
    script_path = canonical_script_path
    if os.path.normcase(os.path.abspath(canonical_script_path)) != \
            os.path.normcase(os.path.abspath(source_script_path)):
        try:
            atomic_write_text(canonical_script_path, script)
        except Exception as error:
            emit_json({"ok": False,
                       "reason": "外部脚本复制到权威副本失败：%s" % error})
            return 1

    library_dir = args.get("library_dir") or os.path.join(
        os.path.expanduser("~"), ".cmbcoworkagent", "browser")
    library_dir = os.path.abspath(library_dir)
    try:
        index = read_index(library_dir)
    except ValueError as error:
        emit_json({"ok": False, "reason": "%s" % error})
        return 1

    keep = args.get("keep") or 3
    auto_entries = [item for item in index["entries"]
                    if (item.get("description") or "").startswith(AUTO_MARKER)]
    user_entries = [item for item in index["entries"]
                    if not (item.get("description") or "").startswith(AUTO_MARKER)]
    auto_entries.sort(key=lambda item: item.get("createdAt") or "", reverse=True)

    # ── **幂等**：同内容不重复注册 ────────────────────────────────────
    #
    # 同一份脚本注册 3 次 → 库里躺着 3 条一模一样的录制，
    # **光看 description 分不出哪条生效**（只能靠 createdAt 猜）。
    digest = content_hash(script)
    same_entry, same_file = find_same_content_entry(
        library_dir, index["entries"], digest, feature)
    if same_entry:
        # **复用已有条目** —— 不新建、不新增文件。
        file_name = same_file
        created_at = same_entry.get("createdAt") or ""
        entry = dict(same_entry)
        entry["contentHash"] = digest
        registered_at = datetime.datetime.utcnow().strftime(
            "%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (
            datetime.datetime.utcnow().microsecond // 1000)
        entry["lastRegisteredAt"] = registered_at
        # keep 包含当前生效条；先排除它再取旧条，避免复用路径少留一条。
        other_auto = [item for item in auto_entries
                      if (item.get("fileName") or "") != file_name]
        kept = other_auto[:max(0, keep - 1)]
        removed = other_auto[max(0, keep - 1):]
        # **清掉同内容的重复条目** —— 只留这一条。
        kept, dup_names = remove_duplicate_entries(
            library_dir, kept, digest, feature, file_name)
        removed_names = list(dup_names)
        reused = True
    else:
        kept = auto_entries[:max(0, keep - 1)]
        removed = auto_entries[max(0, keep - 1):]
        now = datetime.datetime.utcnow()
        file_name = build_file_name(now)
        created_at = now.strftime("%Y-%m-%dT%H:%M:%S.") + \
            "%03dZ" % (now.microsecond // 1000)
        registered_at = created_at
        display_name = args.get("name") or ("自动测试-%s" % feature)
        entry = {"createdAt": created_at,
                 "description": AUTO_MARKER + feature,
                 "displayName": display_name,
                 "fileName": file_name,
                 "isEdited": False,
                 "recordingSource": "script",
                 "threadId": "",
                 # **内容指纹** —— 下次注册同一份脚本时靠它判重。
                 "contentHash": digest,
                 "lastRegisteredAt": registered_at,
                 "workspacePath": os.path.abspath(project_dir)}
        removed_names = []
        reused = False

    for item in removed:
        old_name = item.get("fileName") or ""
        if old_name != file_name and old_name not in removed_names:
            removed_names.append(old_name)

    if len(user_entries) + len(kept) + 1 > MAX_LIBRARY_ENTRIES:
        emit_json({"ok": False,
                   "reason": "宿主脚本库已满（%d 条上限，用户条目 %d 条）—— "
                             "请用户在宿主里清理，或改用逐步模式"
                             % (MAX_LIBRARY_ENTRIES, len(user_entries))})
        return 1

    if not os.path.isdir(library_dir):
        os.makedirs(library_dir)
    target_file = os.path.join(library_dir, file_name)
    created_execution_file = False
    # **复用的条目如果文件没了（被人删了/清理过）→ 补写回去** ——
    # 否则索引里那条指向一个不存在的文件，回放时找不到脚本。
    # 新文件用排他创建，绝不覆盖碰巧同名的既有脚本。
    if not reused or not os.path.isfile(target_file):
        try:
            write_text(target_file, script, exclusive=True)
            created_execution_file = True
        except Exception as error:
            emit_json({"ok": False, "reason": "写宿主执行文件失败：%s" % error})
            return 1
    # **生效的那条永远排第一** —— 库里一眼看得出「哪条是最终生效的」。
    try:
        write_index(library_dir, [entry] + kept + user_entries)
    except Exception as error:
        # 只回滚本次新建的文件；复用注册即使索引失败也绝不能删原执行文件。
        if created_execution_file:
            try:
                os.remove(target_file)
            except Exception:
                pass
        emit_json({"ok": False, "reason": "写宿主脚本库索引失败：%s" % error})
        return 1

    # 索引已提交，旧条目不再被引用，此时删除其自动脚本文件才是安全的。
    # 删除失败只留孤儿文件，不破坏已提交索引，也不碰用户脚本。
    remove_script_files(library_dir, removed_names, file_name)

    variable_values = dict((item["identifier"], item["defaultValue"])
                           for item in variables)
    display_name = entry.get("displayName") or (args.get("name")
                                                or ("自动测试-%s" % feature))

    # 注册记录里的用例对照就是刚才前置校验过的同一份，不重新读取。
    case_map_path = os.path.join(feature_dir, "review", "browser-script-cases.json")
    try:
        write_text(case_map_path,
                   json.dumps(case_map, ensure_ascii=False, indent=2) + "\n")
    except Exception:
        case_map_path = ""

    metadata = {"fileName": file_name, "libraryDir": library_dir,
                "displayName": display_name, "registeredAt": created_at,
                "lastRegisteredAt": registered_at,
                "scriptPath": os.path.abspath(script_path),
                "variables": variables,
                "variableValues": variable_values,
                # **本次生效的是哪一条** —— 一眼可见，不用靠 createdAt 猜。
                "effective": True,
                "reusedExisting": bool(reused),
                "contentHash": digest,
                # **用例对照** —— 文件数 ≠ 场景数，这里说清是哪些。
                "caseCount": len(case_map.get("scriptCases") or []),
                "scriptCases": case_map.get("scriptCases") or [],
                "caseMapPath": case_map_path,
                "caseMapNote": case_map.get("note") or u""}
    metadata_path = os.path.join(feature_dir, "review", "browser-script.json")
    write_text(metadata_path,
               json.dumps(metadata, ensure_ascii=False, indent=2) + "\n")
    registration_status = preflight.browser_script_status(feature_dir)
    if not registration_status["effective"]:
        metadata["effective"] = False
        write_text(metadata_path,
                   json.dumps(metadata, ensure_ascii=False, indent=2) + "\n")
        emit_json({"ok": False, "reason": "注册后实际有效性校验没过",
                   "problems": registration_status["problems"],
                   "metadataPath": metadata_path})
        return 1

    # **记进耗时账本** —— 「写脚本」也是一步（生成 + 排查常常最花时间）。
    try:
        from board_core.review import timeline
        timeline.record(feature_dir, u"生成浏览器脚本", phase="e2e",
                        status=timeline.STATUS_OK, duration_seconds=0.0,
                        detail=u"注册脚本 %s（%d 个变量、%d 条用例）"
                               % (file_name, len(variable_values or []),
                                  len(case_map.get("scriptCases") or [])))
        timeline.render_markdown(feature_dir)
    except Exception:
        pass

    emit_json({"ok": True, "fileName": file_name, "displayName": display_name,
               "libraryDir": library_dir, "variables": variables,
               "variableValues": variable_values, "removed": removed_names,
               "metadataPath": metadata_path,
               "lastRegisteredAt": registered_at,
               # **同内容重复注册 → 复用**（不新增条目）。
               "reusedExisting": bool(reused),
               "effective": True,
               "caseCount": len(case_map.get("scriptCases") or []),
               "scriptCases": case_map.get("scriptCases") or [],
               "caseMapPath": case_map_path,
               "caseMapNote": case_map.get("note") or u"",
               "missingCases": case_map.get("missing") or [],
               "extraCases": case_map.get("extra") or []})
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception as error:
        import traceback
        emit_json({"ok": False, "reason": "注册出错：%s" % error})
        emit(sys.stderr, traceback.format_exc())
        raise SystemExit(1)