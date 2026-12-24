# -*- coding: utf-8 -*-
"""**截图证据的内联渲染** —— 图片直接出图，点一下能放大。

**为什么**：截图类证据（``review/evidence/screenshots/*.png``）以前只显示成
一行路径文字。读者要自己去找文件、打开、再切回来 —— 报告既然拿到了
截图，就该**直接给看**。

**只认真的存在的图** —— 路径写对了但文件不在，就当普通文字留着，
不渲染一个裂图（裂图会被读成"证据损坏"）。

**不出页面**（安全 + 自包含）：

- 只渲染**相对路径**，且必须落在 feature 目录之内 —— 不吃绝对路径、
  不吃 ``..`` 穿越、不吃 ``http://``；
- 页面本身仍然不引外部资源（图片是同目录树里的本地文件）。

**截图的版本一致性** —— 截图是某个时刻拍的，代码后来改了，那张截图
证明的就不是当前代码的行为。所以要核一下**拍摄时的 git head** 与当前
HEAD 是否一致，不一致就把该场景标成「证据待重新确认」。

**版本由宿主记，插件只核对** —— 截图是宿主 agent 拍的，它在写
``review/evidence/browser-test.json`` 时顺手记下当时的 git head 最准；
插件**不猜、不补**，没记就说「未记录拍摄时版本」。

只用标准库，**要求 Python 3.7+**。
"""

import json
import os
import re

from .model import head_of, same_commit

# 可以内联的图片类型
IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp")

# 文本里的图片引用（路径 + 扩展名）
_IMAGE_REF_RE = re.compile(
    r"[0-9A-Za-z_.\-/\\]*[0-9A-Za-z_][0-9A-Za-z_.\-]*\.(?:png|jpe?g|gif|webp|svg|bmp)",
    re.IGNORECASE)

# Markdown 图片语法
_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)\)")


