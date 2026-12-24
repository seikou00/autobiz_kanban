# -*- coding: utf-8 -*-
"""**浏览器脚本计划 + 草稿** —— 准备阶段就把「脚本该长什么样」定下来。

**为什么要有它**：端到端脚本模式里，**生成脚本**是最容易飘的一步 ——
每次现编，选器、断言、操作顺序都可能不一样。把它挪到准备阶段、
让它**照着一份计划写**，脚本就稳定了。

**它生成两样东西**：

1. ``review/browser-script-plan.json`` —— 每条用例：目标页面、菜单路径、
   **从源码抽出来的控件候选**（按钮文字 / label / placeholder / 选项值）、
   待探索确认的交互点；
2. ``review/browser-script-draft.spec.ts`` —— **草稿**脚本：模板外壳 +
   每条用例一个 ``run(...)`` 块，选择器位置留成明确的 ``TODO``。

## 为什么草稿**不叫** ``browser-script.spec.ts``

**那个路径是权威副本** —— 前置检查只看「这个文件在不在」就认定
「走过脚本模式」。草稿要是占了这个位置，一个没填完的空壳会被注册、
被回放、**跑通了就是假绿** —— 比没有脚本更危险（没有脚本会被点名）。

所以草稿另起一个名字（``browser-script-draft.spec.ts``），而且
``hooks/save_browser_script.py`` **拒绝注册草稿**（认草稿标记）。
两道闸门：草稿既不会关掉前置检查的报警，也注册不进去。

## 控件候选是「候选」

从源码抽出来的按钮文字、label、placeholder 是**静态能看见的那些** ——
动态渲染的（``v-for``、i18n、组件二次封装）抽不到。抽不到就留空，
**不硬凑**。探索时确认后由 agent 补进脚本。

只用标准库，**要求 Python 3.7+**。
"""

import io
import json
import os
import re
import time

# 字符串类型 —— JSON 读出来的路径是 ``str``。
STRING_TYPES = (str,)

# 前端源码文件
FRONTEND_EXTENSIONS = (".js", ".jsx", ".ts", ".tsx", ".vue", ".mjs")

# 跳过的目录
_SKIP_DIRS = set([
    ".git", "node_modules", "dist", "build", "out", "target", "coverage",
    ".idea", ".vscode", "__pycache__", ".output", ".nuxt", ".next",
])

# ── 控件抽取用的正则 ────────────────────────────────────────────────────
#
# **只认静态写死的** —— 属性里带表达式的（``:label="x"`）抽不出文字，
# 抽了也是空的，不如留空。

# 按钮：``<el-button>导出</el-button>`` / ``<Button>导出</Button>``
_BUTTON_RE = re.compile(
    r"<\s*([A-Za-z][\w.-]*button)\b[^>]*>([^<]{1,40}?)</\s*\1\s*>",
    re.IGNORECASE)

# 带 placeholder 的输入类组件：input / select / picker / number / cascader…
#
# **不只是 ``*input``** —— 下拉（``el-select``）与日期（``el-date-picker``）
# 的 placeholder 同样是「往哪个框里填」的线索，漏了就少一半线索。
_INPUT_RE = re.compile(
    r"<\s*([A-Za-z][\w.-]*(?:input|select|picker|number|cascader|textarea))\b([^>]*)",
    re.IGNORECASE)

# 表单项标签（取 label）
_FORM_ITEM_RE = re.compile(
    r"<\s*([A-Za-z][\w.-]*form-item)\b([^>]*)", re.IGNORECASE)

# 原生 label
_LABEL_RE = re.compile(r"<\s*label\b[^>]*>([^<]{1,40}?)</\s*label\s*>",
                       re.IGNORECASE)

# 选项（取 label / value）
_OPTION_RE = re.compile(r"<\s*([A-Za-z][\w.-]*option)\b([^>]*?)/?>",
                        re.IGNORECASE)

_ATTR_RE = re.compile(r""":?([A-Za-z_][\w-]*)\s*=\s*["']([^"']*)["']""")

