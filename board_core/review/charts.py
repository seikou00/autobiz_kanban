# -*- coding: utf-8 -*-
"""**报告页的图表** —— 纯 inline SVG，不引外部库、不联网、不加载字体。

**为什么画图**：数字（多少条问题、几条验收标准、几个文件）用图看比读文字快。
但**图只画事实** —— 没有数据就不画这一块，不画"看起来有数据"的占位图；
每个数字都来自交付模型，图上不出现任何模型里没有的推断值。

**图与表各司其职**：图给分布与对比，表给明细。同一份数据在页面里是图，
在落盘的 Markdown 里是表（Markdown 装不了 SVG），两者口径同源。

只用标准库，**要求 Python 3.7+**。
"""

# **文本转换复用 model 的那一份** —— bytes / str 都收得住，
# 自己再写一遍容易漏掉分支。
from .model import to_text as _to_text

# 画布尺寸（viewBox 单位）—— 组件里再按容器宽度等比缩放。
_W = 340
_LABEL_W = 92          # 左侧标签列宽
_VALUE_W = 46          # 右侧数值列宽
_ROW_H = 26            # 每行高
_BAR_H = 10            # 条形高
_BAR_AREA = _W - _LABEL_W - _VALUE_W

# 色调 → CSS class（.chart-bar-red 等在 page.py 的样式里定义）
_TONE_CLASS = {
    "red": "chart-bar-red",
    "amber": "chart-bar-amber",
    "yellow": "chart-bar-yellow",
    "blue": "chart-bar-blue",
    "green": "chart-bar-green",
    "gray": "chart-bar-gray",
}


def escape(text):
    """XML 文本转义。"""
    return (to_text(text)
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;"))


def to_text(value):
    """转字符串 —— str / bytes 都吃得下。"""
    return _to_text(value)


def _single_card(row, unit, label, note):
    """**只有一项时的降级形态** —— 标签 + 数值，不带条。

    一根条没有比较对象：长度恒等于满格，读者看不出任何比例信息。
    """
    parts = ['<figure class="chart" aria-label="%s">' % escape(label or "数据")]
    parts.append('<div class="chart-single chart-single-%s">'
                 % escape(row.get("tone") or "gray"))
    parts.append('<div class="chart-single-label">%s</div>' % escape(row["label"]))
    parts.append('<div class="chart-single-value">%d<span class="chart-single-unit">%s</span></div>'
                 % (row["value"], escape(unit)))
    parts.append("</div>")
    parts.append("</figure>")
    if note:
        parts.append('<figcaption class="chart-note">%s</figcaption>' % escape(note))
    return "".join(parts)


def bar_chart(series, unit="", label="", note=""):
    """横向条形图 —— 一行一项，长度按最大值归一。

    ``series`` 是一串 ``{"label": 名称, "value": 数值, "tone": 色调}``。
    **全为 0 就不出图**（返回空串）—— 没有数据的地方不画空图。

    **只有一项时不画条** —— 长度按最大值归一，一根条就是满格，
    读者看不出任何比例（实测踩过：5.1「新增文件 4 个」渲染成一根满条，
    纯属噪音）。这种情况降级成**数字块**：标签 + 数值，不带条。
    """
    rows = []
    for item in series or []:
        value = item.get("value") or 0
        try:
            value = int(value)
        except (TypeError, ValueError):
            value = 0
        if value <= 0:
            continue
        rows.append({"label": to_text(item.get("label") or ""),
                     "value": value,
                     "tone": to_text(item.get("tone") or "gray")})
    if not rows:
        return ""
    if len(rows) == 1:
        return _single_card(rows[0], unit, label, note)

    peak = max(item["value"] for item in rows)
    height = len(rows) * _ROW_H + 6
    parts = ['<figure class="chart" aria-label="%s">' % escape(label or "数据分布图")]
    parts.append('<svg viewBox="0 0 %d %d" role="img" preserveAspectRatio="xMinYMin meet">'
                 % (_W, height))
    for index, item in enumerate(rows):
        top = index * _ROW_H + 4
        width = int(round(_BAR_AREA * float(item["value"]) / float(peak)))
        # 极小值也留 3px —— 看得出"有这一项"，不会看成没有。
        if width < 3:
            width = 3
        parts.append(
            '<text class="chart-label" x="0" y="%d">%s</text>'
            '<rect class="chart-bar %s" x="%d" y="%d" width="%d" height="%d" rx="5"/>'
            '<text class="chart-value" x="%d" y="%d">%d%s</text>'
            % (top + 9, escape(item["label"]),
               _TONE_CLASS.get(item["tone"], _TONE_CLASS["gray"]),
               _LABEL_W, top + 1, width, _BAR_H,
               _LABEL_W + width + 6, top + 9, item["value"], escape(unit)))
    parts.append("</svg>")
    if note:
        parts.append('<figcaption class="chart-note">%s</figcaption>' % escape(note))
    parts.append("</figure>")
    return "\n".join(parts)


def stat_tiles(items):
    """数字块 —— 一排几个关键数（比图更合适时就用它）。

    ``items`` 是一串 ``{"label": 名称, "value": 数值, "unit": 单位,
    "tone": 色调}``。
    """
    tiles = []
    for item in items or []:
        value = to_text(item.get("value") or "—")
        unit = to_text(item.get("unit") or "")
        tone = to_text(item.get("tone") or "primary")
        tiles.append(
            '<div class="chart-stat %s"><span class="chart-stat-value">%s</span>'
            '<span class="chart-stat-unit">%s</span>'
            '<span class="chart-stat-label">%s</span></div>'
            % (escape(tone), escape(value), escape(unit),
               escape(item.get("label") or "")))
    if not tiles:
        return ""
    return '<div class="chart-stats">%s</div>' % "".join(tiles)