def _text(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return str(value)


# ── 截图的版本一致性 ──────────────────────────────────────────────────────
#
# **截图是某个时刻拍的** —— 代码在拍完之后又改了，那张截图说明的就不是
# 当前代码的行为。文档 ``docs/AI代码交付可信报告-章节清单.md`` 要求
# 「git head 必须记」，且不一致时把该场景标成「证据待重新确认」。
#
# **版本由宿主记** —— 宿主 agent 写 ``review/evidence/browser-test.json`` 的每条
# 用例时本来就在写 ``shot`` / ``page`` / ``dataRows``，在同一个通道里
# 顶层记一份 ``gitHead`` 即可（一次回放是一批截图，对应同一个版本）。
# 插件**只核对**，不替宿主猜「这批截图大概是哪个版本拍的」。

# 浏览器端到端产物（顶层带 gitHead / capturedAt）
# **产物在 ``review/evidence/`` 下** —— 与其它证据产物同一个目录
# （见 ``evidence.py`` 的 ``EVIDENCE_DIR_NAME``）。
BROWSER_TEST_RELATIVE = os.path.join("review", "evidence", "browser-test.json")

# 版本比对的三种结果
SHOT_VERSION_MATCH = "match"      # 截图对应当前代码
SHOT_VERSION_STALE = "stale"      # 截图比当前代码旧 —— 证据可能已失效
SHOT_VERSION_UNKNOWN = "unknown"  # 没记 / 取不到 —— 不能判定


def _read_json(path):
    """读 JSON —— 文件不在或坏了都返回 ``None``（不抛异常）。"""
    try:
        if not os.path.isfile(path):
            return None
        with open(path, "rb") as handle:
            return json.loads(handle.read().decode("utf-8", "replace"))
    except Exception:
        return None


def load_shot_version(feature_dir):
    """读截图产物里的版本信息 —— ``{"gitHead", "capturedAt"}``。

    **读不到就返回空 dict** —— 产物不在、坏了、没记版本，都不该让
    报告崩掉，更不该让报告编一个版本出来。
    """
    if not feature_dir:
        return {}
    payload = _read_json(os.path.join(feature_dir, BROWSER_TEST_RELATIVE))
    if not isinstance(payload, dict):
        return {}
    git_head = _text(payload.get("gitHead") or payload.get("git_head") or "").strip()
    captured_at = _text(payload.get("capturedAt") or payload.get("captured_at") or "").strip()
    if not git_head and not captured_at:
        return {}
    return {"gitHead": git_head, "capturedAt": captured_at}


#: 版本比较统一走 ``model`` —— 与页面 0.1 / 0.5 / 11.2 同一口径，
#: 免得同一页对「证据是否还对应当前代码」给出相反结论。
_same_commit = same_commit


def shot_version_status(version, model):
    """截图版本 vs 当前代码版本 —— ``{"state", "detail", "gitHead", ...}``。

    **口径**（沿用 CH 11.1「检视时版本 vs 当前 HEAD」那套说法，不新造）：

    - ``match`` —— 截图对应当前代码；
    - ``stale`` —— 截图比当前代码旧，**证据可能已失效，需重新确认**；
    - ``unknown`` —— 没记版本 / 取不到 HEAD —— **不能判定**，
      既不写成「一致」也不写成「已过期」。

    ``model`` 取 ``delivery.build_model`` 的结果（``git.current`` /
    ``git.recorded`` 是它采到的 git 状态）。
    """
    info = version if isinstance(version, dict) else {}
    git_head = _text(info.get("gitHead") or "").strip()
    git = (model or {}).get("git") or {}
    current = git.get("current") or {}
    recorded = git.get("recorded") or {}
    current_head = head_of(current)
    recorded_head = head_of(recorded)

    result = {"state": SHOT_VERSION_UNKNOWN, "gitHead": git_head,
              "capturedAt": _text(info.get("capturedAt") or "").strip(),
              "currentHead": current_head, "recordedHead": recorded_head,
              "detail": ""}

    if not git_head:
        result["detail"] = (u"截图未记录拍摄时的代码版本，无法核对是否过期。")
        return result
    if not current_head:
        result["detail"] = (u"截图拍摄时的代码版本为 %s，但取不到当前 HEAD —— "
                            u"无法核对是否过期。" % git_head)
        return result
    if _same_commit(git_head, current_head):
        result["state"] = SHOT_VERSION_MATCH
        result["detail"] = (u"截图拍摄时的代码版本为 %s，与当前 HEAD 一致。"
                            % git_head)
        return result

    # **不一致** —— 代码在拍完之后改过，证据可能已经失效。
    result["state"] = SHOT_VERSION_STALE
    detail = u"截图拍摄时的代码版本为 %s，当前 HEAD 为 %s" % (git_head, current_head)
    if recorded_head and _same_commit(git_head, recorded_head):
        detail += u"（与检视时的版本一致，说明代码是在截图之后、检视之后又改过）"
    result["detail"] = detail + u" —— 该场景证据可能已失效，需重新确认。"
    return result


# ── 保护已有图片引用 ──────────────────────────────────────────────────────
#
# **同一段文字可能被处理两次**（先 Markdown 语法 → HTML，再裸路径 → HTML）。
# 第一次产出的 HTML 里已经有 ``<img src="...png">``，第二次再按路径替换
# 就会把 HTML 拆坏（``<img src="<a ...><img src=...>``）。
#
# 所以：**先把已经是图片引用的部分挖走，处理完再原样放回去**。
_PROTECT_TOKEN = "\x00SHOT%d\x00"
_MD_IMAGE_PROTECT = re.compile(r"!\[[^\]]*\]\([^)\s]+\)")
_HTML_TAG_PROTECT = re.compile(r"<[^>]*>")


def _protect(text, pattern):
    """把匹配的片段挖成占位符；返回 ``(占位后的文字, 还原用的列表)``。"""
    saved = []

    def _replace(match):
        saved.append(match.group(0))
        return _PROTECT_TOKEN % (len(saved) - 1)

    return pattern.sub(_replace, text), saved


def _restore(text, saved):
    """把占位符换回原来的片段。"""
    for index, item in enumerate(saved):
        text = text.replace(_PROTECT_TOKEN % index, item)
    return text


def is_image_ref(token):
    """这个引用是不是图片。"""
    name = _text(token).strip().strip("\"'（）()[]")
    if not name:
        return False
    return name.lower().endswith(IMAGE_EXTENSIONS)


def find_image_refs(text):
    """文本里所有图片引用（按出现顺序，去重）。"""
    result = []
    for match in _IMAGE_REF_RE.finditer(_text(text)):
        token = match.group(0)
        if token not in result:
            result.append(token)
    return result


def _is_safe_relative(name):
    """相对路径、且不往上跳。"""
    if not name:
        return False
    normalized = name.replace("\\", "/")
    if normalized.startswith("/") or ":" in normalized.split("/")[0]:
        return False
    if ".." in normalized.split("/"):
        return False
    return True


def resolve(token, feature_dir):
    """图片引用 → 页面能用的相对路径；找不到返回空串。

    **页面在 feature 目录根上**（``review.html``），所以返回的路径是
    相对 feature 目录的相对路径（正斜杠）。

    查找顺序：原样路径 → ``review/evidence/`` 下 → ``review/evidence/screenshots/`` 下。
    """
    name = _text(token).strip().strip("\"'（）()[]")
    if not name or not feature_dir:
        return ""
    if not _is_safe_relative(name):
        return ""
    bases = [feature_dir,
             os.path.join(feature_dir, "review", "evidence"),
             os.path.join(feature_dir, "review", "evidence", "screenshots")]
    for base in bases:
        full = os.path.join(base, name.replace("/", os.sep))
        if not os.path.isfile(full):
            continue
        try:
            relative = os.path.relpath(full, feature_dir)
        except Exception:
            continue
        relative = relative.replace("\\", "/")
        if relative.startswith(".."):
            continue
        return relative
    return ""


def markdown_shots(text, feature_dir):
    """把文本里的图片引用换成 Markdown 图片语法。

    **落盘的 Markdown 也要能看图** —— 报告给了截图路径，
    Markdown 读者不该只能看到一行字。

    **已经是图片语法的先挖走** —— ``![x](a.png)`` 里也有 ``a.png``，
    不挖走就会被再包一层，变成 ``![x](![a.png](a.png))``。
    """
    value = _text(text)
    if not value.strip():
        return value
    value, saved = _protect(value, _MD_IMAGE_PROTECT)

    def _replace(match):
        token = match.group(0)
        relative = resolve(token, feature_dir)
        if not relative:
            return token
        return "![%s](%s)" % (os.path.basename(relative), relative)

    return _restore(_IMAGE_REF_RE.sub(_replace, value), saved)


def inline_shots(text, feature_dir):
    """把文本里的图片引用换成可直接内嵌的 HTML。

    非图片内容**原样保留**（调用方负责转义）—— 这里只输出图片片段，
    其余文字按原样返回，方便调用方先转义再拼。

    **已经渲染过的 HTML 片段先挖走** —— 上一步（Markdown 图片语法 →
    HTML）产出的 ``<img src="a.png">`` 里也有 ``a.png``，
    再替换一次就会把 HTML 拆坏。
    """
    value = _text(text)
    if not value.strip():
        return value
    value, saved = _protect(value, _HTML_TAG_PROTECT)

    def _replace(match):
        token = match.group(0)
        relative = resolve(token, feature_dir)
        if not relative:
            return token
        return shot_html(relative, os.path.basename(relative))

    return _restore(_IMAGE_REF_RE.sub(_replace, value), saved)


def shot_html(relative, alt=""):
    """一张图的可点击缩略图（点了能放大）。"""
    safe_url = _text(relative).replace('"', "%22")
    safe_alt = _text(alt).replace('"', "&quot;")
    return ('<a class="shot" href="%s" data-shot="%s">'
            '<img src="%s" alt="%s" loading="lazy">'
            '<span class="shot-cap">%s</span></a>'
            % (safe_url, safe_url, safe_url, safe_alt, safe_alt))


def md_image_html(text, feature_dir):
    """Markdown 图片语法 → 可点击缩略图（文件不在就还原成普通文字）。

    **已有的 HTML 片段先挖走** —— 同一段文字可能已经被处理过一轮，
    再替换一次就会把 HTML 拆坏。
    """
    value = _text(text)
    if not value:
        return value
    value, saved = _protect(value, _HTML_TAG_PROTECT)

    def _replace(match):
        alt = match.group(1)
        url = match.group(2)
        relative = resolve(url, feature_dir)
        if not relative:
            return match.group(0)
        return shot_html(relative, alt or os.path.basename(relative))

    return _restore(_MD_IMAGE_RE.sub(_replace, value), saved)