# 结构性标签（只看有没有，不抽文字）
_TABLE_RE = re.compile(r"<\s*(?:[A-Za-z][\w.-]*table)\b", re.IGNORECASE)
_PAGINATION_RE = re.compile(
    r"<\s*(?:[A-Za-z][\w.-]*pagination)\b", re.IGNORECASE)
_DIALOG_RE = re.compile(
    r"<\s*(?:[A-Za-z][\w.-]*(?:dialog|modal|drawer|popover|tooltip))\b",
    re.IGNORECASE)
_RADIO_RE = re.compile(r"<\s*(?:[A-Za-z][\w.-]*radio)\b", re.IGNORECASE)
_DATE_RE = re.compile(r"<\s*(?:[A-Za-z][\w.-]*(?:date-picker|range-picker))\b",
                      re.IGNORECASE)


def _text(value):
    if value is None:
        return u""
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8")
        except Exception:
            return value.decode("utf-8", "replace")
    if isinstance(value, str):
        return value
    return str(value)


def _truthy(value):
    """是不是「真」—— 布尔、字符串（``true`` / ``yes`` / ``1``）都认。"""
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return _text(value).strip().lower() in ("true", "yes", "y", "1", u"是", u"对")


def _read_text(path):
    try:
        handle = io.open(path, encoding="utf-8", errors="replace")
    except Exception:
        return u""
    try:
        return handle.read()
    except Exception:
        return u""
    finally:
        try:
            handle.close()
        except Exception:
            pass


def _attrs(text):
    """属性串 → ``{"name": "value"}``。"""
    found = {}
    for match in _ATTR_RE.finditer(text or u""):
        name = match.group(1).lower()
        if name not in found:
            found[name] = match.group(2)
    return found


def _clean(value):
    """控件文字 —— 去掉模板语法与首尾空白。"""
    text = _text(value).strip()
    text = re.sub(r"\{\{.*?\}\}", u"", text)   # 插值
    text = re.sub(r"\s+", u" ", text)
    return text.strip()


# ── 控件抽取 ───────────────────────────────────────────────────────────


def extract_controls(repo_root, component_files):
    """从页面组件源码里抽控件候选。

    返回 ``{"buttons", "labels", "placeholders", "options",
    "hasTable", "hasPagination", "hasDialog", "hasRadio", "hasDatePicker",
    "files"}``。

    **只抽静态写死的** —— 抽不到就留空，**不硬凑**。
    """
    result = {"buttons": [], "labels": [], "placeholders": [],
              "options": [], "hasTable": False, "hasPagination": False,
              "hasDialog": False, "hasRadio": False, "hasDatePicker": False,
              "files": []}
    if not repo_root or not os.path.isdir(repo_root):
        return result

    for relative in component_files or []:
        relative = _text(relative).replace("\\", "/").strip()
        if not relative:
            continue
        absolute = os.path.join(repo_root, relative.replace("/", os.sep))
        if not os.path.isfile(absolute):
            continue
        text = _read_text(absolute)
        if not text:
            continue
        result["files"].append(relative)
        lines = text.splitlines()

        def _line_of(index):
            return lines[index].strip()[:120] if 0 <= index < len(lines) else u""

        for match in _BUTTON_RE.finditer(text):
            text_value = _clean(match.group(2))
            if not text_value:
                continue
            line = text.count("\n", 0, match.start()) + 1
            result["buttons"].append({
                "text": text_value,
                "tag": match.group(1),
                "file": relative,
                "line": line,
                "source": "auto",
                "code": _line_of(line - 1),
            })

        for match in _INPUT_RE.finditer(text):
            attrs = _attrs(match.group(2))
            placeholder = _clean(attrs.get("placeholder") or u"")
            line = text.count("\n", 0, match.start()) + 1
            if placeholder:
                result["placeholders"].append({
                    "text": placeholder,
                    "tag": match.group(1),
                    "file": relative,
                    "line": line,
                    "source": "auto",
                    "code": _line_of(line - 1),
                })

        for match in _FORM_ITEM_RE.finditer(text):
            attrs = _attrs(match.group(2))
            label = _clean(attrs.get("label") or u"")
            line = text.count("\n", 0, match.start()) + 1
            if label:
                result["labels"].append({
                    "text": label,
                    "file": relative,
                    "line": line,
                    "source": "auto",
                    "code": _line_of(line - 1),
                })

        for match in _LABEL_RE.finditer(text):
            label = _clean(match.group(1))
            line = text.count("\n", 0, match.start()) + 1
            if label:
                result["labels"].append({
                    "text": label,
                    "file": relative,
                    "line": line,
                    "source": "auto",
                    "code": _line_of(line - 1),
                })

        for match in _OPTION_RE.finditer(text):
            attrs = _attrs(match.group(2))
            label = _clean(attrs.get("label") or u"")
            value = _clean(attrs.get("value") or u"")
            line = text.count("\n", 0, match.start()) + 1
            if label or value:
                result["options"].append({
                    "label": label,
                    "value": value,
                    "file": relative,
                    "line": line,
                    "source": "auto",
                    "code": _line_of(line - 1),
                })

        if _TABLE_RE.search(text):
            result["hasTable"] = True
        if _PAGINATION_RE.search(text):
            result["hasPagination"] = True
        if _DIALOG_RE.search(text):
            result["hasDialog"] = True
        if _RADIO_RE.search(text):
            result["hasRadio"] = True
        if _DATE_RE.search(text):
            result["hasDatePicker"] = True

    return result


# ── 脚本计划 ───────────────────────────────────────────────────────────


MAX_BROWSER_CASES = 10


def max_browser_cases():
    """单轮 E2E 用例上限 —— 默认 10，可用 ``AUTOBIZ_E2E_MAX_CASES`` 显式调整。"""
    raw = os.environ.get("AUTOBIZ_E2E_MAX_CASES")
    if raw is not None and raw.strip():
        try:
            value = int(raw.strip())
            if value > 0:
                return value
        except ValueError:
            pass
    return MAX_BROWSER_CASES


def _criteria_parts(value):
    """criteria 归一为 ``[{id, text}]``；字符串与 ``{id,text}`` 都收。"""
    raw = value if isinstance(value, (list, tuple)) else [value]
    result = []
    for item in raw:
        if isinstance(item, dict):
            criterion_id = _text(item.get("id") or "").strip()
            text = _text(item.get("text") or "").strip()
        else:
            criterion_id = _text(item or "").strip()
            text = ""
        if criterion_id or text:
            result.append({"id": criterion_id, "text": text})
    return result


def _independent_cases(cases):
    """一条用例关联多个 criteria 时逐条展开，绝不合并分支。

    单条输入只关联一个 criteria 时保留原 id/name；展开时加标准编号，
    保证每条 run 的名称能与清单对账。重复名称/编号再补序号。
    """
    expanded = []
    used_ids = set()
    used_names = set()
    for case in cases or []:
        if not isinstance(case, dict):
            continue
        criteria = _criteria_parts(case.get("criteria"))
        variants = criteria or [{"id": "", "text": ""}]
        multiple = len(variants) > 1
        for index, criterion in enumerate(variants, 1):
            item = dict(case)
            criterion_id = criterion["id"]
            base_id = _text(case.get("id") or "").strip() or u"case"
            item["id"] = base_id + (u"-%s" % criterion_id if multiple else u"")
            base_name = _text(case.get("name") or "").strip() or u"用例"
            if multiple:
                label = criterion_id or criterion["text"]
                item["name"] = u"%s（%s）" % (base_name, label)
            else:
                item["name"] = base_name
            item["criteria"] = [criterion_id] if criterion_id else []
            if criterion["text"]:
                item["criterionText"] = criterion["text"]
            if item["id"] in used_ids:
                serial = 2
                while "%s-%d" % (item["id"], serial) in used_ids:
                    serial += 1
                item["id"] = "%s-%d" % (item["id"], serial)
            if item["name"] in used_names:
                serial = 2
                while "%s-%d" % (item["name"], serial) in used_names:
                    serial += 1
                item["name"] = "%s-%d" % (item["name"], serial)
            used_ids.add(item["id"])
            used_names.add(item["name"])
            expanded.append(item)
    case_limit = max_browser_cases()
    if len(expanded) > case_limit:
        raise ValueError(
            u"浏览器用例超过 %d 条上限（按 criteria 独立展开后共 %d 条）—— "
            u"请缩小本轮浏览器范围或经确认拆分批次，不能合并验收分支"
            % (case_limit, len(expanded)))
    return expanded


def build_plan(feature_dir, cases, pages, frontend_repo="", base_url=""):
    """脚本计划 → 字典。

    每条用例配：**控件候选**（从它的页面组件源码里抽的）+ **待确认项**。
    """
    page_by_path = {}
    for page in pages or []:
        if isinstance(page, dict) and page.get("page"):
            page_by_path[page["page"]] = page

    planned = []
    for case in _independent_cases(cases):
        page_path = _text(case.get("page") or u"").strip()
        page = page_by_path.get(page_path) or {}
        component = _text(page.get("componentFile") or u"").strip()
        controls = extract_controls(frontend_repo, [component] if component else [])

        pending = []
        if not component:
            pending.append(u"没定位到页面组件源码 —— 控件候选抽不了，"
                           u"探索时自己看页面")
        if not (_text(case.get("menu") or u"").strip()):
            pending.append(u"菜单路径没写 —— 探索时确认怎么进这个页面")
        if not case.get("actions"):
            pending.append(u"要点的操作没写 —— 探索时确认")
        if not (_text(case.get("expected") or u"").strip()):
            pending.append(u"预期结果没写 —— 没有判据就没法断言")
        if not (_text(case.get("data") or u"").strip()):
            pending.append(u"依赖数据没写 —— 先查后造")
        # **改动点位置** —— 截图前要滚动到哪一处才看得见改动。
        # **纯接口契约用例例外**（``dataIndependent``）：页面上本来就没有
        # 对应改动点，改写 ``focusNote`` 说明这条用例验的是什么。
        independent = _truthy(case.get("dataIndependent"))
        focus = _text(case.get("focus") or u"").strip()
        focus_note = _text(case.get("focusNote") or u"").strip()
        if independent:
            if not focus and not focus_note:
                pending.append(u"**改动点说明没写** —— 这条是纯接口契约用例，"
                               u"页面上没有对应改动点：写 focusNote 说明验的是"
                               u"哪个接口、哪个字段（别硬写一个假的 focus）")
        elif not focus:
            pending.append(u"**改动点没写** —— 要滚动到哪一处才看得见改动？"
                           u"（截图前会按它滚动，不写就拍不到改动）")
        if not base_url:
            pending.append(u"前端访问地址没确认 —— 脚本里的 goto 填不了")
        # **断言强度** —— 这是最容易糊弄过去的一环：
        # 只断言「区域渲染了」= 没验到分支差异，话术类改动等于没测。
        if not case.get("assertion"):
            pending.append(u"**断言没写** —— 要断言**真实文本**"
                           u"（响应体/页面上那句话的具体字），"
                           u"不能只断言「区域渲染了」")

        planned.append({
            "id": case.get("id") or u"",
            "name": case.get("name") or u"",
            "page": page_path,
            "menu": case.get("menu") or u"",
            "actions": case.get("actions") or [],
            "expected": case.get("expected") or u"",
            "data": case.get("data") or u"",
            # **改动点定位** —— 截图前要滚动到这一处才看得见改动。
            # 不写它，脚本只能拍当前视口，改动完全被遮住。
            "focus": _text(case.get("focus") or u"").strip(),
            # **纯接口契约用例的替代说明** —— 页面上没有对应改动点时，
            # 写清这条用例验的是什么（不写 focus 硬凑一个）。
            "focusNote": _text(case.get("focusNote") or u"").strip(),
            # **这条用例不依赖业务数据** —— 纯接口契约用例。
            "dataIndependent": _truthy(case.get("dataIndependent")),
            # **这条用例对应哪些验收标准** —— 展开后恒为一条，报告 3.5 靠它。
            "criteria": case.get("criteria") or [],
            "criterionText": case.get("criterionText") or u"",
            "status": _text(case.get("status") or u"未执行").strip() or u"未执行",
            # **断言目标** —— 期望出现的那段具体文本（可空，留给人补）。
            "assertion": case.get("assertion") or u"",
            # 计划与草稿阶段只提供目标，不生成可执行断言代码。
            "assertionStatus": "pending assertion",
            "componentFile": component,
            "controls": controls,
            "pending": pending,
        })

    return {
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "baseUrl": base_url,
        "cases": planned,
        "notes": [
            u"**控件是候选** —— 源码里静态写死的才抽得到；"
            u"动态渲染的（v-for / i18n / 组件二次封装）抽不到，"
            u"探索时确认后由 agent 补进脚本。",
            u"**操作顺序要探索后定** —— 进页不自动查询的列表、"
            u"要先填必填项才解禁的按钮，漏一步就是假失败。",
            u"**断言要落到真实文本** —— 话术/文案类改动只能靠"
            u"「那句话变成什么样」来验；只断言「区域渲染了」等于没验到分支。",
        ],
    }


# ── 草稿脚本 ───────────────────────────────────────────────────────────

# **草稿标记** —— ``save_browser_script.py`` 认它并拒绝注册。
DRAFT_MARKER = "autobizdevops:draft-script"

# 面板宽度（桌面默认）
#
# **1920 而不是 1280** —— 窄视口会把页面挤成移动布局，测出来的布局与
# 用户实际看到的不是一回事；桌面端到端按 1920×1080 跑，跟真实工位一致。
PANEL_WIDTH = 1920
# 页面视口（真正的布局尺寸）—— 面板宽度元数据只管宽度，视口得自己设。
VIEWPORT_WIDTH = 1920
VIEWPORT_HEIGHT = 1080


def _shot_name(case_id, name):
    """截图文件名 —— 用例编号 + 名字里能用的字符。"""
    slug = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", u"-", _text(name)).strip(u"-")
    base = _text(case_id or u"").strip() or u"case"
    return u"screenshots/%s-%s.png" % (base, slug[:24] if slug else u"case")


def _js_string(value):
    """生成安全的 JS 字符串字面量（草稿也要能被静态校验解析）。"""
    return json.dumps(_text(value), ensure_ascii=False)


def render_draft(plan, feature_dir):
    """草稿脚本文本（Playwright，模板形状与规范一致）。

    **草稿不是能跑的脚本** —— 选择器与断言留成 ``TODO``，
    探索后补完再写到权威副本 ``review/browser-script.spec.ts``。
    """
    evidence_dir = os.path.join(feature_dir, "review", "evidence")
    evidence_dir = evidence_dir.replace("\\", "/")
    base_url = _text((plan or {}).get("baseUrl") or u"").strip()

    lines = []
    draft_cases = _independent_cases((plan or {}).get("cases") or [])
    lines.append(u'import { test } from "@playwright/test";')
    lines.append(u"// cmb-browser-panel-width: %d" % PANEL_WIDTH)
    lines.append(u"// %s" % DRAFT_MARKER)
    lines.append(u"// **草稿** —— 选择器与断言还没填。探索完补齐，"
                 u"写到 review/browser-script.spec.ts 再注册。")
    lines.append(u'const EVIDENCE_DIR = "%s";' % evidence_dir)
    lines.append(u'test("本轮浏览器验证", async ({ page }) => {')
    lines.append(u'  const fs = await import("node:fs");')
    lines.append(u"  await page.setViewportSize({ width: %d, height: %d });"
                 % (VIEWPORT_WIDTH, VIEWPORT_HEIGHT))
    lines.append(u'  fs.mkdirSync(EVIDENCE_DIR + "/screenshots", { recursive: true });')
    lines.append(u"  const cases = [];")
    lines.append(u"  // **等组件真的渲染完** —— 骨架屏/转圈还在时拍的图是空的。")
    lines.append(u"  // **失败不许吞**：等不到就把这条用例记成「无法判定 + 原因」，")
    lines.append(u"  // 不许静默继续拍一张半成品图。")
    lines.append(u"  const waitDataReady = async () => {")
    lines.append(u"    // 网络空闲只是参考（长轮询页面永远不 idle），超时不致命。")
    lines.append(u"    try {")
    lines.append(u"      await page.waitForLoadState(\"networkidle\", { timeout: 8000 });")
    lines.append(u"    } catch (e) {}")
    lines.append(u"    // **加载指示器必须消失** —— 它还在就是组件没渲染完。")
    lines.append(u"    try {")
    lines.append(u"      await page.locator(\".ant-spin-spinning, .ant-skeleton, .loading, .el-loading-mask\")")
    lines.append(u"        .first().waitFor({ state: \"hidden\", timeout: 8000 });")
    lines.append(u"    } catch (e) {")
    lines.append(u"      throw new UnverifiableError(")
    lines.append(u"        \"截图前组件没渲染完（加载指示器仍在）：\" +")
    lines.append(u"        String(e && e.message ? e.message : e).slice(0, 200));")
    lines.append(u"    }")
    lines.append(u"  };")
    lines.append(u"  // **关掉浮层** —— 日历面板/下拉/弹窗开着会盖住主体。")
    lines.append(u"  // **按 ESC 只是「试一下」** —— 实测有页面按一下就收起、")
    lines.append(u"  // 也有收不掉的，所以按完必须**断言可见浮层数为 0**。")
    lines.append(u"  // **收不掉就明确报出来** —— 不能拍一张浮层压着主体的图")
    lines.append(u"  // 当「通过」的证据。")
    lines.append(u"  //")
    lines.append(u"  // **这个函数还有一个用途** —— **切换到下一个控件之前**")
    lines.append(u"  // 要先调用它：浮层开着时点另一个控件，outsideClick 会")
    lines.append(u"  // **先关掉弹窗、再触发被点的那个控件**，两次操作互相干扰")
    lines.append(u"  // （实测：日历面板开着时点「统计口径」下拉，顺序就乱了）。")
    lines.append(u"  const closeOverlays = async () => {")
    lines.append(u"    await page.keyboard.press(\"Escape\");")
    lines.append(u"    const overlay = page.locator(")
    lines.append(u"      \".ant-picker-dropdown:visible, .ant-select-dropdown:visible, .ant-modal-wrap:visible\");")
    lines.append(u"    try {")
    lines.append(u"      await expect(overlay).toHaveCount(0, { timeout: 5000 });")
    lines.append(u"    } catch (e) {")
    lines.append(u"      // **再试一次 ESC** —— 有的页面第一次被输入框吃掉了。")
    lines.append(u"      await page.keyboard.press(\"Escape\");")
    lines.append(u"      try {")
    lines.append(u"        await expect(overlay).toHaveCount(0, { timeout: 5000 });")
    lines.append(u"      } catch (e2) {")
    lines.append(u"        throw new UnverifiableError(")
    lines.append(u"          \"浮层没收起（日历/下拉/弹窗还开着）：\" +")
    lines.append(u"          String(e2 && e2.message ? e2.message : e2).slice(0, 200));")
    lines.append(u"      }")
    lines.append(u"    }")
    lines.append(u"  };")
    lines.append(u"  // 滚动到改动点 —— 改动在视口外时，截图拍到的全是无关内容。")
    lines.append(u"  const scrollToFocus = async (focus) => {")
    lines.append(u"    if (!focus) return;")
    lines.append(u"    try {")
    lines.append(u"      const target = page.getByText(focus, { exact: false }).first();")
    lines.append(u"      await target.scrollIntoViewIfNeeded({ timeout: 5000 });")
    lines.append(u"    } catch (e) {}")
    lines.append(u"  };")
    lines.append(u"  const run = async (name, pagePath, shot, fn, countRows, focus) => {")
    lines.append(u"    let status = \"通过\";")
    lines.append(u"    let reason = \"\";")
    lines.append(u"    let dataRows = null;")
    lines.append(u"    // **就绪凭据** —— 截图前有没有等到位、浮层有没有收起。")
    lines.append(u"    let readyEvidence = { ready: false, overlayClosed: false, focusReached: false };")
    lines.append(u"    try {")
    lines.append(u"      await fn();")
    lines.append(u"    } catch (e) {")
    lines.append(u"      reason = String(e && e.message ? e.message : e).slice(0, 300);")
    lines.append(u"      status = (e instanceof UnverifiableError) ? \"无法判定\" : \"未通过\";")
    lines.append(u"    }")
    lines.append(u"    // **截图前：等组件渲染完 + 关掉浮层 + 滚到改动点**。")
    lines.append(u"    // 任何一步没做到，就不能算「通过」—— 图是半成品。")
    lines.append(u"    if (status === \"通过\") {")
    lines.append(u"      try {")
    lines.append(u"        await waitDataReady();")
    lines.append(u"        readyEvidence.ready = true;")
    lines.append(u"        await closeOverlays();")
    lines.append(u"        readyEvidence.overlayClosed = true;")
    lines.append(u"        await scrollToFocus(focus);")
    lines.append(u"        readyEvidence.focusReached = !!focus;")
    lines.append(u"      } catch (e) {")
    lines.append(u"        status = \"无法判定\";")
    lines.append(u"        reason = String(e && e.message ? e.message : e).slice(0, 300);")
    lines.append(u"      }")
    lines.append(u"    }")
    lines.append(u"    // **dataRows 在截图前数** —— 要对应图里真实可见的行数。")
    lines.append(u"    if (status === \"通过\") {")
    lines.append(u"      dataRows = countRows ? await countRows() : null;")
    lines.append(u"    } else {")
    lines.append(u"      dataRows = 0;")
    lines.append(u"    }")
    lines.append(u"    cases.push({ name, status, page: pagePath, shot, dataRows, readyEvidence, focus, reason });")
    lines.append(u'    try { await page.screenshot({ path: EVIDENCE_DIR + "/" + shot }); } catch (e) {}')
    lines.append(u"  };")

    for case in draft_cases:
        name = _text(case.get("name") or u"").strip() or u"用例"
        page_path = _text(case.get("page") or u"").strip()
        shot = _shot_name(case.get("id"), name)
        focus = _text(case.get("focus") or u"").strip()
        # **countRows 与 focus 是必填的** —— 前者证明截图里有真实数据，
        # 后者保证改动在画面里。留空就写 TODO，探索后补。
        count_rows = (u"async () => (await page.getByRole(\"row\").count()) - 1")
        lines.append(u'  await run(%s, %s, %s, async () => {'
                     % (_js_string(name), _js_string(page_path), _js_string(shot)))
        menu = _text(case.get("menu") or u"").strip()
        if menu:
            lines.append(u"    // 菜单路径：%s" % menu)
        else:
            lines.append(u"    // TODO（探索后补）：菜单路径 —— "
                         u"这个页面从哪儿进？")
        if base_url:
            lines.append(u'    await page.goto("%s%s", { waitUntil: "domcontentloaded", timeout: 15000 });'
                         % (base_url, page_path))
        else:
            lines.append(u"    // TODO（探索后补）：前端访问地址没确认 —— "
                         u"baseUrl 填不了")
            lines.append(u'    await page.goto("__FRONTEND_BASE_URL__%s", '
                         u'{ waitUntil: "domcontentloaded", timeout: 15000 });'
                         % page_path)
        actions = case.get("actions") or []
        if actions:
            lines.append(u"    // 操作：%s" % u"、".join(
                [_text(item) for item in actions]))
        else:
            lines.append(u"    // TODO（探索后补）：要点哪些按钮 / 怎么点")
        expected = _text(case.get("expected") or u"").strip()
        if expected:
            lines.append(u"    // 预期：%s" % expected)
        else:
            lines.append(u"    // TODO（探索后补）：预期结果 —— "
                         u"没有判据就没法断言")
        criteria = _criteria_parts(case.get("criteria"))
        if criteria:
            lines.append(u"    // 对应验收标准：%s" % u"、".join(
                [item["id"] or item["text"] for item in criteria]))
        assertion = _text(case.get("assertion") or u"").strip()
        if assertion:
            lines.append(u"    // 断言目标：%s" % assertion)
        controls = case.get("controls") or {}
        buttons = controls.get("buttons") or []
        labels = controls.get("labels") or []
        placeholders = controls.get("placeholders") or []
        options = controls.get("options") or []
        if buttons or labels or placeholders or options:
            lines.append(u"    // 候选控件（源码抽的，探索时确认 —— "
                         u"用 getByRole / getByLabel / getByText 定位）：")
            for item in buttons[:8]:
                lines.append(u'    //   button「%s」—— %s:%s'
                             % (item.get("text") or u"", item.get("file") or u"",
                                item.get("line") or 0))
            for item in labels[:8]:
                lines.append(u'    //   label「%s」—— %s:%s'
                             % (item.get("text") or u"", item.get("file") or u"",
                                item.get("line") or 0))
            for item in placeholders[:8]:
                lines.append(u'    //   placeholder「%s」—— %s:%s'
                             % (item.get("text") or u"", item.get("file") or u"",
                                item.get("line") or 0))
            for item in options[:8]:
                lines.append(u'    //   option「%s」(value=%s) —— %s:%s'
                             % (item.get("label") or u"", item.get("value") or u"",
                                item.get("file") or u"", item.get("line") or 0))
        if controls.get("hasTable"):
            lines.append(u"    // 页面里有表格")
        if controls.get("hasPagination"):
            lines.append(u"    // 页面里有分页")
        if controls.get("hasDatePicker"):
            lines.append(u"    // 页面里有日期选择器 —— 可能是只读的，"
                         u"要 open 再点格子")
        if controls.get("hasRadio"):
            lines.append(u"    // 页面里有 radio —— 可能要按 label 文本选")
        lines.append(u"    // TODO（探索后补）：断言 —— 按上面的预期写 "
                     u"expect(...)");
        lines.append(u"    // pending assertion: pending assertion")
        lines.append(u"    //   **断言要落到真实文本**（响应体 / 页面上那句话），"
                     u"不能只断言「区域渲染了」——")
        lines.append(u"    //   话术类改动只能靠那句话本身来验；"
                     u"数据拿不到就抛 UnverifiableError，"
                     u"**不要合并成一条宽泛断言**。")
        lines.append(u"  }, %s, %s);" % (count_rows, _js_string(focus)))
        if not focus:
            lines.append(u"  // TODO（探索后补）：focus（改动点位置）—— "
                         u"截图前要滚到哪一处？留空就拍不到改动。")

    lines.append(u'  const passed = cases.filter(c => c.status === "通过").length;')
    lines.append(u'  const failed = cases.filter(c => c.status === "未通过").length;')
    lines.append(u'  const blocked = cases.filter(c => c.status === "无法判定").length;')
    lines.append(u'  fs.writeFileSync(EVIDENCE_DIR + "/browser-test.json",')
    lines.append(u'    JSON.stringify({ total: cases.length, passed, failed, blocked, skipped: 0, cases }, null, 2));')
    lines.append(u"});")
    return u"\n".join(lines) + u"\n"
